# SpineOS — Production Lessons & Design Rationale

Every major invariant in **SpineOS v2** traces directly to an operational incident in production or a structural lesson discovered during the **SpineOS v1** consultancy pilot, the "stranger install" test, and the Slice-1 redesign.

> *"A spine gets safer with every failure it survives — and safer still when code enforces what prose used to ask politely."*

---

## 1. The 10 Starter Kernel Invariants (and How v2 Enforces Them)

Seeded automatically via `spineos init --with-starter-rules` (or during `spineos migrate-v1` when a `SPINE.md` file is present) and defined in `spineos/lessons.py`. SpineOS caps active `kernel` rules at **10 per tenant** (`MAX_KERNEL_RULES = 10`) so Tier-0 boot (`spine_orient`) never bloats.

| Rule ID | Principle | Production Origin (`incident_ref`) | Mechanical Enforcement in v2 |
| :--- | :--- | :--- | :--- |
| `kr_01_orient_before_acting` | **Orient before acting.** Refresh state before mutating any node. | Quote drafted against a stale 6-message view when the live thread had 15 messages containing the real request. | `expected_version` OCC check on `spine_commit` rejects stale writes (`409 VERSION_CONFLICT`) with the fresh `open_node` slice attached. |
| `kr_02_quiet_log_means_we_went_quiet` | **A quiet log means WE went quiet.** Check inbound channels before recording `blocked_on`. | Second client request hidden past a preview cut went unanswered 27 days while the log looked healthy. | Surfaced at Tier-0 boot; `BLOCKED` and `NEXT` are explicitly separated in deterministic `spine_sitrep` output. |
| `kr_03_confirmations_carry_riders` | **Confirmations carry riders.** Read full inbound messages when logging payments or status updates. | Two document requests riding on payment confirmations went unread for four days. | Surfaced in Tier-0 kernel boot for every operator and agent session. |
| `kr_04_one_action_per_gate` | **One action per gate, no blind retry.** External sends/spends consume their approval once. | Client received the identical outbound message three times after a script retried an ambiguous exit code. | `spine_gate(op="execute")` atomically transitions `APPROVED -> EXECUTED` and writes a `gate_receipt` commit; replay attempts fail with `422 GATE_ALREADY_CONSUMED`. |
| `kr_05_offer_is_commitment` | **An offer is a commitment.** Never offer deliverables or terms outside the bound promise/contracts. | Casual "happy to send editable files" line forfeited final-milestone settlement leverage. | Ancestor `promise_chain` and `bound_contracts` are injected into every `spine_open_node` call; `promise_json` is immutable except via audited `promise_amend` commits. |
| `kr_06_flag_is_not_fix` | **A flag is not a fix.** Unresolved defect flags ship unless made blocking or assigned a `next_action`. | Three flagged citation defects survived four revisions into a delivered report. | Non-terminal nodes require a non-empty `next_action` on every commit; rules support `required_state_keys` and `requires_executed_gate`; upstream `stage` gates lock downstream tracks (`409 STAGE_GATE_LOCKED`). |
| `kr_07_prepare_action_first` | **Check the registered process first.** Run `spine_prepare_action` before improvising or declaring an outage. | Reported "fleet-wide outage" was a documented, by-design 404 in the runbook. | Tier-2 Micro-JIT `spine_prepare_action(node_id, verb)` delivers exact checklists, preconditions, and gate requirements in ~250 tokens right before execution. |
| `kr_08_reproduce_external_evidence` | **Feeds are facts; messages are claims.** Reproduce third-party datasets rather than transcribing them. | Supplied dataset had silently lost every severe-category record; reproduction caught what transcription missed. | Exploratory tracks (`exploratory=true`) allow safe reproduction/simulation watermarked with `_exploratory: true` before promoting to authoritative tracks. |
| `kr_09_bound_every_wait` | **Bound every wait.** Require both per-step timeouts and total wall-clock deadlines. | Unbounded watchdog hung 38 minutes on 1.9s of CPU work, blocking peer agents. | Stateless HTTP/MCP request transactions (`busy_timeout`, connection pools, zero long-held locks across network waits). |
| `kr_10_append_never_mutate` | **Append, never mutate.** History is append-only; corrections are new commits or proposals. | Every dispute resolved in production was resolved from an unedited ledger trail. | Storage files are never touched directly; every commit chains `prev_hash -> event_hash` over canonical JSON (including `created_at`), audited by `spineos doctor`. |

