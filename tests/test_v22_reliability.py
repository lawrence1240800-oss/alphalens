"""Offline Unit & Regression Tests for AlphaLens V2.2 (P0, P1, P2).

Run:
    ./.venv/bin/python -m unittest -v tests/test_mcap_and_consensus.py tests/test_v22_reliability.py
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend import ai_research, consensus_store, main as app_main, sec_edgar, sec_ixbrl, storage
from backend.models import AnalystRevisionData, StockMetrics


class TestV22Reliability(unittest.TestCase):
    # =========================================================
    # P0: SEC XBRL CAPEX MAPPING, SIGN, NON-CASH EXCLUSION & 10-K HTML PARSER
    # =========================================================
    def test_p0_capex_concepts_and_noncash_exclusion(self):
        self.assertIn("PaymentsToAcquireOtherPropertyPlantAndEquipment", sec_edgar.CAPEX_CONCEPTS)
        self.assertNotIn("CapitalExpendituresIncurredButNotYetPaid", sec_edgar.CAPEX_CONCEPTS)

    def test_p0_10k_cashflow_html_parser_generic(self):
        sample_html = """
        <html><body>
        <p>Consolidated Statements of Cash Flows - USD ($) $ in Millions</p>
        <table>
          <tr><th>12 Months Ended</th><th>Dec. 31, 2025</th><th>Dec. 31, 2024</th><th>Dec. 31, 2023</th></tr>
          <tr><td>Net cash provided by operating activities</td><td>16,813</td><td>8,818</td><td>4,240</td></tr>
          <tr><td>Purchases of property and equipment</td><td>(7,841)</td><td>(5,058)</td><td>(3,448)</td></tr>
          <tr><td>Proceeds from disposal of property and equipment</td><td>45</td><td>12</td><td>8</td></tr>
        </table>
        </body></html>
        """
        parser = sec_ixbrl._SimpleTableParser()
        parser.feed(sample_html)
        self.assertEqual(len(parser.tables), 1)
        tbl = parser.tables[0]
        mult = sec_ixbrl._detect_unit_multiplier(" ".join(parser.full_text_parts[:20]))
        self.assertEqual(mult, 1e6)
        yc = sec_ixbrl._extract_year_columns(tbl)
        self.assertEqual([yc[k] for k in sorted(yc.keys())], ["2025", "2024", "2023"])

        # Confirm OCF, CapEx (positive magnitude), and proceeds exclusion
        self.assertTrue(sec_ixbrl._match_label(tbl[1][0], sec_ixbrl._OCF_PATTERNS))
        self.assertTrue(sec_ixbrl._match_label(tbl[2][0], sec_ixbrl._CAPEX_PATTERNS, excludes=sec_ixbrl._CAPEX_EXCLUDE))
        self.assertFalse(sec_ixbrl._match_label(tbl[3][0], sec_ixbrl._CAPEX_PATTERNS, excludes=sec_ixbrl._CAPEX_EXCLUDE))

        ocf_2025 = sec_ixbrl._parse_money_cell(tbl[1][1]) * mult
        capex_2025 = abs(sec_ixbrl._parse_money_cell(tbl[2][1]) * mult)
        self.assertEqual(ocf_2025, 16_813_000_000.0)
        self.assertEqual(capex_2025, 7_841_000_000.0)
        self.assertEqual(ocf_2025 - capex_2025, 8_972_000_000.0)

    # =========================================================
    # P1: LKG CONSENSUS STORE, STALENESS GUARD & EMPTY REJECTION
    # =========================================================
    def test_p1_lkg_consensus_fresh_and_stale_detection(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = Path(tmpdir) / "v22_p1.db"
            with patch.object(storage, "DB_PATH", tmp_db):
                storage.init_db()
                # Fresh snapshot (today)
                fresh_iso = datetime.now(timezone.utc).isoformat()
                fresh_rev = AnalystRevisionData(
                    fiscal_year_label="Current FY (0y)",
                    current_estimate=9.655,
                    days_30_ago=9.316,
                    rev_30d_pct=3.64,
                    forward_revenue_growth=62.5,
                    forward_eps_growth=72.1,
                    num_analysts=53,
                    up_30d=43,
                    down_30d=1,
                    source="Yahoo Finance 分析員共識",
                    data_date=fresh_iso[:10],
                    retrieved_at=fresh_iso,
                )
                consensus_store.upsert_lkg_consensus("NVDA", fresh_rev, forward_pe=18.2, forward_peg=0.45)
                got_fresh = consensus_store.get_lkg_consensus("NVDA")
                self.assertIsNotNone(got_fresh)
                self.assertFalse(got_fresh["stale"])
                self.assertEqual(got_fresh["current_estimate"], 9.655)
                self.assertEqual(got_fresh["up_30d"], 43)

                # Aged snapshot (> 7 days old -> MUST flag stale=True)
                old_dt = datetime.now(timezone.utc) - timedelta(days=12)
                old_rev = AnalystRevisionData(
                    current_estimate=5.0,
                    rev_30d_pct=1.2,
                    source="Yahoo Finance 分析員共識",
                    data_date=old_dt.strftime("%Y-%m-%d"),
                    retrieved_at=old_dt.isoformat(),
                )
                consensus_store.upsert_lkg_consensus("OLDSTK", old_rev)
                got_old = consensus_store.get_lkg_consensus("OLDSTK")
                self.assertIsNotNone(got_old)
                self.assertTrue(got_old["stale"])
                self.assertGreaterEqual(got_old["age_days"], 12)
                self.assertIn("過期快照", got_old["stale_note"])

                # Bulk import rejects fabricated empty records
                res = consensus_store.bulk_import_lkg_snapshots([{"ticker": "EMPTYCO"}])
                self.assertEqual(res["imported_count"], 0)
                self.assertEqual(res["skipped_count"], 1)

                # Verify StockMetrics accepts structured diagnostics_log dict emitted by LKG fallback
                sm = StockMetrics(
                    ticker="NVDA",
                    name="NVIDIA",
                    sector="Information Technology",
                    gics_sector="Information Technology",
                    industry="Semiconductors",
                    price=127.53,
                    diagnostics_log=[{
                        "stage": "consensus_lkg",
                        "status": "ok",
                        "data_date": got_fresh["data_date"],
                        "age_days": got_fresh["age_days"],
                        "stale": got_fresh["stale"],
                    }],
                )
                self.assertEqual(sm.diagnostics_log[0]["stage"], "consensus_lkg")

    # =========================================================
    # P2: AI RESEARCH GOVERNANCE (SUGGESTED != FORMAL RANKING UNTIL CONFIRMED)
    # =========================================================
    def test_p2_ai_suggestion_does_not_affect_formal_score_until_confirmed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = Path(tmpdir) / "v22_p2.db"
            with patch.object(storage, "DB_PATH", tmp_db):
                storage.init_db()
                stock = StockMetrics(
                    ticker="TESTAI",
                    name="Test AI Corp",
                    sector="Information Technology",
                    gics_sector="Information Technology",
                    industry="Software",
                    price=100.0,
                    market_cap=200_000_000_000.0,
                    gross_margin=72.0,
                    operating_margin=38.0,
                    roic=32.0,
                    revenue_growth=28.0,
                )
                storage.save_stock_cache(stock, is_live=True)

                before_note = storage.get_research_note("TESTAI")
                an_before = app_main._analyze(stock, research_note=before_note)
                moat_before = next(d for d in an_before.lawrence.dimensions if d.key == "competitive_position")
                self.assertTrue(moat_before.unrated)
                self.assertIsNone(moat_before.earned_points)

                # Generate AI suggestion (mock network helpers so test stays offline & deterministic)
                with patch.object(ai_research, "lookup_cik", return_value="0000000001"), \
                     patch.object(ai_research, "get_recent_filings", return_value=[{
                         "form": "10-K", "filing_date": "2026-02-15", "report_date": "2025-12-31",
                         "accession_number": "0000000001-26-000001", "items": [],
                         "filing_url": "https://www.sec.gov/Archives/edgar/data/1/test-10k.htm",
                     }]), \
                     patch.object(ai_research, "_fetch_official_news", return_value=[]):
                    sug = ai_research.generate_ai_research_suggestion(an_before)

                storage.save_ai_suggestion("TESTAI", sug.model_dump())
                self.assertEqual(sug.status, "suggested")
                self.assertGreater(sug.suggested_moat_score, 0.0)
                self.assertGreater(len(sug.moat_evidence), 0)

                # BEFORE confirmation: formal Lawrence score MUST remain unrated!
                still_unconfirmed_note = storage.get_research_note("TESTAI")
                an_mid = app_main._analyze(stock, research_note=still_unconfirmed_note)
                moat_mid = next(d for d in an_mid.lawrence.dimensions if d.key == "competitive_position")
                self.assertTrue(moat_mid.unrated)
                self.assertIsNone(moat_mid.earned_points)

                # AFTER explicit user confirmation: formal Lawrence score includes confirmed score!
                app_main.api_ai_research_confirm("TESTAI", {})
                confirmed_note = storage.get_research_note("TESTAI")
                an_after = app_main._analyze(stock, research_note=confirmed_note)
                moat_after = next(d for d in an_after.lawrence.dimensions if d.key == "competitive_position")
                self.assertFalse(moat_after.unrated)
                self.assertEqual(moat_after.earned_points, sug.suggested_moat_score)
                self.assertEqual(storage.get_ai_suggestion("TESTAI")["status"], "confirmed")


if __name__ == "__main__":
    unittest.main()
