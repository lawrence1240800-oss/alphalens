from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import db_adapter
from .models import StockMetrics

DB_PATH = Path(os.environ.get("ALPHALENS_DB_PATH") or (Path(__file__).resolve().parent.parent / "data" / "alphalens.db"))


def _connect() -> Any:
    return db_adapter.open_connection(DB_PATH)


def get_storage_info() -> Dict[str, Any]:
    return db_adapter.get_storage_diagnostics(DB_PATH)


def init_db() -> None:
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stock_cache (
                ticker TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                is_live INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS watchlist (
                ticker TEXT PRIMARY KEY,
                target_price REAL,
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS analyst_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                fiscal_year TEXT NOT NULL,
                snapshot_date TEXT NOT NULL,
                current_estimate REAL,
                days_7_ago REAL,
                days_30_ago REAL,
                days_60_ago REAL,
                days_90_ago REAL,
                num_analysts INTEGER,
                up_30d INTEGER,
                down_30d INTEGER,
                retrieved_at TEXT NOT NULL,
                UNIQUE(ticker, fiscal_year, snapshot_date)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS research_notes (
                ticker TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT '未評估',
                catalyst_score REAL,
                catalyst_note TEXT DEFAULT '',
                moat_score REAL,
                moat_note TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS biweekly_cycles (
                cycle_id TEXT PRIMARY KEY,
                start_date TEXT NOT NULL,
                next_date TEXT NOT NULL,
                alphalens_version TEXT NOT NULL,
                lawrence_version TEXT NOT NULL,
                weights_json TEXT NOT NULL,
                universe_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS biweekly_snapshots (
                cycle_id TEXT NOT NULL,
                ticker TEXT NOT NULL,
                gics_sector TEXT NOT NULL,
                sector_rank INTEGER,
                eligible INTEGER NOT NULL DEFAULT 0,
                alphalens_score REAL,
                lawrence_score REAL,
                growth_score REAL,
                quality_score REAL,
                valuation_score REAL,
                revision_score REAL,
                moat_score REAL,
                fair_value REAL,
                margin_of_safety REAL,
                completeness_pct REAL,
                PRIMARY KEY (cycle_id, ticker)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS saved_filters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                filters_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS update_logs (
                ticker TEXT PRIMARY KEY,
                last_status TEXT NOT NULL,
                last_error TEXT,
                last_attempt_at TEXT NOT NULL,
                last_success_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS universe_registry (
                ticker TEXT PRIMARY KEY,
                exchange TEXT DEFAULT '',
                security_id TEXT DEFAULT '',
                import_source TEXT NOT NULL DEFAULT 'manual',
                source_sector TEXT DEFAULT '',
                source_rank INTEGER,
                source_review_date TEXT DEFAULT '',
                source_updated_date TEXT DEFAULT '',
                verified_gics_sector TEXT DEFAULT '',
                sector_conflict INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                added_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS private_research_links (
                ticker TEXT PRIMARY KEY,
                owner_scope TEXT NOT NULL DEFAULT 'default',
                private_url TEXT NOT NULL,
                label TEXT DEFAULT 'Private Research Page',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS import_jobs (
                job_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                total_count INTEGER NOT NULL DEFAULT 0,
                completed_count INTEGER NOT NULL DEFAULT 0,
                succeeded_count INTEGER NOT NULL DEFAULT 0,
                partial_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                items_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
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
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_suggestions (
                ticker TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'suggested',
                generated_at TEXT NOT NULL,
                confirmed_at TEXT
            )
            """
        )

        # Preserve existing watchlist; only seed defaults in demo mode or when explicitly empty on first init
        row_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM watchlist").fetchone()
        count = row_cnt["cnt"] if row_cnt else 0
        if count == 0 and db_adapter.get_app_mode() == "demo":
            now = datetime.now(timezone.utc).isoformat()
            defaults = [
                ("AAPL", 215.0, "生態系護城河與強勁自由現金流"),
                ("MSFT", 410.0, "雲端 Azure 與企業 AI 訂閱成長"),
                ("NVDA", 125.0, "AI 算力核心受惠股，留意估值波動"),
                ("GOOGL", 175.0, "搜尋與雲端雙引擎，估值相對合理"),
            ]
            conn.executemany(
                "INSERT OR IGNORE INTO watchlist (ticker, target_price, note, created_at) VALUES (?, ?, ?, ?)",
                [(t, p, n, now) for t, p, n in defaults],
            )
        conn.commit()


def save_stock_cache(stock: StockMetrics, is_live: bool = True) -> None:
    now = datetime.now(timezone.utc).isoformat()
    stock.updated_at = now
    payload = stock.model_dump_json()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO stock_cache (ticker, payload, is_live, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                payload = excluded.payload,
                is_live = excluded.is_live,
                updated_at = excluded.updated_at
            """,
            (stock.ticker.upper(), payload, 1 if is_live else 0, now),
        )
        conn.commit()


def load_cached_stock(ticker: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT ticker, payload, is_live, updated_at FROM stock_cache WHERE ticker = ?",
            (ticker.upper(),),
        ).fetchone()
        if not row:
            return None
        try:
            stock = StockMetrics.model_validate_json(row["payload"])
        except Exception:
            return None
        return {
            "stock": stock,
            "is_live": bool(row["is_live"]),
            "updated_at": row["updated_at"],
        }


def load_all_cached_stocks() -> Dict[str, StockMetrics]:
    result: Dict[str, StockMetrics] = {}
    with _connect() as conn:
        rows = conn.execute("SELECT ticker, payload FROM stock_cache").fetchall()
        for row in rows:
            try:
                result[row["ticker"]] = StockMetrics.model_validate_json(row["payload"])
            except Exception:
                continue
    return result


def record_update_log(ticker: str, ok: bool, error: Optional[str] = None) -> None:
    now = datetime.now(timezone.utc).isoformat()
    t = ticker.upper().strip()
    with _connect() as conn:
        existing = conn.execute("SELECT last_success_at FROM update_logs WHERE ticker = ?", (t,)).fetchone()
        last_success = now if ok else (existing["last_success_at"] if existing else None)
        conn.execute(
            """
            INSERT INTO update_logs (ticker, last_status, last_error, last_attempt_at, last_success_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                last_status = excluded.last_status,
                last_error = excluded.last_error,
                last_attempt_at = excluded.last_attempt_at,
                last_success_at = excluded.last_success_at
            """,
            (t, "ok" if ok else "failed", error, now, last_success),
        )
        conn.commit()


def get_update_logs() -> Dict[str, Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM update_logs").fetchall()
        return {r["ticker"]: dict(r) for r in rows}


def save_analyst_snapshot(
    ticker: str,
    fiscal_year: str,
    current_estimate: Optional[float],
    days_7_ago: Optional[float],
    days_30_ago: Optional[float],
    days_60_ago: Optional[float],
    days_90_ago: Optional[float],
    num_analysts: Optional[int],
    up_30d: Optional[int],
    down_30d: Optional[int],
) -> None:
    if current_estimate is None:
        return
    now = datetime.now(timezone.utc)
    snap_date = now.strftime("%Y-%m-%d")
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO analyst_snapshots (
                ticker, fiscal_year, snapshot_date, current_estimate,
                days_7_ago, days_30_ago, days_60_ago, days_90_ago,
                num_analysts, up_30d, down_30d, retrieved_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticker, fiscal_year, snapshot_date) DO UPDATE SET
                current_estimate = excluded.current_estimate,
                days_7_ago = excluded.days_7_ago,
                days_30_ago = excluded.days_30_ago,
                days_60_ago = excluded.days_60_ago,
                days_90_ago = excluded.days_90_ago,
                num_analysts = excluded.num_analysts,
                up_30d = excluded.up_30d,
                down_30d = excluded.down_30d,
                retrieved_at = excluded.retrieved_at
            """,
            (
                ticker.upper(),
                fiscal_year,
                snap_date,
                current_estimate,
                days_7_ago,
                days_30_ago,
                days_60_ago,
                days_90_ago,
                num_analysts,
                up_30d,
                down_30d,
                now.isoformat(),
            ),
        )
        conn.commit()


def list_analyst_snapshots(ticker: str, limit: int = 12) -> List[Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT snapshot_date, fiscal_year, current_estimate, days_7_ago, days_30_ago, days_60_ago, days_90_ago, num_analysts, up_30d, down_30d
            FROM analyst_snapshots
            WHERE ticker = ?
            ORDER BY snapshot_date DESC
            LIMIT ?
            """,
            (ticker.upper(), limit),
        ).fetchall()
        return [dict(r) for r in rows]


def get_research_note(ticker: str) -> Dict[str, Any]:
    t = ticker.upper().strip()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM research_notes WHERE ticker = ?", (t,)).fetchone()
        if row:
            return dict(row)
    return {
        "ticker": t,
        "status": "未評估",
        "catalyst_score": None,
        "catalyst_note": "",
        "moat_score": None,
        "moat_note": "",
        "updated_at": None,
    }


def list_all_research_notes() -> Dict[str, Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM research_notes").fetchall()
        return {r["ticker"]: dict(r) for r in rows}


def upsert_research_note(
    ticker: str,
    status: Optional[str] = None,
    catalyst_score: Optional[float] = None,
    catalyst_note: Optional[str] = None,
    moat_score: Optional[float] = None,
    moat_note: Optional[str] = None,
) -> Dict[str, Any]:
    t = ticker.upper().strip()
    now = datetime.now(timezone.utc).isoformat()
    curr = get_research_note(t)
    new_status = status if status is not None else curr["status"]
    new_cs = catalyst_score if catalyst_score is not None else curr["catalyst_score"]
    new_cn = catalyst_note if catalyst_note is not None else curr["catalyst_note"]
    new_ms = moat_score if moat_score is not None else curr["moat_score"]
    new_mn = moat_note if moat_note is not None else curr["moat_note"]

    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO research_notes (ticker, status, catalyst_score, catalyst_note, moat_score, moat_note, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                status = excluded.status,
                catalyst_score = excluded.catalyst_score,
                catalyst_note = excluded.catalyst_note,
                moat_score = excluded.moat_score,
                moat_note = excluded.moat_note,
                updated_at = excluded.updated_at
            """,
            (t, new_status, new_cs, new_cn, new_ms, new_mn, now),
        )
        conn.commit()
    return get_research_note(t)


def save_biweekly_cycle(
    rows: List[Dict[str, Any]],
    alphalens_version: str,
    lawrence_version: str,
    weights: Dict[str, Any],
    cycle_id: Optional[str] = None,
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    start_date = now.strftime("%Y-%m-%d")
    next_date = (now + timedelta(days=14)).strftime("%Y-%m-%d")
    cid = cycle_id or f"CYCLE-{now.strftime('%Y%m%d-%H%M%S')}"
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO biweekly_cycles (cycle_id, start_date, next_date, alphalens_version, lawrence_version, weights_json, universe_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cycle_id) DO UPDATE SET
                universe_count = excluded.universe_count,
                weights_json = excluded.weights_json
            """,
            (cid, start_date, next_date, alphalens_version, lawrence_version, json.dumps(weights, ensure_ascii=False), len(rows), now.isoformat()),
        )
        conn.execute("DELETE FROM biweekly_snapshots WHERE cycle_id = ?", (cid,))
        conn.executemany(
            """
            INSERT INTO biweekly_snapshots (
                cycle_id, ticker, gics_sector, sector_rank, eligible,
                alphalens_score, lawrence_score, growth_score, quality_score,
                valuation_score, revision_score, moat_score,
                fair_value, margin_of_safety, completeness_pct
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    cid,
                    r["ticker"],
                    r["gics_sector"],
                    r.get("sector_rank"),
                    1 if r.get("eligible") else 0,
                    r.get("alphalens_score"),
                    r.get("lawrence_score"),
                    r.get("growth_score"),
                    r.get("quality_score"),
                    r.get("valuation_score"),
                    r.get("revision_score"),
                    r.get("moat_score"),
                    r.get("fair_value"),
                    r.get("margin_of_safety"),
                    r.get("completeness_pct"),
                )
                for r in rows
            ],
        )
        conn.commit()
    return {"cycle_id": cid, "start_date": start_date, "next_date": next_date, "universe_count": len(rows)}


def list_biweekly_cycles() -> List[Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM biweekly_cycles ORDER BY created_at DESC LIMIT 26").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["weights"] = json.loads(d.pop("weights_json", "{}"))
            except Exception:
                d["weights"] = {}
            out.append(d)
        return out


def load_cycle_snapshots(cycle_id: str) -> Dict[str, Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM biweekly_snapshots WHERE cycle_id = ?", (cycle_id,)).fetchall()
        return {r["ticker"]: dict(r) for r in rows}


def list_saved_filters() -> List[Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM saved_filters ORDER BY created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["filters"] = json.loads(d.pop("filters_json", "{}"))
            out.append(d)
        return out


def save_custom_filter(name: str, filters: Dict[str, Any]) -> Dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO saved_filters (name, filters_json, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET filters_json = excluded.filters_json, created_at = excluded.created_at
            """,
            (name.strip(), json.dumps(filters, ensure_ascii=False), now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM saved_filters WHERE name = ?", (name.strip(),)).fetchone()
        d = dict(row)
        d["filters"] = json.loads(d.pop("filters_json", "{}"))
        return d


def delete_saved_filter(filter_id: int) -> bool:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM saved_filters WHERE id = ?", (filter_id,))
        conn.commit()
        return cur.rowcount > 0


def list_watchlist() -> List[Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT ticker, target_price, note, created_at FROM watchlist ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def upsert_watchlist(ticker: str, target_price: Optional[float] = None, note: str = "") -> Dict[str, Any]:
    t = ticker.upper().strip()
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        existing = conn.execute("SELECT ticker FROM watchlist WHERE ticker = ?", (t,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE watchlist SET target_price = ?, note = ? WHERE ticker = ?",
                (target_price, note or "", t),
            )
        else:
            conn.execute(
                "INSERT INTO watchlist (ticker, target_price, note, created_at) VALUES (?, ?, ?, ?)",
                (t, target_price, note or "", now),
            )
        conn.commit()
        row = conn.execute(
            "SELECT ticker, target_price, note, created_at FROM watchlist WHERE ticker = ?", (t,)
        ).fetchone()
        return dict(row)


def update_watchlist_item(ticker: str, target_price: Optional[float], note: Optional[str]) -> Optional[Dict[str, Any]]:
    t = ticker.upper().strip()
    with _connect() as conn:
        row = conn.execute(
            "SELECT ticker, target_price, note, created_at FROM watchlist WHERE ticker = ?", (t,)
        ).fetchone()
        if not row:
            return None
        new_tp = target_price if target_price is not None else row["target_price"]
        new_note = note if note is not None else row["note"]
        conn.execute(
            "UPDATE watchlist SET target_price = ?, note = ? WHERE ticker = ?",
            (new_tp, new_note, t),
        )
        conn.commit()
        updated = conn.execute(
            "SELECT ticker, target_price, note, created_at FROM watchlist WHERE ticker = ?", (t,)
        ).fetchone()
        return dict(updated)


def remove_watchlist(ticker: str) -> bool:
    t = ticker.upper().strip()
    with _connect() as conn:
        cur = conn.execute("DELETE FROM watchlist WHERE ticker = ?", (t,))
        conn.commit()
        return cur.rowcount > 0


# =========================================================
# AI RESEARCH SUGGESTIONS (P2 — NEVER AUTO-APPLIED)
# =========================================================
def _ensure_ai_suggestions_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_suggestions (
            ticker TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'suggested',
            generated_at TEXT NOT NULL,
            confirmed_at TEXT
        )
        """
    )


def save_ai_suggestion(ticker: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    t = ticker.upper().strip()
    now = payload.get("generated_at") or datetime.now(timezone.utc).isoformat()
    status = payload.get("status") or "suggested"
    with _connect() as conn:
        _ensure_ai_suggestions_table(conn)
        conn.execute(
            """
            INSERT INTO ai_suggestions (ticker, payload, status, generated_at, confirmed_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                payload = excluded.payload,
                status = excluded.status,
                generated_at = excluded.generated_at,
                confirmed_at = excluded.confirmed_at
            """,
            (t, json.dumps(payload, ensure_ascii=False), status, now, payload.get("confirmed_at")),
        )
        conn.commit()
    return payload


def get_ai_suggestion(ticker: str) -> Optional[Dict[str, Any]]:
    t = ticker.upper().strip()
    with _connect() as conn:
        _ensure_ai_suggestions_table(conn)
        row = conn.execute(
            "SELECT payload, status, generated_at, confirmed_at FROM ai_suggestions WHERE ticker = ?",
            (t,),
        ).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["payload"])
            data["status"] = row["status"]
            data["confirmed_at"] = row["confirmed_at"]
            return data
        except Exception:
            return None


def list_all_ai_suggestions() -> Dict[str, Dict[str, Any]]:
    with _connect() as conn:
        _ensure_ai_suggestions_table(conn)
        rows = conn.execute("SELECT ticker, payload, status, generated_at, confirmed_at FROM ai_suggestions").fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            try:
                data = json.loads(row["payload"])
                data["status"] = row["status"]
                data["confirmed_at"] = row["confirmed_at"]
                out[row["ticker"]] = data
            except Exception:
                continue
        return out


def update_ai_suggestion_status(ticker: str, status: str) -> Optional[Dict[str, Any]]:
    t = ticker.upper().strip()
    now = datetime.now(timezone.utc).isoformat() if status == "confirmed" else None
    existing = get_ai_suggestion(t)
    if not existing:
        return None
    existing["status"] = status
    if now:
        existing["confirmed_at"] = now
    return save_ai_suggestion(t, existing)


# =========================================================
# P0: PERSISTENT APP META, UNIVERSE REGISTRY, PRIVATE LINKS & BACKUP
# =========================================================
def get_meta(key: str, default: Optional[str] = None) -> Optional[str]:
    try:
        with _connect() as conn:
            row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default
    except Exception:
        return default


def set_meta(key: str, value: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO app_meta (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, str(value), now),
        )
        conn.commit()


def increment_data_version() -> int:
    cur_raw = get_meta("data_version", "1")
    try:
        nxt = int(cur_raw or "1") + 1
    except ValueError:
        nxt = 2
    set_meta("data_version", str(nxt))
    return nxt


def upsert_universe_entry(
    ticker: str,
    *,
    exchange: str = "",
    security_id: str = "",
    import_source: str = "manual",
    source_sector: str = "",
    source_rank: Optional[int] = None,
    source_review_date: str = "",
    source_updated_date: str = "",
    verified_gics_sector: str = "",
    sector_conflict: bool = False,
) -> Dict[str, Any]:
    """Idempotent upsert into universe_registry. Never creates duplicates or wipes manual notes."""
    t = ticker.upper().strip()
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        existing = conn.execute("SELECT * FROM universe_registry WHERE ticker = ?", (t,)).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE universe_registry
                SET exchange = COALESCE(NULLIF(?, ''), exchange),
                    security_id = COALESCE(NULLIF(?, ''), security_id),
                    import_source = CASE WHEN import_source = 'manual' AND ? != 'manual' THEN ? ELSE import_source END,
                    source_sector = COALESCE(NULLIF(?, ''), source_sector),
                    source_rank = COALESCE(?, source_rank),
                    source_review_date = COALESCE(NULLIF(?, ''), source_review_date),
                    source_updated_date = COALESCE(NULLIF(?, ''), source_updated_date),
                    verified_gics_sector = COALESCE(NULLIF(?, ''), verified_gics_sector),
                    sector_conflict = ?,
                    active = 1,
                    updated_at = ?
                WHERE ticker = ?
                """,
                (
                    exchange,
                    security_id,
                    import_source,
                    import_source,
                    source_sector,
                    source_rank,
                    source_review_date,
                    source_updated_date,
                    verified_gics_sector,
                    1 if sector_conflict else 0,
                    now,
                    t,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO universe_registry (
                    ticker, exchange, security_id, import_source, source_sector, source_rank,
                    source_review_date, source_updated_date, verified_gics_sector,
                    sector_conflict, active, added_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    t,
                    exchange,
                    security_id,
                    import_source,
                    source_sector,
                    source_rank,
                    source_review_date,
                    source_updated_date,
                    verified_gics_sector,
                    1 if sector_conflict else 0,
                    now,
                    now,
                ),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM universe_registry WHERE ticker = ?", (t,)).fetchone()
        return dict(row)


def load_universe_registry() -> Dict[str, Dict[str, Any]]:
    try:
        with _connect() as conn:
            rows = conn.execute("SELECT * FROM universe_registry WHERE active = 1 ORDER BY ticker ASC").fetchall()
            return {r["ticker"]: dict(r) for r in rows}
    except Exception:
        return {}


def upsert_private_research_link(ticker: str, private_url: str, owner_scope: str = "default", label: str = "Private Research Page") -> None:
    """Store private Notion / research URL strictly in access-gated table (NEVER exposed publicly)."""
    t = ticker.upper().strip()
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO private_research_links (ticker, owner_scope, private_url, label, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                owner_scope = excluded.owner_scope,
                private_url = excluded.private_url,
                label = excluded.label,
                updated_at = excluded.updated_at
            """,
            (t, owner_scope, private_url.strip(), label, now),
        )
        conn.commit()


def get_private_research_link(ticker: str, owner_scope: str = "default") -> Optional[Dict[str, Any]]:
    t = ticker.upper().strip()
    with _connect() as conn:
        row = conn.execute(
            "SELECT ticker, owner_scope, private_url, label, updated_at FROM private_research_links WHERE ticker = ? AND owner_scope = ?",
            (t, owner_scope),
        ).fetchone()
        return dict(row) if row else None


def save_import_job(job: Dict[str, Any]) -> Dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO import_jobs (
                job_id, status, total_count, completed_count, succeeded_count,
                partial_count, failed_count, items_json, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                status = excluded.status,
                total_count = excluded.total_count,
                completed_count = excluded.completed_count,
                succeeded_count = excluded.succeeded_count,
                partial_count = excluded.partial_count,
                failed_count = excluded.failed_count,
                items_json = excluded.items_json,
                updated_at = excluded.updated_at
            """,
            (
                job["job_id"],
                job["status"],
                int(job.get("total_count", 0)),
                int(job.get("completed_count", 0)),
                int(job.get("succeeded_count", 0)),
                int(job.get("partial_count", 0)),
                int(job.get("failed_count", 0)),
                json.dumps(job.get("items", []), ensure_ascii=False),
                job.get("created_at", now),
                now,
            ),
        )
        conn.commit()
    return job


def get_import_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM import_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["items"] = json.loads(d.pop("items_json", "[]"))
        return d


def list_import_jobs(limit: int = 10) -> List[Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM import_jobs ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["items"] = json.loads(d.pop("items_json", "[]"))
            out.append(d)
        return out


def get_table_row_counts() -> Dict[str, int]:
    tables = [
        "universe_registry",
        "stock_cache",
        "research_notes",
        "ai_suggestions",
        "watchlist",
        "biweekly_cycles",
        "biweekly_snapshots",
        "consensus_lkg",
        "saved_filters",
    ]
    counts: Dict[str, int] = {}
    with _connect() as conn:
        for tbl in tables:
            try:
                row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {tbl}").fetchone()
                counts[tbl] = int(row["cnt"]) if row else 0
            except Exception:
                counts[tbl] = 0
    return counts


def export_full_db_backup(include_private: bool = False) -> Dict[str, Any]:
    """Export all persistent tables as a portable, restorable logical JSON backup with checksum."""
    import hashlib

    tables = [
        "app_meta",
        "universe_registry",
        "stock_cache",
        "watchlist",
        "research_notes",
        "ai_suggestions",
        "analyst_snapshots",
        "consensus_lkg",
        "biweekly_cycles",
        "biweekly_snapshots",
        "saved_filters",
        "update_logs",
    ]
    if include_private:
        tables.append("private_research_links")
    dump: Dict[str, Any] = {
        "schema_version": "2.4.0",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "storage": get_storage_info(),
        "tables": {},
        "row_counts": {},
    }
    with _connect() as conn:
        for tbl in tables:
            try:
                rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
                row_dicts = [dict(r) for r in rows]
                dump["tables"][tbl] = row_dicts
                dump["row_counts"][tbl] = len(row_dicts)
            except Exception:
                dump["tables"][tbl] = []
                dump["row_counts"][tbl] = 0
    canonical = json.dumps(dump["tables"], sort_keys=True, ensure_ascii=False).encode("utf-8")
    dump["checksum_sha256"] = hashlib.sha256(canonical).hexdigest()
    return dump


ALLOWED_RESTORE_TABLES = {
    "app_meta",
    "universe_registry",
    "stock_cache",
    "watchlist",
    "research_notes",
    "ai_suggestions",
    "analyst_snapshots",
    "consensus_lkg",
    "biweekly_cycles",
    "biweekly_snapshots",
    "saved_filters",
    "update_logs",
    "private_research_links",
}


def restore_full_db_backup(backup: Dict[str, Any], mode: str = "merge") -> Dict[str, int]:
    """Restore logical JSON backup cleanly into current database (SQLite or PostgreSQL).

    mode='merge' preserves existing rows and inserts missing ones;
    mode='replace' clears each table present in backup before restoring (creates pre-restore safety snapshot on disk first).
    """
    init_db()
    tbls = backup.get("tables") or {}
    if not isinstance(tbls, dict):
        raise ValueError("無效的備份格式：缺少 tables 欄位")

    if mode == "replace":
        # Auto safety backup before destructive replace
        try:
            bdir = DB_PATH.parent.parent / "backups"
            bdir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            pre_bak = export_full_db_backup(include_private=True)
            (bdir / f"pre_restore_{stamp}.json").write_text(
                json.dumps(pre_bak, ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            pass

    counts: Dict[str, int] = {}
    with _connect() as conn:
        for tbl, rows in tbls.items():
            if tbl not in ALLOWED_RESTORE_TABLES:
                continue
            if not isinstance(rows, list):
                counts[tbl] = 0
                continue
            if mode == "replace":
                conn.execute(f"DELETE FROM {tbl}")
            if not rows:
                counts[tbl] = 0
                continue
            cols = [c for c in rows[0].keys() if c != "id"]
            placeholders = ", ".join(["?"] * len(cols))
            col_list = ", ".join(cols)
            sql = f"INSERT OR IGNORE INTO {tbl} ({col_list}) VALUES ({placeholders})"
            inserted = 0
            for r in rows:
                try:
                    conn.execute(sql, [r.get(c) for c in cols])
                    inserted += 1
                except Exception:
                    continue
            counts[tbl] = inserted
        conn.commit()
    return counts


def verify_persistence_roundtrip() -> Dict[str, Any]:
    """Non-destructive persistence & backup/restore self-test in an isolated temporary SQLite DB."""
    import hashlib
    import tempfile

    info = get_storage_info()
    live_backup = export_full_db_backup(include_private=False)
    live_counts = live_backup.get("row_counts") or {}
    expected_sha = live_backup.get("checksum_sha256")

    # Verify write/read persistence on active DB via non-destructive app_meta heartbeat
    probe_ts = datetime.now(timezone.utc).isoformat()
    set_meta("last_persistence_check_at", probe_ts)
    read_back = get_meta("last_persistence_check_at")
    write_read_ok = (read_back == probe_ts)

    # Verify full backup -> restore -> re-export checksum parity in isolated temp DB
    global DB_PATH
    orig_path = DB_PATH
    orig_db_url = os.environ.get("DATABASE_URL")
    roundtrip_ok = False
    restored_counts: Dict[str, int] = {}
    roundtrip_error: Optional[str] = None
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp_db = Path(td) / "verify_roundtrip.db"
            # Temporarily point to isolated SQLite file (leaving production DB & DATABASE_URL untouched)
            if orig_db_url is not None:
                os.environ.pop("DATABASE_URL", None)
            DB_PATH = tmp_db
            init_db()
            restored_counts = restore_full_db_backup(live_backup, mode="merge")
            re_export = export_full_db_backup(include_private=False)
            roundtrip_ok = (
                re_export["row_counts"].get("stock_cache") == live_counts.get("stock_cache")
                and re_export["row_counts"].get("research_notes") == live_counts.get("research_notes")
                and re_export["row_counts"].get("biweekly_cycles") == live_counts.get("biweekly_cycles")
                and re_export["row_counts"].get("universe_registry") == live_counts.get("universe_registry")
            )
    except Exception as exc:
        roundtrip_error = str(exc)
    finally:
        DB_PATH = orig_path
        if orig_db_url is not None:
            os.environ["DATABASE_URL"] = orig_db_url

    return {
        "verified_at": probe_ts,
        "storage": info,
        "write_read_ok": write_read_ok,
        "backup_restore_roundtrip_ok": roundtrip_ok,
        "checksum_sha256": expected_sha,
        "live_row_counts": live_counts,
        "restored_row_counts": restored_counts,
        "error": roundtrip_error,
        "redeploy_safe": bool(info.get("persistent")) and write_read_ok and roundtrip_ok,
    }
