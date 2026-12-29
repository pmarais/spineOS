"""Bearer token authentication, email user sessions, Principal resolution, and delegation."""

from __future__ import annotations

import json
import os
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from fastapi import Header

from spineos.hashing import hash_token
from spineos.models import AuthenticationError, PermissionDeniedError, Principal
from spineos.storage.base import StorageBackend

if TYPE_CHECKING:
    from spineos.server.accounts import AccountStore

current_principal_var: ContextVar[Principal | None] = ContextVar(
    "spineos_current_principal", default=None
)


def _extract_bearer(authorization: str | None) -> str:
    if not authorization:
        raise AuthenticationError("Missing Authorization Bearer header")
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthenticationError("Authorization header must be 'Bearer <token>'")
    return parts[1].strip()


class Authenticator:
    """Resolves workspace (spn_) and email-user (spu_) Bearer tokens + delegation headers."""

    def __init__(
        self,
        storage: StorageBackend,
        accounts: AccountStore | None = None,
    ):
        self.storage = storage
        self.accounts = accounts

    def resolve_user(self, authorization: str | None) -> dict[str, Any]:
        """Resolve an email-authenticated user session token (spu_...)."""
        raw_token = _extract_bearer(authorization)
        if self.accounts is None or not raw_token.startswith("spu_"):
            raise AuthenticationError(
                "This endpoint requires an email user session token (spu_...) from /v1/auth/login or /v1/auth/register"
            )
        user = self.accounts.resolve_user_token(raw_token)
        if user is None:
            raise AuthenticationError("Invalid or revoked user session token")
        return user

    def resolve_bearer(
        self,
        authorization: str | None,
        delegated_actor: str | None = None,
        workspace: str | None = None,
    ) -> Principal:
        raw_token = _extract_bearer(authorization)
        return self.resolve_raw_token(
            raw_token,
            delegated_actor=delegated_actor,
            workspace=workspace,
        )

    def resolve_raw_token(
        self,
        raw_token: str,
        delegated_actor: str | None = None,
        workspace: str | None = None,
    ) -> Principal:
        if not raw_token or not raw_token.strip():
            raise AuthenticationError("Empty Bearer token")

        token_str = raw_token.strip()

        # Email user session token (spu_...) resolved via AccountStore + X-Spine-Workspace
        if token_str.startswith("spu_") and self.accounts is not None:
            user = self.accounts.resolve_user_token(token_str)
            if user is None:
                raise AuthenticationError("Invalid or revoked user session token")
            membership = self.accounts.require_user_membership(
                email=user["email"],
                tenant_id=workspace.strip() if workspace and workspace.strip() else None,
            )
            clean_delegated = self._validate_delegated(membership["role"], delegated_actor)
            return Principal(
                tenant_id=membership["tenant_id"],
                actor_id=user["email"],
                role=membership["role"],
                allowed_roots=membership["allowed_roots"],
                ed25519_pubkey=None,
                delegated_actor_id=clean_delegated,
            )

        tok_hash = hash_token(token_str)
        row = self.storage.resolve_token(tok_hash)
        if row is None:
            raise AuthenticationError("Invalid or unknown Bearer token")
        if int(row.get("revoked") or 0) == 1:
            raise AuthenticationError("Bearer token has been revoked")
        expires_at = row.get("expires_at")
        if expires_at:
            from datetime import datetime, timezone

            try:
                exp = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if exp < datetime.now(timezone.utc):
                    raise AuthenticationError("Bearer token has expired")
            except AuthenticationError:
                raise
            except ValueError:
                raise AuthenticationError("Bearer token has an invalid expiry")

        clean_delegated = self._validate_delegated(row["role"], delegated_actor)
        return Principal(
            tenant_id=row["tenant_id"],
            actor_id=row["actor_id"],
            role=row["role"],
            allowed_roots=json.loads(row["allowed_roots_json"]),
            ed25519_pubkey=row.get("ed25519_pubkey"),
            delegated_actor_id=clean_delegated,
        )

    @staticmethod
    def _validate_delegated(role: str, delegated_actor: str | None) -> str | None:
        if delegated_actor is not None and delegated_actor.strip():
            if role not in ("owner", "operator"):
                raise PermissionDeniedError(
                    "Only owner or operator principals may set X-Spine-Delegated-Actor"
                )
            return delegated_actor.strip()
        return None

    def fastapi_dependency(self):
        def _dep(
            authorization: str | None = Header(default=None, alias="Authorization"),
            x_spine_delegated_actor: str | None = Header(
                default=None, alias="X-Spine-Delegated-Actor"
            ),
            x_spine_workspace: str | None = Header(default=None, alias="X-Spine-Workspace"),
        ) -> Principal:
            return self.resolve_bearer(
                authorization=authorization,
                delegated_actor=x_spine_delegated_actor,
                workspace=x_spine_workspace,
            )

        return _dep

    def user_dependency(self):
        def _dep(
            authorization: str | None = Header(default=None, alias="Authorization"),
        ) -> dict[str, Any]:
            return self.resolve_user(authorization=authorization)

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
        env_workspace = os.environ.get("SPINE_WORKSPACE")
        return self.resolve_raw_token(
            env_token,
            delegated_actor=env_delegated,
            workspace=env_workspace,
        )
