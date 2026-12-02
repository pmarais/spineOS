"""Bearer token authentication, Principal resolution, and On-Behalf-Of delegation."""

from __future__ import annotations

import json
import os
from contextvars import ContextVar

from fastapi import Header

from spineos.hashing import hash_token
from spineos.models import AuthenticationError, PermissionDeniedError, Principal
from spineos.storage.base import StorageBackend

current_principal_var: ContextVar[Principal | None] = ContextVar(
    "spineos_current_principal", default=None
)


class Authenticator:
    """Resolves Bearer tokens and validates X-Spine-Delegated-Actor headers."""

    def __init__(self, storage: StorageBackend):
        self.storage = storage

    def resolve_bearer(
        self,
        authorization: str | None,
        delegated_actor: str | None = None,
    ) -> Principal:
        if not authorization:
            raise AuthenticationError("Missing Authorization Bearer header")

        parts = authorization.strip().split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise AuthenticationError("Authorization header must be 'Bearer <token>'")

        raw_token = parts[1].strip()
        return self.resolve_raw_token(raw_token, delegated_actor=delegated_actor)

    def resolve_raw_token(
        self,
        raw_token: str,
        delegated_actor: str | None = None,
    ) -> Principal:
        if not raw_token or not raw_token.strip():
            raise AuthenticationError("Empty Bearer token")

        tok_hash = hash_token(raw_token.strip())
        row = self.storage.resolve_token(tok_hash)
        if row is None:
            raise AuthenticationError("Invalid or unknown Bearer token")

        clean_delegated: str | None = None
        if delegated_actor is not None and delegated_actor.strip():
            if row["role"] not in ("owner", "operator"):
                raise PermissionDeniedError(
                    "Only owner or operator principals may set X-Spine-Delegated-Actor"
                )
            clean_delegated = delegated_actor.strip()

        return Principal(
            tenant_id=row["tenant_id"],
            actor_id=row["actor_id"],
            role=row["role"],
            allowed_roots=json.loads(row["allowed_roots_json"]),
            ed25519_pubkey=row.get("ed25519_pubkey"),
            delegated_actor_id=clean_delegated,
        )

    def fastapi_dependency(self):
        def _dep(
            authorization: str | None = Header(default=None, alias="Authorization"),
            x_spine_delegated_actor: str | None = Header(
                default=None, alias="X-Spine-Delegated-Actor"
            ),
        ) -> Principal:
            return self.resolve_bearer(
                authorization=authorization,
                delegated_actor=x_spine_delegated_actor,
            )

        return _dep

    def resolve_active_mcp_principal(self) -> Principal:
        """Return request-scoped HTTP MCP Principal, or fall back to stdio env token."""
        ctx_principal = current_principal_var.get()
        if ctx_principal is not None:
            return ctx_principal

        env_token = os.environ.get("SPINE_TOKEN", "").strip()
        if not env_token:
            raise AuthenticationError(
                "No authenticated MCP session principal (missing Bearer header or SPINE_TOKEN)"
            )
        env_delegated = os.environ.get("SPINE_DELEGATED_ACTOR")
        return self.resolve_raw_token(env_token, delegated_actor=env_delegated)