---

## 2. Architectural Lessons from v1 Pilots & Redesign

### Lesson A — Never claim "by construction" what no code checks (`v1` commit `746ed3a`)
In plain-file v1, documentation initially stated that ledgers were append-only and promises immutable "by construction"—yet any agent with filesystem write access could edit `LEDGER.jsonl` or `PROMISE.json` directly.
- **v2 Fix:** Humans and agents interact strictly via the authenticated REST / Remote MCP API. Role-based permissions (`owner`, `operator`, `agent`, `auditor`), subtree `allowed_roots`, `280`-char pinned summary caps, detached Ed25519 gate signatures, and SHA-256 hash chains are enforced in Python and verified by `spineos doctor`.

### Lesson B — Surface exact refusal reasons; never blind-retry policy/RBAC/OCC refusals (`v1` commit `c2264bf`)
During the first consultancy pilot, an RBAC refusal from the git server hook was swallowed by a retry loop, causing wasted turns and confusion, while untracked hand-written files were invisible to session manifests.
- **v2 Fix:** Every refusal returns an explicit structured code (`FORBIDDEN`, `PRECONDITION_FAILED`, `STAGE_GATE_LOCKED`, `VERSION_CONFLICT`, `STALE_CONTRACT`, `PROPOSAL_CONFLICT`). On `409 VERSION_CONFLICT` or `409 STALE_CONTRACT`, the API returns the fresh `open_node` vertical slice inside the `409` body so the caller reconciles in a single turn without blind retries.

### Lesson C — Never push live tenant operational state to the public product repository (`v1` commit `70cc2dd`)
In the v1 "stranger test", storing operational `cases/` inside a git clone of the open-source tool created a recurring hazard of pushing private client records to the upstream product repo.
- **v2 Fix:** Live tenant data lives in `.spine_data/<tenant_id>.db` (gitignored) or PostgreSQL with Row-Level Security (`SET LOCAL app.tenant_id`). Backups and cross-backend migrations use explicit `.spine` JSONL snapshots (`spineos export` / `spineos import`).

### Lesson D — Eliminate boot & sibling context bloat via the 3-Tier JIT Funnel
Reading a growing `SPINE.md`, every router/policy markdown file, and multi-hundred-line case ledgers at cold start caused context bloat and instruction dilution.
- **v2 Fix:**
  1. `spine_orient` (**<800 tokens**): `<=10` kernel rules + root/assigned nodes + counts + tag/action rule *names* only.
  2. `spine_open_node` (**<2,200 tokens**): walks strictly *up* `parent_id` (zero sibling leakage), loading ancestor promises, bound contracts, all pinned decisions/dead-ends/amendments, and **only the last 5 `step` commits** (older steps remain searchable via FTS `spine_search_history`).
  3. `spine_prepare_action` (**~250 tokens**): loads the checklist for the single verb about to run.

### Lesson E — Enforce PostgreSQL RLS even when DevOps connects with a superuser DSN
In PostgreSQL, table owners and `SUPERUSER` roles silently bypass `ENABLE ROW LEVEL SECURITY` unless `FORCE ROW LEVEL SECURITY` is set and superuser privileges are dropped.
- **v2 Fix:** `PostgresBackend` sets both `ENABLE` and `FORCE ROW LEVEL SECURITY` on all 8 tables and automatically switches transactions to a `NOBYPASSRLS` role (`SET LOCAL ROLE spineos_app_role`) before executing `SET LOCAL app.tenant_id = '<tenant_id>'`.
