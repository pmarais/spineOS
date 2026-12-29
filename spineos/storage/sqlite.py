"""SQLite WAL StorageBackend implementation (1 .db file per tenant_id)."""

from __future__ import annotations

import re
import sqlite3
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from spineos.storage.base import (
    ANSI_SCHEMA_STATEMENTS,
    SCHEMA_TABLES,
    StorageBackend,
    compile_put,
    compile_select,
    validate_tenant_id,
)
from spineos.storage.migrate import apply_sqlite_migrations, restrict_path, restrict_sqlite_files

_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS commits_step_fts USING fts5(
    commit_id UNINDEXED,
    tenant_id UNINDEXED,
    node_id UNINDEXED,
    summary,
    patch_text
)
"""

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


@dataclass
class _ActiveSQLiteTx:
    conn: sqlite3.Connection
    depth: int = 1


class SQLiteBackend(StorageBackend):
    """File-per-tenant SQLite WAL backend implementing the 7 StorageBackend methods."""

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        restrict_path(self.data_dir, directory=True)
        self._locks_guard = threading.Lock()
        self._tenant_locks: dict[str, threading.RLock] = {}
        self._initialized: set[str] = set()
        self._active_tx: ContextVar[dict[str, _ActiveSQLiteTx] | None] = ContextVar(
            f"sqlite_tx_{id(self)}", default=None
        )

    def _get_lock(self, tenant_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._tenant_locks.get(tenant_id)
            if lock is None:
                lock = threading.RLock()
                self._tenant_locks[tenant_id] = lock
            return lock

    def _db_path(self, tenant_id: str) -> Path:
        validate_tenant_id(tenant_id)
        return self.data_dir / f"{tenant_id}.db"

    def _open_conn(self, db_path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        restrict_sqlite_files(db_path)
        return conn

    def init_tenant(self, tenant_id: str) -> None:
        validate_tenant_id(tenant_id)
        if tenant_id in self._initialized and self._db_path(tenant_id).exists():
            return
        with self._get_lock(tenant_id):
            db_path = self._db_path(tenant_id)
            conn = self._open_conn(db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                for stmt in ANSI_SCHEMA_STATEMENTS:
                    conn.execute(stmt)
                conn.execute(_FTS_DDL)
                apply_sqlite_migrations(conn)
                conn.execute("COMMIT")
                restrict_sqlite_files(db_path)
                self._initialized.add(tenant_id)
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def resolve_token(self, token_sha256: str) -> dict[str, Any] | None:
        cols = ", ".join(SCHEMA_TABLES["principals"].columns)
        sql = f"SELECT {cols} FROM principals WHERE token_sha256 = ? LIMIT 1"
        for db_path in sorted(self.data_dir.glob("*.db")):
            tenant_id = db_path.stem
            tx_map = self._active_tx.get()
            if tx_map and tenant_id in tx_map:
                row = tx_map[tenant_id].conn.execute(sql, (token_sha256,)).fetchone()
                if row is not None:
                    return dict(row)
                continue
            conn = self._open_conn(db_path)
            try:
                # Guard in case a .db file has not yet initialized principals table
                has_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='principals'"
                ).fetchone()
                if not has_tbl:
                    continue
                row = conn.execute(sql, (token_sha256,)).fetchone()
                if row is not None:
                    return dict(row)
            finally:
                conn.close()
        return None

    @contextmanager
    def transaction(self, tenant_id: str) -> Iterator[None]:
        self.init_tenant(tenant_id)
        tx_map = self._active_tx.get()
        if tx_map is not None and tenant_id in tx_map:
            active = tx_map[tenant_id]
            sp_name = f"sp_{active.depth}"
            active.depth += 1
            active.conn.execute(f"SAVEPOINT {sp_name}")
            try:
                yield
                active.conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            except Exception:
                active.conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                active.conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                raise
            finally:
                active.depth -= 1
            return

        lock = self._get_lock(tenant_id)
        with lock:
            conn = self._open_conn(self._db_path(tenant_id))
            new_map = dict(tx_map) if tx_map is not None else {}
            new_map[tenant_id] = _ActiveSQLiteTx(conn=conn, depth=1)
            token = self._active_tx.set(new_map)
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._active_tx.reset(token)
                conn.close()

    @contextmanager
    def _read_conn(self, tenant_id: str) -> Iterator[sqlite3.Connection]:
        self.init_tenant(tenant_id)
        tx_map = self._active_tx.get()
        if tx_map is not None and tenant_id in tx_map:
            yield tx_map[tenant_id].conn
            return
        conn = self._open_conn(self._db_path(tenant_id))
        try:
            yield conn
        finally:
            conn.close()

    def get_one(self, tenant_id: str, table: str, pk: dict[str, Any]) -> dict[str, Any] | None:
        rows = self.query(tenant_id, table, filters=pk, limit=1)
        return rows[0] if rows else None

    def query(
        self,
        tenant_id: str,
        table: str,
        filters: dict[str, Any] | None = None,
        order_by: list[tuple[str, str]] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql, params, empty = compile_select(
            table=table,
            tenant_id=tenant_id,
            placeholder="?",
            filters=filters,
            order_by=order_by,
            limit=limit,
        )
        if empty:
            return []
        with self._read_conn(tenant_id) as conn:
            cur = conn.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def put(
        self,
        tenant_id: str,
        table: str,
        row: dict[str, Any],
        *,
        expected_version: int | None = None,
    ) -> bool:
        sql, params = compile_put(
            table=table,
            tenant_id=tenant_id,
            row=row,
            placeholder="?",
            expected_version=expected_version,
        )
        tx_map = self._active_tx.get()
        if tx_map is not None and tenant_id in tx_map:
            conn = tx_map[tenant_id].conn
            cur = conn.execute(sql, params)
            changed = cur.rowcount > 0
            if changed and table == "commits" and row.get("kind") == "step":
                self._index_step_fts(conn, tenant_id, row)
            return changed

        with self.transaction(tenant_id):
            return self.put(tenant_id, table, row, expected_version=expected_version)

    @staticmethod
    def _index_step_fts(conn: sqlite3.Connection, tenant_id: str, row: dict[str, Any]) -> None:
        conn.execute("DELETE FROM commits_step_fts WHERE commit_id = ?", (row["commit_id"],))
        conn.execute(
            "INSERT INTO commits_step_fts (commit_id, tenant_id, node_id, summary, patch_text) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                row["commit_id"],
                tenant_id,
                row["node_id"],
                row["summary"],
                row["patch_json"],
            ),
        )

    def search_steps(
        self,
        tenant_id: str,
        node_ids: list[str] | None,
        query: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        if node_ids is not None and len(node_ids) == 0:
            return []
        tokens = _FTS_TOKEN_RE.findall(query)
        cols = ", ".join(f"c.{c}" for c in SCHEMA_TABLES["commits"].columns)

        with self._read_conn(tenant_id) as conn:
            if tokens:
                fts_expr = " AND ".join(f'"{tok}"*' for tok in tokens)
                params: list[Any] = [fts_expr, tenant_id]
                node_filter = ""
                if node_ids is not None:
                    marks = ", ".join("?" for _ in node_ids)
                    node_filter = f" AND c.node_id IN ({marks})"
                    params.extend(node_ids)
                params.append(int(limit))
                sql = (
                    f"SELECT {cols} FROM commits_step_fts f "
                    f"JOIN commits c ON c.commit_id = f.commit_id "
                    f"WHERE commits_step_fts MATCH ? AND c.tenant_id = ? AND c.kind = 'step'"
                    f"{node_filter} "
                    f"ORDER BY bm25(commits_step_fts), c.node_version DESC LIMIT ?"
                )
                return [dict(r) for r in conn.execute(sql, params).fetchall()]

            # Fallback substring match when query has no alphanumeric tokens
            like_pat = f"%{query.strip()}%"
            params = [tenant_id, like_pat, like_pat]
            node_filter = ""
            if node_ids is not None:
                marks = ", ".join("?" for _ in node_ids)
                node_filter = f" AND c.node_id IN ({marks})"
                params.extend(node_ids)
            params.append(int(limit))
            sql = (
                f"SELECT {cols} FROM commits c "
                f"WHERE c.tenant_id = ? AND c.kind = 'step' "
                f"AND (c.summary LIKE ? OR c.patch_json LIKE ?)"
                f"{node_filter} "
                f"ORDER BY c.node_version DESC LIMIT ?"
            )
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
