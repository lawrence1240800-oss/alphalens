"""Generic Batch / CSV Stock Universe Importer (P1).

Supports:
- Pipe-delimited sector lines (e.g. 'Technology | TICK1 TICK2 ...')
- Generic CSV text (headers: ticker/symbol, sector, rank, review_date, updated_date, optional private_url)
- Exact dry-run reconciliation against actual live database (zero hardcoded counts)
- Security-level deduplication (e.g. BRK.B -> BRK-B merged; GOOG and GOOGL kept separate)
- Automatic chunking (<=20 tickers per chunk), resumable jobs, retry-failed-only
- Strict privacy: private URLs are stored only in private_research_links and never logged/exposed publicly
"""
from __future__ import annotations

import csv
import io
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .gics import normalize_gics_sector
from .market_data import _normalize_symbol, fetch_stock_from_yahoo
from .storage import (
    get_import_job,
    load_all_cached_stocks,
    load_universe_registry,
    record_update_log,
    save_import_job,
    upsert_private_research_link,
    upsert_universe_entry,
)

# Valid US equity / ADR ticker pattern (e.g., AAPL, BRK-B, TSM, BF-B)
_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9\-]{0,9}$")

# Explicit share-class alias map (distinct share classes like GOOG vs GOOGL are NEVER merged!)
_CLASS_ALIAS_RE = re.compile(r"^([A-Z]{1,5})[./]([A-Z])$")


