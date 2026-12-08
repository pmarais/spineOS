"""Versioned SpineOS v2 multi-platform skill & plugin installer with anti-git-leak and repo-skill collision guards.

Safety Guarantees:
  1. Explicit `spineos-v2-*` version namespace (`spineos-v2-seed`, `spineos-v2-project`,
     `spineos-v2-gate`, `spineos-v2-intake`) — zero overlap with existing company/Claude repo
     skills (`seed`, `client`, `onboard`, `sync`, `build`, `ops`, `docx`, `literature-*`, etc.).
  2. Claude Code target sets `disable-model-invocation: true` so SpineOS v2 NEVER auto-triggers
     during normal repo workflows; it runs ONLY when explicitly invoked via `/spineos-v2-*`.
  3. Hard Git-repository refusal: refuses to write into any directory enclosed by `.git` (preventing
     `/ops sync` or `git add` from ever sweeping experimental v2 skills into a company commit).
  4. Repo skill collision auditor (`audit_repo_skill_collisions`) verifies zero name/command overlap
     against all `.claude/skills`, `.claude/commands`, `.agents/skills`, and `.github/skills` in
     any referenced repository before installing.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any, Literal

from spineos.engine import SpineEngine
from spineos.models import ValidationError
from spineos.server.http_api import create_app
from spineos.storage.sqlite import SQLiteBackend

SkillTarget = Literal["antigravity", "claude", "codex", "copilot", "chatgpt"]
ALL_SKILL_TARGETS: tuple[SkillTarget, ...] = (
    "antigravity",
    "claude",
    "codex",
    "copilot",
    "chatgpt",
)

MANAGED_MARKER = ".spineos-v2-managed.json"
PLUGIN_DIR_NAME = "spineos-v2"
SKILL_PREFIX = "spineos-v2-"

LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <rect x="24" y="24" width="208" height="208" rx="44" fill="#0F172A" stroke="#38BDF8" stroke-width="8"/>
  <line x1="92" y1="68" x2="92" y2="188" stroke="#38BDF8" stroke-width="10" stroke-linecap="round"/>
  <circle cx="92" cy="76" r="14" fill="#38BDF8"/>
  <circle cx="92" cy="128" r="14" fill="#22C55E"/>
  <circle cx="92" cy="180" r="14" fill="#F59E0B"/>
  <line x1="106" y1="76" x2="168" y2="76" stroke="#E2E8F0" stroke-width="8" stroke-linecap="round"/>
  <line x1="106" y1="128" x2="182" y2="128" stroke="#E2E8F0" stroke-width="8" stroke-linecap="round"/>
  <line x1="106" y1="180" x2="154" y2="180" stroke="#E2E8F0" stroke-width="8" stroke-linecap="round"/>
  <text x="184" y="192" font-family="system-ui, sans-serif" font-size="34" font-weight="800" fill="#38BDF8" text-anchor="middle">v2</text>
</svg>
"""


def resolve_spineos_bin(explicit_bin: str | None = None) -> str:
    """Resolve the absolute `spineos` CLI binary path for deterministic shell invocation."""
    if explicit_bin:
        return str(Path(explicit_bin).expanduser().resolve())
    sibling = Path(sys.executable).resolve().parent / "spineos"
    if sibling.is_file():
        return str(sibling)
    which = shutil.which("spineos")
    if which:
        return str(Path(which).resolve())
    return f"{Path(sys.executable).resolve()} -m spineos.cli"


def find_enclosing_git_root(path: Path) -> Path | None:
    """Walk upward from `path` to check if it resides inside any Git working tree."""
    cur = path.expanduser().resolve(strict=False)
    for candidate in (cur, *cur.parents):
        git_marker = candidate / ".git"
        if git_marker.exists():
            return candidate
    return None


