"""Signed tenant checkpoints that anchor hash-chain heads outside the live ledger."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from spineos.hashing import canonical_json, sha256_hex, utc_now_iso, verify_ed25519_signature
from spineos.models import Principal, ValidationError
from spineos.storage.base import StorageBackend
from spineos.storage.migrate import restrict_path


def _load_or_create_key(data_dir: Path) -> Ed25519PrivateKey:
    data_dir.mkdir(parents=True, exist_ok=True)
    restrict_path(data_dir, directory=True)
    path = data_dir / "_checkpoint_ed25519.pem"
    if path.exists():
        raw = path.read_bytes()
        from cryptography.hazmat.primitives.serialization import load_pem_private_key

        loaded = load_pem_private_key(raw, password=None)
        if not isinstance(loaded, Ed25519PrivateKey):
            raise ValidationError("Checkpoint key is not Ed25519")
        return loaded
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    path.write_bytes(pem)
    restrict_path(path, directory=False)
    return key


def public_key_hex(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def compute_root_hash(storage: StorageBackend, tenant_id: str) -> tuple[str, dict[str, Any]]:
    nodes = storage.query(tenant_id, "nodes", order_by=[("node_id", "ASC")])
    heads: list[dict[str, Any]] = []
    for node in nodes:
        commits = storage.query(
            tenant_id,
            "commits",
            filters={"node_id": node["node_id"]},
            order_by=[("node_version", "DESC")],
            limit=1,
        )
        heads.append(
            {
                "node_id": node["node_id"],
                "version": int(node["version"]),
                "head_hash": commits[0]["event_hash"] if commits else "",
            }
        )
    runs = storage.query(tenant_id, "run_records", order_by=[("run_id", "ASC")])
    run_heads = [{"run_id": r["run_id"], "record_sha256": r["record_sha256"]} for r in runs]
    payload = {"tenant_id": tenant_id, "nodes": heads, "runs": run_heads}
    return sha256_hex(canonical_json(payload)), payload


class CheckpointService:
    def __init__(self, storage: StorageBackend, data_dir: str | Path):
        self.storage = storage
        self.data_dir = Path(data_dir)
        self._key = _load_or_create_key(self.data_dir)

    def create(self, principal: Principal) -> dict[str, Any]:
        if principal.role not in ("owner", "operator"):
            from spineos.models import PermissionDeniedError

            raise PermissionDeniedError("Only owner or operator can create checkpoints")
        tenant_id = principal.tenant_id
        self.storage.init_tenant(tenant_id)
        root_hash, body = compute_root_hash(self.storage, tenant_id)
        created_at = utc_now_iso()
        checkpoint_id = f"ckpt_{sha256_hex(root_hash + created_at)[:16]}"
        payload = {
            "checkpoint_id": checkpoint_id,
            "tenant_id": tenant_id,
            "root_hash": root_hash,
            "created_at": created_at,
            "body": body,
        }
        payload_json = canonical_json(payload)
        signature = self._key.sign(payload_json.encode("utf-8")).hex()
        row = {
            "tenant_id": tenant_id,
            "checkpoint_id": checkpoint_id,
            "root_hash": root_hash,
            "payload_json": payload_json,
            "signature": signature,
            "pubkey": public_key_hex(self._key),
            "created_at": created_at,
        }
        self.storage.put(tenant_id, "checkpoints", row)
        return {**payload, "signature": signature, "pubkey": row["pubkey"]}

    def latest(self, tenant_id: str) -> dict[str, Any] | None:
        rows = self.storage.query(
            tenant_id, "checkpoints", order_by=[("created_at", "DESC")], limit=1
        )
        if not rows:
            return None
        row = rows[0]
        payload = json.loads(row["payload_json"])
        return {**payload, "signature": row["signature"], "pubkey": row["pubkey"]}

    def verify_row(self, row: dict[str, Any]) -> bool:
        return verify_ed25519_signature(
            row["pubkey"], row["payload_json"].encode("utf-8"), row["signature"]
        )
