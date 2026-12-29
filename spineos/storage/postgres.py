"""PostgreSQL MVCC + Row-Level Security (RLS) StorageBackend implementation."""

from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator

from spineos.storage.base import (
    ANSI_SCHEMA_STATEMENTS,
    APPEND_ONLY_TABLES,
    SCHEMA_TABLES,
    StorageBackend,
    compile_put,
    compile_select,
    validate_tenant_id,
)
from spineos.storage.migrate import apply_postgres_migrations

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
except ImportError:  # pragma: no cover - optional [postgres] extra
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]
    ConnectionPool = None  # type: ignore[assignment,misc]

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_RLS_APP_ROLE = "spineos_app_role"


@dataclass
class _ActivePgTx:
    conn: Any
    depth: int = 1


class PostgresBackend(StorageBackend):
    """Shared-schema PostgreSQL MVCC + RLS backend implementing the 7 StorageBackend methods."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 10,
        enforce_rls_role: bool = True,
    ):
        if psycopg is None or ConnectionPool is None:
            raise RuntimeError(
                "PostgreSQL support requires psycopg[binary,pool]>=3.2 (pip install 'spineos[postgres]')"
            )
        self.dsn = dsn
        self.enforce_rls_role = enforce_rls_role
        self._pool = ConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            kwargs={"row_factory": dict_row, "autocommit": True},
        )
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        self._use_rls_role = False
        self._active_tx: ContextVar[dict[str, _ActivePgTx] | None] = ContextVar(
            f"pg_tx_{id(self)}", default=None
        )

    def close(self) -> None:
        self._pool.close()

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            with self._pool.connection() as conn:
                with conn.transaction():
                    for stmt in ANSI_SCHEMA_STATEMENTS:
                        conn.execute(stmt)
                    apply_postgres_migrations(conn)

                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_commits_step_fts ON commits "
                        "USING GIN (to_tsvector('simple', coalesce(summary, '') || ' ' || coalesce(patch_json, ''))) "
                        "WHERE kind = 'step'"
                    )

                    # Configure Row-Level Security across all 8 tables
                    for tbl in SCHEMA_TABLES:
                        conn.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
                        conn.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY")
                        if tbl == "principals":
                            conn.execute("DROP POLICY IF EXISTS spine_principals_select ON principals")
                            conn.execute(
                                "CREATE POLICY spine_principals_select ON principals FOR SELECT "
                                "USING ("
                                "tenant_id = current_setting('app.tenant_id', true) "
                                "OR token_sha256 = current_setting('app.token_sha256', true)"
                                ")"
                            )
                            conn.execute("DROP POLICY IF EXISTS spine_principals_insert ON principals")
                            conn.execute(
                                "CREATE POLICY spine_principals_insert ON principals FOR INSERT "
                                "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
                            )
                            conn.execute("DROP POLICY IF EXISTS spine_principals_update ON principals")
                            conn.execute(
                                "CREATE POLICY spine_principals_update ON principals FOR UPDATE "
                                "USING (tenant_id = current_setting('app.tenant_id', true)) "
                                "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
                            )
                            conn.execute("DROP POLICY IF EXISTS spine_principals_delete ON principals")
                            conn.execute(
                                "CREATE POLICY spine_principals_delete ON principals FOR DELETE "
                                "USING (tenant_id = current_setting('app.tenant_id', true))"
                            )
                        else:
                            conn.execute(f"DROP POLICY IF EXISTS spine_tenant_isolation ON {tbl}")
                            conn.execute(
                                f"CREATE POLICY spine_tenant_isolation ON {tbl} "
                                f"USING (tenant_id = current_setting('app.tenant_id', true)) "
                                f"WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
                            )

                    role_info = conn.execute(
                        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
                    ).fetchone()
                    if (
                        self.enforce_rls_role
                        and role_info is not None
                        and (role_info["rolsuper"] or role_info["rolbypassrls"])
                    ):
                        conn.execute(
                            f"DO $$ BEGIN "
                            f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{_RLS_APP_ROLE}') THEN "
                            f"CREATE ROLE {_RLS_APP_ROLE} NOLOGIN NOBYPASSRLS; "
                            f"END IF; "
                            f"END $$"
                        )
                        conn.execute(f"GRANT USAGE ON SCHEMA public TO {_RLS_APP_ROLE}")
                        conn.execute(
                            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {_RLS_APP_ROLE}"
                        )
                        for append_tbl in sorted(APPEND_ONLY_TABLES):
                            conn.execute(
                                f"REVOKE UPDATE, DELETE ON {append_tbl} FROM {_RLS_APP_ROLE}"
                            )
                            conn.execute(
                                f"GRANT SELECT, INSERT ON {append_tbl} TO {_RLS_APP_ROLE}"
                            )
                        self._use_rls_role = True

            self._schema_ready = True

    def _activate_tenant_rls(self, conn: Any, tenant_id: str) -> None:
        validate_tenant_id(tenant_id)
        if self._use_rls_role:
            conn.execute(f"SET LOCAL ROLE {_RLS_APP_ROLE}")
        conn.execute(f"SET LOCAL app.tenant_id = '{tenant_id}'")

    def init_tenant(self, tenant_id: str) -> None:
        validate_tenant_id(tenant_id)
        self._ensure_schema()

    def resolve_token(self, token_sha256: str) -> dict[str, Any] | None:
        if not _HEX64_RE.match(token_sha256):
            return None
        self._ensure_schema()
        cols = ", ".join(SCHEMA_TABLES["principals"].columns)
        sql = f"SELECT {cols} FROM principals WHERE token_sha256 = %s LIMIT 1"

        with self._pool.connection() as conn:
            with conn.transaction():
                if self._use_rls_role:
                    conn.execute(f"SET LOCAL ROLE {_RLS_APP_ROLE}")
                conn.execute("SELECT set_config('app.token_sha256', %s, true)", (token_sha256,))
                row = conn.execute(sql, (token_sha256,)).fetchone()
                return dict(row) if row is not None else None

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

        with self._pool.connection() as conn:
            new_map = dict(tx_map) if tx_map is not None else {}
            new_map[tenant_id] = _ActivePgTx(conn=conn, depth=1)
            token = self._active_tx.set(new_map)
            try:
                with conn.transaction():
                    self._activate_tenant_rls(conn, tenant_id)
                    yield
            finally:
                self._active_tx.reset(token)

    @contextmanager
    def _tenant_conn(self, tenant_id: str) -> Iterator[Any]:
        self.init_tenant(tenant_id)
        tx_map = self._active_tx.get()
        if tx_map is not None and tenant_id in tx_map:
            yield tx_map[tenant_id].conn
            return
        with self._pool.connection() as conn:
            with conn.transaction():
                self._activate_tenant_rls(conn, tenant_id)
                yield conn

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
            placeholder="%s",
            filters=filters,
            order_by=order_by,
            limit=limit,
        )
        if empty:
            return []
        with self._tenant_conn(tenant_id) as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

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
            placeholder="%s",
            expected_version=expected_version,
        )
        tx_map = self._active_tx.get()
        if tx_map is not None and tenant_id in tx_map:
            cur = tx_map[tenant_id].conn.execute(sql, params)
            return bool(cur.rowcount and cur.rowcount > 0)

        with self.transaction(tenant_id):
            return self.put(tenant_id, table, row, expected_version=expected_version)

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
        cols = ", ".join(SCHEMA_TABLES["commits"].columns)

        with self._tenant_conn(tenant_id) as conn:
            if tokens:
                ts_expr = " & ".join(f"{tok}:*" for tok in tokens)
                params: list[Any] = [ts_expr, tenant_id, ts_expr]
                node_filter = ""
                if node_ids is not None:
                    marks = ", ".join("%s" for _ in node_ids)
                    node_filter = f" AND node_id IN ({marks})"
                    params.extend(node_ids)
                params.append(int(limit))
                sql = (
                    f"SELECT {cols} FROM commits "
                    f"WHERE to_tsvector('simple', coalesce(summary, '') || ' ' || coalesce(patch_json, '')) "
                    f"@@ to_tsquery('simple', %s) "
                    f"AND tenant_id = %s AND kind = 'step'{node_filter} "
                    f"ORDER BY ts_rank(to_tsvector('simple', coalesce(summary, '') || ' ' || coalesce(patch_json, '')), "
                    f"to_tsquery('simple', %s)) DESC, node_version DESC LIMIT %s"
                )
                return [dict(r) for r in conn.execute(sql, params).fetchall()]

            like_pat = f"%{query.strip()}%"
            params = [tenant_id, like_pat, like_pat]
            node_filter = ""
            if node_ids is not None:
                marks = ", ".join("%s" for _ in node_ids)
                node_filter = f" AND node_id IN ({marks})"
                params.extend(node_ids)
            params.append(int(limit))
            sql = (
                f"SELECT {cols} FROM commits "
                f"WHERE tenant_id = %s AND kind = 'step' "
                f"AND (summary ILIKE %s OR patch_json ILIKE %s){node_filter} "
                f"ORDER BY node_version DESC LIMIT %s"
            )
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
