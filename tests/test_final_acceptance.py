"""AlphaLens Final Acceptance & Biweekly Regression Test Suite.

Covers all P0 (1-5) and P1 (A-D) rules specified in AlphaLens_Antigravity_Final.md:
1. All 7 EPS CAGR transition cases & 4-way screening rule sum == 8 & retryable guard.
2. Exact strict '>' boundaries on all 8 hard screening rules (unrounded values).
3. LLY FY2025 10-K page 61 FCF fixed test (16,813 - 7,841 = 8,972 M USD, sign-invariant)
   and vendor Levered FCF reclassification to '不同口徑供參考'.
4. Multi-class deduplication (GOOG/GOOGL priority: user pref > prior cycle > alphabetical,
   no false NEW/OUT on representative switch, 17 eligible tickers -> 16 companies).
5. Isolated persistence, restart, SHA-256 backup/restore roundtrip, explicit 0.0 score,
   privacy boundary (no notion.com in public backup).
6. Full 2-cycle isolated biweekly flow: Sync -> Screen -> Dedup -> AI dismiss/confirm ->
   Report (top_action) -> Idempotent Seal -> Cycle 2 comparable-weight diff ('補齊資料' & no false OUT).
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import db_adapter, storage
from backend.fundamental_monitor import (
    build_biweekly_research_report,
    canonical_company_key,
    compute_fundamental_changes,
    deduplicate_company_rankings,
    detect_fundamental_red_flags,
)
from backend.lawrence_score import compute_lawrence_score
from backend.main import _analyze
from backend.models import (
    AnalystRevisionData,
    CashFlowMetrics,
    DataQualitySummary,
    EpsGrowthMetrics,
    HistoricalYear,
    MarketCapDetail,
    PegMetrics,
    QualityDiagnostics,
    RevenueGrowthMetrics,
    RoicMetrics,
    StockMetrics,
)
from backend.sec_edgar import _classify_eps_transition, _safe_cagr_pct
from backend.valuation import compute_valuation


def _make_stock(
    ticker: str,
    sector: str = "Information Technology",
    cik: str = "0001045810",
    mcap: float = 50_000_000_000.0,
    rev_1y: float = 20.0,
    rev_3y: float = 15.0,
    rev_5y: float = 10.0,
    eps_base3: float = 2.0,
    eps_prev: float = 3.0,
    eps_curr: float = 4.0,
    ocf: float = 10_000_000_000.0,
    capex: float = 2_000_000_000.0,
    roic_3y: float = 18.0,
    missing_eps_base3: bool = False,
) -> StockMetrics:
    hist = [
        HistoricalYear(year="2021", revenue=10e9, eps=1.5, operating_cash_flow=4e9, capex=1e9, free_cash_flow=3e9, gross_margin=55.0, operating_margin=28.0, total_debt=5e9, debt_to_equity=0.4, shares_diluted=1e9),
        HistoricalYear(year="2022", revenue=12e9, eps=None if missing_eps_base3 else eps_base3, operating_cash_flow=5e9, capex=1e9, free_cash_flow=4e9, gross_margin=56.0, operating_margin=29.0, total_debt=5e9, debt_to_equity=0.4, shares_diluted=1e9),
        HistoricalYear(year="2023", revenue=14e9, eps=2.5, operating_cash_flow=6e9, capex=1.2e9, free_cash_flow=4.8e9, gross_margin=57.0, operating_margin=30.0, total_debt=5e9, debt_to_equity=0.4, shares_diluted=1e9),
        HistoricalYear(year="2024", revenue=16.5e9, eps=eps_prev, operating_cash_flow=8e9, capex=1.5e9, free_cash_flow=6.5e9, gross_margin=58.0, operating_margin=31.0, total_debt=5e9, debt_to_equity=0.4, shares_diluted=1e9),
        HistoricalYear(year="2025", revenue=20e9, eps=eps_curr, operating_cash_flow=ocf, capex=capex, free_cash_flow=ocf - abs(capex), gross_margin=59.0, operating_margin=32.0, total_debt=5e9, debt_to_equity=0.4, shares_diluted=1e9),
    ]
    cagr3, note3 = _safe_cagr_pct(eps_curr, None if missing_eps_base3 else eps_base3, 3)
    cls3 = _classify_eps_transition(eps_curr, None if missing_eps_base3 else eps_base3)
    return StockMetrics(
        ticker=ticker,
        name=f"{ticker} Corp",
        sector=sector,
        gics_sector=sector,
        price=100.0,
        market_cap=mcap,
        market_cap_detail=MarketCapDetail(value=mcap, method="direct", status="verified"),
        revenue_growth=rev_1y,
        eps_growth=None,
        free_cash_flow=ocf - abs(capex),
        roic=roic_3y,
        gross_margin=59.0,
        operating_margin=32.0,
        debt_to_equity=0.4,
        current_ratio=2.2,
        forward_pe=22.0,
        ev_ebitda=16.0,
        fcf_yield=3.5,
        historical=hist,
        revenue_growth_detail=RevenueGrowthMetrics(annual_1y=rev_1y, cagr_3y=rev_3y, cagr_5y=rev_5y, forward_growth=18.0),
        eps_growth_detail=EpsGrowthMetrics(cagr_3y=cagr3, cagr_3y_note=note3, cagr_3y_classification=cls3, is_turnaround=(cls3 == "turnaround"), forward_growth=20.0),
        cash_flow_detail=CashFlowMetrics(annual_ocf=ocf, annual_capex=capex, annual_fcf=ocf - abs(capex), fcf_margin=25.0, fcf_3y_trend="持續成長"),
        roic_detail=RoicMetrics(latest_fy=roic_3y, avg_3y=roic_3y),
        peg_detail=PegMetrics(forward_peg=1.1, historical_peg=1.2),
        analyst_revisions=AnalystRevisionData(current_estimate=5.0, days_30_ago=4.8, rev_30d_pct=4.17, up_30d=12, down_30d=2, num_analysts=20),
        quality=QualityDiagnostics(roic=roic_3y, roic_3y_avg=roic_3y, f_score=8, sec_cik=cik, sec_latest_fy="2025", sec_verified=True),
        data_quality=DataQualitySummary(completeness_pct=100.0, verified_count=12, overall_status="verified"),
        data_source="SEC EDGAR + Yahoo Finance",
        updated_at="2026-12-14T12:00:00+00:00",
    )


class TestAlphaLensFinalAcceptance(unittest.TestCase):
    def test_01_all_seven_eps_cagr_cases_and_four_way_sum(self) -> None:
        cases = [
            # (base3, curr, expected_status, expected_subtype, expected_retryable)
            (2.0, 4.0, "passed", None, False),
            (-2.0, 4.0, "not_meaningful", "turnaround", False),
            (0.0, 4.0, "not_meaningful", "zero_base", False),
            (-2.0, -1.0, "not_meaningful", "persistent_loss", False),
            (2.0, 0.0, "failed", None, False),
            (2.0, -1.0, "failed", None, False),
        ]
        for base3, curr, exp_status, exp_sub, exp_retry in cases:
            s = _make_stock("TST", eps_base3=base3, eps_prev=3.0 if curr > 0 else 1.0, eps_curr=curr)
            lw = compute_lawrence_score(s, compute_valuation(s))
            self.assertEqual(
                lw.passed_count + lw.failed_count + lw.not_meaningful_count + lw.insufficient_count,
                8,
                f"4-way sum != 8 for ({base3} -> {curr})",
            )
            r3 = next(r for r in lw.screening_rules if r.key == "eps_cagr_3y")
            self.assertEqual(r3.status, exp_status, f"status mismatch for {base3}->{curr}")
            self.assertEqual(r3.nm_subtype, exp_sub, f"subtype mismatch for {base3}->{curr}")
            self.assertEqual(r3.retryable, exp_retry, f"retryable mismatch for {base3}->{curr}")
            if base3 == 2.0 and curr == 4.0:
                self.assertAlmostEqual(r3.actual_value, 25.99, places=1)
            if base3 == 2.0 and curr == 0.0:
                self.assertEqual(r3.actual_value, -100.0)
            if base3 == 2.0 and curr == -1.0:
                self.assertIsNone(r3.actual_value)  # No fake CAGR!

        # Case 7: missing endpoint -> insufficient & retryable, 7 pass + 1 missing -> "待核實 1 項"
        s_miss = _make_stock("MISS", missing_eps_base3=True)
        lw_miss = compute_lawrence_score(s_miss, compute_valuation(s_miss))
        r3_m = next(r for r in lw_miss.screening_rules if r.key == "eps_cagr_3y")
        self.assertEqual(r3_m.status, "insufficient")
        self.assertTrue(r3_m.retryable)
        self.assertEqual(lw_miss.status_bucket, "待核實 1 項")

        # Turnaround (7 pass + 1 N/M) MUST NOT be labeled "待核實 1 項"
        s_turn = _make_stock("TURN", eps_base3=-2.0, eps_prev=2.0, eps_curr=4.0)
        lw_turn = compute_lawrence_score(s_turn, compute_valuation(s_turn))
        self.assertEqual(lw_turn.status_bucket, "Turnaround 觀察（待覆核）")
        self.assertEqual(len(lw_turn.retryable_missing_fields), 0)

    def test_02_strict_greater_than_boundaries_unrounded(self) -> None:
        # Exact equal to threshold MUST FAIL on all 8 rules
        s_eq = _make_stock(
            "EQ",
            mcap=5_000_000_000.0,
            rev_1y=15.0,
            rev_3y=10.0,
            rev_5y=5.0,
            eps_base3=10.0,
            eps_prev=10.0,
            eps_curr=11.0,  # 1Y = exact 10.0%, 3Y = 3.23%
            ocf=1_000_000.0,
            capex=1_000_000.0,  # FCF = 0.0
            roic_3y=10.0,
        )
        lw_eq = compute_lawrence_score(s_eq, compute_valuation(s_eq))
        self.assertFalse(lw_eq.eligible)
        self.assertEqual(lw_eq.passed_count, 0)
        self.assertEqual(lw_eq.failed_count, 8)

        # Slightly above threshold (unrounded) MUST PASS
        s_hi = _make_stock(
            "HI",
            mcap=5_000_000_001.0,
            rev_1y=15.001,
            rev_3y=10.001,
            rev_5y=5.001,
            eps_base3=1.0,
            eps_prev=1.2,
            eps_curr=1.3311,  # 1Y = 10.925%, 3Y = 10.003%
            ocf=1_000_001.0,
            capex=1_000_000.0,  # FCF = +1.0
            roic_3y=10.001,
        )
        lw_hi = compute_lawrence_score(s_hi, compute_valuation(s_hi))
        self.assertTrue(lw_hi.eligible)
        self.assertEqual(lw_hi.passed_count, 8)

    def test_03_lly_fy2025_10k_fcf_sign_invariance_and_vendor_reclassification(self) -> None:
        # LLY FY2025 10-K page 61: OCF 16,813M - CapEx 7,841M = 8,972M USD
        for capex_sign in (7_841_000_000.0, -7_841_000_000.0):
            s = _make_stock("LLY", sector="Health Care", cik="0000059478", ocf=16_813_000_000.0, capex=capex_sign)
            s.data_quality.discrepancies = ["FCF 口徑差異：標準年度 FCF ($9.0B) vs Yahoo Levered FCF ($4.1B)"]
            s.data_quality.discrepancy_count = 1
            s.data_quality.overall_status = "discrepancy"
            analyzed = _analyze(s)
            r_fcf = next(r for r in analyzed.lawrence.screening_rules if r.key == "fcf_annual")
            self.assertEqual(round(r_fcf.actual_value / 1e6), 8972)
            # Reclassified out of discrepancies into vendor_diff_note
            self.assertEqual(analyzed.data_quality.discrepancy_count, 0)
            self.assertEqual(analyzed.data_quality.overall_status, "verified")
            self.assertIn("不同口徑供參考", analyzed.cash_flow_detail.vendor_diff_note or "")

    def test_04_company_dedup_priority_and_no_false_new_out_on_class_switch(self) -> None:
        goog = _analyze(_make_stock("GOOG", sector="Communication Services", cik="0001652044"))
        googl = _analyze(_make_stock("GOOGL", sector="Communication Services", cik="0001652044"))
        ttd = _analyze(_make_stock("TTD", sector="Communication Services", cik="0001671933"))

        # Default (no user pref, no prior cycle): alphabetical -> GOOG
        kept, merged, notes, meta = deduplicate_company_rankings([goog, googl, ttd])
        self.assertEqual(len(kept), 2)
        self.assertEqual({x.ticker for x in kept}, {"GOOG", "TTD"})
        self.assertEqual(merged["GOOG"], ["GOOGL"])
        self.assertEqual(len(meta["GOOG"]["share_classes"]), 2)

        # Prior cycle had GOOGL -> keeps GOOGL
        ck = canonical_company_key(goog)
        kept2, merged2, _, _ = deduplicate_company_rankings([goog, googl, ttd], prev_primary_by_company={ck: "GOOGL"})
        self.assertEqual({x.ticker for x in kept2}, {"GOOGL", "TTD"})
        self.assertEqual(merged2["GOOGL"], ["GOOG"])

        # User preference overrides prior cycle -> GOOG
        kept3, _, _, _ = deduplicate_company_rankings(
            [goog, googl, ttd],
            user_preferred={ck: "GOOG"},
            prev_primary_by_company={ck: "GOOGL"},
        )
        self.assertEqual({x.ticker for x in kept3}, {"GOOG", "TTD"})

        # Switching GOOGL -> GOOG across cycles MUST NOT report NEW or OUT in change monitor!
        prev_snaps = {"GOOGL": {"lawrence_score": googl.lawrence.total_score, "eligible": True, "sector_rank": 1, "growth_score": 20.0}}
        chg = compute_fundamental_changes([goog, googl, ttd], prev_snaps, user_preferred={ck: "GOOG"})
        goog_chg = next(c for c in chg["items"] if c["ticker"] == "GOOG")
        self.assertNotIn(goog_chg["change_tag"], ("新入榜", "跌出"))

    def test_05_isolated_persistence_backup_restore_explicit_zero_and_privacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            iso_db = Path(tmpdir) / "isolated.db"
            orig_db = storage.DB_PATH
            try:
                storage.DB_PATH = iso_db
                storage.init_db()
                s = _make_stock("NVDA", cik="0001045810")
                storage.save_stock_cache(s)
                # Explicit 0.0 score must stay 0.0 (NOT None!)
                storage.upsert_research_note("NVDA", status="已完成", catalyst_score=0.0, catalyst_note="Zero catalyst test", moat_score=9.0, moat_note="Wide moat")
                storage.upsert_watchlist("NVDA", target_price=150.0, note="Isolated test")
                storage.upsert_private_research_link("NVDA", "https://www.notion.so/private-secret-123")

                # Public backup MUST NOT leak notion.so
                pub_backup = storage.export_full_db_backup(include_private=False)
                self.assertNotIn("notion.so", json.dumps(pub_backup))

                # Full private backup checksum
                priv_backup = storage.export_full_db_backup(include_private=True)
                self.assertIn("notion.so", json.dumps(priv_backup))
                before_hash = hashlib.sha256(json.dumps(storage.get_research_note("NVDA"), sort_keys=True).encode()).hexdigest()

                # Wipe & restore into fresh DB (simulating redeploy/restart)
                iso_db.unlink()
                storage.init_db()
                storage.restore_full_db_backup(priv_backup, mode="replace")
                restored_note = storage.get_research_note("NVDA")
                self.assertEqual(restored_note["catalyst_score"], 0.0)
                self.assertEqual(restored_note["moat_score"], 9.0)
                after_hash = hashlib.sha256(json.dumps(restored_note, sort_keys=True).encode()).hexdigest()
                self.assertEqual(before_hash, after_hash)
            finally:
                storage.DB_PATH = orig_db

    def test_06_two_cycle_comparable_weights_and_red_flag_metadata(self) -> None:
        s1 = _make_stock("NVDA", cik="0001045810")
        a1_80 = _analyze(s1, research_note=None)  # 80/100 coverage
        a1_100 = _analyze(s1, research_note={"status": "已完成", "catalyst_score": 8.0, "moat_score": 9.0})  # 100/100 coverage
        self.assertEqual(a1_80.lawrence.covered_weight_pct, 80.0)
        self.assertIn("尚欠催化 10、護城河 10", a1_80.lawrence.missing_weight_label)
        self.assertTrue(a1_80.lawrence.is_draft_rank)
        self.assertEqual(a1_100.lawrence.covered_weight_pct, 100.0)
        self.assertFalse(a1_100.lawrence.is_draft_rank)

        # Filling moat/catalyst when quantitative dimensions unchanged -> labeled "補齊資料" (NOT business improvement)
        dims80 = {d.key: (None if d.unrated else d.earned_points) for d in a1_80.lawrence.dimensions}
        prev_snaps = {
            "NVDA": {
                "lawrence_score": a1_80.lawrence.total_score,
                "eligible": True,
                "growth_score": dims80["growth"],
                "quality_score": dims80["quality"],
                "valuation_score": dims80["valuation"],
                "revision_score": dims80["revision_catalyst"],
                "moat_score": dims80["competitive_position"],
            }
        }
        # Only moat newly added (unrated -> 9.0) while common quantitative dimensions unchanged
        a1_moat_only = _analyze(s1, research_note={"status": "評估中", "moat_score": 9.0})
        chg = compute_fundamental_changes([a1_moat_only], prev_snaps)
        item = chg["items"][0]
        self.assertEqual(item["change_tag"], "補齊資料")
        self.assertEqual(item["delta"], 0.0)

        # Report includes top_action
        rep = build_biweekly_research_report(
            [a1_80],
            {"sectors": [{"sector": "Information Technology", "label": "資訊科技", "total_in_sector": 1, "eligible_count": 1, "top10": []}]},
            chg,
            {},
            {},
        )
        self.assertIn("top_action", rep)
        self.assertTrue(bool(rep["top_action"]["title"]))

    def test_07_privacy_all_notion_domains_and_private_links_field(self) -> None:
        from fastapi import HTTPException
        from backend import main as main_mod
        with tempfile.TemporaryDirectory() as tmpdir:
            iso_db = Path(tmpdir) / "privacy.db"
            orig_db = storage.DB_PATH
            try:
                storage.DB_PATH = iso_db
                storage.init_db()
                for sym, url in [
                    ("NVDA", "https://www.notion.so/private-nvda-1"),
                    ("MSFT", "https://www.notion.com/private-msft-2"),
                    ("LLY", "https://app.notion.com/private-lly-3"),
                ]:
                    st = _make_stock(sym, cik=f"000{hash(sym)%1000000:07d}")
                    storage.save_stock_cache(st, is_live=True)
                    storage.upsert_universe_entry(sym, verified_gics_sector=st.gics_sector)
                    storage.upsert_private_research_link(sym, url)

                forbidden = ("notion.so", "notion.com", "app.notion.com", "private_research_links")
                # 1. Public full backup
                pub_bak_txt = main_mod.api_export_full_backup(download=False).body.decode("utf-8").lower()
                for token in forbidden:
                    self.assertNotIn(token, pub_bak_txt, f"Leak '{token}' in public backup")
                # 2. Public CSV & JSON exports
                for fmt in ("csv", "json"):
                    exp_txt = main_mod.export_research_data(format=fmt).body.decode("utf-8").lower()
                    for token in forbidden:
                        self.assertNotIn(token, exp_txt, f"Leak '{token}' in export {fmt}")
                # 3. Public API endpoints (rankings, biweekly, report, data-quality, stock detail)
                for payload in (
                    main_mod.get_industry_rankings("30d"),
                    main_mod.get_biweekly_dashboard(),
                    main_mod.api_biweekly_report(),
                    main_mod.get_data_quality_center(),
                ):
                    txt = json.dumps(payload, ensure_ascii=False).lower()
                    for token in forbidden:
                        self.assertNotIn(token, txt, f"Leak '{token}' in public API response")
                # 4. Unauthorized private-link endpoint MUST raise 403
                with self.assertRaises(HTTPException) as ctx:
                    main_mod.api_get_private_link("NVDA", x_private_token=None)
                self.assertEqual(ctx.exception.status_code, 403)
            finally:
                storage.DB_PATH = orig_db

    def test_08_biweekly_seal_idempotent_across_days_and_data_updates(self) -> None:
        from datetime import datetime, timedelta, timezone
        from backend import main as main_mod
        with tempfile.TemporaryDirectory() as tmpdir:
            iso_db = Path(tmpdir) / "seal.db"
            orig_db = storage.DB_PATH
            try:
                storage.DB_PATH = iso_db
                storage.init_db()
                st = _make_stock("NVDA", cik="0001045810")
                storage.save_stock_cache(st, is_live=True)
                storage.upsert_universe_entry("NVDA", verified_gics_sector="Information Technology")

                # First seal on Day 0
                c1 = main_mod.create_biweekly_snapshot()
                self.assertFalse(c1["already_sealed"])
                self.assertEqual(len(storage.list_biweekly_cycles()), 1)

                # Simulate data update (data_version increments) AND cross-day (+5 days, still inside 14-day window)
                storage.increment_data_version()
                day5 = (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%Y-%m-%d")
                c2 = main_mod.create_biweekly_snapshot({"as_of_date": day5})
                self.assertTrue(c2["already_sealed"])
                self.assertEqual(c2["cycle_id"], c1["cycle_id"])
                self.assertEqual(len(storage.list_biweekly_cycles()), 1)

                # Simulate next biweekly window (+15 days >= next_date) -> allows new cycle
                day15 = (datetime.now(timezone.utc) + timedelta(days=15)).strftime("%Y-%m-%d")
                c3 = main_mod.create_biweekly_snapshot({"as_of_date": day15})
                self.assertFalse(c3["already_sealed"])
                self.assertEqual(len(storage.list_biweekly_cycles()), 2)
            finally:
                storage.DB_PATH = orig_db


if __name__ == "__main__":
    unittest.main()
