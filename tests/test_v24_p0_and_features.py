from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from backend import main as main_mod
from backend import storage
from backend.ai_research import generate_ai_research_suggestion
from backend.fundamental_monitor import (
    compute_fundamental_changes,
    deduplicate_company_rankings,
    detect_fundamental_red_flags,
)
from backend.lawrence_score import LAWRENCE_CONFIG, compute_lawrence_score
from backend.models import (
    AnalystRevisionData,
    CashFlowMetrics,
    DataQualitySummary,
    EpsGrowthMetrics,
    HistoricalYear,
    MarketCapDetail,
    QualityDiagnostics,
    QuarterlyPeriod,
    RevenueGrowthMetrics,
    RoicMetrics,
    ShareholderReturnMetrics,
    StockMetrics,
)
from backend.scoring import PILLAR_WEIGHTS
from backend.valuation import compute_valuation


def _make_stock(
    ticker: str,
    *,
    name: str = "Test Corp",
    sector: str = "Information Technology",
    cik: str = "0001234567",
    eps_3y: float | None = 22.0,
    eps_3y_note: str | None = None,
    eps_1y: float | None = 18.0,
    eps_1y_note: str | None = None,
    ocf: float = 12_000_000_000.0,
    capex: float = 2_000_000_000.0,
    levered_fcf: float = 4_500_000_000.0,
    roic_3y: float | None = 18.5,
    historical: list[HistoricalYear] | None = None,
    quarterly: list[QuarterlyPeriod] | None = None,
    rev_30d: float | None = 2.5,
    dilution_1y: float | None = -1.2,
) -> StockMetrics:
    hist = historical or [
        HistoricalYear(year="2022", revenue=10e9, gross_margin=60.0, operating_margin=28.0, net_income=2.2e9, eps=2.0, operating_cash_flow=8e9, capex=1.5e9, free_cash_flow=6.5e9, total_debt=5e9, stockholders_equity=15e9, debt_to_equity=0.33, shares_diluted=1.0e9),
        HistoricalYear(year="2023", revenue=12e9, gross_margin=61.0, operating_margin=29.0, net_income=2.7e9, eps=2.4, operating_cash_flow=9e9, capex=1.7e9, free_cash_flow=7.3e9, total_debt=5.2e9, stockholders_equity=17e9, debt_to_equity=0.31, shares_diluted=0.99e9),
        HistoricalYear(year="2024", revenue=14.5e9, gross_margin=62.0, operating_margin=30.0, net_income=3.3e9, eps=3.0, operating_cash_flow=10.5e9, capex=1.8e9, free_cash_flow=8.7e9, total_debt=5.4e9, stockholders_equity=19e9, debt_to_equity=0.28, shares_diluted=0.98e9),
        HistoricalYear(year="2025", revenue=18e9, gross_margin=63.0, operating_margin=31.0, net_income=4.1e9, eps=3.6, operating_cash_flow=ocf, capex=capex, free_cash_flow=ocf - capex, total_debt=5.5e9, stockholders_equity=22e9, debt_to_equity=0.25, shares_diluted=0.97e9),
    ]
    return StockMetrics(
        ticker=ticker,
        name=name,
        sector=sector,
        gics_sector=sector,
        price=150.0,
        market_cap=150_000_000_000.0,
        market_cap_detail=MarketCapDetail(value=150e9, method="direct", label="即時核實", source="Yahoo", status="verified", stale=False),
        pe_ratio=28.0,
        forward_pe=24.0,
        roe=22.0,
        roa=14.0,
        roic=roic_3y,
        gross_margin=63.0,
        operating_margin=31.0,
        net_margin=22.8,
        revenue_growth=24.1,
        eps_growth=eps_1y,
        debt_to_equity=0.25,
        current_ratio=2.1,
        free_cash_flow=ocf - capex,
        historical=hist,
        quarterly=quarterly or [],
        revenue_growth_detail=RevenueGrowthMetrics(annual_1y=24.1, cagr_3y=21.6, cagr_5y=16.0, forward_growth=18.0),
        eps_growth_detail=EpsGrowthMetrics(
            annual_1y=eps_1y,
            cagr_3y=eps_3y,
            annual_1y_note=eps_1y_note,
            cagr_3y_note=eps_3y_note,
            forward_growth=20.0,
        ),
        cash_flow_detail=CashFlowMetrics(
            annual_fcf=ocf - capex,
            annual_ocf=ocf,
            annual_capex=capex,
            levered_fcf=levered_fcf,
            fcf_margin=32.0,
            fcf_yield=4.2,
            fcf_3y_trend="持續成長",
        ),
        roic_detail=RoicMetrics(latest_fy=roic_3y, avg_3y=roic_3y, avg_5y=roic_3y, wacc=9.0, status="優異"),
        shareholder_detail=ShareholderReturnMetrics(dividend_yield=0.5, net_buyback_yield=1.8, total_shareholder_yield=2.3, share_dilution_1y=dilution_1y),
        analyst_revisions=AnalystRevisionData(
            current_estimate=4.2,
            rev_30d_pct=rev_30d,
            num_analysts=28,
            up_30d=12 if (rev_30d or 0) >= 0 else 2,
            down_30d=2 if (rev_30d or 0) >= 0 else 14,
            forward_revenue_growth=18.0,
            forward_eps_growth=20.0,
            stale=False,
        ),
        quality=QualityDiagnostics(roic=roic_3y, roic_3y_avg=roic_3y, f_score=8, f_score_max=9, sec_cik=cik, sec_latest_fy="2025", sec_verified=True),
        data_quality=DataQualitySummary(
            completeness_pct=100.0,
            verified_count=12,
            discrepancy_count=1,
            discrepancies=["FCF 口徑差異：標準年度 FCF ($10.0B) vs Yahoo Levered FCF ($4.5B)"],
            overall_status="discrepancy",
        ),
        data_source="SEC EDGAR 官方財報 + Yahoo 市場數據",
        updated_at="2026-12-14T00:00:00+00:00",
    )


