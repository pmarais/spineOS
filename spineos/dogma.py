"""Project-level Central Dogma (directional workflow & rules of engagement inherited by all tracks)."""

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
    """Read the Central Dogma (directional pipeline & rules of engagement) governing ``node_id``."""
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
    cd = root.promise.get("central_dogma") or {}
    return {
        "project_id": root.node_id,
        "title": root.title,
        "dogma_tag": dogma_tag,
        "promise": root.promise,
        "central_dogma": cd or None,
        "pipeline": cd.get("pipeline", []),
        "rules_of_engagement": cd.get("rules_of_engagement", []),
        "forbidden": cd.get("forbidden", []),
        "invariants": dogma_rules,
        "bound_contracts": [c.model_dump() for c in root_slice.bound_contracts],
    }


def set_dogma(
    engine: SpineEngine,
    principal: Principal,
    *,
    node_id: str,
    pipeline: list[str] | None = None,
    rules_of_engagement: list[str] | None = None,
    forbidden: list[str] | None = None,
    thesis: str | None = None,
    non_goals: list[str] | None = None,
    invariants: list[str] | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    """Amend a project root's Central Dogma (owner-only) and propagate via dogma:<root> tag rules."""
    if principal.role != "owner":
        raise PermissionDeniedError("Only owner principals can amend a project's Central Dogma")
    if not any(
        x is not None
        for x in (pipeline, rules_of_engagement, forbidden, thesis, non_goals, invariants)
    ):
        raise ValidationError(
            "Provide at least one of pipeline, rules_of_engagement, forbidden, thesis, non_goals, or invariants"
        )

    slice_view = engine.open_node(principal, node_id=node_id)
    root_id = slice_view.promise_chain[0].node_id
    if root_id != node_id:
        engine.open_node(principal, node_id=root_id)

    dogma_tag = f"dogma:{root_id}"
    # Ensure dogma:<root_id> tag is attached to the project root so every child track inherits it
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

    fresh = engine.open_node(principal, node_id=root_id)
    current_promise = dict(fresh.promise_chain[0].promise)
    existing_dogma = dict(current_promise.get("central_dogma") or {})

    if pipeline is not None:
        existing_dogma["pipeline"] = [s.strip() for s in pipeline if s.strip()]
    if rules_of_engagement is not None:
        existing_dogma["rules_of_engagement"] = [
            r.strip() for r in rules_of_engagement if r.strip()
        ]
    if forbidden is not None:
        existing_dogma["forbidden"] = [f.strip() for f in forbidden if f.strip()]
    if thesis is not None:
        existing_dogma["thesis"] = thesis.strip()
    if non_goals is not None:
        existing_dogma["non_goals"] = [g.strip() for g in non_goals if g.strip()]
    if invariants is not None:
        existing_dogma["invariants"] = [inv.strip() for inv in invariants if inv.strip()]

    current_promise["central_dogma"] = existing_dogma

    # Propagate pipeline + rules_of_engagement + invariants as project-scoped tag rules
    slug = _safe_rule_slug(root_id)
    propagated_statements: list[str] = []
    if pipeline is not None and existing_dogma.get("pipeline"):
        propagated_statements.append(
            f"Central Dogma Pipeline ({root_id}): " + " -> ".join(existing_dogma["pipeline"])
        )
    if rules_of_engagement is not None:
        propagated_statements.extend(existing_dogma.get("rules_of_engagement", []))
    if invariants is not None:
        propagated_statements.extend(existing_dogma.get("invariants", []))

    for idx, stmt in enumerate(propagated_statements, start=1):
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
    amend_summary = (summary or f"Updated Central Dogma workflow for '{root_id}'").strip()
    engine.commit(
        principal,
        node_id=root_id,
        expected_version=fresh.node.version,
        kind="promise_amend",
        summary=amend_summary,
        patch={"promise": current_promise, "next_action": next_action},
    )

    return get_dogma(engine, principal, node_id=root_id)
