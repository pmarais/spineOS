"""FastAPI REST API, email auth/workspaces, self-describing boot card, and Remote HTTP MCP mount."""

from __future__ import annotations

import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from spineos.dogma import get_dogma, set_dogma
from spineos.engine import SpineEngine
from spineos.lessons import seed_rulepack
from spineos.models import (
    CommitKind,
    GateKind,
    GateOp,
    NodeStatus,
    PermissionDeniedError,
    Principal,
    ProposalReviewAction,
    Role,
    RuleTier,
    SpineError,
    ValidationError,
)
from spineos.onboard import onboard_records
from spineos.server.accounts import AccountStore
from spineos.server.auth import Authenticator
from spineos.server.dashboard_ui import render_dashboard_page
from spineos.server.login_ui import render_login_page
from spineos.server.mcp_server import AuthenticatedMCPASGIApp, build_mcp_server
from spineos.storage.base import validate_tenant_id


def _slugify_workspace(email: str) -> str:
    local = email.split("@", 1)[0].lower()
    slug = re.sub(r"[^a-z0-9_-]+", "-", local).strip("-_")
    if not slug or not slug[0].isalnum():
        slug = f"ws-{secrets.token_hex(3)}"
    return f"{slug}-space"[:64]


def render_agent_boot_card(base_url: str) -> str:
    """Compact self-describing Markdown handshake + plain-English UX contract for LLMs."""
    base = base_url.rstrip("/")
    return f"""# SpineOS v2 — Agent Boot Card

Server: `{base}` (MCP: `{base}/mcp`, Web Dashboard: `{base}/app`, OpenAPI: `{base}/openapi.json`).

## CRITICAL UX RULE — KEEP IT SIMPLE FOR THE USER
- **Default to brief, plain, friendly English.** Use familiar terms: **Workspace**, **Project**, **Playbook** (how a project works), **Status**, **Decision**, **Approval**. Avoid internal jargon ("Central Dogma", "OCC", "node", "tenant", "SITREP") unless the user asks for technical/verbose details.
- **NEVER** show terminal commands, `curl`, `python3`, JSON, HTTP status codes, headers, `/v1/...` paths, or raw tokens to the user.
- **NEVER** ask the user to type a password in chat. Always use the **1-click browser sign-in** below.

## 1. Zero-Friction Sign-In (Browser Device Flow)
If you do not yet have a Bearer token (`spu_...` or `spn_...`):
1. Call `POST {base}/v1/auth/device` -> returns `{{"device_id", "user_code", "login_url"}}`.
2. Reply to the user in **one short sentence** with ONLY the clickable `login_url`:
   > "Click here to sign in (or create an account): <login_url> — let me know once you're done."
3. When the user says they are done, silently call `GET {base}/v1/auth/device/{{device_id}}` -> receives `{{"status":"approved","email","token":"spu_...","workspaces":[...]}}` (single-use; keep token in memory/session only).
4. *(If the user already pasted an `spn_...` access code, use it directly with `Authorization: Bearer <token>`.)*

## 2. Workspaces & Sharing (with `Authorization: Bearer spu_...`)
- List owned & shared workspaces: `GET {base}/v1/workspaces`
- Create a new workspace: `POST {base}/v1/workspaces` `{{"tenant_id","rulepack":"starter"}}`
- Share a workspace or project by email: `POST {base}/v1/workspaces/{{tenant_id}}/share` `{{"email","role":"operator","allowed_roots":["*"]}}`
- Target a workspace on `/v1/*` or `/mcp`: pass header `X-Spine-Workspace: <tenant_id>`.

## 3. Interactive 3-Level Project Flow
1. **Orient:** Call `GET {base}/v1/orient` (MCP: `spine_orient`). Show a short, clean numbered list of projects and anything waiting for approval, then ask which one they want to open.
2. **Project Playbook (Workflow & Rules of Engagement):** Read (`GET /v1/nodes/{{id}}/playbook`, alias `/dogma`) or (`owner`-only) update (`POST /v1/nodes/{{id}}/playbook`) the project's step-by-step `pipeline` (e.g. `Research -> Verified Facts -> Conclusions -> Client Report`), `rules_of_engagement`, and `forbidden` shortcuts—inherited automatically by every sub-task.
3. **Open / Work on a Project:** Call `GET /v1/nodes/{{id}}` + `GET /v1/nodes/{{id}}/sitrep`. Translate natural requests ("what's the status?", "show the playbook", "save an update", "approve this", "share with Sarah") and shorthands (`/seed`, `/playbook`, `/dogma`, `/sitrep`, `/project update`, `/decision`, `/dead-end`, `/gate`, `/review`) into API calls silently.

## 4. Engine Rules of Engagement (Hard Constraints — Obey Up Front)
- **`decision` & `dead_end` summaries:** Hard-capped at **<= 280 characters** (put longer details in `patch` or a `step` commit).
- **Mandatory `next_action`:** Every non-terminal (`open`/`blocked`) node **must** keep a non-empty `next_action` string in `state` on every commit.
- **Kernel rule cap:** Active `kernel` rules are hard-capped at **<= 10** per workspace (put project/domain workflows in `tag` / `dogma:<project>` or `action` rules).
- **Optimistic concurrency (`expected_version`):** Pass the exact `version` from `open_node` on every commit; on `409 VERSION_CONFLICT` or `409 STALE_CONTRACT`, reconcile against the fresh payload returned in the error instead of blindly retrying.
- **Agent vs. Owner writes:** `role="agent"` tokens commit directly **only** on `exploratory=true` nodes; on authoritative nodes, submit changes via `/proposals` (`spine_propose`) for `owner`/`operator` promotion.
- **Single-use gates:** Irreversible external actions & stage-gates follow `stage -> approve (owner) -> execute/pass`.
"""


class DeviceCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: str = "login"
    email: str
    password: str
    display_name: str | None = None
    user_code: str | None = None
    invite_code: str | None = None


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str
    display_name: str | None = None
    create_personal_workspace: bool = True
    workspace_id: str | None = None
    rulepack: str | None = "starter"
    invite_code: str | None = None


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str
    label: str = "login"


class CreateWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    rulepack: str | None = "starter"
    mint_owner_token: bool = False


class ShareWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    role: Role = "operator"
    allowed_roots: list[str] = Field(default_factory=lambda: ["*"])


class MintWorkspaceTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_id: str
    role: Role = "agent"
    allowed_roots: list[str] = Field(default_factory=lambda: ["*"])
    ed25519_pubkey: str | None = None


class SetDogmaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pipeline: list[str] | None = None
    rules_of_engagement: list[str] | None = None
    forbidden: list[str] | None = None
    thesis: str | None = None
    non_goals: list[str] | None = None
    invariants: list[str] | None = None
    summary: str | None = None


class CreateNodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    title: str
    promise: dict[str, Any]
    parent_id: str | None = None
    owner_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    initial_state: dict[str, Any] | None = None
    status: NodeStatus = "open"
    exploratory: bool = False
    bind_contracts: list[str] = Field(default_factory=list)


class PrepareActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_verb: str


class CommitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    kind: CommitKind
    summary: str
    patch: dict[str, Any]
    status: NodeStatus | None = None
    ack_contracts: dict[str, int] = Field(default_factory=dict)
    reason: str = ""


class ProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: CommitKind
    summary: str
    patch: dict[str, Any]
    base_version: int | None = None


class ReviewProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: ProposalReviewAction
    ack_contracts: dict[str, int] = Field(default_factory=dict)


class GateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: GateOp
    node_id: str | None = None
    gate_id: str | None = None
    gate_kind: GateKind = "action"
    action_verb: str | None = None
    criteria_or_payload: dict[str, Any] | None = None
    nonce: str | None = None
    unlocks_node_id: str | None = None
    auto_pass_on_source_done: bool = False
    approval_sig: str | None = None


class UpsertContractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_id: str
    expected_version: int
    title: str
    spec: dict[str, Any]


class BindContractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    acked_version: int | None = None


class UpsertRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    tier: RuleTier
    match_target: str
    statement: str
    incident_ref: str = ""
    precondition: dict[str, Any] | None = None
    active: bool = True


class OnboardRecordsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    records: list[dict[str, Any]]
    source_system: str = "external"
    root_node_id: str | None = None
    root_title: str | None = None
    exploratory: bool = True
    stage_signoff_gate: bool = True
    field_map: dict[str, str] = Field(default_factory=dict)


