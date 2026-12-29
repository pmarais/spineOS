"""Gate 4 Test Suite: Shared SQLite/PostgreSQL Backend Matrix, PostgreSQL RLS Enforcement, and .spine Cross-Backend Roundtrip."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from spineos.engine import SpineEngine
from spineos.models import OCCConflictError, StaleContractError, ValidationError
from spineos.portable import export_snapshot, import_snapshot, render_markdown_mirror
from spineos.storage.base import StorageBackend
from spineos.storage.postgres import PostgresBackend
from spineos.storage.sqlite import SQLiteBackend


@pytest.fixture(scope="module")
def pg_dsn() -> Iterator[str | None]:
    """Yield SPINE_PG_DSN or spin up an ephemeral Unix-socket PostgreSQL cluster if available."""
    env_dsn = os.environ.get("SPINE_PG_DSN")
    if env_dsn:
        yield env_dsn
        return

    initdb_bin = shutil.which("initdb") or "/opt/homebrew/bin/initdb"
    pg_ctl_bin = shutil.which("pg_ctl") or "/opt/homebrew/bin/pg_ctl"
    if not (Path(initdb_bin).is_file() and Path(pg_ctl_bin).is_file()):
        yield None
        return

    base_dir = Path(tempfile.mkdtemp(prefix="spineos_pg_", dir="/tmp"))
    pgdata = base_dir / "data"
    sock_dir = base_dir / "sock"
    sock_dir.mkdir(parents=True, exist_ok=True)
    log_file = base_dir / "postgres.log"

    try:
        r_init = subprocess.run(
            [initdb_bin, "-D", str(pgdata), "-A", "trust", "--no-locale", "-E", "UTF8"],
            capture_output=True,
            text=True,
        )
        if r_init.returncode != 0:
            shutil.rmtree(base_dir, ignore_errors=True)
            yield None
            return

        r_start = subprocess.run(
            [
                pg_ctl_bin,
                "-D",
                str(pgdata),
                "-l",
                str(log_file),
                "-o",
                f"-F -h '' -k {sock_dir}",
                "start",
            ],
            capture_output=True,
            text=True,
        )
        if r_start.returncode != 0:
            shutil.rmtree(base_dir, ignore_errors=True)
            yield None
            return

        dsn = f"dbname=postgres host={sock_dir}"
        yield dsn
    finally:
        if (pgdata / "postmaster.pid").exists():
            subprocess.run(
                [pg_ctl_bin, "-D", str(pgdata), "-m", "immediate", "stop"],
                capture_output=True,
            )
        shutil.rmtree(base_dir, ignore_errors=True)


def _run_shared_engine_contract_occ_gate_workflow(backend: StorageBackend, tenant: str) -> None:
    """Dialect-agnostic test matrix exercising OCC, contracts, gates, proposals, FTS, and doctor."""
    engine = SpineEngine(backend)

    priv = Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes_raw().hex()

    owner = engine.register_principal(
        tenant_id=tenant,
        actor_id="owner_1",
        role="owner",
        raw_token=f"tok-owner-{tenant}",
        ed25519_pubkey=pub_hex,
    )
    operator = engine.register_principal(
        tenant_id=tenant,
        actor_id="op_1",
        role="operator",
        raw_token=f"tok-op-{tenant}",
    )
    agent = engine.register_principal(
        tenant_id=tenant,
        actor_id="agent_1",
        role="agent",
        raw_token=f"tok-agent-{tenant}",
    )

    # Token resolution check
    from spineos.server.auth import Authenticator

    resolved = Authenticator(backend).resolve_raw_token(f"tok-owner-{tenant}")
    assert resolved.tenant_id == tenant
    assert resolved.actor_id == "owner_1"

    engine.upsert_rule(
        owner,
        rule_id="kr_1",
        tier="kernel",
        match_target="*",
        statement="All decisions require clear rationale.",
    )
    engine.upsert_contract(
        owner,
        contract_id="ctr_1",
        expected_version=0,
        title="Interface Spec",
        spec={"protocol": "v1"},
    )
    engine.create_node(
        owner,
        node_id="root",
        title="Program Root",
        promise={"objective": "Deliver v2"},
        bind_contracts=["ctr_1"],
        initial_state={"next_action": "Kickoff"},
    )
    engine.create_node(
        owner,
        node_id="child_track",
        parent_id="root",
        title="Child Engineering Track",
        promise={"component": "storage"},
        initial_state={"next_action": "Build adapter"},
    )

    # Concurrent OCC race across 6 threads -> 1 winner, 5 OCCConflictError
    def race_commit(i: int) -> str:
        try:
            engine.commit(
                operator,
                node_id="child_track",
                expected_version=0,
                kind="step",
                summary=f"Step {i} with unique searchable token xylophone_alpha",
                patch={"winner": i, "next_action": "Verify"},
            )
            return "won"
        except OCCConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(race_commit, range(6)))
    assert results.count("won") == 1
    assert results.count("conflict") == 5

    # Bump contract -> child_track becomes STALE_CONTRACT via ancestor binding
    engine.upsert_contract(
        owner,
        contract_id="ctr_1",
        expected_version=1,
        title="Interface Spec",
        spec={"protocol": "v2"},
    )
    with pytest.raises(StaleContractError):
        engine.commit(
            operator,
            node_id="child_track",
            expected_version=1,
            kind="step",
            summary="Blocked by stale ancestor contract",
            patch={"next_action": "Reconcile"},
        )

    engine.commit(
        operator,
        node_id="child_track",
        expected_version=1,
        kind="reconcile_contract",
        summary="Reconciled ctr_1 v2",
        patch={"protocol": "v2", "next_action": "Stage release gate"},
        ack_contracts={"ctr_1": 2},
    )

    # Ed25519 Action Gate stage -> approve -> execute
    gate_payload = {"release_tag": "v2.0.0"}
    g_staged = engine.gate(
        agent,
        op="stage",
        node_id="child_track",
        gate_kind="action",
        action_verb="publish_release",
        criteria_or_payload=gate_payload,
        nonce="n42",
    )
    sig = priv.sign(f"{g_staged.gate_id}:{g_staged.payload_hash}".encode("utf-8")).hex()
    engine.gate(owner, op="approve", gate_id=g_staged.gate_id, approval_sig=sig)
    g_exec = engine.gate(
        operator,
        op="execute",
        gate_id=g_staged.gate_id,
        criteria_or_payload=gate_payload,
    )
    assert g_exec.status == "EXECUTED"

    # Proposal auto-rebase
    prop = engine.propose(
        agent,
        node_id="child_track",
        kind="decision",
        summary="Pinned memory: keep zero SQL outside storage backends.",
        patch={"sql_isolated": True},
    )
    engine.review_proposal(owner, proposal_id=prop.proposal_id, action="promote")

    # Full-text step search
    hits = engine.search_history(owner, node_id="root", query="xylophone_alpha")
    assert len(hits) == 1

    # Doctor must pass 100%
    report = engine.doctor(tenant)
    assert report.healthy, report.issues


def test_portable_spine_roundtrip_and_tamper_checksum_sqlite(tmp_path: Path) -> None:
    b1 = SQLiteBackend(tmp_path / "src_sqlite")
    _run_shared_engine_contract_occ_gate_workflow(b1, "roundtrip_t1")

    snap_1 = tmp_path / "snap1.spine"
    exp_meta_1 = export_snapshot(b1, "roundtrip_t1", snap_1)

    # Import into fresh SQLite backend and re-export -> byte-for-byte identical SHA-256!
    b2 = SQLiteBackend(tmp_path / "dst_sqlite")
    doc = import_snapshot(b2, snap_1)
    assert doc.healthy

    snap_2 = tmp_path / "snap2.spine"
    exp_meta_2 = export_snapshot(b2, "roundtrip_t1", snap_2)
    assert exp_meta_1["checksum_sha256"] == exp_meta_2["checksum_sha256"]
    assert snap_1.read_text(encoding="utf-8") == snap_2.read_text(encoding="utf-8")

    # Read-only Markdown mirror renders cleanly
    md_files = render_markdown_mirror(SpineEngine(b2), "roundtrip_t1", tmp_path / "mirror")
    assert len(md_files) == 3

    # Corrupting a byte in .spine snapshot fails checksum validation on import
    corrupted = tmp_path / "corrupted.spine"
    corrupted.write_text(
        snap_1.read_text(encoding="utf-8").replace("Program Root", "Tampered Root"),
        encoding="utf-8",
    )
    b3 = SQLiteBackend(tmp_path / "tampered_sqlite")
    with pytest.raises(ValidationError):
        import_snapshot(b3, corrupted)


class _RLSRecordingPgPoolHarness:
    """ANSI-SQL pool harness verifying PostgresBackend RLS DDL, SET LOCAL app.tenant_id, and %s execution."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.lock = threading.RLock()
        self.ddl_log: list[str] = []
        self.rls_tenant_log: list[str] = []
        self.rls_role_switches = 0
        self.token_configs: list[str] = []

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self.lock:
            raw = sqlite3.connect(str(self.db_path), isolation_level=None, check_same_thread=False)
            raw.row_factory = sqlite3.Row
            raw.execute("PRAGMA foreign_keys=ON")
            wrapper = _RLSRecordingPgConn(raw, self)
            try:
                yield wrapper
            finally:
                raw.close()

    def close(self) -> None:
        pass


