"""Content-addressed write-once raw-file store (SHA-256 names, never overwritten)."""

from __future__ import annotations

import os
from pathlib import Path

from spineos.hashing import sha256_hex, utc_now_iso
from spineos.models import Principal, ValidationError
from spineos.storage.base import StorageBackend, validate_tenant_id
from spineos.storage.migrate import restrict_path


class BlobStore:
    """Filesystem CAS: ``<data_dir>/blobs/<tenant>/<sha256>``. Existing objects are never replaced."""

    def __init__(self, data_dir: str | Path, storage: StorageBackend):
        self.data_dir = Path(data_dir)
        self.storage = storage
        self.root = self.data_dir / "blobs"
        self.root.mkdir(parents=True, exist_ok=True)
        restrict_path(self.root, directory=True)

    def _tenant_dir(self, tenant_id: str) -> Path:
        validate_tenant_id(tenant_id)
        path = self.root / tenant_id
        path.mkdir(parents=True, exist_ok=True)
        restrict_path(path, directory=True)
        return path

    def put(
        self,
        principal: Principal,
        data: bytes,
        *,
        mime: str = "application/octet-stream",
    ) -> dict[str, object]:
        if principal.role == "auditor":
            from spineos.models import PermissionDeniedError

            raise PermissionDeniedError("Auditor role is read-only")
        if not isinstance(data, (bytes, bytearray)):
            raise ValidationError("blob payload must be bytes")
        digest = sha256_hex(bytes(data))
        dest = self._tenant_dir(principal.tenant_id) / digest
        if dest.exists():
            existing = dest.read_bytes()
            if sha256_hex(existing) != digest:
                raise ValidationError("Existing blob failed hash verification", code="BLOB_CORRUPT")
        else:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(str(dest), flags, 0o600)
            try:
                os.write(fd, bytes(data))
            finally:
                os.close(fd)
            restrict_path(dest, directory=False)

        row = {
            "tenant_id": principal.tenant_id,
            "sha256": digest,
            "byte_size": len(data),
            "mime": mime or "application/octet-stream",
            "created_by": principal.actor_id,
            "created_at": utc_now_iso(),
        }
        self.storage.init_tenant(principal.tenant_id)
        self.storage.put(principal.tenant_id, "raw_blobs", row)
        return {
            "sha256": digest,
            "byte_size": len(data),
            "mime": row["mime"],
            "created_at": row["created_at"],
        }

    def get(self, tenant_id: str, digest: str) -> bytes:
        clean = digest.strip().lower()
        if len(clean) != 64 or any(c not in "0123456789abcdef" for c in clean):
            raise ValidationError("sha256 must be 64 lowercase hex characters")
        path = self._tenant_dir(tenant_id) / clean
        if not path.exists():
            from spineos.models import NotFoundError

            raise NotFoundError(f"Blob {clean} not found")
        data = path.read_bytes()
        if sha256_hex(data) != clean:
            raise ValidationError("Stored blob failed hash verification", code="BLOB_CORRUPT")
        return data

    def exists(self, tenant_id: str, digest: str) -> bool:
        clean = digest.strip().lower()
        return (self.root / tenant_id / clean).exists()
