"""Client result-package export: run logs, raw files, QC summary, and hash manifest."""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

from spineos.engine import SpineEngine
from spineos.hashing import canonical_json, sha256_hex
from spineos.models import PermissionDeniedError, Principal
from spineos.runs import RunLogService


def _node_in_scope(engine: SpineEngine, principal: Principal, node_id: str) -> bool:
    try:
        engine.open_node(principal, node_id=node_id)
        return True
    except PermissionDeniedError:
        return False
    except Exception:
        return False


def build_client_package(
    engine: SpineEngine,
    principal: Principal,
    runs: RunLogService,
    blobs: Any,
    *,
    root_node_id: str | None = None,
) -> bytes:
    tenant_id = principal.tenant_id
    records = runs.list_runs(principal)
    scoped: list[dict[str, Any]] = []
    for rec in records:
        node_id = rec.get("node_id")
        if root_node_id and node_id != root_node_id:
            # Include descendants of root by walking open_node access.
            if not _node_in_scope(engine, principal, node_id):
                continue
            # If a root is specified, keep nodes whose ancestor chain includes root.
            chain_ids = [p.node_id for p in engine.open_node(principal, node_id=node_id).promise_chain]
            if root_node_id not in chain_ids:
                continue
        elif not _node_in_scope(engine, principal, node_id):
            continue
        scoped.append(rec)

    manifest_files: list[dict[str, Any]] = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        run_log = canonical_json(scoped)
        zf.writestr("run_log.json", run_log)
        manifest_files.append({"path": "run_log.json", "sha256": sha256_hex(run_log)})

        qc_rows = []
        raw_names: set[str] = set()
        for rec in scoped:
            qc = ((rec.get("results") or {}).get("qc")) or {}
            qc_rows.append(
                {
                    "run_id": rec.get("run_id"),
                    "outcome": rec.get("outcome"),
                    "qc": qc,
                }
            )
            for raw in rec.get("raw_files") or []:
                digest = raw.get("sha256")
                if not digest or digest in raw_names:
                    continue
                raw_names.add(digest)
                data = blobs.get(tenant_id, digest)
                path = f"raw/{digest}"
                zf.writestr(path, data)
                manifest_files.append({"path": path, "sha256": digest, "bytes": len(data)})

        qc_summary = canonical_json({"runs": qc_rows})
        zf.writestr("qc_summary.json", qc_summary)
        manifest_files.append({"path": "qc_summary.json", "sha256": sha256_hex(qc_summary)})

        results = canonical_json(
            [{"run_id": r.get("run_id"), "results": r.get("results"), "outcome": r.get("outcome")} for r in scoped]
        )
        zf.writestr("results.json", results)
        manifest_files.append({"path": "results.json", "sha256": sha256_hex(results)})

        manifest = {
            "tenant_id": tenant_id,
            "root_node_id": root_node_id,
            "actor_id": principal.actor_id,
            "files": manifest_files,
        }
        manifest_json = canonical_json(manifest)
        zf.writestr("manifest.json", manifest_json)
    return buf.getvalue()
