"""Tests for versioned SpineOS v2 skill/plugin installer and anti-git-leak / repo-collision guards."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from spineos.cli import main as cli_main
from spineos.models import ValidationError
from spineos.skill_installer import (
    MANAGED_MARKER,
    PLUGIN_DIR_NAME,
    audit_repo_skill_collisions,
    install_skills_for_target,
)


def _make_fake_company_repo(root: Path) -> Path:
    """Simulate a production company git repo with existing `.claude/skills` and `.claude/commands`."""
    (root / ".git" / "info").mkdir(parents=True)
    for skill in (
        "seed",
        "client",
        "onboard",
        "sync",
        "build",
        "ops",
        "docx",
        "literature-verification",
        "openalex-database",
        "pubmed-search",
    ):
        sdir = root / ".claude" / "skills" / skill
        sdir.mkdir(parents=True)
        (sdir / "SKILL.md").write_text(f"---\nname: {skill}\ndescription: existing\n---\n", encoding="utf-8")
    cdir = root / ".claude" / "commands"
    cdir.mkdir(parents=True)
    (cdir / "crm.md").write_text("# crm\n", encoding="utf-8")
    (cdir / "whatsapp.md").write_text("# whatsapp\n", encoding="utf-8")
    return root


def test_refuses_installing_into_any_git_repository_by_default(tmp_path: Path) -> None:
    company_repo = _make_fake_company_repo(tmp_path / "company_repo")

    # Attempting to install into company_repo/.claude/skills MUST fail hard and write zero files
    with pytest.raises(ValidationError, match="Refusing to install SpineOS v2 skills inside Git repository"):
        install_skills_for_target(
            "claude",
            dest_root=company_repo / ".claude" / "skills",
        )
    assert not (company_repo / ".claude" / "skills" / "spineos-v2-seed").exists()

    # Same refusal for Antigravity plugin path inside a git repo
    with pytest.raises(ValidationError, match="Refusing to install SpineOS v2 skills inside Git repository"):
        install_skills_for_target(
            "antigravity",
            dest_root=company_repo / ".agents" / "plugins" / PLUGIN_DIR_NAME,
        )


def test_repo_collision_audit_catches_overlap_and_passes_versioned_v2_names(tmp_path: Path) -> None:
    company_repo = _make_fake_company_repo(tmp_path / "company_repo")

    # Unversioned names like `seed`, `client`, `onboard` would collide and MUST raise ValidationError
    with pytest.raises(ValidationError, match="collision"):
        audit_repo_skill_collisions({"seed", "spineos-v2-project"}, [company_repo])

    # Versioned `spineos-v2-*` names pass cleanly across all repo skills and commands
    audit = audit_repo_skill_collisions(
        {"spineos-v2-seed", "spineos-v2-project", "spineos-v2-gate", "spineos-v2-intake"},
        [company_repo],
    )
    assert audit["collisions"] == []
    assert audit["checked_repositories"][str(company_repo.resolve())] == 12


def test_install_all_targets_outside_git_with_claude_auto_invoke_disabled(tmp_path: Path, capsys) -> None:
    company_repo = _make_fake_company_repo(tmp_path / "company_repo")
    isolated_home = tmp_path / "user_home"

    # 1. Antigravity plugin bundle (no global rules/AGENTS.md so legacy repos are untouched)
    ag_dir = isolated_home / ".gemini" / "config" / "plugins" / PLUGIN_DIR_NAME
    rc = cli_main(
        [
            "install-skills",
            "--target",
            "antigravity",
            "--dest",
            str(ag_dir),
            "--check-repo",
            str(company_repo),
        ]
    )
    assert rc == 0
    ag_out = json.loads(capsys.readouterr().out)
    assert ag_out["results"][0]["skills"] == [
        "spineos-v2-gate",
        "spineos-v2-intake",
        "spineos-v2-project",
        "spineos-v2-seed",
    ]
    assert (ag_dir / "plugin.json").is_file()
    assert (ag_dir / "assets" / "logo.svg").is_file()
    assert not (ag_dir / "rules" / "AGENTS.md").exists()

    # 2. Claude Code skills have `disable-model-invocation: true` so existing repo skills are never shadowed
    cl_dir = isolated_home / ".claude" / "skills"
    cl_res = install_skills_for_target("claude", dest_root=cl_dir, check_repos=[company_repo])
    assert cl_res["claude_auto_invocation_disabled"] is True
    seed_md = (cl_dir / "spineos-v2-seed" / "SKILL.md").read_text(encoding="utf-8")
    assert "disable-model-invocation: true" in seed_md
    assert "workflow/OPS-SPINE.md" in seed_md

    # 3. Foreign skill overwrite protection
    foreign = cl_dir / "spineos-v2-seed"
    (foreign / MANAGED_MARKER).unlink()
    with pytest.raises(ValidationError, match="Refusing to overwrite foreign customization"):
        install_skills_for_target("claude", dest_root=cl_dir)

    # 4. ChatGPT bundle exports OpenAPI 3.1 + instructions outside git
    cg_dir = isolated_home / ".config" / "spineos" / "v2" / "chatgpt"
    cg_res = install_skills_for_target("chatgpt", dest_root=cg_dir)
    schema = json.loads(Path(cg_res["openapi_schema"]).read_text(encoding="utf-8"))
    assert "/v1/orient" in schema["paths"]
