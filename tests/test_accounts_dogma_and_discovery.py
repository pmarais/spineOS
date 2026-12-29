"""Tests for self-describing boot card, email auth/workspaces/sharing, Central Dogma, and group init."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from spineos.cli import main as cli_main
from spineos.engine import SpineEngine
from spineos.server.http_api import create_app
from spineos.storage.sqlite import SQLiteBackend


def _make_client(tmp_path):
    storage = SQLiteBackend(tmp_path / "spine_data")
    engine = SpineEngine(storage)
    app = create_app(engine)
    return TestClient(app), engine


def test_self_describing_boot_card_endpoints(tmp_path):
    client, _ = _make_client(tmp_path)
    for path in ("/", "/AGENTS.md", "/connect"):
        res = client.get(path)
        assert res.status_code == 200
        assert "text/markdown" in res.headers["content-type"]
        text = res.text
        assert "/v1/auth/device" in text
        assert "KEEP IT SIMPLE FOR THE USER" in text
        assert "Playbook" in text
        assert "/app" in text
        assert "<= 280 characters" in text
        assert "next_action" in text
        assert "<= 10" in text
        assert "/v1/workspaces" in text
        assert "/v1/orient" in text
        assert "/dogma" in text
        assert "/seed" in text
        assert "/mcp" in text

    dash = client.get("/app")
    assert dash.status_code == 200
    assert "text/html" in dash.headers["content-type"]
    assert "Workspace Console" in dash.text


def test_browser_device_login_flow_is_single_use(tmp_path):
    client, _ = _make_client(tmp_path)

    # 1. LLM starts a device sign-in session
    start = client.post("/v1/auth/device")
    assert start.status_code == 201, start.text
    dev = start.json()
    assert dev["device_id"].startswith("dev_")
    assert "/login?code=" in dev["login_url"]

    # Poll before user completes -> pending
    assert client.get(f"/v1/auth/device/{dev['device_id']}").json()["status"] == "pending"

    # 2. User opens /login?code=... in browser
    page = client.get(f"/login?code={dev['user_code']}")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert dev["user_code"] in page.text

    # 3. User submits Create account form in browser
    comp = client.post(
        "/v1/auth/device/complete",
        json={
            "mode": "register",
            "email": "nontech@example.com",
            "password": "simple-password-123",
            "display_name": "Sam",
            "user_code": dev["user_code"],
        },
    )
    assert comp.status_code == 200, comp.text
    assert comp.json()["device_approved"] is True

    # 4. LLM polls once -> gets spu_ token + personal workspace
    polled = client.get(f"/v1/auth/device/{dev['device_id']}").json()
    assert polled["status"] == "approved"
    assert polled["email"] == "nontech@example.com"
    assert polled["token"].startswith("spu_")
    assert polled["workspaces"][0]["tenant_id"] == "nontech-space"

    # Second poll cannot retrieve token again (strictly single-use)
    again = client.get(f"/v1/auth/device/{dev['device_id']}").json()
    assert again["status"] == "consumed"
    assert "token" not in again

    # Token immediately works for /v1/orient
    orient = client.get(
        "/v1/orient",
        headers={"Authorization": f"Bearer {polled['token']}"},
    )
    assert orient.status_code == 200
    assert orient.json()["actor_id"] == "nontech@example.com"


def test_email_auth_personal_workspaces_pre_sharing_and_subtree_rbac(tmp_path):
    client, _ = _make_client(tmp_path)

    # 1. Alice registers -> gets spu_ token + personal workspace
    reg_a = client.post(
        "/v1/auth/register",
        json={
            "email": "Alice@Example.com",
            "password": "correct-horse-battery",
            "display_name": "Alice",
        },
    )
    assert reg_a.status_code == 201, reg_a.text
    a_data = reg_a.json()
    assert a_data["email"] == "alice@example.com"
    assert a_data["token"].startswith("spu_")
    assert a_data["personal_workspace"] == "alice-space"
    a_hdr = {"Authorization": f"Bearer {a_data['token']}"}

    # Wrong password rejected
    bad_login = client.post(
        "/v1/auth/login",
        json={"email": "alice@example.com", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    # Valid login works
    ok_login = client.post(
        "/v1/auth/login",
        json={"email": "alice@example.com", "password": "correct-horse-battery"},
    )
    assert ok_login.status_code == 200
    assert ok_login.json()["token"].startswith("spu_")

    # 2. Alice creates a second workspace
    ws_res = client.post(
        "/v1/workspaces",
        headers=a_hdr,
        json={"tenant_id": "chreod_lab", "rulepack": "starter", "mint_owner_token": True},
    )
    assert ws_res.status_code == 201, ws_res.text
    assert ws_res.json()["owner_token"].startswith("spn_")

    # Listing workspaces separates owned vs shared
    list_a = client.get("/v1/workspaces", headers=a_hdr)
    assert list_a.status_code == 200
    assert {w["tenant_id"] for w in list_a.json()["owned"]} == {"alice-space", "chreod_lab"}
    assert list_a.json()["shared_with_me"] == []

    # With 2 workspaces, omitting X-Spine-Workspace returns 422 listing options
    no_ws = client.get("/v1/orient", headers=a_hdr)
    assert no_ws.status_code == 422
    assert "X-Spine-Workspace" in no_ws.text

    # Passing X-Spine-Workspace resolves cleanly
    a_chreod = {**a_hdr, "X-Spine-Workspace": "chreod_lab"}
    orient_a = client.get("/v1/orient", headers=a_chreod)
    assert orient_a.status_code == 200
    assert orient_a.json()["tenant_id"] == "chreod_lab"
    assert orient_a.json()["actor_id"] == "alice@example.com"
    assert orient_a.json()["role"] == "owner"

    # 3. Alice creates project root + two child tracks
    for payload in (
        {
            "node_id": "chreod",
            "title": "Chreod Master Program",
            "promise": {"goal": "Mechanistic biological compiler"},
            "initial_state": {"next_action": "Set Central Dogma"},
        },
        {
            "node_id": "gate-1",
            "parent_id": "chreod",
            "title": "Gate 1 Toy Loop",
            "promise": {"goal": "Pass gate1 tests"},
            "initial_state": {"next_action": "Run pytest"},
        },
        {
            "node_id": "secret-track",
            "parent_id": "chreod",
            "title": "Private IP Track",
            "promise": {"goal": "Confidential"},
            "initial_state": {"next_action": "Hold"},
        },
    ):
        r = client.post("/v1/nodes", headers=a_chreod, json=payload)
        assert r.status_code == 201, r.text

    # 4. Alice pre-shares ONLY gate-1 with bob@example.com BEFORE Bob registers
    share_res = client.post(
        "/v1/workspaces/chreod_lab/share",
        headers=a_hdr,
        json={"email": "bob@example.com", "role": "operator", "allowed_roots": ["gate-1"]},
    )
    assert share_res.status_code == 200, share_res.text

    # 5. Bob registers and immediately sees both his own workspace and chreod_lab shared with him
    invite_b = client.post("/v1/auth/invites", headers=a_hdr, json={"email": "bob@example.com"})
    assert invite_b.status_code == 201, invite_b.text
    reg_b = client.post(
        "/v1/auth/register",
        json={
            "email": "bob@example.com",
            "password": "bob-secure-password",
            "invite_code": invite_b.json()["invite_code"],
        },
    )
    assert reg_b.status_code == 201
    b_hdr = {"Authorization": f"Bearer {reg_b.json()['token']}"}

    ws_b = client.get("/v1/workspaces", headers=b_hdr).json()
    assert [w["tenant_id"] for w in ws_b["owned"]] == ["bob-space"]
    assert [w["tenant_id"] for w in ws_b["shared_with_me"]] == ["chreod_lab"]
    assert ws_b["shared_with_me"][0]["allowed_roots"] == ["gate-1"]

    # Bob can open gate-1 in chreod_lab, but NOT secret-track
    b_chreod = {**b_hdr, "X-Spine-Workspace": "chreod_lab"}
    assert client.get("/v1/nodes/gate-1", headers=b_chreod).status_code == 200
    assert client.get("/v1/nodes/secret-track", headers=b_chreod).status_code == 403

    # Alice lists members (shows Bob registered=True) and then revokes Bob
    members = client.get("/v1/workspaces/chreod_lab/members", headers=a_hdr).json()["members"]
    bob_mem = [m for m in members if m["email"] == "bob@example.com"][0]
    assert bob_mem["registered"] is True
    assert bob_mem["role"] == "operator"

    rev = client.delete("/v1/workspaces/chreod_lab/share/bob@example.com", headers=a_hdr)
    assert rev.status_code == 200 and rev.json()["revoked"] is True
    assert client.get("/v1/nodes/gate-1", headers=b_chreod).status_code == 403


def test_central_dogma_amendment_and_child_inheritance(tmp_path):
    client, _ = _make_client(tmp_path)

    reg_a = client.post(
        "/v1/auth/register",
        json={"email": "owner@lab.org", "password": "owner-password-123"},
    )
    a_hdr = {"Authorization": f"Bearer {reg_a.json()['token']}"}

    # Create project root + child track
    assert (
        client.post(
            "/v1/nodes",
            headers=a_hdr,
            json={
                "node_id": "chreod",
                "title": "Chreod",
                "promise": {"goal": "Mechanistic VoI engine"},
                "initial_state": {"next_action": "Define dogma"},
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/v1/nodes",
            headers=a_hdr,
            json={
                "node_id": "gate-2",
                "parent_id": "chreod",
                "title": "Gate 2 ODE",
                "promise": {"goal": "Differentiable ODE"},
                "initial_state": {"next_action": "Implement Kvaerno5"},
            },
        ).status_code
        == 201
    )

    # Set Central Dogma (directional pipeline + rules of engagement) on the project
    dogma_res = client.post(
        "/v1/nodes/gate-2/dogma",
        headers=a_hdr,
        json={
            "pipeline": ["Primary Literature", "Axiomatic Facts", "Conclusions", "Client Opinions"],
            "rules_of_engagement": [
                "Compile reports strictly from standalone Markdown elements and CSVs.",
                "Never allow unverified opinions to flow backwards into evidence.",
            ],
            "forbidden": ["Cut-and-stitch edits to rendered PDFs/DOCX"],
            "thesis": "Mechanistic probabilistic biological compiler with dimensionless EIG.",
        },
    )
    assert dogma_res.status_code == 200, dogma_res.text
    dogma = dogma_res.json()
    assert dogma["project_id"] == "chreod"
    assert dogma["dogma_tag"] == "dogma:chreod"
    assert dogma["pipeline"] == [
        "Primary Literature",
        "Axiomatic Facts",
        "Conclusions",
        "Client Opinions",
    ]
    assert len(dogma["invariants"]) == 3

    # Child track automatically inherits Central Dogma pipeline & rules_of_engagement
    child = client.get("/v1/nodes/gate-2", headers=a_hdr).json()
    assert child["promise_chain"][0]["promise"]["central_dogma"]["pipeline"][0] == "Primary Literature"
    inherited_ids = {r["rule_id"] for r in child["inherited_rules"]}
    assert {"dogma_chreod_01", "dogma_chreod_02", "dogma_chreod_03"}.issubset(inherited_ids)

    # Non-owner cannot amend Central Dogma
    client.post(
        "/v1/workspaces/owner-space/share",
        headers=a_hdr,
        json={"email": "worker@lab.org", "role": "operator", "allowed_roots": ["*"]},
    )
    invite_w = client.post("/v1/auth/invites", headers=a_hdr, json={"email": "worker@lab.org"})
    assert invite_w.status_code == 201, invite_w.text
    reg_w = client.post(
        "/v1/auth/register",
        json={
            "email": "worker@lab.org",
            "password": "worker-password-123",
            "create_personal_workspace": False,
            "invite_code": invite_w.json()["invite_code"],
        },
    )
    w_hdr = {"Authorization": f"Bearer {reg_w.json()['token']}"}
    assert (
        client.post(
            "/v1/nodes/gate-2/dogma",
            headers=w_hdr,
            json={"thesis": "Unauthorized rewrite"},
        ).status_code
        == 403
    )

    # /playbook alias works identically to /dogma
    pb = client.get("/v1/nodes/gate-2/playbook", headers=a_hdr)
    assert pb.status_code == 200
    assert pb.json()["pipeline"] == dogma["pipeline"]

    # Doctor remains healthy after Central Dogma amendment
    doc = client.get("/v1/doctor", headers=a_hdr)
    assert doc.status_code == 200 and doc.json()["healthy"] is True


def test_cli_group_init_and_dogma(tmp_path, capsys):
    data_dir = str(tmp_path / "cli_data")
    rc = cli_main(
        [
            "--data-dir",
            data_dir,
            "group",
            "init",
            "bio_group",
            "--owner",
            "philip@chreod.ai",
            "--rulepack",
            "starter",
            "--url",
            "http://192.168.3.238:8420",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["group_id"] == "bio_group"
    assert out["owner_token"].startswith("spn_")
    assert out["agent_token"].startswith("spn_")
    assert "http://192.168.3.238:8420" in out["connect_prompt"]
