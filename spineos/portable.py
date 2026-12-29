"""Deterministic .spine JSONL snapshot export/import and read-only Markdown mirror."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from spineos.engine import SpineEngine
from spineos.hashing import canonical_json, sha256_hex
from spineos.models import DoctorReport, Principal, ValidationError
from spineos.storage.base import SCHEMA_TABLES, StorageBackend, validate_tenant_id

SNAPSHOT_FORMAT = "spineos.v2.jsonl"
EXPORT_TABLE_ORDER: tuple[str, ...] = (
    "principals",
    "contracts",
    "rules",
    "nodes",
    "contract_bindings",
    "commits",
    "gates",
    "proposals",
)


def _topological_sort_nodes(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order nodes topologically (parents before children) with deterministic ID tie-breaking."""
    by_id = {n["node_id"]: n for n in nodes}
    children: dict[str | None, list[str]] = {}
    for n in nodes:
        pid = n["parent_id"] if n["parent_id"] in by_id else None
        children.setdefault(pid, []).append(n["node_id"])
    for k in children:
        children[k].sort()

    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()

    def visit(nid: str) -> None:
        if nid in visited:
            return
        visited.add(nid)
        ordered.append(by_id[nid])
        for cid in children.get(nid, []):
            visit(cid)

    for root_id in children.get(None, []):
        visit(root_id)
    for nid in sorted(by_id.keys()):
        visit(nid)
    return ordered


def export_snapshot(
    storage: StorageBackend,
    tenant_id: str,
    out_path: str | Path,
    *,
    include_principals: bool = True,
) -> dict[str, Any]:
    """Export deterministic sorted JSONL .spine archive for tenant_id."""
    validate_tenant_id(tenant_id)
    storage.init_tenant(tenant_id)
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    lines: list[str] = []
    counts: dict[str, int] = {}

    table_orders: dict[str, list[tuple[str, str]]] = {
        "principals": [("actor_id", "ASC")],
        "contracts": [("contract_id", "ASC")],
        "rules": [("rule_id", "ASC")],
        "nodes": [("node_id", "ASC")],
        "contract_bindings": [("node_id", "ASC"), ("contract_id", "ASC")],
        "commits": [("node_id", "ASC"), ("node_version", "ASC")],
        "gates": [("gate_id", "ASC")],
        "proposals": [("proposal_id", "ASC")],
    }

    record_lines: list[str] = []
    for table in EXPORT_TABLE_ORDER:
        if table == "principals" and not include_principals:
            counts[table] = 0
            continue
        rows = storage.query(tenant_id, table, order_by=table_orders[table])
        if table == "nodes":
            rows = _topological_sort_nodes(rows)
        spec = SCHEMA_TABLES[table]
        counts[table] = len(rows)
        for r in rows:
            clean_row = {col: r[col] for col in spec.columns}
            record_lines.append(
                canonical_json({"_table": table, "row": clean_row})
            )

    body_checksum = sha256_hex("\n".join(record_lines))
    header = canonical_json(
        {
            "_type": "spine_header",
            "checksum_sha256": body_checksum,
            "counts": counts,
            "format": SNAPSHOT_FORMAT,
            "tenant_id": tenant_id,
        }
    )
    lines.append(header)
    lines.extend(record_lines)

    content = "\n".join(lines) + "\n"
    dest.write_text(content, encoding="utf-8")
    return {
        "tenant_id": tenant_id,
        "path": str(dest),
        "checksum_sha256": body_checksum,
        "counts": counts,
    }


