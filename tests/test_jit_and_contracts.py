"""Gate 2 Test Suite: 3-Tier JIT Context Funnel, 150-Rule / 200-Commit Token Bounds, SITREP, FTS Search."""

from __future__ import annotations

import math
from pathlib import Path

from spineos.engine import SpineEngine
from spineos.hashing import canonical_json
from spineos.storage.sqlite import SQLiteBackend


def estimate_tokens(payload_obj: object) -> int:
    """Deterministic ~4 chars/token UTF-8 compact JSON token estimator."""
    raw = canonical_json(payload_obj)
    return math.ceil(len(raw) / 4)


def test_jit_funnel_token_bounds_on_150_rule_200_commit_fixture(tmp_path: Path) -> None:
    backend = SQLiteBackend(tmp_path / "tenants")
    engine = SpineEngine(backend)
    tenant = "megaprog"

    owner = engine.register_principal(
        tenant_id=tenant,
        actor_id="lead_pi",
        role="owner",
        raw_token="tok-pi",
    )

    # 1. Populate 150 rules: 10 kernel + 70 tag (across 35 tags) + 70 action (across 35 verbs)
    for i in range(10):
        engine.upsert_rule(
            owner,
            rule_id=f"kr_{i:02d}",
            tier="kernel",
            match_target="*",
            statement=f"Kernel rule {i}: preserve provenance.",
            incident_ref=f"INC-K{i}",
        )

    for i in range(70):
        tag_name = f"domain_{i // 2:02d}"
        engine.upsert_rule(
            owner,
            rule_id=f"tr_{i:03d}",
            tier="tag",
            match_target=tag_name,
            statement=f"Domain rule {i} for {tag_name}: verify calibration curve before commit.",
            incident_ref=f"INC-T{i}",
        )

    for i in range(70):
        verb_name = f"verb_{i // 2:02d}"
        precond = {"requires_gate_staging": True} if i % 2 == 0 else None
        engine.upsert_rule(
            owner,
            rule_id=f"ar_{i:03d}",
            tier="action",
            match_target=verb_name,
            statement=f"Checklist {i} for {verb_name}: double-check recipient & units.",
            incident_ref=f"INC-A{i}",
            precondition=precond,
        )

    # 2. Shared contract + 3-level hierarchy + noisy sibling track
    engine.upsert_contract(
        owner,
        contract_id="ctr_assay",
        expected_version=0,
        title="Global Assay Spec",
        spec={"temp_c": 25.0, "buffer": "PBS-7.4", "replicates": 3},
    )

    engine.create_node(
        owner,
        node_id="root_prog",
        title="Oncology Discovery Program",
        promise={"program": "KRAS-G12D", "budget_usd": 2500000},
        tags=["domain_00"],
        bind_contracts=["ctr_assay"],
        initial_state={"next_action": "Coordinate tracks"},
    )
    engine.create_node(
        owner,
        node_id="div_medchem",
        parent_id="root_prog",
        title="MedChem Division",
        promise={"lead_series": "Series-B", "selectivity_fold": 50},
        tags=["domain_01"],
        initial_state={"next_action": "Synthesize macrocycles"},
    )
    engine.create_node(
        owner,
        node_id="sibling_tox",
        parent_id="root_prog",
        title="Sibling Tox Track",
        promise={"species": "rat"},
        tags=["domain_15"],
        initial_state={"next_action": "Run hERG panel"},
    )
    # Noisy sibling commit that MUST NEVER appear in leaf_synth's vertical slice
    engine.commit(
        owner,
        node_id="sibling_tox",
        expected_version=0,
        kind="decision",
        summary="SIBLING_SECRET_MARKER: switched cro vendor.",
        patch={"cro": "Covance", "next_action": "Dose group A"},
    )

    engine.create_node(
        owner,
        node_id="leaf_synth",
        parent_id="div_medchem",
        title="Macrocycle Synthesis Track",
        promise={"deliverable": "10mg >98% pure lead"},
        tags=[],
        initial_state={"next_action": "Start step 1"},
    )

    # 3. Append 200 commits on leaf_synth:
    #    - 5 decisions, 2 dead_ends, 1 promise_amend (8 pinned total)
    #    - 192 historical step commits (including searchable needle at v47)
    ver = 0
    for idx in range(1, 201):
        if idx in (10, 40, 80, 120, 160):
            kind = "decision"
            summary = f"Decision at v{idx}: locked stereocenter S-configuration."
            patch = {"stereocenter": "S", "next_action": f"Proceed after v{idx}"}
        elif idx in (25, 95):
            kind = "dead_end"
            summary = f"Dead end at v{idx}: Grubbs-II catalyst decomposed above 80C."
            patch = {"last_failed_catalyst": "Grubbs-II", "next_action": f"Pivot after v{idx}"}
        elif idx == 50:
            kind = "promise_amend"
            summary = "Amended purity threshold to 99.0% for vivo study."
            patch = {"promise": {"min_purity_pct": 99.0}, "next_action": "Purify via prep-HPLC"}
        elif idx == 47:
            kind = "step"
            summary = "Tested palladium_catalyst_batch_47 with 91% conversion."
            patch = {"latest_step": idx, "next_action": "Run step 48"}
        else:
            kind = "step"
            summary = f"Routine synthesis iteration {idx} completed."
            patch = {"latest_step": idx, "next_action": f"Run iteration {idx + 1}"}

        engine.commit(
            owner,
            node_id="leaf_synth",
            expected_version=ver,
            kind=kind,  # type: ignore[arg-type]
            summary=summary,
            patch=patch,
        )
        ver += 1

    assert ver == 200

    # --- Tier 0: spine_orient (<800 tokens) ---
    orient_resp = engine.orient(owner)
    orient_tokens = estimate_tokens(orient_resp.model_dump())
    assert len(orient_resp.kernel_rules) == 10
    assert len(orient_resp.available_tag_rules) == 35
    assert len(orient_resp.available_action_rules) == 35
    assert orient_tokens < 800, f"Tier 0 orient exceeded 800 tokens: {orient_tokens}"

    # --- Tier 1: spine_open_node (<2,200 tokens, vertical isolation) ---
    open_resp = engine.open_node(owner, node_id="leaf_synth")
    open_dump = open_resp.model_dump()
    open_tokens = estimate_tokens(open_dump)

    assert [p.node_id for p in open_resp.promise_chain] == [
        "root_prog",
        "div_medchem",
        "leaf_synth",
    ]
    assert open_resp.promise_chain[-1].promise["min_purity_pct"] == 99.0
    assert len(open_resp.bound_contracts) == 1
    assert open_resp.bound_contracts[0].contract_id == "ctr_assay"
    assert open_resp.bound_contracts[0].is_stale is False
    # All 8 pinned commits retained across 200 versions
    assert len(open_resp.pinned_memory) == 8
    # Strictly last 5 step commits returned
    assert [s.node_version for s in open_resp.recent_steps] == [196, 197, 198, 199, 200]
    # Only the 4 tag rules for domain_00 + domain_01 (out of 70 tag rules!)
    assert len(open_resp.inherited_rules) == 4
    # Sibling isolation: zero sibling markers leaked
    assert "SIBLING_SECRET_MARKER" not in canonical_json(open_dump)
    assert open_tokens < 2200, f"Tier 1 open_node exceeded 2200 tokens: {open_tokens}"

    # --- Tier 2: spine_prepare_action (~250 tokens) ---
    prep_resp = engine.prepare_action(owner, node_id="leaf_synth", action_verb="verb_03")
    prep_tokens = estimate_tokens(prep_resp.model_dump())
    assert len(prep_resp.action_rules) == 2
    assert prep_resp.requires_gate is True
    assert prep_tokens <= 300, f"Tier 2 prepare_action too large: {prep_tokens}"

    # --- Historical FTS Search finds step #47 rolled out of recent_steps ---
    hits = engine.search_history(owner, node_id="leaf_synth", query="palladium_catalyst_batch_47")
    assert len(hits) == 1
    assert hits[0].node_version == 47

    # --- Deterministic SITREP ---
    sitrep = engine.sitrep(owner, node_id="leaf_synth")
    assert len(sitrep["sections"]["DEAD_ENDS"]) == 2
    assert "Run iteration 201" in sitrep["sections"]["NEXT"][0]
    assert "## DEAD_ENDS" in sitrep["markdown"]

    # --- Doctor audit across all 201 commits and 150 rules ---
    report = engine.doctor(tenant)
    assert report.healthy, report.issues
    assert report.checked_commits == 201
    assert report.checked_rules == 150


