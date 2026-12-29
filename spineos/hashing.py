"""Deterministic canonical JSON serialization, SHA-256 hashing, and Ed25519 verification."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted strictly as YYYY-MM-DDTHH:MM:SSZ."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_utc_iso(ts: str) -> str:
    """Validate or normalize an ISO-8601 timestamp into strict YYYY-MM-DDTHH:MM:SSZ."""
    raw = ts.strip()
    if raw.endswith("Z"):
        dt = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json(obj: Any) -> str:
    """Serialize Python data into deterministic sorted-key compact JSON."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def ensure_canonical_json_str(raw_json: str) -> str:
    """Parse a JSON string and re-emit canonical sorted-key JSON."""
    return canonical_json(json.loads(raw_json))


def sha256_hex(data: str | bytes) -> str:
    """Compute lowercase hex SHA-256 digest."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def hash_token(raw_token: str) -> str:
    """Compute SHA-256 digest of a raw Bearer token."""
    return sha256_hex(raw_token)


def compute_commit_hash(
    *,
    tenant_id: str,
    node_id: str,
    node_version: int,
    prev_hash: str,
    actor_id: str,
    author_id: str,
    kind: str,
    summary: str,
    patch_json: str,
    created_at: str,
    reason: str = "",
) -> str:
    """Compute tamper-evident SHA-256 commit hash over all canonical commit fields.

    ``reason`` is included only when non-empty so historical commits hashed before
    the reason-for-change field was added continue to verify.
    """
    canonical_patch = ensure_canonical_json_str(patch_json)
    payload = {
        "actor_id": actor_id,
        "author_id": author_id,
        "created_at": created_at,
        "kind": kind,
        "node_id": node_id,
        "node_version": int(node_version),
        "patch_json": canonical_patch,
        "prev_hash": prev_hash,
        "summary": summary,
        "tenant_id": tenant_id,
    }
    if reason:
        payload["reason"] = reason
    return sha256_hex(canonical_json(payload))


def compute_spec_hash(spec: dict[str, Any]) -> str:
    """Compute canonical SHA-256 hash of a contract specification."""
    return sha256_hex(canonical_json(spec))


def compute_gate_payload_hash(
    *,
    node_id: str,
    gate_kind: str,
    action_verb: str,
    criteria_or_payload: dict[str, Any],
    nonce: str,
) -> str:
    """Compute canonical SHA-256 hash for an action or epistemic stage gate."""
    payload = {
        "action_verb": action_verb,
        "criteria_or_payload": criteria_or_payload,
        "gate_kind": gate_kind,
        "node_id": node_id,
        "nonce": nonce,
    }
    return sha256_hex(canonical_json(payload))


def _decode_binary_field(encoded: str) -> bytes:
    clean = encoded.strip()
    try:
        if len(clean) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in clean):
            return bytes.fromhex(clean)
    except ValueError:
        pass
    return base64.b64decode(clean, validate=True)


def load_ed25519_pubkey(pubkey_str: str) -> Ed25519PublicKey:
    """Load an Ed25519 public key from PEM, 64-char hex, or base64 raw 32-byte format."""
    clean = pubkey_str.strip()
    if clean.startswith("-----BEGIN"):
        loaded = load_pem_public_key(clean.encode("utf-8"))
        if not isinstance(loaded, Ed25519PublicKey):
            raise ValueError("PEM key is not an Ed25519 public key")
        return loaded
    raw = _decode_binary_field(clean)
    return Ed25519PublicKey.from_public_bytes(raw)


def verify_ed25519_signature(pubkey_str: str, message: bytes, signature_str: str) -> bool:
    """Verify detached Ed25519 signature over message bytes."""
    try:
        pubkey = load_ed25519_pubkey(pubkey_str)
        sig_bytes = _decode_binary_field(signature_str)
        pubkey.verify(sig_bytes, message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False
