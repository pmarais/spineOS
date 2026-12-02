"""Gate 2 Test Suite: Action Gates (Ed25519 + Tamper/Replay Protection), Epistemic Stage-Gates, Exploratory Watermarking, Subtree RBAC."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from spineos.cli import main as cli_main
from spineos.engine import SpineEngine
from spineos.models import (
    PermissionDeniedError,
    PreconditionFailedError,
    Principal,
    StageGateLockedError,
)
from spineos.server.http_api import create_app
from spineos.storage.sqlite import SQLiteBackend


def test_ed25519_action_gate_lifecycle_and_tamper_replay_rejection(tmp_path: Path) -> None:
    backend = SQLiteBackend(tmp_path / "tenants")
    engine = SpineEngine(backend)
    tenant = "bio_sec"

    priv_key = Ed25519PrivateKey.generate()
    pub_hex = priv_key.public_key().public_bytes_raw().hex()

    owner = engine.register_principal(
        tenant_id=tenant,
        actor_id="owner_ed",
        role="owner",
        raw_token="tok-owner-ed",
        ed25519_pubkey=pub_hex,
    )
    operator = engine.register_principal(
        tenant_id=tenant,
        actor_id="op_sam",
        role="operator",
        raw_token="tok-op-sam",
    )
    agent = engine.register_principal(
        tenant_id=tenant,
        actor_id="agent_bot",
        role="agent",
        raw_token="tok-agent-bot",
    )

    engine.create_node(
        owner,
        node_id="procurement",
        title="Synthesis Order Track",
        promise={"budget": 50000},
        tags=["regulated_order"],
        initial_state={"next_action": "Stage vendor PO"},
    )
    engine.upsert_rule(
        owner,
        rule_id="po_gate_required",
        tier="tag",
        match_target="regulated_order",
        statement="Cannot record PO dispatch without executed send_po gate.",
        precondition={"requires_executed_gate": "send_po"},
    )

    # Commit fails before gate is executed
    with pytest.raises(PreconditionFailedError):
        engine.commit(
            operator,
            node_id="procurement",
            expected_version=0,
            kind="step",
            summary="Dispatched PO prematurely",
            patch={"po_sent": True, "next_action": "Await shipment"},
        )

    # Agent stages action gate
    payload = {"vendor": "WuXi", "amount_usd": 12500, "catalog_id": "WX-991"}
    staged = engine.gate(
        agent,
        op="stage",
        node_id="procurement",
        gate_kind="action",
        action_verb="send_po",
        criteria_or_payload=payload,
        nonce="nonce-001",
    )
    assert staged.status == "STAGED"

    # Operator cannot approve (owner only)
    with pytest.raises(PermissionDeniedError):
        engine.gate(operator, op="approve", gate_id=staged.gate_id)

    # Owner without signature or with wrong signature fails when ed25519_pubkey is configured
    with pytest.raises(PermissionDeniedError) as sig_err:
        engine.gate(owner, op="approve", gate_id=staged.gate_id, approval_sig="00" * 64)
    assert sig_err.value.code == "INVALID_GATE_SIGNATURE"

    # Valid detached Ed25519 signature over "{gate_id}:{payload_hash}" succeeds
    msg = f"{staged.gate_id}:{staged.payload_hash}".encode("utf-8")
    valid_sig_hex = priv_key.sign(msg).hex()
    approved = engine.gate(
        owner, op="approve", gate_id=staged.gate_id, approval_sig=valid_sig_hex
    )
    assert approved.status == "APPROVED"

    # Bait-and-switch live payload (amount changed 12500 -> 99000) is rejected
    with pytest.raises(PreconditionFailedError) as mismatch_err:
        engine.gate(
            operator,
            op="execute",
            gate_id=staged.gate_id,
            criteria_or_payload={"vendor": "WuXi", "amount_usd": 99000, "catalog_id": "WX-991"},
        )
    assert mismatch_err.value.code == "GATE_PAYLOAD_MISMATCH"

    # Exact payload executes atomically and writes gate_receipt commit
    executed = engine.gate(
        operator,
        op="execute",
        gate_id=staged.gate_id,
        criteria_or_payload=payload,
    )
    assert executed.status == "EXECUTED"

    # Single-use: replaying execute on an EXECUTED gate is rejected
    with pytest.raises(PreconditionFailedError) as replay_err:
        engine.gate(
            operator,
            op="execute",
            gate_id=staged.gate_id,
            criteria_or_payload=payload,
        )
    assert replay_err.value.code == "GATE_ALREADY_CONSUMED"

    # Now commit requiring executed 'send_po' gate succeeds (at version 1 after gate_receipt)
    c_after = engine.commit(
        operator,
        node_id="procurement",
        expected_version=1,
        kind="step",
        summary="PO dispatched under executed gate receipt",
        patch={"po_sent": True, "next_action": "Track customs clearance"},
    )
    assert c_after.node_version == 2
    assert engine.doctor(tenant).healthy


def test_epistemic_stage_gates_exploratory_watermark_and_auto_pass(tmp_path: Path) -> None:
    backend = SQLiteBackend(tmp_path / "tenants")
    engine = SpineEngine(backend)
    tenant = "clinical_prog"

    owner = engine.register_principal(
        tenant_id=tenant, actor_id="director", role="owner", raw_token="tok-dir"
    )
    agent = engine.register_principal(
        tenant_id=tenant, actor_id="sim_agent", role="agent", raw_token="tok-sim"
    )

    engine.create_node(
        owner,
        node_id="phase_1_tox",
        title="Phase 1 Tox Validation",
        promise={"noael_mg_kg": 50},
        initial_state={"next_action": "Complete histopathology"},
    )
    engine.create_node(
        owner,
        node_id="phase_2_trial",
        title="Phase 2 Clinical Dosing",
        promise={"cohort_size": 40},
        exploratory=False,
        initial_state={"next_action": "Enroll site 1"},
    )
    engine.create_node(
        owner,
        node_id="phase_2_sim",
        parent_id="phase_2_trial",
        title="Phase 2 PK/PD Exploratory Simulation",
        promise={"model": "2-compartment"},
        exploratory=True,
        initial_state={"next_action": "Run Monte Carlo"},
    )

    # Stage epistemic stage-gate on phase_1_tox locking phase_2_trial (and its descendants)
    sg = engine.gate(
        owner,
        op="stage",
        node_id="phase_1_tox",
        unlocks_node_id="phase_2_trial",
        gate_kind="stage",
        action_verb="tox_clearance",
        criteria_or_payload={"noael_verified": True},
        auto_pass_on_source_done=True,
    )
    assert sg.status == "STAGED"

    # Authoritative commit on phase_2_trial is blocked by unpassed upstream stage-gate
    with pytest.raises(StageGateLockedError):
        engine.commit(
            owner,
            node_id="phase_2_trial",
            expected_version=0,
            kind="step",
            summary="Attempted premature patient dosing",
            patch={"enrolled": 1, "next_action": "Dose patient"},
        )

    # Exploratory child node CAN commit while locked, and is watermarked _exploratory: True
    exp_commit = engine.commit(
        agent,
        node_id="phase_2_sim",
        expected_version=0,
        kind="step",
        summary="Completed 10k PK simulation trajectories",
        patch={"predicted_cmax": 1.8, "next_action": "Refine clearance prior"},
    )
    assert exp_commit.node_version == 1
    sim_view = engine.open_node(agent, node_id="phase_2_sim")
    assert sim_view.node.state["_exploratory"] is True

    # Completing phase_1_tox (status='done') triggers auto_pass_on_source_done -> unlocks phase_2_trial!
    engine.commit(
        owner,
        node_id="phase_1_tox",
        expected_version=0,
        kind="decision",
        summary="Histopathology clean; NOAEL confirmed at 65 mg/kg.",
        patch={"confirmed_noael": 65},
        status="done",
    )

    unlocked_commit = engine.commit(
        owner,
        node_id="phase_2_trial",
        expected_version=0,
        kind="step",
        summary="Site 1 activated following tox clearance.",
        patch={"enrolled": 1, "next_action": "Monitor cohort 1"},
    )
    assert unlocked_commit.node_version == 1
    assert engine.doctor(tenant).healthy


def test_subtree_rbac_isolation_and_delegated_attribution(tmp_path: Path) -> None:
    backend = SQLiteBackend(tmp_path / "tenants")
    engine = SpineEngine(backend)
    tenant = "litigation_firm"

    owner = engine.register_principal(
        tenant_id=tenant, actor_id="partner", role="owner", raw_token="tok-partner"
    )
    # Scoped operator allowed ONLY under matter_a
    op_scoped = engine.register_principal(
        tenant_id=tenant,
        actor_id="assoc_a",
        role="operator",
        raw_token="tok-assoc-a",
        allowed_roots=["matter_a"],
    )
    auditor_scoped = engine.register_principal(
        tenant_id=tenant,
        actor_id="auditor_b",
        role="auditor",
        raw_token="tok-auditor-b",
        allowed_roots=["matter_b"],
    )

    engine.create_node(
        owner,
        node_id="matter_a",
        title="Matter A",
        promise={"client": "Alpha"},
        initial_state={"next_action": "Draft brief"},
    )
    engine.create_node(
        owner,
        node_id="matter_a_sub",
        parent_id="matter_a",
        title="Matter A Subtrack",
        promise={"sub": "expert"},
        initial_state={"next_action": "Retain expert"},
    )
    engine.create_node(
        owner,
        node_id="matter_b",
        title="Matter B (Chinese Wall)",
        promise={"client": "Beta"},
        initial_state={"next_action": "Review filings"},
    )

    # op_scoped cannot read or write matter_b
    with pytest.raises(PermissionDeniedError):
        engine.open_node(op_scoped, node_id="matter_b")
    with pytest.raises(PermissionDeniedError):
        engine.commit(
            op_scoped,
            node_id="matter_b",
            expected_version=0,
            kind="step",
            summary="Cross-wall write",
            patch={"next_action": "Blocked"},
        )

    # orient() for op_scoped only surfaces matter_a, never matter_b
    orient_a = engine.orient(op_scoped)
    assert [n.node_id for n in orient_a.nodes] == ["matter_a"]

    # On-Behalf-Of delegation records actor_id='assoc_a' and author_id='agent:research_1'
    delegated_op = Principal(
        tenant_id=tenant,
        actor_id=op_scoped.actor_id,
        role=op_scoped.role,
        allowed_roots=op_scoped.allowed_roots,
        delegated_actor_id="agent:research_1",
    )
    c_del = engine.commit(
        delegated_op,
        node_id="matter_a_sub",
        expected_version=0,
        kind="step",
        summary="Compiled prior-art chart",
        patch={"charts": 3, "next_action": "Partner review"},
    )
    assert c_del.actor_id == "assoc_a"
    assert c_del.author_id == "agent:research_1"

    # Auditor can read matter_b, cannot read matter_a, and cannot mutate matter_b
    b_view = engine.open_node(auditor_scoped, node_id="matter_b")
    assert b_view.node.node_id == "matter_b"
    with pytest.raises(PermissionDeniedError):
        engine.open_node(auditor_scoped, node_id="matter_a")
    with pytest.raises(PermissionDeniedError):
        engine.propose(
            auditor_scoped,
            node_id="matter_b",
            kind="step",
            summary="Auditor write attempt",
            patch={"next_action": "Denied"},
        )
    assert engine.doctor(tenant).healthy


def test_http_rest_and_live_remote_http_mcp_with_bearer_tokens(tmp_path: Path) -> None:
    backend = SQLiteBackend(tmp_path / "tenants")
    engine = SpineEngine(backend)
    tenant = "api_tenant"

    engine.register_principal(
        tenant_id=tenant,
        actor_id="alice",
        role="owner",
        raw_token="tok-owner-secret",
    )
    engine.register_principal(
        tenant_id=tenant,
        actor_id="bot_1",
        role="agent",
        raw_token="tok-agent-secret",
    )

    app = create_app(engine)

    # 1. REST API auth, OCC 409 payload, delegation spoofing block
    with TestClient(app) as client:
        assert client.get("/v1/orient").status_code == 401
        assert (
            client.get("/v1/orient", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )
        # Agent cannot spoof X-Spine-Delegated-Actor
        spoof_resp = client.get(
            "/v1/orient",
            headers={
                "Authorization": "Bearer tok-agent-secret",
                "X-Spine-Delegated-Actor": "someone_else",
            },
        )
        assert spoof_resp.status_code == 403

        create_resp = client.post(
            "/v1/nodes",
            headers={"Authorization": "Bearer tok-owner-secret"},
            json={
                "node_id": "rest_node",
                "title": "REST Program",
                "promise": {"deliverable": "v2"},
                "initial_state": {"next_action": "First commit"},
            },
        )
        assert create_resp.status_code == 201

        # Stale version=99 returns HTTP 409 containing fresh open_node payload
        occ_resp = client.post(
            "/v1/nodes/rest_node/commits",
            headers={"Authorization": "Bearer tok-owner-secret"},
            json={
                "expected_version": 99,
                "kind": "step",
                "summary": "Wrong version",
                "patch": {"next_action": "Fix"},
            },
        )
        assert occ_resp.status_code == 409
        occ_body = occ_resp.json()
        assert occ_body["error"] == "VERSION_CONFLICT"
        assert occ_body["open_node"]["node"]["version"] == 0

    # 2. Live Remote HTTP MCP session over Streamable HTTP with Bearer + Delegation headers
    async def _exercise_mcp_over_http() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)

            # Unauthenticated MCP HTTP call rejected with 401
            async with httpx2.AsyncClient(
                transport=transport, base_url="http://spine.local"
            ) as unauth_client:
                r_unauth = await unauth_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
                assert r_unauth.status_code == 401

            # Authenticated owner delegating to agent:mcp_worker
            async with httpx2.AsyncClient(
                transport=transport,
                base_url="http://spine.local",
                headers={
                    "Authorization": "Bearer tok-owner-secret",
                    "X-Spine-Delegated-Actor": "agent:mcp_worker",
                },
            ) as owner_http:
                async with streamable_http_client(
                    "http://spine.local/mcp", http_client=owner_http
                ) as (read_s, write_s):
                    async with ClientSession(read_s, write_s) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        tool_names = {t.name for t in tools.tools}
                        assert {
                            "spine_orient",
                            "spine_open_node",
                            "spine_prepare_action",
                            "spine_commit",
                            "spine_propose",
                            "spine_review_proposal",
                            "spine_gate",
                            "spine_sitrep",
                            "spine_search_history",
                        }.issubset(tool_names)

                        c_res = await session.call_tool(
                            "spine_commit",
                            {
                                "node_id": "rest_node",
                                "expected_version": 0,
                                "kind": "decision",
                                "summary": "Adopted Streamable HTTP MCP transport.",
                                "patch": {"transport": "streamable_http", "next_action": "Gate 4"},
                            },
                        )
                        assert c_res.structured_content["ok"] is True
                        assert c_res.structured_content["commit"]["actor_id"] == "alice"
                        assert (
                            c_res.structured_content["commit"]["author_id"]
                            == "agent:mcp_worker"
                        )

                        open_res = await session.call_tool(
                            "spine_open_node", {"node_id": "rest_node"}
                        )
                        assert open_res.structured_content["node"]["version"] == 1
                        assert len(open_res.structured_content["pinned_memory"]) == 1

    asyncio.run(_exercise_mcp_over_http())
    assert engine.doctor(tenant).healthy


def test_cli_init_mint_migrate_v1_export_import_and_doctor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "cli_data"
    snap_path = tmp_path / "backup.spine"
    mirror_dir = tmp_path / "mirror_md"
    restored_dir = tmp_path / "restored_data"

    # 1. init
    rc = cli_main(["--data-dir", str(data_dir), "init", "--tenant", "demo", "--owner", "jo"])
    assert rc == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["bearer_token"].startswith("spn_")

    # 2. migrate-v1 against preserved legacy_v1/examples/demo_spine
    repo_root = Path(__file__).resolve().parent.parent
    v1_demo = repo_root / "legacy_v1" / "examples" / "demo_spine"
    rc = cli_main(
        [
            "--data-dir",
            str(data_dir),
            "migrate-v1",
            "--v1-dir",
            str(v1_demo),
            "--tenant",
            "demo",
            "--owner",
            "jo",
        ]
    )
    assert rc == 0
    mig_out = json.loads(capsys.readouterr().out)
    assert len(mig_out["migrated_nodes"]) == 3
    assert mig_out["migrated_commits"] == 8
    assert mig_out["doctor_healthy"] is True

    # 3. export .spine + Markdown mirror
    rc = cli_main(
        [
            "--data-dir",
            str(data_dir),
            "export",
            "--tenant",
            "demo",
            "--out",
            str(snap_path),
            "--mirror-dir",
            str(mirror_dir),
        ]
    )
    assert rc == 0
    exp_out = json.loads(capsys.readouterr().out)
    assert exp_out["mirror_files_count"] == 4
    assert (mirror_dir / "INDEX.md").is_file()

    # 4. import into clean data_dir + doctor check
    rc = cli_main(
        ["--data-dir", str(restored_dir), "import", "--in", str(snap_path), "--tenant", "demo"]
    )
    assert rc == 0
    rc_doc = cli_main(["--data-dir", str(restored_dir), "doctor", "--tenant", "demo"])
    assert rc_doc == 0

