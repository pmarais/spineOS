<p align="left">
  <a href="https://spineos.dev">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.svg">
      <img alt="SpineOS v2 — Institutional Memory &amp; Operational State Engine" src="docs/assets/banner-light.svg" height="62">
    </picture>
  </a>
</p>

**Save a decision in Claude, pick it up in Gemini or Cursor, and enforce the same rules across every parallel track.** Every time AI models improve, your organization's commitments, playbooks, and failed paths stay intact and auditable — [spineos.dev](https://spineos.dev).

**SpineOS v2** is an Apache-2.0 open-source institutional memory and operational state engine: **Current Position + Immutable Decision/Dead-End Ledger + Project Playbook**, served over REST (`/v1/*`), Remote HTTP MCP (`/mcp`), and a built-in Web Dashboard (`/app`) with zero embeddings and zero drift.

> **Let an AI agent install SpineOS for you:** point your agent to [`INSTALL_FOR_AGENTS.md`](INSTALL_FOR_AGENTS.md).
>
> **Documentation:**
> - [Install for Agents (1-Prompt Setup)](INSTALL_FOR_AGENTS.md)
> - [Architecture & 8-Table ANSI Schema](docs/architecture.md)
> - [Deployment Topologies, REST/MCP API & v1 Migration](docs/deployment-and-api.md)
> - [Onboarding from External Systems & Raw File Dumps](docs/onboarding.md)
> - [Regulated Finance (SARB / PA / FSCA Agentic AI Reference Mapping)](docs/regulated-finance-sarb.md)
> - [Production Lessons & Starter Kernel Invariants](docs/lessons-learned.md)
> - [Security model](docs/security-model.md)
> - [Science run logs, raw files, and client sharing](docs/science-run-log.md)
> - Legacy plain-file v1 preserved under [`legacy_v1/`](legacy_v1/) (`v1.0-plainfile`).

---

## Get Started (Connect Any AI Chat in 30 Seconds)

No terminal commands or setup required on your laptop once a SpineOS server is running:

1. **Open any new AI chat** (Gemini, Claude, Cursor, etc.) and paste:
   > Connect to SpineOS at `https://<your-spineos-url>` and help me get started.
2. **Click the sign-in link** the chat gives you (`/login?code=...`):
   - Sign in or **Create an account** with your email and password in your browser (your password is never typed into the chat).
   - The first account on a new server can register directly. Later accounts need an invite code from a workspace owner (`SPINE_REGISTRATION=invite`, the default).
   - Signing up creates your own private **Workspace** and shows any workspaces or projects already shared with your email.
3. **Return to the chat and say `"done"`**, pick a **Project** from the numbered list, and talk normally:
   - *"What's the current status?"*
   - *"Show me this project's Playbook."* *(how work moves through stages and what rules apply)*
   - *"Save an update that we approved the draft."*
   - *"Create a new workspace for my Q2 plan."*
   - *"Share this workspace with sarah@example.com."*
4. **Or open the built-in Web Dashboard** at `https://<your-spineos-url>/app` to browse workspaces, read Playbooks and status briefs, and approve pending gates or proposals in 1 click.

**Using Claude Code?** Connect in one command:
```bash
claude mcp add --transport http --scope user spineos https://<your-spineos-url>/mcp \
  --header "Authorization: Bearer <your-token>"
```

---

## How SpineOS Organizes Work (3 Simple Layers)

1. **Workspace** *(group / tenant root)*: Holds your team's core rules (`<=10` non-negotiable invariants), members, and project list. Users can create their own workspaces by email and share full workspaces or individual project subtrees with colleagues.
2. **Project Playbook** *(internally: Central Dogma, `/v1/nodes/{id}/playbook` or `/dogma`)*: Defines the directional workflow (`Research -> Verified Facts -> Conclusions -> Client Report`), rules of engagement, and forbidden shortcuts on the project root—automatically inherited by every sub-track underneath.
3. **Projects & Tracks** *(vertical slices via `open_node`)*: Isolated workstreams carrying only their ancestor promises, active contracts, pinned decisions (`<=280` chars), failed paths (`dead_end`), approvals (`gates`), and the last 5 steps—with zero sibling log leakage.

---

## Core Architecture

1. **API-Only & Self-Describing:** Humans and AI agents interact strictly through an authenticated **REST (`/v1/*`) + Remote Streamable HTTP MCP (`/mcp`)** API (or local `--stdio` MCP). Unauthenticated `GET /` and `GET /AGENTS.md` serve a self-describing boot card so zero-context chats onboard automatically, and `/login` + `/v1/auth/device` provide 1-click browser sign-in.
2. **Email Workspaces & Subtree Sharing:** Built-in email registration/login (`spu_...` session tokens in `_accounts.db`) alongside scoped workspace tokens (`spn_...`). Owners can share full workspaces or specific subtrees (`allowed_roots`) by email—even before the recipient registers—and switch workspaces via `X-Spine-Workspace`.
3. **3-Tier Just-in-Time (JIT) Context Funnel:**
   - **Tier 0 (`spine_orient`, `<800` tokens):** Active kernel rules (`<=10`), non-terminal root/assigned nodes, stale contract count, pending gates/proposals, and available `tag` / `action` rule names.
   - **Tier 1 (`spine_open_node`, `~1,500–2,200` tokens):** Walks strictly *up* `parent_id` to root, returning ancestor promises, bound contracts (`is_stale`), current folded state, pinned memory (`decision`, `dead_end`, `promise_amend`), last 5 `step` commits, stage-gates, and inherited `tag` / Playbook rules.
   - **Tier 2 (`spine_prepare_action`, `~250` tokens):** Action-specific checklists, declarative preconditions, and gate requirements right before acting.
