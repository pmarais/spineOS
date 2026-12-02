# SpineOS v2 — Deployment, API & Migration Guide

## 1. Do I Need to Deploy a Server to Use SpineOS v2?

SpineOS v2 is an **API-first engine**, and the exact same binary supports **two deployment topologies**:

1. **Shared Team / Multi-Agent Server Mode (Recommended for Teams & Remote Agents):**
   Deploy `spineos serve` to a Linux VPS, container (Fly.io, Cloud Run, Railway, ECS), or internal host behind TLS (Caddy / Nginx / Cloudflare Tunnel).
   - **Single-server deployment:** Uses built-in **SQLite WAL** (`--data-dir /var/lib/spineos`)—no external database server required.
   - **Multi-worker / HA deployment:** Set `SPINE_PG_DSN="postgresql://..."` to hot-swap onto **PostgreSQL MVCC + Row-Level Security**.
   - Humans, CI pipelines, and remote AI agents connect over HTTPS to `/v1/*` (REST) and `/mcp` (Remote Streamable HTTP MCP) using `Authorization: Bearer spn_...`.
2. **Local Single-Machine Mode (Zero Cloud Deployment Required for Local Testing/Solo Use):**
   - Run `.venv/bin/spineos --data-dir .spine_data serve --host 127.0.0.1 --port 8080` locally to test the REST and HTTP MCP endpoints on `localhost`, **or**
   - Point local MCP clients (Claude Code, Cursor, Antigravity) directly at `spineos serve --stdio` with `SPINE_TOKEN=spn_...`.
   - Whenever you are ready to move local state to a shared server, run `spineos export --out backup.spine` locally and `spineos import --in backup.spine` on the server.

---

## 2. Step-by-Step Local & Server Smoke Test

### Step 1: Initialize Tenant & Mint Tokens
```bash
# Initialize tenant 'acme' with the 10 production starter kernel rules
.venv/bin/spineos --data-dir .spine_data init --tenant acme --owner alice --with-starter-rules

# Mint an operator token and an autonomous agent token
.venv/bin/spineos --data-dir .spine_data token-mint --tenant acme --actor bob --role operator --roots "*"
.venv/bin/spineos --data-dir .spine_data token-mint --tenant acme --actor bot_1 --role agent --roots "*"
```

### Step 2: Start the API + Remote HTTP MCP Server
```bash
# SQLite WAL mode:
.venv/bin/spineos --data-dir .spine_data serve --host 127.0.0.1 --port 8080

# Or PostgreSQL RLS mode:
SPINE_PG_DSN="postgresql://spine_admin:pass@db.internal:5432/spineos" \
  .venv/bin/spineos serve --host 0.0.0.0 --port 8080
```

### Step 3: Verify REST API Endpoints with `curl`
```bash
export SPINE_TOKEN="spn_<paste_owner_token>"

# Health check (unauthenticated)
curl -s http://127.0.0.1:8080/healthz

# Tier 0 Boot: spine_orient
curl -s http://127.0.0.1:8080/v1/orient \
  -H "Authorization: Bearer $SPINE_TOKEN" | jq .

# Create a root program node
curl -s -X POST http://127.0.0.1:8080/v1/nodes \
  -H "Authorization: Bearer $SPINE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "node_id": "prog_kras",
    "title": "KRAS Lead Optimization",
    "promise": {"goal": "IC50 < 10nM", "deadline": "2027-03-31"},
    "tags": ["chemistry"],
    "initial_state": {"next_action": "Synthesize batch 1"}
  }' | jq .

# Atomic OCC commit (with optional On-Behalf-Of agent attribution)
curl -s -X POST http://127.0.0.1:8080/v1/nodes/prog_kras/commits \
  -H "Authorization: Bearer $SPINE_TOKEN" \
  -H "X-Spine-Delegated-Actor: agent:medchem_assistant" \
  -H "Content-Type: application/json" \
  -d '{
    "expected_version": 0,
    "kind": "decision",
    "summary": "Locked S-enantiomer scaffold after chiral SFC confirmation.",
    "patch": {"scaffold_chirality": "S", "next_action": "Run liver microsome stability"}
  }' | jq .

# Render deterministic SITREP
curl -s http://127.0.0.1:8080/v1/nodes/prog_kras/sitrep \
  -H "Authorization: Bearer $SPINE_TOKEN" | jq -r .markdown
```

