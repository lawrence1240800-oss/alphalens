#!/usr/bin/env python3
"""Live Production Acceptance Verifier for AlphaLens V2.4 Final + Neon PostgreSQL on Render.

Strictly verifies all Stage 3 production acceptance criteria:
- /api/health: version == 2.4.0, git_commit_sha present, persistent postgresql, 128 live stocks, 0 seed templates
- /api/industry-rankings: 11 sectors, 128 tickers -> 127 unique companies, 16 eligible companies (or explain delta),
  GOOG & GOOGL occupy ONLY ONE company rank slot
- /api/stock/{MU,PLTR,CVNA}: classified as Turnaround (not_meaningful / turnaround), NOT missing
- /api/stock/LLY: FY2025 annual FCF == 8,972M USD
- /api/data-quality: 0 legacy FCF vendor discrepancy alerts ('FCF 口徑差異')
- /api/biweekly: separates full-universe screening vs eligible manual review
- Privacy gate across ALL public endpoints + CSV/JSON exports + public backup:
  zero leakage of notion.so, notion.com, app.notion.com, private_research_links;
  /api/private-link/NVDA returns HTTP 403 without token.
"""
import json
import sys
import urllib.error
import urllib.request

BASE = "https://alphalens-us-stocks.onrender.com"
FORBIDDEN_PRIVACY_TOKENS = ("notion.so", "notion.com", "app.notion.com", "private_research_links")


