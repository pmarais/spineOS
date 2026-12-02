"""Onboarding Test Suite: CSV/JSON External Trackers, Raw Folder Dumps, Epistemic Gate Quarantine, and REST/MCP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from spineos.cli import main as cli_main
from spineos.engine import SpineEngine
from spineos.models import Principal, StageGateLockedError
from spineos.server.http_api import create_app
from spineos.storage.sqlite import SQLiteBackend


def test_cli_csv_tracker_onboarding_topological_sort_and_provenance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "db"
    csv_file = tmp_path / "jira_export.csv"
    # Intentionally list child row BEFORE parent epic row to verify topological sorting!
    csv_file.write_text(
        "key,parent_key,summary,status,assignee,labels,story_points,due_date\n"
        "RND-102,RND-100,Validate assay buffer pH,blocked,bob,\"chemistry,assay\",5,2027-02-15\n"
        "RND-100,,EGFR Inhibitor Campaign,in_progress,alice,chemistry,21,2027-06-01\n"
        "RND-103,RND-100,Archive legacy plate map,closed,bob,ops,2,2027-01-10\n",
        encoding="utf-8",
    )

    rc = cli_main(
        [
            "--data-dir",
            str(data_dir),
            "onboard",
            "--tenant",
            "biotech",
            "--actor",
            "alice",
            "--from-file",
            str(csv_file),
            "--source",
            "jira",
            "--root-id",
            "intake_jira",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["doctor_healthy"] is True
    assert out["exploratory"] is True
    assert out["signoff_gate_id"] is not None
    assert out["created_nodes"] == ["intake_jira", "RND-100", "RND-102", "RND-103"]

    engine = SpineEngine(SQLiteBackend(data_dir))
    owner = Principal(tenant_id="biotech", actor_id="alice", role="owner", allowed_roots=["*"])

    child = engine.open_node(owner, node_id="RND-102")
    assert child.node.parent_id == "RND-100"
    assert child.node.status == "blocked"
    assert child.node.exploratory is True
    assert child.node.state["_exploratory"] is True
    assert child.node.state["external_fields"]["story_points"] == "5"
    assert child.promise_chain[-1].promise["due_date"] == "2027-02-15"

    closed_node = engine.open_node(owner, node_id="RND-103")
    assert closed_node.node.status == "done"

    # Tier-2 Micro-JIT ar_onboard checklist is automatically registered and requires gate staging
    prep = engine.prepare_action(owner, node_id="intake_jira", action_verb="onboard")
    assert prep.requires_gate is True
    assert len(prep.action_rules) == 1


def test_raw_dataroom_file_dump_inventory_and_downstream_stage_gate_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "db_dump"
    dump_dir = tmp_path / "client_dataroom"
    (dump_dir / "contracts").mkdir(parents=True)
    (dump_dir / "financials").mkdir(parents=True)

    # Hidden OS noise (.DS_Store) must be ignored
    (dump_dir / ".DS_Store").write_bytes(b"\x00\x01\x02")
    (dump_dir / "README.md").write_text("# Meridian Dataroom\nScope summary.\n", encoding="utf-8")
    (dump_dir / "contracts" / "msa_signed.pdf").write_bytes(b"%PDF-1.7 fake binary contract payload")
    (dump_dir / "financials" / "invoices.csv").write_text(
        "inv_id,amount,paid\nINV-1,60000,yes\nINV-2,80000,no\n", encoding="utf-8"
    )
    (dump_dir / "financials" / "terms.json").write_text(
        json.dumps({"currency": "ZAR", "total": 140000}), encoding="utf-8"
    )

    backend = SQLiteBackend(data_dir)
    engine = SpineEngine(backend)
    owner = engine.register_principal(
        tenant_id="lawfirm", actor_id="partner", role="owner", raw_token="tok-partner"
    )
    agent = engine.register_principal(
        tenant_id="lawfirm", actor_id="intake_bot", role="agent", raw_token="tok-bot"
    )

    # Create downstream authoritative case node that must remain locked until dataroom onboarding passes!
    engine.create_node(
        owner,
        node_id="matter_meridian_auth",
        title="Meridian Authoritative Matter",
        promise={"matter": "M-2026-09"},
        exploratory=False,
        initial_state={"next_action": "Await dataroom onboarding sign-off"},
    )

    rc = cli_main(
        [
            "--data-dir",
            str(data_dir),
            "onboard",
            "--tenant",
            "lawfirm",
            "--actor",
            "partner",
            "--from-dir",
            str(dump_dir),
            "--source",
            "dataroom",
            "--root-id",
            "intake_meridian",
            "--unlocks-node",
            "matter_meridian_auth",
        ]
    )
    assert rc == 0
    res = json.loads(capsys.readouterr().out)
    assert res["total_files"] == 4  # .DS_Store excluded!
    assert len(res["track_node_ids"]) == 3  # _root_files, contracts, financials
    assert res["doctor_healthy"] is True

    # Authoritative matter is mechanically locked while dataroom onboarding stage-gate is STAGED
    with pytest.raises(StageGateLockedError):
        engine.commit(
            owner,
            node_id="matter_meridian_auth",
            expected_version=0,
            kind="step",
            summary="Premature filing before dataroom reconciliation",
            patch={"next_action": "Blocked"},
        )

    # Autonomous agent CAN work inside exploratory subfolder tracks to reconcile files!
    fin_track = "intake_meridian_financials"
    fin_view = engine.open_node(agent, node_id=fin_track)
    assert fin_view.node.state["file_count"] == 2
    engine.commit(
        agent,
        node_id=fin_track,
        expected_version=1,
        kind="decision",
        summary="Reconciled invoices.csv (140k ZAR) against terms.json.",
        patch={"unreconciled_files": 0, "next_action": "Ready for partner sign-off"},
    )

    # Partner approves and passes the onboarding stage-gate -> unlocks authoritative matter!
    gate_id = res["signoff_gate_id"]
    gate_view = engine.gate(owner, op="approve", gate_id=gate_id)
    engine.gate(
        owner,
        op="pass",
        gate_id=gate_id,
        criteria_or_payload=gate_view.criteria_or_payload,
    )

    c_auth = engine.commit(
        owner,
        node_id="matter_meridian_auth",
        expected_version=0,
        kind="step",
        summary="Dataroom verified; authoritative matter opened.",
        patch={"verified_manifest": res["manifest_sha256"], "next_action": "Draft opinion"},
    )
    assert c_auth.node_version == 1
    assert engine.doctor("lawfirm").healthy


def test_http_api_onboard_records_endpoint(tmp_path: Path) -> None:
    backend = SQLiteBackend(tmp_path / "api_onb")
    engine = SpineEngine(backend)
    engine.register_principal(
        tenant_id="t_api", actor_id="alice", role="owner", raw_token="tok-alice"
    )
    app = create_app(engine)

    with TestClient(app) as client:
        resp = client.post(
            "/v1/onboard/records",
            headers={"Authorization": "Bearer tok-alice"},
            json={
                "source_system": "linear",
                "root_node_id": "intake_linear",
                "field_map": {"node_id": "identifier"},
                "records": [
                    {
                        "identifier": "LIN-1",
                        "title": "Build telemetry adapter",
                        "status": "todo",
                        "history": [
                            {"kind": "decision", "summary": "Use OpenTelemetry wire format."}
                        ],
                    }
                ],
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["doctor_healthy"] is True
        assert body["created_nodes"] == ["intake_linear", "LIN-1"]

        node_resp = client.get(
            "/v1/nodes/LIN-1", headers={"Authorization": "Bearer tok-alice"}
        )
        assert node_resp.status_code == 200
        assert len(node_resp.json()["pinned_memory"]) == 1
