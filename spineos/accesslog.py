"""Append-only access log for reads of history, runs, and client packages."""

from __future__ import annotations

import uuid
from typing import Any

from spineos.hashing import canonical_json, utc_now_iso
from spineos.models import Principal
from spineos.storage.base import StorageBackend


def record_access(
    storage: StorageBackend,
    principal: Principal,
    *,
    action: str,
    resource: str,
    detail: dict[str, Any] | None = None,
) -> None:
    storage.init_tenant(principal.tenant_id)
    storage.put(
        principal.tenant_id,
        "access_log",
        {
            "event_id": f"acc_{uuid.uuid4().hex[:16]}",
            "tenant_id": principal.tenant_id,
            "actor_id": principal.actor_id,
            "action": action,
            "resource": resource,
            "detail_json": canonical_json(detail or {}),
            "created_at": utc_now_iso(),
        },
    )
