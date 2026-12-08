"""Universal multi-profile HTTP client CLI for SpineOS v2 (works across any LLM or shell)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from spineos.models import ValidationError


def default_profiles_path() -> Path:
    env_p = os.environ.get("SPINE_PROFILES_PATH", "").strip()
    if env_p:
        return Path(env_p).expanduser()
    return Path.home() / ".config" / "spineos" / "v2" / "profiles.json"


def load_profiles_doc(path: Path | None = None) -> dict[str, Any]:
    target = path or default_profiles_path()
    if not target.is_file() and path is None:
        legacy = Path.home() / ".config" / "spineos" / "profiles.json"
        if legacy.is_file():
            target = legacy
    if not target.is_file():
        return {"default": None, "profiles": {}}
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {"default": None, "profiles": {}}
    data.setdefault("default", None)
    data.setdefault("profiles", {})
    return data


def save_profiles_doc(doc: dict[str, Any], path: Path | None = None) -> Path:
    target = path or default_profiles_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def redact_token(tok: str) -> str:
    if len(tok) <= 10:
        return "***"
    return f"{tok[:9]}...****"


def resolve_profile(
    profile_name: str | None = None,
    *,
    profiles_path: Path | None = None,
    delegated_override: str | None = None,
) -> tuple[str, dict[str, Any]]:
    # Direct env-var fallback when no profiles file is needed
    doc = load_profiles_doc(profiles_path)
    chosen = (
        profile_name
        or os.environ.get("SPINE_PROFILE", "").strip()
        or doc.get("default")
    )
    profiles = doc.get("profiles") or {}
    if chosen and chosen in profiles:
        prof = dict(profiles[chosen])
        if delegated_override:
            prof["delegated_actor"] = delegated_override
        elif os.environ.get("SPINE_DELEGATED_ACTOR"):
            prof.setdefault("delegated_actor", os.environ["SPINE_DELEGATED_ACTOR"])
        return str(chosen), prof

    env_url = os.environ.get("SPINE_URL", "").strip()
    env_tok = os.environ.get("SPINE_TOKEN", "").strip()
    if env_url and env_tok:
        return (
            chosen or "env",
            {
                "url": env_url,
                "token": env_tok,
                "delegated_actor": delegated_override or os.environ.get("SPINE_DELEGATED_ACTOR"),
            },
        )

    available = ", ".join(sorted(profiles.keys())) or "none"
    raise ValidationError(
        f"SpineOS profile {chosen!r} not found (available: {available}). "
        "Configure one via 'spineos profile set <name> --url <url> --token <tok> --default'."
    )


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def build_http_client(
    prof: dict[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
) -> tuple[httpx.Client, dict[str, str]]:
    url = str(prof["url"]).rstrip("/")
    token = str(prof["token"]).strip()
    headers = {"Authorization": f"Bearer {token}"}
    delegated = prof.get("delegated_actor")
    if isinstance(delegated, str) and delegated.strip():
        headers["X-Spine-Delegated-Actor"] = delegated.strip()

    client = httpx.Client(
        base_url=url,
        timeout=30.0,
        trust_env=not _is_loopback_url(url),
        transport=transport,
    )
    return client, headers


def _parse_kv_value(raw: str) -> Any:
    s = raw.strip()
    if s in ("true", "false", "null") or s.startswith(("[", "{")):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return raw
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        return raw


def parse_set_pairs(pairs: list[str] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in pairs or []:
        if "=" not in item:
            raise ValidationError(f"Expected KEY=VALUE in --set, got {item!r}")
        k, v = item.split("=", 1)
        k = k.strip()
        if not k:
            raise ValidationError(f"Empty key in --set {item!r}")
        out[k] = _parse_kv_value(v)
    return out


def parse_ack_pairs(pairs: list[str] | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in pairs or []:
        if "=" not in item:
            raise ValidationError(f"Expected CONTRACT_ID=VERSION in --ack, got {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = int(v.strip())
    return out


def _sign_gate_if_key_configured(
    prof: dict[str, Any], gate_id: str, payload_hash: str
) -> str | None:
    key_file = prof.get("ed25519_key_file")
    if not key_file:
        return None
    kp = Path(str(key_file)).expanduser()
    raw_hex = kp.read_text(encoding="utf-8").strip()
    priv = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(raw_hex))
    msg = f"{gate_id}:{payload_hash}".encode("utf-8")
    return priv.sign(msg).hex()


def register_universal_subparsers(sub: argparse._SubParsersAction) -> None:
    """Attach universal multi-LLM client subcommands to the spineos CLI parser."""

    # 1. profile
    p_prof = sub.add_parser("profile", help="Manage named SpineOS server/tenant connection profiles")
    prof_sub = p_prof.add_subparsers(dest="profile_cmd", required=True)

    prof_sub.add_parser("list", help="List configured profiles (tokens redacted)")

    p_pset = prof_sub.add_parser("set", help="Create or update a named profile")
    p_pset.add_argument("name", help="Profile alias (e.g. mmedlab, fintech, local)")
    p_pset.add_argument("--url", required=True, help="SpineOS server base URL (e.g. http://127.0.0.1:8780)")
    p_pset.add_argument("--token", required=True, help="Bearer token (spn_...)")
    p_pset.add_argument("--delegated-actor", default=None, help="Optional X-Spine-Delegated-Actor value")
    p_pset.add_argument("--ed25519-key-file", default=None, help="Optional path to 64-char hex Ed25519 private key")
    p_pset.add_argument("--default", action="store_true", help="Set as the default profile")

    p_puse = prof_sub.add_parser("use", help="Switch the default profile")
    p_puse.add_argument("name", help="Existing profile name")

    # 2. seed (Universal Tier-0 + optional Tier-1 cold start)
    p_seed = sub.add_parser(
        "seed",
        help="Universal cold-start (/seed [profile] [node_id]): orient on active Spine and optionally open a project",
    )
    p_seed.add_argument("targets", nargs="*", help="[profile] and/or [node_id]")
    p_seed.add_argument("--json", dest="as_json", action="store_true", help="Emit raw JSON")

    # 3. project (domain-neutral replacement for /client)
    p_proj = sub.add_parser(
        "project",
        aliases=["node"],
        help="Universal project/node operations: list, show, sitrep, search, new, update",
    )
    proj_sub = p_proj.add_subparsers(dest="project_cmd", required=True)

    p_plist = proj_sub.add_parser("list", help="List active non-terminal root/assigned projects")
    p_plist.add_argument("--owner", default=None, help="Filter by owner_id")
    p_plist.add_argument("--status", default=None, choices=["open", "blocked", "done", "cancelled"])
    p_plist.add_argument("--json", dest="as_json", action="store_true")

    p_pshow = proj_sub.add_parser("show", help="Open a project's Tier-1 vertical slice")
    p_pshow.add_argument("node_id", help="Project / node ID")
    p_pshow.add_argument("--json", dest="as_json", action="store_true")

    p_psit = proj_sub.add_parser("sitrep", help="Render deterministic DONE/DECIDE/NEXT/BLOCKED/DEAD_ENDS brief")
    p_psit.add_argument("node_id", help="Project / node ID")
    p_psit.add_argument("--json", dest="as_json", action="store_true")

    p_psearch = proj_sub.add_parser("search", help="Full-text search historical step commits on a project")
    p_psearch.add_argument("node_id", help="Project / node ID")
    p_psearch.add_argument("query", help="Search query")
    p_psearch.add_argument("--limit", type=int, default=10)

    p_pnew = proj_sub.add_parser("new", help="Create a root project or child track node")
    p_pnew.add_argument("node_id", help="New project / track node_id")
    p_pnew.add_argument("title", help="Human-readable project title")
    p_pnew.add_argument("--parent", default=None, help="Optional parent node_id")
    p_pnew.add_argument("--owner", default=None, help="Optional owner_id")
    p_pnew.add_argument("--tags", default="", help="Comma-separated tags")
    p_pnew.add_argument("--promise-json", default="{}", help="JSON object for promise")
    p_pnew.add_argument("--state-json", default="{}", help="JSON object for initial_state")
    p_pnew.add_argument("--next", dest="next_action", default=None, help="Initial next_action")
    p_pnew.add_argument("--status", default="open", choices=["open", "blocked", "done", "cancelled"])
    p_pnew.add_argument("--exploratory", action="store_true", help="Create as exploratory=true sandbox track")
    p_pnew.add_argument("--bind", default="", help="Comma-separated contract_ids to bind")

    p_pupd = proj_sub.add_parser(
        "update",
        help="Commit (or propose if role=agent) a hash-chained update on a project",
    )
    p_pupd.add_argument("node_id", help="Target project / node ID")
    p_pupd.add_argument("summary", help="Commit summary (<=280 chars for decision/dead_end)")
    p_pupd.add_argument(
        "--kind",
        default="step",
        choices=["step", "decision", "dead_end", "promise_amend", "reconcile_contract"],
    )
    p_pupd.add_argument("--set", dest="set_pairs", action="append", default=[], help="KEY=VALUE state patch")
    p_pupd.add_argument("--patch-json", default=None, help="Explicit JSON patch object")
    p_pupd.add_argument("--next", dest="next_action", default=None, help="Updated next_action")
    p_pupd.add_argument("--status", default=None, choices=["open", "blocked", "done", "cancelled"])
    p_pupd.add_argument("--ack", dest="ack_pairs", action="append", default=[], help="CONTRACT_ID=VERSION")
    p_pupd.add_argument("--propose", action="store_true", help="Force submitting as a proposal")

    # 4. prep (Tier-2 Micro-JIT)
    p_prep = sub.add_parser("prep", help="Tier-2 Micro-JIT: load checklist, preconditions & gate rules for an action verb")
    p_prep.add_argument("node_id", help="Project / node ID")
    p_prep.add_argument("action_verb", help="Domain action verb (e.g. build_contract, qa_audit, release_deliverable)")

    # 5. gate
    p_gate = sub.add_parser("gate", help="Stage, approve, execute, pass, or reject action & epistemic stage-gates")
    gate_sub = p_gate.add_subparsers(dest="gate_cmd", required=True)

    p_gstage = gate_sub.add_parser("stage", help="Stage an action or epistemic stage-gate")
    p_gstage.add_argument("node_id", help="Source node_id")
    p_gstage.add_argument("action_verb", help="Action verb or stage-gate label")
    p_gstage.add_argument("--kind", default="action", choices=["action", "stage"])
    p_gstage.add_argument("--payload-json", default="{}", help="JSON criteria or action payload")
    p_gstage.add_argument("--nonce", default=None, help="Optional idempotency nonce")
    p_gstage.add_argument("--unlocks", default=None, help="Downstream node_id locked until stage-gate passes")
    p_gstage.add_argument("--auto-pass", action="store_true", help="Auto-pass stage-gate when source node reaches done")

    p_gapp = gate_sub.add_parser("approve", help="Approve a staged gate (auto-signs Ed25519 if key_file configured)")
    p_gapp.add_argument("gate_id", help="Gate ID")
    p_gapp.add_argument("--payload-hash", default=None, help="Gate payload_hash for Ed25519 signing")
    p_gapp.add_argument("--sig", default=None, help="Explicit detached Ed25519 signature")

    p_gexec = gate_sub.add_parser("execute", help="Execute a single-use approved action gate with live payload check")
    p_gexec.add_argument("gate_id", help="Gate ID")
    p_gexec.add_argument("--payload-json", required=True, help="Live action payload JSON (verified against staged hash)")

    p_gpass = gate_sub.add_parser("pass", help="Pass an approved epistemic stage-gate to unlock downstream node")
    p_gpass.add_argument("gate_id", help="Gate ID")
    p_gpass.add_argument("--payload-json", default=None, help="Optional criteria JSON")

    p_grej = gate_sub.add_parser("reject", help="Reject a staged or approved gate")
    p_grej.add_argument("gate_id", help="Gate ID")

    # 6. review
    p_rev = sub.add_parser("review", help="Promote or reject a pending agent proposal")
    p_rev.add_argument("proposal_id", help="Proposal ID")
    p_rev.add_argument("action", choices=["promote", "reject"])
    p_rev.add_argument("--ack", dest="ack_pairs", action="append", default=[], help="CONTRACT_ID=VERSION")

    # 7. contract
    p_con = sub.add_parser("contract", help="Create/update or bind versioned cross-track contracts")
    con_sub = p_con.add_subparsers(dest="contract_cmd", required=True)

    p_cup = con_sub.add_parser("upsert", help="Create (expected-version 0) or update a versioned contract")
    p_cup.add_argument("contract_id", help="Contract ID (e.g. venue_sajs)")
    p_cup.add_argument("title", help="Contract title")
    p_cup.add_argument("--expected-version", type=int, default=0)
    p_cup.add_argument("--spec-json", required=True, help="JSON specification object")

    p_cbind = con_sub.add_parser("bind", help="Bind a contract to a project/subtree")
    p_cbind.add_argument("contract_id", help="Contract ID")
    p_cbind.add_argument("node_id", help="Target node_id")


def _raise_api_error(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    try:
        body = resp.json()
    except Exception:
        body = {"error": f"HTTP_{resp.status_code}", "message": resp.text}
    raise ValidationError(
        f"[{resp.status_code} {body.get('error', 'API_ERROR')}] {body.get('message', resp.text)}"
    )


def execute_universal_command(
    args: argparse.Namespace,
    *,
    profiles_path: Path | None = None,
    http_client: httpx.Client | None = None,
) -> int:
    """Execute one of the universal client CLI commands."""
    cmd = args.command

    if cmd == "profile":
        doc = load_profiles_doc(profiles_path)
        if args.profile_cmd == "list":
            redacted = {
                name: {
                    **{k: v for k, v in cfg.items() if k != "token"},
                    "token": redact_token(str(cfg.get("token", ""))),
                }
                for name, cfg in (doc.get("profiles") or {}).items()
            }
            print(json.dumps({"default": doc.get("default"), "profiles": redacted}, indent=2))
            return 0
        if args.profile_cmd == "set":
            entry: dict[str, Any] = {
                "url": args.url.rstrip("/"),
                "token": args.token.strip(),
            }
            if args.delegated_actor:
                entry["delegated_actor"] = args.delegated_actor.strip()
            if args.ed25519_key_file:
                entry["ed25519_key_file"] = str(Path(args.ed25519_key_file).expanduser())
            doc.setdefault("profiles", {})[args.name] = entry
            if args.default or not doc.get("default"):
                doc["default"] = args.name
            saved_to = save_profiles_doc(doc, profiles_path)
            print(
                json.dumps(
                    {
                        "saved_profile": args.name,
                        "default": doc["default"],
                        "url": entry["url"],
                        "profiles_file": str(saved_to),
                    },
                    indent=2,
                )
            )
            return 0
        if args.profile_cmd == "use":
            if args.name not in (doc.get("profiles") or {}):
                raise ValidationError(f"Unknown profile {args.name!r}")
            doc["default"] = args.name
            save_profiles_doc(doc, profiles_path)
            print(json.dumps({"default": args.name}, indent=2))
            return 0

    # Resolve profile for API commands
    explicit_prof: str | None = getattr(args, "profile", None)
    target_node_for_seed: str | None = None

    if cmd == "seed":
        doc = load_profiles_doc(profiles_path)
        known_profiles = set((doc.get("profiles") or {}).keys())
        targets: list[str] = list(args.targets or [])
        if len(targets) == 1:
            if not explicit_prof and targets[0] in known_profiles:
                explicit_prof = targets[0]
            else:
                target_node_for_seed = targets[0]
        elif len(targets) >= 2:
            explicit_prof = explicit_prof or targets[0]
            target_node_for_seed = targets[1]

    prof_name, prof = resolve_profile(
        explicit_prof,
        profiles_path=profiles_path,
        delegated_override=getattr(args, "delegated_actor", None),
    )
    built_client, headers = build_http_client(prof)
    client = http_client if http_client is not None else built_client
    close_after = http_client is None

    try:
        if cmd == "seed":
            r = client.get("/v1/orient", headers=headers)
            _raise_api_error(r)
            orient_data = r.json()
            opened_data = None
            if target_node_for_seed:
                r_n = client.get(f"/v1/nodes/{target_node_for_seed}", headers=headers)
                _raise_api_error(r_n)
                opened_data = r_n.json()

            if args.as_json:
                print(
                    json.dumps(
                        {"profile": prof_name, "orient": orient_data, "opened_node": opened_data},
                        indent=2,
                    )
                )
                return 0

            lines = [
                f"# SpineOS Seed — profile `{prof_name}` ({prof['url']})",
                f"Tenant: `{orient_data['tenant_id']}` | Principal: `{orient_data['actor_id']}` (`{orient_data['role']}`)",
                (
                    f"Active Projects: `{len(orient_data['nodes'])}` | "
                    f"Pending Gates: `{orient_data['pending_gates_count']}` | "
                    f"Pending Proposals: `{orient_data['pending_proposals_count']}` | "
                    f"Stale Contracts: `{orient_data['stale_contract_count']}`"
                ),
                f"Kernel Rules ({len(orient_data['kernel_rules'])}): "
                + ", ".join(k["rule_id"] for k in orient_data["kernel_rules"]),
                f"Action Verbs ({len(orient_data['available_action_rules'])}): "
                + ", ".join(orient_data["available_action_rules"]),
            ]
            if opened_data:
                nd = opened_data["node"]
                lines.extend(
                    [
                        "",
                        f"## Opened Project: {nd['title']} (`{nd['node_id']}`)",
                        f"Status: `{nd['status']}` | Version: `v{nd['version']}` | Owner: `{nd['owner_id']}` | Exploratory: `{nd['exploratory']}`",
                        f"Bound Contracts: {[c['contract_id'] for c in opened_data['bound_contracts']]}",
                        f"Pinned Memory: `{len(opened_data['pinned_memory'])}` | Stage Gates: `{len(opened_data['stage_gates'])}`",
                        f"Next Action: {nd['state'].get('next_action', '')}",
                    ]
                )
            print("\n".join(lines))
            return 0

        if cmd in ("project", "node"):
            pcmd = args.project_cmd
            if pcmd == "list":
                r = client.get("/v1/orient", headers=headers)
                _raise_api_error(r)
                nodes = r.json()["nodes"]
                if args.owner:
                    nodes = [n for n in nodes if n["owner_id"] == args.owner]
                if args.status:
                    nodes = [n for n in nodes if n["status"] == args.status]
                if args.as_json:
                    print(json.dumps(nodes, indent=2))
                else:
                    print(f"# Projects ({len(nodes)}) on `{prof_name}`")
                    for n in nodes:
                        nxt = (n.get("next_action") or "").replace("\n", " ")[:95]
                        print(f"- `{n['node_id']}` [{n['status']}] (owner={n['owner_id']}, v{n['version']}): {nxt}")
                return 0

            if pcmd == "show":
                r = client.get(f"/v1/nodes/{args.node_id}", headers=headers)
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

            if pcmd == "sitrep":
                r = client.get(f"/v1/nodes/{args.node_id}/sitrep", headers=headers)
                _raise_api_error(r)
                data = r.json()
                print(json.dumps(data, indent=2) if args.as_json else data["markdown"].rstrip())
                return 0

            if pcmd == "search":
                r = client.get(
                    f"/v1/nodes/{args.node_id}/search",
                    params={"q": args.query, "limit": args.limit},
                    headers=headers,
                )
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

            if pcmd == "new":
                promise = json.loads(args.promise_json)
                state = json.loads(args.state_json)
                if args.next_action:
                    state["next_action"] = args.next_action
                tags = [t.strip() for t in args.tags.split(",") if t.strip()]
                binds = [b.strip() for b in args.bind.split(",") if b.strip()]
                body = {
                    "node_id": args.node_id,
                    "title": args.title,
                    "parent_id": args.parent,
                    "owner_id": args.owner,
                    "tags": tags,
                    "promise": promise,
                    "initial_state": state,
                    "status": args.status,
                    "exploratory": args.exploratory,
                    "bind_contracts": binds,
                }
                r = client.post("/v1/nodes", headers=headers, json=body)
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

            if pcmd == "update":
                r_open = client.get(f"/v1/nodes/{args.node_id}", headers=headers)
                _raise_api_error(r_open)
                curr_ver = r_open.json()["node"]["version"]

                patch: dict[str, Any] = json.loads(args.patch_json) if args.patch_json else {}
                patch.update(parse_set_pairs(args.set_pairs))
                if args.next_action:
                    patch["next_action"] = args.next_action
                acks = parse_ack_pairs(args.ack_pairs)

                if not args.propose:
                    r_c = client.post(
                        f"/v1/nodes/{args.node_id}/commits",
                        headers=headers,
                        json={
                            "expected_version": curr_ver,
                            "kind": args.kind,
                            "summary": args.summary,
                            "patch": patch,
                            "status": args.status,
                            "ack_contracts": acks,
                        },
                    )
                    if r_c.status_code != 403:
                        _raise_api_error(r_c)
                        print(json.dumps({"mode": "commit", "commit": r_c.json()}, indent=2))
                        return 0

                # Submit as proposal when --propose is set or role=agent got 403 on authoritative node
                r_p = client.post(
                    f"/v1/nodes/{args.node_id}/proposals",
                    headers=headers,
                    json={
                        "base_version": curr_ver,
                        "kind": args.kind,
                        "summary": args.summary,
                        "patch": patch,
                    },
                )
                _raise_api_error(r_p)
                print(json.dumps({"mode": "proposal", "proposal": r_p.json()}, indent=2))
                return 0

        if cmd == "prep":
            r = client.post(
                f"/v1/nodes/{args.node_id}/prepare-action",
                headers=headers,
                json={"action_verb": args.action_verb},
            )
            _raise_api_error(r)
            print(json.dumps(r.json(), indent=2))
            return 0

        if cmd == "gate":
            gcmd = args.gate_cmd
            if gcmd == "stage":
                payload = json.loads(args.payload_json)
                r = client.post(
                    "/v1/gates",
                    headers=headers,
                    json={
                        "op": "stage",
                        "node_id": args.node_id,
                        "gate_kind": args.kind,
                        "action_verb": args.action_verb,
                        "criteria_or_payload": payload,
                        "nonce": args.nonce,
                        "unlocks_node_id": args.unlocks,
                        "auto_pass_on_source_done": args.auto_pass,
                    },
                )
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

            if gcmd == "approve":
                sig = args.sig
                if not sig and args.payload_hash:
                    sig = _sign_gate_if_key_configured(prof, args.gate_id, args.payload_hash)
                r = client.post(
                    "/v1/gates",
                    headers=headers,
                    json={"op": "approve", "gate_id": args.gate_id, "approval_sig": sig},
                )
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

            if gcmd == "execute":
                r = client.post(
                    "/v1/gates",
                    headers=headers,
                    json={
                        "op": "execute",
                        "gate_id": args.gate_id,
                        "criteria_or_payload": json.loads(args.payload_json),
                    },
                )
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

            if gcmd == "pass":
                body: dict[str, Any] = {"op": "pass", "gate_id": args.gate_id}
                if args.payload_json:
                    body["criteria_or_payload"] = json.loads(args.payload_json)
                r = client.post("/v1/gates", headers=headers, json=body)
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

            if gcmd == "reject":
                r = client.post(
                    "/v1/gates",
                    headers=headers,
                    json={"op": "reject", "gate_id": args.gate_id},
                )
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

        if cmd == "review":
            r = client.post(
                f"/v1/proposals/{args.proposal_id}/review",
                headers=headers,
                json={"action": args.action, "ack_contracts": parse_ack_pairs(args.ack_pairs)},
            )
            _raise_api_error(r)
            print(json.dumps(r.json(), indent=2))
            return 0

        if cmd == "contract":
            if args.contract_cmd == "upsert":
                r = client.post(
                    "/v1/contracts",
                    headers=headers,
                    json={
                        "contract_id": args.contract_id,
                        "expected_version": args.expected_version,
                        "title": args.title,
                        "spec": json.loads(args.spec_json),
                    },
                )
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0
            if args.contract_cmd == "bind":
                r = client.post(
                    f"/v1/contracts/{args.contract_id}/bind",
                    headers=headers,
                    json={"node_id": args.node_id},
                )
                _raise_api_error(r)
                print(json.dumps(r.json(), indent=2))
                return 0

    finally:
        if close_after:
            client.close()

    return 1
