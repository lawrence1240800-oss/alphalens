"""Local-to-Cloud Analyst Consensus Scheduled Sync Script (P1).

Fetches real Yahoo Finance analyst consensus locally (where residential IP is not blocked),
saves verified Last Known Good (LKG) snapshots to data/consensus_lkg.json, and pushes them
to the cloud AlphaLens server (e.g. Render) via POST /api/consensus/sync.

Usage:
    ./.venv/bin/python scripts/sync_consensus_to_cloud.py --target https://alphalens-us-stocks.onrender.com
    ./.venv/bin/python scripts/sync_consensus_to_cloud.py --dry-run
    ./.venv/bin/python scripts/sync_consensus_to_cloud.py --tickers NVDA,AAPL,LLY
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import consensus_store, market_data, storage
from backend.seed_data import SEED_STOCKS


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync local Yahoo analyst consensus snapshots to cloud AlphaLens.")
    parser.add_argument("--target", default="https://alphalens-us-stocks.onrender.com", help="Cloud base URL")
    parser.add_argument("--tickers", default="", help="Comma-separated ticker list (default: all universe tickers)")
    parser.add_argument("--token", default=os.environ.get("ALPHALENS_SYNC_TOKEN", ""), help="Optional X-Sync-Token")
    parser.add_argument("--dry-run", action="store_true", help="Fetch locally & update data/consensus_lkg.json without pushing")
    args = parser.parse_args()

    storage.init_db()
    if args.tickers.strip():
        tickers: List[str] = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    else:
        cached = set(storage.load_all_cached_stocks().keys())
        tickers = sorted(cached | set(SEED_STOCKS.keys()))

    print(f"Fetching live analyst consensus locally for {len(tickers)} tickers...")
    payload_items = []
    failed = []
    for sym in tickers:
        try:
            st = market_data.get_stock(sym, refresh=True)
            ar = st.analyst_revisions
            if ar and any(
                getattr(ar, k) is not None
                for k in ("current_estimate", "forward_eps_growth", "forward_revenue_growth", "rev_30d_pct", "next_fy_eps")
            ):
                item = ar.model_dump()
                item["ticker"] = sym
                item["forward_pe"] = st.forward_pe
                item["forward_peg"] = st.peg_detail.forward_peg if st.peg_detail else None
                payload_items.append(item)
                print(f"  OK  {sym:6s} | 0y EPS={ar.current_estimate} | 30d Rev={ar.rev_30d_pct}% | FwdRevG={ar.forward_revenue_growth}% | Analysts={ar.num_analysts}")
            else:
                failed.append((sym, "no_consensus_returned"))
                print(f"  --  {sym:6s} | no consensus returned")
        except Exception as exc:
            failed.append((sym, str(exc)))
            print(f"  ERR {sym:6s} | {exc}")

    print(f"\nLocal fetch summary: {len(payload_items)}/{len(tickers)} succeeded, {len(failed)} missing/failed.")
    if args.dry_run or not payload_items:
        print("Dry-run or empty payload — skipping cloud push.")
        return 0

    url = args.target.rstrip("/") + "/api/consensus/sync"
    headers = {"Content-Type": "application/json"}
    if args.token:
        headers["X-Sync-Token"] = args.token
    req = urllib.request.Request(
        url,
        data=json.dumps({"items": payload_items}, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    print("Cloud sync response:", json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
