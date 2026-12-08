<p align="left">
  <a href="https://spineos.dev">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.svg">
      <img alt="SpineOS v2 — Institutional Memory &amp; Operational State Engine" src="docs/assets/banner-light.svg" height="62">
    </picture>
  </a>
</p>

**SpineOS v2** is an Apache-2.0 open-source, API-driven institutional memory and operational state engine for multi-human, multi-agent, long-running complex programs (scientific R&D, litigation, regulated finance, engineering) — [spineos.dev](https://spineos.dev).

> Legacy plain-file v1 is preserved under [`legacy_v1/`](legacy_v1/) and tagged at `v1.0-plainfile` (and Slice-1 at `v1-redesign-slice1`).
>
> **Documentation:**
> - [Architecture & 8-Table ANSI Schema](docs/architecture.md)
> - [Deployment, REST/MCP API & v1 Migration Guide](docs/deployment-and-api.md)
> - [Onboarding from External Systems & Raw File Dumps](docs/onboarding.md)
> - [Regulated Finance (SARB / PA / FSCA Agentic AI Reference Mapping)](docs/regulated-finance-sarb.md)
> - [Production Lessons & Starter Kernel Invariants](docs/lessons-learned.md)

---

## Get Started (Connect Any AI Chat in 30 Seconds)

No terminal commands or setup required on your laptop once a SpineOS server is running:

1. **Open a new AI chat** (Gemini, Claude, Cursor, etc.) and paste:
   > Connect to SpineOS at `https://<your-spineos-url>` and help me get started.
2. **Click the sign-in link** the chat sends you (`/login?code=...`):
   - Sign in or **Create an account** with your email and password in your browser (your password is never typed into the chat).
   - Signing up automatically creates your own private workspace **and** shows any workspaces someone already shared with your email.
3. **Return to the chat and say `"done"`**, then pick a project from the numbered list it shows you and talk normally:
   - *"What's the current status?"*
   - *"Show me this project's workflow rules (Central Dogma)."*
   - *"Save an update that we approved the draft."*
   - *"Create a new workspace for my Q2 plan."*
   - *"Share this workspace with sarah@example.com."*

---

## Core Architecture

1. **API-Only State Mutation:** Humans and AI agents interact strictly through an authenticated **REST + Remote Streamable HTTP MCP API** (or stdio MCP)—never by editing storage files directly.
2. **3-Tier Just-in-Time (JIT) Context Funnel:**
   - **Tier 0 (`spine_orient`, <800 tokens):** Active kernel rules (`<=10` hard cap), non-terminal root/assigned nodes, stale contract count, pending gates/proposals, and available `tag` / `action` rule names.
   - **Tier 1 (`spine_open_node`, ~1,500–2,200 tokens):** Walks strictly *up* `parent_id` to root (zero sibling log leakage), returning the ancestor promise chain, bound contracts (`is_stale`), current folded state, all pinned memory (`decision`, `dead_end`, `promise_amend`), only the last 5 `step` commits, stage-gates, and inherited domain `tag` rules.
   - **Tier 2 (`spine_prepare_action`, ~250 tokens):** Action-specific checklists, declarative preconditions, and gate requirements right before acting.
3. **Mechanical Drift Prevention (Zero LLM Calls Inside Engine):**
   - **Optimistic Concurrency Control (OCC):** `expected_version` checked atomically; `HTTP 409` returns the fresh `open_node` payload so callers reconcile in one turn.
   - **Hash-Chained Tamper-Evident Commits:** Every commit hashes `{tenant_id, node_id, node_version, prev_hash, actor_id, author_id, kind, summary, patch_json, created_at}` over canonical sorted-key JSON.
   - **Versioned Cross-Track Contracts:** Updating a contract flags unacknowledged subscriber subtrees `STALE_CONTRACT` (`HTTP 409`) until explicitly reconciled via `ack_contracts`.
   - **Unified Action Gates & Epistemic Stage-Gates:** Supports detached Ed25519 owner approvals (`gate_id:payload_hash`), live payload tamper rejection, single-use consumption receipts, upstream stage-gate locks, and `_exploratory: true` watermarking.
4. **Hot-Swappable Storage Backends (7 Dialect-Free Methods):**
   - `SQLiteBackend`: File-per-tenant SQLite WAL + FTS5 step search.
   - `PostgresBackend`: Shared-schema PostgreSQL MVCC + Row-Level Security (`SET LOCAL app.tenant_id`).
   - `.spine` deterministic JSONL snapshots (`export` / `import`) with SHA-256 verification and read-only Markdown mirrors.

---

## Quickstart

```bash
# Install core + dev/postgres extras
uv venv .venv
uv pip install --python .venv/bin/python -e ".[postgres,dev]"

# Initialize a tenant, mint an initial owner Bearer token, and seed the 10 starter kernel invariants
.venv/bin/spineos --data-dir .spine_data init --tenant acme --owner alice --with-starter-rules

# Mint a scoped agent token
.venv/bin/spineos --data-dir .spine_data token-mint \
  --tenant acme --actor claude_worker --role agent --roots "*"

# Run REST API + Remote Streamable HTTP MCP server (/mcp)
.venv/bin/spineos --data-dir .spine_data serve --host 127.0.0.1 --port 8080

# Run cryptographic & relational integrity audit
.venv/bin/spineos --data-dir .spine_data doctor --tenant acme

# Export deterministic .spine archive + read-only Markdown mirror
.venv/bin/spineos --data-dir .spine_data export \
  --tenant acme --out acme.spine --mirror-dir ./mirror_md

# Migrate a plain-file v1 spine directory into v2
.venv/bin/spineos --data-dir .spine_data migrate-v1 \
  --v1-dir legacy_v1/examples/demo_spine --tenant demo --owner jo

# Onboard an external CSV/JSON export or raw folder/dataroom dump
.venv/bin/spineos --data-dir .spine_data onboard \
  --tenant acme --actor alice --from-file ./jira_export.csv --source jira
.venv/bin/spineos --data-dir .spine_data onboard \
  --tenant acme --actor alice --from-dir ./raw_dataroom --source dataroom
```

---

## Repository Layout

```text
spineos/
  models.py          # Pydantic wire schemas, domain types, structured HTTP/MCP errors
  hashing.py         # Canonical JSON, SHA-256 commit/contract/gate hashing, Ed25519 verify
  engine.py          # Stateless SpineEngine: JIT funnel, OCC, contracts, gates, sitrep, doctor
  storage/
    base.py          # Abstract StorageBackend (7 dialect-free methods) & ANSI SQL schema
    sqlite.py        # SQLite WAL implementation (1 .db file per tenant_id + FTS5)
    postgres.py      # PostgreSQL MVCC + RLS implementation (SET LOCAL app.tenant_id)
  server/
    auth.py          # Bearer token SHA-256 resolution & X-Spine-Delegated-Actor validation
    http_api.py      # FastAPI REST routes + mounted Remote HTTP MCP (/mcp)
    mcp_server.py    # Remote Streamable HTTP & stdio MCP tool bindings
  portable.py        # Deterministic .spine JSONL export/import + read-only Markdown mirror
  migrate_v1.py      # Plain-file v1 -> v2 importer with state parity & doctor verification
  cli.py             # Operator & admin CLI
tests/
  test_engine_occ.py
  test_jit_and_contracts.py
  test_gates_and_rbac.py
  test_portable_and_postgres.py
legacy_v1/           # Preserved plain-file SpineOS v1 implementation & examples
```

## Running Tests

```bash
.venv/bin/pytest -v
```

To run the live PostgreSQL MVCC + RLS test matrix against an external PostgreSQL instance, set `SPINE_PG_DSN`:

```bash
SPINE_PG_DSN="postgresql://localhost/spineos_test" .venv/bin/pytest -v
```
