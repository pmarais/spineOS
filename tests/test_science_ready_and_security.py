"""Security regressions and science-ready run-log, history, and release-gate coverage."""

from __future__ import annotations

import base64
import io
import json
import os
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from spineos.engine import SpineEngine
from spineos.server.accounts import AccountStore
from spineos.server.http_api import create_app
from spineos.storage.sqlite import SQLiteBackend


def _client(tmp_path: Path, mode: str = "invite") -> tuple[TestClient, SpineEngine, Path]:
    data = tmp_path / "spine_data"
    engine = SpineEngine(SQLiteBackend(data))
    app = create_app(engine, registration_mode=mode)
    return TestClient(app), engine, data


def _owner(client: TestClient) -> dict[str, str]:
    res = client.post(
        "/v1/auth/register",
        json={"email": "owner@lab.test", "password": "owner-password-1"},
    )
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def test_registration_cannot_take_over_existing_workspace(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path, mode="open")
    victim = client.post(
        "/v1/auth/register",
        json={
            "email": "victim@lab.test",
            "password": "victim-password",
            "workspace_id": "shared_lab",
        },
    )
    assert victim.status_code == 201, victim.text
    attacker = client.post(
        "/v1/auth/register",
        json={
            "email": "attacker@lab.test",
            "password": "attacker-password",
            "workspace_id": "shared_lab",
        },
    )
    assert attacker.status_code == 422
    assert attacker.json()["error"] == "WORKSPACE_EXISTS"
    members = client.get(
        "/v1/workspaces/shared_lab/members",
        headers={"Authorization": f"Bearer {victim.json()['token']}"},
    )
    assert members.status_code == 200
    emails = {m["email"] for m in members.json()["members"]}
    assert emails == {"victim@lab.test"}


def test_invite_only_registration_and_session_revoke_rotate(tmp_path: Path) -> None:
    client, _, data = _client(tmp_path)
    owner = _owner(client)
    denied = client.post(
        "/v1/auth/register",
        json={"email": "second@lab.test", "password": "second-password"},
    )
    assert denied.status_code == 403

    invite = client.post("/v1/auth/invites", headers=owner, json={"email": "second@lab.test"})
    assert invite.status_code == 201
    joined = client.post(
        "/v1/auth/register",
        json={
            "email": "second@lab.test",
            "password": "second-password",
            "invite_code": invite.json()["invite_code"],
        },
    )
    assert joined.status_code == 201, joined.text

    rotated = client.post("/v1/auth/rotate", headers=owner)
    assert rotated.status_code == 200
    assert client.get("/v1/auth/me", headers=owner).status_code == 401
    new_hdr = {"Authorization": f"Bearer {rotated.json()['token']}"}
    assert client.get("/v1/auth/me", headers=new_hdr).status_code == 200
    assert client.post("/v1/auth/logout", headers=new_hdr).status_code == 200
    assert client.get("/v1/auth/me", headers=new_hdr).status_code == 401

    # Expired sessions are rejected.
    store = AccountStore(data)
    login = store.login_user(email="second@lab.test", password="second-password")
    conn = sqlite3.connect(str(data / "_accounts.db"))
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    conn.execute("UPDATE user_sessions SET expires_at = ?", (past,))
    conn.commit()
    conn.close()
    assert store.resolve_user_token(login["token"]) is None


def test_device_login_does_not_store_plaintext_token(tmp_path: Path) -> None:
    client, _, data = _client(tmp_path)
    start = client.post("/v1/auth/device").json()
    done = client.post(
        "/v1/auth/device/complete",
        json={
            "mode": "register",
            "email": "device@lab.test",
            "password": "device-password",
            "user_code": start["user_code"],
        },
    )
    assert done.status_code == 200, done.text
    conn = sqlite3.connect(str(data / "_accounts.db"))
    row = conn.execute(
        "SELECT pending_token, pending_token_sha256, status FROM device_auth_sessions"
    ).fetchone()
    conn.close()
    assert row[0] in (None, "")
    assert row[1] and len(row[1]) == 64
    polled = client.get(f"/v1/auth/device/{start['device_id']}").json()
    assert polled["status"] == "approved"
    assert polled["token"].startswith("spu_")


