"""FastAPI REST API and Remote HTTP MCP mount for SpineOS v2."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from spineos.engine import SpineEngine
from spineos.models import (
    CommitKind,
    GateKind,
    GateOp,
    NodeStatus,
    Principal,
    ProposalReviewAction,
    RuleTier,
    SpineError,
)
from spineos.onboard import onboard_records
from spineos.server.auth import Authenticator
from spineos.server.mcp_server import AuthenticatedMCPASGIApp, build_mcp_server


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


def create_app(engine: SpineEngine) -> FastAPI:
    """Construct the SpineOS v2 FastAPI REST server + mounted Remote HTTP MCP endpoint."""
    auth = Authenticator(engine.storage)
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

    @app.exception_handler(SpineError)
    async def handle_spine_error(_request, exc: SpineError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": "2.0.0"}

    @app.get("/v1/orient")
    def api_orient(principal: Principal = Depends(require_principal)) -> dict[str, Any]:
        return engine.orient(principal).model_dump()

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
        return engine.doctor(principal.tenant_id).model_dump()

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

    return app
