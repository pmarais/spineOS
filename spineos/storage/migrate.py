"""Schema migrations, append-only triggers, and restrictive filesystem permissions."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from spineos.storage.base import APPEND_ONLY_TABLES

# Columns added after the original v2 schema. Applied with ALTER TABLE when missing.
COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("principals", "expires_at", "TEXT"),
    ("principals", "revoked", "INTEGER NOT NULL DEFAULT 0"),
    ("commits", "reason", "TEXT NOT NULL DEFAULT ''"),
)


def restrict_path(path: Path, *, directory: bool = False) -> None:
    """Best-effort chmod: directories 0700, files 0600."""
    try:
        os.chmod(path, 0o700 if directory else 0o600)
    except OSError:
        pass


def restrict_sqlite_files(db_path: Path) -> None:
    restrict_path(db_path.parent, directory=True)
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(str(db_path) + suffix) if suffix else db_path
        if candidate.exists():
            restrict_path(candidate, directory=False)


def _sqlite_columns(conn: Any, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    names: set[str] = set()
    for row in rows:
        names.add(row["name"] if isinstance(row, dict) or hasattr(row, "keys") else row[1])
    return names


def apply_sqlite_migrations(conn: Any) -> None:
    for table, column, decl in COLUMN_MIGRATIONS:
        existing = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not existing:
            continue
        if column not in _sqlite_columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    for table in sorted(APPEND_ONLY_TABLES):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            continue
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS trg_{table}_no_update
            BEFORE UPDATE ON {table}
            BEGIN
                SELECT RAISE(ABORT, '{table} is append-only');
            END
            """
        )
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS trg_{table}_no_delete
            BEFORE DELETE ON {table}
            BEGIN
                SELECT RAISE(ABORT, '{table} is append-only');
            END
            """
        )


def apply_postgres_migrations(conn: Any) -> None:
    for table, column, decl in COLUMN_MIGRATIONS:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {decl}")

    conn.execute(
        """
        CREATE OR REPLACE FUNCTION spineos_forbid_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in sorted(APPEND_ONLY_TABLES):
        conn.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_update ON {table}")
        conn.execute(
            f"""
            CREATE TRIGGER trg_{table}_no_update
            BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE PROCEDURE spineos_forbid_mutation()
            """
        )
        conn.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_delete ON {table}")
        conn.execute(
            f"""
            CREATE TRIGGER trg_{table}_no_delete
            BEFORE DELETE ON {table}
            FOR EACH ROW EXECUTE PROCEDURE spineos_forbid_mutation()
            """
        )