def discover_existing_repo_skills(repo_path: str | Path) -> set[str]:
    """Collect all skill and slash-command identifiers inside an existing repository."""
    root = Path(repo_path).expanduser().resolve()
    discovered: set[str] = set()
    skill_roots = (
        root / ".claude" / "skills",
        root / ".agents" / "skills",
        root / ".agent" / "skills",
        root / ".github" / "skills",
    )
    for sr in skill_roots:
        if sr.is_dir():
            for child in sr.iterdir():
                if child.is_dir() and not child.name.startswith("."):
                    discovered.add(child.name.lower())
    cmd_roots = (
        root / ".claude" / "commands",
        root / ".github" / "prompts",
    )
    for cr in cmd_roots:
        if cr.is_dir():
            for f in cr.iterdir():
                if f.is_file() and not f.name.startswith("."):
                    stem = f.name.split(".", 1)[0].lower()
                    discovered.add(stem)
    return discovered


def audit_repo_skill_collisions(
    proposed_skill_names: list[str] | set[str],
    repo_paths: list[str | Path],
) -> dict[str, Any]:
    """Verify zero exact or unprefixed collisions against existing repo skills/commands."""
    proposed = {n.lower() for n in proposed_skill_names}
    checked_repos: dict[str, int] = {}
    collisions: list[dict[str, str]] = []

    for rp in repo_paths:
        p = Path(rp).expanduser().resolve()
        existing = discover_existing_repo_skills(p)
        checked_repos[str(p)] = len(existing)
        overlap = sorted(proposed & existing)
        for name in overlap:
            collisions.append({"repo": str(p), "skill": name})

    if collisions:
        raise ValidationError(
            f"Refusing install due to skill name collision with existing repository skills: {collisions}"
        )
    return {
        "proposed_skills": sorted(proposed),
        "checked_repositories": checked_repos,
        "collisions": [],
    }


def _ensure_local_git_exclude(git_root: Path, target_path: Path) -> None:
    """Add `target_path` to `.git/info/exclude` (never committed) when `--allow-git-workspace` is used."""
    git_dir = git_root / ".git"
    if git_dir.is_file():
        raw = git_dir.read_text(encoding="utf-8").strip()
        if raw.startswith("gitdir:"):
            git_dir = (git_root / raw.split(":", 1)[1].strip()).resolve()
    exclude_file = git_dir / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    rel = target_path.expanduser().resolve(strict=False).relative_to(git_root.resolve())
    pattern = f"/{rel.as_posix().rstrip('/')}/"
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    if pattern not in existing.splitlines():
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        exclude_file.write_text(
            f"{existing}{prefix}# SpineOS v2 local-only skill guard\n{pattern}\n",
            encoding="utf-8",
        )


def _assert_safe_destination(
    dest: Path,
    *,
    allow_git_workspace: bool = False,
    force: bool = False,
) -> Path:
    resolved = dest.expanduser().resolve(strict=False)
    git_root = find_enclosing_git_root(resolved)
    if git_root is not None and not allow_git_workspace:
        raise ValidationError(
            f"Refusing to install SpineOS v2 skills inside Git repository {str(git_root)!r} "
            f"(target: {str(resolved)!r}) to prevent accidental commits (e.g. `/ops sync`). "
            "Install to user-global config (default) or pass --allow-git-workspace to exclude via .git/info/exclude."
        )
    if resolved.exists() and any(resolved.iterdir()):
        marker = resolved / MANAGED_MARKER
        if not marker.is_file() and not force:
            raise ValidationError(
                f"Destination {str(resolved)!r} already exists and was not created by SpineOS v2 "
                f"(missing {MANAGED_MARKER}). Refusing to overwrite foreign customization without --force."
            )
    if git_root is not None and allow_git_workspace:
        _ensure_local_git_exclude(git_root, resolved)
    return resolved


