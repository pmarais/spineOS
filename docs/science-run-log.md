# Science run logs, raw files, and client sharing

SpineOS can act as the audit backbone for a contract wet lab: attributable records, retained history, raw-file hashes, and a client-scoped export. This is a 21 CFR Part 11-style trail and FAIR-oriented package, not a validated Part 11 system.

## Ledger coverage

- Creating a node writes a version-0 `genesis` commit that covers title, promise, initial state, tags, status, and ownership.
- `spineos doctor` folds that genesis record and reports drift if creation values, the promise, or tags are edited outside the chain.
- Deleting the latest commit and lowering the node version is detected because the commit count must equal `version + 1`.
- Owners can publish a signed checkpoint with `POST /v1/checkpoints`. `doctor` verifies checkpoint signatures.

## Reason for change

`POST /v1/policy` can set `require_change_reason`. When enabled, a commit that changes an existing state key other than `next_action` must include `reason`. The reason is stored on the commit and included in the event hash when non-empty.

## Protocol history

Every contract upsert appends a row to `contract_versions`. Read a version with:

- `GET /v1/contracts/{contract_id}/versions`
- `GET /v1/contracts/{contract_id}/versions/{version}`

## Run records

`POST /v1/runs` validates a structured run log and stores it append-only. Required content includes:

- `run_id`, `node_id`, `protocol.id`, `protocol.version`
- at least one operator
- controls (`positive`, `negative`, `blank`, or `vehicle`)
- `outcome`: `positive | negative | failed | invalid | inconclusive`
- `outcome_reason` when the outcome is `failed` or `invalid`
- optional samples, reagent lots, instruments and settings, conditions, raw-file SHA-256 values, results, QC metrics such as CV, and deviations

The record SHA-256 is committed to the node ledger. Corrections create a new `run_id` with `supersedes_run_id` and `correction_reason`. The original record stays.

Failed and negative runs are first-class records. A node whose state contains `planned_run_ids` cannot pass a `release` gate until every planned run id has a record, including failed ones. Check readiness with `GET /v1/nodes/{node_id}/release-check`.

## Raw files

`POST /v1/blobs` stores bytes under their SHA-256. The object is write-once: uploading the same bytes returns the existing digest and never overwrites the file. Run records must reference blobs that already exist.

## History and client packages

- `GET /v1/nodes/{node_id}/history` and MCP `spine_history` return the full commit chain and run summaries. The read is written to the access log.
- `GET /v1/runs/{run_id}` and MCP `spine_get_run` return one run record and are access-logged.
- `GET /v1/export/client-package?root=<node_id>` returns a zip with `run_log.json`, raw files, `results.json`, `qc_summary.json`, and `manifest.json`. The package is limited to nodes the caller can open.

Share a client as `auditor` with `allowed_roots` set to that client's project. Auditors can read history, runs, and the package, and cannot write.
