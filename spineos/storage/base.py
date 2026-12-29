"""Abstract StorageBackend protocol (7 dialect-free methods) and portable ANSI SQL schema."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def validate_tenant_id(tenant_id: str) -> str:
    if not TENANT_ID_RE.match(tenant_id):
        raise ValueError(f"Invalid tenant_id: {tenant_id!r}")
    return tenant_id


@dataclass(frozen=True)
class TableSpec:
    name: str
    columns: tuple[str, ...]
    pk: tuple[str, ...]
    version_col: str | None = None
    immutable: bool = False


SCHEMA_TABLES: dict[str, TableSpec] = {
    "principals": TableSpec(
        name="principals",
        columns=(
            "tenant_id",
            "actor_id",
            "role",
            "token_sha256",
            "allowed_roots_json",
            "ed25519_pubkey",
            "created_at",
            "expires_at",
            "revoked",
        ),
        pk=("tenant_id", "actor_id"),
    ),
    "nodes": TableSpec(
        name="nodes",
        columns=(
            "tenant_id",
            "node_id",
            "parent_id",
            "title",
            "owner_id",
            "tags_json",
            "promise_json",
            "state_json",
            "status",
            "exploratory",
            "version",
            "created_at",
            "updated_at",
        ),
        pk=("tenant_id", "node_id"),
        version_col="version",
    ),
    "commits": TableSpec(
        name="commits",
        columns=(
            "commit_id",
            "tenant_id",
            "node_id",
            "node_version",
            "actor_id",
            "author_id",
            "kind",
            "summary",
            "patch_json",
            "prev_hash",
            "event_hash",
            "created_at",
            "reason",
        ),
        pk=("commit_id",),
        immutable=True,
    ),
    "contracts": TableSpec(
        name="contracts",
        columns=(
            "tenant_id",
            "contract_id",
            "version",
            "title",
            "spec_json",
            "spec_hash",
            "updated_by",
            "updated_at",
        ),
        pk=("tenant_id", "contract_id"),
        version_col="version",
    ),
    "contract_bindings": TableSpec(
        name="contract_bindings",
        columns=(
            "tenant_id",
            "node_id",
            "contract_id",
            "acked_version",
        ),
        pk=("tenant_id", "node_id", "contract_id"),
    ),
    "gates": TableSpec(
        name="gates",
        columns=(
            "tenant_id",
            "gate_id",
            "node_id",
            "unlocks_node_id",
            "gate_kind",
            "action_verb",
            "criteria_or_payload_json",
            "nonce",
            "payload_hash",
            "status",
            "auto_pass_on_source_done",
            "staged_by",
            "approved_by",
            "approval_sig",
            "created_at",
            "resolved_at",
        ),
        pk=("tenant_id", "gate_id"),
    ),
    "rules": TableSpec(
        name="rules",
        columns=(
            "tenant_id",
            "rule_id",
            "tier",
            "match_target",
            "statement",
            "incident_ref",
            "precondition_json",
            "active",
            "created_by",
            "created_at",
        ),
        pk=("tenant_id", "rule_id"),
    ),
    "proposals": TableSpec(
        name="proposals",
        columns=(
            "tenant_id",
            "proposal_id",
            "node_id",
            "base_version",
            "proposer_id",
            "kind",
            "summary",
            "patch_json",
            "status",
            "reviewed_by",
            "promoted_version",
            "created_at",
        ),
        pk=("tenant_id", "proposal_id"),
    ),
    "contract_versions": TableSpec(
        name="contract_versions",
        columns=(
            "tenant_id",
            "contract_id",
            "version",
            "title",
            "spec_json",
            "spec_hash",
            "updated_by",
            "updated_at",
            "reason",
        ),
        pk=("tenant_id", "contract_id", "version"),
        immutable=True,
    ),
    "run_records": TableSpec(
        name="run_records",
        columns=(
            "tenant_id",
            "run_id",
            "node_id",
            "record_json",
            "record_sha256",
            "outcome",
            "supersedes_run_id",
            "actor_id",
            "created_at",
        ),
        pk=("tenant_id", "run_id"),
        immutable=True,
    ),
    "raw_blobs": TableSpec(
        name="raw_blobs",
        columns=(
            "tenant_id",
            "sha256",
            "byte_size",
            "mime",
            "created_by",
            "created_at",
        ),
        pk=("tenant_id", "sha256"),
        immutable=True,
    ),
    "access_log": TableSpec(
        name="access_log",
        columns=(
            "event_id",
            "tenant_id",
            "actor_id",
            "action",
            "resource",
            "detail_json",
            "created_at",
        ),
        pk=("event_id",),
        immutable=True,
    ),
    "checkpoints": TableSpec(
        name="checkpoints",
        columns=(
            "tenant_id",
            "checkpoint_id",
            "root_hash",
            "payload_json",
            "signature",
            "pubkey",
            "created_at",
        ),
        pk=("tenant_id", "checkpoint_id"),
        immutable=True,
    ),
    "workspace_policy": TableSpec(
        name="workspace_policy",
        columns=(
            "tenant_id",
            "require_signed_approvals",
            "require_change_reason",
            "updated_by",
            "updated_at",
        ),
        pk=("tenant_id",),
    ),
}

APPEND_ONLY_TABLES: frozenset[str] = frozenset(
    {
        "commits",
        "contract_versions",
        "run_records",
        "raw_blobs",
        "access_log",
        "checkpoints",
    }
)

ANSI_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS principals (
        tenant_id TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        role TEXT NOT NULL,
        token_sha256 TEXT NOT NULL UNIQUE,
        allowed_roots_json TEXT NOT NULL,
        ed25519_pubkey TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT,
        revoked INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (tenant_id, actor_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS nodes (
        tenant_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        parent_id TEXT,
        title TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        tags_json TEXT NOT NULL,
        promise_json TEXT NOT NULL,
        state_json TEXT NOT NULL,
        status TEXT NOT NULL,
        exploratory INTEGER NOT NULL DEFAULT 0,
        version INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, node_id),
        FOREIGN KEY (tenant_id, parent_id) REFERENCES nodes(tenant_id, node_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS commits (
        commit_id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        node_version INTEGER NOT NULL,
        actor_id TEXT NOT NULL,
        author_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        patch_json TEXT NOT NULL,
        prev_hash TEXT NOT NULL,
        event_hash TEXT NOT NULL,
        created_at TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        UNIQUE (tenant_id, node_id, node_version),
        FOREIGN KEY (tenant_id, node_id) REFERENCES nodes(tenant_id, node_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS contracts (
        tenant_id TEXT NOT NULL,
        contract_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        title TEXT NOT NULL,
        spec_json TEXT NOT NULL,
        spec_hash TEXT NOT NULL,
        updated_by TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, contract_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS contract_bindings (
        tenant_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        contract_id TEXT NOT NULL,
        acked_version INTEGER NOT NULL,
        PRIMARY KEY (tenant_id, node_id, contract_id),
        FOREIGN KEY (tenant_id, node_id) REFERENCES nodes(tenant_id, node_id),
        FOREIGN KEY (tenant_id, contract_id) REFERENCES contracts(tenant_id, contract_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS gates (
        tenant_id TEXT NOT NULL,
        gate_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        unlocks_node_id TEXT,
        gate_kind TEXT NOT NULL,
        action_verb TEXT NOT NULL,
        criteria_or_payload_json TEXT NOT NULL,
        nonce TEXT NOT NULL,
        payload_hash TEXT NOT NULL,
        status TEXT NOT NULL,
        auto_pass_on_source_done INTEGER NOT NULL DEFAULT 0,
        staged_by TEXT NOT NULL,
        approved_by TEXT,
        approval_sig TEXT,
        created_at TEXT NOT NULL,
        resolved_at TEXT,
        PRIMARY KEY (tenant_id, gate_id),
        FOREIGN KEY (tenant_id, node_id) REFERENCES nodes(tenant_id, node_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rules (
        tenant_id TEXT NOT NULL,
        rule_id TEXT NOT NULL,
        tier TEXT NOT NULL,
        match_target TEXT NOT NULL,
        statement TEXT NOT NULL,
        incident_ref TEXT NOT NULL DEFAULT '',
        precondition_json TEXT,
        active INTEGER NOT NULL DEFAULT 1,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, rule_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS proposals (
        tenant_id TEXT NOT NULL,
        proposal_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        base_version INTEGER NOT NULL,
        proposer_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        patch_json TEXT NOT NULL,
        status TEXT NOT NULL,
        reviewed_by TEXT,
        promoted_version INTEGER,
        created_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, proposal_id),
        FOREIGN KEY (tenant_id, node_id) REFERENCES nodes(tenant_id, node_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_nodes_parent ON nodes(tenant_id, parent_id)",
    "CREATE INDEX IF NOT EXISTS idx_commits_node_ver ON commits(tenant_id, node_id, node_version)",
    "CREATE INDEX IF NOT EXISTS idx_commits_node_kind ON commits(tenant_id, node_id, kind, node_version)",
    "CREATE INDEX IF NOT EXISTS idx_bindings_contract ON contract_bindings(tenant_id, contract_id)",
    "CREATE INDEX IF NOT EXISTS idx_gates_node ON gates(tenant_id, node_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_gates_unlocks ON gates(tenant_id, unlocks_node_id, gate_kind, status)",
    "CREATE INDEX IF NOT EXISTS idx_rules_tier_target ON rules(tenant_id, tier, match_target, active)",
    "CREATE INDEX IF NOT EXISTS idx_proposals_node_status ON proposals(tenant_id, node_id, status)",
    """
    CREATE TABLE IF NOT EXISTS contract_versions (
        tenant_id TEXT NOT NULL,
        contract_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        title TEXT NOT NULL,
        spec_json TEXT NOT NULL,
        spec_hash TEXT NOT NULL,
        updated_by TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (tenant_id, contract_id, version)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_records (
        tenant_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        record_json TEXT NOT NULL,
        record_sha256 TEXT NOT NULL,
        outcome TEXT NOT NULL,
        supersedes_run_id TEXT,
        actor_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, run_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_blobs (
        tenant_id TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        byte_size INTEGER NOT NULL,
        mime TEXT NOT NULL,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, sha256)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS access_log (
        event_id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        action TEXT NOT NULL,
        resource TEXT NOT NULL,
        detail_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS checkpoints (
        tenant_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        root_hash TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        signature TEXT NOT NULL,
        pubkey TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id, checkpoint_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workspace_policy (
        tenant_id TEXT NOT NULL,
        require_signed_approvals INTEGER NOT NULL DEFAULT 0,
        require_change_reason INTEGER NOT NULL DEFAULT 0,
        updated_by TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (tenant_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_contract_versions ON contract_versions(tenant_id, contract_id, version)",
    "CREATE INDEX IF NOT EXISTS idx_run_records_node ON run_records(tenant_id, node_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_access_log_created ON access_log(tenant_id, created_at)",
)

_COMPARISON_OPS: dict[str, str] = {
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "ne": "!=",
}


def compile_select(
    table: str,
    tenant_id: str,
    placeholder: str,
    filters: dict[str, Any] | None = None,
    order_by: list[tuple[str, str]] | None = None,
    limit: int | None = None,
) -> tuple[str, list[Any], bool]:
    """Compile a validated ANSI SQL SELECT statement. Returns (sql, params, empty_shortcircuit)."""
    spec = SCHEMA_TABLES.get(table)
    if spec is None:
        raise ValueError(f"Unknown table: {table!r}")

    col_set = set(spec.columns)
    cols_sql = ", ".join(spec.columns)
    where_clauses = [f"tenant_id = {placeholder}"]
    params: list[Any] = [tenant_id]

    if filters:
        for col, val in filters.items():
            if col not in col_set:
                raise ValueError(f"Invalid filter column {col!r} for table {table!r}")
            if col == "tenant_id":
                continue
            if val is None:
                where_clauses.append(f"{col} IS NULL")
            elif isinstance(val, (list, set, frozenset)):
                seq = list(val)
                if not seq:
                    return "", [], True
                marks = ", ".join(placeholder for _ in seq)
                where_clauses.append(f"{col} IN ({marks})")
                params.extend(seq)
            elif isinstance(val, tuple) and len(val) == 2 and val[0] in _COMPARISON_OPS:
                op_sql = _COMPARISON_OPS[val[0]]
                where_clauses.append(f"{col} {op_sql} {placeholder}")
                params.append(val[1])
            else:
                where_clauses.append(f"{col} = {placeholder}")
                params.append(val)

    sql = f"SELECT {cols_sql} FROM {spec.name} WHERE " + " AND ".join(where_clauses)

    if order_by:
        order_parts: list[str] = []
        for col, direction in order_by:
            if col not in col_set:
                raise ValueError(f"Invalid order_by column {col!r} for table {table!r}")
            dir_upper = direction.upper()
            if dir_upper not in ("ASC", "DESC"):
                raise ValueError(f"Invalid sort direction: {direction!r}")
            order_parts.append(f"{col} {dir_upper}")
        sql += " ORDER BY " + ", ".join(order_parts)

    if limit is not None:
        sql += f" LIMIT {int(limit)}"

    return sql, params, False


def compile_put(
    table: str,
    tenant_id: str,
    row: dict[str, Any],
    placeholder: str,
    expected_version: int | None = None,
) -> tuple[str, list[Any]]:
    """Compile an ANSI SQL INSERT / UPSERT / CAS UPDATE statement."""
    spec = SCHEMA_TABLES.get(table)
    if spec is None:
        raise ValueError(f"Unknown table: {table!r}")

    full_row = dict(row)
    full_row["tenant_id"] = tenant_id
    missing = [c for c in spec.columns if c not in full_row]
    if missing:
        raise ValueError(f"Missing columns for {table}: {missing}")
    extra = set(full_row.keys()) - set(spec.columns)
    if extra:
        raise ValueError(f"Unknown columns for {table}: {sorted(extra)}")

    cols_sql = ", ".join(spec.columns)
    marks_sql = ", ".join(placeholder for _ in spec.columns)
    insert_vals = [full_row[c] for c in spec.columns]

    # Append-only table (commits) or explicit insert-only guard (expected_version == -1)
    if spec.immutable or expected_version == -1:
        sql = f"INSERT INTO {spec.name} ({cols_sql}) VALUES ({marks_sql}) ON CONFLICT DO NOTHING"
        return sql, insert_vals

    # Optimistic CAS update (or initial v1 creation when contract expected_version == 0)
    if expected_version is not None:
        if spec.version_col is None:
            raise ValueError(f"Table {table!r} does not support expected_version CAS")
        if table == "contracts" and expected_version == 0:
            pk_cols = ", ".join(spec.pk)
            sql = (
                f"INSERT INTO {spec.name} ({cols_sql}) VALUES ({marks_sql}) "
                f"ON CONFLICT ({pk_cols}) DO NOTHING"
            )
            return sql, insert_vals

        non_pk_cols = [c for c in spec.columns if c not in spec.pk]
        set_sql = ", ".join(f"{c} = {placeholder}" for c in non_pk_cols)
        where_parts = [f"{pk_c} = {placeholder}" for pk_c in spec.pk]
        where_parts.append(f"{spec.version_col} = {placeholder}")
        params = [full_row[c] for c in non_pk_cols] + [full_row[pk_c] for pk_c in spec.pk] + [expected_version]
        sql = f"UPDATE {spec.name} SET {set_sql} WHERE " + " AND ".join(where_parts)
        return sql, params

    # Standard idempotent upsert
    pk_cols = ", ".join(spec.pk)
    non_pk_cols = [c for c in spec.columns if c not in spec.pk]
    update_sql = ", ".join(f"{c} = EXCLUDED.{c}" for c in non_pk_cols)
    sql = (
        f"INSERT INTO {spec.name} ({cols_sql}) VALUES ({marks_sql}) "
        f"ON CONFLICT ({pk_cols}) DO UPDATE SET {update_sql}"
    )
    return sql, insert_vals


class StorageBackend(ABC):
    """Dialect-free persistence interface (strictly 7 methods)."""

    @abstractmethod
    def init_tenant(self, tenant_id: str) -> None:
        """Ensure schema and storage structures exist for tenant_id."""

    @abstractmethod
    def resolve_token(self, token_sha256: str) -> dict[str, Any] | None:
        """Look up a principal record by SHA-256 hashed Bearer token."""

    @abstractmethod
    def transaction(self, tenant_id: str) -> AbstractContextManager[None]:
        """Open a tenant-scoped atomic read-write transaction."""

    @abstractmethod
    def get_one(self, tenant_id: str, table: str, pk: dict[str, Any]) -> dict[str, Any] | None:
        """Fetch a single row by primary key within tenant_id."""

    @abstractmethod
    def query(
        self,
        tenant_id: str,
        table: str,
        filters: dict[str, Any] | None = None,
        order_by: list[tuple[str, str]] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Query rows from table matching tenant_id and optional filters."""

    @abstractmethod
    def put(
        self,
        tenant_id: str,
        table: str,
        row: dict[str, Any],
        *,
        expected_version: int | None = None,
    ) -> bool:
        """Insert, upsert, or CAS-update a row. Returns False on conflict/CAS miss."""

    @abstractmethod
    def search_steps(
        self,
        tenant_id: str,
        node_ids: list[str] | None,
        query: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Full-text search across historical 'step' commits scoped to allowed node_ids."""
