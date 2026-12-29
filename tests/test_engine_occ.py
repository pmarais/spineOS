"""Gate 1 Test Suite: OCC, Hash-Chain Tamper Detection, Proposals Auto-Rebase, Contracts, Rule Caps, Doctor."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from spineos.engine import SpineEngine
from spineos.hashing import canonical_json, compute_commit_hash
from spineos.models import (
    OCCConflictError,
    PermissionDeniedError,
    PreconditionFailedError,
    Principal,
    ProposalConflictError,
    StaleContractError,
    ValidationError,
)
from spineos.storage.base import StorageBackend
from spineos.storage.sqlite import SQLiteBackend


@pytest.fixture()
def engine_ctx(tmp_path: Path) -> tuple[SpineEngine, SQLiteBackend, dict[str, Principal]]:
    backend = SQLiteBackend(tmp_path / "tenants")
    engine = SpineEngine(backend)
    tenant = "acme_rd"

    owner = engine.register_principal(
        tenant_id=tenant,
        actor_id="alice",
        role="owner",
        raw_token="tok-owner-alice",
    )
    operator = engine.register_principal(
        tenant_id=tenant,
        actor_id="bob",
        role="operator",
        raw_token="tok-op-bob",
    )
    agent = engine.register_principal(
        tenant_id=tenant,
        actor_id="agent_claude",
        role="agent",
        raw_token="tok-agent-claude",
    )
    auditor = engine.register_principal(
        tenant_id=tenant,
        actor_id="eve_audit",
        role="auditor",
        raw_token="tok-audit-eve",
    )
    return engine, backend, {
        "owner": owner,
        "operator": operator,
        "agent": agent,
        "auditor": auditor,
    }


def test_storage_backend_has_strictly_seven_abstract_methods() -> None:
    assert StorageBackend.__abstractmethods__ == frozenset(
        {
            "init_tenant",
            "resolve_token",
            "transaction",
            "get_one",
            "query",
            "put",
            "search_steps",
        }
    )


def test_occ_commit_conflict_returns_fresh_open_node_and_concurrent_race(
    engine_ctx: tuple[SpineEngine, SQLiteBackend, dict[str, Principal]],
) -> None:
    engine, _, actors = engine_ctx
    owner = actors["owner"]
    operator = actors["operator"]

    engine.create_node(
        owner,
        node_id="prog_1",
        title="Synthesis Campaign",
        promise={"goal": "IC50 < 10nM", "deadline": "2027-03-01"},
        initial_state={"next_action": "Run assay batch 1"},
    )

    c1 = engine.commit(
        owner,
        node_id="prog_1",
        expected_version=0,
        kind="step",
        summary="Completed assay batch 1",
        patch={"batch_1_ic50_nm": 42.5, "next_action": "Optimize R1 group"},
    )
    assert c1.node_version == 1
    genesis = engine.node_history(owner, node_id="prog_1")["commits"][0]
    assert genesis["kind"] == "genesis"
    assert c1.prev_hash == genesis["event_hash"]

    # Stale expected_version=0 triggers 409 OCCConflictError carrying fresh open_node
    with pytest.raises(OCCConflictError) as exc_info:
        engine.commit(
            operator,
            node_id="prog_1",
            expected_version=0,
            kind="step",
            summary="Stale write attempt",
            patch={"batch_1_ic50_nm": 99.0, "next_action": "Retry"},
        )
    err = exc_info.value
    assert err.status_code == 409
    assert err.details["actual_version"] == 1
    assert err.details["open_node"]["node"]["version"] == 1
    assert err.details["open_node"]["node"]["state"]["batch_1_ic50_nm"] == 42.5

    # Concurrent 8-thread race targeting expected_version=1 -> exactly 1 winner, 7 OCC conflicts
    def worker(idx: int) -> str:
        try:
            engine.commit(
                operator,
                node_id="prog_1",
                expected_version=1,
                kind="step",
                summary=f"Parallel worker {idx}",
                patch={f"worker_{idx}": True, "next_action": f"Follow up {idx}"},
            )
            return "won"
        except OCCConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(worker, range(8)))

    assert outcomes.count("won") == 1
    assert outcomes.count("conflict") == 7

    report = engine.doctor(owner.tenant_id)
    assert report.healthy, report.issues


def test_commit_hash_chain_and_timestamp_tamper_evidence(
    engine_ctx: tuple[SpineEngine, SQLiteBackend, dict[str, Principal]],
    tmp_path: Path,
) -> None:
    engine, _, actors = engine_ctx
    owner = actors["owner"]

    engine.create_node(
        owner,
        node_id="litigation_1",
        title="Discovery Track",
        promise={"matter": "Patent #9912"},
        initial_state={"next_action": "File motion"},
    )
    c1 = engine.commit(
        owner,
        node_id="litigation_1",
        expected_version=0,
        kind="decision",
        summary="Chose Delaware venue based on prior claim construction.",
        patch={"venue": "D.Del", "next_action": "Serve initial disclosures"},
    )
    c2 = engine.commit(
        owner,
        node_id="litigation_1",
        expected_version=1,
        kind="promise_amend",
        summary="Extended discovery deadline by stipulation.",
        patch={"promise": {"deadline": "2027-06-30"}, "next_action": "Schedule depositions"},
    )
    assert c2.prev_hash == c1.event_hash

    # Verify event_hash matches exact canonical specification
    recomputed = compute_commit_hash(
        tenant_id=owner.tenant_id,
        node_id="litigation_1",
        node_version=1,
        prev_hash=c1.prev_hash,
        actor_id="alice",
        author_id="alice",
        kind="decision",
        summary="Chose Delaware venue based on prior claim construction.",
        patch_json=canonical_json({"venue": "D.Del", "next_action": "Serve initial disclosures"}),
        created_at=c1.created_at,
    )
    assert recomputed == c1.event_hash

    # Mutate created_at directly in SQLite behind engine's back -> doctor MUST catch tamper
    db_file = tmp_path / "tenants" / f"{owner.tenant_id}.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("DROP TRIGGER IF EXISTS trg_commits_no_update")
    conn.execute(
        "UPDATE commits SET created_at = '2099-01-01T00:00:00Z' WHERE commit_id = ?",
        (c1.commit_id,),
    )
    conn.commit()
    conn.close()

    tampered_report = engine.doctor(owner.tenant_id)
    assert not tampered_report.healthy
    codes = {issue.code for issue in tampered_report.issues}
    assert "COMMIT_HASH_TAMPERED" in codes


def test_pinned_summary_cap_and_non_terminal_next_action_and_kernel_cap(
    engine_ctx: tuple[SpineEngine, SQLiteBackend, dict[str, Principal]],
) -> None:
    engine, _, actors = engine_ctx
    owner = actors["owner"]

    engine.create_node(
        owner,
        node_id="track_rules",
        title="Rule Validation Track",
        promise={"scope": "validation"},
        tags=["chemistry"],
        initial_state={"next_action": "Start"},
    )

    # 281-char decision summary rejected
    with pytest.raises(ValidationError):
        engine.commit(
            owner,
            node_id="track_rules",
            expected_version=0,
            kind="decision",
            summary="x" * 281,
            patch={"next_action": "Continue"},
        )

    # Clearing next_action while status=='open' rejected
    with pytest.raises(PreconditionFailedError):
        engine.commit(
            owner,
            node_id="track_rules",
            expected_version=0,
            kind="step",
            summary="Cleared next_action illegally",
            patch={"next_action": ""},
        )

    # Declarative tag rule precondition required_state_keys
    engine.upsert_rule(
        owner,
        rule_id="chem_purity_req",
        tier="tag",
        match_target="chemistry",
        statement="Every chemistry step must record hplc_purity.",
        incident_ref="INC-14",
        precondition={"required_state_keys": ["hplc_purity"]},
    )
    with pytest.raises(PreconditionFailedError) as pre_err:
        engine.commit(
            owner,
            node_id="track_rules",
            expected_version=0,
            kind="step",
            summary="Synthesized analog without purity",
            patch={"yield_pct": 78, "next_action": "Test bioactivity"},
        )
    assert pre_err.value.details["rule_id"] == "chem_purity_req"

    # Satisfying required_state_keys succeeds
    engine.commit(
        owner,
        node_id="track_rules",
        expected_version=0,
        kind="step",
        summary="Synthesized analog with purity",
        patch={"yield_pct": 78, "hplc_purity": 98.4, "next_action": "Test bioactivity"},
    )

    # Kernel rule cap invariant: >10 active kernel rules rejected
    for i in range(10):
        engine.upsert_rule(
            owner,
            rule_id=f"kr_{i}",
            tier="kernel",
            match_target="*",
            statement=f"Kernel invariant {i}",
        )
    with pytest.raises(ValidationError) as cap_err:
        engine.upsert_rule(
            owner,
            rule_id="kr_11th",
            tier="kernel",
            match_target="*",
            statement="11th kernel rule",
        )
    assert cap_err.value.code == "KERNEL_RULE_CAP_EXCEEDED"
    assert engine.doctor(owner.tenant_id).healthy


def test_proposals_disjoint_auto_rebase_and_field_conflict(
    engine_ctx: tuple[SpineEngine, SQLiteBackend, dict[str, Principal]],
) -> None:
    engine, _, actors = engine_ctx
    owner = actors["owner"]
    agent = actors["agent"]

    engine.create_node(
        owner,
        node_id="node_prop",
        title="Autonomous Queue Node",
        promise={"deliverable": "Benchmark"},
        initial_state={"next_action": "Collect metrics"},
    )

    # Agent cannot commit directly to non-exploratory node
    with pytest.raises(PermissionDeniedError):
        engine.commit(
            agent,
            node_id="node_prop",
            expected_version=0,
            kind="step",
            summary="Direct write",
            patch={"next_action": "Hack"},
        )

    # Agent submits two proposals at base_version=0: one disjoint, one conflicting
    prop_disjoint = engine.propose(
        agent,
        node_id="node_prop",
        kind="step",
        summary="Measured latency p99",
        patch={"latency_p99_ms": 14.2},
    )
    prop_conflict = engine.propose(
        agent,
        node_id="node_prop",
        kind="step",
        summary="Proposed throughput number",
        patch={"throughput_rps": 900},
    )

    # Operator commits v1 modifying throughput_rps (leaves latency_p99_ms untouched)
    engine.commit(
        owner,
        node_id="node_prop",
        expected_version=0,
        kind="step",
        summary="Authoritative throughput run",
        patch={"throughput_rps": 1250, "next_action": "Merge agent latency"},
    )

    # Promoting prop_disjoint auto-rebases cleanly onto v1 -> v2, preserving author_id='agent_claude'
    promoted = engine.review_proposal(
        owner, proposal_id=prop_disjoint.proposal_id, action="promote"
    )
    assert promoted["proposal"]["status"] == "PROMOTED"
    assert promoted["proposal"]["promoted_version"] == 2
    assert promoted["commit"]["actor_id"] == "alice"
    assert promoted["commit"]["author_id"] == "agent_claude"

    # Promoting prop_conflict fails with 409 ProposalConflictError listing ['throughput_rps']
    with pytest.raises(ProposalConflictError) as p_err:
        engine.review_proposal(
            owner, proposal_id=prop_conflict.proposal_id, action="promote"
        )
    assert p_err.value.details["conflicting_keys"] == ["throughput_rps"]
    assert engine.doctor(owner.tenant_id).healthy


def test_versioned_contracts_stale_rejection_and_ack_reconciliation(
    engine_ctx: tuple[SpineEngine, SQLiteBackend, dict[str, Principal]],
) -> None:
    engine, _, actors = engine_ctx
    owner = actors["owner"]
    operator = actors["operator"]

    c_v1 = engine.upsert_contract(
        owner,
        contract_id="api_schema",
        expected_version=0,
        title=" Assay Payload Schema ",
        spec={"units": "uM", "schema_rev": 1},
    )
    assert c_v1["version"] == 1

    engine.create_node(
        owner,
        node_id="assay_track",
        title="Assay Pipeline",
        promise={"target": "EGFR"},
        bind_contracts=["api_schema"],
        initial_state={"next_action": "Ingest plate 1"},
    )

    # Bump contract to v2 (units changed uM -> nM)
    engine.upsert_contract(
        owner,
        contract_id="api_schema",
        expected_version=1,
        title="Assay Payload Schema",
        spec={"units": "nM", "schema_rev": 2},
    )

    # Unacknowledged commit is mechanically blocked with 409 STALE_CONTRACT
    with pytest.raises(StaleContractError) as stale_err:
        engine.commit(
            operator,
            node_id="assay_track",
            expected_version=0,
            kind="step",
            summary="Uploaded plate 1 in old uM units",
            patch={"plate_1_ic50": 0.05, "next_action": "Plate 2"},
        )
    assert stale_err.value.status_code == 409
    assert stale_err.value.details["stale_contracts"][0]["contract_id"] == "api_schema"
    assert stale_err.value.details["open_node"]["bound_contracts"][0]["is_stale"] is True

    # Reconciling with ack_contracts={"api_schema": 2} succeeds atomically
    c_reconciled = engine.commit(
        operator,
        node_id="assay_track",
        expected_version=0,
        kind="reconcile_contract",
        summary="Converted pipeline units to nM per api_schema v2",
        patch={"plate_1_ic50": 50.0, "units": "nM", "next_action": "Plate 2"},
        ack_contracts={"api_schema": 2},
    )
    assert c_reconciled.node_version == 1
    assert engine.doctor(owner.tenant_id).healthy
