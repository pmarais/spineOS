# AGENTS.md — Operating SpineOS v2

SpineOS v2 is an **API-driven institutional memory and operational state engine**. Models and humans interact strictly through the authenticated **REST API** or **Remote Streamable HTTP / stdio MCP tools**—never by mutating storage files directly.

## Mandatory 3-Tier JIT Funnel

1. **Tier 0 Boot (`spine_orient`):** Call first in every session. Inspect active `kernel` rules (`<=10`), non-terminal root/assigned nodes, stale contract counts, pending gates/proposals, and available `tag` and `action` rule names.
2. **Tier 1 Vertical Slice (`spine_open_node(node_id)`):** Load ONLY the target node's vertical slice (`promise_chain`, `bound_contracts`, materialized `state`, pinned `decision`/`dead_end`/`promise_amend` commits, last 5 `step` commits, `stage_gates`, and inherited `tag` rules). Do not load sibling tracks unless assigned. For the complete chain and run list, call `spine_history(node_id)` or `spine_get_run(run_id)`.
3. **Tier 2 Micro-JIT (`spine_prepare_action(node_id, action_verb)`):** Call immediately before executing a domain action verb to retrieve action-specific checklists, declarative preconditions, and gate requirements.

## State Mutation & Governance Invariants

1. **Optimistic Concurrency (`spine_commit`):** Always pass the `expected_version` from `spine_open_node`. On `409 VERSION_CONFLICT` or `409 STALE_CONTRACT`, reconcile against the fresh `open_node` payload returned in the error response instead of blindly retrying.
2. **Autonomous Agent Proposals (`spine_propose`):** Principals with `role="agent"` commit directly ONLY on `exploratory=true` nodes (automatically watermarked `_exploratory: true`). On authoritative nodes, submit changes via `spine_propose` for `owner`/`operator` promotion via `spine_review_proposal`.
3. **Pinned Token Discipline:** Keep `decision` and `dead_end` commit summaries `<= 280` characters and ensure every non-terminal node retains a non-empty `next_action` in `state`.
4. **Gates (`spine_gate`):** Any irreversible external action or epistemic track transition must follow `stage` -> `approve` (`owner` role, with detached Ed25519 signature over `gate_id:payload_hash` when configured) -> `execute` / `pass` (single-use live payload hash verification + `gate_receipt` commit).
5. **Deterministic Reporting (`spine_sitrep`):** Render `DONE / DECIDE / NEXT / BLOCKED / DEAD_ENDS` briefs deterministically via `spine_sitrep(node_id)`.
6. **External System & File-Dump Onboarding (`onboard`):** Treat external exports and raw file dumps as unverified evidence: inventory with SHA-256 provenance (`spine_onboard_records` or `spineos onboard --from-file/--from-dir`), call `spine_prepare_action(node_id, "onboard")`, reconcile claims in `exploratory=true` nodes or proposals citing `sha256`, and require owner `onboard` gate sign-off before authoritative execution (see [docs/onboarding.md](docs/onboarding.md)).

## Authentication & Delegation

- Present `Authorization: Bearer <token>` on all HTTP REST (`/v1/*`) and Remote HTTP MCP (`/mcp`) requests (or `SPINE_TOKEN` in `--stdio` MCP mode).
- When an `owner` or `operator` delegates to an agent session, pass `X-Spine-Delegated-Actor: agent:<name>` so commits record both `actor_id` (authenticated principal) and `author_id` (delegated creator).

## Development & Integrity Verification

```bash
.venv/bin/pytest -v
.venv/bin/spineos --data-dir .spine_data doctor --tenant <tenant_id>
```
