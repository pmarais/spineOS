"""Plain-file SpineOS v1 (cases/) and slice-1 (workspaces/) -> v2 importer with parity & doctor checks."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from spineos.engine import SpineEngine
from spineos.hashing import (
    canonical_json,
    compute_commit_hash,
    compute_gate_payload_hash,
    normalize_utc_iso,
    utc_now_iso,
)
from spineos.lessons import STARTER_KERNEL_RULES
from spineos.models import MAX_KERNEL_RULES, MAX_PINNED_SUMMARY_CHARS, TERMINAL_STATUSES, ValidationError
from spineos.storage.base import StorageBackend, validate_tenant_id

_GATE_HINT_RE = re.compile(r"\b(gated|auth_grant|stage\s*->|passes the gate)\b", re.IGNORECASE)


def _map_v1_status(stage: str | None, blocked_on: Any) -> str:
    if stage in ("closed", "delivered", "done"):
        return "done"
    if stage in ("cancelled", "abandoned", "lost"):
        return "cancelled"
    if isinstance(blocked_on, list):
        external = [
            x
            for x in blocked_on
            if str(x).strip().lower() not in ("", "none", "us", "philip", "martin", "operator")
        ]
        if external:
            return "blocked"
        return "open"
    if blocked_on and str(blocked_on).strip().lower() not in ("", "none", "us"):
        return "blocked"
    return "open"


def _summarize_markdown_rule(md_path: Path) -> str:
    lines = [ln.strip() for ln in md_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return f"Follow {md_path.name}"
    heading = lines[0].lstrip("#").strip()
    bullets = [
        re.sub(r"^\d+\.\s*", "", ln)
        for ln in lines[1:]
        if re.match(r"^(\d+\.|-|\*)\s+", ln)
    ]
    if bullets:
        joined = " | ".join(bullets[:3])
        text = f"{heading}: {joined}"
    else:
        text = heading
    return text[:400]


def _migrate_rules_from_v1_tree(
    root: Path,
    storage: StorageBackend,
    tenant_id: str,
    default_owner: str,
    *,
    import_starter_kernel: bool,
) -> int:
    """Import SPINE.md starter kernel rules, routers/*.md -> action rules, and policies/*.md -> tag rules."""
    imported = 0
    now = utc_now_iso()

    if import_starter_kernel and (root / "SPINE.md").is_file():
        existing_kernels = storage.query(
            tenant_id, "rules", filters={"tier": "kernel", "active": 1}
        )
        slots_left = max(0, MAX_KERNEL_RULES - len(existing_kernels))
        existing_ids = {r["rule_id"] for r in existing_kernels}
        for item in STARTER_KERNEL_RULES:
            if slots_left <= 0:
                break
            if item["rule_id"] in existing_ids:
                continue
            storage.put(
                tenant_id,
                "rules",
                {
                    "tenant_id": tenant_id,
                    "rule_id": item["rule_id"],
                    "tier": "kernel",
                    "match_target": "*",
                    "statement": item["statement"],
                    "incident_ref": item["incident_ref"],
                    "precondition_json": None,
                    "active": 1,
                    "created_by": default_owner,
                    "created_at": now,
                },
            )
            slots_left -= 1
            imported += 1

    routers_dir = root / "routers"
    if routers_dir.is_dir():
        for md in sorted(routers_dir.glob("*.md")):
            if md.name.lower() == "readme.md":
                continue
            verb = md.stem.replace(".example", "").strip()
            raw_text = md.read_text(encoding="utf-8")
            precond = (
                canonical_json(
                    {
                        "required_state_keys": [],
                        "requires_executed_gate": None,
                        "requires_gate_staging": True,
                    }
                )
                if _GATE_HINT_RE.search(raw_text)
                else None
            )
            storage.put(
                tenant_id,
                "rules",
                {
                    "tenant_id": tenant_id,
                    "rule_id": f"router_{verb}",
                    "tier": "action",
                    "match_target": verb,
                    "statement": _summarize_markdown_rule(md),
                    "incident_ref": f"migrated:routers/{md.name}",
                    "precondition_json": precond,
                    "active": 1,
                    "created_by": default_owner,
                    "created_at": now,
                },
            )
            imported += 1

    policies_dir = root / "policies"
    if policies_dir.is_dir():
        for md in sorted(policies_dir.glob("*.md")):
            if md.name.lower() == "readme.md":
                continue
            tag = md.stem.replace(".example", "").strip()
            storage.put(
                tenant_id,
                "rules",
                {
                    "tenant_id": tenant_id,
                    "rule_id": f"policy_{tag}",
                    "tier": "tag",
                    "match_target": tag,
                    "statement": _summarize_markdown_rule(md),
                    "incident_ref": f"migrated:policies/{md.name}",
                    "precondition_json": None,
                    "active": 1,
                    "created_by": default_owner,
                    "created_at": now,
                },
            )
            imported += 1

    return imported


def _migrate_plainfile_cases(
    cases_dir: Path,
    storage: StorageBackend,
    tenant_id: str,
    default_owner: str,
    *,
    require_spine_ledger_or_promise: bool = False,
) -> tuple[list[str], int]:
    case_dirs = sorted(
        d
        for d in cases_dir.iterdir()
        if d.is_dir()
        and not d.name.startswith(".")
        and not d.name.startswith("_")
        and (
            (d / "PROMISE.json").is_file()
            or (d / "LEDGER.jsonl").is_file()
            or (d / "STATUS.jsonl").is_file()
            or (not require_spine_ledger_or_promise and (d / "LOG.csv").is_file())
        )
    )

    migrated_nodes: list[str] = []
    migrated_commits = 0

    for cdir in case_dirs:
        node_id = cdir.name
        promise_path = cdir / "PROMISE.json"
        ledger_path = (
            cdir / "LEDGER.jsonl"
            if (cdir / "LEDGER.jsonl").is_file()
            else cdir / "STATUS.jsonl"
        )
        log_path = (
            cdir / "LOG.csv"
            if (cdir / "LOG.csv").is_file()
            else cdir / "AUDIT_LOG.csv"
        )

        promise: dict[str, Any] = {}
        if promise_path.is_file():
            promise = json.loads(promise_path.read_text(encoding="utf-8"))

        ledger_entries: list[dict[str, Any]] = []
        if ledger_path.is_file():
            for ln in ledger_path.read_text(encoding="utf-8").splitlines():
                if ln.strip():
                    ledger_entries.append(json.loads(ln))

        log_actions: list[dict[str, str]] = []
        if log_path.is_file():
            with log_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    log_actions.append({str(k): str(v or "") for k, v in row.items() if k is not None})

        tags: list[str] = []
        if isinstance(promise.get("type"), str) and promise["type"].strip():
            for part in promise["type"].split("+"):
                if part.strip():
                    tags.append(part.strip())

        title = promise.get("client") or node_id.replace("_", " ")
        if promise.get("scope"):
            title = f"{title} — {promise['scope']}"
            if len(title) > 120:
                title = title[:117] + "..."

        created_at = (
            normalize_utc_iso(ledger_entries[0]["ts"])
            if ledger_entries and ledger_entries[0].get("ts")
            else utc_now_iso()
        )

        initial_node_row = {
            "tenant_id": tenant_id,
            "node_id": node_id,
            "parent_id": None,
            "title": str(title),
            "owner_id": default_owner,
            "tags_json": canonical_json(sorted(set(tags))),
            "promise_json": canonical_json(promise),
            "state_json": canonical_json({"next_action": f"Review migrated case {node_id}"}),
            "status": "open",
            "exploratory": 0,
            "version": 0,
            "created_at": created_at,
            "updated_at": created_at,
        }
        if not storage.put(tenant_id, "nodes", initial_node_row, expected_version=-1):
            raise ValidationError(
                f"Node {node_id!r} already exists in target tenant {tenant_id!r}"
            )

        folded_state: dict[str, Any] = {}
        folded_promise: dict[str, Any] = dict(promise)
        prev_hash = ""
        owner_id = default_owner
        latest_ts = created_at

        for idx, entry in enumerate(ledger_entries, start=1):
            raw_ts = entry.get("ts")
            ts_utc = normalize_utc_iso(raw_ts) if raw_ts else utc_now_iso()
            latest_ts = ts_utc

            raw_author = str(entry.get("author") or entry.get("by") or default_owner)
            actor_id = (
                raw_author.split(":", 1)[1]
                if ":" in raw_author and raw_author.split(":", 1)[0] in ("agent", "claude", "cursor", "grok")
                else raw_author
            )
            if entry.get("owner") is not None:
                owner_id = str(entry["owner"])

            log_action = (
                log_actions[idx - 1].get("action", "") if idx - 1 < len(log_actions) else ""
            )

            # In v1, spine.py promise wrote {"promise": {...}} onto LEDGER.jsonl;
            # map that directly to a promise_amend commit!
            has_promise_obj = isinstance(entry.get("promise"), dict)
            if has_promise_obj:
                kind = "promise_amend"
            elif log_action in ("AUTH_GRANT", "DECIDE"):
                kind = "decision"
            else:
                kind = "step"

            note = str(entry.get("note") or log_action or f"Migrated v1 entry {idx}").strip()
            if kind == "decision" and len(note) > MAX_PINNED_SUMMARY_CHARS:
                note = note[: MAX_PINNED_SUMMARY_CHARS - 3] + "..."

            state_delta: dict[str, Any] = {}
            for k, v in entry.items():
                # v1 fold rule (legacy_v1/spine.py:237): latest non-null value wins
                if v is None or k in ("ts", "author", "note", "id", "promise"):
                    continue
                if k == "next":
                    state_delta["next_action"] = v
                else:
                    state_delta[k] = v

            candidate_state = {**folded_state, **state_delta}
            cand_status = _map_v1_status(
                candidate_state.get("stage"), candidate_state.get("blocked_on")
            )
            if cand_status not in TERMINAL_STATUSES and not candidate_state.get("next_action"):
                state_delta["next_action"] = f"Follow up on {node_id}"
                candidate_state["next_action"] = state_delta["next_action"]

            if has_promise_obj:
                promise_delta = dict(entry["promise"])
                folded_promise = {**folded_promise, **promise_delta}
                patch: dict[str, Any] = {"promise": promise_delta, **state_delta}
            else:
                patch = state_delta

            patch_json_str = canonical_json(patch)
            event_hash = compute_commit_hash(
                tenant_id=tenant_id,
                node_id=node_id,
                node_version=idx,
                prev_hash=prev_hash,
                actor_id=actor_id,
                author_id=raw_author,
                kind=kind,
                summary=note,
                patch_json=patch_json_str,
                created_at=ts_utc,
            )
            commit_row = {
                "commit_id": f"cmt_v1_{node_id[:24]}_{idx:04d}",
                "tenant_id": tenant_id,
                "node_id": node_id,
                "node_version": idx,
                "actor_id": actor_id,
                "author_id": raw_author,
                "kind": kind,
                "summary": note,
                "patch_json": patch_json_str,
                "prev_hash": prev_hash,
                "event_hash": event_hash,
                "created_at": ts_utc,
                "reason": "",
            }
            storage.put(tenant_id, "commits", commit_row)
            folded_state = candidate_state
            prev_hash = event_hash
            migrated_commits += 1

        final_status = _map_v1_status(
            folded_state.get("stage"), folded_state.get("blocked_on")
        )
        if final_status not in TERMINAL_STATUSES and not folded_state.get("next_action"):
            folded_state["next_action"] = f"Review migrated case {node_id}"

        if isinstance(folded_promise.get("type"), str) and folded_promise["type"].strip():
            for part in folded_promise["type"].split("+"):
                if part.strip():
                    tags.append(part.strip())

        final_node_row = {
            **initial_node_row,
            "owner_id": owner_id,
            "tags_json": canonical_json(sorted(set(tags))),
            "promise_json": canonical_json(folded_promise),
            "state_json": canonical_json(folded_state),
            "status": final_status,
            "version": len(ledger_entries),
            "updated_at": latest_ts,
        }
        storage.put(tenant_id, "nodes", final_node_row, expected_version=0)

        # Strict v1 -> v2 fold parity verification (matching legacy_v1/spine.py fold_ledger)
        expected_v1_fold: dict[str, Any] = {}
        expected_v1_promise: dict[str, Any] = dict(promise)
        for entry in ledger_entries:
            if isinstance(entry.get("promise"), dict):
                expected_v1_promise.update(entry["promise"])
            for k, v in entry.items():
                if v is None or k in ("ts", "author", "note", "id", "promise"):
                    continue
                expected_v1_fold["next_action" if k == "next" else k] = v

        for k, v in expected_v1_fold.items():
            if folded_state.get(k) != v:
                raise ValidationError(f"v1 -> v2 state parity mismatch on {node_id}.{k}")
        if folded_promise != expected_v1_promise:
            raise ValidationError(f"v1 -> v2 promise parity mismatch on {node_id}")

        migrated_nodes.append(node_id)

    return migrated_nodes, migrated_commits


def _migrate_slice1_workspaces(
    workspaces_dir: Path,
    storage: StorageBackend,
    tenant_id: str,
    default_owner: str,
) -> tuple[list[str], int, int]:
    """Import redesign slice-1 workspaces/<NNNN_name>/log.jsonl into v2 nodes, commits, and staged gates."""
    ws_dirs = sorted(
        d
        for d in workspaces_dir.iterdir()
        if d.is_dir()
        and d.name != "0000_spine"
        and (d / "log.jsonl").is_file()
    )

    migrated_nodes: list[str] = []
    migrated_commits = 0
    staged_gates = 0

    for wdir in ws_dirs:
        node_id = wdir.name
        lines = [
            json.loads(ln)
            for ln in (wdir / "log.jsonl").read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        if not lines:
            continue

        created_at = normalize_utc_iso(lines[0]["ts"]) if lines[0].get("ts") else utc_now_iso()
        title = node_id.split("_", 1)[1].replace("_", " ") if "_" in node_id else node_id

        initial_node_row = {
            "tenant_id": tenant_id,
            "node_id": node_id,
            "parent_id": None,
            "title": title,
            "owner_id": default_owner,
            "tags_json": "[]",
            "promise_json": "{}",
            "state_json": canonical_json({"next_action": f"Review {title}"}),
            "status": "open",
            "exploratory": 0,
            "version": 0,
            "created_at": created_at,
            "updated_at": created_at,
        }
        if not storage.put(tenant_id, "nodes", initial_node_row, expected_version=-1):
            raise ValidationError(
                f"Node {node_id!r} already exists in target tenant {tenant_id!r}"
            )

        folded_state: dict[str, Any] = {}
        folded_promise: dict[str, Any] = {}
        tags: set[str] = set()
        owner_id = default_owner
        prev_hash = ""
        latest_ts = created_at

        resolved_draft_handles: set[str] = set()
        for ln in lines:
            if ln.get("kind") in ("decision", "act") and ln.get("ref"):
                resolved_draft_handles.add(str(ln["ref"]))

        for idx, ln in enumerate(lines, start=1):
            ts_utc = normalize_utc_iso(ln["ts"]) if ln.get("ts") else utc_now_iso()
            latest_ts = ts_utc
            by_actor = str(ln.get("by") or default_owner)
            via = str(ln.get("via") or "human")
            author_id = by_actor if via == "human" else f"{via}:{by_actor}"

            raw_kind = str(ln.get("kind") or "note")
            set_map = dict(ln.get("set") or {})
            if isinstance(set_map.get("name"), str) and set_map["name"].strip():
                title = set_map["name"].strip()
            if isinstance(set_map.get("type"), str) and set_map["type"].strip():
                tags.add(set_map["type"].strip())
            if isinstance(set_map.get("owner"), str) and set_map["owner"].strip():
                owner_id = set_map["owner"].strip()

            promise_delta: dict[str, Any] = {}
            state_delta: dict[str, Any] = {}
            for k, v in set_map.items():
                if v is None:
                    continue
                if k in ("promise", "due", "milestones"):
                    promise_delta[k] = v
                elif k == "next":
                    state_delta["next_action"] = v
                else:
                    state_delta[k] = v

            if ln.get("data"):
                state_delta["last_event_data"] = ln["data"]

            if promise_delta:
                kind = "promise_amend"
            elif raw_kind == "decision":
                kind = "decision"
            else:
                kind = "step"

            summary = str(ln.get("text") or f"Workspace {node_id} {raw_kind} {idx}").strip()
            if kind == "decision" and len(summary) > MAX_PINNED_SUMMARY_CHARS:
                summary = summary[: MAX_PINNED_SUMMARY_CHARS - 3] + "..."

            candidate_state = {**folded_state, **state_delta}
            cand_status = _map_v1_status(candidate_state.get("stage"), None)
            if cand_status not in TERMINAL_STATUSES and not candidate_state.get("next_action"):
                state_delta["next_action"] = f"Continue {title}"
                candidate_state["next_action"] = state_delta["next_action"]

            if promise_delta:
                folded_promise = {**folded_promise, **promise_delta}
                patch: dict[str, Any] = {"promise": promise_delta, **state_delta}
            else:
                patch = state_delta

            patch_json_str = canonical_json(patch)
            event_hash = compute_commit_hash(
                tenant_id=tenant_id,
                node_id=node_id,
                node_version=idx,
                prev_hash=prev_hash,
                actor_id=by_actor,
                author_id=author_id,
                kind=kind,
                summary=summary,
                patch_json=patch_json_str,
                created_at=ts_utc,
            )
            storage.put(
                tenant_id,
                "commits",
                {
                    "commit_id": f"cmt_s1_{node_id[:20]}_{idx:04d}",
                    "tenant_id": tenant_id,
                    "node_id": node_id,
                    "node_version": idx,
                    "actor_id": by_actor,
                    "author_id": author_id,
                    "kind": kind,
                    "summary": summary,
                    "patch_json": patch_json_str,
                    "prev_hash": prev_hash,
                    "event_hash": event_hash,
                    "created_at": ts_utc,
                    "reason": "",
                },
            )
            folded_state = candidate_state
            prev_hash = event_hash
            migrated_commits += 1

            # Unanswered slice-1 drafts become STAGED v2 action gates!
            line_id = str(ln.get("id") or "")
            short_handle = line_id.split("-")[-1] if "-" in line_id else line_id
            if (
                raw_kind == "draft"
                and line_id not in resolved_draft_handles
                and short_handle not in resolved_draft_handles
            ):
                gate_payload = {"text": summary, "data": ln.get("data") or {}}
                nonce = short_handle or f"n{idx}"
                ghash = compute_gate_payload_hash(
                    node_id=node_id,
                    gate_kind="action",
                    action_verb="send_draft",
                    criteria_or_payload=gate_payload,
                    nonce=nonce,
                )
                storage.put(
                    tenant_id,
                    "gates",
                    {
                        "tenant_id": tenant_id,
                        "gate_id": f"gate_s1_{node_id[:16]}_{short_handle or idx}",
                        "node_id": node_id,
                        "unlocks_node_id": None,
                        "gate_kind": "action",
                        "action_verb": "send_draft",
                        "criteria_or_payload_json": canonical_json(gate_payload),
                        "nonce": nonce,
                        "payload_hash": ghash,
                        "status": "STAGED",
                        "auto_pass_on_source_done": 0,
                        "staged_by": author_id,
                        "approved_by": None,
                        "approval_sig": None,
                        "created_at": ts_utc,
                        "resolved_at": None,
                    },
                )
                staged_gates += 1

        final_status = _map_v1_status(folded_state.get("stage"), None)
        storage.put(
            tenant_id,
            "nodes",
            {
                **initial_node_row,
                "title": title,
                "owner_id": owner_id,
                "tags_json": canonical_json(sorted(tags)),
                "promise_json": canonical_json(folded_promise),
                "state_json": canonical_json(folded_state),
                "status": final_status,
                "version": len(lines),
                "updated_at": latest_ts,
            },
            expected_version=0,
        )
        migrated_nodes.append(node_id)

    return migrated_nodes, migrated_commits, staged_gates


def migrate_v1_directory(
    v1_root: str | Path,
    storage: StorageBackend,
    *,
    tenant_id: str = "default",
    default_owner: str = "operator",
    import_rules: bool = True,
) -> dict[str, Any]:
    """Import a v1 plain-file spine (cases/ or workspace/) or redesign slice-1 spine (workspaces/) into v2."""
    validate_tenant_id(tenant_id)
    root = Path(v1_root)
    cases_dir = root / "cases"
    workspace_singular_dir = root / "workspace"
    workspaces_dir = root / "workspaces"
    if (
        not cases_dir.is_dir()
        and not workspace_singular_dir.is_dir()
        and not workspaces_dir.is_dir()
    ):
        raise ValidationError(
            f"Neither cases/, workspace/ (v1/v1.5 plainfile), nor workspaces/ (slice-1) found at {root}"
        )

    storage.init_tenant(tenant_id)
    engine = SpineEngine(storage)

    migrated_nodes: list[str] = []
    migrated_commits = 0
    staged_gates = 0
    migrated_rules = 0

    with storage.transaction(tenant_id):
        if import_rules:
            migrated_rules = _migrate_rules_from_v1_tree(
                root,
                storage,
                tenant_id,
                default_owner,
                import_starter_kernel=True,
            )

        if cases_dir.is_dir():
            c_nodes, c_commits = _migrate_plainfile_cases(
                cases_dir, storage, tenant_id, default_owner
            )
            migrated_nodes.extend(c_nodes)
            migrated_commits += c_commits

        if workspace_singular_dir.is_dir():
            ws1_nodes, ws1_commits = _migrate_plainfile_cases(
                workspace_singular_dir,
                storage,
                tenant_id,
                default_owner,
                require_spine_ledger_or_promise=True,
            )
            migrated_nodes.extend(ws1_nodes)
            migrated_commits += ws1_commits

        if workspaces_dir.is_dir():
            w_nodes, w_commits, w_gates = _migrate_slice1_workspaces(
                workspaces_dir, storage, tenant_id, default_owner
            )
            migrated_nodes.extend(w_nodes)
            migrated_commits += w_commits
            staged_gates += w_gates

    engine.migrate_legacy_ledger(tenant_id)
    report = engine.doctor(tenant_id)
    if not report.healthy:
        raise ValidationError(
            f"v1 migration failed doctor verification: {[i.model_dump() for i in report.issues]}"
        )

    return {
        "tenant_id": tenant_id,
        "migrated_nodes": migrated_nodes,
        "migrated_commits": migrated_commits,
        "migrated_rules": migrated_rules,
        "staged_gates": staged_gates,
        "doctor_healthy": report.healthy,
    }