---

## 3. Connecting MCP Clients (Remote HTTP & Local `stdio`)

### Remote Streamable HTTP MCP (`/mcp`)
Configure your MCP client (Claude Code, Antigravity, Cursor, custom MCP SDK client) to connect to `https://<your-server>/mcp`:
```json
{
  "mcpServers": {
    "spineos": {
      "type": "http",
      "url": "https://spine.example.com/mcp",
      "headers": {
        "Authorization": "Bearer spn_<your_token>",
        "X-Spine-Delegated-Actor": "agent:claude-code"
      }
    }
  }
}
```

### Local `stdio` MCP Mode
```json
{
  "mcpServers": {
    "spineos-local": {
      "command": "/abs/path/to/51_spineos/.venv/bin/spineos",
      "args": ["--data-dir", "/abs/path/to/51_spineos/.spine_data", "serve", "--stdio"],
      "env": {
        "SPINE_TOKEN": "spn_<your_token>"
      }
    }
  }
}
```

---

## 4. Complete REST & MCP Endpoint Map

| Capability | REST Endpoint | MCP Tool |
| :--- | :--- | :--- |
| **Tier 0 Boot** | `GET /v1/orient` | `spine_orient` |
| **Create Node** | `POST /v1/nodes` | `spine_create_node` |
| **Tier 1 Vertical Slice** | `GET /v1/nodes/{node_id}` | `spine_open_node` |
| **Tier 2 Micro-JIT** | `POST /v1/nodes/{node_id}/prepare-action` | `spine_prepare_action` |
| **Atomic OCC Commit** | `POST /v1/nodes/{node_id}/commits` | `spine_commit` |
| **Agent Proposal** | `POST /v1/nodes/{node_id}/proposals` | `spine_propose` |
| **Review/Promote Proposal** | `POST /v1/proposals/{proposal_id}/review` | `spine_review_proposal` |
| **Action & Stage Gates** | `POST /v1/gates` | `spine_gate` |
| **Upsert Contract** | `POST /v1/contracts` | `spine_upsert_contract` |
| **Bind Contract** | `POST /v1/contracts/{contract_id}/bind` | `spine_bind_contract` |
| **Upsert JIT Rule** | `POST /v1/rules` | `spine_upsert_rule` |
| **Deterministic SITREP** | `GET /v1/nodes/{node_id}/sitrep` | `spine_sitrep` |
| **FTS Step History Search** | `GET /v1/nodes/{node_id}/search?q=...` | `spine_search_history` |
| **Onboard External Records** | `POST /v1/onboard/records` | `spine_onboard_records` |
| **Integrity Doctor** | `GET /v1/doctor` | CLI / REST (`spineos doctor`) |

> For onboarding external systems (Jira, Linear, ClickUp, CRM, LIMS) or raw folder/dataroom dumps (`spineos onboard --from-file` / `--from-dir`), see [docs/onboarding.md](onboarding.md).

---

## 5. Migrating from v1 (`cases/` or Slice-1 `workspaces/`)

`spineos migrate-v1` auto-detects both plain-file v1 (`cases/<slug>/{PROMISE.json,LEDGER.jsonl,LOG.csv}`, `SPINE.md`, `routers/*.md`, `policies/*.md`) and Slice-1 (`workspaces/<NNNN_name>/log.jsonl`):

```bash
# Import v1 directory, verify fold parity, and run doctor() automatically
.venv/bin/spineos --data-dir .spine_data migrate-v1 \
  --v1-dir /path/to/v1_spine \
  --tenant prod \
  --owner alice

# Double-check cryptographic and state-fold health
.venv/bin/spineos --data-dir .spine_data doctor --tenant prod
```

- **Null-safe fold parity:** Matches `legacy_v1/spine.py:fold_ledger` (`null` values do not overwrite prior non-null fields).
- **Promise amendments:** Inline `"promise": {...}` events on `LEDGER.jsonl` become `promise_amend` commits folded onto `PROMISE.json`.
- **Rule migration:** `SPINE.md` seeds the 10 starter kernel rules; `routers/*.md` import as `action` rules (marking gated routers `requires_gate_staging: true`); `policies/*.md` import as `tag` rules.
- **Slice-1 drafts:** Unanswered `draft` lines in `workspaces/*/log.jsonl` automatically become `STAGED` action gates (`send_draft`).
