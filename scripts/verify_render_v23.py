#!/usr/bin/env python3
"""Live Production Verification for AlphaLens V2.3 + Neon PostgreSQL on Render."""
import json
import sys
import urllib.error
import urllib.request

BASE = "https://alphalens-us-stocks.onrender.com"


def fetch(path: str):
    url = BASE + path
    req = urllib.request.Request(url, headers={"User-Agent": "AlphaLens-V23-Verifier/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def main() -> int:
    stocks_only = "--stocks-only" in sys.argv
    failures = []

    # 1. Health
    code, body = fetch("/api/health")
    health = json.loads(body)
    print("1. /api/health:", code, json.dumps(health, ensure_ascii=False))
    if code != 200 or health.get("version") != "2.3.0":
        failures.append(f"health version mismatch: {code} {health.get('version')}")
    st = health.get("storage") or {}
    if st.get("backend") != "postgresql" or not st.get("persistent") or st.get("warning") is not None:
        failures.append(f"storage not persistent postgresql: {st}")
    if health.get("universe_size") != 128 or health.get("live_stock_count") != 128 or health.get("seed_template_count") != 0:
        failures.append(f"universe counts wrong: {health}")
    if health.get("mcap_verified_count") != 128:
        failures.append(f"mcap_verified_count != 128: {health.get('mcap_verified_count')}")

    if not stocks_only:
        # 2. Industry rankings (11 sectors + eligible counts + privacy check)
        code, body = fetch("/api/industry-rankings")
        if "notion.com" in body.lower():
            failures.append("PRIVACY LEAK: notion.com found in /api/industry-rankings")
        ir = json.loads(body)
        sectors = ir.get("sectors") or []
        print(f"2. /api/industry-rankings: HTTP {code}, sectors={len(sectors)}, universe_size={ir.get('universe_size')}")
        total_elig = 0
        for s in sectors:
            sec_name = s.get("sector")
            total_cnt = s.get("total_in_sector")
            elig_cnt = len(s.get("top10") or [])
            total_elig += elig_cnt
            top_tickers = [x.get("ticker") for x in (s.get("top10") or [])]
            print(f"   - {sec_name}: total={total_cnt}, eligible_top10={elig_cnt} {top_tickers}")
        if len(sectors) != 11:
            failures.append(f"expected 11 sectors, got {len(sectors)}")
        if total_elig != 17:
            failures.append(f"expected 17 eligible stocks, got {total_elig}")

    # 3. Key regressions: LLY, VEEV, DTE
    for sym in ("LLY", "VEEV", "DTE"):
        code, body = fetch(f"/api/stock/{sym}")
        if "notion.com" in body.lower():
            failures.append(f"PRIVACY LEAK: notion.com found in /api/stock/{sym}")
        d = json.loads(body)
        cf = d.get("cash_flow_detail") or {}
        lw = d.get("lawrence") or {}
        dq = d.get("data_quality") or {}
        print(
            f"3. /api/stock/{sym}: HTTP {code}, eligible={lw.get('eligible')}, "
            f"screen={lw.get('passed_count')}/8, score={lw.get('total_score')}, "
            f"covered_wt={lw.get('covered_weight_pct')}%, completeness={dq.get('completeness_pct')}%, "
            f"OCF={cf.get('annual_ocf')}, CapEx={cf.get('annual_capex')}, FCF={cf.get('annual_fcf')}"
        )
        if sym == "LLY":
            if round((cf.get("annual_fcf") or 0) / 1e6) != 8972:
                failures.append(f"LLY FCF mismatch: {cf.get('annual_fcf')}")
            if not lw.get("eligible") or (lw.get("covered_weight_pct") or 0) < 80:
                failures.append(f"LLY lawrence regression: {lw}")
        if sym == "VEEV":
            if not lw.get("eligible") or (dq.get("completeness_pct") or 0) < 100:
                failures.append(f"VEEV regression: elig={lw.get('eligible')} comp={dq.get('completeness_pct')}")
        if sym == "DTE":
            if (dq.get("completeness_pct") or 0) < 100:
                failures.append(f"DTE completeness regression: {dq.get('completeness_pct')}")

    if not stocks_only:
        # 4. Data Quality Center
        code, body = fetch("/api/data-quality")
        if "notion.com" in body.lower():
            failures.append("PRIVACY LEAK: notion.com found in /api/data-quality")
        dq_all = json.loads(body)
        items = dq_all.get("items") or []
        avg_comp = round(sum(x.get("completeness_pct", 0) for x in items) / len(items), 1) if items else 0
        print(f"4. /api/data-quality: HTTP {code}, items={len(items)}, avg_completeness={avg_comp}%")
        if len(items) != 128:
            failures.append(f"data-quality items != 128: {len(items)}")

        # 5. Biweekly Dashboard
        code, body = fetch("/api/biweekly")
        if "notion.com" in body.lower():
            failures.append("PRIVACY LEAK: notion.com found in /api/biweekly")
        bw = json.loads(body)
        print(f"5. /api/biweekly: HTTP {code}, total_universe={bw.get('total_universe')}, cycles={len(bw.get('cycles') or [])}")

        # 6. CSV Export privacy & row count
        code, body = fetch("/api/export?format=csv")
        lines = [ln for ln in body.splitlines() if ln.strip()]
        has_notion = "notion.com" in body.lower()
        print(f"6. /api/export?format=csv: HTTP {code}, lines={len(lines)} (header+rows), notion_leak={has_notion}")
        if has_notion:
            failures.append("PRIVACY LEAK: notion.com found in CSV export")
        if len(lines) < 129:
            failures.append(f"CSV export row count too low: {len(lines)}")

    # 7. Private link access gate (MUST be 403 without token)
    code, body = fetch("/api/private-link/NVDA")
    print(f"7. /api/private-link/NVDA (no token): HTTP {code}, body={body[:120]}")
    if code != 403 or "notion.com" in body.lower():
        failures.append(f"private-link gate failed: HTTP {code} {body}")

    # 8. Watchlist persistence check
    code, body = fetch("/api/watchlist")
    wl = json.loads(body)
    print(f"8. /api/watchlist: HTTP {code}, count={len(wl.get('items') or [])}")
    if len(wl.get("items") or []) != 4:
        failures.append(f"watchlist count != 4: {len(wl.get('items') or [])}")

    if failures:
        print("\nFAILURES:")
        for f in failures:
            print("  -", f)
        return 1
    print("\nALL RENDER V2.3 + NEON POSTGRESQL PRODUCTION CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
