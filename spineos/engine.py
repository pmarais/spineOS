"""Stateless SpineEngine: OCC commits, proposals, contracts, rules, and integrity doctor."""

from __future__ import annotations

import json
import secrets
import uuid
from typing import Any

from spineos.hashing import (
    canonical_json,
    compute_commit_hash,
    compute_gate_payload_hash,
    compute_spec_hash,
    ensure_canonical_json_str,
    hash_token,
    sha256_hex,
    utc_now_iso,
    verify_ed25519_signature,
)
from spineos.models import (
    MAX_KERNEL_RULES,
    MAX_PINNED_SUMMARY_CHARS,
    PINNED_COMMIT_KINDS,
    SUMMARY_CAPPED_KINDS,
    TERMINAL_STATUSES,
    BoundContractView,
    CommitEntry,
    CommitKind,
    DoctorIssue,
    DoctorReport,
    GateKind,
    GateOp,
    GateView,
    InheritedRuleView,
    KernelRuleSummary,
    NodeStateSnapshot,
    NodeStatus,
    NotFoundError,
    OCCConflictError,
    OpenNodeResponse,
    OrientNodeSummary,
    OrientResponse,
    PermissionDeniedError,
    PreconditionFailedError,
    PrepareActionResponse,
    Principal,
    PromiseChainItem,
    ProposalConflictError,
    ProposalReviewAction,
    ProposalView,
    Role,
    RulePrecondition,
    RuleTier,
    StageGateLockedError,
    StaleContractError,
    ValidationError,
)
from spineos.storage.base import StorageBackend, validate_tenant_id

VALID_ROLES: frozenset[str] = frozenset({"owner", "operator", "agent", "auditor"})
VALID_NODE_STATUSES: frozenset[str] = frozenset({"open", "blocked", "done", "cancelled"})
VALID_COMMIT_KINDS: frozenset[str] = frozenset(
    {
        "genesis",
        "step",
        "decision",
        "dead_end",
        "promise_amend",
        "reconcile_contract",
        "gate_receipt",
    }
)
USER_COMMIT_KINDS: frozenset[str] = VALID_COMMIT_KINDS - {"genesis", "gate_receipt"}
VALID_RULE_TIERS: frozenset[str] = frozenset({"kernel", "tag", "action"})
VALID_GATE_KINDS: frozenset[str] = frozenset({"action", "stage"})


