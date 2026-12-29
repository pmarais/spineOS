# SpineOS security model

This document describes the controls added for shared wet-lab and client-data use. It is an engineering description, not a formal certification.

## Registration and workspace ownership

- `POST /v1/auth/register` cannot join an existing `workspace_id` as owner. If that workspace already has members, registration is rejected with `WORKSPACE_EXISTS`.
- Self-registration is controlled by `SPINE_REGISTRATION`:
  - `invite` (default): the first account may bootstrap the server. Every later account needs a single-use invite from `POST /v1/auth/invites`.
  - `open`: anyone may register (development only).
  - `closed`: registration is refused.
- Invites can be bound to one email and expire after 7 days.

## Sessions and tokens

- Email sessions (`spu_...`) expire after 12 hours.
- Workspace tokens (`spn_...`) expire after 90 days by default (`SPINE_TOKEN_TTL_SECONDS`).
- `POST /v1/auth/logout` revokes the current session.
- `POST /v1/auth/rotate` revokes the current session and issues a replacement.
- Expired or revoked tokens are rejected.

## Device login

The browser device flow no longer stores the approved bearer token in plaintext. The accounts database keeps only a SHA-256 hash until the client polls. Polling mints a fresh session token and revokes the handoff token.

## Files and diagnostics

- SQLite tenant databases, `_accounts.db`, WAL files, and the data directory are created with owner-only permissions (`0600` / `0700`).
- `GET /v1/doctor` is limited to the caller's `allowed_roots`. A subtree-scoped client does not see other nodes' identifiers in the report.

## Approvals

A workspace owner can set `require_signed_approvals` through `POST /v1/policy`. When that policy is on, gate approval requires a registered Ed25519 key and a valid signature over `gate_id:payload_hash`. Session-only approval is refused.