def _write_managed_marker(dest: Path, target: str) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    marker = dest / MANAGED_MARKER
    marker.write_text(
        json.dumps(
            {
                "managed_by": "spineos-v2",
                "version": "2.0.0",
                "target": target,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _frontmatter(
    *,
    name: str,
    description: str,
    claude_manual_only: bool = False,
) -> str:
    extra = (
        "version: 2.0.0\n"
        "user-invocable: true\n"
        "disable-model-invocation: true\n"
        if claude_manual_only
        else ""
    )
    return (
        "---\n"
        f"name: {name}\n"
        "description: >-\n"
        f"  {description}\n"
        f"{extra}"
        "---\n\n"
    )


def render_v2_skills(
    spine_bin: str,
    *,
    claude_manual_only: bool = False,
) -> dict[str, str]:
    """Return `{skill_name: SKILL_MD_CONTENT}` strictly namespaced with `spineos-v2-`."""
    qbin = f'"{spine_bin}"' if " " in spine_bin and not spine_bin.endswith("cli") else spine_bin

    isolation_banner = (
        "> **Strict Repository & Skill Isolation Guardrail:**\n"
        "> - This skill belongs **exclusively to SpineOS v2** (`~/.config/spineos/v2/profiles.json`, outside Git).\n"
        "> - **NEVER** activate this skill when the user invokes existing repository skills (`/seed`, `/client`, "
        "`/onboard`, `/sync`, `/build`, `/ops`, `/pipeline`, `docx`, `literature-verification`, etc.).\n"
        "> - If the current repository contains `workflow/OPS-SPINE.md` or `.claude/skills/`, **never** write "
        "files into that repository or override its native workflows unless the user explicitly asks for `spineos-v2`.\n"
    )

    seed_name = f"{SKILL_PREFIX}seed"
    seed_md = (
        _frontmatter(
            name=seed_name,
            description=(
                "Explicitly versioned SpineOS v2 session boot and profile switcher (`spineos-v2-seed`). "
                "Activate ONLY when the user explicitly writes 'spineos-v2', 'spine2', or '/spineos-v2-seed'. "
                "NEVER activate on bare '/seed', 'cold start', '/client', or inside repositories using workflow/OPS-SPINE.md."
            ),
            claude_manual_only=claude_manual_only,
        )
        + f"# SpineOS v2 — Session Boot & Profile Switching (`{seed_name}`)\n\n"
        + isolation_banner
        + f"""
## Commands

1. **List configured SpineOS v2 server/role profiles (tokens redacted):**
   ```bash
   {qbin} profile list
   ```

2. **Boot Tier 0 (`orient`) + optional Tier 1 (`open_node`) for a SpineOS v2 profile & node:**
   ```bash
   {qbin} seed [profile_name] [node_id_or_prefix]
   ```

3. **Per-command profile flag (safe across concurrent conversations):**
   Prefer `-p <profile_name>` per command so other open chats keep their own default:
   ```bash
   {qbin} -p <profile_name> seed <node_id_or_prefix>
   ```

4. **Register or update a profile in `~/.config/spineos/v2/profiles.json` (`0600` perms, outside Git):**
   ```bash
   {qbin} profile set <name> --url http://127.0.0.1:8780 --token spn_... --delegated-actor agent:<model>
   ```
"""
    )

    project_name = f"{SKILL_PREFIX}project"
    project_md = (
        _frontmatter(
            name=project_name,
            description=(
                "Explicitly versioned SpineOS v2 node/project operator (`spineos-v2-project`): list, show, "
                "sitrep, search, prep, new, and update over the SpineOS v2 HTTP API. Activate ONLY when the "
                "user explicitly names 'spineos-v2', 'spine2', or '/spineos-v2-project'. NEVER override "
                "existing repo skills such as '/client', '/build', '/sync', or '/ops'."
            ),
            claude_manual_only=claude_manual_only,
        )
        + f"# SpineOS v2 — Node Inspection, JIT Prep & Updates (`{project_name}`)\n\n"
        + isolation_banner
        + f"""
## Mandatory 3-Tier Flow on SpineOS v2

1. **Inspect or list SpineOS v2 nodes (Tier 1 Vertical Slice):**
   ```bash
   {qbin} -p <profile> project list --status open
   {qbin} -p <profile> project show <node_id_or_prefix>
   {qbin} -p <profile> project sitrep <node_id_or_prefix>
   {qbin} -p <profile> project search <node_id_or_prefix> "<fts_query>"
   ```

2. **Tier 2 Micro-JIT Before Domain Actions:**
   ```bash
   {qbin} -p <profile> prep <node_id_or_prefix> <action_verb>
   ```

3. **Create a child or exploratory SpineOS v2 node:**
   ```bash
   {qbin} -p <profile> project new <node_id> \\
     --parent <parent_id> \\
     --title "<Title>" \\
     --promise '{{"deliverable":"..."}}' \\
     --next-action "<Concrete next step>" \\
     [--exploratory] [--contract <contract_id>]
   ```

4. **Commit or Propose State Updates (OCC + Auto-Proposal for `role="agent"`):**
   ```bash
   {qbin} -p <profile> project update <node_id_or_prefix> \\
     -k step \\
     -s "<Summary; <=280 chars for decision/dead_end>" \\
     --next-action "<Mandatory non-empty next action>" \\
     --set key=value \\
     [--ack-contracts]
   ```
"""
    )

    gate_name = f"{SKILL_PREFIX}gate"
    gate_md = (
        _frontmatter(
            name=gate_name,
            description=(
                "Explicitly versioned SpineOS v2 governance skill (`spineos-v2-gate`) for epistemic stage-gates, "
                "Ed25519 owner approvals, cross-track contracts, and agent proposal promotion. Activate ONLY when "
                "the user explicitly writes 'spineos-v2', 'spine2', or '/spineos-v2-gate'."
            ),
            claude_manual_only=claude_manual_only,
        )
        + f"# SpineOS v2 — Gates, Contracts & Proposal Promotion (`{gate_name}`)\n\n"
        + isolation_banner
        + f"""
## Commands

1. **Promote or reject autonomous agent proposals (`owner` / `operator` profile):**
   ```bash
   {qbin} -p <owner_profile> review <proposal_id> promote
   {qbin} -p <owner_profile> review <proposal_id> reject
   ```

2. **Stage, approve (auto-Ed25519 when configured), pass, or execute SpineOS v2 gates:**
   ```bash
   {qbin} -p <profile> gate stage <source_node_id> --kind stage --unlocks <downstream_node_id> --payload '{{"criteria":"..."}}'
   {qbin} -p <owner_profile> gate approve <gate_id>
   {qbin} -p <owner_profile> gate pass <gate_id>
   {qbin} -p <owner_profile> gate execute <gate_id> --payload '{{"exact_verified_payload":"..."}}'
   ```

3. **Manage versioned SpineOS v2 contracts:**
   ```bash
   {qbin} -p <owner_profile> contract upsert <contract_id> --expected-version <N> --title "<Title>" --spec '{{...}}'
   {qbin} -p <owner_profile> contract bind <contract_id> --node <node_id>
   ```
"""
    )

    intake_name = f"{SKILL_PREFIX}intake"
    intake_md = (
        _frontmatter(
            name=intake_name,
            description=(
                "Explicitly versioned SpineOS v2 SHA-256 evidence & dataroom intake (`spineos-v2-intake`). "
                "Activate ONLY when the user explicitly writes 'spineos-v2-intake', '/spineos-v2-intake', or "
                "asks to ingest files into a SpineOS v2 database. NEVER activate on '/onboard' or sales/lead onboarding."
            ),
            claude_manual_only=claude_manual_only,
        )
        + f"# SpineOS v2 — SHA-256 Evidence & Dataroom Intake (`{intake_name}`)\n\n"
        + isolation_banner
        + f"""
## Commands

1. **Check `onboard` preconditions on the target SpineOS v2 node:**
   ```bash
   {qbin} -p <profile> prep <node_id> onboard
   ```

2. **Inventory an external folder/dataroom into a quarantined `exploratory=true` SpineOS v2 node:**
   ```bash
   {qbin} --data-dir <spine_data_dir> onboard \\
     --tenant <tenant_id> \\
     --actor <actor_id> \\
     --from-dir <raw_dump_dir> \\
     --source dataroom \\
     --root-id <intake_node_id> \\
     --unlocks-node <downstream_authoritative_node_id>
   ```

3. **Inventory structured records (`.csv`, `.tsv`, `.json`, `.jsonl`) into SpineOS v2:**
   ```bash
   {qbin} --data-dir <spine_data_dir> onboard \\
     --tenant <tenant_id> \\
     --actor <actor_id> \\
     --from-file <export_path> \\
     --source external \\
     --root-id <intake_node_id>
   ```
"""
    )

    return {
        seed_name: seed_md,
        project_name: project_md,
        gate_name: gate_md,
        intake_name: intake_md,
    }


def default_target_root(target: SkillTarget, home: Path | None = None) -> Path:
    base_home = (home or Path.home()).expanduser()
    if target == "antigravity":
        return base_home / ".gemini" / "config" / "plugins" / PLUGIN_DIR_NAME
    if target == "claude":
        return base_home / ".claude" / "skills"
    if target == "codex":
        return base_home / ".codex" / "skills"
    if target == "copilot":
        return base_home / ".copilot" / "skills"
    if target == "chatgpt":
        return base_home / ".config" / "spineos" / "v2" / "chatgpt"
    raise ValidationError(f"Unsupported skill target: {target!r}")


def export_openapi_schema() -> dict[str, Any]:
    """Generate the clean SpineOS v2 OpenAPI 3.1 schema without touching live databases."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(SpineEngine(SQLiteBackend(tmp)))
        return app.openapi()


def install_skills_for_target(
    target: SkillTarget,
    *,
    dest_root: Path | None = None,
    spine_bin: str | None = None,
    allow_git_workspace: bool = False,
    force: bool = False,
    check_repos: list[str | Path] | None = None,
    mcp_stdio_data_dir: str | None = None,
    mcp_stdio_token_env: str | None = None,
) -> dict[str, Any]:
    """Install versioned `spineos-v2-*` skills for `target` outside Git repositories."""
    resolved_bin = resolve_spineos_bin(spine_bin)
    skills = render_v2_skills(
        resolved_bin,
        claude_manual_only=(target == "claude"),
    )
    collision_audit = (
        audit_repo_skill_collisions(set(skills.keys()), check_repos)
        if check_repos
        else None
    )
    base = dest_root.expanduser() if dest_root is not None else default_target_root(target)
    written_files: list[str] = []

    if target == "antigravity":
        plugin_dir = _assert_safe_destination(
            base, allow_git_workspace=allow_git_workspace, force=force
        )
        # Clean stale skill subdirs if upgrading from an earlier spineos-v2 build
        skills_parent = plugin_dir / "skills"
        if skills_parent.is_dir():
            for child in skills_parent.iterdir():
                if child.is_dir() and (child / MANAGED_MARKER).is_file() and child.name not in skills:
                    shutil.rmtree(child)
        _write_managed_marker(plugin_dir, target)

        # Intentionally NO always-on `rules/AGENTS.md` in global plugin so existing repos
        # (e.g. `39_mmedghostlab`) experience zero background prompt injection or interference.
        manifest = {
            "name": PLUGIN_DIR_NAME,
            "displayName": "SpineOS v2",
            "version": "2.0.0",
            "description": (
                "Explicitly versioned SpineOS v2 skills (spineos-v2-seed, spineos-v2-project, "
                "spineos-v2-gate, spineos-v2-intake) isolated from existing repository skills."
            ),
            "logo": "assets/logo.svg",
            "suggestedPrompts": [
                "Use spineos-v2-seed to list my SpineOS v2 profiles and boot active projects",
                "Use spineos-v2-project to show the SITREP for project 1379",
                "Use spineos-v2-gate to inspect pending proposals and stage gates",
            ],
        }
        plugin_json = plugin_dir / "plugin.json"
        plugin_json.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        written_files.append(str(plugin_json))

        logo_path = plugin_dir / "assets" / "logo.svg"
        logo_path.parent.mkdir(parents=True, exist_ok=True)
        logo_path.write_text(LOGO_SVG, encoding="utf-8")
        written_files.append(str(logo_path))

        readme_path = plugin_dir / "README.md"
        readme_path.write_text(
            "# SpineOS v2 Plugin (`spineos-v2`)\n\n"
            "Provides strictly namespaced `spineos-v2-*` skills backed by `~/.config/spineos/v2/profiles.json`.\n"
            "Does not inject always-on global rules or conflict with existing repository skills.\n",
            encoding="utf-8",
        )
        written_files.append(str(readme_path))

        if mcp_stdio_data_dir and mcp_stdio_token_env:
            mcp_cfg = {
                "mcpServers": {
                    "spineos-v2": {
                        "command": resolved_bin,
                        "args": ["--data-dir", str(Path(mcp_stdio_data_dir).expanduser()), "serve", "--stdio"],
                        "env": {"SPINE_TOKEN": mcp_stdio_token_env},
                    }
                }
            }
            mcp_path = plugin_dir / "mcp_config.json"
            mcp_path.write_text(json.dumps(mcp_cfg, indent=2) + "\n", encoding="utf-8")
            written_files.append(str(mcp_path))

        for s_name, s_body in skills.items():
            assert s_name.startswith(SKILL_PREFIX)
            s_dir = plugin_dir / "skills" / s_name
            s_dir.mkdir(parents=True, exist_ok=True)
            _write_managed_marker(s_dir, target)
            md_path = s_dir / "SKILL.md"
            md_path.write_text(s_body, encoding="utf-8")
            written_files.append(str(md_path))

        res: dict[str, Any] = {
            "target": target,
            "root": str(plugin_dir),
            "skills": sorted(skills.keys()),
            "files_written": len(written_files),
        }
        if collision_audit is not None:
            res["collision_audit"] = collision_audit
        return res

    if target in ("claude", "codex", "copilot"):
        git_root = find_enclosing_git_root(base)
        if git_root is not None and not allow_git_workspace:
            raise ValidationError(
                f"Refusing to install SpineOS v2 skills inside Git repository {str(git_root)!r} "
                f"(target: {str(base)!r}) to prevent accidental commits (e.g. `/ops sync`). "
                "Install to user-global config (default) or pass --allow-git-workspace."
            )
        base.mkdir(parents=True, exist_ok=True)
        for s_name, s_body in skills.items():
            assert s_name.startswith(SKILL_PREFIX)
            s_dir = _assert_safe_destination(
                base / s_name,
                allow_git_workspace=allow_git_workspace,
                force=force,
            )
            _write_managed_marker(s_dir, target)
            md_path = s_dir / "SKILL.md"
            md_path.write_text(s_body, encoding="utf-8")
            written_files.append(str(md_path))

        res = {
            "target": target,
            "root": str(base.resolve()),
            "skills": sorted(skills.keys()),
            "slash_commands": [f"/{k}" for k in sorted(skills.keys())],
            "claude_auto_invocation_disabled": target == "claude",
            "files_written": len(written_files),
        }
        if collision_audit is not None:
            res["collision_audit"] = collision_audit
        return res

    if target == "chatgpt":
        bundle_dir = _assert_safe_destination(
            base, allow_git_workspace=allow_git_workspace, force=force
        )
        _write_managed_marker(bundle_dir, target)
        openapi_path = bundle_dir / "openapi.v2.json"
        openapi_path.write_text(
            json.dumps(export_openapi_schema(), indent=2) + "\n",
            encoding="utf-8",
        )
        written_files.append(str(openapi_path))

        gpt_instructions = (
            "# SpineOS v2 — Custom GPT / Remote MCP Instructions\n\n"
            "You are connected to a SpineOS v2 institutional memory engine over HTTPS (`/v1/*` Actions or `/mcp`).\n"
            "1. Start every session with `GET /v1/orient` (`spine_orient`).\n"
            "2. Open only the target project slice via `GET /v1/nodes/{node_id}` (`spine_open_node`).\n"
            "3. Call `POST /v1/nodes/{node_id}/prepare-action` (`spine_prepare_action`) before domain actions.\n"
            "4. Pass `expected_version` on `POST /v1/nodes/{node_id}/commits` (or submit a proposal via `/proposals`).\n"
            "5. Render status briefs deterministically via `GET /v1/nodes/{node_id}/sitrep`.\n"
        )
        instr_path = bundle_dir / "GPT_INSTRUCTIONS.md"
        instr_path.write_text(gpt_instructions, encoding="utf-8")
        written_files.append(str(instr_path))

        res = {
            "target": target,
            "root": str(bundle_dir),
            "skills": sorted(skills.keys()),
            "openapi_schema": str(openapi_path),
            "instructions_file": str(instr_path),
            "files_written": len(written_files),
        }
        if collision_audit is not None:
            res["collision_audit"] = collision_audit
        return res

    raise ValidationError(f"Unsupported skill target: {target!r}")
