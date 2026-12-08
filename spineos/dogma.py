"""Project-level Central Dogma helpers (inherited automatically by all child tracks)."""

from __future__ import annotations

import json
import re
from typing import Any

from spineos.engine import SpineEngine
from spineos.models import PermissionDeniedError, Principal, ValidationError


def _safe_rule_slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_").lower() or "project"


def get_dogma(
    engine: SpineEngine,
    principal: Principal,
    *,
    node_id: str,
) -> dict[str, Any]:
    """Read the Central Dogma of the project root governing ``node_id``."""
    slice_view = engine.open_node(principal, node_id=node_id)
    root = slice_view.promise_chain[0]
    root_slice = (
        slice_view
        if root.node_id == node_id
        else engine.open_node(principal, node_id=root.node_id)
    )
    dogma_tag = f"dogma:{root.node_id}"
    dogma_rules = [
        r.model_dump()
        for r in root_slice.inherited_rules
        if r.match_target == dogma_tag
    ]
    return {
        "project_id": root.node_id,
        "title": root.title,
        "dogma_tag": dogma_tag,
        "promise": root.promise,
        "central_dogma": root.promise.get("central_dogma"),
        "invariants": dogma_rules,
        "bound_contracts": [c.model_dump() for c in root_slice.bound_contracts],
    }


def set_dogma(
    engine: SpineEngine,
    principal: Principal,
    *,
    node_id: str,
    thesis: str | None = None,
    non_goals: list[str] | None = None,
    invariants: list[str] | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    """Amend a project root's Central Dogma (owner-only) and propagate via dogma:<root> tag."""
    if principal.role != "owner":
        raise PermissionDeniedError("Only owner principals can amend a project's Central Dogma")
    if not any([thesis, non_goals is not None, invariants is not None]):
        raise ValidationError("Provide at least one of thesis, non_goals, or invariants")

    slice_view = engine.open_node(principal, node_id=node_id)
    root_id = slice_view.promise_chain[0].node_id
    root_slice = (
        slice_view
        if root_id == node_id
        else engine.open_node(principal, node_id=root_id)
    )

    dogma_tag = f"dogma:{root_id}"
    # Ensure dogma:<root_id> tag is attached to the project root so all child tracks inherit it
    with engine.storage.transaction(principal.tenant_id):
        row = engine.storage.get_one(principal.tenant_id, "nodes", {"node_id": root_id})
        if row is not None:
            tags = json.loads(row["tags_json"])
            if dogma_tag not in tags:
                tags.append(dogma_tag)
                updated_row = dict(row)
                updated_row["tags_json"] = json.dumps(tags)
                engine.storage.put(
                    principal.tenant_id,
                    "nodes",
                    updated_row,
                    expected_version=int(row["version"]),
                )

    # Re-open to get exact current version & existing promise
    fresh = engine.open_node(principal, node_id=root_id)
    current_promise = dict(fresh.promise_chain[0].promise)
    existing_dogma = dict(current_promise.get("central_dogma") or {})
    if thesis is not None:
        existing_dogma["thesis"] = thesis.strip()
    if non_goals is not None:
        existing_dogma["non_goals"] = [g.strip() for g in non_goals if g.strip()]
    if invariants is not None:
        existing_dogma["invariants"] = [inv.strip() for inv in invariants if inv.strip()]
    current_promise["central_dogma"] = existing_dogma

    # Upsert project-scoped tag rules so child tracks inherit every invariant in Tier 1 & Tier 2
    if invariants is not None:
        slug = _safe_rule_slug(root_id)
        for idx, stmt in enumerate(existing_dogma["invariants"], start=1):
            engine.upsert_rule(
                principal,
                rule_id=f"dogma_{slug}_{idx:02d}",
                tier="tag",
                match_target=dogma_tag,
                statement=stmt,
                incident_ref=f"central_dogma:{root_id}",
                active=True,
            )

    next_action = fresh.node.state.get("next_action") or f"Execute tracks under {root_id}"
    amend_summary = (summary or f"Updated Central Dogma for project '{root_id}'").strip()
    engine.commit(
        principal,
        node_id=root_id,
        expected_version=fresh.node.version,
        kind="promise_amend",
        summary=amend_summary,
        patch={"promise": current_promise, "next_action": next_action},
    )

    return get_dogma(engine, principal, node_id=root_id)
