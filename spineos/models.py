"""Wire schemas, domain types, and structured exceptions for SpineOS v2."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["owner", "operator", "agent", "auditor"]
NodeStatus = Literal["open", "blocked", "done", "cancelled"]
CommitKind = Literal[
    "genesis",
    "step",
    "decision",
    "dead_end",
    "promise_amend",
    "reconcile_contract",
    "gate_receipt",
]
RunOutcome = Literal["positive", "negative", "failed", "invalid", "inconclusive"]
GateKind = Literal["action", "stage"]
GateStatus = Literal["STAGED", "APPROVED", "EXECUTED", "PASSED", "REJECTED"]
RuleTier = Literal["kernel", "tag", "action"]
ProposalStatus = Literal["PENDING", "PROMOTED", "REJECTED"]
GateOp = Literal["stage", "approve", "execute", "pass", "reject"]
ProposalReviewAction = Literal["promote", "reject"]

TERMINAL_STATUSES: frozenset[str] = frozenset({"done", "cancelled"})
PINNED_COMMIT_KINDS: tuple[str, ...] = ("decision", "dead_end", "promise_amend")
SUMMARY_CAPPED_KINDS: frozenset[str] = frozenset({"decision", "dead_end"})
MAX_PINNED_SUMMARY_CHARS: int = 280
MAX_KERNEL_RULES: int = 10


class Principal(BaseModel):
    """Authenticated caller resolved from Bearer token and optional delegation header."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    actor_id: str
    role: Role
    allowed_roots: list[str] = Field(default_factory=lambda: ["*"])
    ed25519_pubkey: str | None = None
    delegated_actor_id: str | None = None

    @property
    def effective_author_id(self) -> str:
        return self.delegated_actor_id or self.actor_id


class RulePrecondition(BaseModel):
    """Declarative precondition evaluated deterministically before commits."""

    model_config = ConfigDict(extra="forbid")

    required_state_keys: list[str] = Field(default_factory=list)
    requires_executed_gate: str | None = None
    requires_gate_staging: bool = False


class KernelRuleSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    statement: str
    incident_ref: str = ""
    precondition: dict[str, Any] | None = None


class OrientNodeSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    parent_id: str | None = None
    title: str
    owner_id: str
    status: NodeStatus
    exploratory: bool
    version: int
    next_action: str | None = None


class OrientResponse(BaseModel):
    """Tier 0 Boot payload (<800 tokens target)."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    actor_id: str
    role: Role
    kernel_rules: list[KernelRuleSummary]
    nodes: list[OrientNodeSummary]
    stale_contract_count: int
    pending_gates_count: int
    pending_proposals_count: int
    available_tag_rules: list[str]
    available_action_rules: list[str]


class PromiseChainItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    title: str
    promise: dict[str, Any]


class BoundContractView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_id: str
    bound_on_node_id: str
    title: str
    current_version: int
    acked_version: int
    is_stale: bool
    spec: dict[str, Any]
    spec_hash: str


class NodeStateSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    parent_id: str | None = None
    title: str
    owner_id: str
    tags: list[str]
    version: int
    status: NodeStatus
    exploratory: bool
    state: dict[str, Any]
    created_at: str
    updated_at: str


class CommitEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commit_id: str
    node_id: str
    node_version: int
    actor_id: str
    author_id: str
    kind: CommitKind
    summary: str
    patch: dict[str, Any]
    prev_hash: str
    event_hash: str
    created_at: str
    reason: str = ""


class GateView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate_id: str
    node_id: str
    unlocks_node_id: str | None = None
    gate_kind: GateKind
    action_verb: str
    criteria_or_payload: dict[str, Any]
    nonce: str
    payload_hash: str
    status: GateStatus
    auto_pass_on_source_done: bool
    staged_by: str
    approved_by: str | None = None
    approval_sig: str | None = None
    created_at: str
    resolved_at: str | None = None


class InheritedRuleView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    tier: RuleTier
    match_target: str
    statement: str
    incident_ref: str = ""
    precondition: dict[str, Any] | None = None


class OpenNodeResponse(BaseModel):
    """Tier 1 Vertical Slice payload (~1,500-2,200 tokens target)."""

    model_config = ConfigDict(extra="forbid")

    promise_chain: list[PromiseChainItem]
    bound_contracts: list[BoundContractView]
    node: NodeStateSnapshot
    pinned_memory: list[CommitEntry]
    recent_steps: list[CommitEntry]
    stage_gates: list[GateView]
    inherited_rules: list[InheritedRuleView]


class PrepareActionResponse(BaseModel):
    """Tier 2 Micro-JIT payload (~250 tokens target)."""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    action_verb: str
    action_rules: list[InheritedRuleView]
    active_preconditions: list[dict[str, Any]]
    requires_gate: bool
    matching_approved_gates: list[str] = Field(default_factory=list)


class ProposalView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    node_id: str
    base_version: int
    proposer_id: str
    kind: CommitKind
    summary: str
    patch: dict[str, Any]
    status: ProposalStatus
    reviewed_by: str | None = None
    promoted_version: int | None = None
    created_at: str


class DoctorIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    table: str
    record_id: str
    message: str


class DoctorReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    healthy: bool
    checked_nodes: int
    checked_commits: int
    checked_contracts: int
    checked_gates: int
    checked_rules: int
    issues: list[DoctorIssue] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Structured Domain Exceptions
# ---------------------------------------------------------------------------


class SpineError(Exception):
    """Base error with HTTP status code and machine-readable error code."""

    status_code: int = 400
    code: str = "SPINE_ERROR"

    def __init__(self, message: str, *, code: str | None = None, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": self.code,
            "message": self.message,
        }
        if self.details:
            payload.update(self.details)
        return payload


class AuthenticationError(SpineError):
    status_code = 401
    code = "UNAUTHENTICATED"


class PermissionDeniedError(SpineError):
    status_code = 403
    code = "FORBIDDEN"


class NotFoundError(SpineError):
    status_code = 404
    code = "NOT_FOUND"


class ValidationError(SpineError):
    status_code = 422
    code = "VALIDATION_ERROR"


class PreconditionFailedError(SpineError):
    status_code = 422
    code = "PRECONDITION_FAILED"


class StageGateLockedError(SpineError):
    status_code = 409
    code = "STAGE_GATE_LOCKED"


class OCCConflictError(SpineError):
    status_code = 409
    code = "VERSION_CONFLICT"

    def __init__(
        self,
        message: str,
        *,
        expected_version: int,
        actual_version: int,
        open_node: dict[str, Any],
    ):
        super().__init__(
            message,
            details={
                "expected_version": expected_version,
                "actual_version": actual_version,
                "open_node": open_node,
            },
        )


class StaleContractError(SpineError):
    status_code = 409
    code = "STALE_CONTRACT"

    def __init__(
        self,
        message: str,
        *,
        stale_contracts: list[dict[str, Any]],
        open_node: dict[str, Any],
    ):
        super().__init__(
            message,
            details={
                "stale_contracts": stale_contracts,
                "open_node": open_node,
            },
        )


class ProposalConflictError(SpineError):
    status_code = 409
    code = "PROPOSAL_CONFLICT"

    def __init__(self, message: str, *, conflicting_keys: list[str], base_version: int, current_version: int):
        super().__init__(
            message,
            details={
                "conflicting_keys": conflicting_keys,
                "base_version": base_version,
                "current_version": current_version,
            },
        )