def test_sqlite_files_are_not_world_readable(tmp_path: Path) -> None:
    client, engine, data = _client(tmp_path)
    _owner(client)
    engine.storage.init_tenant("owner-space")
    db = data / "owner-space.db"
    accounts = data / "_accounts.db"
    assert db.exists()
    assert (db.stat().st_mode & 0o077) == 0
    assert (accounts.stat().st_mode & 0o077) == 0
    assert (data.stat().st_mode & 0o077) == 0


def test_doctor_respects_subtree_scope_and_detects_tamper(tmp_path: Path) -> None:
    client, engine, data = _client(tmp_path)
    owner_hdr = _owner(client)
    # Use workspace token path via email owner session.
    for node_id, parent in (("root", None), ("secret", "root"), ("client", "root")):
        body = {
            "node_id": node_id,
            "title": node_id,
            "promise": {"goal": node_id},
            "initial_state": {"next_action": "work", "operator": "tech"},
        }
        if parent:
            body["parent_id"] = parent
        assert client.post("/v1/nodes", headers=owner_hdr, json=body).status_code == 201

    invite = client.post("/v1/auth/invites", headers=owner_hdr, json={}).json()
    client.post(
        "/v1/auth/register",
        json={
            "email": "client@lab.test",
            "password": "client-password",
            "invite_code": invite["invite_code"],
            "create_personal_workspace": False,
        },
    )
    client.post(
        "/v1/workspaces/owner-space/share",
        headers=owner_hdr,
        json={"email": "client@lab.test", "role": "auditor", "allowed_roots": ["client"]},
    )
    login = client.post(
        "/v1/auth/login",
        json={"email": "client@lab.test", "password": "client-password"},
    ).json()
    scoped = client.get(
        "/v1/doctor",
        headers={
            "Authorization": f"Bearer {login['token']}",
            "X-Spine-Workspace": "owner-space",
        },
    )
    assert scoped.status_code == 200
    leaked = json.dumps(scoped.json())
    assert "secret" not in leaked
    assert scoped.json()["checked_nodes"] == 1

    # Tamper creation-only state and promise; doctor must notice.
    db = data / "owner-space.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "UPDATE nodes SET state_json = ? WHERE node_id = 'root'",
        (json.dumps({"next_action": "work", "operator": "intruder"}, sort_keys=True, separators=(",", ":")),),
    )
    conn.execute(
        "UPDATE nodes SET promise_json = ? WHERE node_id = 'root'",
        (json.dumps({"goal": "rewritten"}, sort_keys=True, separators=(",", ":")),),
    )
    conn.commit()
    conn.close()
    report = engine.doctor("owner-space")
    codes = {i.code for i in report.issues}
    assert "STATE_FOLD_DRIFT" in codes
    assert "PROMISE_FOLD_DRIFT" in codes


def test_tail_delete_and_append_only_trigger(tmp_path: Path) -> None:
    client, engine, data = _client(tmp_path)
    hdr = _owner(client)
    client.post(
        "/v1/nodes",
        headers=hdr,
        json={
            "node_id": "assay",
            "title": "Assay",
            "promise": {"goal": "measure"},
            "initial_state": {"next_action": "run"},
        },
    )
    commit = client.post(
        "/v1/nodes/assay/commits",
        headers=hdr,
        json={
            "expected_version": 0,
            "kind": "step",
            "summary": "did work",
            "patch": {"next_action": "review"},
        },
    )
    assert commit.status_code == 200, commit.text
    db = data / "owner-space.db"
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("DELETE FROM commits WHERE node_version = 1")
        blocked = False
    except sqlite3.DatabaseError:
        blocked = True
    conn.close()
    assert blocked

    conn = sqlite3.connect(str(db))
    conn.execute("DROP TRIGGER IF EXISTS trg_commits_no_delete")
    conn.execute("DELETE FROM commits WHERE node_id = 'assay' AND node_version = 1")
    conn.execute("UPDATE nodes SET version = 0 WHERE node_id = 'assay'")
    conn.commit()
    conn.close()
    report = engine.doctor("owner-space")
    assert not report.healthy
    codes = {i.code for i in report.issues}
    assert "NODE_VERSION_COUNT_MISMATCH" in codes or "STATE_FOLD_DRIFT" in codes