class _RLSRecordingPgCursor:
    def __init__(self, rows: list[dict[str, Any]], rowcount: int):
        self._rows = rows
        self.rowcount = rowcount

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _RLSRecordingPgConn:
    def __init__(self, raw: sqlite3.Connection, pool: _RLSRecordingPgPoolHarness):
        self._raw = raw
        self._pool = pool
        self.current_tenant: str | None = None
        self.current_token_hash: str | None = None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self._raw.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._raw.execute("COMMIT")
        except Exception:
            self._raw.execute("ROLLBACK")
            raise
        finally:
            self.current_tenant = None
            self.current_token_hash = None

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> _RLSRecordingPgCursor:
        stripped = sql.strip()

        if stripped.startswith(("ALTER TABLE ", "DROP POLICY ", "CREATE POLICY ", "CREATE INDEX IF NOT EXISTS idx_commits_step_fts", "DO $$", "GRANT ", "REVOKE ", "CREATE OR REPLACE FUNCTION", "DROP TRIGGER ", "CREATE TRIGGER ")):
            self._pool.ddl_log.append(stripped)
            return _RLSRecordingPgCursor([], 0)

        if "FROM pg_roles" in stripped:
            return _RLSRecordingPgCursor([{"rolsuper": True, "rolbypassrls": True}], 1)

        if stripped == "SET LOCAL ROLE spineos_app_role":
            self._pool.rls_role_switches += 1
            return _RLSRecordingPgCursor([], 0)

        m_tenant = re.match(r"^SET LOCAL app\.tenant_id = '([^']+)'$", stripped)
        if m_tenant:
            self.current_tenant = m_tenant.group(1)
            self._pool.rls_tenant_log.append(self.current_tenant)
            return _RLSRecordingPgCursor([], 0)

        if stripped.startswith("SELECT set_config('app.token_sha256'"):
            self.current_token_hash = str(params[0])
            self._pool.token_configs.append(self.current_token_hash)
            return _RLSRecordingPgCursor([{"set_config": self.current_token_hash}], 1)

        if stripped.startswith(("SAVEPOINT ", "RELEASE SAVEPOINT ", "ROLLBACK TO SAVEPOINT ")):
            self._raw.execute(stripped)
            return _RLSRecordingPgCursor([], 0)

        # Translate PostgreSQL to_tsvector/to_tsquery FTS query into ANSI SQL verification
        if "to_tsvector(" in stripped:
            assert self.current_tenant is not None, "RLS app.tenant_id must be active before SELECT"
            ts_expr = str(params[0])
            terms = [t.replace(":*", "") for t in ts_expr.split(" & ")]
            tenant_param = params[1]
            assert tenant_param == self.current_tenant
            node_params = list(params[3:-1])
            limit_param = params[-1]
            node_clause = ""
            q_params: list[Any] = [tenant_param]
            if node_params:
                marks = ", ".join("?" for _ in node_params)
                node_clause = f" AND node_id IN ({marks})"
                q_params.extend(node_params)
            for term in terms:
                node_clause += " AND (summary LIKE ? OR patch_json LIKE ?)"
                q_params.extend([f"%{term}%", f"%{term}%"])
            q_params.append(limit_param)
            cur = self._raw.execute(
                f"SELECT * FROM commits WHERE tenant_id = ? AND kind = 'step'{node_clause} ORDER BY node_version DESC LIMIT ?",
                q_params,
            )
            return _RLSRecordingPgCursor([dict(r) for r in cur.fetchall()], cur.rowcount)

        # Enforce RLS invariant before running ANSI SQL query/mutation
        if not stripped.startswith("CREATE "):
            if "FROM principals WHERE token_sha256 =" in stripped:
                assert self.current_token_hash == params[0]
            else:
                assert self.current_tenant is not None, f"Missing SET LOCAL app.tenant_id before: {stripped}"

        sqlite_sql = stripped.replace(" ILIKE ", " LIKE ").replace("%s", "?")
        cur = self._raw.execute(sqlite_sql, tuple(params))
        rows = [dict(r) for r in cur.fetchall()] if cur.description else []
        if self.current_tenant is not None and rows:
            rows = [r for r in rows if r.get("tenant_id") == self.current_tenant]
        return _RLSRecordingPgCursor(rows, cur.rowcount)


