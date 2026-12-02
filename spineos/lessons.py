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
