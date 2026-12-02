# SpineOS v2 — Onboarding Process (External Systems & Raw File Dumps)

Onboarding an existing program from another system (Jira, Linear, GitHub Issues, ClickUp, CRM, LIMS, legal matter trackers) or from a raw file dump (shared drives, client datarooms, email/document archives) is a **first-class registered process** in SpineOS v2.

> **Core Principle (Lesson #8 & `c2264bf`):** Third-party exports and file dumps are *evidence, not authoritative truth*. Every file and external row is cryptographically inventoried (`SHA-256`) so zero artifacts go invisible, quarantined by default (`exploratory=true` + staged `onboard` gate), reconciled by operators/agents outside the engine, and unlocked only after owner gate sign-off.

---

## 1. The 5-Stage Onboarding Protocol

```mermaid
flowchart LR
    S1["1. Inventory & Hash\n(spineos onboard)"] --> S2["2. Quarantine\n(_exploratory: true + Staged Gate)"]
    S2 --> S3["3. Agent Extraction\n(prepare_action 'onboard' -> propose/commit)"]
    S3 --> S4["4. Reconcile & Audit\n(spine_sitrep + spineos doctor)"]
    S4 --> S5["5. Owner Sign-Off\n(spine_gate approve -> execute/pass)"]
```

1. **Deterministic Inventory & SHA-256 Manifest (`spineos onboard` / `POST /v1/onboard/records`):**
   - Zero LLM calls run inside SpineOS.
   - Every external record or file in the dump is hashed (`source_record_sha256` / file `sha256` -> `manifest_sha256`) so nothing is silently dropped or unclaimed.
2. **Quarantine Before Authority (`exploratory=true` + Staged Gate):**
   - By default, onboarded nodes are created with `exploratory=true` (automatically watermarking state with `"_exploratory": true`) and an `onboard` gate is staged (`status="STAGED"`).
   - If onboarding feeds an authoritative downstream program track, pass `--unlocks-node <target_node_id>` to stage an epistemic `stage` gate that mechanically locks the downstream track (`409 STAGE_GATE_LOCKED`) until onboarding passes.
3. **Micro-JIT Agent Extraction (`spine_prepare_action(node_id, "onboard")`):**
   - Operators or AI agents call `spine_open_node(intake_node_id)` and `spine_prepare_action(intake_node_id, "onboard")` to load the `ar_onboard` checklist (`~250` tokens).
   - Agents read the raw PDFs/spreadsheets/emails *outside* SpineOS, verify claims against primary feeds (bank, court, lab instrument outputs), and write structured `promise_amend`, `decision`, `dead_end`, and `step` commits/proposals citing the exact `sha256` from the manifest.
4. **Reconciliation & Parity Audit (`spine_sitrep` + `spineos doctor`):**
   - Unreconciled contradictions between files (e.g., an invoice total disagreeing with a signed SOW) are recorded as `BLOCKED` items or `DECIDE` options—never guessed or smoothed over.
   - Run `spineos doctor --tenant <tenant>` to verify hash chains, state folds, and rule preconditions.
5. **Owner Gate Sign-Off (`spine_gate`):**
   - An `owner` principal reviews the `SITREP`, approves the staged `onboard` gate (`op="approve"`, with detached Ed25519 signature when configured), and executes/passes it (`op="execute"` or `op="pass"`), writing an immutable `gate_receipt` commit.

---

## 2. Path A: Onboarding Structured System Exports (CSV / TSV / JSON / JSONL)

Use `--from-file` (CLI) or `POST /v1/onboard/records` / `spine_onboard_records` (REST / MCP) to import exports from Jira, Linear, GitHub Issues, ClickUp, Asana, Notion, Benchling, or CRMs.

### Automatic Field Mapping
`spineos onboard` automatically maps common external export columns (and preserves all remaining columns verbatim under `state.external_fields`):

| SpineOS Field | Recognized External Column / Key Aliases |
| :--- | :--- |
| `node_id` | `node_id`, `id`, `key`, `issue_key`, `case_id`, `slug` |
| `parent_id` | `parent_id`, `parent`, `parent_key`, `epic_key` *(auto-sorted parent-before-child)* |
| `title` | `title`, `summary`, `name`, `subject` |
| `owner_id` | `owner_id`, `owner`, `assignee` |
| `status` | `open`/`todo`/`backlog`/`in_progress` -> `open`; `blocked`/`waiting`/`on_hold` -> `blocked`; `done`/`closed`/`resolved`/`shipped` -> `done`; `cancelled`/`wontfix` -> `cancelled` |
| `tags` | `tags`, `labels`, `category`, `type` *(comma/semicolon string or JSON array)* |
| `promise` | `promise` object, or `scope`, `deadline`/`due_date`/`due`, `budget`/`total`, `client`, `deliverable`, `priority` |
| `next_action` | `next_action`, `next`, `next_step` |
| `commits` | `history`, `comments`, `commits` *(imported sequentially as hash-chained commits)* |

### CLI Examples
```bash
# Import a Jira / Linear CSV export under an exploratory intake root node
.venv/bin/spineos --data-dir .spine_data onboard \
  --tenant acme --actor alice \
  --from-file ./exports/jira_issues.csv \
  --source jira \
  --root-id intake_jira_q4

# Import a JSON / JSONL CRM or LIMS dump
.venv/bin/spineos --data-dir .spine_data onboard \
  --tenant acme --actor alice \
  --from-file ./exports/lims_plates.jsonl \
  --source benchling
```

### Remote API / Agent Example (`POST /v1/onboard/records`)
```bash
curl -s -X POST http://127.0.0.1:8080/v1/onboard/records \
  -H "Authorization: Bearer $SPINE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "source_system": "linear",
    "root_node_id": "intake_linear",
    "field_map": {"node_id": "identifier", "owner_id": "lead"},
    "records": [
      {"identifier": "ENG-101", "title": "Auth service migration", "status": "in_progress", "lead": "bob"},
      {"identifier": "ENG-102", "parent": "ENG-101", "title": "Rotate Ed25519 keys", "status": "blocked"}
    ]
  }'
```

---

## 3. Path B: Onboarding Raw Folder / Dataroom File Dumps (`--from-dir`)

When handed a messy directory of contracts, PDFs, spreadsheets, lab data, and markdown notes:

```bash
# 1. Create the authoritative target program node (optional)
# 2. Inventory the raw folder dump and lock the target node behind an epistemic stage-gate:
.venv/bin/spineos --data-dir .spine_data onboard \
  --tenant acme --actor alice \
  --from-dir ./client_dataroom_2026 \
  --source dataroom \
  --root-id intake_dataroom_2026 \
  --unlocks-node matter_meridian_auth
```

What `spineos onboard --from-dir` does deterministically:
1. **Hashes every file** in chunks (`sha256`, `size_bytes`, `mtime_utc`) and computes a deterministic `manifest_sha256` across all relative paths + hashes.
2. **Extracts zero-inference structural metadata**: CSV/TSV column headers & row counts, JSON top-level keys/array lengths, JSONL line counts, and Markdown/text line counts & headings.
3. **Shards top-level subfolders into child track nodes** (`intake_dataroom_2026_<subfolder>`) so multiple agents can reconcile separate folders in parallel without OCC version contention.
4. **Registers `ar_onboard` and stages the `onboard` gate** carrying `manifest_sha256` so the owner approves the exact inventoried dump.