def test_postgres_backend_rls_protocol_and_cross_backend_roundtrip(tmp_path: Path) -> None:
    """Exercise PostgresBackend end-to-end (RLS policies, SET LOCAL app.tenant_id, %s SQL, FTS, and .spine parity)."""
    pg_backend = object.__new__(PostgresBackend)
    harness = _RLSRecordingPgPoolHarness(tmp_path / "pg_ansi_sim.db")
    pg_backend.dsn = "postgresql://simulated/spineos"
    pg_backend.enforce_rls_role = True
    pg_backend._pool = harness  # type: ignore[assignment]
    pg_backend._schema_lock = threading.Lock()
    pg_backend._schema_ready = False
    pg_backend._use_rls_role = False
    from contextvars import ContextVar

    pg_backend._active_tx = ContextVar("pg_sim_tx", default=None)

    # 1. Run full shared OCC + Contracts + Ed25519 Gates + Proposals + FTS + Doctor matrix on PostgresBackend
    _run_shared_engine_contract_occ_gate_workflow(pg_backend, "pg_alpha")
    _run_shared_engine_contract_occ_gate_workflow(pg_backend, "pg_beta")

    # 2. Verify all 8 tables had ENABLE + FORCE ROW LEVEL SECURITY and tenant isolation policies configured
    ddl_joined = "\n".join(harness.ddl_log)
    for tbl in (
        "principals",
        "nodes",
        "commits",
        "contracts",
        "contract_bindings",
        "gates",
        "rules",
        "proposals",
    ):
        assert f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY" in ddl_joined
        assert f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY" in ddl_joined
    assert "current_setting('app.tenant_id', true)" in ddl_joined
    assert harness.rls_role_switches > 0
    assert "pg_alpha" in harness.rls_tenant_log
    assert "pg_beta" in harness.rls_tenant_log

    # 3. Verify PostgresBackend -> .spine -> SQLiteBackend -> .spine produces identical SHA-256 checksum!
    pg_snap = tmp_path / "pg_alpha.spine"
    pg_meta = export_snapshot(pg_backend, "pg_alpha", pg_snap)

    sqlite_dest = SQLiteBackend(tmp_path / "sqlite_dest")
    doc = import_snapshot(sqlite_dest, pg_snap)
    assert doc.healthy

    sqlite_snap = tmp_path / "sqlite_reexport.spine"
    sqlite_meta = export_snapshot(sqlite_dest, "pg_alpha", sqlite_snap)
    assert pg_meta["checksum_sha256"] == sqlite_meta["checksum_sha256"]
    assert pg_snap.read_text(encoding="utf-8") == sqlite_snap.read_text(encoding="utf-8")


