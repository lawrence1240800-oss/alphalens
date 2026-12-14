"""Dual-Engine Persistent Database Adapter (PostgreSQL via DATABASE_URL + SQLite WAL).

Ensures AlphaLens data survives container restarts, sleeps, and redeployments when
DATABASE_URL (PostgreSQL) or a persistent disk path (ALPHALENS_DB_PATH) is configured,
while keeping SQLite WAL zero-config for local Mac/Windows development & isolated tests.
"""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Sequence

try:
    import psycopg2
    import psycopg2.extras
    HAS_PSYCOPG2 = True
except ImportError:
    HAS_PSYCOPG2 = False


def get_database_url() -> str:
    return (os.environ.get("DATABASE_URL") or "").strip()


def is_postgres() -> bool:
    url = get_database_url()
    return url.startswith("postgres://") or url.startswith("postgresql://")


def get_app_mode() -> str:
    mode = (os.environ.get("ALPHALENS_MODE") or "production").strip().lower()
    return "demo" if mode == "demo" else "production"


def get_storage_diagnostics(sqlite_path: Path) -> Dict[str, Any]:
    on_render = bool(os.environ.get("RENDER") or os.environ.get("RENDER_SERVICE_ID"))
    pg = is_postgres()
    persistent_disk = bool(os.environ.get("ALPHALENS_PERSISTENT_DISK"))
    if pg:
        return {
            "backend": "postgresql",
            "persistent": True,
            "on_render": on_render,
            "app_mode": get_app_mode(),
            "warning": None,
        }
    is_persistent = (not on_render) or persistent_disk
    warn = None
    if on_render and not persistent_disk:
        warn = (
            "目前 Render 免費容器使用暫時性本機 SQLite（重啟、閒置休眠或重新部署會重置檔案系統）。"
            "請於 Render 環境變數設定免費外部 PostgreSQL DATABASE_URL（如 Neon / Supabase）以實現跨部署永久保存。"
        )
    return {
        "backend": "sqlite_wal",
        "persistent": is_persistent,
        "on_render": on_render,
        "db_path_name": sqlite_path.name,
        "app_mode": get_app_mode(),
        "warning": warn,
    }


def _translate_sql_for_pg(sql: str) -> str:
    """Translate SQLite DDL/DML idioms into PostgreSQL-compatible SQL."""
    s = sql
    s = re.sub(r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT", "SERIAL PRIMARY KEY", s, flags=re.IGNORECASE)
    if re.search(r"INSERT\s+OR\s+IGNORE\s+INTO", s, flags=re.IGNORECASE):
        s = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", s, flags=re.IGNORECASE)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    # Replace positional ? placeholders with %s
    s = s.replace("?", "%s")
    return s


class _PGConnectionWrapper:
    """Thin wrapper giving psycopg2 connections a sqlite3-compatible context & execute API."""

    def __init__(self, dsn: str) -> None:
        if not HAS_PSYCOPG2:
            raise RuntimeError("DATABASE_URL is set to PostgreSQL but psycopg2-binary is not installed.")
        if dsn.startswith("postgres://"):
            dsn = "postgresql://" + dsn[len("postgres://") :]
        self._conn = psycopg2.connect(dsn)

    def __enter__(self) -> "_PGConnectionWrapper":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            if exc_type is not None:
                self._conn.rollback()
            else:
                self._conn.commit()
        finally:
            self._conn.close()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        pg_sql = _translate_sql_for_pg(sql)
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(pg_sql, tuple(params) if params else None)
        return cur

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> Any:
        pg_sql = _translate_sql_for_pg(sql)
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.executemany(pg_sql, [tuple(p) for p in seq_of_params])
        return cur

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def open_connection(sqlite_path: Path) -> Any:
    if is_postgres():
        return _PGConnectionWrapper(get_database_url())
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(sqlite_path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=15000")
    except Exception:
        pass
    return conn
