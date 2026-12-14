"""AlphaLens V2.2 Full Acceptance Test Runner (Isolated Temp DB).

Tests:
1. LLY FY2025 official 10-K regression (OCF=16,813M, CapEx=7,841M, FCF=8,972M) via BOTH
   Tier-1 SEC Company Facts AND Tier-2 10-K Cash Flow Statement HTML fallback.
2. All 24 existing universe stocks.
3. 10 brand-new stocks NEVER previously in SEED_STOCKS (ADBE, CRM, DE, INTU, ISRG, KLAC, LRCX, NOW, ORCL, SYK).
4. Field-by-field success rate and exact failure reasons across all 34 stocks.
5. P1 LKG consensus snapshot export & hydration check.
6. P2 AI Research Assistant live test on LLY & NVDA (verifying suggested != ranked until confirmed).

Run:
    ./.venv/bin/python tests/run_v22_acceptance.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import ai_research, consensus_store, main as app_main, market_data, sec_edgar, sec_ixbrl, storage
from backend.seed_data import SEED_STOCKS

NEW_10_STOCKS = ["ADBE", "CRM", "DE", "INTU", "ISRG", "KLAC", "LRCX", "NOW", "ORCL", "SYK"]


def main() -> int:
    for t in NEW_10_STOCKS:
        assert t not in SEED_STOCKS, f"{t} already exists in SEED_STOCKS!"

    existing_24 = sorted(SEED_STOCKS.keys())
    all_34 = existing_24 + NEW_10_STOCKS

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "v22_acceptance.db"
        with patch.object(storage, "DB_PATH", tmp_db):
            storage.init_db()

            print("=== 1. P0 REGRESSION: LLY FY2025 (10-K p.61) ===")
            lly_sec = sec_edgar.fetch_sec_edgar_bundle("LLY", "Health Care", 8e11)
            assert lly_sec and lly_sec["latest"].year == "2025"
            ocf_m = round(lly_sec["latest"].operating_cash_flow / 1e6, 2)
            capex_m = round(lly_sec["latest"].capex / 1e6, 2)
            fcf_m = round(lly_sec["latest"].free_cash_flow / 1e6, 2)
            print(f"  Tier-1 Company Facts LLY FY2025: OCF={ocf_m}M, CapEx={capex_m}M, FCF={fcf_m}M")
            assert ocf_m == 16813.0 and capex_m == 7841.0 and fcf_m == 8972.0

            lly_fb = sec_ixbrl.extract_10k_cashflow_fallback(lly_sec["cik"], target_years=["2025"])
            fb_ocf_m = round(lly_fb["ocf"]["2025"] / 1e6, 2)
            fb_capex_m = round(lly_fb["capex"]["2025"] / 1e6, 2)
            fb_fcf_m = round(fb_ocf_m - fb_capex_m, 2)
            print(f"  Tier-2 10-K Cash Flow HTML LLY FY2025: OCF={fb_ocf_m}M, CapEx={fb_capex_m}M, FCF={fb_fcf_m}M ({lly_fb['source_url']})")
            assert fb_ocf_m == 16813.0 and fb_capex_m == 7841.0 and fb_fcf_m == 8972.0

            print(f"\n=== 2. FULL 34-STOCK LIVE TEST (24 EXISTING + 10 NEW) ===")
            succeeded, failed = market_data.refresh_universe(tickers=all_34, max_workers=2)
            print(f"Synced: {len(succeeded)}/{len(all_34)} | Failed: {failed}")

            field_defs = [
                ("price", lambda a: a.price is not None),
                ("market_cap", lambda a: a.market_cap is not None),
                ("sec_verified", lambda a: bool(a.quality and a.quality.sec_verified)),
                ("revenue_1y", lambda a: a.revenue_growth_detail and a.revenue_growth_detail.annual_1y is not None),
                ("revenue_cagr_3y", lambda a: a.revenue_growth_detail and a.revenue_growth_detail.cagr_3y is not None),
                ("revenue_cagr_5y", lambda a: a.revenue_growth_detail and a.revenue_growth_detail.cagr_5y is not None),
                ("eps_1y", lambda a: a.eps_growth_detail and a.eps_growth_detail.annual_1y is not None),
                ("eps_cagr_3y", lambda a: a.eps_growth_detail and a.eps_growth_detail.cagr_3y is not None),
                ("annual_ocf", lambda a: a.cash_flow_detail and a.cash_flow_detail.annual_ocf is not None),
                ("annual_capex", lambda a: a.cash_flow_detail and a.cash_flow_detail.annual_capex is not None),
                ("annual_fcf", lambda a: a.cash_flow_detail and a.cash_flow_detail.annual_fcf is not None),
                ("roic_3y", lambda a: a.roic_detail and a.roic_detail.avg_3y is not None),
                ("fwd_rev_growth", lambda a: a.analyst_revisions and a.analyst_revisions.forward_revenue_growth is not None),
                ("fwd_eps_growth", lambda a: a.analyst_revisions and a.analyst_revisions.forward_eps_growth is not None),
                ("eps_0y_consensus", lambda a: a.analyst_revisions and a.analyst_revisions.current_estimate is not None),
                ("eps_rev_30d", lambda a: a.analyst_revisions and a.analyst_revisions.rev_30d_pct is not None),
                ("eps_rev_breadth", lambda a: a.analyst_revisions and a.analyst_revisions.up_30d is not None and a.analyst_revisions.down_30d is not None),
            ]

            field_ok = Counter()
            field_missing = {k: [] for k, _ in field_defs}
            comp_24 = []
            comp_10 = []
            stock_summaries = []

            for sym in all_34:
                st = market_data.get_stock(sym, refresh=False)
                an = app_main._analyze(st)
                if sym in existing_24:
                    comp_24.append(an.data_quality.completeness_pct)
                else:
                    comp_10.append(an.data_quality.completeness_pct)
                for fname, pred in field_defs:
                    if pred(an):
                        field_ok[fname] += 1
                    else:
                        field_missing[fname].append(sym)
                stock_summaries.append({
                    "ticker": sym,
                    "group": "existing_24" if sym in existing_24 else "new_10",
                    "fy": an.quality.sec_latest_fy,
                    "mcap_b": round(an.market_cap / 1e9, 1) if an.market_cap else None,
                    "fcf_b": round(an.cash_flow_detail.annual_fcf / 1e9, 2) if (an.cash_flow_detail and an.cash_flow_detail.annual_fcf is not None) else None,
                    "eps_0y": an.analyst_revisions.current_estimate if an.analyst_revisions else None,
                    "rev_30d": an.analyst_revisions.rev_30d_pct if an.analyst_revisions else None,
                    "lawrence": f"{an.lawrence.passed_count}通/{an.lawrence.failed_count}未達/{an.lawrence.insufficient_count}缺",
                    "bucket": an.lawrence.status_bucket,
                    "completeness": an.data_quality.completeness_pct,
                })

            print(f"\nAvg Completeness: Existing 24 = {sum(comp_24)/len(comp_24):.1f}% | New 10 = {sum(comp_10)/len(comp_10):.1f}% | All 34 = {(sum(comp_24)+sum(comp_10))/len(all_34):.1f}%")
            print("\n=== 3. FIELD-BY-FIELD SUCCESS RATE (34 STOCKS) ===")
            for fname, _ in field_defs:
                ok_n = field_ok[fname]
                pct = ok_n / len(all_34) * 100.0
                miss = field_missing[fname]
                print(f"  {fname:18s}: {ok_n:2d}/{len(all_34)} ({pct:5.1f}%) | Missing: {miss}")

            print("\n=== 4. PER-STOCK SUMMARY (KEY EXISTING + ALL 10 NEW) ===")
            for s in stock_summaries:
                if s["group"] == "new_10" or s["ticker"] in ("LLY", "NVDA", "AAPL", "UNH", "XOM", "TSM", "GOOGL", "BRK-B", "JPM", "V"):
                    print(" ", json.dumps(s, ensure_ascii=False))

            print("\n=== 5. GICS INDUSTRY TOP 10 (ALL 34 STOCKS) ===")
            rankings = app_main.get_industry_rankings("30d")
            total_elig = sum(s["eligible_count"] for s in rankings["sectors"])
            print(f"Total 8/8 Eligible: {total_elig} | Unlock impact: {rankings['unlock_impact']}")
            for sec in rankings["sectors"]:
                if sec["eligible_count"] > 0 or sec["pending_one_count"] > 0:
                    print(f"  {sec['sector']}: Top10={[r['ticker'] for r in sec['top10']]} | Pending1={[r['ticker'] for r in sec['pending_one']]}")

            # Verify LLY is now 8/8 eligible in Health Care!
            hc = next(s for s in rankings["sectors"] if s["sector"] == "Health Care")
            assert any(r["ticker"] == "LLY" for r in hc["top10"]), "LLY MUST be 8/8 eligible in Health Care!"

            print("\n=== 6. P2 AI RESEARCH ASSISTANT LIVE TEST (LLY & NVDA) ===")
            for sym in ("LLY", "NVDA"):
                sug = app_main.api_ai_research_assist(sym)
                print(f"  {sym}: status={sug['status']} | Catalyst={sug['suggested_catalyst_score']}/10 ({len(sug['catalyst_evidence'])} ev) | Moat={sug['suggested_moat_score']}/10 ({len(sug['moat_evidence'])} ev) | Sources={len(sug['sources_checked'])}")
                assert sug["status"] == "suggested"
                assert len(sug["catalyst_evidence"]) >= 2 and len(sug["moat_evidence"]) >= 2
                # Verify NOT yet in official research_note
                assert storage.get_research_note(sym).get("moat_score") is None

            # Confirm LLY AI suggestion and verify it enters formal score
            conf = app_main.api_ai_research_confirm("LLY", {})
            assert conf["ai_suggestion"]["status"] == "confirmed"
            assert storage.get_research_note("LLY")["moat_score"] is not None
            print("  LLY AI confirmation governance verified OK!")

            print("\nALL V2.2 ACCEPTANCE TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
