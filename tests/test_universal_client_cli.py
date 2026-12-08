"""Tests for universal multi-LLM client CLI (profiles.json, seed, project, prep, gate, review, contract)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from spineos.cli import build_parser
from spineos.client_cli import execute_universal_command
from spineos.engine import SpineEngine
from spineos.lessons import seed_rulepack
from spineos.server.http_api import create_app
from spineos.storage.sqlite import SQLiteBackend


def _run_cli(
    argv: list[str],
    *,
    profiles_path: Path,
    http_client: httpx.Client | None = None,
    capsys,
) -> str:
    parser = build_parser()
    args = parser.parse_args(argv)
    rc = execute_universal_command(args, profiles_path=profiles_path, http_client=http_client)
    assert rc == 0
    return capsys.readouterr().out


def test_universal_profiles_context_switching_and_project_workflow(tmp_path: Path, capsys) -> None:
    storage = SQLiteBackend(tmp_path / "data")
    engine = SpineEngine(storage)
    app = create_app(engine)

    priv = Ed25519PrivateKey.generate()
    key_file = tmp_path / "owner.key"
    key_file.write_text(priv.private_bytes_raw().hex(), encoding="utf-8")
    pub_hex = priv.public_key().public_bytes_raw().hex()

    owner_sci = engine.register_principal(
        tenant_id="sci_tenant",
        actor_id="philip",
        role="owner",
        raw_token="spn_sci_owner_secret12345",
        ed25519_pubkey=pub_hex,
    )
    engine.register_principal(
        tenant_id="sci_tenant",
        actor_id="builder_bot",
        role="agent",
        raw_token="spn_sci_agent_secret12345",
    )
    seed_rulepack(engine, owner_sci, "science-google")

    owner_fin = engine.register_principal(
        tenant_id="fin_tenant",
        actor_id="alice",
        role="owner",
        raw_token="spn_fin_owner_secret12345",
    )
    seed_rulepack(engine, owner_fin, "fintech-sarb")

    profiles_file = tmp_path / "profiles.json"

    # 1. Configure multiple profiles on file & verify token redaction
    _run_cli(
        [
            "profile",
            "set",
            "sci",
            "--url",
            "http://spine.local",
            "--token",
            "spn_sci_owner_secret12345",
            "--delegated-actor",
            "agent:gemini",
            "--ed25519-key-file",
            str(key_file),
            "--default",
        ],
        profiles_path=profiles_file,
        capsys=capsys,
    )
    _run_cli(
        [
            "profile",
            "set",
            "sci-agent",
            "--url",
            "http://spine.local",
            "--token",
            "spn_sci_agent_secret12345",
        ],
        profiles_path=profiles_file,
        capsys=capsys,
    )
    _run_cli(
        [
            "profile",
            "set",
            "fin",
            "--url",
            "http://spine.local",
            "--token",
            "spn_fin_owner_secret12345",
        ],
        profiles_path=profiles_file,
        capsys=capsys,
    )
    listed = json.loads(_run_cli(["profile", "list"], profiles_path=profiles_file, capsys=capsys))
    assert listed["default"] == "sci"
    assert "secret12345" not in json.dumps(listed)

    with TestClient(app) as tc:
        # 2. Switch contexts effortlessly via `seed <profile>`
        seed_sci = json.loads(
            _run_cli(["seed", "sci", "--json"], profiles_path=profiles_file, http_client=tc, capsys=capsys)
        )
        seed_fin = json.loads(
            _run_cli(["seed", "fin", "--json"], profiles_path=profiles_file, http_client=tc, capsys=capsys)
        )
        assert seed_sci["orient"]["tenant_id"] == "sci_tenant"
        assert seed_fin["orient"]["tenant_id"] == "fin_tenant"

        # 3. Upsert contract, create project, prep action, update via owner & auto-propose via agent
        _run_cli(
            [
                "-p",
                "sci",
                "contract",
                "upsert",
                "venue_sajs",
                "SAJS Original Article",
                "--spec-json",
                '{"words_max": 3000, "double_blind": true}',
            ],
            profiles_path=profiles_file,
            http_client=tc,
            capsys=capsys,
        )
        _run_cli(
            [
                "-p",
                "sci",
                "project",
                "new",
                "1379_Study",
                "Surgery Validation Pilot",
                "--tags",
                "journal",
                "--bind",
                "venue_sajs",
                "--next",
                "Verify references",
            ],
            profiles_path=profiles_file,
            http_client=tc,
            capsys=capsys,
        )

        prep_out = json.loads(
            _run_cli(
                ["-p", "sci", "prep", "1379_Study", "release_deliverable"],
                profiles_path=profiles_file,
                http_client=tc,
                capsys=capsys,
            )
        )
        assert prep_out["requires_gate"] is True

        upd_owner = json.loads(
            _run_cli(
                [
                    "-p",
                    "sci",
                    "project",
                    "update",
                    "1379_Study",
                    "Confirmed PULP threshold >=4",
                    "--kind",
                    "decision",
                    "--set",
                    "pulp_cutoff=4",
                    "--next",
                    "Draft blinded Methods",
                ],
                profiles_path=profiles_file,
                http_client=tc,
                capsys=capsys,
            )
        )
        assert upd_owner["mode"] == "commit"
        assert upd_owner["commit"]["author_id"] == "agent:gemini"

        # Autonomous agent using identical `project update` auto-routes to proposal queue on authoritative node!
        upd_agent = json.loads(
            _run_cli(
                [
                    "-p",
                    "sci-agent",
                    "project",
                    "update",
                    "1379_Study",
                    "Repaired 27 SAJS references",
                    "--set",
                    "refs_verified=27",
                    "--next",
                    "Await dataset",
                ],
                profiles_path=profiles_file,
                http_client=tc,
                capsys=capsys,
            )
        )
        assert upd_agent["mode"] == "proposal"
        prop_id = upd_agent["proposal"]["proposal_id"]

        rev_out = json.loads(
            _run_cli(
                ["-p", "sci", "review", prop_id, "promote"],
                profiles_path=profiles_file,
                http_client=tc,
                capsys=capsys,
            )
        )
        assert rev_out["proposal"]["status"] == "PROMOTED"

        # 4. Stage, auto-Ed25519-sign approve, and execute gate via CLI
        staged = json.loads(
            _run_cli(
                [
                    "-p",
                    "sci",
                    "gate",
                    "stage",
                    "1379_Study",
                    "send_client_comm",
                    "--payload-json",
                    '{"subject": "1379 follow-up"}',
                ],
                profiles_path=profiles_file,
                http_client=tc,
                capsys=capsys,
            )
        )
        approved = json.loads(
            _run_cli(
                [
                    "-p",
                    "sci",
                    "gate",
                    "approve",
                    staged["gate_id"],
                    "--payload-hash",
                    staged["payload_hash"],
                ],
                profiles_path=profiles_file,
                http_client=tc,
                capsys=capsys,
            )
        )
        assert approved["status"] == "APPROVED"
        assert approved["approval_sig"] is not None

        executed = json.loads(
            _run_cli(
                [
                    "-p",
                    "sci",
                    "gate",
                    "execute",
                    staged["gate_id"],
                    "--payload-json",
                    '{"subject": "1379 follow-up"}',
                ],
                profiles_path=profiles_file,
                http_client=tc,
                capsys=capsys,
            )
        )
        assert executed["status"] == "EXECUTED"

        sitrep_md = _run_cli(
            ["-p", "sci", "project", "sitrep", "1379_Study"],
            profiles_path=profiles_file,
            http_client=tc,
            capsys=capsys,
        )
        assert "## DONE" in sitrep_md
    assert engine.doctor("sci_tenant").healthy is True
