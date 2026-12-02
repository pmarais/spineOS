"""Deterministic onboarding from external systems (CSV/JSON/JSONL) and raw file dumps."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from spineos.engine import SpineEngine
from spineos.hashing import canonical_json, sha256_hex
from spineos.lessons import STARTER_ACTION_RULES
from spineos.models import MAX_PINNED_SUMMARY_CHARS, NodeStatus, Principal, ValidationError

_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_IGNORED_NAMES = frozenset({".DS_Store", "Thumbs.db", "__pycache__", ".git", ".venv", ".pytest_cache"})

_STATUS_ALIASES: dict[str, NodeStatus] = {
    "open": "open",
    "todo": "open",
    "to_do": "open",
    "backlog": "open",
    "new": "open",
    "intake": "open",
    "agreed": "open",
    "active": "open",
    "in_progress": "open",
    "in progress": "open",
    "working": "open",
    "in_review": "open",
    "review": "open",
    "blocked": "blocked",
    "waiting": "blocked",
    "on_hold": "blocked",
    "stalled": "blocked",
    "done": "done",
    "closed": "done",
    "resolved": "done",
    "completed": "done",
    "complete": "done",
    "delivered": "done",
    "shipped": "done",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "abandoned": "cancelled",
    "wontfix": "cancelled",
    "dropped": "cancelled",
}


def _sanitize_id(raw: str, fallback: str) -> str:
    cleaned = _SLUG_RE.sub("_", raw.strip()).strip("_.-")
    return cleaned[:96] if cleaned else fallback


def _pick_first(rec: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in rec and rec[k] not in (None, ""):
            return rec[k]
    lower_map = {k.lower(): v for k, v in rec.items()}
    for k in keys:
        if k.lower() in lower_map and lower_map[k.lower()] not in (None, ""):
            return lower_map[k.lower()]
    return None


def _parse_tags(raw_tags: Any) -> list[str]:
    if raw_tags is None:
        return []
    if isinstance(raw_tags, list):
        return [str(x).strip() for x in raw_tags if str(x).strip()]
    if isinstance(raw_tags, str):
        s = raw_tags.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except json.JSONDecodeError:
                pass
        return [p.strip() for p in re.split(r"[,;]", s) if p.strip()]
    return [str(raw_tags).strip()]


def _ensure_onboard_rule(engine: SpineEngine, principal: Principal) -> None:
    if principal.role in ("owner", "operator"):
        rule_def = STARTER_ACTION_RULES[0]
        existing = engine.storage.get_one(
            principal.tenant_id, "rules", {"rule_id": rule_def["rule_id"]}
        )
        if existing is None:
            engine.upsert_rule(
                principal,
                rule_id=rule_def["rule_id"],
                tier="action",
                match_target=rule_def["match_target"],
                statement=rule_def["statement"],
                incident_ref=rule_def["incident_ref"],
                precondition=rule_def["precondition"],
                active=True,
            )


def _topological_order_records(
    normalized: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {r["node_id"]: r for r in normalized}
    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(nid: str) -> None:
        if nid in visited:
            return
        if nid in visiting:
            raise ValidationError(f"Cycle in external parent_id hierarchy at {nid!r}")
        visiting.add(nid)
        rec = by_id[nid]
        pid = rec["parent_id"]
        if pid and pid in by_id:
            visit(pid)
        visiting.remove(nid)
        visited.add(nid)
        ordered.append(rec)

    for r in normalized:
        visit(r["node_id"])
    return ordered


def onboard_records(
    engine: SpineEngine,
    principal: Principal,
    *,
    records: list[dict[str, Any]],
    source_system: str = "external",
    root_node_id: str | None = None,
    root_title: str | None = None,
    exploratory: bool = True,
    stage_signoff_gate: bool = True,
    field_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Deterministically import structured records (Jira/Linear/CRM/LIMS/CSV/JSON) into SpineOS v2."""
    if not records:
        raise ValidationError("No records supplied for onboarding")
    clean_source = _sanitize_id(source_system, "external")
    fmap = field_map or {}

    _ensure_onboard_rule(engine, principal)

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    record_hashes: list[str] = []

    for idx, raw_rec in enumerate(records, start=1):
        if not isinstance(raw_rec, dict):
            raise ValidationError(f"Record #{idx} must be a JSON object")

        rec = dict(raw_rec)
        # Apply explicit field_map aliases (target_field -> source_column_name)
        for target_k, src_k in fmap.items():
            if src_k in rec and target_k not in rec:
                rec[target_k] = rec[src_k]

        raw_id = _pick_first(rec, ("node_id", "id", "key", "issue_key", "case_id", "slug"))
        node_id = _sanitize_id(str(raw_id), f"{clean_source}_{idx:04d}") if raw_id else f"{clean_source}_{idx:04d}"
        if node_id in seen_ids:
            raise ValidationError(f"Duplicate onboarded node_id {node_id!r}")
        seen_ids.add(node_id)

        raw_parent = _pick_first(rec, ("parent_id", "parent", "parent_key", "epic_key"))
        parent_id = _sanitize_id(str(raw_parent), "") if raw_parent else None
        if parent_id == "":
            parent_id = None

        raw_title = _pick_first(rec, ("title", "summary", "name", "subject")) or node_id
        title = str(raw_title).strip()[:160]

        raw_owner = _pick_first(rec, ("owner_id", "owner", "assignee"))
        owner_id = str(raw_owner).strip() if raw_owner else principal.actor_id

        raw_status = str(_pick_first(rec, ("status", "stage", "state_name")) or "open").strip().lower()
        status: NodeStatus = _STATUS_ALIASES.get(raw_status, "open")

        tags = _parse_tags(_pick_first(rec, ("tags", "labels", "category", "type")))
        tags.append(f"source:{clean_source}")
        tags.append("onboarded")

        # Extract promise object or standard promise fields
        if isinstance(rec.get("promise"), dict):
            promise = dict(rec["promise"])
        else:
            promise = {}
            for pk in ("scope", "deadline", "due_date", "due", "budget", "total", "client", "deliverable", "priority"):
                val = _pick_first(rec, (pk,))
                if val is not None:
                    promise[pk] = val
        promise["source_system"] = clean_source

        next_action = _pick_first(rec, ("next_action", "next", "next_step"))
        if not next_action and status not in ("done", "cancelled"):
            next_action = f"Reconcile onboarded {clean_source} record {node_id}"

        rec_sha = sha256_hex(canonical_json(raw_rec))
        record_hashes.append(rec_sha)

        consumed_keys = {
            "node_id", "id", "key", "issue_key", "case_id", "slug",
            "parent_id", "parent", "parent_key", "epic_key",
            "title", "summary", "name", "subject",
            "owner_id", "owner", "assignee",
            "status", "stage", "state_name",
            "tags", "labels", "category", "type",
            "promise", "next_action", "next", "next_step",
            "history", "comments", "commits",
        }
        external_extra = {
            k: v for k, v in raw_rec.items() if k not in consumed_keys and v not in (None, "")
        }

        history_items = rec.get("history") or rec.get("commits") or rec.get("comments") or []
        if isinstance(history_items, str):
            try:
                parsed_h = json.loads(history_items)
                history_items = parsed_h if isinstance(parsed_h, list) else [{"summary": history_items}]
            except json.JSONDecodeError:
                history_items = [{"summary": history_items}]

        normalized.append(
            {
                "node_id": node_id,
                "parent_id": parent_id,
                "title": title,
                "owner_id": owner_id,
                "status": status,
                "tags": sorted(set(tags)),
                "promise": promise,
                "next_action": str(next_action) if next_action else None,
                "external_fields": external_extra,
                "source_record_sha256": rec_sha,
                "history": history_items if isinstance(history_items, list) else [],
            }
        )

    ordered = _topological_order_records(normalized)
    manifest_sha256 = sha256_hex(canonical_json(record_hashes))

    created_nodes: list[str] = []
    created_commits = 0
    gate_id: str | None = None

    if root_node_id:
        eff_root_id = _sanitize_id(root_node_id, f"intake_{clean_source}")
        engine.create_node(
            principal,
            node_id=eff_root_id,
            title=root_title or f"Onboarding Intake — {clean_source}",
            promise={
                "source_system": clean_source,
                "record_count": len(ordered),
                "manifest_sha256": manifest_sha256,
            },
            tags=["onboarded", f"source:{clean_source}"],
            initial_state={
                "manifest_sha256": manifest_sha256,
                "record_count": len(ordered),
                "next_action": f"Audit and sign off {len(ordered)} onboarded records from {clean_source}",
            },
            exploratory=exploratory,
        )
        created_nodes.append(eff_root_id)
    else:
        eff_root_id = None

    known_ids = {r["node_id"] for r in ordered}
    for item in ordered:
        parent_id = item["parent_id"]
        if parent_id and parent_id not in known_ids:
            # Preserve unresolved external parent reference in state & attach under root_node_id if present
            item["external_fields"]["unresolved_external_parent_id"] = parent_id
            parent_id = eff_root_id
        elif parent_id is None and eff_root_id is not None:
            parent_id = eff_root_id

        init_state: dict[str, Any] = {
            "manifest_sha256": manifest_sha256,
            "source_system": clean_source,
            "source_record_sha256": item["source_record_sha256"],
        }
        if item["external_fields"]:
            init_state["external_fields"] = item["external_fields"]
        if item["next_action"]:
            init_state["next_action"] = item["next_action"]

        engine.create_node(
            principal,
            node_id=item["node_id"],
            parent_id=parent_id,
            title=item["title"],
            owner_id=item["owner_id"],
            tags=item["tags"],
            promise=item["promise"],
            initial_state=init_state,
            status=item["status"],
            exploratory=exploratory,
        )
        created_nodes.append(item["node_id"])

        ver = 0
        # Write provenance onboarding commit + any historical comments/steps
        c0 = engine.commit(
            principal,
            node_id=item["node_id"],
            expected_version=ver,
            kind="step",
            summary=f"Onboarded from {clean_source} (sha256:{item['source_record_sha256'][:12]})",
            patch=init_state,
            status=item["status"],
        )
        ver = c0.node_version
        created_commits += 1

        for h in item["history"]:
            if isinstance(h, str):
                h_kind = "step"
                h_sum = h.strip()
                h_patch: dict[str, Any] = {}
            elif isinstance(h, dict):
                raw_k = str(h.get("kind") or "step")
                h_kind = raw_k if raw_k in ("step", "decision", "dead_end") else "step"
                h_sum = str(h.get("summary") or h.get("text") or h.get("body") or "Imported history note").strip()
                h_patch = dict(h.get("patch") or {})
            else:
                continue
            if not h_sum:
                continue
            if h_kind in ("decision", "dead_end") and len(h_sum) > MAX_PINNED_SUMMARY_CHARS:
                h_sum = h_sum[: MAX_PINNED_SUMMARY_CHARS - 3] + "..."
            c_h = engine.commit(
                principal,
                node_id=item["node_id"],
                expected_version=ver,
                kind=h_kind,  # type: ignore[arg-type]
                summary=h_sum,
                patch=h_patch,
            )
            ver = c_h.node_version
            created_commits += 1

    anchor_node = eff_root_id or ordered[0]["node_id"]
    if stage_signoff_gate:
        g = engine.gate(
            principal,
            op="stage",
            node_id=anchor_node,
            gate_kind="action",
            action_verb="onboard",
            criteria_or_payload={
                "source_system": clean_source,
                "record_count": len(ordered),
                "manifest_sha256": manifest_sha256,
            },
        )
        gate_id = g.gate_id

    report = engine.doctor(principal.tenant_id)
    if not report.healthy:
        raise ValidationError(
            f"Onboarding failed doctor check: {[i.model_dump() for i in report.issues]}"
        )

    return {
        "source_system": clean_source,
        "manifest_sha256": manifest_sha256,
        "created_nodes": created_nodes,
        "created_commits": created_commits,
        "signoff_gate_id": gate_id,
        "exploratory": exploratory,
        "doctor_healthy": report.healthy,
    }


