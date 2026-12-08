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


# Scientific R&D & Academic Production Rulepack (Google / Scholar / DeepMind / Antigravity Science)
SCIENCE_GOOGLE_TAG_RULES: tuple[dict[str, Any], ...] = (
    {
        "rule_id": "tr_sci_central_dogma",
        "match_target": "science:central-dogma",
        "statement": (
            "Central Dogma (DNA -> mRNA -> Protein): author standalone Markdown elements using [@citekey] "
            "and table CSVs; assemble multi-output deliverables strictly via compile lists (never cut/stitch "
            "rendered docs); freeze analysis scripts and emit a single canonical numbers_sha256."
        ),
        "incident_ref": "sci-dogma-01: stitched course headings & dual-precision table/figure drift.",
        "precondition": {
            "required_state_keys": ["format_contract_locked"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "tr_sci_claim_entailment",
        "match_target": "science:claim-verified",
        "statement": (
            "Claim-level entailment standard (Scholar / OpenAlex / PubMed / CrossRef + Antigravity citation-checker): "
            "DOI resolution alone is insufficient; verify attributed empirical claims against full-text PDFs/XML "
            "with zero unresolved MAJOR_INCONSISTENCY or unsupported claims (citation_audit_sha256)."
        ),
        "incident_ref": "sci-cite-02: 10/10 false protocol claims & 67 misattributions passed HTTP-200 DOI lints.",
        "precondition": {
            "required_state_keys": ["citation_audit_sha256"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "tr_sci_ethics_privacy",
        "match_target": "privacy:clinical-ethics",
        "statement": (
            "Clinical ethics & POPIA/HIPAA control: multimodally verify HREC/IRB clearance number, expiry date, "
            "and approved verbatim title from primary certificate PDFs/embedded media (ethics_verified_ref); "
            "enforce 18-identifier de-identification and data residency."
        ),
        "incident_ref": "sci-ethics-03: swapped HREC certificate at release, lapsed IRB, and scanned-media title drift.",
        "precondition": {
            "required_state_keys": ["ethics_verified_ref"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "tr_sci_correction_redline",
        "match_target": "type:correction",
        "statement": (
            "Supervised revision & redline substrate rule: reverse-transcribe baseline faithfully, map 100% of "
            "reviewer/examiner comments in a comment ledger (comment_ledger_closed), retain >=50% client paragraphs "
            "with OOXML tracked changes, and scrub docProps/core.xml on double-blind venues."
        ),
        "incident_ref": "sci-redline-04: fresh rewrite lost 109 examiner comments; 221/428 DOCXs leaked dc:creator.",
        "precondition": {
            "required_state_keys": ["comment_ledger_closed"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "tr_sci_molecular_deepmind",
        "match_target": "science:molecular",
        "statement": (
            "Translational genomics, structural biology & pharmacology ground-truth rule: verify genetic variants, "
            "protein folds, and drug-target claims against DeepMind & primary APIs (AlphaGenome, AlphaFold, ClinVar, "
            "gnomAD, OpenTargets, ChEMBL) in exploratory tracks before authoring prose."
        ),
        "incident_ref": "sci-deepmind-05: computational ground-truth verification for molecular/translational studies.",
        "precondition": {
            "required_state_keys": ["molecular_ground_truth_ref"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
)

SCIENCE_GOOGLE_ACTION_RULES: tuple[dict[str, Any], ...] = (
    {
        "rule_id": "ar_sci_build_contract",
        "match_target": "build_contract",
        "statement": (
            "Pre-drafting Build Contract checklist (00_FORMAT, 02_MANIFEST, 03_READINESS): (1) bind versioned "
            "institution/venue contracts; (2) lock verbatim title, aim, objectives, and required_sections with "
            "source provenance; (3) halt drafting while any never_defaults readiness fact (target_venue, ethics_ref, "
            "cohort_n, corrections_mode, dataset) is open."
        ),
        "incident_ref": "sci-contract-01: 60% of post-v1 rework traced to unasked readiness facts & unwritten format specs.",
        "precondition": {
            "required_state_keys": ["format_contract_locked", "readiness_open_count"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "ar_sci_lit_verify",
        "match_target": "lit_search_verify",
        "statement": (
            "Google/Antigravity Literature & Entailment Cascade: (1) run scripted OpenAlex + PubMed/PMC + EuropePMC "
            "+ Scholar search saving JSON query logs; (2) fetch full-text PDFs/XML via paper-finder with SHA-256; "
            "(3) extract bounding-box segments via paper-processing and synthesis tables via dataset-curator; "
            "(4) run citation-checker + citation-check-viewer sidecar to verify metadata & claim entailment."
        ),
        "incident_ref": "sci-cite-02: prose search DOI hallucinations, broken XML parsers, and unsupported claims.",
        "precondition": {
            "required_state_keys": ["citation_audit_sha256"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "ar_sci_data_reconcile",
        "match_target": "data_reconcile_stats",
        "statement": (
            "Statistical Reproduction & Canonical NUMBERS.json checklist: (1) reproduce raw dataset vs prior "
            "statistician outputs in an exploratory=true node; (2) verify normality, denominators, units, effect "
            "sizes, and 95% CIs; (3) record contradictions explicitly; (4) freeze script emitting numbers_sha256 "
            "for both tables and figure_lint-audited plots."
        ),
        "incident_ref": "sci-stats-03: p=0.0195 missed in analyst prose, TTP hours/days swap, and 2dp vs raw plot drift.",
        "precondition": {
            "required_state_keys": ["numbers_sha256"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "ar_sci_review_loop",
        "match_target": "review_loop",
        "statement": (
            "Parallel 3-Lens Scientific Review & Concision Loop: run independent low-context subagents on Markdown "
            "(peer-review referee report, scholar-evaluation 8-dim >=4/5, scientific-critical-thinking GRADE/RoB) "
            "followed by 4th-pass Concision Lens; re-verify any added citations; escalate to owner if >3 rounds."
        ),
        "incident_ref": "sci-review-04: pre-render content convergence & concision discipline.",
        "precondition": {
            "required_state_keys": ["scholar_eval_min_score"],
            "requires_executed_gate": None,
            "requires_gate_staging": False,
        },
    },
    {
        "rule_id": "ar_sci_qa_audit",
        "match_target": "qa_audit",
        "statement": (
            "Independent Non-Builder 17-Check QA Gate: a separate QA actor (never the builder) verifies manifest "
            "closure, artifact_lint (INTERNAL/TOOLCITE/backticks/cite-seq), citation-checker 0 unsupported claims, "
            "edit_lint >=50% paragraph retention, blinded docProps scrub, and HTML-Proof-to-DOCX reference parity."
        ),
        "incident_ref": "sci-qa-05: self-certified builders missed Proof-vs-DOCX citation divergence & leaked metadata.",
        "precondition": {
            "required_state_keys": ["qa_audit_sha256"],
            "requires_executed_gate": None,
            "requires_gate_staging": True,
        },
    },
    {
        "rule_id": "ar_sci_release_deliverable",
        "match_target": "release_deliverable",
        "statement": (
            "Cryptographic Final Release Gate: confirm 100% bank-posted settlement (bank_settlement_uuid, never POP "
            "screenshot alone), release qa_audit_sha256, unwatermarked deliverable_sha256, AS_SENT archive, and "
            "consume single-use Ed25519 owner-approved release_deliverable gate."
        ),
        "incident_ref": "sci-release-06: un-gated email release loophole & premature pre-settlement PDF send.",
        "precondition": {
            "required_state_keys": ["bank_settlement_uuid", "qa_audit_sha256", "deliverable_sha256"],
            "requires_executed_gate": "release_deliverable",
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
    """Install starter kernel rules plus a named domain governance rulepack."""
    if rulepack not in ("starter", "fintech-sarb", "science-google"):
        from spineos.models import ValidationError

        raise ValidationError(
            f"Unknown rulepack {rulepack!r}; supported: 'starter', 'fintech-sarb', 'science-google'"
        )
    installed = seed_starter_rules(engine, principal)
    tag_pack: tuple[dict[str, Any], ...] = ()
    action_pack: tuple[dict[str, Any], ...] = ()
    if rulepack == "fintech-sarb":
        tag_pack = FINTECH_SARB_TAG_RULES
        action_pack = FINTECH_SARB_ACTION_RULES
    elif rulepack == "science-google":
        tag_pack = SCIENCE_GOOGLE_TAG_RULES
        action_pack = SCIENCE_GOOGLE_ACTION_RULES

    for item in tag_pack:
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
    for item in action_pack:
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
