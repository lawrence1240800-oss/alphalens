"""Comprehensive unit & isolated integration tests for AlphaLens V2 Market Cap,
Analyst Consensus, Stale Preservation, and Lawrence Screening fixes.

Run offline suite:
    ./.venv/bin/python -m unittest -v tests/test_mcap_and_consensus.py
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Optional
from unittest.mock import patch

from backend import market_data, storage
from backend.lawrence_score import compute_lawrence_score
from backend.market_cap import resolve_market_cap
from backend.valuation import compute_valuation
from backend.models import (
    CashFlowMetrics,
    EpsGrowthMetrics,
    MarketCapDetail,
    RevenueGrowthMetrics,
    RoicMetrics,
    StockMetrics,
)
from backend.sec_edgar import extract_sec_common_shares


def _make_single_class_stock(
    ticker: str = "SYNTH",
    price: float = 50.0,
    market_cap: Optional[float] = 6_000_000_000.0,
    mcap_detail: Optional[MarketCapDetail] = None,
    rev_1y: Optional[float] = 20.0,
    rev_3y: Optional[float] = 15.0,
    rev_5y: Optional[float] = 12.0,
    eps_1y: Optional[float] = 18.0,
    eps_3y: Optional[float] = 14.0,
    fcf: Optional[float] = 400_000_000.0,
    roic_3y: Optional[float] = 16.0,
    is_seed_template: bool = False,
) -> StockMetrics:
    return StockMetrics(
        ticker=ticker,
        name=f"{ticker} Synthetic Corp.",
        zh_name=f"{ticker} 測試企業",
        sector="Information Technology",
        gics_sector="Information Technology",
        industry="Software",
        price=price,
        market_cap=market_cap,
        market_cap_detail=mcap_detail,
        revenue_growth=rev_1y,
        eps_growth=eps_1y,
        roic=roic_3y,
        free_cash_flow=fcf,
        is_seed_template=is_seed_template,
        revenue_growth_detail=RevenueGrowthMetrics(
            annual_1y=rev_1y,
            cagr_3y=rev_3y,
            cagr_5y=rev_5y,
        ),
        eps_growth_detail=EpsGrowthMetrics(
            annual_1y=eps_1y,
            cagr_3y=eps_3y,
        ),
        cash_flow_detail=CashFlowMetrics(
            annual_fcf=fcf,
        ),
        roic_detail=RoicMetrics(
            latest_fy=roic_3y,
            avg_3y=roic_3y,
        ),
    )


def _score_lawrence(stock: StockMetrics):
    return compute_lawrence_score(stock, compute_valuation(stock))


class TestMarketCapAndScreening(unittest.TestCase):
    # =========================================================
    # 1. FIXED SYNTHETIC BENCHMARK ($50 x 120,000,000 = $6.00B)
    # =========================================================
    def test_01_fixed_synthetic_derived_mcap_and_8_of_8(self):
        sec_shares = {
            "value": 120_000_000,
            "as_of_date": "2026-09-30",
            "filing_date": "2026-10-28",
            "tag": "dei:EntityCommonStockSharesOutstanding",
            "unit": "shares",
            "form": "10-Q",
        }
        mc = resolve_market_cap(
            ticker="SYNTH",
            price=50.0,
            price_currency="USD",
            trading_currency="USD",
            quote_timestamp="2026-12-11T21:00:00+00:00",
            trade_date="2026-12-11",
            quote_source="Yahoo Finance (history close)",
            direct_info_mcap=None,
            direct_fast_info_mcap=None,
            sec_common_shares=sec_shares,
            is_adr=False,
            is_multi_class=False,
            splits_after_shares_date=[],
            reference_date=date(2026, 12, 13),
        )
        self.assertEqual(mc.method, "derived")
        self.assertEqual(mc.label, "推算市值")
        self.assertEqual(mc.value, 6_000_000_000.0)
        self.assertEqual(f"${mc.value / 1e9:.2f}B", "$6.00B")
        self.assertEqual(mc.price_used, 50.0)
        self.assertEqual(mc.shares_used, 120_000_000.0)
        self.assertEqual(mc.shares_unit, "shares")
        self.assertEqual(mc.shares_as_of_date, "2026-09-30")
        self.assertEqual(mc.shares_filing_date, "2026-10-28")
        self.assertEqual(mc.shares_tag, "dei:EntityCommonStockSharesOutstanding")
        self.assertEqual(mc.status, "verified")

        stock = _make_single_class_stock(market_cap=mc.value, mcap_detail=mc)
        lw = _score_lawrence(stock)
        self.assertTrue(lw.eligible)
        self.assertEqual(lw.passed_count, 8)
        self.assertEqual(lw.failed_count, 0)
        self.assertEqual(lw.insufficient_count, 0)
        self.assertEqual(lw.status_bucket, "正式合資格")

        # Remove direct mcap and valid shares -> 7 passed, 0 failed, 1 missing ("待補 1 項")
        mc_missing = resolve_market_cap(
            ticker="SYNTH",
            price=50.0,
            price_currency="USD",
            trading_currency="USD",
            quote_timestamp="2026-12-11T21:00:00+00:00",
            trade_date="2026-12-11",
            quote_source="Yahoo Finance (history close)",
            direct_info_mcap=None,
            direct_fast_info_mcap=None,
            sec_common_shares=None,
            is_adr=False,
            is_multi_class=False,
            splits_after_shares_date=[],
            reference_date=date(2026, 12, 13),
        )
        self.assertIsNone(mc_missing.value)
        self.assertEqual(mc_missing.method, "insufficient")
        stock_missing = _make_single_class_stock(market_cap=None, mcap_detail=mc_missing)
        lw_missing = _score_lawrence(stock_missing)
        self.assertFalse(lw_missing.eligible)
        self.assertEqual(lw_missing.passed_count, 7)
        self.assertEqual(lw_missing.failed_count, 0)
        self.assertEqual(lw_missing.insufficient_count, 1)
        self.assertEqual(lw_missing.status_bucket, "待核實 1 項")
        self.assertEqual(lw_missing.pending_missing_fields[0]["field"], "market_cap")

    def test_02_exact_threshold_boundaries_preserve_strict_greater_than(self):
        # Exact equality with all 8 thresholds must FAIL (original '>' operator preserved)
        mc_eq = MarketCapDetail(
            value=5_000_000_000.0,
            method="direct",
            label="直接取得市值",
            source="Yahoo Finance (fast_info)",
            status="verified",
        )
        stock_eq = _make_single_class_stock(
            market_cap=5_000_000_000.0,
            mcap_detail=mc_eq,
            rev_1y=15.0,
            rev_3y=10.0,
            rev_5y=5.0,
            eps_1y=10.0,
            eps_3y=10.0,
            fcf=0.0,
            roic_3y=10.0,
        )
        lw_eq = _score_lawrence(stock_eq)
        self.assertFalse(lw_eq.eligible)
        self.assertEqual(lw_eq.passed_count, 0)
        self.assertEqual(lw_eq.failed_count, 8)
        self.assertEqual(lw_eq.insufficient_count, 0)

        # Epsilon above all 8 thresholds must PASS
        mc_above = MarketCapDetail(
            value=5_000_000_001.0,
            method="direct",
            label="直接取得市值",
            source="Yahoo Finance (fast_info)",
            status="verified",
        )
        stock_above = _make_single_class_stock(
            market_cap=5_000_000_001.0,
            mcap_detail=mc_above,
            rev_1y=15.01,
            rev_3y=10.01,
            rev_5y=5.01,
            eps_1y=10.01,
            eps_3y=10.01,
            fcf=1.0,
            roic_3y=10.01,
        )
        lw_above = _score_lawrence(stock_above)
        self.assertTrue(lw_above.eligible)
        self.assertEqual(lw_above.passed_count, 8)

    # =========================================================
    # 2. CONTROLLED SNAPSHOT TEST (NVDA 7->8, AAPL 6->7, UNH 4->5)
    # =========================================================
    def test_03_controlled_render_snapshots_with_demo_mcap(self):
        # Snapshots strictly in-memory matching observed Render state (NO DB writes)
        nvda_before = _make_single_class_stock(
            ticker="NVDA", market_cap=None, rev_1y=65.5, rev_3y=100.0, rev_5y=66.0,
            eps_1y=66.3, eps_3y=200.0, fcf=96e9, roic_3y=68.0,
        )
        aapl_before = _make_single_class_stock(
            ticker="AAPL", market_cap=None, rev_1y=15.06, rev_3y=7.70, rev_5y=5.53,
            eps_1y=20.38, eps_3y=13.57, fcf=136e9, roic_3y=48.0,
        )
        unh_before = _make_single_class_stock(
            ticker="UNH", market_cap=None, rev_1y=11.8, rev_3y=11.4, rev_5y=11.8,
            eps_1y=-15.0, eps_3y=-4.0, fcf=16e9, roic_3y=12.5,
        )

        self.assertEqual(
            (_score_lawrence(nvda_before).passed_count, _score_lawrence(nvda_before).failed_count, _score_lawrence(nvda_before).insufficient_count),
            (7, 0, 1),
        )
        self.assertEqual(
            (_score_lawrence(aapl_before).passed_count, _score_lawrence(aapl_before).failed_count, _score_lawrence(aapl_before).insufficient_count),
            (6, 1, 1),
        )
        self.assertEqual(
            (_score_lawrence(unh_before).passed_count, _score_lawrence(unh_before).failed_count, _score_lawrence(unh_before).insufficient_count),
            (4, 3, 1),
        )

        demo_mc = MarketCapDetail(
            value=100_000_000_000.0,
            method="direct",
            label="直接取得市值",
            source="Demo Controlled Snapshot",
            status="verified",
        )
        nvda_after = nvda_before.model_copy(update={"market_cap": demo_mc.value, "market_cap_detail": demo_mc})
        aapl_after = aapl_before.model_copy(update={"market_cap": demo_mc.value, "market_cap_detail": demo_mc})
        unh_after = unh_before.model_copy(update={"market_cap": demo_mc.value, "market_cap_detail": demo_mc})

        lw_nvda = _score_lawrence(nvda_after)
        lw_aapl = _score_lawrence(aapl_after)
        lw_unh = _score_lawrence(unh_after)

        self.assertEqual(lw_nvda.passed_count, 8)
        self.assertTrue(lw_nvda.eligible)
        self.assertEqual(lw_aapl.passed_count, 7)
        self.assertEqual(lw_aapl.failed_count, 1)
        self.assertFalse(lw_aapl.eligible)
        self.assertEqual(lw_unh.passed_count, 5)
        self.assertEqual(lw_unh.failed_count, 3)
        self.assertFalse(lw_unh.eligible)

        # Unrated Catalyst/Moat stay unrated (None, NOT 0.0) & covered weight reported
        moat_dim = next(d for d in lw_nvda.dimensions if d.key == "competitive_position")
        self.assertTrue(moat_dim.unrated)
        self.assertIsNone(moat_dim.earned_points)
        self.assertLess(lw_nvda.covered_weight_pct, 100.0)
        self.assertAlmostEqual(lw_nvda.covered_weight_pct + lw_nvda.missing_weight_pct, 100.0, places=1)

    # =========================================================
    # 3. EDGE CASES: ADR, MULTI-CLASS, STALE FILING, SPLIT, UNIT ERROR
    # =========================================================
    def test_04_adr_and_multiclass_block_naive_derivation(self):
        # TSM ADR: SEC 20-F reports 25.93B ordinary shares (5x ADR count) -> MUST NOT multiply ADR price x ordinary shares
        tsm_sec_shares = {
            "value": 25_932_524_521,
            "as_of_date": "2025-12-31",
            "filing_date": "2026-04-16",
            "tag": "dei:EntityCommonStockSharesOutstanding",
            "unit": "shares",
            "form": "20-F",
        }
        mc_tsm = resolve_market_cap(
            ticker="TSM",
            price=350.0,
            price_currency="USD",
            trading_currency="USD",
            quote_timestamp="2026-12-11T21:00:00+00:00",
            trade_date="2026-12-11",
            quote_source="Yahoo Finance (history close)",
            direct_info_mcap=None,
            direct_fast_info_mcap=None,
            sec_common_shares=tsm_sec_shares,
            is_adr=True,
            is_multi_class=False,
            splits_after_shares_date=[],
            reference_date=date(2026, 12, 13),
        )
        self.assertIsNone(mc_tsm.value)
        self.assertEqual(mc_tsm.method, "insufficient")
        self.assertIn("ADR", mc_tsm.failure_reason or "")

        # Multi-class GOOGL without direct mcap -> blocked with clear reason
        mc_googl = resolve_market_cap(
            ticker="GOOGL",
            price=320.0,
            price_currency="USD",
            trading_currency="USD",
            quote_timestamp="2026-12-11T21:00:00+00:00",
            trade_date="2026-12-11",
            quote_source="Yahoo Finance (history close)",
            direct_info_mcap=None,
            direct_fast_info_mcap=None,
            sec_common_shares={"value": 5_800_000_000, "as_of_date": "2026-10-20", "filing_date": "2026-10-28", "tag": "dei:EntityCommonStockSharesOutstanding", "unit": "shares"},
            is_adr=False,
            is_multi_class=True,
            splits_after_shares_date=[],
            reference_date=date(2026, 12, 13),
        )
        self.assertIsNone(mc_googl.value)
        self.assertIn("多股類", mc_googl.failure_reason or "")

        # Multi-class WITH direct issuer Market Cap -> accepted
        mc_googl_direct = resolve_market_cap(
            ticker="GOOGL",
            price=320.0,
            price_currency="USD",
            trading_currency="USD",
            quote_timestamp="2026-12-11T21:00:00+00:00",
            trade_date="2026-12-11",
            quote_source="Yahoo Finance (fast_info)",
            direct_info_mcap=None,
            direct_fast_info_mcap=3_850_000_000_000.0,
            sec_common_shares=None,
            is_adr=False,
            is_multi_class=True,
            splits_after_shares_date=[],
            reference_date=date(2026, 12, 13),
        )
        self.assertEqual(mc_googl_direct.method, "direct")
        self.assertEqual(mc_googl_direct.value, 3_850_000_000_000.0)

    def test_05_stale_filing_date_mismatch_and_post_filing_split(self):
        # Filing > 400 days old (e.g. 2011) rejected
        mc_old = resolve_market_cap(
            ticker="OLDCO",
            price=100.0,
            price_currency="USD",
            trading_currency="USD",
            quote_timestamp="2026-12-11T21:00:00+00:00",
            trade_date="2026-12-11",
            quote_source="Yahoo Finance (history close)",
            direct_info_mcap=None,
            direct_fast_info_mcap=None,
            sec_common_shares={"value": 100_000_000, "as_of_date": "2011-02-15", "filing_date": "2011-03-01", "tag": "dei:EntityCommonStockSharesOutstanding", "unit": "shares"},
            is_adr=False,
            is_multi_class=False,
            splits_after_shares_date=[],
            reference_date=date(2026, 12, 13),
        )
        self.assertIsNone(mc_old.value)
        self.assertIn("過舊", mc_old.failure_reason or "")

        # Post-filing stock split rejected
        mc_split = resolve_market_cap(
            ticker="SPLITCO",
            price=50.0,
            price_currency="USD",
            trading_currency="USD",
            quote_timestamp="2026-12-11T21:00:00+00:00",
            trade_date="2026-12-11",
            quote_source="Yahoo Finance (history close)",
            direct_info_mcap=None,
            direct_fast_info_mcap=None,
            sec_common_shares={"value": 120_000_000, "as_of_date": "2026-09-30", "filing_date": "2026-10-28", "tag": "dei:EntityCommonStockSharesOutstanding", "unit": "shares"},
            is_adr=False,
            is_multi_class=False,
            splits_after_shares_date=[{"date": "2026-11-15", "ratio": 10.0}],
            reference_date=date(2026, 12, 13),
        )
        self.assertIsNone(mc_split.value)
        self.assertIn("拆分", mc_split.failure_reason or "")

        # SEC unit-scaling error (>50x vs diluted ref) flagged by extract_sec_common_shares
        # AND rejected by resolve_market_cap!
        bad_facts = {
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "units": {
                        "shares": [
                            {"val": 120_000, "end": "2026-09-30", "filed": "2026-10-28", "form": "10-Q"}
                        ]
                    }
                }
            }
        }
        extracted = extract_sec_common_shares(bad_facts, diluted_ref=120_000_000.0)
        self.assertIsNotNone(extracted)
        self.assertIsNotNone(extracted.get("unit_error_flag"))
        mc_unit_err = resolve_market_cap(
            ticker="UNITCO",
            price=50.0,
            price_currency="USD",
            trading_currency="USD",
            quote_timestamp="2026-12-11T21:00:00+00:00",
            trade_date="2026-12-11",
            quote_source="Yahoo Finance (history close)",
            direct_info_mcap=None,
            direct_fast_info_mcap=None,
            sec_common_shares=extracted,
            is_adr=False,
            is_multi_class=False,
            splits_after_shares_date=[],
            reference_date=date(2026, 12, 13),
        )
        self.assertIsNone(mc_unit_err.value)
        self.assertIn("單位異常", mc_unit_err.failure_reason or "")

    def test_06_rate_limit_429_retry_and_stale_preservation_across_restart(self):
        # Rate limit retry succeeds on 3rd attempt
        attempts = {"n": 0}
        def flaky():
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise RuntimeError("HTTP 429 Too Many Requests")
            return {"ok": True}

        val, ftype, err = market_data._retry_call(flaky, retries=2, base_delay=0.01)
        self.assertEqual(val, {"ok": True})
        self.assertIsNone(ftype)
        self.assertEqual(attempts["n"], 3)

        # Persistent 429 classified as rate_limited
        def always_429():
            raise RuntimeError("429 Too Many Requests")
        val2, ftype2, err2 = market_data._retry_call(always_429, retries=1, base_delay=0.01)
        self.assertIsNone(val2)
        self.assertEqual(ftype2, "rate_limited")

        # Isolated SQLite restart + stale preservation + seed template blocking
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = Path(tmpdir) / "test_alphalens.db"
            with patch.object(storage, "DB_PATH", tmp_db):
                storage.init_db()
                live_stock = _make_single_class_stock(
                    ticker="LIVECO",
                    price=100.0,
                    market_cap=50_000_000_000.0,
                    mcap_detail=MarketCapDetail(
                        value=50_000_000_000.0,
                        method="direct",
                        label="直接取得市值",
                        source="Yahoo Finance (fast_info)",
                        status="verified",
                    ),
                )
                storage.save_stock_cache(live_stock, is_live=True)

                # Simulate process restart: reload fresh from SQLite
                reloaded_entry = storage.load_cached_stock("LIVECO")
                self.assertIsNotNone(reloaded_entry)
                self.assertTrue(reloaded_entry["is_live"])
                reloaded = reloaded_entry["stock"]
                self.assertEqual(reloaded.market_cap, 50_000_000_000.0)

                # Next refresh returns empty mcap & no shares -> stale live value preserved for display,
                # BUT blocked from passing Lawrence hard screening Rule 1
                stale_mc = resolve_market_cap(
                    ticker="LIVECO",
                    price=100.0,
                    price_currency="USD",
                    trading_currency="USD",
                    quote_timestamp="2026-12-13T12:00:00+00:00",
                    trade_date="2026-12-11",
                    quote_source="Yahoo Finance",
                    direct_info_mcap=None,
                    direct_fast_info_mcap=None,
                    sec_common_shares=None,
                    is_adr=False,
                    is_multi_class=False,
                    splits_after_shares_date=[],
                    prev_live_mcap=reloaded.market_cap,
                    prev_live_mcap_detail=reloaded.market_cap_detail,
                    prev_live_updated_at=reloaded.updated_at,
                    reference_date=date(2026, 12, 13),
                )
                self.assertTrue(stale_mc.stale)
                self.assertEqual(stale_mc.method, "stale")
                self.assertEqual(stale_mc.value, 50_000_000_000.0)

                stale_stock = reloaded.model_copy(update={"market_cap": stale_mc.value, "market_cap_detail": stale_mc})
                lw_stale = _score_lawrence(stale_stock)
                self.assertFalse(lw_stale.eligible)
                self.assertEqual(lw_stale.passed_count, 7)
                self.assertEqual(lw_stale.insufficient_count, 1)

        # Preloaded FY2024 seed template MUST NOT pass hard screening Rule 1
        seed_stock = _make_single_class_stock(
            ticker="SEEDCO",
            market_cap=3_500_000_000_000.0,
            mcap_detail=MarketCapDetail(
                value=3_500_000_000_000.0,
                method="seed_template",
                label="預載樣板市值（待同步）",
                source="預載基準樣板",
                status="recheck",
                stale=True,
            ),
            is_seed_template=True,
        )
        lw_seed = _score_lawrence(seed_stock)
        self.assertFalse(lw_seed.eligible)
        self.assertEqual(lw_seed.screening_rules[0].status, "insufficient")

    def test_07_analyst_revision_zero_negative_and_cross_zero_guards(self):
        pct_ok, note_ok = market_data._safe_revision_pct(10.5, 10.0)
        self.assertAlmostEqual(pct_ok, 5.0, places=2)
        self.assertIsNone(note_ok)

        pct_zero, note_zero = market_data._safe_revision_pct(1.0, 0.0)
        self.assertIsNone(pct_zero)
        self.assertIn("N/M", note_zero or "")

        pct_neg, note_neg = market_data._safe_revision_pct(-0.5, -1.0)
        self.assertIsNone(pct_neg)
        self.assertIn("N/M", note_neg or "")

        pct_cross, note_cross = market_data._safe_revision_pct(0.8, -0.4)
        self.assertIsNone(pct_cross)
        self.assertIn("N/M", note_cross or "")


if __name__ == "__main__":
    unittest.main()
