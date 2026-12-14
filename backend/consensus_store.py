"""Last Known Good (LKG) Analyst Consensus Store & Local-to-Cloud Sync Layer (P1).

Preserves every consensus metric with strict provenance:
- Forward Revenue Growth, Forward EPS Growth
- Current FY EPS Consensus, Next FY EPS
- 7 / 30 / 60 / 90-day EPS Revisions
- EPS Revision Breadth (num_analysts, up_7d/30d, down_7d/30d)
- Source, Data Date (YYYY-MM-DD), Updated At (ISO UTC), Staleness Flag (age_days > 7)

Never fabricates numbers or coerces missing fields to 0.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import storage
from .models import AnalystRevisionData

STALE_THRESHOLD_DAYS = 7


def _lkg_json_path() -> Path:
    return storage.DB_PATH.parent / "consensus_lkg.json"


def ensure_consensus_lkg_table() -> None:
    with storage._connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS consensus_lkg (
                ticker TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                source TEXT NOT NULL,
                data_date TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def _parse_iso_dt(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    try:
        s = str(val).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _compute_age_days(updated_at: Optional[str], data_date: Optional[str]) -> Optional[int]:
    now = datetime.now(timezone.utc)
    dt = _parse_iso_dt(updated_at)
    if dt is None and data_date:
        dt = _parse_iso_dt(f"{data_date[:10]}T00:00:00+00:00")
    if dt is None:
        return None
    return max(0, (now - dt).days)


def upsert_lkg_consensus(
    ticker: str,
    rev_data: AnalystRevisionData,
    *,
    forward_pe: Optional[float] = None,
    forward_peg: Optional[float] = None,
    write_json_file: bool = True,
) -> Dict[str, Any]:
    """Persist a verified live consensus snapshot into SQLite + portable LKG JSON."""
    ensure_consensus_lkg_table()
    sym = ticker.upper().strip()
    now_iso = rev_data.retrieved_at or datetime.now(timezone.utc).isoformat()
    data_date = rev_data.data_date or now_iso[:10]
    source = rev_data.source or "Yahoo Finance 分析員共識"

    payload_dict = rev_data.model_dump()
    payload_dict["data_date"] = data_date
    payload_dict["retrieved_at"] = now_iso
    payload_dict["stale"] = False
    payload_dict["stale_note"] = None
    if forward_pe is not None:
        payload_dict["forward_pe"] = forward_pe
    if forward_peg is not None:
        payload_dict["forward_peg"] = forward_peg

    payload_json = json.dumps(payload_dict, ensure_ascii=False)
    with storage._connect() as conn:
        conn.execute(
            """
            INSERT INTO consensus_lkg (ticker, payload, source, data_date, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                payload = excluded.payload,
                source = excluded.source,
                data_date = excluded.data_date,
                updated_at = excluded.updated_at
            """,
            (sym, payload_json, source, data_date, now_iso),
        )
        conn.commit()

    if write_json_file:
        _sync_sqlite_to_json_file()

    return {
        "ticker": sym,
        "source": source,
        "data_date": data_date,
        "updated_at": now_iso,
        "current_estimate": rev_data.current_estimate,
        "rev_30d_pct": rev_data.rev_30d_pct,
    }


def _sync_sqlite_to_json_file() -> None:
    try:
        rows = list_all_lkg_consensus()
        p = _lkg_json_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _load_bundled_json_if_needed() -> Dict[str, Dict[str, Any]]:
    p = _lkg_json_path()
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def get_lkg_consensus(ticker: str) -> Optional[Dict[str, Any]]:
    """
    Retrieve the Last Known Good consensus snapshot for a ticker.
    Checks SQLite first, then falls back to portable data/consensus_lkg.json.
    Automatically annotates age_days, stale flag, and provenance note.
    """
    ensure_consensus_lkg_table()
    sym = ticker.upper().strip()
    rec: Optional[Dict[str, Any]] = None

    with storage._connect() as conn:
        row = conn.execute(
            "SELECT payload, source, data_date, updated_at FROM consensus_lkg WHERE ticker = ?",
            (sym,),
        ).fetchone()
        if row:
            try:
                rec = json.loads(row["payload"])
            except Exception:
                rec = None

    if rec is None:
        bundled = _load_bundled_json_if_needed()
        if sym in bundled and isinstance(bundled[sym], dict):
            rec = dict(bundled[sym])

    if not rec:
        return None

    data_date = rec.get("data_date") or (str(rec.get("retrieved_at") or "")[:10] or None)
    updated_at = rec.get("retrieved_at")
    age_days = _compute_age_days(updated_at, data_date)
    is_stale = age_days is not None and age_days > STALE_THRESHOLD_DAYS

    orig_source = rec.get("source") or "Yahoo Finance 分析員共識"
    if "LKG" not in orig_source and "同步快照" not in orig_source:
        lkg_source = f"{orig_source}（LKG 同步快照）"
    else:
        lkg_source = orig_source

    if is_stale:
        stale_note = f"過期快照（資料日期 {data_date or '未知'} · 已距今 {age_days} 日 > {STALE_THRESHOLD_DAYS} 日，請重新同步）"
    else:
        stale_note = f"雲端端點受限，採用已同步 LKG 快照（資料日期 {data_date or '未知'} · 距今 {age_days if age_days is not None else 0} 日）"

    rec["source"] = lkg_source
    rec["data_date"] = data_date
    rec["age_days"] = age_days
    rec["stale"] = is_stale
    rec["stale_note"] = stale_note
    return rec


def list_all_lkg_consensus() -> Dict[str, Dict[str, Any]]:
    """Return all LKG consensus snapshots merged from SQLite + portable JSON."""
    ensure_consensus_lkg_table()
    out: Dict[str, Dict[str, Any]] = _load_bundled_json_if_needed()
    with storage._connect() as conn:
        rows = conn.execute("SELECT ticker, payload FROM consensus_lkg").fetchall()
        for r in rows:
            try:
                out[r["ticker"]] = json.loads(r["payload"])
            except Exception:
                continue
    return out


def bulk_import_lkg_snapshots(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Import a batch of verified consensus snapshots pushed from local sync script."""
    ensure_consensus_lkg_table()
    imported: List[str] = []
    skipped: List[Dict[str, str]] = []

    for item in items:
        sym = str(item.get("ticker", "")).upper().strip()
        if not sym:
            skipped.append({"ticker": "", "reason": "missing ticker"})
            continue
        # Validate no fabricated empty record
        has_any = any(
            item.get(k) is not None
            for k in ("current_estimate", "forward_eps_growth", "forward_revenue_growth", "rev_30d_pct", "next_fy_eps")
        )
        if not has_any:
            skipped.append({"ticker": sym, "reason": "no consensus values present"})
            continue

        try:
            rev = AnalystRevisionData(
                fiscal_year_label=item.get("fiscal_year_label") or "Current FY (0y)",
                fiscal_year_end=item.get("fiscal_year_end"),
                currency=item.get("currency") or "USD",
                eps_basis=item.get("eps_basis") or "Consensus Adjusted EPS (Yahoo Finance)",
                current_estimate=item.get("current_estimate"),
                days_7_ago=item.get("days_7_ago"),
                days_30_ago=item.get("days_30_ago"),
                days_60_ago=item.get("days_60_ago"),
                days_90_ago=item.get("days_90_ago"),
                rev_7d_pct=item.get("rev_7d_pct"),
                rev_30d_pct=item.get("rev_30d_pct"),
                rev_60d_pct=item.get("rev_60d_pct"),
                rev_90d_pct=item.get("rev_90d_pct"),
                rev_30d_note=item.get("rev_30d_note"),
                num_analysts=item.get("num_analysts"),
                up_7d=item.get("up_7d"),
                up_30d=item.get("up_30d"),
                down_7d=item.get("down_7d"),
                down_30d=item.get("down_30d"),
                forward_revenue=item.get("forward_revenue"),
                forward_revenue_growth=item.get("forward_revenue_growth"),
                forward_eps=item.get("forward_eps"),
                forward_eps_growth=item.get("forward_eps_growth"),
                next_fy_eps=item.get("next_fy_eps"),
                next_fy_eps_growth=item.get("next_fy_eps_growth"),
                source=item.get("source") or "Yahoo Finance 分析員共識（本機定時同步）",
                data_date=item.get("data_date") or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                retrieved_at=item.get("retrieved_at") or datetime.now(timezone.utc).isoformat(),
                stale=False,
                stale_note=None,
                snapshot_count=int(item.get("snapshot_count") or 1),
            )
            upsert_lkg_consensus(
                sym,
                rev,
                forward_pe=item.get("forward_pe"),
                forward_peg=item.get("forward_peg"),
                write_json_file=False,
            )
            imported.append(sym)
        except Exception as exc:
            skipped.append({"ticker": sym, "reason": str(exc)})

    _sync_sqlite_to_json_file()
    return {
        "imported_count": len(imported),
        "skipped_count": len(skipped),
        "imported": imported,
        "skipped": skipped,
    }
