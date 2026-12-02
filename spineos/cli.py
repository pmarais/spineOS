"""Admin and local operator CLI for SpineOS v2."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
from pathlib import Path

import uvicorn

from spineos.engine import SpineEngine
from spineos.lessons import seed_rulepack, seed_starter_rules
from spineos.migrate_v1 import migrate_v1_directory
from spineos.models import Principal
from spineos.onboard import load_records_from_file, onboard_file_dump, onboard_records
from spineos.portable import export_snapshot, import_snapshot, render_markdown_mirror
from spineos.server.auth import Authenticator
from spineos.server.http_api import create_app
from spineos.server.mcp_server import build_mcp_server
from spineos.storage.base import StorageBackend
from spineos.storage.sqlite import SQLiteBackend


def build_storage(data_dir: str, pg_dsn: str | None = None) -> StorageBackend:
    dsn = pg_dsn or os.environ.get("SPINE_PG_DSN")
    if dsn:
        from spineos.storage.postgres import PostgresBackend

        return PostgresBackend(dsn)
    return SQLiteBackend(data_dir)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spineos",
        description="SpineOS v2 — Institutional memory & operational state engine CLI",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("SPINE_DATA_DIR", ".spine_data"),
        help="Directory for SQLite per-tenant .db files (default: .spine_data)",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional SQLite .db path shorthand (uses parent directory as --data-dir)",
    )
    parser.add_argument(
        "--pg-dsn",
        default=None,
        help="Optional PostgreSQL DSN (overrides --data-dir)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize tenant storage and mint initial owner token")
    p_init.add_argument("--tenant", default="default", help="Tenant ID")
    p_init.add_argument("--owner", default="admin", help="Initial owner actor_id")
    p_init.add_argument(
        "--with-starter-rules",
        action="store_true",
        help="Seed the 10 production-earned starter kernel invariants",
    )
    p_init.add_argument(
        "--rulepack",
        choices=["starter", "fintech-sarb"],
        default=None,
        help="Optional domain governance rulepack (e.g. 'fintech-sarb' for SARB/PA/FSCA AI controls)",
    )

    p_mint = sub.add_parser("token-mint", help="Mint a Bearer token for a principal")
    p_mint.add_argument("--tenant", default="default", help="Tenant ID")
    p_mint.add_argument("--actor", required=True, help="Principal actor_id")
    p_mint.add_argument(
        "--role",
        choices=["owner", "operator", "agent", "auditor"],
        required=True,
        help="RBAC role",
    )
    p_mint.add_argument(
        "--roots",
        default="*",
        help="Comma-separated allowed root node_ids or '*'",
    )
    p_mint.add_argument("--ed25519-pubkey", default=None, help="Optional hex/base64 Ed25519 pubkey")
    p_mint.add_argument("--token", default=None, help="Explicit raw token (generated if omitted)")

    p_serve = sub.add_parser("serve", help="Run SpineOS v2 HTTP + Remote MCP server (or --stdio)")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument("--db", dest="serve_db", default=None, help="Optional SQLite .db path shorthand")
    p_serve.add_argument("--stdio", action="store_true", help="Run MCP server over stdio")

    p_doc = sub.add_parser("doctor", help="Verify cryptographic hash chains and state parity")
    p_doc.add_argument("--tenant", default="default", help="Tenant ID")

    p_exp = sub.add_parser("export", help="Export deterministic .spine JSONL snapshot")
    p_exp.add_argument("--tenant", default="default", help="Tenant ID")
    p_exp.add_argument("--out", required=True, help="Output .spine path")
    p_exp.add_argument(
        "--exclude-principals",
        action="store_true",
        help="Omit principals table from snapshot",
    )
    p_exp.add_argument("--mirror-dir", default=None, help="Optional read-only Markdown mirror dir")

    p_imp = sub.add_parser("import", help="Import a .spine JSONL snapshot and run doctor")
    p_imp.add_argument("--in", dest="in_path", required=True, help="Input .spine path")
    p_imp.add_argument("--tenant", default=None, help="Optional target tenant assertion")

    p_mig = sub.add_parser("migrate-v1", help="Import plain-file v1 cases/ directory into v2")
    p_mig.add_argument("--v1-dir", required=True, help="Path to v1 spine root containing cases/")
    p_mig.add_argument("--tenant", default="default", help="Target v2 tenant ID")
    p_mig.add_argument("--owner", default="operator", help="Default owner actor_id")

    p_onb = sub.add_parser(
        "onboard",
        help="Onboard structured exports (.csv/.tsv/.json/.jsonl) or raw file dumps (--from-dir)",
    )
    p_onb.add_argument("--tenant", default="default", help="Target tenant ID")
    p_onb.add_argument("--actor", default="admin", help="Operator/owner actor_id")
    src_group = p_onb.add_mutually_exclusive_group(required=True)
    src_group.add_argument(
        "--from-file",
        default=None,
        help="Path to structured .csv, .tsv, .json, or .jsonl export",
    )
    src_group.add_argument(
        "--from-dir",
        default=None,
        help="Path to unstructured or mixed directory / dataroom file dump",
    )
    p_onb.add_argument("--source", default="external", help="Source system label (e.g. jira, linear, dataroom)")
    p_onb.add_argument("--root-id", default=None, help="Intake root node_id")
    p_onb.add_argument("--title", default=None, help="Optional intake root title")
    p_onb.add_argument(
        "--authoritative",
        action="store_true",
        help="Create authoritative nodes directly (default quarantines as exploratory=true)",
    )
    p_onb.add_argument(
        "--unlocks-node",
        default=None,
        help="Optional downstream node_id locked by an epistemic stage-gate until onboarding passes",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    db_shorthand = getattr(args, "serve_db", None) or getattr(args, "db", None)
    eff_data_dir = str(Path(db_shorthand).parent) if db_shorthand else args.data_dir
    storage = build_storage(eff_data_dir, args.pg_dsn)
    engine = SpineEngine(storage)

    if args.command == "init":
        raw_token = f"spn_{secrets.token_urlsafe(24)}"
        principal = engine.register_principal(
            tenant_id=args.tenant,
            actor_id=args.owner,
            role="owner",
            raw_token=raw_token,
            allowed_roots=["*"],
        )
        seeded_kernels = 0
        seeded_tags = 0
        seeded_actions = 0
        chosen_pack = args.rulepack or ("starter" if args.with_starter_rules else None)
        if chosen_pack:
            seeded = (
                seed_starter_rules(engine, principal)
                if chosen_pack == "starter"
                else seed_rulepack(engine, principal, chosen_pack)
            )
            seeded_kernels = sum(1 for r in seeded if r.tier == "kernel")
            seeded_tags = sum(1 for r in seeded if r.tier == "tag")
            seeded_actions = sum(1 for r in seeded if r.tier == "action")
        print(
            json.dumps(
                {
                    "tenant_id": principal.tenant_id,
                    "actor_id": principal.actor_id,
                    "role": principal.role,
                    "rulepack": chosen_pack,
                    "seeded_kernel_rules": seeded_kernels,
                    "seeded_tag_rules": seeded_tags,
                    "seeded_action_rules": seeded_actions,
                    "bearer_token": raw_token,
                },
                indent=2,
            )
        )
        return 0

    if args.command == "token-mint":
        raw_token = args.token or f"spn_{secrets.token_urlsafe(24)}"
        roots = [r.strip() for r in args.roots.split(",") if r.strip()]
        principal = engine.register_principal(
            tenant_id=args.tenant,
            actor_id=args.actor,
            role=args.role,
            raw_token=raw_token,
            allowed_roots=roots,
            ed25519_pubkey=args.ed25519_pubkey,
        )
        print(
            json.dumps(
                {
                    "tenant_id": principal.tenant_id,
                    "actor_id": principal.actor_id,
                    "role": principal.role,
                    "allowed_roots": principal.allowed_roots,
                    "bearer_token": raw_token,
                },
                indent=2,
            )
        )
        return 0

    if args.command == "serve":
        if args.stdio:
            mcp_srv = build_mcp_server(engine, authenticator=Authenticator(storage))
            asyncio.run(mcp_srv.run_stdio_async())
            return 0
        app = create_app(engine)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.command == "doctor":
        report = engine.doctor(args.tenant)
        print(json.dumps(report.model_dump(), indent=2))
        return 0 if report.healthy else 1

    if args.command == "export":
        res = export_snapshot(
            storage,
            args.tenant,
            args.out,
            include_principals=not args.exclude_principals,
        )
        if args.mirror_dir:
            mirror_files = render_markdown_mirror(engine, args.tenant, args.mirror_dir)
            res["mirror_files_count"] = len(mirror_files)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "import":
        report = import_snapshot(storage, args.in_path, target_tenant_id=args.tenant)
        print(json.dumps(report.model_dump(), indent=2))
        return 0

    if args.command == "migrate-v1":
        res = migrate_v1_directory(
            args.v1_dir,
            storage,
            tenant_id=args.tenant,
            default_owner=args.owner,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "onboard":
        existing_p = storage.get_one(args.tenant, "principals", {"actor_id": args.actor})
        if existing_p is not None:
            principal = Principal(
                tenant_id=args.tenant,
                actor_id=existing_p["actor_id"],
                role=existing_p["role"],
                allowed_roots=json.loads(existing_p["allowed_roots_json"]),
                ed25519_pubkey=existing_p.get("ed25519_pubkey"),
            )
        else:
            principal = Principal(
                tenant_id=args.tenant,
                actor_id=args.actor,
                role="owner",
                allowed_roots=["*"],
            )

        exploratory = not args.authoritative
        if args.from_file:
            recs = load_records_from_file(args.from_file)
            res = onboard_records(
                engine,
                principal,
                records=recs,
                source_system=args.source,
                root_node_id=args.root_id,
                root_title=args.title,
                exploratory=exploratory,
            )
        else:
            res = onboard_file_dump(
                engine,
                principal,
                dump_dir=args.from_dir,
                intake_node_id=args.root_id or f"intake_{args.source}",
                title=args.title,
                exploratory=exploratory,
                unlock_target_node_id=args.unlocks_node,
            )
        print(json.dumps(res, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
