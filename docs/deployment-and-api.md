# SpineOS v2 — Deployment, API & Migration Guide

## 1. Deployment Topologies (Choose Your Shape)

SpineOS v2 is an **API-first engine**, and the exact same binary supports **three clean deployment topologies**—start local and move to shared HTTPS anytime with `spineos export` → `spineos import`:

1. **Topology 1 — Solo Local (Single Machine, Zero Cloud):**
   - Run `.venv/bin/spineos --data-dir .spine_data serve --host 127.0.0.1 --port 8420` (SQLite WAL), **or** point local MCP clients directly at `spineos serve --stdio`.
   - Zero external databases, zero cloud accounts, full `/app` human dashboard at `http://127.0.0.1:8420/app`.
2. **Topology 2 — Home / Office Thin Client (Multi-Device Without SSH):**
   - Run one daemon on an always-on Mac mini or home server bound to `0.0.0.0` (LAN) or your Tailscale IP (`tailscale serve` for automatic HTTPS).
   - Laptops, tablets, and fresh chats connect directly to `http://<host>.local:8420` (or `https://<host>.ts.net`) via `/mcp`, `/login`, and `/app`—zero local repo or Python required on client machines.
3. **Topology 3 — Always-On Multi-Team Server (Global HTTPS, Recommended for Teams):**
   - Deploy `spineos serve` on a Linux VPS, Fly.io, Cloud Run, Railway, or ECS behind TLS (Nginx / Caddy / Cloudflare Tunnel).
   - **Single-node teams:** Built-in **SQLite WAL** (`--data-dir /var/lib/spineos`) isolates one `.db` file per tenant and handles concurrent agents safely.
   - **Multi-worker / HA teams:** Set `SPINE_PG_DSN="postgresql://..."` to hot-swap onto **PostgreSQL MVCC + Row-Level Security**.
   - Every AI client (Claude Code, Antigravity, Cursor, Codex, ChatGPT Actions) and human (`/app` dashboard) connects to one HTTPS URL using email login (`spu_...`) or scoped workspace tokens (`spn_...`).

---

## Security and science endpoints

See [security-model.md](security-model.md) and [science-run-log.md](science-run-log.md). Additional authenticated routes:

- `POST /v1/auth/invites`, `POST /v1/auth/logout`, `POST /v1/auth/rotate`
- `GET /v1/nodes/{id}/history`, `GET /v1/nodes/{id}/runs`, `GET /v1/runs/{run_id}`
- `POST /v1/runs`, `POST /v1/blobs`, `GET /v1/blobs/{sha256}`
- `GET /v1/contracts/{id}/versions`, `POST /v1/policy`, `POST /v1/checkpoints`
- `GET /v1/export/client-package`, `GET /v1/nodes/{id}/release-check`
- MCP: `spine_history`, `spine_get_run`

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
