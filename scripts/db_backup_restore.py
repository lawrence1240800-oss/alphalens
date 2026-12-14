"""Logical Database Backup & Restore CLI for AlphaLens (SQLite <-> PostgreSQL).

Usage:
    ./.venv/bin/python scripts/db_backup_restore.py backup --out backups/logical_backup.json
    ./.venv/bin/python scripts/db_backup_restore.py restore --in backups/logical_backup.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import storage


def main() -> int:
    parser = argparse.ArgumentParser(description="AlphaLens logical DB backup/restore tool")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bak = sub.add_parser("backup", help="Export full logical JSON backup")
    p_bak.add_argument("--out", required=True, help="Output JSON path")
    p_bak.add_argument("--include-private", action="store_true", help="Include private_research_links (keep file local & private!)")

    p_res = sub.add_parser("restore", help="Restore logical JSON backup into configured DB (SQLite or DATABASE_URL Postgres)")
    p_res.add_argument("--in", dest="inp", required=True, help="Input JSON path")

    args = parser.parse_args()
    storage.init_db()

    if args.cmd == "backup":
        dump = storage.export_full_db_backup(include_private=args.include_private)
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(dump, ensure_ascii=False, indent=2), encoding="utf-8")
        summary = {k: len(v) for k, v in dump["tables"].items()}
        print(f"Backup written to {out_p} ({dump['storage']['backend']}): {summary}")
        return 0

    if args.cmd == "restore":
        inp_p = Path(args.inp)
        data = json.loads(inp_p.read_text(encoding="utf-8"))
        counts = storage.restore_full_db_backup(data)
        print(f"Restored into {storage.get_storage_info()['backend']}: {counts}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
