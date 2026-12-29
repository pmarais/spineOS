"""Email-based user accounts, personal workspace provisioning, and email sharing."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from spineos.hashing import hash_token
from spineos.models import (
    AuthenticationError,
    PermissionDeniedError,
    Role,
    SpineError,
    ValidationError,
)
from spineos.storage.base import validate_tenant_id
from spineos.storage.migrate import restrict_path, restrict_sqlite_files

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_VALID_ROLES: frozenset[str] = frozenset({"owner", "operator", "agent", "auditor"})

_ACCOUNTS_DDL = (
    """
    CREATE TABLE IF NOT EXISTS users (
        email TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        salt TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_sessions (
        token_sha256 TEXT PRIMARY KEY,
        email TEXT NOT NULL,
        label TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT,
        revoked INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (email) REFERENCES users(email) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workspace_memberships (
        email TEXT NOT NULL,
        tenant_id TEXT NOT NULL,
        role TEXT NOT NULL,
        allowed_roots_json TEXT NOT NULL,
        shared_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (email, tenant_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memberships_tenant
    ON workspace_memberships(tenant_id, email)
    """,
    """
    CREATE TABLE IF NOT EXISTS device_auth_sessions (
        device_id TEXT PRIMARY KEY,
        user_code TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL,
        email TEXT,
        pending_token TEXT,
        pending_token_sha256 TEXT,
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS registration_invites (
        invite_sha256 TEXT PRIMARY KEY,
        email TEXT,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        consumed_at TEXT
    )
    """,
)


SESSION_TTL_SECONDS = 12 * 60 * 60
INVITE_TTL_SECONDS = 7 * 24 * 60 * 60

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_email(email: str) -> str:
    clean = email.strip().lower()
    if not clean or not _EMAIL_RE.match(clean):
        raise ValidationError(f"Invalid email address: {email!r}")
    return clean


def _hash_password(password: str, salt_hex: str) -> str:
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=bytes.fromhex(salt_hex),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return dk.hex()


class AccountStore:
    """SQLite-backed email identity, session token, and workspace sharing registry.

    Stored in ``_accounts.db`` (distinct from per-tenant ``<tenant_id>.db`` ledger files
    so tenant SQLite databases, snapshots, and ``doctor()`` remain 100% isolated).
    """

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        restrict_path(self.data_dir, directory=True)
        self.db_path = self.data_dir / "_accounts.db"
        self._lock = threading.RLock()
        self._init_schema()

    def _open_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        restrict_sqlite_files(self.db_path)
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                for stmt in _ACCOUNTS_DDL:
                    conn.execute(stmt)
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_sessions)").fetchall()}
                if "expires_at" not in cols:
                    conn.execute("ALTER TABLE user_sessions ADD COLUMN expires_at TEXT")
                dcols = {r["name"] for r in conn.execute("PRAGMA table_info(device_auth_sessions)").fetchall()}
                if "pending_token_sha256" not in dcols:
                    conn.execute("ALTER TABLE device_auth_sessions ADD COLUMN pending_token_sha256 TEXT")
                conn.execute("COMMIT")
                restrict_sqlite_files(self.db_path)
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def register_user(
        self,
        *,
        email: str,
        password: str,
        display_name: str | None = None,
        label: str = "default",
    ) -> dict[str, Any]:
        norm_email = normalize_email(email)
        if not password or len(password) < 8:
            raise ValidationError("Password must be at least 8 characters")
        name = (display_name or norm_email.split("@", 1)[0]).strip()
        salt = secrets.token_hex(16)
        pw_hash = _hash_password(password, salt)
        now = _utc_now()
        raw_token = f"spu_{secrets.token_urlsafe(28)}"
        tok_hash = hash_token(raw_token)
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=SESSION_TTL_SECONDS)).isoformat()

        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT email FROM users WHERE email = ?", (norm_email,)
                ).fetchone()
                if existing is not None:
                    raise SpineError(
                        f"User {norm_email!r} is already registered",
                        code="EMAIL_EXISTS",
                        status_code=409,
                    )
                conn.execute(
                    "INSERT INTO users(email, display_name, password_hash, salt, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (norm_email, name, pw_hash, salt, now),
                )
                conn.execute(
                    "INSERT INTO user_sessions(token_sha256, email, label, created_at, expires_at, revoked) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (tok_hash, norm_email, label.strip() or "default", now, expires_at),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        return {
            "email": norm_email,
            "display_name": name,
            "token": raw_token,
            "expires_at": expires_at,
            "workspaces": self.list_user_workspaces(norm_email),
        }

    def login_user(
        self,
        *,
        email: str,
        password: str,
        label: str = "login",
    ) -> dict[str, Any]:
        norm_email = normalize_email(email)
        now = _utc_now()
        raw_token = f"spu_{secrets.token_urlsafe(28)}"
        tok_hash = hash_token(raw_token)
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=SESSION_TTL_SECONDS)).isoformat()

        with self._lock:
            conn = self._open_conn()
            try:
                row = conn.execute(
                    "SELECT email, display_name, password_hash, salt FROM users WHERE email = ?",
                    (norm_email,),
                ).fetchone()
                if row is None:
                    raise AuthenticationError("Invalid email or password")
                candidate = _hash_password(password, row["salt"])
                if not hmac.compare_digest(candidate, row["password_hash"]):
                    raise AuthenticationError("Invalid email or password")

                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO user_sessions(token_sha256, email, label, created_at, expires_at, revoked) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (tok_hash, norm_email, label.strip() or "login", now, expires_at),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

        return {
            "email": norm_email,
            "display_name": row["display_name"],
            "token": raw_token,
            "expires_at": expires_at,
            "workspaces": self.list_user_workspaces(norm_email),
        }

    def resolve_user_token(self, raw_token: str) -> dict[str, Any] | None:
        if not raw_token or not raw_token.startswith("spu_"):
            return None
        tok_hash = hash_token(raw_token.strip())
        with self._lock:
            conn = self._open_conn()
            try:
                row = conn.execute(
                    "SELECT u.email, u.display_name, u.created_at, s.expires_at, s.token_sha256 "
                    "FROM user_sessions s "
                    "JOIN users u ON u.email = s.email "
                    "WHERE s.token_sha256 = ? AND s.revoked = 0 LIMIT 1",
                    (tok_hash,),
                ).fetchone()
                if row is None:
                    return None
                expires_at = row["expires_at"]
                if expires_at:
                    try:
                        exp = datetime.fromisoformat(expires_at)
                        if exp.tzinfo is None:
                            exp = exp.replace(tzinfo=timezone.utc)
                        if exp < datetime.now(timezone.utc):
                            return None
                    except ValueError:
                        return None
                return {
                    "email": row["email"],
                    "display_name": row["display_name"],
                    "created_at": row["created_at"],
                    "expires_at": expires_at,
                    "token_sha256": row["token_sha256"],
                }
            finally:
                conn.close()

    def revoke_user_token(self, raw_token: str) -> bool:
        tok_hash = hash_token(raw_token.strip())
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "UPDATE user_sessions SET revoked = 1 WHERE token_sha256 = ?",
                    (tok_hash,),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def rotate_user_token(self, raw_token: str, *, label: str = "rotated") -> dict[str, Any]:
        user = self.resolve_user_token(raw_token)
        if user is None:
            raise AuthenticationError("Invalid or revoked user session token")
        self.revoke_user_token(raw_token)
        # Issue a fresh session without checking the password again.
        now = _utc_now()
        new_raw = f"spu_{secrets.token_urlsafe(28)}"
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=SESSION_TTL_SECONDS)).isoformat()
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO user_sessions(token_sha256, email, label, created_at, expires_at, revoked) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (hash_token(new_raw), user["email"], label, now, expires_at),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return {
            "email": user["email"],
            "token": new_raw,
            "expires_at": expires_at,
            "workspaces": self.list_user_workspaces(user["email"]),
        }

    def user_count(self) -> int:
        with self._lock:
            conn = self._open_conn()
            try:
                row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
                return int(row["n"])
            finally:
                conn.close()

    def create_invite(self, *, created_by: str, email: str | None = None) -> dict[str, Any]:
        raw = f"spi_{secrets.token_urlsafe(18)}"
        now = datetime.now(timezone.utc)
        expires = now + timedelta(seconds=INVITE_TTL_SECONDS)
        bound = normalize_email(email) if email else None
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO registration_invites"
                    "(invite_sha256, email, created_by, created_at, expires_at, consumed_at) "
                    "VALUES (?, ?, ?, ?, ?, NULL)",
                    (hash_token(raw), bound, created_by, now.isoformat(), expires.isoformat()),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return {"invite_code": raw, "email": bound, "expires_at": expires.isoformat()}

    def consume_invite(self, invite_code: str, email: str) -> None:
        if not invite_code:
            raise PermissionDeniedError("Registration requires a valid invite code")
        digest = hash_token(invite_code.strip())
        norm = normalize_email(email)
        now = datetime.now(timezone.utc)
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT invite_sha256, email, expires_at, consumed_at FROM registration_invites "
                    "WHERE invite_sha256 = ?",
                    (digest,),
                ).fetchone()
                if row is None or row["consumed_at"]:
                    raise PermissionDeniedError("Invalid or already used invite code")
                exp = datetime.fromisoformat(row["expires_at"])
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if exp < now:
                    raise PermissionDeniedError("Invite code has expired")
                if row["email"] and row["email"] != norm:
                    raise PermissionDeniedError("Invite code is bound to a different email")
                conn.execute(
                    "UPDATE registration_invites SET consumed_at = ? WHERE invite_sha256 = ?",
                    (now.isoformat(), digest),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def grant_membership(
        self,
        *,
        email: str,
        tenant_id: str,
        role: Role,
        allowed_roots: list[str] | None = None,
        shared_by: str,
    ) -> dict[str, Any]:
        norm_email = normalize_email(email)
        validate_tenant_id(tenant_id)
        if role not in _VALID_ROLES:
            raise ValidationError(f"Invalid role: {role!r}")
        roots = allowed_roots if allowed_roots else ["*"]
        now = _utc_now()
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO workspace_memberships"
                    "(email, tenant_id, role, allowed_roots_json, shared_by, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(email, tenant_id) DO UPDATE SET "
                    "role=excluded.role, allowed_roots_json=excluded.allowed_roots_json, "
                    "shared_by=excluded.shared_by",
                    (norm_email, tenant_id, role, json.dumps(roots), shared_by, now),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        return {
            "email": norm_email,
            "tenant_id": tenant_id,
            "role": role,
            "allowed_roots": roots,
            "shared_by": shared_by,
            "is_owner": role == "owner" and shared_by == norm_email,
            "created_at": now,
        }

    def revoke_membership(self, *, email: str, tenant_id: str) -> bool:
        norm_email = normalize_email(email)
        validate_tenant_id(tenant_id)
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "DELETE FROM workspace_memberships WHERE email = ? AND tenant_id = ?",
                    (norm_email, tenant_id),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def get_membership(self, *, email: str, tenant_id: str) -> dict[str, Any] | None:
        norm_email = normalize_email(email)
        validate_tenant_id(tenant_id)
        with self._lock:
            conn = self._open_conn()
            try:
                row = conn.execute(
                    "SELECT email, tenant_id, role, allowed_roots_json, shared_by, created_at "
                    "FROM workspace_memberships WHERE email = ? AND tenant_id = ?",
                    (norm_email, tenant_id),
                ).fetchone()
                if row is None:
                    return None
                return {
                    "email": row["email"],
                    "tenant_id": row["tenant_id"],
                    "role": row["role"],
                    "allowed_roots": json.loads(row["allowed_roots_json"]),
                    "shared_by": row["shared_by"],
                    "is_owner": row["role"] == "owner" and row["shared_by"] == row["email"],
                    "created_at": row["created_at"],
                }
            finally:
                conn.close()

    def list_user_workspaces(self, email: str) -> list[dict[str, Any]]:
        norm_email = normalize_email(email)
        with self._lock:
            conn = self._open_conn()
            try:
                rows = conn.execute(
                    "SELECT email, tenant_id, role, allowed_roots_json, shared_by, created_at "
                    "FROM workspace_memberships WHERE email = ? ORDER BY tenant_id ASC",
                    (norm_email,),
                ).fetchall()
                return [
                    {
                        "tenant_id": r["tenant_id"],
                        "role": r["role"],
                        "allowed_roots": json.loads(r["allowed_roots_json"]),
                        "shared_by": r["shared_by"],
                        "ownership": "owned" if r["shared_by"] == norm_email else "shared",
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def list_workspace_members(self, tenant_id: str) -> list[dict[str, Any]]:
        validate_tenant_id(tenant_id)
        with self._lock:
            conn = self._open_conn()
            try:
                rows = conn.execute(
                    "SELECT m.email, u.display_name, m.role, m.allowed_roots_json, "
                    "m.shared_by, m.created_at "
                    "FROM workspace_memberships m "
                    "LEFT JOIN users u ON u.email = m.email "
                    "WHERE m.tenant_id = ? ORDER BY m.email ASC",
                    (tenant_id,),
                ).fetchall()
                return [
                    {
                        "email": r["email"],
                        "display_name": r["display_name"],
                        "registered": r["display_name"] is not None,
                        "role": r["role"],
                        "allowed_roots": json.loads(r["allowed_roots_json"]),
                        "shared_by": r["shared_by"],
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def require_user_membership(
        self, *, email: str, tenant_id: str | None
    ) -> dict[str, Any]:
        workspaces = self.list_user_workspaces(email)
        if not workspaces:
            raise PermissionDeniedError(
                f"User {email!r} has no workspaces yet. Create one via POST /v1/workspaces "
                "or ask an owner to share one with your email."
            )
        if not tenant_id:
            if len(workspaces) == 1:
                only = workspaces[0]
                return {
                    "email": email,
                    "tenant_id": only["tenant_id"],
                    "role": only["role"],
                    "allowed_roots": only["allowed_roots"],
                    "shared_by": only["shared_by"],
                }
            names = ", ".join(w["tenant_id"] for w in workspaces)
            raise ValidationError(
                f"Multiple workspaces available for {email!r} ({names}). "
                "Pass header 'X-Spine-Workspace: <tenant_id>' to select one."
            )
        membership = self.get_membership(email=email, tenant_id=tenant_id)
        if membership is None:
            raise PermissionDeniedError(
                f"User {email!r} does not have access to workspace {tenant_id!r}"
            )
        return membership

    # ------------------------------------------------------------------
    # Single-use browser device-code login (zero passwords in chat)
    # ------------------------------------------------------------------

    def create_device_session(self, *, ttl_seconds: int = 600) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        expires_dt = now_dt + timedelta(seconds=ttl_seconds)
        device_id = f"dev_{secrets.token_urlsafe(24)}"
        p1 = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
        p2 = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
        user_code = f"{p1}-{p2}"

        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO device_auth_sessions"
                    "(device_id, user_code, status, email, pending_token, expires_at, created_at) "
                    "VALUES (?, ?, 'PENDING', NULL, NULL, ?, ?)",
                    (device_id, user_code, expires_dt.isoformat(), now_dt.isoformat()),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        return {
            "device_id": device_id,
            "user_code": user_code,
            "expires_in": ttl_seconds,
            "expires_at": expires_dt.isoformat(),
        }

    def approve_device_session(
        self, *, user_code: str, email: str, raw_token: str
    ) -> dict[str, Any]:
        clean_code = user_code.strip().upper()
        now_dt = datetime.now(timezone.utc)
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT device_id, status, expires_at FROM device_auth_sessions "
                    "WHERE user_code = ?",
                    (clean_code,),
                ).fetchone()
                if row is None:
                    raise ValidationError("Invalid or unknown sign-in code")
                if datetime.fromisoformat(row["expires_at"]) < now_dt:
                    conn.execute(
                        "UPDATE device_auth_sessions SET status='EXPIRED', pending_token=NULL "
                        "WHERE device_id = ?",
                        (row["device_id"],),
                    )
                    conn.execute("COMMIT")
                    raise ValidationError("This sign-in link has expired. Ask your chat for a new one.")
                if row["status"] != "PENDING":
                    raise ValidationError("This sign-in link has already been used.")
                conn.execute(
                    "UPDATE device_auth_sessions SET status='APPROVED', email=?, pending_token=NULL, "
                    "pending_token_sha256=? WHERE device_id = ?",
                    (email, hash_token(raw_token), row["device_id"]),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()
        return {"approved": True, "user_code": clean_code, "email": email}

    def poll_device_session(self, *, device_id: str) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT device_id, user_code, status, email, pending_token, pending_token_sha256, expires_at "
                    "FROM device_auth_sessions WHERE device_id = ?",
                    (device_id,),
                ).fetchone()
                if row is None:
                    raise AuthenticationError("Unknown device sign-in session")
                if row["status"] == "PENDING":
                    if datetime.fromisoformat(row["expires_at"]) < now_dt:
                        conn.execute(
                            "UPDATE device_auth_sessions SET status='EXPIRED' WHERE device_id = ?",
                            (device_id,),
                        )
                        conn.execute("COMMIT")
                        return {"status": "expired"}
                    conn.execute("COMMIT")
                    return {"status": "pending"}
                if row["status"] == "APPROVED" and (row["pending_token_sha256"] or row["pending_token"]):
                    email = row["email"]
                    # Never persist or return a previously stored plaintext token.
                    # Mint a fresh session for the polling client and revoke the browser handoff token.
                    if row["pending_token"]:
                        conn.execute(
                            "UPDATE user_sessions SET revoked = 1 WHERE token_sha256 = ?",
                            (hash_token(row["pending_token"]),),
                        )
                    elif row["pending_token_sha256"]:
                        conn.execute(
                            "UPDATE user_sessions SET revoked = 1 WHERE token_sha256 = ?",
                            (row["pending_token_sha256"],),
                        )
                    new_raw = f"spu_{secrets.token_urlsafe(28)}"
                    expires_at = (
                        datetime.now(timezone.utc) + timedelta(seconds=SESSION_TTL_SECONDS)
                    ).isoformat()
                    conn.execute(
                        "INSERT INTO user_sessions(token_sha256, email, label, created_at, expires_at, revoked) "
                        "VALUES (?, ?, 'device-poll', ?, ?, 0)",
                        (hash_token(new_raw), email, _utc_now(), expires_at),
                    )
                    conn.execute(
                        "UPDATE device_auth_sessions SET status='CONSUMED', pending_token=NULL, "
                        "pending_token_sha256=NULL WHERE device_id = ?",
                        (device_id,),
                    )
                    conn.execute("COMMIT")
                    return {
                        "status": "approved",
                        "email": email,
                        "token": new_raw,
                        "expires_at": expires_at,
                        "workspaces": self.list_user_workspaces(email),
                    }
                conn.execute("COMMIT")
                return {"status": row["status"].lower()}
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()
