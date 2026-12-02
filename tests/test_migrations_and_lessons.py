"""Migration & Lessons Test Suite: v1.0-plainfile cases/, routers/policies/SPINE.md, null-safe fold parity, and slice-1 workspaces/."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from spineos.cli import main as cli_main
from spineos.engine import SpineEngine
from spineos.lessons import STARTER_KERNEL_RULES, seed_starter_rules
from spineos.migrate_v1 import migrate_v1_directory
from spineos.models import PreconditionFailedError, Principal
from spineos.storage.sqlite import SQLiteBackend


def test_starter_lessons_fit_kernel_cap_and_cli_init_flag(
    tmp_path: Path, capsys
) -> None:
    assert len(STARTER_KERNEL_RULES) == 10
    data_dir = tmp_path / "starter_data"
    rc = cli_main(
        [
            "--data-dir",
            str(data_dir),
            "init",
            "--tenant",
            "firm",
            "--owner",
            "alice",
            "--with-starter-rules",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["seeded_kernel_rules"] == 10

    engine = SpineEngine(SQLiteBackend(data_dir))
    orient = engine.orient(
        Principal(tenant_id="firm", actor_id="alice", role="owner", allowed_roots=["*"])
    )
    assert len(orient.kernel_rules) == 10
    assert engine.doctor("firm").healthy


def test_v1_demo_spine_and_root_policies_routers_migration(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    backend = SQLiteBackend(tmp_path / "mig_v1")
    engine = SpineEngine(backend)

    # 1. Migrate legacy_v1/examples/demo_spine (SPINE.md + routers/delivery.md + 3 cases)
    demo_v1 = repo_root / "legacy_v1" / "examples" / "demo_spine"
    res_demo = migrate_v1_directory(demo_v1, backend, tenant_id="demo_t", default_owner="jo")
    assert len(res_demo["migrated_nodes"]) == 3
    assert res_demo["migrated_commits"] == 8
    # 10 starter kernel rules from SPINE.md + 1 action rule from routers/delivery.md
    assert res_demo["migrated_rules"] == 11
    assert res_demo["doctor_healthy"] is True

    auditor = Principal(tenant_id="demo_t", actor_id="aud", role="auditor", allowed_roots=["*"])
    prep_delivery = engine.prepare_action(
        auditor, node_id="0002_Okafor_thesis_support", action_verb="delivery"
    )
    assert prep_delivery.requires_gate is True
    assert len(prep_delivery.action_rules) == 1

    # 2. Migrate legacy_v1 root scaffold (empty cases/.gitkeep + routers/deploy.md + policies/*.example.md)
    res_root = migrate_v1_directory(
        repo_root / "legacy_v1", backend, tenant_id="scaffold_t", default_owner="admin"
    )
    assert res_root["migrated_nodes"] == []
    # 10 kernel rules + router_deploy + policy_communications + policy_data-protection = 13 rules
    assert res_root["migrated_rules"] == 13
    assert engine.doctor("scaffold_t").healthy


def test_v1_null_fold_and_inline_promise_ledger_event_parity(tmp_path: Path) -> None:
    v1_dir = tmp_path / "custom_v1"
    case_dir = v1_dir / "cases" / "0099_Null_And_Promise_Test"
    case_dir.mkdir(parents=True)

    (case_dir / "PROMISE.json").write_text(
        json.dumps({"client": "Acme", "total": 10000.0}), encoding="utf-8"
    )
    ledger_lines = [
        {
            "ts": "2026-08-01T10:00:00Z",
            "author": "jo",
            "stage": "agreed",
            "owner": "jo",
            "paid": 5000.0,
            "next": "Draft report",
            "note": "Initial deposit received.",
        },
        {
            "ts": "2026-08-05T12:00:00Z",
            "author": "jo",
            "paid": None,  # v1 fold_ledger ignores None: paid MUST stay 5000.0!
            "promise": {"total": 15000.0, "scope": "Expanded scope"},
            "next": "Deliver expanded report",
            "note": "Client expanded scope.",
        },
    ]
    (case_dir / "LEDGER.jsonl").write_text(
        "\n".join(json.dumps(x) for x in ledger_lines) + "\n", encoding="utf-8"
    )

    backend = SQLiteBackend(tmp_path / "out_db")
    res = migrate_v1_directory(v1_dir, backend, tenant_id="parity_t", default_owner="jo")
    assert res["doctor_healthy"] is True

    engine = SpineEngine(backend)
    view = engine.open_node(
        Principal(tenant_id="parity_t", actor_id="jo", role="owner", allowed_roots=["*"]),
        node_id="0099_Null_And_Promise_Test",
    )
    assert view.node.state["paid"] == 5000.0
    assert view.promise_chain[-1].promise["total"] == 15000.0
    assert view.promise_chain[-1].promise["scope"] == "Expanded scope"


def test_slice1_workspaces_migration_including_unanswered_draft_gates(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    slice1_script = repo_root / "legacy_v1" / "redesign_slice1" / "spine" / "spine.py"
    demo_ws_root = tmp_path / "slice1_demo"

    # Build a real slice-1 workspace tree using the preserved slice-1 CLI
    proc = subprocess.run(
        [sys.executable, str(slice1_script), "seed", "--demo", "--to", str(demo_ws_root)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.returncode == 0

    backend = SQLiteBackend(tmp_path / "slice1_v2_db")
    res = migrate_v1_directory(demo_ws_root, backend, tenant_id="slice1_t", default_owner="sam")
    assert len(res["migrated_nodes"]) == 4
    # Harbour Street Dental has 1 unanswered draft (q4m1); Northside Bakery's draft (k3f9) was answered!
    assert res["staged_gates"] == 1
    assert res["doctor_healthy"] is True

    engine = SpineEngine(backend)
    owner = Principal(tenant_id="slice1_t", actor_id="sam", role="owner", allowed_roots=["*"])

    lindiwe_id = next(n for n in res["migrated_nodes"] if n.startswith("0002_"))
    harbour_id = next(n for n in res["migrated_nodes"] if n.startswith("0004_"))

    lindiwe = engine.open_node(owner, node_id=lindiwe_id)
    assert lindiwe.node.status == "done"

    harbour = engine.open_node(owner, node_id=harbour_id)
    assert harbour.node.status == "open"
    assert len(harbour.stage_gates) == 1
    assert harbour.stage_gates[0].status == "STAGED"
    assert harbour.stage_gates[0].action_verb == "send_draft"


def test_fintech_sarb_rulepack_enforces_proportionality_popia_and_signoff_gate(
    tmp_path: Path, capsys
) -> None:
    import pytest

    data_dir = tmp_path / "sarb_db"
    rc = cli_main(
        [
            "--data-dir",
            str(data_dir),
            "init",
            "--tenant",
            "sa_bank",
            "--owner",
            "cro_lead",
            "--rulepack",
            "fintech-sarb",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rulepack"] == "fintech-sarb"
    assert out["seeded_kernel_rules"] == 10
    assert out["seeded_tag_rules"] == 5
    assert out["seeded_action_rules"] == 3

    engine = SpineEngine(SQLiteBackend(data_dir))
    owner = Principal(tenant_id="sa_bank", actor_id="cro_lead", role="owner", allowed_roots=["*"])

    engine.create_node(
        owner,
        node_id="credit_underwriting",
        title="SME Automated Credit Scoring",
        promise={"portfolio": "SME-ZAR-2027", "regulatory_regime": "SARB-PA-FSCA"},
        tags=["risk:high", "popia:personal-data", "tprm:external-model"],
        initial_state={"next_action": "Validate credit model"},
    )

    # 1. Missing POPIA / TPRM / High-Risk state keys or unexecuted high_risk_signoff gate -> rejected!
    with pytest.raises(PreconditionFailedError):
        engine.commit(
            owner,
            node_id="credit_underwriting",
            expected_version=0,
            kind="decision",
            summary="Attempted deployment without POPIA residency or sign-off gate.",
            patch={"next_action": "Deploy"},
        )

    # 2. Stage, approve, and execute high_risk_signoff gate -> writes v1 gate_receipt
    payload = {"cohort": "SME-Tier-2", "max_exposure_usd": 50000}
    g = engine.gate(
        owner,
        op="stage",
        node_id="credit_underwriting",
        gate_kind="action",
        action_verb="high_risk_signoff",
        criteria_or_payload=payload,
    )
    engine.gate(owner, op="approve", gate_id=g.gate_id)
    engine.gate(owner, op="execute", gate_id=g.gate_id, criteria_or_payload=payload)

    # 3. Commit with full SARB/POPIA/TPRM provenance keys now succeeds cleanly at v2!
    c_ok = engine.commit(
        owner,
        node_id="credit_underwriting",
        expected_version=1,
        kind="decision",
        summary="Approved SME credit scoring cohort under SARB high-risk sign-off.",
        patch={
            "model_identifier": "claude-4-credit-scorer-v2",
            "fallback_model_provider": "gemini-local-vpc",
            "accountable_executive": "cro_lead",
            "fairness_check_ref": "MRM-AUDIT-2026-12",
            "popia_lawful_basis": "s11(1)(b)_contractual_necessity",
            "residency_region": "af-south-1",
            "next_action": "Run weekly drift audit",
        },
    )
    assert c_ok.node_version == 2
    assert engine.doctor("sa_bank").healthy
