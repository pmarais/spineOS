# Regulated Financial Institutions — SARB / PA / FSCA Agentic AI Reference Mapping

On **1 December 2026**, the **South African Reserve Bank (SARB)**, **Prudential Authority (PA)**, and **Financial Sector Conduct Authority (FSCA)** jointly published ***Governance and Regulatory Considerations for Artificial Intelligence in the South African Financial Sector*** (consultation window open through **26 February 2027**).

SpineOS v2 ships an out-of-the-box **`fintech-sarb`** governance rulepack (`spineos init --rulepack fintech-sarb`) that enforces these supervisory considerations in deterministic code—without internal embeddings, vendor lock-in, or prompt-only "honour system" guardrails.

---

## 1. Quickstart (`fintech-sarb` Rulepack)

```bash
# Initialize a regulated financial tenant with the fintech-sarb rulepack
.venv/bin/spineos --data-dir .spine_data init \
  --tenant bank_pilot \
  --owner head_of_mrm \
  --rulepack fintech-sarb

# Mint a read-only auditor token scoped to a specific division (Chinese-wall subtree)
.venv/bin/spineos --data-dir .spine_data token-mint \
  --tenant bank_pilot \
  --actor internal_audit \
  --role auditor \
  --roots "credit_underwriting"
```

---

## 2. Mechanical Control Mapping

| SARB / PA / FSCA Supervisory Theme | SpineOS v2 Primitive & Rulepack Enforcement |
| :--- | :--- |
| **Risk-Based Proportionality (Low / Medium / High)** | `risk:low` (`tr_sarb_risk_low`) runs inside `_exploratory: true` sandboxes; `risk:medium` (`tr_sarb_risk_medium`) requires `validation_ref` and confines agents to `proposals`; `risk:high` (`tr_sarb_risk_high`) requires `accountable_executive`, `fairness_check_ref`, and an executed `high_risk_signoff` gate. |
| **Agentic AI & Post-Deployment Drift** | Principals with `role="agent"` receive `403 FORBIDDEN` on direct writes to authoritative nodes; shared parameter/policy changes bump `contracts@vN`, halting unacknowledged tracks with `409 STALE_CONTRACT`; failed model configs persist permanently as `dead_end` pins. |
| **Meaningful Human-in-the-Loop & Executive Accountability** | Every commit records both `actor_id` (authenticated principal) and `author_id` (`X-Spine-Delegated-Actor`). High-impact actions (`high_risk_signoff`, `model_deploy`) require single-use payload-hashed `gates` signed by an `owner` (`Ed25519` over `gate_id:payload_hash`), writing an immutable `gate_receipt` commit. |
| **POPIA Data Lineage & Residency** | Nodes tagged `popia:personal-data` (`tr_sarb_popia_data`) mechanically reject commits missing `popia_lawful_basis` or `residency_region`. Self-host on-premises or in region-pinned PostgreSQL with `FORCE ROW LEVEL SECURITY`. |
| **Third-Party AI Concentration Risk** | Nodes tagged `tprm:external-model` (`tr_sarb_tprm_portability`) require a `fallback_model_provider`. Because SpineOS stores canonical JSON state with zero proprietary embeddings, Claude, Gemini, GPT, and local models hot-swap over standard MCP, and `.spine` snapshots export in one command. |
| **Independent ML & Agentic Auditability** | `role="auditor"` principals inspect vertical slices and `SITREP` briefs without write capability; `spineos doctor` verifies every SHA-256 `event_hash` (including UTC timestamps), contract `spec_hash`, and Ed25519 gate signature. |
