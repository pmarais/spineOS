# SpineOS v2 — Architecture Reference

SpineOS v2 is a stateless Python state engine (`SpineEngine`) backed by a 7-method dialect-free `StorageBackend` protocol. Zero LLM calls and zero embeddings exist inside the engine. Append-only tables (`commits`, `contract_versions`, `run_records`, `raw_blobs`, `access_log`, `checkpoints`) are protected by SQLite and PostgreSQL triggers that reject `UPDATE` and `DELETE`.

---

## 1. System Topology

```mermaid
flowchart LR
    Clients["Humans / CLI / AI Agents"] -->|"Bearer Token + Optional X-Spine-Delegated-Actor"| Surface["FastAPI REST (/v1/*) & Streamable HTTP MCP (/mcp)"]
    Surface --> Auth["Authenticator (SHA-256 Token + Subtree RBAC)"]
    Auth --> Engine["Stateless SpineEngine (JIT, OCC, Contracts, Gates, SITREP, Doctor)"]
    Engine --> Storage["StorageBackend Protocol (7 Dialect-Free Methods)"]
    Storage --> SQLite["SQLiteBackend (WAL, 1 .db / tenant, FTS5)"]
    Storage --> Postgres["PostgresBackend (MVCC, Shared Schema + RLS, GIN tsvector)"]
    Storage <--> Portable[".spine Deterministic JSONL Archive"]
```

---

## 2. Portable 8-Table ANSI SQL Schema

Every table leads with `tenant_id` (except `commits`, where `commit_id` is PK and `(tenant_id, node_id, node_version)` is `UNIQUE`). All timestamps are UTC `YYYY-MM-DDTHH:MM:SSZ` strings, and all JSON columns store canonical sorted-key compact JSON (`separators=(",", ":")`) so SHA-256 digests match byte-for-byte across SQLite and PostgreSQL.

1. **`principals`** — `(tenant_id, actor_id)` PK, `role` (`owner` | `operator` | `agent` | `auditor`), `token_sha256` UNIQUE, `allowed_roots_json`, `ed25519_pubkey` NULLABLE, `created_at`.
2. **`nodes`** — `(tenant_id, node_id)` PK, `parent_id` FK -> `nodes`, `title`, `owner_id`, `tags_json`, `promise_json`, `state_json`, `status` (`open` | `blocked` | `done` | `cancelled`), `exploratory` (`0`/`1`), `version`, `created_at`, `updated_at`.
3. **`commits`** — `commit_id` PK, `(tenant_id, node_id, node_version)` UNIQUE, `actor_id`, `author_id`, `kind` (`step` | `decision` | `dead_end` | `promise_amend` | `reconcile_contract` | `gate_receipt`), `summary` (`<=280` chars for `decision`/`dead_end`), `patch_json`, `prev_hash`, `event_hash`, `created_at`.
   - `event_hash = sha256(canonical_json({actor_id, author_id, created_at, kind, node_id, node_version, patch_json, prev_hash, summary, tenant_id}))`.
4. **`contracts`** — `(tenant_id, contract_id)` PK, `version`, `title`, `spec_json`, `spec_hash`, `updated_by`, `updated_at`.
5. **`contract_bindings`** — `(tenant_id, node_id, contract_id)` PK, `acked_version`. When `acked_version < contracts.version`, the node and its descendants are flagged `STALE_CONTRACT`.
6. **`gates`** — `(tenant_id, gate_id)` PK, `node_id`, `unlocks_node_id` NULLABLE, `gate_kind` (`action` | `stage`), `action_verb`, `criteria_or_payload_json`, `nonce`, `payload_hash`, `status` (`STAGED` | `APPROVED` | `EXECUTED` | `PASSED` | `REJECTED`), `auto_pass_on_source_done`, `staged_by`, `approved_by`, `approval_sig`, `created_at`, `resolved_at`.
7. **`rules`** — `(tenant_id, rule_id)` PK, `tier` (`kernel` | `tag` | `action`), `match_target`, `statement`, `incident_ref`, `precondition_json`, `active`, `created_by`, `created_at`.
8. **`proposals`** — `(tenant_id, proposal_id)` PK, `node_id`, `base_version`, `proposer_id`, `kind`, `summary`, `patch_json`, `status` (`PENDING` | `PROMOTED` | `REJECTED`), `reviewed_by`, `promoted_version`, `created_at`.

---

## 3. The 7-Method `StorageBackend` Contract

Defined in `spineos/storage/base.py`:
1. `init_tenant(tenant_id)`
2. `resolve_token(token_sha256)`
3. `transaction(tenant_id)`
4. `get_one(tenant_id, table, pk)`
5. `query(tenant_id, table, filters, order_by, limit)`
6. `put(tenant_id, table, row, *, expected_version=None)`
7. `search_steps(tenant_id, node_ids, query, limit=10)`

No SQL exists anywhere outside `spineos/storage/`.