class SpineEngine:
    """Stateless institutional memory and operational state engine."""

    def __init__(self, storage: StorageBackend):
        self.storage = storage

    # ------------------------------------------------------------------
    # Principal & Node Bootstrap Helpers
    # ------------------------------------------------------------------

    def register_principal(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        role: Role,
        raw_token: str,
        allowed_roots: list[str] | None = None,
        ed25519_pubkey: str | None = None,
        ttl_seconds: int | None = None,
    ) -> Principal:
        """Create or update a tenant principal with SHA-256 hashed Bearer token."""
        import os

        validate_tenant_id(tenant_id)
        if role not in VALID_ROLES:
            raise ValidationError(f"Invalid role: {role!r}")
        if not actor_id.strip():
            raise ValidationError("actor_id must be non-empty")
        if not raw_token:
            raise ValidationError("raw_token must be non-empty")

        roots = allowed_roots if allowed_roots is not None else ["*"]
        if not roots:
            raise ValidationError("allowed_roots must contain '*' or at least one root node_id")

        from datetime import datetime, timedelta, timezone

        now = utc_now_iso()
        if ttl_seconds is None:
            ttl_seconds = int(os.environ.get("SPINE_TOKEN_TTL_SECONDS", str(90 * 24 * 3600)))
        expires_at = None
        if ttl_seconds is not None and ttl_seconds > 0:
            expires_at = (
                datetime.now(timezone.utc) + timedelta(seconds=int(ttl_seconds))
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = {
            "tenant_id": tenant_id,
            "actor_id": actor_id,
            "role": role,
            "token_sha256": hash_token(raw_token),
            "allowed_roots_json": canonical_json(roots),
            "ed25519_pubkey": ed25519_pubkey,
            "created_at": now,
            "expires_at": expires_at,
            "revoked": 0,
        }
        with self.storage.transaction(tenant_id):
            self.storage.put(tenant_id, "principals", row)

        return Principal(
            tenant_id=tenant_id,
            actor_id=actor_id,
            role=role,
            allowed_roots=roots,
            ed25519_pubkey=ed25519_pubkey,
        )

    def create_node(
        self,
        principal: Principal,
        *,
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
    ) -> NodeStateSnapshot:
        """Create a root or child program node at version 0."""
        if principal.role not in ("owner", "operator"):
            raise PermissionDeniedError("Only owner or operator can create nodes")
        if not node_id.strip() or not title.strip():
            raise ValidationError("node_id and title must be non-empty")
        if status not in VALID_NODE_STATUSES:
            raise ValidationError(f"Invalid node status: {status!r}")
        if not isinstance(promise, dict):
            raise ValidationError("promise must be a JSON object")

        tenant_id = principal.tenant_id
        state = dict(initial_state) if initial_state is not None else {}
        if status not in TERMINAL_STATUSES:
            state.setdefault("next_action", f"Initialize {title}")
            if not isinstance(state.get("next_action"), str) or not state["next_action"].strip():
                raise PreconditionFailedError(
                    "Non-terminal node state must include a non-empty 'next_action'"
                )
        if exploratory:
            state["_exploratory"] = True

        with self.storage.transaction(tenant_id):
            if parent_id is not None:
                parent_chain = self._get_ancestor_chain(tenant_id, parent_id)
                self._assert_chain_access(parent_chain, principal.allowed_roots)
            else:
                if "*" not in principal.allowed_roots and node_id not in principal.allowed_roots:
                    raise PermissionDeniedError(
                        f"Principal cannot create root node {node_id!r} outside allowed_roots"
                    )

            existing = self.storage.get_one(tenant_id, "nodes", {"node_id": node_id})
            if existing is not None:
                raise ValidationError(f"Node {node_id!r} already exists")

            now = utc_now_iso()
            tag_list = sorted(set(tags or []))
            row = {
                "tenant_id": tenant_id,
                "node_id": node_id,
                "parent_id": parent_id,
                "title": title,
                "owner_id": owner_id or principal.actor_id,
                "tags_json": canonical_json(tag_list),
                "promise_json": canonical_json(promise),
                "state_json": canonical_json(state),
                "status": status,
                "exploratory": 1 if exploratory else 0,
                "version": 0,
                "created_at": now,
                "updated_at": now,
            }
            inserted = self.storage.put(tenant_id, "nodes", row, expected_version=-1)
            if not inserted:
                raise ValidationError(f"Node {node_id!r} already exists")

            self._write_genesis_commit(principal, row)

            if bind_contracts:
                for cid in bind_contracts:
                    contract = self.storage.get_one(tenant_id, "contracts", {"contract_id": cid})
                    if contract is None:
                        raise NotFoundError(f"Contract {cid!r} not found")
                    self.storage.put(
                        tenant_id,
                        "contract_bindings",
                        {
                            "tenant_id": tenant_id,
                            "node_id": node_id,
                            "contract_id": cid,
                            "acked_version": int(contract["version"]),
                        },
                    )

            return self._row_to_node_snapshot(row)

    # ------------------------------------------------------------------
    # Contracts & Rules
    # ------------------------------------------------------------------

    def upsert_contract(
        self,
        principal: Principal,
        *,
        contract_id: str,
        expected_version: int,
        title: str,
        spec: dict[str, Any],
    ) -> dict[str, Any]:
        """Create (expected_version=0 -> v1) or increment a shared cross-track contract."""
        if principal.role not in ("owner", "operator"):
            raise PermissionDeniedError("Only owner or operator can upsert contracts")
        if not contract_id.strip() or not title.strip():
            raise ValidationError("contract_id and title must be non-empty")
        if not isinstance(spec, dict):
            raise ValidationError("spec must be a JSON object")
        if expected_version < 0:
            raise ValidationError("expected_version must be >= 0")

        tenant_id = principal.tenant_id
        spec_json_str = canonical_json(spec)
        spec_hash = compute_spec_hash(spec)
        now = utc_now_iso()

        with self.storage.transaction(tenant_id):
            existing = self.storage.get_one(
                tenant_id, "contracts", {"contract_id": contract_id}
            )
            actual_version = int(existing["version"]) if existing is not None else 0
            if actual_version != expected_version:
                raise ValidationError(
                    f"Contract {contract_id!r} version mismatch: "
                    f"expected {expected_version}, actual {actual_version}",
                    code="CONTRACT_VERSION_CONFLICT",
                    details={
                        "contract_id": contract_id,
                        "expected_version": expected_version,
                        "actual_version": actual_version,
                    },
                )

            new_version = expected_version + 1
            row = {
                "tenant_id": tenant_id,
                "contract_id": contract_id,
                "version": new_version,
                "title": title,
                "spec_json": spec_json_str,
                "spec_hash": spec_hash,
                "updated_by": principal.actor_id,
                "updated_at": now,
            }
            ok = self.storage.put(
                tenant_id, "contracts", row, expected_version=expected_version
            )
            if not ok:
                raise ValidationError(
                    f"Concurrent contract update conflict on {contract_id!r}",
                    code="CONTRACT_VERSION_CONFLICT",
                )
            self.storage.put(
                tenant_id,
                "contract_versions",
                {
                    "tenant_id": tenant_id,
                    "contract_id": contract_id,
                    "version": new_version,
                    "title": title,
                    "spec_json": spec_json_str,
                    "spec_hash": spec_hash,
                    "updated_by": principal.actor_id,
                    "updated_at": now,
                    "reason": "",
                },
            )
            return {
                "contract_id": contract_id,
                "version": new_version,
                "title": title,
                "spec": spec,
                "spec_hash": spec_hash,
                "updated_by": principal.actor_id,
                "updated_at": now,
            }

    def bind_contract(
        self,
        principal: Principal,
        *,
        node_id: str,
        contract_id: str,
        acked_version: int | None = None,
    ) -> dict[str, Any]:
        """Bind a node (and its descendants) to a shared contract specification."""
        if principal.role not in ("owner", "operator"):
            raise PermissionDeniedError("Only owner or operator can bind contracts")

        tenant_id = principal.tenant_id
        with self.storage.transaction(tenant_id):
            chain = self._get_ancestor_chain(tenant_id, node_id)
            self._assert_chain_access(chain, principal.allowed_roots)
            contract = self.storage.get_one(
                tenant_id, "contracts", {"contract_id": contract_id}
            )
            if contract is None:
                raise NotFoundError(f"Contract {contract_id!r} not found")
            current_ver = int(contract["version"])
            ack_ver = current_ver if acked_version is None else int(acked_version)
            if ack_ver < 0 or ack_ver > current_ver:
                raise ValidationError(
                    f"acked_version {ack_ver} invalid for contract version {current_ver}"
                )
            row = {
                "tenant_id": tenant_id,
                "node_id": node_id,
                "contract_id": contract_id,
                "acked_version": ack_ver,
            }
            self.storage.put(tenant_id, "contract_bindings", row)
            return {
                "node_id": node_id,
                "contract_id": contract_id,
                "acked_version": ack_ver,
                "current_version": current_ver,
                "is_stale": ack_ver < current_ver,
            }

    def upsert_rule(
        self,
        principal: Principal,
        *,
        rule_id: str,
        tier: RuleTier,
        match_target: str,
        statement: str,
        incident_ref: str = "",
        precondition: dict[str, Any] | None = None,
        active: bool = True,
    ) -> InheritedRuleView:
        """Insert or update a 3-tier JIT rule, enforcing the <=10 active kernel rule cap."""
        if principal.role not in ("owner", "operator"):
            raise PermissionDeniedError("Only owner or operator can manage rules")
        if tier not in VALID_RULE_TIERS:
            raise ValidationError(f"Invalid rule tier: {tier!r}")
        if not rule_id.strip() or not statement.strip():
            raise ValidationError("rule_id and statement must be non-empty")
        if tier == "kernel" and match_target != "*":
            raise ValidationError("Kernel rules must use match_target='*'")
        if tier in ("tag", "action") and (not match_target.strip() or match_target == "*"):
            raise ValidationError(f"{tier} rules must specify a concrete match_target")

        validated_precond: dict[str, Any] | None = None
        if precondition is not None:
            parsed = RulePrecondition.model_validate(precondition)
            validated_precond = parsed.model_dump(exclude_defaults=False)

        tenant_id = principal.tenant_id
        with self.storage.transaction(tenant_id):
            if tier == "kernel" and active:
                active_kernels = self.storage.query(
                    tenant_id, "rules", filters={"tier": "kernel", "active": 1}
                )
                existing_ids = {r["rule_id"] for r in active_kernels}
                if rule_id not in existing_ids and len(existing_ids) >= MAX_KERNEL_RULES:
                    raise ValidationError(
                        f"Kernel rule cap exceeded: maximum {MAX_KERNEL_RULES} active kernel rules per tenant",
                        code="KERNEL_RULE_CAP_EXCEEDED",
                    )

            existing = self.storage.get_one(tenant_id, "rules", {"rule_id": rule_id})
            created_at = existing["created_at"] if existing is not None else utc_now_iso()
            row = {
                "tenant_id": tenant_id,
                "rule_id": rule_id,
                "tier": tier,
                "match_target": match_target,
                "statement": statement,
                "incident_ref": incident_ref,
                "precondition_json": (
                    canonical_json(validated_precond) if validated_precond is not None else None
                ),
                "active": 1 if active else 0,
                "created_by": principal.actor_id,
                "created_at": created_at,
            }
            self.storage.put(tenant_id, "rules", row)
            return self._row_to_rule_view(row)

    # ------------------------------------------------------------------
    # Core Atomic Commit & Proposal Promotion
    # ------------------------------------------------------------------

    def commit(
        self,
        principal: Principal,
        *,
        node_id: str,
        expected_version: int,
        kind: CommitKind,
        summary: str,
        patch: dict[str, Any],
        status: NodeStatus | None = None,
        ack_contracts: dict[str, int] | None = None,
        reason: str = "",
    ) -> CommitEntry:
        """Execute an atomic OCC commit on node_id enforcing contracts, gates, and preconditions."""
        if kind == "gate_receipt":
            raise ValidationError("gate_receipt commits can only be written via spine_gate")
        if kind == "genesis":
            raise ValidationError("genesis commits are written only at node creation")
        return self._execute_commit(
            principal=principal,
            author_id=principal.effective_author_id,
            node_id=node_id,
            expected_version=expected_version,
            kind=kind,
            summary=summary,
            patch=patch,
            status=status,
            ack_contracts=ack_contracts or {},
            internal_gate_receipt=False,
            reason=reason,
        )

    def _execute_commit(
        self,
        *,
        principal: Principal,
        author_id: str,
        node_id: str,
        expected_version: int,
        kind: CommitKind,
        summary: str,
        patch: dict[str, Any],
        status: NodeStatus | None,
        ack_contracts: dict[str, int],
        internal_gate_receipt: bool,
        reason: str = "",
    ) -> CommitEntry:
        if kind not in VALID_COMMIT_KINDS:
            raise ValidationError(f"Invalid commit kind: {kind!r}")
        if not isinstance(reason, str):
            raise ValidationError("reason must be a string")
        reason = reason.strip()
        if not isinstance(summary, str) or not summary.strip():
            raise ValidationError("Commit summary must be non-empty")
        if kind in SUMMARY_CAPPED_KINDS and len(summary) > MAX_PINNED_SUMMARY_CHARS:
            raise ValidationError(
                f"{kind} summary length ({len(summary)}) exceeds {MAX_PINNED_SUMMARY_CHARS} char cap"
            )
        if not isinstance(patch, dict):
            raise ValidationError("patch must be a JSON object")
        if status is not None and status not in VALID_NODE_STATUSES:
            raise ValidationError(f"Invalid status: {status!r}")

        tenant_id = principal.tenant_id
        with self.storage.transaction(tenant_id):
            chain = self._get_ancestor_chain(tenant_id, node_id)
            self._assert_chain_access(chain, principal.allowed_roots)
            node_row = chain[-1]

            # 1. Role capability check
            is_exploratory = bool(node_row["exploratory"])
            if principal.role == "auditor":
                raise PermissionDeniedError("Auditor role is read-only")
            if principal.role == "agent" and not is_exploratory and not internal_gate_receipt:
                raise PermissionDeniedError(
                    f"Agent cannot commit directly to authoritative node {node_id!r}; use spine_propose"
                )

            # 2. Optimistic Concurrency Control (OCC)
            actual_version = int(node_row["version"])
            if expected_version != actual_version:
                fresh = self._build_open_node_from_chain(tenant_id, chain).model_dump()
                raise OCCConflictError(
                    f"Version mismatch on {node_id!r}: expected {expected_version}, actual {actual_version}",
                    expected_version=expected_version,
                    actual_version=actual_version,
                    open_node=fresh,
                )

            # 3. Contract freshness across ancestor chain (skip blocking for internal gate_receipt)
            if not internal_gate_receipt:
                bound_views = self._get_bound_contracts(tenant_id, chain)
                if ack_contracts:
                    self._apply_contract_acks(
                        tenant_id=tenant_id,
                        principal=principal,
                        chain=chain,
                        bound_views=bound_views,
                        ack_contracts=ack_contracts,
                    )
                    bound_views = self._get_bound_contracts(tenant_id, chain)

                stale = [b.model_dump() for b in bound_views if b.is_stale]
                if stale:
                    fresh = self._build_open_node_from_chain(tenant_id, chain).model_dump()
                    raise StaleContractError(
                        f"Node {node_id!r} has {len(stale)} unacknowledged contract update(s)",
                        stale_contracts=stale,
                        open_node=fresh,
                    )

            # 4. Epistemic stage-gate lock check
            locking_gates = self._get_unpassed_upstream_stage_gates(tenant_id, chain)
            if locking_gates and not is_exploratory and not internal_gate_receipt:
                gate_ids = [g["gate_id"] for g in locking_gates]
                raise StageGateLockedError(
                    f"Node {node_id!r} is locked by unpassed upstream stage-gate(s): {gate_ids}",
                    details={"locking_gate_ids": gate_ids},
                )

            # 5. Materialize new promise, state, and status
            old_promise = json.loads(node_row["promise_json"])
            old_state = json.loads(node_row["state_json"])
            clean_patch = dict(patch)

            new_status: str = node_row["status"]
            if status is not None:
                new_status = status
            elif isinstance(clean_patch.get("status"), str) and clean_patch["status"] in VALID_NODE_STATUSES:
                new_status = clean_patch["status"]

            new_tags = json.loads(node_row["tags_json"])
            if "_tags" in clean_patch:
                if not isinstance(clean_patch["_tags"], list):
                    raise ValidationError("_tags must be a list of strings")
                new_tags = sorted({str(t) for t in clean_patch["_tags"]})

            state_patch = {k: v for k, v in clean_patch.items() if k != "_tags"}
            if kind == "promise_amend":
                if "promise" in state_patch and isinstance(state_patch["promise"], dict):
                    new_promise = {**old_promise, **state_patch["promise"]}
                    state_delta = {k: v for k, v in state_patch.items() if k != "promise"}
                    new_state = {**old_state, **state_delta}
                else:
                    new_promise = {**old_promise, **state_patch}
                    new_state = dict(old_state)
            else:
                new_promise = old_promise
                new_state = {**old_state, **state_patch}

            policy = self.get_workspace_policy(tenant_id)
            if policy.get("require_change_reason"):
                edited = [
                    k
                    for k, v in state_patch.items()
                    if k not in ("promise", "next_action", "status")
                    and k in old_state
                    and old_state.get(k) != v
                ]
                if edited and not reason:
                    raise ValidationError(
                        "reason is required when editing existing state keys: "
                        + ", ".join(sorted(edited)),
                        code="REASON_REQUIRED",
                    )

            if is_exploratory:
                new_state["_exploratory"] = True

            # 6. Declarative rule preconditions & non-terminal next_action
            if not internal_gate_receipt:
                self._enforce_preconditions(
                    tenant_id=tenant_id,
                    chain=chain,
                    new_state=new_state,
                    new_status=new_status,
                )

            # 7. Append hash-chained commit & CAS update node
            latest_commits = self.storage.query(
                tenant_id,
                "commits",
                filters={"node_id": node_id},
                order_by=[("node_version", "DESC")],
                limit=1,
            )
            if not latest_commits:
                raise ValidationError(
                    f"Node {node_id!r} is missing its genesis commit",
                    code="MISSING_GENESIS",
                )
            latest_ver = int(latest_commits[0]["node_version"])
            if latest_ver != actual_version:
                raise ValidationError(
                    f"Corrupted commit chain on {node_id!r} at version {actual_version}"
                )
            prev_hash = latest_commits[0]["event_hash"]

            new_version = actual_version + 1
            now = utc_now_iso()
            patch_json_str = canonical_json(clean_patch)
            event_hash = compute_commit_hash(
                tenant_id=tenant_id,
                node_id=node_id,
                node_version=new_version,
                prev_hash=prev_hash,
                actor_id=principal.actor_id,
                author_id=author_id,
                kind=kind,
                summary=summary,
                patch_json=patch_json_str,
                created_at=now,
                reason=reason,
            )
            commit_row = {
                "commit_id": f"cmt_{uuid.uuid4().hex[:16]}",
                "tenant_id": tenant_id,
                "node_id": node_id,
                "node_version": new_version,
                "actor_id": principal.actor_id,
                "author_id": author_id,
                "kind": kind,
                "summary": summary,
                "patch_json": patch_json_str,
                "prev_hash": prev_hash,
                "event_hash": event_hash,
                "created_at": now,
                "reason": reason,
            }
            if not self.storage.put(tenant_id, "commits", commit_row):
                fresh = self._build_open_node_from_chain(
                    tenant_id, self._get_ancestor_chain(tenant_id, node_id)
                ).model_dump()
                raise OCCConflictError(
                    f"Concurrent commit race on {node_id!r}",
                    expected_version=expected_version,
                    actual_version=new_version,
                    open_node=fresh,
                )

            updated_node_row = {
                **node_row,
                "promise_json": canonical_json(new_promise),
                "state_json": canonical_json(new_state),
                "tags_json": canonical_json(new_tags),
                "status": new_status,
                "version": new_version,
                "updated_at": now,
            }
            if not self.storage.put(
                tenant_id, "nodes", updated_node_row, expected_version=expected_version
            ):
                fresh = self._build_open_node_from_chain(
                    tenant_id, self._get_ancestor_chain(tenant_id, node_id)
                ).model_dump()
                raise OCCConflictError(
                    f"Concurrent node version update race on {node_id!r}",
                    expected_version=expected_version,
                    actual_version=new_version,
                    open_node=fresh,
                )

            # Auto-pass epistemic stage-gates configured with auto_pass_on_source_done=1
            if new_status == "done":
                auto_gates = self.storage.query(
                    tenant_id,
                    "gates",
                    filters={
                        "node_id": node_id,
                        "gate_kind": "stage",
                        "auto_pass_on_source_done": 1,
                        "status": ["STAGED", "APPROVED"],
                    },
                )
                for g in auto_gates:
                    self.storage.put(
                        tenant_id,
                        "gates",
                        {
                            **g,
                            "status": "PASSED",
                            "resolved_at": now,
                        },
                    )

            return self._row_to_commit_entry(commit_row)

    def propose(
        self,
        principal: Principal,
        *,
        node_id: str,
        kind: CommitKind,
        summary: str,
        patch: dict[str, Any],
        base_version: int | None = None,
    ) -> ProposalView:
        """Queue a safe autonomous agent proposal without mutating authoritative node state."""
        if principal.role == "auditor":
            raise PermissionDeniedError("Auditor role is read-only")
        if kind not in VALID_COMMIT_KINDS or kind == "gate_receipt":
            raise ValidationError(f"Invalid proposal kind: {kind!r}")
        if not summary.strip():
            raise ValidationError("Proposal summary must be non-empty")
        if kind in SUMMARY_CAPPED_KINDS and len(summary) > MAX_PINNED_SUMMARY_CHARS:
            raise ValidationError(
                f"{kind} summary length ({len(summary)}) exceeds {MAX_PINNED_SUMMARY_CHARS} char cap"
            )
        if not isinstance(patch, dict):
            raise ValidationError("patch must be a JSON object")

        tenant_id = principal.tenant_id
        with self.storage.transaction(tenant_id):
            chain = self._get_ancestor_chain(tenant_id, node_id)
            self._assert_chain_access(chain, principal.allowed_roots)
            node_row = chain[-1]
            cur_ver = int(node_row["version"])
            eff_base = cur_ver if base_version is None else int(base_version)
            if eff_base < 0 or eff_base > cur_ver:
                raise ValidationError(
                    f"Invalid base_version {eff_base} for node at version {cur_ver}"
                )

            row = {
                "tenant_id": tenant_id,
                "proposal_id": f"prop_{uuid.uuid4().hex[:16]}",
                "node_id": node_id,
                "base_version": eff_base,
                "proposer_id": principal.effective_author_id,
                "kind": kind,
                "summary": summary,
                "patch_json": canonical_json(patch),
                "status": "PENDING",
                "reviewed_by": None,
                "promoted_version": None,
                "created_at": utc_now_iso(),
            }
            self.storage.put(tenant_id, "proposals", row, expected_version=-1)
            return self._row_to_proposal_view(row)

    def review_proposal(
        self,
        principal: Principal,
        *,
        proposal_id: str,
        action: ProposalReviewAction,
        ack_contracts: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Promote (with disjoint-field auto-rebase) or reject a pending proposal."""
        if principal.role not in ("owner", "operator"):
            raise PermissionDeniedError("Only owner or operator can review proposals")
        if action not in ("promote", "reject"):
            raise ValidationError(f"Invalid review action: {action!r}")

        tenant_id = principal.tenant_id
        with self.storage.transaction(tenant_id):
            prop_row = self.storage.get_one(
                tenant_id, "proposals", {"proposal_id": proposal_id}
            )
            if prop_row is None:
                raise NotFoundError(f"Proposal {proposal_id!r} not found")
            if prop_row["status"] != "PENDING":
                raise ValidationError(
                    f"Proposal {proposal_id!r} is already {prop_row['status']}"
                )

            node_id = prop_row["node_id"]
            chain = self._get_ancestor_chain(tenant_id, node_id)
            self._assert_chain_access(chain, principal.allowed_roots)
            node_row = chain[-1]

            if action == "reject":
                updated = {
                    **prop_row,
                    "status": "REJECTED",
                    "reviewed_by": principal.actor_id,
                }
                self.storage.put(tenant_id, "proposals", updated)
                return {"proposal": self._row_to_proposal_view(updated).model_dump(), "commit": None}

            # Promote: auto-rebase if node.version > base_version and patch keys are disjoint
            cur_ver = int(node_row["version"])
            base_ver = int(prop_row["base_version"])
            prop_patch: dict[str, Any] = json.loads(prop_row["patch_json"])

            if cur_ver > base_ver:
                intervening = self.storage.query(
                    tenant_id,
                    "commits",
                    filters={"node_id": node_id, "node_version": ("gt", base_ver)},
                    order_by=[("node_version", "ASC")],
                )
                touched_keys: set[str] = set()
                for c in intervening:
                    c_patch = json.loads(c["patch_json"])
                    touched_keys.update(c_patch.keys())
                conflicts = sorted(set(prop_patch.keys()) & touched_keys)
                if conflicts:
                    raise ProposalConflictError(
                        f"Cannot auto-rebase proposal {proposal_id!r}: conflicting keys {conflicts}",
                        conflicting_keys=conflicts,
                        base_version=base_ver,
                        current_version=cur_ver,
                    )

            commit_entry = self._execute_commit(
                principal=principal,
                author_id=prop_row["proposer_id"],
                node_id=node_id,
                expected_version=cur_ver,
                kind=prop_row["kind"],
                summary=prop_row["summary"],
                patch=prop_patch,
                status=None,
                ack_contracts=ack_contracts or {},
                internal_gate_receipt=False,
            )
            updated_prop = {
                **prop_row,
                "status": "PROMOTED",
                "reviewed_by": principal.actor_id,
                "promoted_version": commit_entry.node_version,
            }
            self.storage.put(tenant_id, "proposals", updated_prop)
            return {
                "proposal": self._row_to_proposal_view(updated_prop).model_dump(),
                "commit": commit_entry.model_dump(),
            }

    # ------------------------------------------------------------------
    # 3-Tier JIT Context Funnel (orient -> open_node -> prepare_action)
    # ------------------------------------------------------------------

    def orient(self, principal: Principal) -> OrientResponse:
        """Tier 0 Boot (<800 tokens target): kernel rules, root/assigned nodes, counts, rule names."""
        tenant_id = principal.tenant_id
        self.storage.init_tenant(tenant_id)

        all_nodes = self.storage.query(tenant_id, "nodes", order_by=[("node_id", "ASC")])
        accessible_nodes = self._filter_accessible_nodes(all_nodes, principal.allowed_roots)
        accessible_ids = {n["node_id"] for n in accessible_nodes}

        # Non-terminal root nodes (or allowed_roots entrypoints) + nodes assigned to caller
        orient_nodes: list[OrientNodeSummary] = []
        allowed_roots_set = set(principal.allowed_roots)
        for n in accessible_nodes:
            if n["status"] in TERMINAL_STATUSES:
                continue
            is_root_or_entry = (
                n["parent_id"] is None
                or n["node_id"] in allowed_roots_set
                or n["parent_id"] not in accessible_ids
            )
            is_assigned = n["owner_id"] in (principal.actor_id, principal.effective_author_id)
            if is_root_or_entry or is_assigned:
                state = json.loads(n["state_json"])
                orient_nodes.append(
                    OrientNodeSummary(
                        node_id=n["node_id"],
                        parent_id=n["parent_id"],
                        title=n["title"],
                        owner_id=n["owner_id"],
                        status=n["status"],
                        exploratory=bool(n["exploratory"]),
                        version=int(n["version"]),
                        next_action=state.get("next_action"),
                    )
                )

        # Active rules partitioned by tier
        active_rules = self.storage.query(
            tenant_id, "rules", filters={"active": 1}, order_by=[("rule_id", "ASC")]
        )
        kernel_summaries: list[KernelRuleSummary] = []
        tag_names: set[str] = set()
        action_names: set[str] = set()
        for r in active_rules:
            if r["tier"] == "kernel":
                kernel_summaries.append(
                    KernelRuleSummary(
                        rule_id=r["rule_id"],
                        statement=r["statement"],
                        incident_ref=r["incident_ref"],
                        precondition=(
                            json.loads(r["precondition_json"]) if r["precondition_json"] else None
                        ),
                    )
                )
            elif r["tier"] == "tag":
                tag_names.add(r["match_target"])
            elif r["tier"] == "action":
                action_names.add(r["match_target"])

        # Stale contract count on accessible nodes
        stale_count = 0
        if accessible_ids:
            bindings = self.storage.query(
                tenant_id, "contract_bindings", filters={"node_id": list(accessible_ids)}
            )
            if bindings:
                contracts = {
                    c["contract_id"]: int(c["version"])
                    for c in self.storage.query(tenant_id, "contracts")
                }
                for b in bindings:
                    cur_v = contracts.get(b["contract_id"], 0)
                    if int(b["acked_version"]) < cur_v:
                        stale_count += 1

        # Pending gates & proposals on accessible nodes
        pending_gates_count = 0
        pending_proposals_count = 0
        if accessible_ids:
            all_pending_gates = self.storage.query(
                tenant_id, "gates", filters={"status": ["STAGED", "APPROVED"]}
            )
            pending_gates_count = sum(
                1
                for g in all_pending_gates
                if g["node_id"] in accessible_ids or g["unlocks_node_id"] in accessible_ids
            )
            pending_proposals = self.storage.query(
                tenant_id,
                "proposals",
                filters={"node_id": list(accessible_ids), "status": "PENDING"},
            )
            pending_proposals_count = len(pending_proposals)

        return OrientResponse(
            tenant_id=tenant_id,
            actor_id=principal.actor_id,
            role=principal.role,
            kernel_rules=kernel_summaries[:MAX_KERNEL_RULES],
            nodes=orient_nodes,
            stale_contract_count=stale_count,
            pending_gates_count=pending_gates_count,
            pending_proposals_count=pending_proposals_count,
            available_tag_rules=sorted(tag_names),
            available_action_rules=sorted(action_names),
        )

    def open_node(self, principal: Principal, *, node_id: str) -> OpenNodeResponse:
        """Tier 1 Vertical Slice (~1,500-2,200 tokens): walks strictly UP parent_id to root."""
        tenant_id = principal.tenant_id
        chain = self._get_ancestor_chain(tenant_id, node_id)
        self._assert_chain_access(chain, principal.allowed_roots)
        return self._build_open_node_from_chain(tenant_id, chain)

    def prepare_action(
        self, principal: Principal, *, node_id: str, action_verb: str
    ) -> PrepareActionResponse:
        """Tier 2 Micro-JIT (~250 tokens): action-specific checklists, preconditions, and gate status."""
        if not action_verb.strip():
            raise ValidationError("action_verb must be non-empty")

        tenant_id = principal.tenant_id
        chain = self._get_ancestor_chain(tenant_id, node_id)
        self._assert_chain_access(chain, principal.allowed_roots)
        ancestor_ids = [n["node_id"] for n in chain]

        action_rule_rows = self.storage.query(
            tenant_id,
            "rules",
            filters={"tier": "action", "match_target": action_verb, "active": 1},
            order_by=[("rule_id", "ASC")],
        )
        action_rules = [self._row_to_rule_view(r) for r in action_rule_rows]

        active_preconditions: list[dict[str, Any]] = []
        requires_gate = False

        for ar in action_rules:
            if ar.precondition:
                active_preconditions.append({"rule_id": ar.rule_id, **ar.precondition})
                parsed = RulePrecondition.model_validate(ar.precondition)
                if parsed.requires_gate_staging or parsed.requires_executed_gate == action_verb:
                    requires_gate = True

        # Check inherited kernel + tag rules for gate or state preconditions tied to commits/verb
        kernel_rows = self.storage.query(
            tenant_id, "rules", filters={"tier": "kernel", "active": 1}, order_by=[("rule_id", "ASC")]
        )
        inherited_tag_rules = self._get_inherited_tag_rules(tenant_id, chain)
        for kr in kernel_rows:
            if kr["precondition_json"]:
                pdict = json.loads(kr["precondition_json"])
                parsed = RulePrecondition.model_validate(pdict)
                if parsed.requires_executed_gate == action_verb or parsed.required_state_keys:
                    active_preconditions.append({"rule_id": kr["rule_id"], **pdict})
                if parsed.requires_executed_gate == action_verb:
                    requires_gate = True

        for tr in inherited_tag_rules:
            if tr.precondition:
                parsed = RulePrecondition.model_validate(tr.precondition)
                if parsed.requires_executed_gate == action_verb or parsed.required_state_keys:
                    active_preconditions.append({"rule_id": tr.rule_id, **tr.precondition})
                if parsed.requires_executed_gate == action_verb:
                    requires_gate = True

        node_gates = self.storage.query(
            tenant_id,
            "gates",
            filters={"node_id": ancestor_ids, "action_verb": action_verb},
            order_by=[("created_at", "ASC")],
        )
        if any(g["status"] in ("STAGED", "APPROVED") for g in node_gates):
            requires_gate = True
        approved_ids = [g["gate_id"] for g in node_gates if g["status"] == "APPROVED"]

        return PrepareActionResponse(
            node_id=node_id,
            action_verb=action_verb,
            action_rules=action_rules,
            active_preconditions=active_preconditions,
            requires_gate=requires_gate,
            matching_approved_gates=approved_ids,
        )

    # ------------------------------------------------------------------
    # Unified Action Gates & Epistemic Stage-Gates
    # ------------------------------------------------------------------

    def gate(
        self,
        principal: Principal,
        *,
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
    ) -> GateView:
        """Stage, approve (Ed25519 or session), reject, execute, or pass an action/stage gate."""
        if principal.role == "auditor":
            raise PermissionDeniedError("Auditor role is read-only")

        tenant_id = principal.tenant_id
        if op == "stage":
            if not node_id or not action_verb or criteria_or_payload is None:
                raise ValidationError(
                    "stage requires node_id, action_verb, and criteria_or_payload"
                )
            if gate_kind not in VALID_GATE_KINDS:
                raise ValidationError(f"Invalid gate_kind: {gate_kind!r}")
            if not isinstance(criteria_or_payload, dict):
                raise ValidationError("criteria_or_payload must be a JSON object")

            with self.storage.transaction(tenant_id):
                chain = self._get_ancestor_chain(tenant_id, node_id)
                self._assert_chain_access(chain, principal.allowed_roots)
                if unlocks_node_id is not None:
                    if gate_kind != "stage":
                        raise ValidationError("unlocks_node_id is only valid for gate_kind='stage'")
                    target_node = self.storage.get_one(
                        tenant_id, "nodes", {"node_id": unlocks_node_id}
                    )
                    if target_node is None:
                        raise NotFoundError(f"unlocks_node_id {unlocks_node_id!r} not found")

                eff_nonce = nonce if nonce is not None else secrets.token_hex(8)
                eff_gate_id = gate_id or f"gate_{uuid.uuid4().hex[:16]}"
                payload_hash = compute_gate_payload_hash(
                    node_id=node_id,
                    gate_kind=gate_kind,
                    action_verb=action_verb,
                    criteria_or_payload=criteria_or_payload,
                    nonce=eff_nonce,
                )
                row = {
                    "tenant_id": tenant_id,
                    "gate_id": eff_gate_id,
                    "node_id": node_id,
                    "unlocks_node_id": unlocks_node_id,
                    "gate_kind": gate_kind,
                    "action_verb": action_verb,
                    "criteria_or_payload_json": canonical_json(criteria_or_payload),
                    "nonce": eff_nonce,
                    "payload_hash": payload_hash,
                    "status": "STAGED",
                    "auto_pass_on_source_done": 1 if auto_pass_on_source_done else 0,
                    "staged_by": principal.effective_author_id,
                    "approved_by": None,
                    "approval_sig": None,
                    "created_at": utc_now_iso(),
                    "resolved_at": None,
                }
                if not self.storage.put(tenant_id, "gates", row, expected_version=-1):
                    raise ValidationError(f"Gate {eff_gate_id!r} already exists")
                return self._row_to_gate_view(row)

        if not gate_id:
            raise ValidationError(f"op={op!r} requires gate_id")

        with self.storage.transaction(tenant_id):
            gate_row = self.storage.get_one(tenant_id, "gates", {"gate_id": gate_id})
            if gate_row is None:
                raise NotFoundError(f"Gate {gate_id!r} not found")

            chain = self._get_ancestor_chain(tenant_id, gate_row["node_id"])
            self._assert_chain_access(chain, principal.allowed_roots)

            if op == "approve":
                if principal.role != "owner":
                    raise PermissionDeniedError("Only owner role can approve gates")
                if gate_row["status"] != "STAGED":
                    raise PreconditionFailedError(
                        f"Gate {gate_id!r} cannot be approved from status {gate_row['status']!r}"
                    )
                approver_record = self.storage.get_one(
                    tenant_id, "principals", {"actor_id": principal.actor_id}
                )
                pubkey = (
                    approver_record["ed25519_pubkey"]
                    if approver_record and approver_record.get("ed25519_pubkey")
                    else principal.ed25519_pubkey
                )
                policy = self.get_workspace_policy(tenant_id)
                if policy.get("require_signed_approvals") and not pubkey:
                    raise PermissionDeniedError(
                        "Workspace policy requires an Ed25519 signing key for gate approval",
                        code="SIGNATURE_REQUIRED",
                    )
                if pubkey or policy.get("require_signed_approvals"):
                    msg = f"{gate_id}:{gate_row['payload_hash']}".encode("utf-8")
                    if not approval_sig or not pubkey or not verify_ed25519_signature(
                        pubkey, msg, approval_sig
                    ):
                        raise PermissionDeniedError(
                            "Detached Ed25519 signature verification failed for gate approval",
                            code="INVALID_GATE_SIGNATURE",
                        )
                updated = {
                    **gate_row,
                    "status": "APPROVED",
                    "approved_by": principal.actor_id,
                    "approval_sig": approval_sig,
                }
                self.storage.put(tenant_id, "gates", updated)
                return self._row_to_gate_view(updated)

            if op == "reject":
                if principal.role not in ("owner", "operator"):
                    raise PermissionDeniedError("Only owner or operator can reject gates")
                if gate_row["status"] not in ("STAGED", "APPROVED"):
                    raise PreconditionFailedError(
                        f"Gate {gate_id!r} is already resolved ({gate_row['status']})"
                    )
                updated = {
                    **gate_row,
                    "status": "REJECTED",
                    "resolved_at": utc_now_iso(),
                }
                self.storage.put(tenant_id, "gates", updated)
                return self._row_to_gate_view(updated)

            if op in ("execute", "pass"):
                if op == "execute" and gate_row["gate_kind"] != "action":
                    raise ValidationError("op='execute' is only valid for action gates")
                if op == "pass" and gate_row["gate_kind"] != "stage":
                    raise ValidationError("op='pass' is only valid for stage gates")
                if op == "pass" and principal.role not in ("owner", "operator"):
                    raise PermissionDeniedError("Only owner or operator can pass stage gates")

                if gate_row["action_verb"] == "release":
                    release = self.check_release(principal, node_id=gate_row["node_id"])
                    if not release["releasable"]:
                        raise PreconditionFailedError(
                            "Release blocked until every planned run is logged, including failed runs",
                            code="RELEASE_RUNS_INCOMPLETE",
                            details=release,
                        )

                if gate_row["status"] == "STAGED":
                    raise PreconditionFailedError(
                        f"Gate {gate_id!r} must be APPROVED before {op}",
                        code="GATE_NOT_APPROVED",
                    )
                if gate_row["status"] != "APPROVED":
                    raise PreconditionFailedError(
                        f"Gate {gate_id!r} is already {gate_row['status']} (single-use consumption)",
                        code="GATE_ALREADY_CONSUMED",
                    )
                if criteria_or_payload is None or not isinstance(criteria_or_payload, dict):
                    raise ValidationError(
                        f"op={op!r} requires live criteria_or_payload for payload_hash verification"
                    )

                live_hash = compute_gate_payload_hash(
                    node_id=node_id or gate_row["node_id"],
                    gate_kind=gate_row["gate_kind"],
                    action_verb=action_verb or gate_row["action_verb"],
                    criteria_or_payload=criteria_or_payload,
                    nonce=nonce if nonce is not None else gate_row["nonce"],
                )
                if live_hash != gate_row["payload_hash"]:
                    raise PreconditionFailedError(
                        f"Gate {gate_id!r} payload hash mismatch: live payload differs from approved payload",
                        code="GATE_PAYLOAD_MISMATCH",
                    )

                target_status = "EXECUTED" if op == "execute" else "PASSED"
                resolved_at = utc_now_iso()
                updated = {
                    **gate_row,
                    "status": target_status,
                    "resolved_at": resolved_at,
                }
                self.storage.put(tenant_id, "gates", updated)

                source_node = chain[-1]
                self._execute_commit(
                    principal=principal,
                    author_id=principal.effective_author_id,
                    node_id=gate_row["node_id"],
                    expected_version=int(source_node["version"]),
                    kind="gate_receipt",
                    summary=f"Gate {gate_id} ({gate_row['action_verb']}) {target_status}",
                    patch={
                        "last_gate_id": gate_id,
                        "last_gate_verb": gate_row["action_verb"],
                        "last_gate_status": target_status,
                    },
                    status=None,
                    ack_contracts={},
                    internal_gate_receipt=True,
                )
                return self._row_to_gate_view(updated)

            raise ValidationError(f"Unsupported gate op: {op!r}")

    # ------------------------------------------------------------------
    # Deterministic SITREP & Full-Text Step Search
    # ------------------------------------------------------------------

    def sitrep(self, principal: Principal, *, node_id: str) -> dict[str, Any]:
        """Render a 100% deterministic zero-LLM DONE / DECIDE / NEXT / BLOCKED / DEAD_ENDS brief."""
        tenant_id = principal.tenant_id
        open_view = self.open_node(principal, node_id=node_id)
        node = open_view.node

        # Recent non-dead_end commits for DONE
        recent_commits = self.storage.query(
            tenant_id,
            "commits",
            filters={"node_id": node_id},
            order_by=[("node_version", "DESC")],
            limit=5,
        )
        recent_commits.reverse()
        done_items = [
            f"[v{c['node_version']} {c['kind']}] {c['summary']} ({c['author_id']})"
            for c in recent_commits
            if c["kind"] != "dead_end"
        ]

        # DECIDE: STAGED gates, PENDING proposals, STALE contracts
        decide_items: list[str] = []
        for bc in open_view.bound_contracts:
            if bc.is_stale:
                decide_items.append(
                    f"Reconcile stale contract {bc.contract_id} (acked v{bc.acked_version} < current v{bc.current_version})"
                )
        for g in open_view.stage_gates:
            if g.node_id == node_id and g.status == "STAGED":
                decide_items.append(
                    f"Approve or reject staged {g.gate_kind} gate {g.gate_id} ({g.action_verb})"
                )
        pending_props = self.storage.query(
            tenant_id,
            "proposals",
            filters={"node_id": node_id, "status": "PENDING"},
            order_by=[("created_at", "ASC")],
        )
        for p in pending_props:
            decide_items.append(
                f"Review proposal {p['proposal_id']} from {p['proposer_id']}: {p['summary']}"
            )

        # NEXT: next_action + APPROVED gates ready for execution/pass
        next_items: list[str] = []
        if node.state.get("next_action"):
            next_items.append(str(node.state["next_action"]))
        for g in open_view.stage_gates:
            if g.node_id == node_id and g.status == "APPROVED":
                op_label = "Execute" if g.gate_kind == "action" else "Pass"
                next_items.append(f"{op_label} approved gate {g.gate_id} ({g.action_verb})")

        # BLOCKED: blocked status, blocked_on state field, unpassed upstream stage gates
        blocked_items: list[str] = []
        if node.status == "blocked":
            blocked_items.append(f"Node status is blocked (owner: {node.owner_id})")
        if node.state.get("blocked_on"):
            blocked_items.append(f"Blocked on: {node.state['blocked_on']}")
        for g in open_view.stage_gates:
            if g.gate_kind == "stage" and g.unlocks_node_id is not None and g.node_id != node_id and g.status != "PASSED":
                blocked_items.append(
                    f"Upstream stage-gate {g.gate_id} ({g.action_verb} on {g.node_id}) is {g.status}"
                )

        # DEAD_ENDS: all pinned dead_end commits
        dead_end_items = [
            f"[v{c.node_version}] {c.summary}"
            for c in open_view.pinned_memory
            if c.kind == "dead_end"
        ]

        sections = {
            "DONE": done_items,
            "DECIDE": decide_items,
            "NEXT": next_items,
            "BLOCKED": blocked_items,
            "DEAD_ENDS": dead_end_items,
        }

        md_lines = [
            f"# SITREP: {node.title} (`{node.node_id}`)",
            f"Status: `{node.status}` | Version: `{node.version}` | Owner: `{node.owner_id}` | Exploratory: `{node.exploratory}`",
            "",
        ]
        for header, items in sections.items():
            md_lines.append(f"## {header}")
            if items:
                for item in items:
                    md_lines.append(f"- {item}")
            else:
                md_lines.append("- None.")
            md_lines.append("")

        return {
            "node_id": node.node_id,
            "title": node.title,
            "status": node.status,
            "version": node.version,
            "exploratory": node.exploratory,
            "sections": sections,
            "markdown": "\n".join(md_lines).strip() + "\n",
        }

    def search_history(
        self,
        principal: Principal,
        *,
        node_id: str,
        query: str,
        limit: int = 10,
    ) -> list[CommitEntry]:
        """FTS search across historical 'step' commits scoped to node_id and its accessible subtree."""
        if not query.strip():
            return []
        if limit < 1 or limit > 100:
            raise ValidationError("limit must be between 1 and 100")

        tenant_id = principal.tenant_id
        all_nodes = self.storage.query(tenant_id, "nodes")
        if node_id == "*":
            accessible = self._filter_accessible_nodes(all_nodes, principal.allowed_roots)
            target_ids = [n["node_id"] for n in accessible]
        else:
            chain = self._get_ancestor_chain(tenant_id, node_id)
            self._assert_chain_access(chain, principal.allowed_roots)
            # Include node_id and any descendants
            children_map: dict[str, list[str]] = {}
            for n in all_nodes:
                if n["parent_id"] is not None:
                    children_map.setdefault(n["parent_id"], []).append(n["node_id"])
            target_ids = []
            stack = [node_id]
            while stack:
                cur = stack.pop()
                target_ids.append(cur)
                stack.extend(children_map.get(cur, []))

        rows = self.storage.search_steps(
            tenant_id, node_ids=sorted(set(target_ids)), query=query, limit=limit
        )
        return [self._row_to_commit_entry(r) for r in rows]

    # ------------------------------------------------------------------
    # Integrity Doctor
    # ------------------------------------------------------------------

    def _write_genesis_commit(self, principal: Principal, node_row: dict[str, Any]) -> None:
        tenant_id = principal.tenant_id
        patch = {
            "title": node_row["title"],
            "parent_id": node_row["parent_id"],
            "owner_id": node_row["owner_id"],
            "tags": json.loads(node_row["tags_json"]),
            "promise": json.loads(node_row["promise_json"]),
            "state": json.loads(node_row["state_json"]),
            "status": node_row["status"],
            "exploratory": bool(node_row["exploratory"]),
        }
        patch_json = canonical_json(patch)
        created_at = node_row["created_at"]
        event_hash = compute_commit_hash(
            tenant_id=tenant_id,
            node_id=node_row["node_id"],
            node_version=0,
            prev_hash="",
            actor_id=principal.actor_id,
            author_id=principal.effective_author_id,
            kind="genesis",
            summary=f"Created node {node_row['node_id']}",
            patch_json=patch_json,
            created_at=created_at,
        )
        self.storage.put(
            tenant_id,
            "commits",
            {
                "commit_id": f"cmt_{uuid.uuid4().hex[:16]}",
                "tenant_id": tenant_id,
                "node_id": node_row["node_id"],
                "node_version": 0,
                "actor_id": principal.actor_id,
                "author_id": principal.effective_author_id,
                "kind": "genesis",
                "summary": f"Created node {node_row['node_id']}",
                "patch_json": patch_json,
                "prev_hash": "",
                "event_hash": event_hash,
                "created_at": created_at,
                "reason": "",
            },
        )

    def get_workspace_policy(self, tenant_id: str) -> dict[str, Any]:
        self.storage.init_tenant(tenant_id)
        row = self.storage.get_one(tenant_id, "workspace_policy", {"tenant_id": tenant_id})
        if row is None:
            return {
                "tenant_id": tenant_id,
                "require_signed_approvals": False,
                "require_change_reason": False,
            }
        return {
            "tenant_id": tenant_id,
            "require_signed_approvals": bool(row["require_signed_approvals"]),
            "require_change_reason": bool(row["require_change_reason"]),
            "updated_by": row["updated_by"],
            "updated_at": row["updated_at"],
        }

    def set_workspace_policy(
        self,
        principal: Principal,
        *,
        require_signed_approvals: bool | None = None,
        require_change_reason: bool | None = None,
    ) -> dict[str, Any]:
        if principal.role != "owner":
            raise PermissionDeniedError("Only owner can change workspace policy")
        current = self.get_workspace_policy(principal.tenant_id)
        row = {
            "tenant_id": principal.tenant_id,
            "require_signed_approvals": int(
                current["require_signed_approvals"]
                if require_signed_approvals is None
                else require_signed_approvals
            ),
            "require_change_reason": int(
                current["require_change_reason"]
                if require_change_reason is None
                else require_change_reason
            ),
            "updated_by": principal.actor_id,
            "updated_at": utc_now_iso(),
        }
        self.storage.put(principal.tenant_id, "workspace_policy", row)
        return self.get_workspace_policy(principal.tenant_id)

    def migrate_legacy_ledger(self, tenant_id: str) -> int:
        """Backfill genesis commits for pre-upgrade nodes and rehash their chains."""
        validate_tenant_id(tenant_id)
        self.storage.init_tenant(tenant_id)
        migrated = 0
        nodes = self.storage.query(tenant_id, "nodes")
        for node in nodes:
            commits = self.storage.query(
                tenant_id,
                "commits",
                filters={"node_id": node["node_id"]},
                order_by=[("node_version", "ASC")],
            )
            if commits and int(commits[0]["node_version"]) == 0 and commits[0]["kind"] == "genesis":
                continue
            if commits and commits[0]["prev_hash"] not in ("", None):
                # Looks tampered rather than legacy; leave for doctor.
                continue
            self._migrate_one_legacy_node(tenant_id, node, commits)
            migrated += 1
        # Backfill contract version history from current contract rows.
        for contract in self.storage.query(tenant_id, "contracts"):
            existing = self.storage.get_one(
                tenant_id,
                "contract_versions",
                {"contract_id": contract["contract_id"], "version": int(contract["version"])},
            )
            if existing is None:
                self.storage.put(
                    tenant_id,
                    "contract_versions",
                    {
                        "tenant_id": tenant_id,
                        "contract_id": contract["contract_id"],
                        "version": int(contract["version"]),
                        "title": contract["title"],
                        "spec_json": contract["spec_json"],
                        "spec_hash": contract["spec_hash"],
                        "updated_by": contract["updated_by"],
                        "updated_at": contract["updated_at"],
                        "reason": "legacy backfill",
                    },
                )
        return migrated

    def _migrate_one_legacy_node(
        self, tenant_id: str, node: dict[str, Any], commits: list[dict[str, Any]]
    ) -> None:
        patch = {
            "legacy_baseline": True,
            "baseline_version": int(node["version"]),
            "title": node["title"],
            "parent_id": node["parent_id"],
            "owner_id": node["owner_id"],
            "tags": json.loads(node["tags_json"]),
            "promise": json.loads(node["promise_json"]),
            "state": json.loads(node["state_json"]),
            "status": node["status"],
            "exploratory": bool(node["exploratory"]),
        }
        patch_json = canonical_json(patch)
        created_at = node["created_at"]
        actor = node["owner_id"]
        event_hash = compute_commit_hash(
            tenant_id=tenant_id,
            node_id=node["node_id"],
            node_version=0,
            prev_hash="",
            actor_id=actor,
            author_id=actor,
            kind="genesis",
            summary=f"Legacy genesis baseline for {node['node_id']}",
            patch_json=patch_json,
            created_at=created_at,
        )
        # Append-only triggers block UPDATE; drop them for this controlled rehash.
        self._without_append_only_triggers(tenant_id, lambda: None)
        genesis_row = {
            "commit_id": f"cmt_{uuid.uuid4().hex[:16]}",
            "tenant_id": tenant_id,
            "node_id": node["node_id"],
            "node_version": 0,
            "actor_id": actor,
            "author_id": actor,
            "kind": "genesis",
            "summary": f"Legacy genesis baseline for {node['node_id']}",
            "patch_json": patch_json,
            "prev_hash": "",
            "event_hash": event_hash,
            "created_at": created_at,
            "reason": "",
        }

        def _write() -> None:
            self.storage.put(tenant_id, "commits", genesis_row)
            prev = event_hash
            for c in commits:
                new_hash = compute_commit_hash(
                    tenant_id=c["tenant_id"],
                    node_id=c["node_id"],
                    node_version=int(c["node_version"]),
                    prev_hash=prev,
                    actor_id=c["actor_id"],
                    author_id=c["author_id"],
                    kind=c["kind"],
                    summary=c["summary"],
                    patch_json=c["patch_json"],
                    created_at=c["created_at"],
                    reason=c.get("reason") or "",
                )
                self._rewrite_commit_hashes(tenant_id, c["commit_id"], prev, new_hash)
                prev = new_hash

        self._without_append_only_triggers(tenant_id, _write)

    def _rewrite_commit_hashes(
        self, tenant_id: str, commit_id: str, prev_hash: str, event_hash: str
    ) -> None:
        storage = self.storage
        if hasattr(storage, "_db_path"):
            conn = storage._open_conn(storage._db_path(tenant_id))
            try:
                conn.execute(
                    "UPDATE commits SET prev_hash = ?, event_hash = ? WHERE commit_id = ?",
                    (prev_hash, event_hash, commit_id),
                )
            finally:
                conn.close()
            return
        # Postgres path
        with storage.transaction(tenant_id):
            tx_map = storage._active_tx.get()
            conn = tx_map[tenant_id].conn
            conn.execute(
                "UPDATE commits SET prev_hash = %s, event_hash = %s WHERE commit_id = %s",
                (prev_hash, event_hash, commit_id),
            )

    def _without_append_only_triggers(self, tenant_id: str, fn) -> None:
        storage = self.storage
        from spineos.storage.base import APPEND_ONLY_TABLES
        from spineos.storage.migrate import apply_postgres_migrations, apply_sqlite_migrations

        if hasattr(storage, "_db_path"):
            conn = storage._open_conn(storage._db_path(tenant_id))
            try:
                for table in APPEND_ONLY_TABLES:
                    conn.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_update")
                    conn.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_delete")
                fn()
                apply_sqlite_migrations(conn)
            finally:
                conn.close()
            return
        with storage.transaction(tenant_id):
            tx_map = storage._active_tx.get()
            conn = tx_map[tenant_id].conn
            for table in APPEND_ONLY_TABLES:
                conn.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_update ON {table}")
                conn.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_delete ON {table}")
            fn()
            apply_postgres_migrations(conn)

    def node_history(
        self,
        principal: Principal,
        *,
        node_id: str,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        chain = self._get_ancestor_chain(principal.tenant_id, node_id)
        self._assert_chain_access(chain, principal.allowed_roots)
        rows = self.storage.query(
            principal.tenant_id,
            "commits",
            filters={"node_id": node_id},
            order_by=[("node_version", "ASC")],
        )
        sliced = rows[offset : offset + max(1, min(limit, 1000))]
        runs = self.storage.query(
            principal.tenant_id,
            "run_records",
            filters={"node_id": node_id},
            order_by=[("created_at", "ASC")],
        )
        return {
            "node_id": node_id,
            "version": int(chain[-1]["version"]),
            "total_commits": len(rows),
            "offset": offset,
            "commits": [self._row_to_commit_entry(r).model_dump() for r in sliced],
            "runs": [
                {
                    "run_id": r["run_id"],
                    "outcome": r["outcome"],
                    "record_sha256": r["record_sha256"],
                    "created_at": r["created_at"],
                }
                for r in runs
            ],
        }

    def check_release(self, principal: Principal, *, node_id: str) -> dict[str, Any]:
        view = self.open_node(principal, node_id=node_id)
        planned = view.node.state.get("planned_run_ids") or []
        if not isinstance(planned, list):
            raise ValidationError("planned_run_ids must be a list of run ids")
        missing: list[str] = []
        logged: list[dict[str, Any]] = []
        for run_id in planned:
            row = self.storage.get_one(
                principal.tenant_id, "run_records", {"run_id": str(run_id)}
            )
            if row is None:
                missing.append(str(run_id))
            else:
                logged.append(
                    {
                        "run_id": row["run_id"],
                        "outcome": row["outcome"],
                        "record_sha256": row["record_sha256"],
                    }
                )
        return {
            "node_id": node_id,
            "releasable": len(missing) == 0 and len(planned) > 0,
            "planned_run_ids": planned,
            "logged": logged,
            "missing_run_ids": missing,
        }

    def doctor(self, tenant_id: str, principal: Principal | None = None) -> DoctorReport:
        """Audit cryptographic hash chains, folded state parity, contracts, gates, and rule caps."""
        validate_tenant_id(tenant_id)
        self.storage.init_tenant(tenant_id)
        issues: list[DoctorIssue] = []

        nodes = self.storage.query(tenant_id, "nodes", order_by=[("node_id", "ASC")])
        if principal is not None:
            nodes = self._filter_accessible_nodes(nodes, principal.allowed_roots)
        allowed_ids = {n["node_id"] for n in nodes}
        commits = self.storage.query(
            tenant_id, "commits", order_by=[("node_id", "ASC"), ("node_version", "ASC")]
        )
        if principal is not None and "*" not in principal.allowed_roots:
            commits = [c for c in commits if c["node_id"] in allowed_ids]
        contracts = self.storage.query(tenant_id, "contracts", order_by=[("contract_id", "ASC")])
        gates = self.storage.query(tenant_id, "gates", order_by=[("gate_id", "ASC")])
        rules = self.storage.query(tenant_id, "rules", order_by=[("rule_id", "ASC")])
        principals = {
            p["actor_id"]: p for p in self.storage.query(tenant_id, "principals")
        }

        # 1. Kernel rule cap check
        active_kernels = [r for r in rules if r["tier"] == "kernel" and int(r["active"]) == 1]
        if len(active_kernels) > MAX_KERNEL_RULES:
            issues.append(
                DoctorIssue(
                    code="KERNEL_RULE_CAP_EXCEEDED",
                    table="rules",
                    record_id="*",
                    message=f"Found {len(active_kernels)} active kernel rules (max {MAX_KERNEL_RULES})",
                )
            )

        # 2. Contract spec hash check
        for c in contracts:
            try:
                spec_obj = json.loads(c["spec_json"])
                if canonical_json(spec_obj) != c["spec_json"]:
                    issues.append(
                        DoctorIssue(
                            code="NON_CANONICAL_JSON",
                            table="contracts",
                            record_id=c["contract_id"],
                            message="Contract spec_json is not canonical sorted-key JSON",
                        )
                    )
                expected_hash = compute_spec_hash(spec_obj)
                if expected_hash != c["spec_hash"]:
                    issues.append(
                        DoctorIssue(
                            code="CONTRACT_HASH_MISMATCH",
                            table="contracts",
                            record_id=c["contract_id"],
                            message=f"spec_hash mismatch: expected {expected_hash}, got {c['spec_hash']}",
                        )
                    )
            except Exception as exc:
                issues.append(
                    DoctorIssue(
                        code="INVALID_CONTRACT_JSON",
                        table="contracts",
                        record_id=c["contract_id"],
                        message=str(exc),
                    )
                )

        # 3. Gate payload hash & Ed25519 signature verification
        for g in gates:
            try:
                crit = json.loads(g["criteria_or_payload_json"])
                expected_ghash = compute_gate_payload_hash(
                    node_id=g["node_id"],
                    gate_kind=g["gate_kind"],
                    action_verb=g["action_verb"],
                    criteria_or_payload=crit,
                    nonce=g["nonce"],
                )
                if expected_ghash != g["payload_hash"]:
                    issues.append(
                        DoctorIssue(
                            code="GATE_HASH_MISMATCH",
                            table="gates",
                            record_id=g["gate_id"],
                            message="Gate payload_hash does not match criteria_or_payload",
                        )
                    )
                if g["approved_by"]:
                    approver = principals.get(g["approved_by"])
                    if approver and approver.get("ed25519_pubkey"):
                        msg = f"{g['gate_id']}:{g['payload_hash']}".encode("utf-8")
                        if not g.get("approval_sig") or not verify_ed25519_signature(
                            approver["ed25519_pubkey"], msg, g["approval_sig"]
                        ):
                            issues.append(
                                DoctorIssue(
                                    code="GATE_INVALID_SIGNATURE",
                                    table="gates",
                                    record_id=g["gate_id"],
                                    message="Invalid or missing Ed25519 approval signature",
                                )
                            )
            except Exception as exc:
                issues.append(
                    DoctorIssue(
                        code="INVALID_GATE_RECORD",
                        table="gates",
                        record_id=g["gate_id"],
                        message=str(exc),
                    )
                )

        # 4. Node hierarchy, commit hash chain, and materialized state parity
        node_map = {n["node_id"]: n for n in nodes}
        commits_by_node: dict[str, list[dict[str, Any]]] = {n["node_id"]: [] for n in nodes}
        for c in commits:
            nid = c["node_id"]
            if nid not in commits_by_node:
                issues.append(
                    DoctorIssue(
                        code="ORPHAN_COMMIT",
                        table="commits",
                        record_id=c["commit_id"],
                        message=f"Commit references missing node {nid!r}",
                    )
                )
            else:
                commits_by_node[nid].append(c)

        for n in nodes:
            nid = n["node_id"]
            # Check cycle / parent existence
            seen: set[str] = {nid}
            cur_parent = n["parent_id"]
            while cur_parent is not None:
                if cur_parent in seen:
                    issues.append(
                        DoctorIssue(
                            code="NODE_CYCLE",
                            table="nodes",
                            record_id=nid,
                            message="Cycle detected in node parent_id hierarchy",
                        )
                    )
                    break
                if cur_parent not in node_map:
                    issues.append(
                        DoctorIssue(
                            code="MISSING_PARENT",
                            table="nodes",
                            record_id=nid,
                            message=f"Missing parent_id {cur_parent!r}",
                        )
                    )
                    break
                seen.add(cur_parent)
                cur_parent = node_map[cur_parent]["parent_id"]

            node_state = json.loads(n["state_json"])
            node_promise = json.loads(n["promise_json"])
            if n["status"] not in TERMINAL_STATUSES:
                na = node_state.get("next_action")
                if not isinstance(na, str) or not na.strip():
                    issues.append(
                        DoctorIssue(
                            code="MISSING_NEXT_ACTION",
                            table="nodes",
                            record_id=nid,
                            message="Non-terminal node lacks non-empty next_action in state_json",
                        )
                    )

            node_commits = commits_by_node[nid]
            expected_count = int(n["version"]) + 1
            if len(node_commits) != expected_count:
                issues.append(
                    DoctorIssue(
                        code="NODE_VERSION_COUNT_MISMATCH",
                        table="nodes",
                        record_id=nid,
                        message=(
                            f"Node version is {n['version']} but found {len(node_commits)} commits "
                            f"(expected {expected_count} including genesis)"
                        ),
                    )
                )
            if not node_commits or node_commits[0]["kind"] != "genesis" or int(node_commits[0]["node_version"]) != 0:
                issues.append(
                    DoctorIssue(
                        code="MISSING_GENESIS",
                        table="nodes",
                        record_id=nid,
                        message="Node is missing a version-0 genesis commit covering creation values",
                    )
                )

            expected_prev = ""
            folded_state_deltas: dict[str, Any] = {}
            folded_promise_deltas: dict[str, Any] = {}
            folded_tags: list[str] | None = None
            genesis_baseline = False
            baseline_version = 0

            for idx, c in enumerate(node_commits, start=0):
                c_ver = int(c["node_version"])
                if c_ver != idx:
                    issues.append(
                        DoctorIssue(
                            code="COMMIT_SEQUENCE_GAP",
                            table="commits",
                            record_id=c["commit_id"],
                            message=f"Expected node_version {idx}, got {c_ver}",
                        )
                    )
                if c["prev_hash"] != expected_prev:
                    issues.append(
                        DoctorIssue(
                            code="COMMIT_PREV_HASH_BROKEN",
                            table="commits",
                            record_id=c["commit_id"],
                            message=f"Broken prev_hash chain at {nid} v{c_ver}",
                        )
                    )
                if c["kind"] in SUMMARY_CAPPED_KINDS and len(c["summary"]) > MAX_PINNED_SUMMARY_CHARS:
                    issues.append(
                        DoctorIssue(
                            code="PINNED_SUMMARY_TOO_LONG",
                            table="commits",
                            record_id=c["commit_id"],
                            message=f"{c['kind']} summary exceeds {MAX_PINNED_SUMMARY_CHARS} chars",
                        )
                    )

                try:
                    c_patch = json.loads(c["patch_json"])
                    if ensure_canonical_json_str(c["patch_json"]) != c["patch_json"]:
                        issues.append(
                            DoctorIssue(
                                code="NON_CANONICAL_COMMIT_PATCH",
                                table="commits",
                                record_id=c["commit_id"],
                                message="Commit patch_json is not canonical JSON",
                            )
                        )
                    recomputed = compute_commit_hash(
                        tenant_id=c["tenant_id"],
                        node_id=c["node_id"],
                        node_version=c_ver,
                        prev_hash=c["prev_hash"],
                        actor_id=c["actor_id"],
                        author_id=c["author_id"],
                        kind=c["kind"],
                        summary=c["summary"],
                        patch_json=c["patch_json"],
                        created_at=c["created_at"],
                        reason=c.get("reason") or "",
                    )
                    if recomputed != c["event_hash"]:
                        issues.append(
                            DoctorIssue(
                                code="COMMIT_HASH_TAMPERED",
                                table="commits",
                                record_id=c["commit_id"],
                                message=f"event_hash mismatch at {nid} v{c_ver}",
                            )
                        )
                    if c["kind"] == "genesis":
                        genesis_baseline = bool(c_patch.get("legacy_baseline"))
                        baseline_version = int(c_patch.get("baseline_version") or 0)
                        if isinstance(c_patch.get("promise"), dict):
                            folded_promise_deltas = dict(c_patch["promise"])
                        if isinstance(c_patch.get("state"), dict):
                            folded_state_deltas = dict(c_patch["state"])
                        if isinstance(c_patch.get("tags"), list):
                            folded_tags = list(c_patch["tags"])
                    elif genesis_baseline and c_ver <= baseline_version:
                        pass
                    elif c["kind"] == "promise_amend":
                        if "promise" in c_patch and isinstance(c_patch["promise"], dict):
                            folded_promise_deltas.update(c_patch["promise"])
                            for pk, pv in c_patch.items():
                                if pk not in ("promise", "_tags"):
                                    folded_state_deltas[pk] = pv
                        else:
                            folded_promise_deltas.update(
                                {k: v for k, v in c_patch.items() if k != "_tags"}
                            )
                        if isinstance(c_patch.get("_tags"), list):
                            folded_tags = list(c_patch["_tags"])
                    else:
                        for pk, pv in c_patch.items():
                            if pk != "_tags":
                                folded_state_deltas[pk] = pv
                        if isinstance(c_patch.get("_tags"), list):
                            folded_tags = list(c_patch["_tags"])
                except Exception as exc:
                    issues.append(
                        DoctorIssue(
                            code="INVALID_COMMIT_PATCH",
                            table="commits",
                            record_id=c["commit_id"],
                            message=str(exc),
                        )
                    )

                expected_prev = c["event_hash"]

            for k, v in folded_state_deltas.items():
                if node_state.get(k) != v:
                    issues.append(
                        DoctorIssue(
                            code="STATE_FOLD_DRIFT",
                            table="nodes",
                            record_id=nid,
                            message=f"Materialized state_json[{k!r}] != folded commit value",
                        )
                    )
            for k in node_state:
                if k not in folded_state_deltas:
                    issues.append(
                        DoctorIssue(
                            code="STATE_FOLD_DRIFT",
                            table="nodes",
                            record_id=nid,
                            message=f"Materialized state_json[{k!r}] is not covered by the commit chain",
                        )
                    )
            for k, v in folded_promise_deltas.items():
                if node_promise.get(k) != v:
                    issues.append(
                        DoctorIssue(
                            code="PROMISE_FOLD_DRIFT",
                            table="nodes",
                            record_id=nid,
                            message=f"Materialized promise_json[{k!r}] != folded promise value",
                        )
                    )
            for k in node_promise:
                if k not in folded_promise_deltas:
                    issues.append(
                        DoctorIssue(
                            code="PROMISE_FOLD_DRIFT",
                            table="nodes",
                            record_id=nid,
                            message=f"Materialized promise_json[{k!r}] is not covered by the commit chain",
                        )
                    )
            if folded_tags is not None and json.loads(n["tags_json"]) != folded_tags:
                issues.append(
                    DoctorIssue(
                        code="TAGS_FOLD_DRIFT",
                        table="nodes",
                        record_id=nid,
                        message="Materialized tags_json != folded genesis/amend tags",
                    )
                )

        # Run-record hashes and checkpoint signatures
        try:
            run_rows = self.storage.query(tenant_id, "run_records")
        except Exception:
            run_rows = []
        if principal is not None and "*" not in principal.allowed_roots:
            run_rows = [r for r in run_rows if r["node_id"] in allowed_ids]
        for run in run_rows:
            try:
                rec = json.loads(run["record_json"])
                body = {k: v for k, v in rec.items() if k != "integrity"}
                expected = sha256_hex(canonical_json(body))
                if expected != run["record_sha256"]:
                    issues.append(
                        DoctorIssue(
                            code="RUN_HASH_MISMATCH",
                            table="run_records",
                            record_id=run["run_id"],
                            message="Run record SHA-256 does not match canonical body",
                        )
                    )
            except Exception as exc:
                issues.append(
                    DoctorIssue(
                        code="INVALID_RUN_RECORD",
                        table="run_records",
                        record_id=run["run_id"],
                        message=str(exc),
                    )
                )

        try:
            checkpoints = self.storage.query(tenant_id, "checkpoints")
        except Exception:
            checkpoints = []
        if principal is None or "*" in principal.allowed_roots:
            for ckpt in checkpoints:
                if not verify_ed25519_signature(
                    ckpt["pubkey"], ckpt["payload_json"].encode("utf-8"), ckpt["signature"]
                ):
                    issues.append(
                        DoctorIssue(
                            code="CHECKPOINT_INVALID_SIGNATURE",
                            table="checkpoints",
                            record_id=ckpt["checkpoint_id"],
                            message="Checkpoint signature verification failed",
                        )
                    )

        return DoctorReport(
            tenant_id=tenant_id,
            healthy=len(issues) == 0,
            checked_nodes=len(nodes),
            checked_commits=len(commits),
            checked_contracts=len(contracts),
            checked_gates=len(gates),
            checked_rules=len(rules),
            issues=issues,
        )

    # ------------------------------------------------------------------
    # Internal Vertical-Slice & Validation Helpers
    # ------------------------------------------------------------------

    def _get_ancestor_chain(self, tenant_id: str, node_id: str) -> list[dict[str, Any]]:
        """Walk strictly UP parent_id to root, returning [root_row, ..., node_row]."""
        chain: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur_id: str | None = node_id
        while cur_id is not None:
            if cur_id in seen:
                raise ValidationError(f"Cycle detected in node hierarchy at {cur_id!r}")
            seen.add(cur_id)
            row = self.storage.get_one(tenant_id, "nodes", {"node_id": cur_id})
            if row is None:
                if not chain:
                    raise NotFoundError(f"Node {node_id!r} not found")
                raise ValidationError(f"Missing ancestor node {cur_id!r}")
            chain.append(row)
            cur_id = row["parent_id"]
        chain.reverse()
        return chain

    @staticmethod
    def _is_chain_allowed(chain: list[dict[str, Any]], allowed_roots: list[str]) -> bool:
        if "*" in allowed_roots:
            return True
        allowed_set = set(allowed_roots)
        return any(n["node_id"] in allowed_set for n in chain)

    def _assert_chain_access(self, chain: list[dict[str, Any]], allowed_roots: list[str]) -> None:
        if not self._is_chain_allowed(chain, allowed_roots):
            target = chain[-1]["node_id"]
            raise PermissionDeniedError(
                f"Principal does not have subtree access to node {target!r}"
            )

    @staticmethod
    def _filter_accessible_nodes(
        all_nodes: list[dict[str, Any]], allowed_roots: list[str]
    ) -> list[dict[str, Any]]:
        if "*" in allowed_roots:
            return all_nodes
        allowed_set = set(allowed_roots)
        by_id = {n["node_id"]: n for n in all_nodes}
        accessible: list[dict[str, Any]] = []
        for n in all_nodes:
            cur: dict[str, Any] | None = n
            seen: set[str] = set()
            while cur is not None and cur["node_id"] not in seen:
                if cur["node_id"] in allowed_set:
                    accessible.append(n)
                    break
                seen.add(cur["node_id"])
                pid = cur["parent_id"]
                cur = by_id.get(pid) if pid is not None else None
        return accessible

    def _get_bound_contracts(
        self, tenant_id: str, chain: list[dict[str, Any]]
    ) -> list[BoundContractView]:
        ancestor_ids = [n["node_id"] for n in chain]
        bindings = self.storage.query(
            tenant_id,
            "contract_bindings",
            filters={"node_id": ancestor_ids},
            order_by=[("contract_id", "ASC")],
        )
        if not bindings:
            return []
        contract_ids = sorted({b["contract_id"] for b in bindings})
        contracts = {
            c["contract_id"]: c
            for c in self.storage.query(
                tenant_id, "contracts", filters={"contract_id": contract_ids}
            )
        }
        # Preserve ancestor order (if bound on both ancestor and child, include each binding)
        order_index = {nid: idx for idx, nid in enumerate(ancestor_ids)}
        bindings.sort(key=lambda b: (order_index[b["node_id"]], b["contract_id"]))

        views: list[BoundContractView] = []
        for b in bindings:
            c = contracts.get(b["contract_id"])
            if c is None:
                continue
            cur_ver = int(c["version"])
            ack_ver = int(b["acked_version"])
            views.append(
                BoundContractView(
                    contract_id=c["contract_id"],
                    bound_on_node_id=b["node_id"],
                    title=c["title"],
                    current_version=cur_ver,
                    acked_version=ack_ver,
                    is_stale=ack_ver < cur_ver,
                    spec=json.loads(c["spec_json"]),
                    spec_hash=c["spec_hash"],
                )
            )
        return views

    def _apply_contract_acks(
        self,
        *,
        tenant_id: str,
        principal: Principal,
        chain: list[dict[str, Any]],
        bound_views: list[BoundContractView],
        ack_contracts: dict[str, int],
    ) -> None:
        idx_by_id = {n["node_id"]: i for i, n in enumerate(chain)}
        for b in bound_views:
            if b.contract_id not in ack_contracts:
                continue
            ack_ver = int(ack_contracts[b.contract_id])
            if ack_ver != b.current_version:
                continue
            if b.is_stale:
                bound_prefix = chain[: idx_by_id[b.bound_on_node_id] + 1]
                if not self._is_chain_allowed(bound_prefix, principal.allowed_roots):
                    raise PermissionDeniedError(
                        f"Cannot acknowledge ancestor contract binding on {b.bound_on_node_id!r} outside allowed_roots"
                    )
                self.storage.put(
                    tenant_id,
                    "contract_bindings",
                    {
                        "tenant_id": tenant_id,
                        "node_id": b.bound_on_node_id,
                        "contract_id": b.contract_id,
                        "acked_version": ack_ver,
                    },
                )

    def _get_unpassed_upstream_stage_gates(
        self, tenant_id: str, chain: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        ancestor_ids = [n["node_id"] for n in chain]
        stage_gates = self.storage.query(
            tenant_id,
            "gates",
            filters={"unlocks_node_id": ancestor_ids, "gate_kind": "stage"},
            order_by=[("gate_id", "ASC")],
        )
        return [g for g in stage_gates if g["status"] != "PASSED"]

    def _get_inherited_tag_rules(
        self, tenant_id: str, chain: list[dict[str, Any]]
    ) -> list[InheritedRuleView]:
        union_tags: set[str] = set()
        for n in chain:
            union_tags.update(json.loads(n["tags_json"]))
        if not union_tags:
            return []
        rows = self.storage.query(
            tenant_id,
            "rules",
            filters={"tier": "tag", "match_target": sorted(union_tags), "active": 1},
            order_by=[("rule_id", "ASC")],
        )
        return [self._row_to_rule_view(r) for r in rows]

    def _enforce_preconditions(
        self,
        *,
        tenant_id: str,
        chain: list[dict[str, Any]],
        new_state: dict[str, Any],
        new_status: str,
    ) -> None:
        if new_status not in TERMINAL_STATUSES:
            na = new_state.get("next_action")
            if not isinstance(na, str) or not na.strip():
                raise PreconditionFailedError(
                    "Non-terminal node state must include a non-empty 'next_action'"
                )

        kernel_rows = self.storage.query(
            tenant_id,
            "rules",
            filters={"tier": "kernel", "active": 1},
            order_by=[("rule_id", "ASC")],
        )
        tag_views = self._get_inherited_tag_rules(tenant_id, chain)
        all_precond_rules: list[tuple[str, dict[str, Any]]] = []
        for kr in kernel_rows:
            if kr["precondition_json"]:
                all_precond_rules.append((kr["rule_id"], json.loads(kr["precondition_json"])))
        for tv in tag_views:
            if tv.precondition:
                all_precond_rules.append((tv.rule_id, tv.precondition))

        if not all_precond_rules:
            return

        ancestor_ids = [n["node_id"] for n in chain]
        executed_verbs: set[str] | None = None

        for rule_id, precond_dict in all_precond_rules:
            precond = RulePrecondition.model_validate(precond_dict)
            for req_key in precond.required_state_keys:
                val = new_state.get(req_key)
                if val is None or val == "":
                    raise PreconditionFailedError(
                        f"Rule {rule_id!r} precondition failed: missing required state key {req_key!r}",
                        details={"rule_id": rule_id, "missing_state_key": req_key},
                    )
            if precond.requires_executed_gate:
                if executed_verbs is None:
                    gates = self.storage.query(
                        tenant_id,
                        "gates",
                        filters={"node_id": ancestor_ids, "status": ["EXECUTED", "PASSED"]},
                    )
                    executed_verbs = {g["action_verb"] for g in gates}
                if precond.requires_executed_gate not in executed_verbs:
                    raise PreconditionFailedError(
                        f"Rule {rule_id!r} precondition failed: requires executed gate {precond.requires_executed_gate!r}",
                        details={
                            "rule_id": rule_id,
                            "requires_executed_gate": precond.requires_executed_gate,
                        },
                    )

    def _build_open_node_from_chain(
        self, tenant_id: str, chain: list[dict[str, Any]]
    ) -> OpenNodeResponse:
        node_row = chain[-1]
        node_id = node_row["node_id"]
        ancestor_ids = [n["node_id"] for n in chain]

        promise_chain = [
            PromiseChainItem(
                node_id=n["node_id"],
                title=n["title"],
                promise=json.loads(n["promise_json"]),
            )
            for n in chain
        ]
        bound_contracts = self._get_bound_contracts(tenant_id, chain)
        pinned_rows = self.storage.query(
            tenant_id,
            "commits",
            filters={"node_id": node_id, "kind": list(PINNED_COMMIT_KINDS)},
            order_by=[("node_version", "ASC")],
        )
        recent_step_rows = self.storage.query(
            tenant_id,
            "commits",
            filters={"node_id": node_id, "kind": "step"},
            order_by=[("node_version", "DESC")],
            limit=5,
        )
        recent_step_rows.reverse()

        upstream_gates = self.storage.query(
            tenant_id,
            "gates",
            filters={"unlocks_node_id": ancestor_ids, "gate_kind": "stage"},
            order_by=[("created_at", "ASC"), ("gate_id", "ASC")],
        )
        local_gates = self.storage.query(
            tenant_id,
            "gates",
            filters={"node_id": node_id},
            order_by=[("created_at", "ASC"), ("gate_id", "ASC")],
        )
        seen_gids: set[str] = set()
        merged_gates: list[GateView] = []
        for g in [*upstream_gates, *local_gates]:
            if g["gate_id"] not in seen_gids:
                seen_gids.add(g["gate_id"])
                merged_gates.append(self._row_to_gate_view(g))

        inherited_rules = self._get_inherited_tag_rules(tenant_id, chain)

        return OpenNodeResponse(
            promise_chain=promise_chain,
            bound_contracts=bound_contracts,
            node=self._row_to_node_snapshot(node_row),
            pinned_memory=[self._row_to_commit_entry(r) for r in pinned_rows],
            recent_steps=[self._row_to_commit_entry(r) for r in recent_step_rows],
            stage_gates=merged_gates,
            inherited_rules=inherited_rules,
        )

    # ------------------------------------------------------------------
    # Row -> Wire Model Converters
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_node_snapshot(row: dict[str, Any]) -> NodeStateSnapshot:
        return NodeStateSnapshot(
            node_id=row["node_id"],
            parent_id=row["parent_id"],
            title=row["title"],
            owner_id=row["owner_id"],
            tags=json.loads(row["tags_json"]),
            version=int(row["version"]),
            status=row["status"],
            exploratory=bool(row["exploratory"]),
            state=json.loads(row["state_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_commit_entry(row: dict[str, Any]) -> CommitEntry:
        return CommitEntry(
            commit_id=row["commit_id"],
            node_id=row["node_id"],
            node_version=int(row["node_version"]),
            actor_id=row["actor_id"],
            author_id=row["author_id"],
            kind=row["kind"],
            summary=row["summary"],
            patch=json.loads(row["patch_json"]),
            prev_hash=row["prev_hash"],
            event_hash=row["event_hash"],
            created_at=row["created_at"],
            reason=row.get("reason") or "",
        )

    @staticmethod
    def _row_to_gate_view(row: dict[str, Any]) -> GateView:
        return GateView(
            gate_id=row["gate_id"],
            node_id=row["node_id"],
            unlocks_node_id=row["unlocks_node_id"],
            gate_kind=row["gate_kind"],
            action_verb=row["action_verb"],
            criteria_or_payload=json.loads(row["criteria_or_payload_json"]),
            nonce=row["nonce"],
            payload_hash=row["payload_hash"],
            status=row["status"],
            auto_pass_on_source_done=bool(row["auto_pass_on_source_done"]),
            staged_by=row["staged_by"],
            approved_by=row["approved_by"],
            approval_sig=row["approval_sig"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )

    @staticmethod
    def _row_to_rule_view(row: dict[str, Any]) -> InheritedRuleView:
        return InheritedRuleView(
            rule_id=row["rule_id"],
            tier=row["tier"],
            match_target=row["match_target"],
            statement=row["statement"],
            incident_ref=row["incident_ref"],
            precondition=(
                json.loads(row["precondition_json"]) if row["precondition_json"] else None
            ),
        )

    @staticmethod
    def _row_to_proposal_view(row: dict[str, Any]) -> ProposalView:
        return ProposalView(
            proposal_id=row["proposal_id"],
            node_id=row["node_id"],
            base_version=int(row["base_version"]),
            proposer_id=row["proposer_id"],
            kind=row["kind"],
            summary=row["summary"],
            patch=json.loads(row["patch_json"]),
            status=row["status"],
            reviewed_by=row["reviewed_by"],
            promoted_version=(
                int(row["promoted_version"]) if row["promoted_version"] is not None else None
            ),
            created_at=row["created_at"],
        )