def canonicalize_ticker(raw: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Normalize a raw symbol into its canonical US ticker.
    Returns (canonical_ticker, alias_note_if_normalized).
    Example: 'BRK.B' -> ('BRK-B', 'BRK.B -> BRK-B'); 'GOOG' -> ('GOOG', None); 'GOOGL' -> ('GOOGL', None).
    """
    s = (raw or "").strip().upper().lstrip("$")
    if not s:
        return None, None
    # Strip exchange prefix if present (e.g. NASDAQ:NVDA, NYSE:JPM)
    if ":" in s:
        s = s.split(":", 1)[-1].strip()
    m = _CLASS_ALIAS_RE.match(s)
    if m:
        canon = f"{m.group(1)}-{m.group(2)}"
        return canon, f"{s} → {canon}"
    canon = _normalize_symbol(s)
    if not _TICKER_RE.match(canon):
        return None, None
    return canon, (f"{s} → {canon}" if canon != s else None)


def parse_import_text(
    raw_text: str,
    *,
    default_review_date: str = "",
    default_updated_date: str = "",
    import_source: str = "batch_import",
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Parse either CSV text or pipe-delimited sector lines into structured import records.
    Returns (records, unrecognized_tokens).
    """
    text = (raw_text or "").strip()
    if not text:
        return [], []

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    records: List[Dict[str, Any]] = []
    unrecognized: List[str] = []

    # Detect pipe-delimited sector format: "Sector | T1 T2 T3 ..."
    if any("|" in ln for ln in lines):
        for ln in lines:
            if "|" not in ln:
                # Plain comma/space tickers line
                for tok in re.split(r"[\s,;]+", ln):
                    if not tok:
                        continue
                    canon, alias_note = canonicalize_ticker(tok)
                    if canon:
                        records.append(
                            {
                                "raw_ticker": tok,
                                "ticker": canon,
                                "alias_note": alias_note,
                                "source_sector": "",
                                "source_rank": None,
                                "source_review_date": default_review_date,
                                "source_updated_date": default_updated_date,
                                "import_source": import_source,
                                "private_url": None,
                            }
                        )
                    else:
                        unrecognized.append(tok)
                continue

            left, right = ln.split("|", 1)
            sec_name = left.strip()
            tokens = [tok for tok in re.split(r"[\s,;]+", right.strip()) if tok]
            for idx, tok in enumerate(tokens, start=1):
                canon, alias_note = canonicalize_ticker(tok)
                if canon:
                    records.append(
                        {
                            "raw_ticker": tok,
                            "ticker": canon,
                            "alias_note": alias_note,
                            "source_sector": sec_name,
                            "source_rank": idx,
                            "source_review_date": default_review_date,
                            "source_updated_date": default_updated_date,
                            "import_source": import_source,
                            "private_url": None,
                        }
                    )
                else:
                    unrecognized.append(tok)
        return records, unrecognized

    # Detect CSV with header row
    first_low = lines[0].lower()
    has_csv_header = "," in lines[0] and any(k in first_low for k in ("ticker", "symbol", "代號", "sector", "rank"))
    if has_csv_header:
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            norm = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
            raw_t = norm.get("ticker") or norm.get("symbol") or norm.get("代號") or ""
            status_val = (norm.get("status") or norm.get("state") or "").upper()
            if status_val == "OUT":
                continue
            canon, alias_note = canonicalize_ticker(raw_t)
            if not canon:
                if raw_t:
                    unrecognized.append(raw_t)
                continue
            rank_raw = norm.get("rank") or norm.get("source_rank") or norm.get("notion_rank") or norm.get("排名") or ""
            rank_int = int(rank_raw) if rank_raw.isdigit() else None
            sec_raw = norm.get("sector") or norm.get("source_sector") or norm.get("notion_sector") or norm.get("板塊") or ""
            rev_dt = norm.get("review_date") or norm.get("source_review_date") or norm.get("notion_review_date") or default_review_date
            upd_dt = norm.get("updated_date") or norm.get("source_updated_date") or norm.get("notion_research_updated") or default_updated_date
            priv_url = norm.get("private_url") or norm.get("notion_url") or norm.get("notion_research_url") or norm.get("url") or None
            records.append(
                {
                    "raw_ticker": raw_t,
                    "ticker": canon,
                    "alias_note": alias_note,
                    "source_sector": sec_raw,
                    "source_rank": rank_int,
                    "source_review_date": rev_dt,
                    "source_updated_date": upd_dt,
                    "import_source": import_source,
                    "private_url": priv_url if (priv_url and priv_url.startswith("http")) else None,
                }
            )
        return records, unrecognized

    # Plain ticker list (comma / space / newline separated)
    for tok in re.split(r"[\s,;]+", text):
        if not tok:
            continue
        canon, alias_note = canonicalize_ticker(tok)
        if canon:
            records.append(
                {
                    "raw_ticker": tok,
                    "ticker": canon,
                    "alias_note": alias_note,
                    "source_sector": "",
                    "source_rank": None,
                    "source_review_date": default_review_date,
                    "source_updated_date": default_updated_date,
                    "import_source": import_source,
                    "private_url": None,
                }
            )
        else:
            unrecognized.append(tok)
    return records, unrecognized


def dry_run_import(
    raw_text: str,
    *,
    default_review_date: str = "",
    default_updated_date: str = "",
    import_source: str = "batch_import",
) -> Dict[str, Any]:
    """Reconcile incoming batch/CSV against actual current database without writing anything."""
    parsed, unrecognized = parse_import_text(
        raw_text,
        default_review_date=default_review_date,
        default_updated_date=default_updated_date,
        import_source=import_source,
    )
    existing_reg = load_universe_registry()
    existing_cache = load_all_cached_stocks()
    existing_tickers = sorted(set(existing_reg.keys()) | set(existing_cache.keys()))
    existing_set = set(existing_tickers)

    deduped: Dict[str, Dict[str, Any]] = {}
    batch_duplicates: List[str] = []
    aliases_merged: List[str] = []

    for rec in parsed:
        t = rec["ticker"]
        if rec.get("alias_note"):
            aliases_merged.append(rec["alias_note"])
        if t in deduped:
            batch_duplicates.append(t)
            continue
        deduped[t] = rec

    incoming_set = set(deduped.keys())
    to_add = sorted(incoming_set - existing_set)
    already_exists = sorted(incoming_set & existing_set)
    site_only = sorted(existing_set - incoming_set)
    union_all = sorted(existing_set | incoming_set)

    sector_conflicts: List[Dict[str, Any]] = []
    by_source_sector: Dict[str, int] = {}
    private_link_count = 0

    for t, rec in deduped.items():
        s_sec = rec.get("source_sector") or "Unspecified"
        by_source_sector[s_sec] = by_source_sector.get(s_sec, 0) + 1
        if rec.get("private_url"):
            private_link_count += 1
        if t in existing_cache and rec.get("source_sector"):
            mapped = normalize_gics_sector(rec["source_sector"])
            actual = normalize_gics_sector(existing_cache[t].gics_sector or existing_cache[t].sector)
            if mapped != actual:
                sector_conflicts.append(
                    {
                        "ticker": t,
                        "source_sector": rec["source_sector"],
                        "mapped_gics": mapped,
                        "existing_gics": actual,
                        "flag": "需覆核",
                    }
                )

    return {
        "parsed_count": len(parsed),
        "unique_in_batch": len(deduped),
        "batch_duplicates": sorted(set(batch_duplicates)),
        "aliases_merged": sorted(set(aliases_merged)),
        "unrecognized": unrecognized,
        "existing_in_db_count": len(existing_tickers),
        "intersection_count": len(already_exists),
        "new_to_add_count": len(to_add),
        "site_only_count": len(site_only),
        "projected_union_count": len(union_all),
        "to_add": to_add,
        "already_exists": already_exists,
        "site_only": site_only,
        "sector_conflicts": sector_conflicts,
        "by_source_sector": by_source_sector,
        "private_links_detected": private_link_count,
        "records": [
            {k: v for k, v in rec.items() if k != "private_url"}
            for rec in deduped.values()
        ],
    }


def execute_batch_import(
    raw_text: str,
    *,
    default_review_date: str = "",
    default_updated_date: str = "",
    import_source: str = "batch_import",
    fetch_data: bool = True,
    chunk_size: int = 20,
    allow_private_links: bool = False,
    owner_scope: str = "default",
    job_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Persist all deduplicated tickers into universe_registry immediately, then auto-chunk
    financial data fetching in batches of <=20 with resumable job tracking.
    Re-running the same list never creates duplicates or resets manual research_notes/watchlist.
    """
    parsed, unrecognized = parse_import_text(
        raw_text,
        default_review_date=default_review_date,
        default_updated_date=default_updated_date,
        import_source=import_source,
    )

    deduped: Dict[str, Dict[str, Any]] = {}
    for rec in parsed:
        if rec["ticker"] not in deduped:
            deduped[rec["ticker"]] = rec

    existing_cache = load_all_cached_stocks()
    jid = job_id or f"imp_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    now_iso = datetime.now(timezone.utc).isoformat()

    # Step 1: Durably register every ticker in universe_registry FIRST (survives mid-batch crashes!)
    job_items: List[Dict[str, Any]] = []
    for sym, rec in deduped.items():
        mapped_gics = normalize_gics_sector(rec["source_sector"]) if rec.get("source_sector") else ""
        conflict = False
        verified_gics = mapped_gics
        if sym in existing_cache:
            verified_gics = normalize_gics_sector(existing_cache[sym].gics_sector or existing_cache[sym].sector)
            if mapped_gics and mapped_gics != verified_gics:
                conflict = True

        upsert_universe_entry(
            sym,
            import_source=rec.get("import_source") or import_source,
            source_sector=rec.get("source_sector") or "",
            source_rank=rec.get("source_rank"),
            source_review_date=rec.get("source_review_date") or "",
            source_updated_date=rec.get("source_updated_date") or "",
            verified_gics_sector=verified_gics,
            sector_conflict=conflict,
        )
        if allow_private_links and rec.get("private_url"):
            upsert_private_research_link(sym, rec["private_url"], owner_scope=owner_scope)

        job_items.append(
            {
                "ticker": sym,
                "source_sector": rec.get("source_sector") or "",
                "source_rank": rec.get("source_rank"),
                "saved": True,
                "fetch_status": "pending" if fetch_data else "saved_only",
                "completeness_pct": None,
                "error": None,
            }
        )

    job: Dict[str, Any] = {
        "job_id": jid,
        "status": "running" if fetch_data else "completed",
        "total_count": len(job_items),
        "completed_count": 0 if fetch_data else len(job_items),
        "succeeded_count": 0 if fetch_data else len(job_items),
        "partial_count": 0,
        "failed_count": 0,
        "items": job_items,
        "created_at": now_iso,
    }
    save_import_job(job)

    if not fetch_data:
        job["unrecognized"] = unrecognized
        return job

    return _run_job_fetch_chunks(job, chunk_size=min(20, max(1, chunk_size)))


def _run_job_fetch_chunks(job: Dict[str, Any], chunk_size: int = 20) -> Dict[str, Any]:
    items = job["items"]
    pending_indices = [i for i, it in enumerate(items) if it.get("fetch_status") in ("pending", "failed")]

    for start in range(0, len(pending_indices), chunk_size):
        chunk_idx = pending_indices[start : start + chunk_size]
        for idx in chunk_idx:
            it = items[idx]
            sym = it["ticker"]
            try:
                st = fetch_stock_from_yahoo(sym)
                comp = st.data_quality.completeness_pct if st.data_quality else 0.0
                it["completeness_pct"] = comp
                it["verified_gics_sector"] = st.gics_sector
                it["sector_conflict"] = bool(st.sector_conflict)
                if comp >= 80.0 and st.market_cap is not None:
                    it["fetch_status"] = "succeeded"
                    it["error"] = None
                else:
                    it["fetch_status"] = "partial"
                    it["error"] = (
                        f"缺欄：{', '.join(st.data_quality.missing_fields[:4])}"
                        if (st.data_quality and st.data_quality.missing_fields)
                        else "部分財務欄位缺失"
                    )
            except Exception as exc:
                record_update_log(sym, ok=False, error=str(exc))
                it["fetch_status"] = "failed"
                it["error"] = str(exc)[:220]

            # Update progress after each ticker so mid-run crashes can resume cleanly
            job["succeeded_count"] = sum(1 for x in items if x["fetch_status"] == "succeeded")
            job["partial_count"] = sum(1 for x in items if x["fetch_status"] == "partial")
            job["failed_count"] = sum(1 for x in items if x["fetch_status"] == "failed")
            job["completed_count"] = job["succeeded_count"] + job["partial_count"] + job["failed_count"]
            save_import_job(job)
            time.sleep(0.15)

    job["status"] = "completed_with_errors" if job["failed_count"] > 0 else "completed"
    save_import_job(job)
    return job


def retry_failed_import_job(job_id: str, chunk_size: int = 20) -> Optional[Dict[str, Any]]:
    job = get_import_job(job_id)
    if not job:
        return None
    job["status"] = "running"
    save_import_job(job)
    return _run_job_fetch_chunks(job, chunk_size=min(20, max(1, chunk_size)))