def fetch(path: str):
    url = BASE + path
    req = urllib.request.Request(url, headers={"User-Agent": "AlphaLens-V24-Verifier/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def check_privacy(label: str, body: str, failures: list):
    low = body.lower()
    for tok in FORBIDDEN_PRIVACY_TOKENS:
        if tok in low:
            failures.append(f"PRIVACY LEAK: '{tok}' found in {label}")


def main() -> int:
    failures = []

    # 1. /api/health
    code, body = fetch("/api/health")
    check_privacy("/api/health", body, failures)
    health = json.loads(body)
    print("1. /api/health:", code, json.dumps(health, ensure_ascii=False))
    if code != 200 or health.get("version") != "2.4.0":
        failures.append(f"health version != 2.4.0: HTTP {code}, version={health.get('version')}")
    if not health.get("git_commit_sha") or health.get("git_commit_sha") == "unknown":
        failures.append(f"git_commit_sha missing: {health.get('git_commit_sha')}")
    st = health.get("storage") or {}
    if st.get("backend") != "postgresql" or not st.get("persistent") or st.get("warning") is not None:
        failures.append(f"storage not persistent postgresql: {st}")
    if health.get("universe_size") != 128 or health.get("live_stock_count") != 128 or health.get("seed_template_count") != 0:
        failures.append(f"universe counts mismatch: {health}")

    # 2. /api/industry-rankings (11 sectors, 127 unique companies, GOOG/GOOGL deduped)
    code, body = fetch("/api/industry-rankings")
    check_privacy("/api/industry-rankings", body, failures)
    ir = json.loads(body)
    sectors = ir.get("sectors") or []
    print(f"2. /api/industry-rankings: HTTP {code}, tickers={ir.get('total_universe')}, unique_companies={ir.get('unique_company_count')}, sectors={len(sectors)}")
    if len(sectors) != 11:
        failures.append(f"expected 11 sectors, got {len(sectors)}")
    if ir.get("unique_company_count") != 127:
        failures.append(f"expected 127 unique companies, got {ir.get('unique_company_count')}")
    total_elig = 0
    comm_top = []
    for s in sectors:
        top_t = [x.get("ticker") for x in (s.get("top10") or [])]
        total_elig += len(top_t)
        if s.get("sector") == "Communication Services":
            comm_top = top_t
        print(f"   - {s.get('sector')}: companies={s.get('total_in_sector')} (raw={s.get('raw_ticker_count')}), elig={len(top_t)} {top_t}")
    if "GOOG" in comm_top and "GOOGL" in comm_top:
        failures.append(f"GOOG and GOOGL both occupy rank slots in Communication Services: {comm_top}")
    print(f"   Total deduplicated eligible companies: {total_elig} (baseline target: 16)")

    # 3. Turnaround verification: MU, PLTR, CVNA
    for sym in ("MU", "PLTR", "CVNA"):
        code, body = fetch(f"/api/stock/{sym}")
        check_privacy(f"/api/stock/{sym}", body, failures)
        d = json.loads(body)
        lw = d.get("lawrence") or {}
        print(f"3. /api/stock/{sym}: HTTP {code}, bucket={lw.get('status_bucket')}, turnaround={lw.get('is_turnaround')}, ins={lw.get('insufficient_count')}")
        if not lw.get("is_turnaround") or lw.get("insufficient_count") != 0:
            failures.append(f"{sym} turnaround regression: is_turnaround={lw.get('is_turnaround')} ins={lw.get('insufficient_count')}")

    # 4. LLY FY2025 FCF == 8,972M
    code, body = fetch("/api/stock/LLY")
    check_privacy("/api/stock/LLY", body, failures)
    lly = json.loads(body)
    cf = lly.get("cash_flow_detail") or {}
    fcf_m = round((cf.get("annual_fcf") or 0) / 1e6)
    print(f"4. /api/stock/LLY: HTTP {code}, OCF={cf.get('annual_ocf')}, CapEx={cf.get('annual_capex')}, FCF={fcf_m}M")
    if fcf_m != 8972:
        failures.append(f"LLY FY2025 FCF != 8972M: got {fcf_m}M")

    # 5. /api/data-quality: 0 FCF discrepancy noise
    code, body = fetch("/api/data-quality")
    check_privacy("/api/data-quality", body, failures)
    dq = json.loads(body)
    fcf_err = sum(1 for item in (dq.get("items") or []) if any("FCF 口徑差異" in x for x in (item.get("discrepancies") or [])))
    print(f"5. /api/data-quality: HTTP {code}, items={len(dq.get('items') or [])}, avg_comp={dq.get('avg_completeness_pct')}%, avg_screen={dq.get('avg_screen_coverage_pct')}%, fcf_noise={fcf_err}")
    if fcf_err != 0:
        failures.append(f"FCF vendor discrepancy noise not cleared: {fcf_err}")

    # 6. /api/biweekly & /api/biweekly/report
    code, body = fetch("/api/biweekly")
    check_privacy("/api/biweekly", body, failures)
    bw = json.loads(body)
    print(f"6. /api/biweekly: HTTP {code}, screened={bw.get('screened_complete_count')}/{bw.get('total_universe')}, eligible_reviewed={bw.get('eligible_reviewed_count')}/{bw.get('eligible_company_count')}")
    if bw.get("eligible_company_count") is None or bw.get("screened_complete_count") is None:
        failures.append("biweekly missing separated screening vs eligible review progress")

    code, body = fetch("/api/biweekly/report")
    check_privacy("/api/biweekly/report", body, failures)
    rep = json.loads(body)
    print(f"6b. /api/biweekly/report: HTTP {code}, top_action={(rep.get('top_action') or {}).get('title')}")
    if not (rep.get("top_action") or {}).get("title"):
        failures.append("biweekly report missing top_action")

    # 7. Public Exports & Public Backup privacy check
    for ep in ("/api/export?format=csv", "/api/export?format=json", "/api/backup/full"):
        code, body = fetch(ep)
        check_privacy(ep, body, failures)
        print(f"7. {ep}: HTTP {code}, len={len(body)}")
        if code != 200:
            failures.append(f"{ep} failed: HTTP {code}")

    # 8. Private link gate (MUST be HTTP 403)
    code, body = fetch("/api/private-link/NVDA")
    check_privacy("/api/private-link/NVDA", body, failures)
    print(f"8. /api/private-link/NVDA (no token): HTTP {code}")
    if code != 403:
        failures.append(f"private-link gate failed: HTTP {code}")

    if failures:
        print("\nV2.4 PRODUCTION VERIFICATION FAILURES:")
        for f in failures:
            print("  -", f)
        return 1
    print("\nALL RENDER V2.4 FINAL + NEON POSTGRESQL PRODUCTION CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
