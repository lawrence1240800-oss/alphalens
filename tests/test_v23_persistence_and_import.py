"""Synthetic Unit & Persistence Tests for AlphaLens V2.3 (P0, P1, P2).

Strictly uses synthetic test tickers and synthetic private URLs (zero personal data).
Run:
    ./.venv/bin/python -m unittest -v tests/test_mcap_and_consensus.py tests/test_v22_reliability.py tests/test_v23_persistence_and_import.py
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from backend import db_adapter, importer, main as app_main, market_data, storage
from backend.models import CashFlowMetrics, EpsGrowthMetrics, MarketCapDetail, RevenueGrowthMetrics, RoicMetrics, StockMetrics


def _synth_live(ticker: str, sector: str = "Information Technology", mcap: float = 50e9, eligible: bool = True) -> StockMetrics:
    rev_1y = 22.0 if eligible else 4.0
    return StockMetrics(
        ticker=ticker,
        name=f"{ticker} Synthetic Inc.",
        sector=sector,
        gics_sector=sector,
        industry="Software",
        price=100.0,
        market_cap=mcap,
        market_cap_detail=MarketCapDetail(value=mcap, method="direct", label="直接取得市值", source="Synthetic", status="verified"),
        revenue_growth=rev_1y,
        eps_growth=18.0 if eligible else -5.0,
        roic=20.0 if eligible else 5.0,
        free_cash_flow=5e9 if eligible else -1e9,
        revenue_growth_detail=RevenueGrowthMetrics(annual_1y=rev_1y, cagr_3y=16.0 if eligible else 3.0, cagr_5y=12.0 if eligible else 2.0),
        eps_growth_detail=EpsGrowthMetrics(annual_1y=18.0 if eligible else -5.0, cagr_3y=15.0 if eligible else None),
        cash_flow_detail=CashFlowMetrics(annual_fcf=5e9 if eligible else -1e9),
        roic_detail=RoicMetrics(latest_fy=20.0 if eligible else 5.0, avg_3y=20.0 if eligible else 5.0),
    )


class TestV23PersistenceAndImport(unittest.TestCase):
    def test_p0_production_empty_db_never_injects_seed_templates(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_db = Path(td) / "prod_empty.db"
            with patch.object(storage, "DB_PATH", tmp_db), \
                 patch.dict(os.environ, {"ALPHALENS_MODE": "production"}):
                storage.init_db()
                u = market_data.get_universe()
                self.assertEqual(u, [])

            with patch.object(storage, "DB_PATH", tmp_db), \
                 patch.dict(os.environ, {"ALPHALENS_MODE": "demo"}):
                u_demo = market_data.get_universe()
                self.assertGreater(len(u_demo), 0)
                self.assertTrue(all(s.is_seed_template for s in u_demo))
                # Confirm demo preview did NOT write seed templates into SQLite!
                self.assertEqual(storage.load_all_cached_stocks(), {})

    def test_p0_persistence_across_restart_and_backup_restore_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            db1 = Path(td) / "db1.db"
            db2 = Path(td) / "db2_restored.db"
            with patch.object(storage, "DB_PATH", db1), \
                 patch.dict(os.environ, {"ALPHALENS_MODE": "production", "ALPHALENS_PRIVATE_TOKEN": "secret-tok-123"}):
                storage.init_db()
                s1 = _synth_live("SYNA")
                storage.upsert_universe_entry("SYNA", source_sector="Technology", source_rank=1, source_review_date="2026-10-20")
                storage.save_stock_cache(s1, is_live=True)
                storage.upsert_watchlist("SYNA", 95.0, "Core holding note")
                storage.upsert_research_note("SYNA", status="已完成", catalyst_score=8.0, catalyst_note="New product", moat_score=9.0, moat_note="High switching cost")
                storage.upsert_private_research_link("SYNA", "https://example.invalid/private-page")
                v_after = storage.increment_data_version()
                self.assertGreaterEqual(v_after, 2)

                # Simulate fresh process restart (in-memory _SYNC_STATE reset)
                market_data._SYNC_STATE["data_version"] = 1
                self.assertGreaterEqual(market_data.get_sync_state()["data_version"], v_after)
                self.assertEqual(len(market_data.get_universe()), 1)

                # Private link access control: unauthorized -> 403, authorized -> OK
                with self.assertRaises(HTTPException) as ctx:
                    app_main.api_get_private_link("SYNA", x_private_token="wrong")
                self.assertEqual(ctx.exception.status_code, 403)
                got_priv = app_main.api_get_private_link("SYNA", x_private_token="secret-tok-123")
                self.assertEqual(got_priv["private_url"], "https://example.invalid/private-page")

                # Public backup omits private_research_links
                pub_bak = storage.export_full_db_backup(include_private=False)
                self.assertNotIn("private_research_links", pub_bak["tables"])
                full_bak = storage.export_full_db_backup(include_private=True)
                self.assertEqual(len(full_bak["tables"]["private_research_links"]), 1)

            # Restore into completely fresh DB2 and verify zero data loss
            with patch.object(storage, "DB_PATH", db2), \
                 patch.dict(os.environ, {"ALPHALENS_MODE": "production"}):
                counts = storage.restore_full_db_backup(full_bak)
                self.assertEqual(counts["stock_cache"], 1)
                self.assertEqual(counts["watchlist"], 1)
                self.assertEqual(counts["research_notes"], 1)
                self.assertEqual(storage.get_research_note("SYNA")["moat_score"], 9.0)
                self.assertEqual(storage.load_universe_registry()["SYNA"]["source_review_date"], "2026-10-20")

    def test_p0_postgres_sql_translation(self):
        pg_ddl = db_adapter._translate_sql_for_pg("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, x TEXT)")
        self.assertIn("SERIAL PRIMARY KEY", pg_ddl)
        pg_ins = db_adapter._translate_sql_for_pg("INSERT OR IGNORE INTO watchlist (ticker) VALUES (?)")
        self.assertIn("ON CONFLICT DO NOTHING", pg_ins)
        self.assertIn("%s", pg_ins)

    def test_p1_dedup_aliases_idempotency_and_resumable_retry(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_db = Path(td) / "imp.db"
            with patch.object(storage, "DB_PATH", tmp_db), \
                 patch.dict(os.environ, {"ALPHALENS_MODE": "production"}):
                storage.init_db()
                # Pre-populate BRK-B & manual research note
                storage.save_stock_cache(_synth_live("BRK-B", "Financials"), is_live=True)
                storage.upsert_research_note("BRK-B", status="已完成", moat_score=8.5, moat_note="Keep intact")

                sample_text = (
                    "Technology | GOOG GOOGL SYNA SYNA\n"
                    "Financial Services | BRK.B FAILCO\n"
                )
                dr = importer.dry_run_import(sample_text, default_review_date="2026-10-20", default_updated_date="2026-11-13")
                # GOOG and GOOGL stay separate; BRK.B merges with BRK-B; duplicate SYNA deduped
                self.assertEqual(dr["unique_in_batch"], 5)
                self.assertIn("GOOG", dr["to_add"])
                self.assertIn("GOOGL", dr["to_add"])
                self.assertIn("BRK-B", dr["already_exists"])
                self.assertIn("SYNA", dr["batch_duplicates"])
                self.assertTrue(any("BRK.B" in a for a in dr["aliases_merged"]))

                # Execute batch import where FAILCO fails on first attempt, then succeeds on retry!
                attempts = {"FAILCO": 0}
                def fake_fetch(sym):
                    if sym == "FAILCO":
                        attempts["FAILCO"] += 1
                        if attempts["FAILCO"] == 1:
                            raise RuntimeError("Simulated timeout")
                    st = _synth_live(sym)
                    storage.save_stock_cache(st, is_live=True)
                    return st

                with patch.object(importer, "fetch_stock_from_yahoo", side_effect=fake_fetch):
                    job = importer.execute_batch_import(sample_text, fetch_data=True, chunk_size=2)
                    self.assertEqual(job["total_count"], 5)
                    self.assertEqual(job["failed_count"], 1)
                    # FAILCO is STILL saved in universe_registry despite fetch failure!
                    self.assertIn("FAILCO", storage.load_universe_registry())
                    # Manual research note on BRK-B was NEVER overwritten!
                    self.assertEqual(storage.get_research_note("BRK-B")["moat_score"], 8.5)

                    # Retry failed only -> FAILCO succeeds, others skipped
                    retried = importer.retry_failed_import_job(job["job_id"], chunk_size=2)
                    self.assertEqual(retried["failed_count"], 0)
                    self.assertEqual(retried["status"], "completed")

                    # Re-running exact same import produces ZERO duplicates & preserves research note
                    importer.execute_batch_import(sample_text, fetch_data=False)
                    self.assertEqual(len(storage.load_universe_registry()), 5)
                    self.assertEqual(storage.get_research_note("BRK-B")["moat_score"], 8.5)

    def test_p2_consecutive_biweekly_cycles_new_up_down_out(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_db = Path(td) / "bw.db"
            with patch.object(storage, "DB_PATH", tmp_db), \
                 patch.dict(os.environ, {"ALPHALENS_MODE": "production"}):
                storage.init_db()
                # Cycle 1: SYNA (#1) & SYNB (#2) both eligible; SYNC ineligible
                storage.save_stock_cache(_synth_live("SYNA", "Information Technology", mcap=80e9, eligible=True), is_live=True)
                storage.save_stock_cache(_synth_live("SYNB", "Information Technology", mcap=60e9, eligible=True), is_live=True)
                storage.save_stock_cache(_synth_live("SYNC", "Information Technology", mcap=40e9, eligible=False), is_live=True)

                r1 = app_main.get_industry_rankings("30d")
                it1 = next(s for s in r1["sectors"] if s["sector"] == "Information Technology")
                self.assertEqual(it1["eligible_count"], 2)
                self.assertTrue(all(row["rank_status"] == "基準" for row in it1["top10"]))
                app_main.create_biweekly_snapshot()

                # Cycle 2: SYNC becomes eligible (NEW!), SYNB drops out (OUT!)
                storage.save_stock_cache(_synth_live("SYNC", "Information Technology", mcap=90e9, eligible=True), is_live=True)
                storage.save_stock_cache(_synth_live("SYNB", "Information Technology", mcap=60e9, eligible=False), is_live=True)

                r2 = app_main.get_industry_rankings("30d")
                it2 = next(s for s in r2["sectors"] if s["sector"] == "Information Technology")
                statuses_top = {row["ticker"]: row["rank_status"] for row in it2["top10"]}
                statuses_fail = {row["ticker"]: row["rank_status"] for row in it2["failed_screening"]}
                self.assertEqual(statuses_top.get("SYNC"), "NEW")
                self.assertEqual(statuses_fail.get("SYNB"), "OUT")


if __name__ == "__main__":
    unittest.main()
