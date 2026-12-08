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

from spineos.client_cli import execute_universal_command, register_universal_subparsers
from spineos.dogma import get_dogma, set_dogma
from spineos.engine import SpineEngine
from spineos.lessons import seed_rulepack, seed_starter_rules
from spineos.migrate_v1 import migrate_v1_directory
from spineos.models import Principal, SpineError
from spineos.onboard import load_records_from_file, onboard_file_dump, onboard_records
from spineos.portable import export_snapshot, import_snapshot, render_markdown_mirror
from spineos.server.auth import Authenticator
from spineos.server.http_api import create_app
from spineos.server.mcp_server import build_mcp_server
from spineos.skill_installer import ALL_SKILL_TARGETS, install_skills_for_target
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
    parser.add_argument(
        "-p",
        "--profile",
        default=None,
        help="Named server/tenant connection profile from profiles.json (for client commands)",
    )
    parser.add_argument(
        "--profiles-file",
        default=None,
        help="Optional path to profiles.json (defaults to ~/.config/spineos/profiles.json)",
    )
    parser.add_argument(
        "--delegated-actor",
        default=None,
        help="Optional X-Spine-Delegated-Actor override (e.g. agent:gemini)",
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
        choices=["starter", "fintech-sarb", "science-google"],
        default=None,
        help="Optional domain governance rulepack (e.g. 'fintech-sarb', 'science-google')",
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

    p_skills = sub.add_parser(
        "install-skills",
        help="Install versioned spineos-v2-* skills into user-global agent configs outside Git",
    )
    p_skills.add_argument(
        "--target",
        choices=[*ALL_SKILL_TARGETS, "all"],
        default="antigravity",
        help="Agent platform target (default: antigravity)",
    )
    p_skills.add_argument(
        "--dest",
        default=None,
        help="Optional explicit destination root (only valid with a single --target)",
    )
    p_skills.add_argument(
        "--check-repo",
        action="append",
        default=[],
        help="Existing repository path(s) whose .claude/.agents/.github skills must not collide",
    )
    p_skills.add_argument(
        "--spine-bin",
        default=None,
        help="Explicit spineos executable path embedded in SKILL.md",
    )
    p_skills.add_argument(
        "--allow-git-workspace",
        action="store_true",
        help="Allow writing inside a Git repo (automatically adds local .git/info/exclude rule)",
    )
    p_skills.add_argument(
        "--force",
        action="store_true",
        help="Allow overwriting an existing unmanaged directory",
    )

    p_group = sub.add_parser(
        "group",
        help="Group root operations (e.g. 'group init' to bootstrap a group tenant + tokens)",
    )
    group_sub = p_group.add_subparsers(dest="group_action", required=True)
    p_ginit = group_sub.add_parser(
        "init",
        help="Initialize a group root tenant with kernel rules, master+agent tokens, and connect card",
    )
    p_ginit.add_argument("group_id", help="Group / tenant ID (e.g. chreod, acme)")
    p_ginit.add_argument("--owner", required=True, help="Master owner actor_id or email")
    p_ginit.add_argument("--agent", default="worker_agent", help="Default scoped agent actor_id")
    p_ginit.add_argument(
        "--rulepack",
        choices=["starter", "fintech-sarb", "science-google"],
        default="starter",
        help="Starter or domain governance rulepack (default: starter)",
    )
    p_ginit.add_argument(
        "--url",
        default="http://127.0.0.1:8420",
        help="Server URL printed in the zero-context connect prompt",
    )

    p_dogma = sub.add_parser(
        "playbook",
        aliases=["dogma"],
        help="Inspect or amend a project's Playbook / Central Dogma (inherited by all sub-tracks)",
    )
    dogma_sub = p_dogma.add_subparsers(dest="dogma_action", required=True)
    p_dshow = dogma_sub.add_parser("show", help="Show the Central Dogma governing a node/project")
    p_dshow.add_argument("node_id", help="Project root or child node_id")
    p_dshow.add_argument("--tenant", default="default", help="Tenant ID")
    p_dshow.add_argument("--actor", default="admin", help="Actor ID")

    p_dset = dogma_sub.add_parser(
        "set", help="Amend a project root's Central Dogma (owner-only, propagated via dogma:<root>)"
    )
    p_dset.add_argument("node_id", help="Project root or child node_id")
    p_dset.add_argument("--tenant", default="default", help="Tenant ID")
    p_dset.add_argument("--owner", default="admin", help="Owner actor_id")
    p_dset.add_argument(
        "--stage",
        action="append",
        dest="pipeline",
        default=None,
        help="Ordered directional pipeline stage (repeatable, e.g. --stage Literature --stage Axioms --stage Conclusions)",
    )
    p_dset.add_argument(
        "--rule",
        action="append",
        dest="rules_of_engagement",
        default=None,
        help="Cycle rule of engagement inherited by all child tracks (repeatable)",
    )
    p_dset.add_argument(
        "--forbidden",
        action="append",
        dest="forbidden",
        default=None,
        help="Forbidden workflow shortcut / backwards-flow violation (repeatable)",
    )
    p_dset.add_argument("--thesis", default=None, help="Core project thesis & falsifiable goal")
    p_dset.add_argument(
        "--non-goal",
        action="append",
        dest="non_goals",
        default=None,
        help="Explicit non-goal (repeatable)",
    )
    p_dset.add_argument(
        "--invariant",
        action="append",
        dest="invariants",
        default=None,
        help="Non-negotiable invariant rule inherited by all child tracks (repeatable)",
    )
    p_dset.add_argument("--summary", default=None, help="Commit summary for promise_amend")

    register_universal_subparsers(sub)
    return parser


_UNIVERSAL_CLIENT_COMMANDS = frozenset(
    {"profile", "seed", "project", "node", "prep", "gate", "review", "contract"}
)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "install-skills":
        if args.dest and args.target == "all":
            print(
                json.dumps(
                    {"ok": False, "error": "--dest cannot be combined with --target all"},
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 1
        targets = list(ALL_SKILL_TARGETS) if args.target == "all" else [args.target]
        dest_path = Path(args.dest).expanduser() if args.dest else None
        try:
            results = [
                install_skills_for_target(
                    t,  # type: ignore[arg-type]
                    dest_root=dest_path,
                    spine_bin=args.spine_bin,
                    allow_git_workspace=args.allow_git_workspace,
                    force=args.force,
                    check_repos=args.check_repo or None,
                )
                for t in targets
            ]
        except SpineError as exc:
            print(json.dumps({"ok": False, **exc.to_dict()}, indent=2), file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "results": results}, indent=2))
        return 0

    if args.command in _UNIVERSAL_CLIENT_COMMANDS:
        pf_path = Path(args.profiles_file).expanduser() if args.profiles_file else None
        return execute_universal_command(args, profiles_path=pf_path)

    db_shorthand = getattr(args, "serve_db", None) or getattr(args, "db", None)
    eff_data_dir = str(Path(db_shorthand).parent) if db_shorthand else args.data_dir
    storage = build_storage(eff_data_dir, args.pg_dsn)
    engine = SpineEngine(storage)

    if args.command == "group" and args.group_action == "init":
        owner_token = f"spn_{secrets.token_urlsafe(24)}"
        agent_token = f"spn_{secrets.token_urlsafe(24)}"
        owner_p = engine.register_principal(
            tenant_id=args.group_id,
            actor_id=args.owner,
            role="owner",
            raw_token=owner_token,
            allowed_roots=["*"],
        )
        engine.register_principal(
            tenant_id=args.group_id,
            actor_id=args.agent,
            role="agent",
            raw_token=agent_token,
            allowed_roots=["*"],
        )
        seeded = seed_rulepack(engine, owner_p, args.rulepack)
        base_url = args.url.rstrip("/")
        print(
            json.dumps(
                {
                    "group_id": args.group_id,
                    "owner": args.owner,
                    "agent": args.agent,
                    "rulepack": args.rulepack,
                    "seeded_rules": [r.rule_id for r in seeded],
                    "owner_token": owner_token,
                    "agent_token": agent_token,
                    "connect_prompt": (
                        f"Meet SpineOS at {base_url} (token: {owner_token}). "
                        "Run orient and ask which project to /seed."
                    ),
                },
                indent=2,
            )
        )
        return 0

    if args.command in ("playbook", "dogma"):
        if args.dogma_action == "show":
            p = Principal(
                tenant_id=args.tenant,
                actor_id=args.actor,
                role="owner",
                allowed_roots=["*"],
            )
            print(json.dumps(get_dogma(engine, p, node_id=args.node_id), indent=2))
            return 0
        if args.dogma_action == "set":
            p = Principal(
                tenant_id=args.tenant,
                actor_id=args.owner,
                role="owner",
                allowed_roots=["*"],
            )
            out = set_dogma(
                engine,
                p,
                node_id=args.node_id,
                pipeline=args.pipeline,
                rules_of_engagement=args.rules_of_engagement,
                forbidden=args.forbidden,
                thesis=args.thesis,
                non_goals=args.non_goals,
                invariants=args.invariants,
                summary=args.summary,
            )
            print(json.dumps(out, indent=2))
            return 0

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
