"""Isolated Live Verification Runner for AlphaLens V2.

Uses a temporary SQLite database (NEVER modifies real data/alphalens.db).
Tests:
1. Real live fetch across key universe tickers (NVDA, AAPL, UNH, XOM, TSM, GOOGL, BRK-B, MSFT, AVGO, MA)
   plus a brand-new ordinary US stock NOT in SEED_STOCKS (ADBE) from a blank record.
2. Simulated Render-like quoteSummary+fast_info outage (empty info & failing fast_info) on live SEC EDGAR + history
   to verify single-class verified derivation vs ADR / multi-class guardrails.
3. Full 24-stock universe live sync on isolated temp DB + GICS Industry Top 10 summary.

Run:
    ./.venv/bin/python tests/run_live_verification.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import main as app_main
from backend import market_data, storage
from backend.seed_data import SEED_STOCKS


def fmt_b(v):
    if v is None:
        return "NULL"
    if abs(v) >= 1e12:
        return f"${v / 1e12:.2f}T"
    if abs(v) >= 1e9:
        return f"${v / 1e9:.2f}B"
    return f"${v / 1e6:.1f}M"


def main() -> None:
    new_ticker = "ADBE"
    assert new_ticker not in SEED_STOCKS, f"{new_ticker} already in SEED_STOCKS!"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "live_verify.db"
        with patch.object(storage, "DB_PATH", tmp_db):
            storage.init_db()

            print("=== 1. REAL LIVE FETCH: KEY TICKERS + NEW ORDINARY STOCK (ADBE) ===")
            key_tickers = ["NVDA", "AAPL", "UNH", "XOM", "TSM", "GOOGL", "BRK-B", "MSFT", "AVGO", "MA", new_ticker]
            live_rows = []
            for sym in key_tickers:
                st = market_data.get_stock(sym, refresh=True)
                an = app_main._analyze(st)
                mc = st.market_cap_detail
                ar = st.analyst_revisions
                row = {
                    "ticker": sym,
                    "is_new": sym == new_ticker,
                    "price": st.price,
                    "trade_date": st.trade_date,
                    "mcap": fmt_b(st.market_cap),
                    "mcap_method": mc.method if mc else "none",
                    "mcap_label": mc.label if mc else "none",
                    "mcap_source": mc.source if mc else "none",
                    "mcap_reason": mc.failure_reason if mc else None,
                    "sec_verified": an.quality.sec_verified,
                    "sec_fy": an.quality.sec_latest_fy,
                    "eps_0y": ar.current_estimate if ar else None,
                    "eps_next_y": ar.next_fy_eps if ar else None,
                    "rev_30d": ar.rev_30d_pct if ar else None,
                    "fwd_pe": st.forward_pe,
                    "peg": st.peg_detail.forward_peg if st.peg_detail else None,
                    "lawrence_pass": f"{an.lawrence.passed_count}通/{an.lawrence.failed_count}未達/{an.lawrence.insufficient_count}缺",
                    "lawrence_bucket": an.lawrence.status_bucket,
                    "lawrence_score": f"{an.lawrence.total_score}/{an.lawrence.max_available_score} ({an.lawrence.covered_weight_pct}%)",
                    "completeness": an.data_quality.completeness_pct,
                }
                live_rows.append(row)
                print(json.dumps(row, ensure_ascii=False))

            print("\n=== 2. SIMULATED RENDER CLOUD OUTAGE (Yahoo quoteSummary={} & fast_info=ERR) ===")
            # Test that when Yahoo info={} and fast_info fails (exact Render failure mode),
            # single-class ordinary stocks (NVDA, AAPL, UNH, XOM, ADBE) derive verified mcap via SEC shares,
            # while ADR (TSM) and multi-class (GOOGL, BRK-B) stay NULL with explicit reason.
            import yfinance as yf
            orig_ticker_cls = yf.Ticker

            class OutageTicker:
                def __init__(self, sym):
                    self._real = orig_ticker_cls(sym)
                @property
                def info(self):
                    return {}
                @property
                def fast_info(self):
                    raise RuntimeError("429 Too Many Requests (simulated Render IP block)")
                @property
                def splits(self):
                    return self._real.splits
                @property
                def earnings_estimate(self):
                    return None
                @property
                def revenue_estimate(self):
                    return None
                @property
                def eps_trend(self):
                    return None
                @property
                def eps_revisions(self):
                    return None
                @property
                def financials(self):
                    return self._real.financials
                @property
                def balance_sheet(self):
                    return self._real.balance_sheet
                @property
                def cashflow(self):
                    return self._real.cashflow
                def history(self, *a, **kw):
                    return self._real.history(*a, **kw)

            # Use a fresh temp DB for outage simulation so stale cache doesn't mask derivation
            tmp_db_outage = Path(tmpdir) / "outage_verify.db"
            with patch.object(storage, "DB_PATH", tmp_db_outage):
                storage.init_db()
                with patch.object(yf, "Ticker", OutageTicker):
                    for sym in ["NVDA", "AAPL", "UNH", "XOM", "TSM", "GOOGL", "BRK-B", new_ticker]:
                        st = market_data.get_stock(sym, refresh=True)
                        an = app_main._analyze(st)
                        mc = st.market_cap_detail
                        print(json.dumps({
                            "ticker": sym,
                            "price": st.price,
                            "trade_date": st.trade_date,
                            "mcap": fmt_b(st.market_cap),
                            "method": mc.method if mc else None,
                            "label": mc.label if mc else None,
                            "shares_tag": mc.shares_tag if mc else None,
                            "shares_as_of": mc.shares_as_of_date if mc else None,
                            "failure_reason": mc.failure_reason if mc else None,
                            "lawrence": f"{an.lawrence.passed_count}通/{an.lawrence.failed_count}未達/{an.lawrence.insufficient_count}缺 ({an.lawrence.status_bucket})",
                        }, ensure_ascii=False))

            print("\n=== 3. FULL 24-STOCK UNIVERSE SYNC + INDUSTRY TOP 10 CHECK ===")
            all_24 = list(SEED_STOCKS.keys())
            succeeded, failed = market_data.refresh_universe(tickers=all_24, max_workers=2)
            print(f"Synced: {len(succeeded)}/{len(all_24)}, failed={failed}")
            rankings = app_main.get_industry_rankings("30d")
            dq = app_main.get_data_quality_center()
            total_elig = sum(s["eligible_count"] for s in rankings["sectors"])
            total_pend1 = sum(s["pending_one_count"] for s in rankings["sectors"])
            print(f"Avg completeness: {dq['avg_completeness_pct']}% | Status counts: {dq['status_counts']}")
            print(f"Total 8/8 Eligible: {total_elig} | Pending-1: {total_pend1} | Unlock impact: {rankings['unlock_impact']}")
            for sec in rankings["sectors"]:
                if sec["eligible_count"] > 0 or sec["pending_one_count"] > 0:
                    top_syms = [f"{r['ticker']}({r['lawrence_score']}/{r['lawrence_max_available']})" for r in sec["top10"]]
                    p1_syms = [r["ticker"] for r in sec["pending_one"]]
                    print(f"  {sec['sector']}: Top10={top_syms} | Pending1={p1_syms}")


if __name__ == "__main__":
    main()
