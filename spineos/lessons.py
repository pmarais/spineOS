"""Production-earned operational invariants and starter rules for SpineOS v2."""

from __future__ import annotations

from typing import Any

from spineos.engine import SpineEngine
from spineos.models import InheritedRuleView, Principal

# The 10 production invariants earned in SpineOS v1 & consultancy pilots (<= MAX_KERNEL_RULES=10).
STARTER_KERNEL_RULES: tuple[dict[str, Any], ...] = (
    {
        "rule_id": "kr_01_orient_before_acting",
        "statement": "Refresh state before acting: call spine_orient and spine_open_node before mutating any node.",
        "incident_ref": "v1-inc-01: quote drafted against 6-message stale view when live thread had 15 messages.",
    },
    {
        "rule_id": "kr_02_quiet_log_means_we_went_quiet",
        "statement": "Silence in the commit log means we went quiet, not that nothing happened; verify inbound channels before setting blocked_on.",
        "incident_ref": "v1-inc-02: second client request past preview cut went unanswered 27 days while log looked healthy.",
    },
    {
        "rule_id": "kr_03_confirmations_carry_riders",
        "statement": "Read full inbound payloads end-to-end; payment and status confirmations often carry secondary action requests.",
        "incident_ref": "v1-inc-03: two document requests riding on payment confirmations went unread for four days.",
    },
    {
        "rule_id": "kr_04_one_action_per_gate",
        "statement": "Every irreversible external action requires a single-use approved gate; never retry a failed external send on a consumed gate without checking channel truth.",
        "incident_ref": "v1-inc-04: client received duplicate outbound message three times on blind retry.",
    },
    {
        "rule_id": "kr_05_offer_is_commitment",
        "statement": "Never offer deliverables, timelines, or terms outside the bound promise and active contracts.",
        "incident_ref": "v1-inc-05: casual 'happy to send editable files' line forfeited final-milestone leverage.",
    },
    {
        "rule_id": "kr_06_flag_is_not_fix",
        "statement": "Unresolved defect flags ship; every flagged issue must either block via stage-gate or carry an explicit owner and next_action.",
        "incident_ref": "v1-inc-06: three flagged citation defects survived four revisions into a delivered report.",
    },
    {
        "rule_id": "kr_07_prepare_action_first",
        "statement": "Call spine_prepare_action(node_id, action_verb) before executing domain verbs or declaring an incident.",
        "incident_ref": "v1-inc-07: reported 'fleet-wide outage' was a documented, by-design 404 in the runbook.",
    },
    {
        "rule_id": "kr_08_reproduce_external_evidence",
        "statement": "Treat external feeds as facts and messages as claims; reproduce third-party datasets rather than transcribing them.",
        "incident_ref": "v1-inc-08: supplied dataset silently dropped all severe-category rows; reproduction caught it.",
    },
    {
        "rule_id": "kr_09_bound_every_wait",
        "statement": "Every background task, poll, or external dependency wait must define both a per-step timeout and a total deadline.",
        "incident_ref": "v1-inc-09: unbounded watchdog hung 38 minutes on 1.9s of CPU work, blocking peer agents.",
    },
    {
        "rule_id": "kr_10_append_never_mutate",
        "statement": "Corrections are new hash-chained commits or proposals; never edit storage files directly or blind-retry 403/409 refusals.",
        "incident_ref": "v1-inc-10 & pilot-c2264bf: unedited trails resolved every dispute; blind sync retries hid RBAC refusals.",
    },
)

STARTER_ACTION_RULES: tuple[dict[str, Any], ...] = (
    {
        "rule_id": "ar_onboard",
        "match_target": "onboard",
        "statement": (
            "Onboarding checklist: (1) inventory every source file/record with SHA-256 provenance so nothing is unclaimed; "
            "(2) quarantine unverified imports in exploratory=true nodes or behind a stage-gate; "
            "(3) extract promises, decisions, and dead-ends via commits/proposals citing source_sha256 (reproduce, never transcribe blindly); "
            "(4) reconcile claims against primary feeds and log discrepancies explicitly; "
            "(5) stage and pass owner onboard gate before authoritative execution."
        ),
        "incident_ref": "v1-inc-08 & pilot-c2264bf: dropped severe rows in 3P dataset + invisible unclaimed files.",
        "precondition": {
            "required_state_keys": ["manifest_sha256"],
            "requires_executed_gate": None,
            "requires_gate_staging": True,
        },
    },
)