def load_records_from_file(path: str | Path) -> list[dict[str, Any]]:
    """Load structured onboarding records from .csv, .tsv, .jsonl, or .json."""
    src = Path(path)
    if not src.is_file():
        raise ValidationError(f"Onboarding input file not found: {src}")

    suffix = src.suffix.lower()
    if suffix in (".csv", ".tsv"):
        delim = "\t" if suffix == ".tsv" else ","
        with src.open("r", encoding="utf-8-sig", newline="") as fh:
            return [dict(row) for row in csv.DictReader(fh, delimiter=delim)]

    if suffix == ".jsonl":
        return [
            json.loads(ln)
            for ln in src.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]

    if suffix == ".json":
        data = json.loads(src.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for list_key in ("records", "issues", "items", "nodes", "cases", "rows", "data"):
                if isinstance(data.get(list_key), list):
                    return data[list_key]
            return [data]
        raise ValidationError("JSON onboarding file must contain an array or object")

    raise ValidationError(
        f"Unsupported structured file extension {suffix!r}; use .csv, .tsv, .json, .jsonl, or --from-dir"
    )


def _hash_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _inspect_file_structure(path: Path) -> dict[str, Any]:
    """Extract deterministic structural metadata (zero LLM calls) for known text/data formats."""
    ext = path.suffix.lower()
    meta: dict[str, Any] = {"extension": ext or "none"}
    try:
        if ext in (".csv", ".tsv") and path.stat().st_size <= 10 * 1024 * 1024:
            delim = "\t" if ext == ".tsv" else ","
            with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
                reader = csv.reader(fh, delimiter=delim)
                header = next(reader, [])
                row_count = sum(1 for _ in reader)
            meta["columns"] = header[:30]
            meta["row_count"] = row_count
        elif ext == ".json" and path.stat().st_size <= 5 * 1024 * 1024:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                meta["top_keys"] = sorted(parsed.keys())[:25]
            elif isinstance(parsed, list):
                meta["item_count"] = len(parsed)
        elif ext == ".jsonl" and path.stat().st_size <= 10 * 1024 * 1024:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                meta["line_count"] = sum(1 for ln in fh if ln.strip())
        elif ext in (".md", ".txt", ".rst") and path.stat().st_size <= 2 * 1024 * 1024:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            meta["line_count"] = len(lines)
            first_non_empty = next((ln.strip() for ln in lines if ln.strip()), "")
            if first_non_empty:
                meta["first_line"] = first_non_empty[:120]
    except Exception:
        meta["parse_note"] = "opaque_or_malformed"
    return meta


def onboard_file_dump(
    engine: SpineEngine,
    principal: Principal,
    *,
    dump_dir: str | Path,
    intake_node_id: str = "intake_dump",
    title: str | None = None,
    group_subdirs: bool = True,
    exploratory: bool = True,
    unlock_target_node_id: str | None = None,
) -> dict[str, Any]:
    """Inventory a raw folder/dataroom dump with SHA-256 provenance, subtrack nodes, and sign-off gate."""
    root = Path(dump_dir)
    if not root.is_dir():
        raise ValidationError(f"File dump directory not found: {root}")

    _ensure_onboard_rule(engine, principal)

    files_inventory: list[dict[str, Any]] = []
    by_top_dir: dict[str, list[dict[str, Any]]] = {}

    for p in sorted(root.rglob("*")):
        if any(part in _IGNORED_NAMES or part.startswith(".") for part in p.relative_to(root).parts):
            continue
        if not p.is_file():
            continue

        rel = p.relative_to(root).as_posix()
        stat = p.stat()
        mtime_utc = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        entry = {
            "path": rel,
            "sha256": _hash_file_sha256(p),
            "size_bytes": stat.st_size,
            "mtime_utc": mtime_utc,
            **_inspect_file_structure(p),
        }
        files_inventory.append(entry)
        parts = p.relative_to(root).parts
        bucket = parts[0] if len(parts) > 1 else "_root_files"
        by_top_dir.setdefault(bucket, []).append(entry)

    if not files_inventory:
        raise ValidationError(f"No onboardable files found in {root}")

    total_bytes = sum(f["size_bytes"] for f in files_inventory)
    manifest_sha256 = sha256_hex(
        canonical_json([{"path": f["path"], "sha256": f["sha256"]} for f in files_inventory])
    )

    clean_root_id = _sanitize_id(intake_node_id, "intake_dump")
    eff_title = title or f"File Dump Intake — {root.name}"

    # Keep state compact for Tier-1 token discipline (cap inline preview at 25 files; store counts + sha256)
    root_state = {
        "manifest_sha256": manifest_sha256,
        "total_files": len(files_inventory),
        "total_bytes": total_bytes,
        "top_buckets": {k: len(v) for k, v in sorted(by_top_dir.items())},
        "files_preview": files_inventory[:25],
        "unreconciled_files": len(files_inventory),
        "next_action": f"Inspect and reconcile {len(files_inventory)} inventoried file(s) via spine_prepare_action('{clean_root_id}', 'onboard')",
    }

    engine.create_node(
        principal,
        node_id=clean_root_id,
        title=eff_title,
        promise={
            "source_dump": root.name,
            "manifest_sha256": manifest_sha256,
            "total_files": len(files_inventory),
        },
        tags=["onboarded", "file_dump"],
        initial_state=root_state,
        exploratory=exploratory,
    )
    engine.commit(
        principal,
        node_id=clean_root_id,
        expected_version=0,
        kind="step",
        summary=f"Inventoried {len(files_inventory)} file(s) ({total_bytes} bytes, manifest {manifest_sha256[:12]})",
        patch=root_state,
    )

    track_node_ids: list[str] = []
    if group_subdirs:
        for bucket, bucket_files in sorted(by_top_dir.items()):
            if bucket == "_root_files" and len(by_top_dir) == 1:
                continue
            sub_id = _sanitize_id(f"{clean_root_id}_{bucket}", f"{clean_root_id}_sub")
            sub_sha = sha256_hex(
                canonical_json([{"path": f["path"], "sha256": f["sha256"]} for f in bucket_files])
            )
            sub_state = {
                "manifest_sha256": sub_sha,
                "file_count": len(bucket_files),
                "files": bucket_files[:25],
                "unreconciled_files": len(bucket_files),
                "next_action": f"Extract promises, decisions, and facts from {len(bucket_files)} file(s) in {bucket}",
            }
            engine.create_node(
                principal,
                node_id=sub_id,
                parent_id=clean_root_id,
                title=f"Intake Folder: {bucket}",
                promise={"folder": bucket, "manifest_sha256": sub_sha, "file_count": len(bucket_files)},
                tags=["onboarded", "file_dump"],
                initial_state=sub_state,
                exploratory=exploratory,
            )
            engine.commit(
                principal,
                node_id=sub_id,
                expected_version=0,
                kind="step",
                summary=f"Inventoried {len(bucket_files)} file(s) in {bucket} (sha256:{sub_sha[:12]})",
                patch=sub_state,
            )
            track_node_ids.append(sub_id)

    # Stage epistemic stage-gate (if locking a downstream authoritative target) or action sign-off gate
    gate_payload = {
        "intake_node_id": clean_root_id,
        "manifest_sha256": manifest_sha256,
        "total_files": len(files_inventory),
        "total_bytes": total_bytes,
    }
    if unlock_target_node_id is not None:
        gate_view = engine.gate(
            principal,
            op="stage",
            node_id=clean_root_id,
            unlocks_node_id=unlock_target_node_id,
            gate_kind="stage",
            action_verb="onboard",
            criteria_or_payload=gate_payload,
            auto_pass_on_source_done=False,
        )
    else:
        gate_view = engine.gate(
            principal,
            op="stage",
            node_id=clean_root_id,
            gate_kind="action",
            action_verb="onboard",
            criteria_or_payload=gate_payload,
        )

    report = engine.doctor(principal.tenant_id)
    if not report.healthy:
        raise ValidationError(
            f"File dump onboarding failed doctor check: {[i.model_dump() for i in report.issues]}"
        )

    return {
        "intake_node_id": clean_root_id,
        "track_node_ids": track_node_ids,
        "total_files": len(files_inventory),
        "total_bytes": total_bytes,
        "manifest_sha256": manifest_sha256,
        "signoff_gate_id": gate_view.gate_id,
        "exploratory": exploratory,
        "doctor_healthy": report.healthy,
    }
