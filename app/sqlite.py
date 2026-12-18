"""Read-only access to the LaneSure claims database."""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = Path(os.environ.get("DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.environ.get("DB_PATH", DATA_ROOT / "database" / "lanesure_claims.db"))


def connect() -> sqlite3.Connection:
    """Open a fresh, read-only connection (safe for concurrent API requests)."""
    uri = f"file:{DB_PATH.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def one(sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    with closing(connect()) as conn:
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None


def all_rows(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with closing(connect()) as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def table_count(table: str, where: str = "", params: tuple[Any, ...] = ()) -> int:
    # Callers only pass fixed, internal table/where fragments.
    sql = f"SELECT COUNT(*) FROM {table}" + (f" WHERE {where}" if where else "")
    with closing(connect()) as conn:
        return int(conn.execute(sql, params).fetchone()[0])
