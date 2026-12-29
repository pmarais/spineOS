"""Remote Streamable HTTP and stdio MCP server bindings wrapping SpineEngine."""

from __future__ import annotations

import json
from typing import Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from spineos.dogma import get_dogma, set_dogma
from spineos.engine import SpineEngine
from spineos.models import (
    CommitKind,
    GateKind,
    GateOp,
    NodeStatus,
    ProposalReviewAction,
    RuleTier,
    SpineError,
)
from spineos.onboard import onboard_records
from spineos.server.auth import Authenticator, current_principal_var


def build_mcp_server(
    engine: SpineEngine,
    authenticator: Authenticator | None = None,
) -> MCPServer:
    """Create an MCPServer exposing the SpineOS v2 6-verb JIT & state surface + utilities."""
    auth = authenticator or Authenticator(engine.storage)
    mcp = MCPServer(
        name="spineos-v2",
        version="2.0.0",
        instructions=(
            "SpineOS v2 institutional memory & operational state engine. "
            "UX RULE: Speak in brief, plain English using familiar terms (Workspace, Project, Playbook, "
            "Status, Decision, Approval); hide tool names, JSON, headers, and internal jargon ('Central Dogma', "
            "'OCC', 'tenant', 'node') unless the user explicitly asks for technical details. "
            "HARD ENGINE CONSTRAINTS (obey up front): "
            "(a) decision & dead_end commit summaries MUST be <=280 chars; "
            "(b) every non-terminal node MUST retain a non-empty next_action in state; "
            "(c) active kernel rules are capped at <=10 (put project playbooks in dogma:<project> tag rules); "
            "(d) pass expected_version on commits and reconcile on 409 conflicts; "
            "(e) role='agent' commits directly only on exploratory=true nodes (use spine_propose on authoritative nodes). "
            "Interactive 3-Level Boot Protocol: "
            "(1) Orient (Tier 0): call spine_orient() first, present a clean numbered list of active "
            "projects plus anything waiting for approval, and ask which one to open. "
            "(2) Project Playbook (step-by-step workflow & rules of engagement, inherited by every sub-task): "
            "use spine_get_dogma(node_id) or owner-only spine_set_dogma(...). "
            "(3) Open Project (Tier 1): when user picks a project or /seed <id>, call spine_open_node(id) + spine_sitrep(id). "
            "Before acting, call spine_prepare_action(node_id, action_verb) silently."
        ),
    )

    def _run_tool(fn) -> dict[str, Any]:
        try:
            return fn()
        except SpineError as exc:
            return {"ok": False, "status_code": exc.status_code, **exc.to_dict()}

    @mcp.tool()
    def spine_orient() -> dict[str, Any]:
        """Tier 0 Boot (<800 tokens): active kernel rules, root/assigned nodes, counts, rule names."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(lambda: {"ok": True, **engine.orient(p).model_dump()})

    @mcp.tool()
    def spine_open_node(node_id: str) -> dict[str, Any]:
        """Tier 1 Vertical Slice (~1,500-2,200 tokens): ancestor promises, contracts, pinned memory, last 5 steps."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(lambda: {"ok": True, **engine.open_node(p, node_id=node_id).model_dump()})

    @mcp.tool()
    def spine_prepare_action(node_id: str, action_verb: str) -> dict[str, Any]:
        """Tier 2 Micro-JIT (~250 tokens): action checklists, preconditions, and gate requirement."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                **engine.prepare_action(p, node_id=node_id, action_verb=action_verb).model_dump(),
            }
        )

    @mcp.tool()
    def spine_commit(
        node_id: str,
        expected_version: int,
        kind: CommitKind,
        summary: str,
        patch: dict[str, Any],
        status: NodeStatus | None = None,
        ack_contracts: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Atomic OCC commit enforcing RBAC, contract freshness, stage-gate locks, and preconditions."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                "commit": engine.commit(
                    p,
                    node_id=node_id,
                    expected_version=expected_version,
                    kind=kind,
                    summary=summary,
                    patch=patch,
                    status=status,
                    ack_contracts=ack_contracts,
                ).model_dump(),
            }
        )

    @mcp.tool()
    def spine_propose(
        node_id: str,
        kind: CommitKind,
        summary: str,
        patch: dict[str, Any],
        base_version: int | None = None,
    ) -> dict[str, Any]:
        """Submit an autonomous agent proposal to the review queue."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                "proposal": engine.propose(
                    p,
                    node_id=node_id,
                    kind=kind,
                    summary=summary,
                    patch=patch,
                    base_version=base_version,
                ).model_dump(),
            }
        )

    @mcp.tool()
    def spine_review_proposal(
        proposal_id: str,
        action: ProposalReviewAction,
        ack_contracts: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Promote (with disjoint-field auto-rebase) or reject a pending proposal."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                **engine.review_proposal(
                    p,
                    proposal_id=proposal_id,
                    action=action,
                    ack_contracts=ack_contracts,
                ),
            }
        )

    @mcp.tool()
    def spine_gate(
        op: GateOp,
        node_id: str | None = None,
        gate_id: str | None = None,
        gate_kind: GateKind = "action",
        action_verb: str | None = None,
        criteria_or_payload: dict[str, Any] | None = None,
        nonce: str | None = None,
        unlocks_node_id: str | None = None,
        auto_pass_on_source_done: bool = False,
        approval_sig: str | None = None,
    ) -> dict[str, Any]:
        """Stage, approve, reject, execute, or pass an action gate or epistemic stage-gate."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                "gate": engine.gate(
                    p,
                    op=op,
                    node_id=node_id,
                    gate_id=gate_id,
                    gate_kind=gate_kind,
                    action_verb=action_verb,
                    criteria_or_payload=criteria_or_payload,
                    nonce=nonce,
                    unlocks_node_id=unlocks_node_id,
                    auto_pass_on_source_done=auto_pass_on_source_done,
                    approval_sig=approval_sig,
                ).model_dump(),
            }
        )

    @mcp.tool()
    def spine_upsert_contract(
        contract_id: str,
        expected_version: int,
        title: str,
        spec: dict[str, Any],
    ) -> dict[str, Any]:
        """Create or increment a versioned cross-track contract specification."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                "contract": engine.upsert_contract(
                    p,
                    contract_id=contract_id,
                    expected_version=expected_version,
                    title=title,
                    spec=spec,
                ),
            }
        )

    @mcp.tool()
    def spine_bind_contract(
        node_id: str,
        contract_id: str,
        acked_version: int | None = None,
    ) -> dict[str, Any]:
        """Bind a node to a shared contract specification."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                "binding": engine.bind_contract(
                    p,
                    node_id=node_id,
                    contract_id=contract_id,
                    acked_version=acked_version,
                ),
            }
        )

    @mcp.tool()
    def spine_upsert_rule(
        rule_id: str,
        tier: RuleTier,
        match_target: str,
        statement: str,
        incident_ref: str = "",
        precondition: dict[str, Any] | None = None,
        active: bool = True,
    ) -> dict[str, Any]:
        """Create or update a kernel, tag, or action JIT rule."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                "rule": engine.upsert_rule(
                    p,
                    rule_id=rule_id,
                    tier=tier,
                    match_target=match_target,
                    statement=statement,
                    incident_ref=incident_ref,
                    precondition=precondition,
                    active=active,
                ).model_dump(),
            }
        )

    @mcp.tool()
    def spine_create_node(
        node_id: str,
        title: str,
        promise: dict[str, Any],
        parent_id: str | None = None,
        owner_id: str | None = None,
        tags: list[str] | None = None,
        initial_state: dict[str, Any] | None = None,
        status: NodeStatus = "open",
        exploratory: bool = False,
        bind_contracts: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a root or child program node."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                "node": engine.create_node(
                    p,
                    node_id=node_id,
                    title=title,
                    promise=promise,
                    parent_id=parent_id,
                    owner_id=owner_id,
                    tags=tags,
                    initial_state=initial_state,
                    status=status,
                    exploratory=exploratory,
                    bind_contracts=bind_contracts,
                ).model_dump(),
            }
        )

    @mcp.tool()
    def spine_sitrep(node_id: str) -> dict[str, Any]:
        """Render deterministic zero-LLM DONE / DECIDE / NEXT / BLOCKED / DEAD_ENDS SITREP."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(lambda: {"ok": True, **engine.sitrep(p, node_id=node_id)})

    @mcp.tool()
    def spine_search_history(node_id: str, query: str, limit: int = 10) -> dict[str, Any]:
        """Full-text search across historical 'step' commits."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                "results": [
                    c.model_dump()
                    for c in engine.search_history(p, node_id=node_id, query=query, limit=limit)
                ],
            }
        )

    @mcp.tool()
    def spine_onboard_records(
        records: list[dict[str, Any]],
        source_system: str = "external",
        root_node_id: str | None = None,
        root_title: str | None = None,
        exploratory: bool = True,
        stage_signoff_gate: bool = True,
        field_map: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Onboard structured records from an external system with SHA-256 provenance and sign-off gate."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                **onboard_records(
                    engine,
                    p,
                    records=records,
                    source_system=source_system,
                    root_node_id=root_node_id,
                    root_title=root_title,
                    exploratory=exploratory,
                    stage_signoff_gate=stage_signoff_gate,
                    field_map=field_map,
                ),
            }
        )

    @mcp.tool()
    def spine_get_dogma(node_id: str) -> dict[str, Any]:
        """Read the project root's Central Dogma (thesis, non-goals, inherited dogma:<root> invariants, contracts)."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(lambda: {"ok": True, **get_dogma(engine, p, node_id=node_id)})

    @mcp.tool()
    def spine_set_dogma(
        node_id: str,
        pipeline: list[str] | None = None,
        rules_of_engagement: list[str] | None = None,
        forbidden: list[str] | None = None,
        thesis: str | None = None,
        non_goals: list[str] | None = None,
        invariants: list[str] | None = None,
        summary: str | None = None,
    ) -> dict[str, Any]:
        """Owner-only: amend a project root's Central Dogma (directional pipeline & rules of engagement)."""
        p = auth.resolve_active_mcp_principal()
        return _run_tool(
            lambda: {
                "ok": True,
                **set_dogma(
                    engine,
                    p,
                    node_id=node_id,
                    pipeline=pipeline,
                    rules_of_engagement=rules_of_engagement,
                    forbidden=forbidden,
                    thesis=thesis,
                    non_goals=non_goals,
                    invariants=invariants,
                    summary=summary,
                ),
            }
        )

    @mcp.tool()
    def spine_history(node_id: str, limit: int = 200, offset: int = 0) -> dict[str, Any]:
        """Return a node's complete commit history and run summaries. The read is access-logged."""
        from spineos.accesslog import record_access

        p = auth.resolve_active_mcp_principal()

        def _go() -> dict[str, Any]:
            payload = engine.node_history(p, node_id=node_id, limit=limit, offset=offset)
            record_access(engine.storage, p, action="read_history", resource=node_id)
            return {"ok": True, **payload}

        return _run_tool(_go)

    @mcp.tool()
    def spine_get_run(run_id: str) -> dict[str, Any]:
        """Fetch one validated run-log record by run_id. The read is access-logged."""
        from spineos.accesslog import record_access
        from spineos.runs import RunLogService

        p = auth.resolve_active_mcp_principal()

        def _go() -> dict[str, Any]:
            record = RunLogService(engine.storage).get_run(p, run_id)
            engine.open_node(p, node_id=record["node_id"])
            record_access(engine.storage, p, action="read_run", resource=run_id)
            return {"ok": True, "run": record}

        return _run_tool(_go)

    return mcp


class AuthenticatedMCPASGIApp:
    """ASGI wrapper enforcing Bearer authentication before dispatching to Streamable HTTP MCP."""

    def __init__(self, mcp_server: MCPServer, authenticator: Authenticator):
        self.mcp_server = mcp_server
        self.authenticator = authenticator
        self.inner_app = mcp_server.streamable_http_app(
            streamable_http_path="/",
            json_response=True,
            stateless_http=True,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=False
            ),
        )

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.inner_app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        try:
            principal = self.authenticator.resolve_bearer(
                authorization=headers.get("authorization"),
                delegated_actor=headers.get("x-spine-delegated-actor"),
                workspace=headers.get("x-spine-workspace"),
            )
        except SpineError as exc:
            body = json.dumps(exc.to_dict()).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": exc.status_code,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        patched_scope = dict(scope)
        if not patched_scope.get("path"):
            patched_scope["path"] = "/"

        token = current_principal_var.set(principal)
        try:
            await self.inner_app(patched_scope, receive, send)
        finally:
            current_principal_var.reset(token)