# Regulated Financial Sector AI Governance Rulepack (aligned with SARB / PA / FSCA Dec 2026 paper)
FINTECH_SARB_TAG_RULES: tuple[dict[str, Any], ...] = (
    {
        "rule_id": "tr_sarb_risk_low",
        "match_target": "risk:low",
        "statement": (
            "Low-risk AI tier (proportionality): run inside exploratory=true sandboxes or internal "
            "analytical tracks; record model_identifier in state."
        ),
        "incident_ref": "SARB-PA-FSCA-2026-C01: risk-based proportionality tiering.",
        "precondition": {
            "required_state_keys": ["model_identifier"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "tr_sarb_risk_medium",
        "match_target": "risk:medium",
        "statement": (
            "Medium-risk AI tier: autonomous agents submit proposals only (never direct commits); "
            "state must record model_identifier and validation_ref."
        ),
        "incident_ref": "SARB-PA-FSCA-2026-C04: model risk management & validation.",
        "precondition": {
            "required_state_keys": ["model_identifier", "validation_ref"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "tr_sarb_risk_high",
        "match_target": "risk:high",
        "statement": (
            "High-risk AI tier (credit, underwriting, pricing, customer-affecting acts): requires "
            "named accountable_executive, fairness_check_ref, and an executed human-in-the-loop gate."
        ),
        "incident_ref": "SARB-PA-FSCA-2026-C06: meaningful human oversight & executive accountability.",
        "precondition": {
            "required_state_keys": ["model_identifier", "accountable_executive", "fairness_check_ref"],
            "requires_executed_gate": "high_risk_signoff",
            "requires_gate_staging": True,
        },
    },
    {
        "rule_id": "tr_sarb_popia_data",
        "match_target": "popia:personal-data",
        "statement": (
            "POPIA & data governance: every node processing personal or customer financial data must "
            "record popia_lawful_basis and residency_region."
        ),
        "incident_ref": "SARB-PA-FSCA-2026-C03: POPIA data lineage & residency.",
        "precondition": {
            "required_state_keys": ["popia_lawful_basis", "residency_region"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "tr_sarb_tprm_portability",
        "match_target": "tprm:external-model",
        "statement": (
            "Third-party model concentration control: record fallback_model_provider and maintain "
            "model-agnostic state in SpineOS so external LLM providers remain hot-swappable."
        ),
        "incident_ref": "SARB-PA-FSCA-2026-C08: third-party dependency & systemic concentration risk.",
        "precondition": {
            "required_state_keys": ["fallback_model_provider"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
)

FINTECH_SARB_ACTION_RULES: tuple[dict[str, Any], ...] = (
    {
        "rule_id": "ar_sarb_high_risk_signoff",
        "match_target": "high_risk_signoff",
        "statement": (
            "High-risk financial decision gate: (1) verify input feature provenance & bias check; "
            "(2) confirm explainability rationale for customer/supervisor audit; "
            "(3) obtain owner Ed25519 signature over gate_id:payload_hash before execution."
        ),
        "incident_ref": "SARB-PA-FSCA-2026-C06: auditable human-in-the-loop intervention.",
        "precondition": {
            "required_state_keys": ["accountable_executive", "fairness_check_ref"],
            "requires_executed_gate": None,
            "requires_gate_staging": True,
        },
    },
    {
        "rule_id": "ar_sarb_model_deploy",
        "match_target": "model_deploy",
        "statement": (
            "Model / agent deployment checklist: verify MRM validation sign-off, drift thresholds, "
            "dead_end failure modes from staging, and rollback provider before promoting to production."
        ),
        "incident_ref": "SARB-PA-FSCA-2026-C05: agentic post-deployment drift & MRM.",
        "precondition": {
            "required_state_keys": ["validation_ref", "fallback_model_provider"],
            "requires_executed_gate": None,
            "requires_gate_staging": True,
        },
    },
)


def seed_starter_rules(engine: SpineEngine, principal: Principal) -> list[InheritedRuleView]:
    """Install the 10 production-earned starter kernel rules and core onboarding action checklist."""
    installed: list[InheritedRuleView] = []
    for item in STARTER_KERNEL_RULES:
        view = engine.upsert_rule(
            principal,
            rule_id=item["rule_id"],
            tier="kernel",
            match_target="*",
            statement=item["statement"],
            incident_ref=item["incident_ref"],
            precondition=item.get("precondition"),
            active=True,
        )
        installed.append(view)
    for item in STARTER_ACTION_RULES:
        view = engine.upsert_rule(
            principal,
            rule_id=item["rule_id"],
            tier="action",
            match_target=item["match_target"],
            statement=item["statement"],
            incident_ref=item["incident_ref"],
            precondition=item.get("precondition"),
            active=True,
        )
        installed.append(view)
    return installed


def seed_rulepack(
    engine: SpineEngine,
    principal: Principal,
    rulepack: str,
) -> list[InheritedRuleView]:
    """Install starter kernel rules plus a named domain governance rulepack (e.g. 'fintech-sarb')."""
    if rulepack not in ("starter", "fintech-sarb"):
        from spineos.models import ValidationError

        raise ValidationError(
            f"Unknown rulepack {rulepack!r}; supported: 'starter', 'fintech-sarb'"
        )
    installed = seed_starter_rules(engine, principal)
    if rulepack == "fintech-sarb":
        for item in FINTECH_SARB_TAG_RULES:
            installed.append(
                engine.upsert_rule(
                    principal,
                    rule_id=item["rule_id"],
                    tier="tag",
                    match_target=item["match_target"],
                    statement=item["statement"],
                    incident_ref=item["incident_ref"],
                    precondition=item["precondition"],
                    active=True,
                )
            )
        for item in FINTECH_SARB_ACTION_RULES:
            installed.append(
                engine.upsert_rule(
                    principal,
                    rule_id=item["rule_id"],
                    tier="action",
                    match_target=item["match_target"],
                    statement=item["statement"],
                    incident_ref=item["incident_ref"],
                    precondition=item["precondition"],
                    active=True,
                )
            )
    return installed