4. **Mechanical Drift Prevention (Zero LLM Calls or Embeddings Inside Engine):**
   - **Optimistic Concurrency Control (OCC):** Atomic `expected_version`; `HTTP 409` returns the fresh `open_node` payload for one-turn reconciliation.
   - **Hash-Chained Immutable Commits:** SHA-256 chain over canonical sorted-key JSON (`spineos doctor` verifies integrity).
   - **Versioned Cross-Track Contracts:** Updating a contract flags unacknowledged subscriber subtrees `STALE_CONTRACT` (`HTTP 409`) until reconciled via `ack_contracts`.
   - **Action & Epistemic Stage-Gates:** Detached Ed25519 owner approvals (`gate_id:payload_hash`), live payload tamper rejection, single-use receipts, and `_exploratory: true` watermarking.
5. **Hot-Swappable Storage Backends (7 Dialect-Free Methods):**
   - `SQLiteBackend`: File-per-tenant SQLite WAL + FTS5 step search (stateless HTTP/MCP survives server restarts with zero lost context).
   - `PostgresBackend`: Shared-schema PostgreSQL MVCC + Row-Level Security (`SET LOCAL app.tenant_id`).
   - `.spine` deterministic JSONL snapshots (`export` / `import`) + read-only Markdown mirrors.

---

## Self-Host Quickstart

```bash
# Install core + dev/postgres extras
uv venv .venv
uv pip install --python .venv/bin/python -e ".[postgres,dev]"

# Initialize a group workspace with starter (or fintech-sarb / science-google) rules + master & agent tokens
.venv/bin/spineos --data-dir .spine_data group init acme \
  --owner alice@acme.com --rulepack starter --url http://127.0.0.1:8080

# Run REST API + Remote Streamable HTTP MCP (/mcp) + 1-click browser sign-in (/login)
.venv/bin/spineos --data-dir .spine_data serve --host 0.0.0.0 --port 8080

# Set a project's Playbook (directional workflow & rules of engagement)
.venv/bin/spineos --data-dir .spine_data playbook set acme_root --tenant acme --owner alice@acme.com \
  --stage "Primary Literature" --stage "Verified Facts" --stage "Conclusions" --stage "Client Report" \
  --rule "Never cite unverified claims as facts."

# Run cryptographic & relational integrity audit
.venv/bin/spineos --data-dir .spine_data doctor --tenant acme

# Export deterministic .spine archive + read-only Markdown mirror
.venv/bin/spineos --data-dir .spine_data export \
  --tenant acme --out acme.spine --mirror-dir ./mirror_md

# Onboard an external CSV/JSON export or raw folder/dataroom dump with SHA-256 provenance
.venv/bin/spineos --data-dir .spine_data onboard \
  --tenant acme --actor alice@acme.com --from-dir ./raw_dataroom --source dataroom
```

---

## Repository Layout

```text
spineos/
  models.py            # Pydantic wire schemas, domain types, structured HTTP/MCP errors
  hashing.py           # Canonical JSON, SHA-256 commit/contract/gate hashing, Ed25519 verify
  engine.py            # Stateless SpineEngine: JIT funnel, OCC, contracts, gates, sitrep, doctor
  dogma.py             # Project Playbook / Central Dogma (pipeline, rules of engagement, inheritance)
  lessons.py           # Starter kernel invariants & domain rulepacks (fintech-sarb, science-google)
  onboard.py           # External CSV/JSON & raw dataroom SHA-256 provenance onboarding
  portable.py          # Deterministic .spine JSONL export/import + read-only Markdown mirror
  migrate_v1.py        # Plain-file v1 & Slice-1 -> v2 importer with parity & doctor verification
  client_cli.py        # Universal HTTP client CLI & ~/.config/spineos/v2/profiles.json manager
  skill_installer.py   # User-global spineos-v2-* skill installer (Antigravity, Claude, Codex, Cursor)
  cli.py               # Admin, group init, playbook, server, and operator CLI
  storage/
    base.py            # Abstract StorageBackend (7 dialect-free methods) & 8-table ANSI SQL schema
    sqlite.py          # SQLite WAL implementation (1 .db file per tenant_id + FTS5)
    postgres.py        # PostgreSQL MVCC + RLS implementation (SET LOCAL app.tenant_id)
  server/
    accounts.py        # Email identity (_accounts.db), personal workspaces, sharing, device-code auth
    auth.py            # Workspace (spn_) & email-user (spu_) Bearer auth + X-Spine-Workspace
    login_ui.py        # Zero-dependency HTML /login page for 1-click browser sign-in
    dashboard_ui.py    # Zero-dependency HTML /app Web Dashboard for browsing & approvals
    http_api.py        # FastAPI REST routes, self-describing GET / boot card, mounted /mcp
    mcp_server.py      # Stateless Remote Streamable HTTP & stdio MCP tool bindings
docs/
  assets/              # Articulated S-Spine brand SVG mark, light/dark banners, social preview
  architecture.md      # 8-table ANSI schema & storage protocol
  deployment-and-api.md
  onboarding.md
  regulated-finance-sarb.md
  lessons-learned.md
tests/                 # Full unit, HTTP REST, MCP, OCC, RBAC, onboarding, and account/device-login tests
legacy_v1/             # Preserved plain-file SpineOS v1 implementation & examples
```

## Running Tests

```bash
.venv/bin/pytest -v
```

To run the live PostgreSQL MVCC + RLS test matrix against an external PostgreSQL instance, set `SPINE_PG_DSN`:

```bash
SPINE_PG_DSN="postgresql://localhost/spineos_test" .venv/bin/pytest -v
```