def test_signed_approval_policy_contract_history_and_reason(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path)
    hdr = _owner(client)
    client.post(
        "/v1/nodes",
        headers=hdr,
        json={
            "node_id": "sprint",
            "title": "Sprint",
            "promise": {"goal": "g"},
            "initial_state": {"next_action": "plan"},
        },
    )
    policy = client.post(
        "/v1/policy",
        headers=hdr,
        json={"require_signed_approvals": True, "require_change_reason": True},
    )
    assert policy.status_code == 200
    staged = client.post(
        "/v1/gates",
        headers=hdr,
        json={
            "op": "stage",
            "node_id": "sprint",
            "action_verb": "release",
            "criteria_or_payload": {"package": "p1"},
        },
    )
    assert staged.status_code == 200, staged.text
    denied = client.post(
        "/v1/gates",
        headers=hdr,
        json={"op": "approve", "gate_id": staged.json()["gate_id"]},
    )
    assert denied.status_code == 403

    c1 = client.post(
        "/v1/contracts",
        headers=hdr,
        json={
            "contract_id": "sop_elisa",
            "expected_version": 0,
            "title": "ELISA SOP",
            "spec": {"version": "1.0"},
        },
    )
    assert c1.status_code == 200, c1.text
    c2 = client.post(
        "/v1/contracts",
        headers=hdr,
        json={
            "contract_id": "sop_elisa",
            "expected_version": 1,
            "title": "ELISA SOP",
            "spec": {"version": "1.1"},
        },
    )
    assert c2.status_code == 200
    versions = client.get("/v1/contracts/sop_elisa/versions", headers=hdr).json()["versions"]
    assert [v["version"] for v in versions] == [1, 2]
    old = client.get("/v1/contracts/sop_elisa/versions/1", headers=hdr).json()
    assert old["spec"]["version"] == "1.0"

    # Reason required when overwriting an existing key.
    first = client.post(
        "/v1/nodes/sprint/commits",
        headers=hdr,
        json={
            "expected_version": 0,
            "kind": "step",
            "summary": "set operator",
            "patch": {"operator": "tech", "next_action": "edit"},
        },
    )
    assert first.status_code == 200, first.text
    missing_reason = client.post(
        "/v1/nodes/sprint/commits",
        headers=hdr,
        json={
            "expected_version": 1,
            "kind": "step",
            "summary": "change operator",
            "patch": {"operator": "lead", "next_action": "edit"},
        },
    )
    assert missing_reason.status_code == 422
    ok = client.post(
        "/v1/nodes/sprint/commits",
        headers=hdr,
        json={
            "expected_version": 1,
            "kind": "step",
            "summary": "change operator",
            "patch": {"operator": "lead", "next_action": "edit"},
            "reason": "shift handover",
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["reason"] == "shift handover"


def _run_payload(node_id: str, run_id: str, digest: str, outcome: str = "negative") -> dict:
    payload = {
        "schema": "spineos.run_log",
        "run_id": run_id,
        "node_id": node_id,
        "planned": True,
        "outcome": outcome,
        "protocol": {"id": "sop_elisa", "version": "1.1"},
        "operators": [{"actor_id": "tech", "role": "performed"}],
        "controls": [
            {"control_id": "pc", "type": "positive", "expected": "signal", "observed": "pass"},
            {"control_id": "nc", "type": "negative", "expected": "background", "observed": "pass"},
            {"control_id": "bl", "type": "blank", "expected": "background", "observed": "pass"},
        ],
        "reagents": [{"name": "antibody", "lot": "L1"}],
        "instruments": [{"instrument_id": "reader_01", "settings": {"wavelength_nm": 450}}],
        "samples": [{"sample_id": "s1"}],
        "conditions": {"temperature_c": 22.0},
        "raw_files": [{"sha256": digest, "mime": "text/csv"}],
        "results": {"qc": {"intra_assay_cv_pct": 4.2, "pass": True}},
        "deviations": [],
    }
    if outcome in ("failed", "invalid"):
        payload["outcome_reason"] = "positive control out of range"
    return payload


def test_run_log_raw_store_history_export_and_release_gate(tmp_path: Path) -> None:
    client, engine, _ = _client(tmp_path)
    hdr = _owner(client)
    client.post(
        "/v1/nodes",
        headers=hdr,
        json={
            "node_id": "sprint",
            "title": "Sprint",
            "promise": {"goal": "validate"},
            "initial_state": {
                "next_action": "run assays",
                "planned_run_ids": ["run_ok", "run_fail"],
            },
        },
    )
    raw = b"well,od\nA1,0.12\n"
    digest = __import__("hashlib").sha256(raw).hexdigest()
    put = client.post(
        "/v1/blobs",
        headers=hdr,
        json={"content_base64": base64.b64encode(raw).decode(), "mime": "text/csv"},
    )
    assert put.status_code == 201, put.text
    assert put.json()["sha256"] == digest
    again = client.post(
        "/v1/blobs",
        headers=hdr,
        json={"content_base64": base64.b64encode(raw).decode(), "mime": "text/csv"},
    )
    assert again.status_code == 201
    assert again.json()["sha256"] == digest

    bad = client.post(
        "/v1/runs",
        headers=hdr,
        json={"run_id": "x", "node_id": "sprint", "outcome": "positive"},
    )
    assert bad.status_code == 422

    ok = client.post("/v1/runs", headers=hdr, json=_run_payload("sprint", "run_ok", digest, "negative"))
    assert ok.status_code == 201, ok.text
    assert ok.json()["integrity"]["record_sha256"]

    blocked = client.get("/v1/nodes/sprint/release-check", headers=hdr).json()
    assert blocked["releasable"] is False
    assert "run_fail" in blocked["missing_run_ids"]

    failed = client.post(
        "/v1/runs",
        headers=hdr,
        json=_run_payload("sprint", "run_fail", digest, "failed"),
    )
    assert failed.status_code == 201, failed.text
    ready = client.get("/v1/nodes/sprint/release-check", headers=hdr).json()
    assert ready["releasable"] is True

    history = client.get("/v1/nodes/sprint/history", headers=hdr)
    assert history.status_code == 200
    kinds = [c["kind"] for c in history.json()["commits"]]
    assert kinds[0] == "genesis"
    assert {r["run_id"] for r in history.json()["runs"]} == {"run_ok", "run_fail"}

    log = client.get("/v1/access-log", headers=hdr).json()["events"]
    assert any(e["action"] == "read_history" for e in log)

    ckpt = client.post("/v1/checkpoints", headers=hdr)
    assert ckpt.status_code == 201, ckpt.text
    assert ckpt.json()["signature"]
    assert engine.doctor("owner-space").healthy

    package = client.get("/v1/export/client-package?root=sprint", headers=hdr)
    assert package.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(package.content))
    names = set(zf.namelist())
    assert {"run_log.json", "qc_summary.json", "results.json", "manifest.json"} <= names
    assert f"raw/{digest}" in names
    manifest = json.loads(zf.read("manifest.json"))
    assert manifest["files"]