def test_science_google_rulepack_and_status_jsonl_workspace_migration(tmp_path: Path) -> None:
    """Verify the science-google rulepack and v1.5 workspace/STATUS.jsonl migration parity."""
    import json
    from spineos.lessons import seed_rulepack
    from spineos.migrate_v1 import migrate_v1_directory

    v15_root = tmp_path / "v15_repo"
    spined_case = v15_root / "workspace" / "1001_SampleStudy"
    dormant_case = v15_root / "workspace" / "0999_DormantUnspined"
    spined_case.mkdir(parents=True)
    dormant_case.mkdir(parents=True)

    # Dormant folder with only headerless AUDIT_LOG.csv must be skipped automatically
    (dormant_case / "AUDIT_LOG.csv").write_text("260501.0900,CREATE,in,out,C,legacy\n", encoding="utf-8")

    (spined_case / "PROMISE.json").write_text(
        json.dumps(
            {
                "client": "Dr Sample",
                "type": "thesis+journal",
                "scope": "Publication-format dissertation",
                "total": 22000,
            }
        ),
        encoding="utf-8",
    )
    status_lines = [
        {
            "ts": "2026-11-30T10:00:00+02:00",
            "author": "claude:operator_a",
            "owner": "operator_a",
            "stage": "scheduled",
            "blocked_on": ["us"],
            "next": "Draft build contract",
            "note": "Deposit settled; internal build started.",
        },
        {
            "ts": "2026-12-01T14:30:00+02:00",
            "author": "claude:operator_a",
            "stage": "in_review",
            "blocked_on": ["client"],
            "next": "Await HREC certificate confirmation",
            "note": "Proof sent; waiting on ethics clearance verification.",
        },
    ]
    (spined_case / "STATUS.jsonl").write_text(
        "\n".join(json.dumps(x) for x in status_lines) + "\n",
        encoding="utf-8",
    )

    storage = SQLiteBackend(tmp_path / "spine_v2_data")
    res = migrate_v1_directory(v15_root, storage, tenant_id="sci_lab", default_owner="director")
    assert res["migrated_nodes"] == ["1001_SampleStudy"]
    assert res["migrated_commits"] == 2
    assert res["doctor_healthy"] is True

    engine = SpineEngine(storage)
    director = engine.register_principal(
        tenant_id="sci_lab", actor_id="director", role="owner", raw_token="tok-sci-owner"
    )
    seeded = seed_rulepack(engine, director, "science-google")
    assert any(r.rule_id == "tr_sci_claim_entailment" for r in seeded)
    assert any(r.rule_id == "ar_sci_release_deliverable" for r in seeded)

    opened = engine.open_node(director, node_id="1001_SampleStudy")
    assert opened.node.status == "blocked"
    assert set(opened.node.tags) == {"journal", "thesis"}
    assert opened.recent_steps[-1].actor_id == "operator_a"
    assert opened.recent_steps[-1].author_id == "claude:operator_a"

    prep = engine.prepare_action(director, node_id="1001_SampleStudy", action_verb="release_deliverable")
    assert prep.requires_gate is True
    assert engine.doctor("sci_lab").healthy is True