def test_postgres_shared_matrix_rls_isolation_and_cross_backend_roundtrip(
    pg_dsn: str | None, tmp_path: Path
) -> None:
    if pg_dsn is None:
        pytest.skip("PostgreSQL cluster / SPINE_PG_DSN unavailable in restricted sandbox")

    pg_backend = PostgresBackend(pg_dsn)
    try:
        # 1. Run identical shared engine workflow on PostgreSQL MVCC + RLS
        _run_shared_engine_contract_occ_gate_workflow(pg_backend, "pg_tenant_alpha")
        _run_shared_engine_contract_occ_gate_workflow(pg_backend, "pg_tenant_beta")

        # 2. Prove database-level Row-Level Security (SET LOCAL app.tenant_id) blocks cross-tenant access
        with psycopg.connect(pg_dsn) as raw_conn:
            with raw_conn.transaction():
                raw_conn.execute("SET LOCAL ROLE spineos_app_role")
                raw_conn.execute("SET LOCAL app.tenant_id = 'pg_tenant_alpha'")

                # Unfiltered SELECT * FROM nodes MUST return ONLY pg_tenant_alpha rows!
                rows = raw_conn.execute("SELECT tenant_id, node_id FROM nodes").fetchall()
                assert len(rows) > 0
                assert {r[0] for r in rows} == {"pg_tenant_alpha"}

            # Attempting to INSERT a row for pg_tenant_beta while app.tenant_id='pg_tenant_alpha' MUST fail RLS WITH CHECK
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with raw_conn.transaction():
                    raw_conn.execute("SET LOCAL ROLE spineos_app_role")
                    raw_conn.execute("SET LOCAL app.tenant_id = 'pg_tenant_alpha'")
                    raw_conn.execute(
                        "INSERT INTO rules (tenant_id, rule_id, tier, match_target, statement, incident_ref, precondition_json, active, created_by, created_at) "
                        "VALUES ('pg_tenant_beta', 'rls_breach', 'kernel', '*', 'breach', '', NULL, 1, 'mallory', '2026-12-02T00:00:00Z')"
                    )

        # 3. Cross-backend .spine roundtrip: PostgreSQL -> .spine -> SQLite -> .spine -> identical SHA-256!
        pg_snap = tmp_path / "from_pg.spine"
        pg_meta = export_snapshot(pg_backend, "pg_tenant_alpha", pg_snap)

        sqlite_target = SQLiteBackend(tmp_path / "from_pg_sqlite")
        report_sqlite = import_snapshot(sqlite_target, pg_snap)
        assert report_sqlite.healthy

        sqlite_reexport = tmp_path / "reexport_from_sqlite.spine"
        sqlite_meta = export_snapshot(sqlite_target, "pg_tenant_alpha", sqlite_reexport)

        assert pg_meta["checksum_sha256"] == sqlite_meta["checksum_sha256"]
        assert pg_snap.read_text(encoding="utf-8") == sqlite_reexport.read_text(encoding="utf-8")

        # And SQLite -> .spine -> PostgreSQL import!
        sqlite_origin = SQLiteBackend(tmp_path / "sqlite_origin")
        _run_shared_engine_contract_occ_gate_workflow(sqlite_origin, "sqlite_to_pg_tenant")
        s2p_snap = tmp_path / "s2p.spine"
        s2p_meta = export_snapshot(sqlite_origin, "sqlite_to_pg_tenant", s2p_snap)

        report_pg = import_snapshot(pg_backend, s2p_snap)
        assert report_pg.healthy
        pg_reexport = tmp_path / "pg_reexport.spine"
        pg_re_meta = export_snapshot(pg_backend, "sqlite_to_pg_tenant", pg_reexport)
        assert s2p_meta["checksum_sha256"] == pg_re_meta["checksum_sha256"]
    finally:
        pg_backend.close()