class TestV24P0FixesAndFeatures(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = storage.DB_PATH
        self._orig_url = os.environ.pop("DATABASE_URL", None)
        storage.DB_PATH = Path(self._tmp.name) / "test_v24.db"
        storage.init_db()

    def tearDown(self) -> None:
        storage.DB_PATH = self._orig_db
        if self._orig_url is not None:
            os.environ["DATABASE_URL"] = self._orig_url
        self._tmp.cleanup()

    def test_p0_1_eps_turnaround_classification_not_missing(self) -> None:
        hist_turn = [
            HistoricalYear(year="2022", revenue=10e9, eps=-0.85, operating_cash_flow=2e9, capex=1e9, free_cash_flow=1e9),
            HistoricalYear(year="2023", revenue=12e9, eps=0.40, operating_cash_flow=3e9, capex=1e9, free_cash_flow=2e9),
            HistoricalYear(year="2024", revenue=15e9, eps=1.20, operating_cash_flow=4e9, capex=1e9, free_cash_flow=3e9),
            HistoricalYear(year="2025", revenue=19e9, eps=2.50, operating_cash_flow=5e9, capex=1e9, free_cash_flow=4e9),
        ]
        st = _make_stock(
            "TURN",
            eps_3y=None,
            eps_3y_note="N/M（基期為負，虧轉盈）",
            historical=hist_turn,
        )
        analysis = main_mod._analyze(st)
        self.assertTrue(analysis.lawrence.is_turnaround)
        self.assertEqual(analysis.lawrence.turnaround_count, 1)
        self.assertEqual(analysis.lawrence.insufficient_count, 0)
        self.assertEqual(analysis.lawrence.screen_coverage_pct, 100.0)
        self.assertEqual(analysis.lawrence.status_bucket, "Turnaround 觀察（待覆核）")
        r_eps3 = next(r for r in analysis.lawrence.screening_rules if r.key == "eps_cagr_3y")
        self.assertEqual(r_eps3.status, "not_meaningful")
        self.assertEqual(r_eps3.nm_subtype, "turnaround")
        self.assertIn("Turnaround", r_eps3.formatted_value)

    def test_p0_2_separate_data_completeness_and_screen_coverage(self) -> None:
        st = _make_stock("MISSROIC", roic_3y=None)
        analysis = main_mod._analyze(st)
        self.assertEqual(analysis.lawrence.insufficient_count, 1)
        self.assertEqual(analysis.lawrence.screen_covered_count, 7)
        self.assertEqual(analysis.data_quality.screen_coverage_pct, 87.5)
        self.assertIn("ROIC 3 年平均", analysis.data_quality.screen_missing_fields)
        # General completeness_pct and screen_coverage_pct are distinct fields
        self.assertNotEqual(analysis.data_quality.completeness_pct, analysis.data_quality.screen_coverage_pct)

    def test_p0_3_duplicate_company_goog_googl_single_rank(self) -> None:
        googl = _make_stock("GOOGL", name="Alphabet Inc. Class A", sector="Communication Services", cik="0001652044")
        goog = _make_stock("GOOG", name="Alphabet Inc. Class C", sector="Communication Services", cik="0001652044")
        storage.save_stock_cache(googl, is_live=True)
        storage.save_stock_cache(goog, is_live=True)
        storage.upsert_universe_entry("GOOGL", verified_gics_sector="Communication Services")
        storage.upsert_universe_entry("GOOG", verified_gics_sector="Communication Services")

        rankings = main_mod.get_industry_rankings("30d")
        comm = next(s for s in rankings["sectors"] if s["sector"] == "Communication Services")
        self.assertEqual(len(comm["top10"]), 1)
        self.assertEqual(comm["top10"][0]["ticker"], "GOOG")
        self.assertEqual(comm["top10"][0]["merged_tickers"], ["GOOGL"])
        self.assertEqual(len(rankings["deduplicated_duplicates"]), 1)

    def test_p0_4_persistent_storage_and_backup_restore_roundtrip(self) -> None:
        st = _make_stock("NVDA", name="NVIDIA")
        storage.save_stock_cache(st, is_live=True)
        storage.upsert_universe_entry("NVDA", verified_gics_sector="Information Technology")
        storage.upsert_research_note("NVDA", status="已完成", catalyst_score=9.0, catalyst_note="Blackwell ramp", moat_score=9.5, moat_note="CUDA ecosystem")

        vdata = main_mod.api_storage_verify_roundtrip()
        self.assertTrue(vdata["write_read_ok"])
        self.assertTrue(vdata["backup_restore_roundtrip_ok"])
        self.assertTrue(vdata["redeploy_safe"])

        # Export full backup, simulate fresh redeploy empty DB, restore & verify exact data intact
        bak_resp = main_mod.api_export_full_backup(download=False)
        backup = json.loads(bak_resp.body.decode("utf-8"))
        self.assertIn("checksum_sha256", backup)

        # Simulate wiped container DB after redeploy
        storage.DB_PATH = Path(self._tmp.name) / "redeployed_empty.db"
        storage.init_db()
        self.assertEqual(len(storage.load_all_cached_stocks()), 0)

        restore_res = main_mod.api_restore_full_backup({"backup": backup, "mode": "replace"})
        self.assertTrue(restore_res["restored"])
        self.assertEqual(storage.get_research_note("NVDA")["catalyst_score"], 9.0)
        self.assertIn("NVDA", storage.load_all_cached_stocks())

    def test_p0_5_unified_annual_fcf_ocf_minus_capex_clears_vendor_noise(self) -> None:
        st = _make_stock("FCFTEST", ocf=15e9, capex=3e9, levered_fcf=2e9)
        # Deliberately pass mismatched annual_fcf to verify unified recomputation OCF - CapEx = 12B
        st.cash_flow_detail.annual_fcf = 9.9e9
        analysis = main_mod._analyze(st)
        self.assertEqual(analysis.free_cash_flow, 12e9)
        self.assertEqual(analysis.cash_flow_detail.annual_fcf, 12e9)
        self.assertEqual(analysis.cash_flow_detail.fcf_basis, "年度標準 FCF (OCF − CapEx)")
        self.assertEqual(len([d for d in analysis.data_quality.discrepancies if "FCF" in d]), 0)
        self.assertNotEqual(analysis.data_quality.overall_status, "discrepancy")

    def test_f1_ai_research_assistant_structured_fields_and_confirmation_gate(self) -> None:
        st = _make_stock("NVDA", name="NVIDIA")
        storage.save_stock_cache(st, is_live=True)
        storage.upsert_universe_entry("NVDA", verified_gics_sector="Information Technology")

        analysis = main_mod._analyze(st)
        before_score = analysis.lawrence.total_score

        sug = generate_ai_research_suggestion(analysis)
        self.assertEqual(sug.status, "suggested")
        self.assertTrue(0.0 <= sug.suggested_catalyst_score <= 10.0)
        self.assertTrue(0.0 <= sug.suggested_moat_score <= 10.0)
        self.assertGreater(len(sug.growth_drivers), 0)
        self.assertGreater(len(sug.potential_risks), 0)
        self.assertGreater(len(sug.sources_checked), 0)

        # Saving suggestion MUST NOT change formal Lawrence score
        storage.save_ai_suggestion("NVDA", sug.model_dump())
        after_sug = main_mod._analyze(st)
        self.assertEqual(after_sug.lawrence.total_score, before_score)

        # Only explicit user confirmation applies it into 100-pt framework
        conf = main_mod.api_ai_research_confirm("NVDA", {"catalyst_score": 8.5, "moat_score": 9.0})
        self.assertEqual(conf["ai_suggestion"]["status"], "confirmed")
        after_conf = main_mod._analyze(st)
        self.assertGreater(after_conf.lawrence.total_score, before_score)

    def test_f2_fundamental_change_monitor(self) -> None:
        nvda = _make_stock("NVDA", name="NVIDIA", cik="0001045810", rev_30d=4.5)
        msft = _make_stock("MSFT", name="Microsoft", cik="0000789019", ocf=4e9, capex=5e9, rev_30d=-4.0)
        an_nvda = main_mod._analyze(nvda)
        an_msft = main_mod._analyze(msft)
        prev_snaps = {
            "NVDA": {
                "ticker": "NVDA",
                "eligible": 1,
                "lawrence_score": round(an_nvda.lawrence.total_score - 6.0, 1),
                "alphalens_score": 80.0,
                "growth_score": 16.0,
                "quality_score": 20.0,
                "valuation_score": 10.0,
                "revision_score": 3.0,
                "moat_score": 0.0,
            },
            "MSFT": {
                "ticker": "MSFT",
                "eligible": 1,
                "lawrence_score": round(an_msft.lawrence.total_score + 5.0, 1),
                "alphalens_score": 82.0,
                "growth_score": 18.0,
                "quality_score": 22.0,
                "valuation_score": 10.0,
                "revision_score": 8.0,
                "moat_score": 0.0,
            },
        }
        res = compute_fundamental_changes([an_nvda, an_msft], prev_snaps, baseline_cycle={"cycle_id": "CYCLE-TEST-1"})
        self.assertEqual(res["improved_count"], 1)
        self.assertEqual(res["deteriorated_count"], 1)
        self.assertEqual(res["top_improvers"][0]["ticker"], "NVDA")
        self.assertGreater(res["top_improvers"][0]["delta"], 5.0)
        self.assertEqual(res["top_deteriorators"][0]["ticker"], "MSFT")
        self.assertLess(res["top_deteriorators"][0]["delta"], -4.0)

    def test_f3_all_six_red_flags_and_weights_unchanged(self) -> None:
        # Construct 8 quarters with 2 consecutive YoY revenue decelerations + 3 declining gross margins
        qtrs = [
            QuarterlyPeriod(period="2024-Q1", end_date="2024-03-31", revenue=100, gross_margin=55.0),
            QuarterlyPeriod(period="2024-Q2", end_date="2024-06-30", revenue=100, gross_margin=54.0),
            QuarterlyPeriod(period="2024-Q3", end_date="2024-09-30", revenue=100, gross_margin=53.0),
            QuarterlyPeriod(period="2024-Q4", end_date="2024-12-31", revenue=100, gross_margin=52.0),
            QuarterlyPeriod(period="2025-Q1", end_date="2025-03-31", revenue=130, gross_margin=52.0),  # +30% YoY
            QuarterlyPeriod(period="2025-Q2", end_date="2025-06-30", revenue=120, gross_margin=49.0),  # +20% YoY
            QuarterlyPeriod(period="2025-Q3", end_date="2025-09-30", revenue=110, gross_margin=46.0),  # +10% YoY
        ]
        hist_rf = [
            HistoricalYear(year="2024", revenue=400e6, gross_margin=53.0, operating_cash_flow=80e6, capex=20e6, free_cash_flow=60e6, total_debt=100e6, stockholders_equity=200e6, debt_to_equity=0.5, shares_diluted=100e6),
            HistoricalYear(year="2025", revenue=460e6, gross_margin=48.0, operating_cash_flow=20e6, capex=50e6, free_cash_flow=-30e6, total_debt=180e6, stockholders_equity=150e6, debt_to_equity=1.2, shares_diluted=107e6),
        ]
        st = _make_stock(
            "RFTEST",
            ocf=20e6,
            capex=50e6,
            historical=hist_rf,
            quarterly=qtrs,
            rev_30d=-4.5,
            dilution_1y=7.0,
        )
        flags = detect_fundamental_red_flags(st)
        keys = {f.key for f in flags}
        self.assertEqual(
            keys,
            {
                "rev_growth_decel_2q",
                "gross_margin_declining",
                "eps_revision_down",
                "fcf_positive_to_negative",
                "debt_surge",
                "share_dilution",
            },
        )
        # Strictly verify original scoring weights were NOT modified
        self.assertEqual(PILLAR_WEIGHTS, {"profitability": 0.28, "growth": 0.24, "valuation": 0.20, "health": 0.16, "shareholder": 0.12})
        self.assertEqual(LAWRENCE_CONFIG["weights"], {"growth": 25.0, "quality": 25.0, "valuation": 20.0, "revision_catalyst": 20.0, "competitive_position": 10.0})

    def test_f4_one_click_biweekly_report_endpoints(self) -> None:
        for sym, sec, cik in [
            ("NVDA", "Information Technology", "0001045810"),
            ("GOOGL", "Communication Services", "0001652044"),
            ("GOOG", "Communication Services", "0001652044"),
        ]:
            st = _make_stock(sym, name=sym, sector=sec, cik=cik)
            storage.save_stock_cache(st, is_live=True)
            storage.upsert_universe_entry(sym, verified_gics_sector=sec)

        rep = main_mod.api_biweekly_report()
        self.assertEqual(rep["unique_company_count"], 2)
        self.assertEqual(len(rep["sector_top10"]), 11)
        self.assertGreater(len(rep["top_10_deep_dive"]), 0)
        self.assertIn("pending_reviews", rep)

        r_md = main_mod.api_export_biweekly_report(format="markdown")
        md_text = r_md.body.decode("utf-8")
        self.assertIn("# AlphaLens 雙週美股基本面研究報告", md_text)
        self.assertIn("最值得深入研究嘅 10 隻股票", md_text)
        self.assertIn("尚待覆核事項", md_text)


if __name__ == "__main__":
    unittest.main()