def import_snapshot(
    storage: StorageBackend,
    in_path: str | Path,
    *,
    target_tenant_id: str | None = None,
) -> DoctorReport:
    """Import a .spine JSONL archive into storage and run full doctor verification."""
    src = Path(in_path)
    raw_lines = [ln for ln in src.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not raw_lines:
        raise ValidationError("Empty .spine snapshot file")

    header = json.loads(raw_lines[0])
    if header.get("_type") != "spine_header" or header.get("format") != SNAPSHOT_FORMAT:
        raise ValidationError("Invalid .spine snapshot header")

    record_lines = raw_lines[1:]
    actual_checksum = sha256_hex("\n".join(record_lines))
    if actual_checksum != header.get("checksum_sha256"):
        raise ValidationError(
            f"Snapshot checksum mismatch: expected {header.get('checksum_sha256')}, got {actual_checksum}"
        )

    tenant_id = target_tenant_id or header["tenant_id"]
    validate_tenant_id(tenant_id)
    storage.init_tenant(tenant_id)

    parsed_records: list[tuple[str, dict[str, Any]]] = []
    for ln in record_lines:
        item = json.loads(ln)
        tbl = item["_table"]
        if tbl not in SCHEMA_TABLES:
            raise ValidationError(f"Unknown table {tbl!r} in snapshot")
        row = dict(item["row"])
        row["tenant_id"] = tenant_id
        spec = SCHEMA_TABLES[tbl]
        for col in spec.columns:
            if col not in row:
                if col in ("reason",):
                    row[col] = ""
                elif col in ("revoked", "require_signed_approvals", "require_change_reason"):
                    row[col] = 0
                elif col == "expires_at":
                    row[col] = None
                else:
                    row[col] = None
        # Re-compute commit hash if importing into a renamed target_tenant_id is unsupported;
        # enforce exact tenant_id match when commits exist to preserve event_hash integrity!
        if tbl == "commits" and target_tenant_id and target_tenant_id != header["tenant_id"]:
            raise ValidationError(
                "Cannot rewrite tenant_id when importing hash-chained commits (tenant_id is part of event_hash)"
            )
        parsed_records.append((tbl, row))

    with storage.transaction(tenant_id):
        for tbl, row in parsed_records:
            storage.put(tenant_id, tbl, row)

    engine = SpineEngine(storage)
    engine.migrate_legacy_ledger(tenant_id)
    report = engine.doctor(tenant_id)
    if not report.healthy:
        raise ValidationError(
            f"Imported snapshot failed doctor verification: {[i.model_dump() for i in report.issues]}"
        )
    return report


def render_markdown_mirror(
    engine: SpineEngine,
    tenant_id: str,
    out_dir: str | Path,
) -> list[Path]:
    """Generate a deterministic read-only Markdown mirror of a tenant's program tree."""
    validate_tenant_id(tenant_id)
    dest_root = Path(out_dir)
    dest_root.mkdir(parents=True, exist_ok=True)

    mirror_principal = Principal(
        tenant_id=tenant_id,
        actor_id="system:mirror",
        role="auditor",
        allowed_roots=["*"],
    )
    orient = engine.orient(mirror_principal)
    nodes = engine.storage.query(tenant_id, "nodes", order_by=[("node_id", "ASC")])

    written: list[Path] = []
    index_lines = [
        f"# SpineOS Read-Only Mirror — `{tenant_id}`",
        "",
        "> **READ-ONLY MIRROR**: Do not edit these Markdown files directly. All mutations go through the SpineOS v2 REST / MCP API.",
        "",
        "## Active Kernel Rules",
    ]
    if orient.kernel_rules:
        for kr in orient.kernel_rules:
            index_lines.append(f"- **`{kr.rule_id}`**: {kr.statement}")
    else:
        index_lines.append("- None.")

    index_lines.extend(["", "## Program Nodes"])
    for n in nodes:
        nid = n["node_id"]
        index_lines.append(
            f"- [`{nid}`](nodes/{nid}.md) — **{n['title']}** (`{n['status']}`, v{n['version']})"
        )

    index_path = dest_root / "INDEX.md"
    index_path.write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    written.append(index_path)

    nodes_dir = dest_root / "nodes"
    nodes_dir.mkdir(parents=True, exist_ok=True)
    for n in nodes:
        nid = n["node_id"]
        sitrep = engine.sitrep(mirror_principal, node_id=nid)
        open_view = engine.open_node(mirror_principal, node_id=nid)

        body = [
            sitrep["markdown"].rstrip(),
            "",
            "## PROMISE CHAIN",
        ]
        for pc in open_view.promise_chain:
            body.append(f"- **`{pc.node_id}` ({pc.title})**: `{canonical_json(pc.promise)}`")
        body.extend(["", "## PINNED DECISIONS & AMENDMENTS"])
        non_dead_pinned = [c for c in open_view.pinned_memory if c.kind != "dead_end"]
        if non_dead_pinned:
            for c in non_dead_pinned:
                body.append(f"- **[v{c.node_version} {c.kind}]** {c.summary} (`{c.event_hash[:12]}`)")
        else:
            body.append("- None.")

        node_md_path = nodes_dir / f"{nid}.md"
        node_md_path.write_text("\n".join(body) + "\n", encoding="utf-8")
        written.append(node_md_path)

    return written