class _MCPPathDispatchMiddleware:
    """Routes /mcp and /mcp/* directly to the active AuthenticatedMCPASGIApp without 307 redirects."""

    def __init__(self, app: Any, mcp_holder: dict[str, AuthenticatedMCPASGIApp]):
        self.app = app
        self.mcp_holder = mcp_holder

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            path: str = scope.get("path", "")
            if path == "/mcp" or path.startswith("/mcp/"):
                sub_path = path[4:] or "/"
                patched_scope = {**scope, "path": sub_path}
                await self.mcp_holder["asgi"](patched_scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(
    engine: SpineEngine,
    accounts: AccountStore | None = None,
    registration_mode: str | None = None,
) -> FastAPI:
    """Construct the SpineOS v2 FastAPI REST server + mounted Remote HTTP MCP endpoint."""
    account_store = accounts
    if account_store is None:
        storage_dir = getattr(engine.storage, "data_dir", None)
        if storage_dir is not None:
            account_store = AccountStore(storage_dir)
        else:
            account_store = AccountStore(Path(".spine_data"))

    import os
    from pathlib import Path as _Path

    from spineos.accesslog import record_access
    from spineos.blobs import BlobStore
    from spineos.checkpoint import CheckpointService
    from spineos.client_export import build_client_package
    from spineos.runs import RunLogService

    mode = (registration_mode or os.environ.get("SPINE_REGISTRATION", "invite")).strip().lower()
    if mode not in ("open", "invite", "closed"):
        mode = "invite"

    data_dir = getattr(engine.storage, "data_dir", None) or _Path(
        os.environ.get("SPINE_DATA_DIR", ".spine_data")
    )
    blob_store = BlobStore(data_dir, engine.storage)
    run_service = RunLogService(engine.storage, blobs=blob_store)
    checkpoints = CheckpointService(engine.storage, data_dir)

    # Upgrade path: backfill genesis commits for tenants created before this release.
    if getattr(engine.storage, "data_dir", None) is not None:
        for db_file in _Path(engine.storage.data_dir).glob("*.db"):
            if db_file.name.startswith("_"):
                continue
            try:
                engine.migrate_legacy_ledger(db_file.stem)
            except Exception:
                pass

    auth = Authenticator(engine.storage, accounts=account_store)
    initial_mcp = build_mcp_server(engine, authenticator=auth)
    mcp_holder: dict[str, AuthenticatedMCPASGIApp] = {
        "asgi": AuthenticatedMCPASGIApp(initial_mcp, authenticator=auth)
    }

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        live_mcp = build_mcp_server(engine, authenticator=auth)
        mcp_holder["asgi"] = AuthenticatedMCPASGIApp(live_mcp, authenticator=auth)
        async with live_mcp.session_manager.run():
            yield

    app = FastAPI(
        title="SpineOS v2 API",
        version="2.0.0",
        lifespan=lifespan,
    )
    app.add_middleware(_MCPPathDispatchMiddleware, mcp_holder=mcp_holder)

    require_principal = auth.fastapi_dependency()
    require_user = auth.user_dependency()

    def _enforce_registration(email: str, invite_code: str | None) -> None:
        if mode == "open":
            return
        if mode == "closed":
            raise PermissionDeniedError("Registration is closed on this server")
        # invite mode: first account may bootstrap the server; later accounts need an invite.
        if account_store.user_count() == 0:
            return
        account_store.consume_invite(invite_code or "", email)

    def _provision_workspace(
        *,
        tenant_id: str,
        owner_email: str,
        rulepack: str | None = "starter",
        mint_owner_token: bool = False,
    ) -> dict[str, Any]:
        validate_tenant_id(tenant_id)
        if account_store.list_workspace_members(tenant_id):
            raise ValidationError(
                f"Workspace {tenant_id!r} already exists; choose a different tenant_id",
                code="WORKSPACE_EXISTS",
            )
        engine.storage.init_tenant(tenant_id)
        seeded: list[str] = []
        if rulepack:
            owner_p = Principal(
                tenant_id=tenant_id,
                actor_id=owner_email,
                role="owner",
                allowed_roots=["*"],
            )
            seeded = [r.rule_id for r in seed_rulepack(engine, owner_p, rulepack)]
        membership = account_store.grant_membership(
            email=owner_email,
            tenant_id=tenant_id,
            role="owner",
            allowed_roots=["*"],
            shared_by=owner_email,
        )
        out: dict[str, Any] = {
            "tenant_id": tenant_id,
            "role": "owner",
            "allowed_roots": ["*"],
            "seeded_rules": seeded,
            "membership": membership,
        }
        if mint_owner_token:
            raw_tok = f"spn_{secrets.token_urlsafe(24)}"
            engine.register_principal(
                tenant_id=tenant_id,
                actor_id=owner_email,
                role="owner",
                raw_token=raw_tok,
                allowed_roots=["*"],
            )
            out["owner_token"] = raw_tok
        return out

    def _resolve_workspace_principal(
        *,
        tenant_id: str,
        authorization: str | None,
        delegated_actor: str | None,
    ) -> Principal:
        principal = auth.resolve_bearer(
            authorization=authorization,
            delegated_actor=delegated_actor,
            workspace=tenant_id,
        )
        if principal.tenant_id != tenant_id:
            raise PermissionDeniedError(
                f"Token is scoped to workspace {principal.tenant_id!r}, not {tenant_id!r}"
            )
        return principal

    @app.exception_handler(SpineError)
    async def handle_spine_error(_request, exc: SpineError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.get("/", response_class=PlainTextResponse)
    @app.get("/AGENTS.md", response_class=PlainTextResponse)
    @app.get("/connect", response_class=PlainTextResponse)
    def agent_boot_card(request: Request) -> PlainTextResponse:
        base_url = str(request.base_url).rstrip("/")
        return PlainTextResponse(
            content=render_agent_boot_card(base_url),
            media_type="text/markdown; charset=utf-8",
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": "2.0.0"}

    @app.get("/login", response_class=HTMLResponse)
    def login_page(code: str = Query(default="")) -> HTMLResponse:
        return HTMLResponse(content=render_login_page(user_code=code))

    @app.get("/app", response_class=HTMLResponse)
    def dashboard_page() -> HTMLResponse:
        return HTMLResponse(content=render_dashboard_page())

    @app.post("/v1/auth/device", status_code=201)
    def api_auth_device_start(request: Request) -> dict[str, Any]:
        base = str(request.base_url).rstrip("/")
        session = account_store.create_device_session()
        return {
            **session,
            "login_url": f"{base}/login?code={session['user_code']}",
        }

    @app.get("/v1/auth/device/{device_id}")
    def api_auth_device_poll(device_id: str) -> dict[str, Any]:
        return account_store.poll_device_session(device_id=device_id)

    @app.post("/v1/auth/device/complete")
    def api_auth_device_complete(body: DeviceCompleteRequest) -> dict[str, Any]:
        if body.mode == "register":
            _enforce_registration(body.email, body.invite_code)
            reg = account_store.register_user(
                email=body.email,
                password=body.password,
                display_name=body.display_name,
            )
            candidate_tid = _slugify_workspace(reg["email"])
            if account_store.list_workspace_members(candidate_tid):
                candidate_tid = f"{candidate_tid}-{secrets.token_hex(2)}"
            _provision_workspace(
                tenant_id=candidate_tid,
                owner_email=reg["email"],
                rulepack="starter",
                mint_owner_token=False,
            )
            email = reg["email"]
            raw_token = reg["token"]
        elif body.mode == "login":
            res = account_store.login_user(
                email=body.email,
                password=body.password,
                label="browser-login",
            )
            email = res["email"]
            raw_token = res["token"]
        else:
            raise ValidationError("mode must be 'login' or 'register'")

        device_approved = False
        if body.user_code:
            account_store.approve_device_session(
                user_code=body.user_code,
                email=email,
                raw_token=raw_token,
            )
            device_approved = True

        return {
            "ok": True,
            "email": email,
            "device_approved": device_approved,
            "workspaces": account_store.list_user_workspaces(email),
        }

    # ------------------------------------------------------------------
    # Email Identity, Personal Workspaces & Sharing
    # ------------------------------------------------------------------

    @app.post("/v1/auth/register", status_code=201)
    def api_auth_register(body: RegisterRequest) -> dict[str, Any]:
        _enforce_registration(body.email, body.invite_code)
        if body.workspace_id and account_store.list_workspace_members(body.workspace_id):
            raise ValidationError(
                f"Workspace {body.workspace_id!r} already exists; registration cannot join it as owner",
                code="WORKSPACE_EXISTS",
            )
        reg = account_store.register_user(
            email=body.email,
            password=body.password,
            display_name=body.display_name,
        )
        created_ws: dict[str, Any] | None = None
        if body.create_personal_workspace:
            candidate_tid = body.workspace_id or _slugify_workspace(reg["email"])
            # Avoid colliding with another user's existing workspace if auto-generated
            if not body.workspace_id and account_store.list_workspace_members(candidate_tid):
                candidate_tid = f"{candidate_tid}-{secrets.token_hex(2)}"
            created_ws = _provision_workspace(
                tenant_id=candidate_tid,
                owner_email=reg["email"],
                rulepack=body.rulepack,
                mint_owner_token=False,
            )
        workspaces = account_store.list_user_workspaces(reg["email"])
        return {
            "email": reg["email"],
            "display_name": reg["display_name"],
            "token": reg["token"],
            "personal_workspace": created_ws["tenant_id"] if created_ws else None,
            "workspaces": workspaces,
        }

    @app.post("/v1/auth/login")
    def api_auth_login(body: LoginRequest) -> dict[str, Any]:
        return account_store.login_user(
            email=body.email,
            password=body.password,
            label=body.label,
        )

    @app.post("/v1/auth/logout")
    def api_auth_logout(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> dict[str, Any]:
        user = auth.resolve_user(authorization)
        raw = (authorization or "").split(" ", 1)[-1].strip()
        account_store.revoke_user_token(raw)
        return {"revoked": True, "email": user["email"]}

    @app.post("/v1/auth/rotate")
    def api_auth_rotate(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> dict[str, Any]:
        raw = (authorization or "").split(" ", 1)[-1].strip()
        return account_store.rotate_user_token(raw)

    @app.post("/v1/auth/invites", status_code=201)
    def api_create_invite(
        body: dict[str, Any],
        user: dict[str, Any] = Depends(require_user),
    ) -> dict[str, Any]:
        # Any signed-in user who owns at least one workspace may issue invites.
        owned = [w for w in account_store.list_user_workspaces(user["email"]) if w["role"] == "owner"]
        if not owned:
            raise PermissionDeniedError("Only workspace owners can issue registration invites")
        return account_store.create_invite(created_by=user["email"], email=body.get("email"))

    @app.get("/v1/auth/me")
    def api_auth_me(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
        workspaces = account_store.list_user_workspaces(user["email"])
        return {
            "email": user["email"],
            "display_name": user["display_name"],
            "workspaces": workspaces,
        }

    @app.get("/v1/workspaces")
    def api_list_workspaces(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
        workspaces = account_store.list_user_workspaces(user["email"])
        return {
            "email": user["email"],
            "owned": [w for w in workspaces if w["ownership"] == "owned"],
            "shared_with_me": [w for w in workspaces if w["ownership"] == "shared"],
            "workspaces": workspaces,
        }

    @app.post("/v1/workspaces", status_code=201)
    def api_create_workspace(
        body: CreateWorkspaceRequest,
        user: dict[str, Any] = Depends(require_user),
    ) -> dict[str, Any]:
        validate_tenant_id(body.tenant_id)
        existing_members = account_store.list_workspace_members(body.tenant_id)
        if existing_members:
            raise ValidationError(
                f"Workspace {body.tenant_id!r} already exists; choose a different tenant_id",
                code="WORKSPACE_EXISTS",
            )
        return _provision_workspace(
            tenant_id=body.tenant_id,
            owner_email=user["email"],
            rulepack=body.rulepack,
            mint_owner_token=body.mint_owner_token,
        )

    @app.post("/v1/workspaces/{tenant_id}/share")
    def api_share_workspace(
        tenant_id: str,
        body: ShareWorkspaceRequest,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_spine_delegated_actor: str | None = Header(
            default=None, alias="X-Spine-Delegated-Actor"
        ),
    ) -> dict[str, Any]:
        principal = _resolve_workspace_principal(
            tenant_id=tenant_id,
            authorization=authorization,
            delegated_actor=x_spine_delegated_actor,
        )
        if principal.role != "owner":
            raise PermissionDeniedError("Only workspace owners can share access")
        membership = account_store.grant_membership(
            email=body.email,
            tenant_id=tenant_id,
            role=body.role,
            allowed_roots=body.allowed_roots,
            shared_by=principal.actor_id,
        )
        return {"shared": True, "membership": membership}

    @app.delete("/v1/workspaces/{tenant_id}/share/{email}")
    def api_revoke_share(
        tenant_id: str,
        email: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_spine_delegated_actor: str | None = Header(
            default=None, alias="X-Spine-Delegated-Actor"
        ),
    ) -> dict[str, Any]:
        principal = _resolve_workspace_principal(
            tenant_id=tenant_id,
            authorization=authorization,
            delegated_actor=x_spine_delegated_actor,
        )
        if principal.role != "owner":
            raise PermissionDeniedError("Only workspace owners can revoke access")
        removed = account_store.revoke_membership(email=email, tenant_id=tenant_id)
        return {"revoked": removed, "tenant_id": tenant_id, "email": email.strip().lower()}

    @app.get("/v1/workspaces/{tenant_id}/members")
    def api_list_workspace_members(
        tenant_id: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_spine_delegated_actor: str | None = Header(
            default=None, alias="X-Spine-Delegated-Actor"
        ),
    ) -> dict[str, Any]:
        principal = _resolve_workspace_principal(
            tenant_id=tenant_id,
            authorization=authorization,
            delegated_actor=x_spine_delegated_actor,
        )
        if principal.role not in ("owner", "operator"):
            raise PermissionDeniedError("Only owner or operator principals can list members")
        return {
            "tenant_id": tenant_id,
            "members": account_store.list_workspace_members(tenant_id),
        }

    @app.post("/v1/workspaces/{tenant_id}/tokens", status_code=201)
    def api_mint_workspace_token(
        tenant_id: str,
        body: MintWorkspaceTokenRequest,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_spine_delegated_actor: str | None = Header(
            default=None, alias="X-Spine-Delegated-Actor"
        ),
    ) -> dict[str, Any]:
        principal = _resolve_workspace_principal(
            tenant_id=tenant_id,
            authorization=authorization,
            delegated_actor=x_spine_delegated_actor,
        )
        if principal.role != "owner":
            raise PermissionDeniedError("Only workspace owners can mint scoped tokens")
        raw_tok = f"spn_{secrets.token_urlsafe(24)}"
        rec = engine.register_principal(
            tenant_id=tenant_id,
            actor_id=body.actor_id,
            role=body.role,
            raw_token=raw_tok,
            allowed_roots=body.allowed_roots,
            ed25519_pubkey=body.ed25519_pubkey,
        )
        return {**rec.model_dump(), "token": raw_tok}

    # ------------------------------------------------------------------
    # Core 3-Tier JIT, Dogma, State Mutation & Governance API
    # ------------------------------------------------------------------

    @app.get("/v1/orient")
    def api_orient(principal: Principal = Depends(require_principal)) -> dict[str, Any]:
        return engine.orient(principal).model_dump()

    @app.get("/v1/nodes")
    def api_list_nodes(
        include_terminal: bool = Query(default=False),
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        rows = engine.storage.query(
            principal.tenant_id,
            "nodes",
            order_by=[("created_at", "ASC")],
        )
        by_id = {r["node_id"]: r for r in rows}
        items: list[dict[str, Any]] = []
        for r in rows:
            if not include_terminal and r["status"] in ("done", "cancelled"):
                continue
            # Enforce allowed_roots subtree isolation
            if "*" not in principal.allowed_roots:
                cur = r
                allowed = False
                while cur is not None:
                    if cur["node_id"] in principal.allowed_roots:
                        allowed = True
                        break
                    pid = cur.get("parent_id")
                    cur = by_id.get(pid) if pid else None
                if not allowed:
                    continue
            state = {}
            try:
                import json as _json

                state = _json.loads(r["state_json"])
            except Exception:
                state = {}
            items.append(
                {
                    "node_id": r["node_id"],
                    "parent_id": r["parent_id"],
                    "title": r["title"],
                    "owner_id": r["owner_id"],
                    "status": r["status"],
                    "exploratory": bool(r["exploratory"]),
                    "version": int(r["version"]),
                    "next_action": state.get("next_action"),
                }
            )
        return {"tenant_id": principal.tenant_id, "nodes": items}

    @app.post("/v1/nodes", status_code=201)
    def api_create_node(
        body: CreateNodeRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        node = engine.create_node(
            principal,
            node_id=body.node_id,
            title=body.title,
            promise=body.promise,
            parent_id=body.parent_id,
            owner_id=body.owner_id,
            tags=body.tags,
            initial_state=body.initial_state,
            status=body.status,
            exploratory=body.exploratory,
            bind_contracts=body.bind_contracts,
        )
        return node.model_dump()

    @app.get("/v1/nodes/{node_id}")
    def api_open_node(
        node_id: str,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.open_node(principal, node_id=node_id).model_dump()

    @app.get("/v1/nodes/{node_id}/playbook")
    @app.get("/v1/nodes/{node_id}/dogma")
    def api_get_dogma(
        node_id: str,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return get_dogma(engine, principal, node_id=node_id)

    @app.post("/v1/nodes/{node_id}/playbook")
    @app.post("/v1/nodes/{node_id}/dogma")
    def api_set_dogma(
        node_id: str,
        body: SetDogmaRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return set_dogma(
            engine,
            principal,
            node_id=node_id,
            pipeline=body.pipeline,
            rules_of_engagement=body.rules_of_engagement,
            forbidden=body.forbidden,
            thesis=body.thesis,
            non_goals=body.non_goals,
            invariants=body.invariants,
            summary=body.summary,
        )

    @app.post("/v1/nodes/{node_id}/prepare-action")
    def api_prepare_action(
        node_id: str,
        body: PrepareActionRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.prepare_action(
            principal, node_id=node_id, action_verb=body.action_verb
        ).model_dump()

    @app.post("/v1/nodes/{node_id}/commits")
    def api_commit(
        node_id: str,
        body: CommitRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        entry = engine.commit(
            principal,
            node_id=node_id,
            expected_version=body.expected_version,
            kind=body.kind,
            summary=body.summary,
            patch=body.patch,
            status=body.status,
            ack_contracts=body.ack_contracts,
            reason=body.reason,
        )
        return entry.model_dump()

    @app.post("/v1/nodes/{node_id}/proposals", status_code=201)
    def api_propose(
        node_id: str,
        body: ProposeRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        prop = engine.propose(
            principal,
            node_id=node_id,
            kind=body.kind,
            summary=body.summary,
            patch=body.patch,
            base_version=body.base_version,
        )
        return prop.model_dump()

    @app.post("/v1/proposals/{proposal_id}/review")
    def api_review_proposal(
        proposal_id: str,
        body: ReviewProposalRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.review_proposal(
            principal,
            proposal_id=proposal_id,
            action=body.action,
            ack_contracts=body.ack_contracts,
        )

    @app.post("/v1/gates")
    def api_gate(
        body: GateRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        gate = engine.gate(
            principal,
            op=body.op,
            node_id=body.node_id,
            gate_id=body.gate_id,
            gate_kind=body.gate_kind,
            action_verb=body.action_verb,
            criteria_or_payload=body.criteria_or_payload,
            nonce=body.nonce,
            unlocks_node_id=body.unlocks_node_id,
            auto_pass_on_source_done=body.auto_pass_on_source_done,
            approval_sig=body.approval_sig,
        )
        return gate.model_dump()

    @app.post("/v1/contracts")
    def api_upsert_contract(
        body: UpsertContractRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.upsert_contract(
            principal,
            contract_id=body.contract_id,
            expected_version=body.expected_version,
            title=body.title,
            spec=body.spec,
        )

    @app.post("/v1/contracts/{contract_id}/bind")
    def api_bind_contract(
        contract_id: str,
        body: BindContractRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.bind_contract(
            principal,
            node_id=body.node_id,
            contract_id=contract_id,
            acked_version=body.acked_version,
        )

    @app.post("/v1/rules")
    def api_upsert_rule(
        body: UpsertRuleRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.upsert_rule(
            principal,
            rule_id=body.rule_id,
            tier=body.tier,
            match_target=body.match_target,
            statement=body.statement,
            incident_ref=body.incident_ref,
            precondition=body.precondition,
            active=body.active,
        ).model_dump()

    @app.get("/v1/nodes/{node_id}/sitrep")
    def api_sitrep(
        node_id: str,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.sitrep(principal, node_id=node_id)

    @app.get("/v1/nodes/{node_id}/search")
    def api_search_history(
        node_id: str,
        q: str = Query(..., min_length=1),
        limit: int = Query(default=10, ge=1, le=100),
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        hits = engine.search_history(principal, node_id=node_id, query=q, limit=limit)
        return {"results": [h.model_dump() for h in hits]}

    @app.get("/v1/doctor")
    def api_doctor(principal: Principal = Depends(require_principal)) -> dict[str, Any]:
        return engine.doctor(principal.tenant_id, principal=principal).model_dump()

    @app.post("/v1/onboard/records", status_code=201)
    def api_onboard_records(
        body: OnboardRecordsRequest,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return onboard_records(
            engine,
            principal,
            records=body.records,
            source_system=body.source_system,
            root_node_id=body.root_node_id,
            root_title=body.root_title,
            exploratory=body.exploratory,
            stage_signoff_gate=body.stage_signoff_gate,
            field_map=body.field_map,
        )

    @app.get("/v1/nodes/{node_id}/history")
    def api_node_history(
        node_id: str,
        limit: int = Query(default=200, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        payload = engine.node_history(principal, node_id=node_id, limit=limit, offset=offset)
        record_access(engine.storage, principal, action="read_history", resource=node_id)
        return payload

    @app.get("/v1/nodes/{node_id}/release-check")
    def api_release_check(
        node_id: str,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.check_release(principal, node_id=node_id)

    @app.post("/v1/blobs", status_code=201)
    def api_put_blob(
        body: dict[str, Any],
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        import base64

        raw_b64 = body.get("content_base64")
        if not isinstance(raw_b64, str) or not raw_b64:
            raise ValidationError("content_base64 is required")
        data = base64.b64decode(raw_b64)
        return blob_store.put(principal, data, mime=str(body.get("mime") or "application/octet-stream"))

    @app.get("/v1/blobs/{digest}")
    def api_get_blob(digest: str, principal: Principal = Depends(require_principal)):
        from fastapi.responses import Response

        data = blob_store.get(principal.tenant_id, digest)
        record_access(engine.storage, principal, action="read_blob", resource=digest)
        return Response(content=data, media_type="application/octet-stream")

    @app.post("/v1/runs", status_code=201)
    def api_put_run(
        body: dict[str, Any],
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return run_service.put_run(engine, principal, body)

    @app.get("/v1/runs/{run_id}")
    def api_get_run(
        run_id: str,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        record = run_service.get_run(principal, run_id)
        engine.open_node(principal, node_id=record["node_id"])
        record_access(engine.storage, principal, action="read_run", resource=run_id)
        return record

    @app.get("/v1/nodes/{node_id}/runs")
    def api_list_runs(
        node_id: str,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        engine.open_node(principal, node_id=node_id)
        record_access(engine.storage, principal, action="list_runs", resource=node_id)
        return {"runs": run_service.list_runs(principal, node_id=node_id)}

    @app.get("/v1/contracts/{contract_id}/versions")
    def api_contract_versions(
        contract_id: str,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        rows = engine.storage.query(
            principal.tenant_id,
            "contract_versions",
            filters={"contract_id": contract_id},
            order_by=[("version", "ASC")],
        )
        return {
            "contract_id": contract_id,
            "versions": [
                {
                    "version": int(r["version"]),
                    "title": r["title"],
                    "spec": __import__("json").loads(r["spec_json"]),
                    "spec_hash": r["spec_hash"],
                    "updated_by": r["updated_by"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ],
        }

    @app.get("/v1/contracts/{contract_id}/versions/{version}")
    def api_contract_version(
        contract_id: str,
        version: int,
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        row = engine.storage.get_one(
            principal.tenant_id,
            "contract_versions",
            {"contract_id": contract_id, "version": version},
        )
        if row is None:
            from spineos.models import NotFoundError

            raise NotFoundError(f"Contract {contract_id!r} version {version} not found")
        return {
            "contract_id": contract_id,
            "version": int(row["version"]),
            "title": row["title"],
            "spec": __import__("json").loads(row["spec_json"]),
            "spec_hash": row["spec_hash"],
        }

    @app.post("/v1/policy")
    def api_set_policy(
        body: dict[str, Any],
        principal: Principal = Depends(require_principal),
    ) -> dict[str, Any]:
        return engine.set_workspace_policy(
            principal,
            require_signed_approvals=body.get("require_signed_approvals"),
            require_change_reason=body.get("require_change_reason"),
        )

    @app.get("/v1/policy")
    def api_get_policy(principal: Principal = Depends(require_principal)) -> dict[str, Any]:
        return engine.get_workspace_policy(principal.tenant_id)

    @app.post("/v1/checkpoints", status_code=201)
    def api_create_checkpoint(principal: Principal = Depends(require_principal)) -> dict[str, Any]:
        return checkpoints.create(principal)

    @app.get("/v1/checkpoints/latest")
    def api_latest_checkpoint(principal: Principal = Depends(require_principal)) -> dict[str, Any]:
        latest = checkpoints.latest(principal.tenant_id)
        if latest is None:
            from spineos.models import NotFoundError

            raise NotFoundError("No checkpoint has been published yet")
        record_access(engine.storage, principal, action="read_checkpoint", resource="latest")
        return latest

    @app.get("/v1/export/client-package")
    def api_client_package(
        root: str | None = Query(default=None),
        principal: Principal = Depends(require_principal),
    ):
        from fastapi.responses import Response

        blob = build_client_package(
            engine, principal, run_service, blob_store, root_node_id=root
        )
        record_access(
            engine.storage, principal, action="export_client_package", resource=root or "*"
        )
        return Response(
            content=blob,
            media_type="application/zip",
            headers={"Content-Disposition": "attachment; filename=client-package.zip"},
        )

    @app.get("/v1/access-log")
    def api_access_log(principal: Principal = Depends(require_principal)) -> dict[str, Any]:
        if principal.role not in ("owner", "auditor"):
            raise PermissionDeniedError("Only owner or auditor can read the access log")
        rows = engine.storage.query(
            principal.tenant_id, "access_log", order_by=[("created_at", "ASC")]
        )
        return {"events": rows}

    return app
