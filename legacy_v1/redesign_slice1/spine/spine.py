#!/usr/bin/env python3
"""SpineOS kernel, slice 1: the record.

One append-only log for each workspace. One write path. One commit for each line.

    spine.py new <name>                  create a workspace
    spine.py log <NNNN> "<text>" ...     the only write
    spine.py show [NNNN] [--record]      fold one workspace, or rank all of them
    spine.py find <words>                search every log
    spine.py seed --demo                 build the demo spine from fixtures

Python standard library only. Not built yet: update, send, sync, and the intake
in seed. See spine/ER.md.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # not POSIX
    fcntl = None

VERSION = 1
KINDS = ("instruction", "note", "draft", "decision", "act", "fact")
KERNEL_KINDS = ("decision", "act")          # only `send` writes these; it is not built yet
DEFAULT_STAGES = ["new", "agreed", "working", "delivered", "closed"]
SET_KEYS = ("name", "type", "promise", "due", "milestones",
            "stage", "next", "owner", "ids", "consent")
SPINE_SET_KEYS = ("stages", "settings", "modules", "intake")   # workspace 0000 only
LINE_KEYS = ("v", "id", "ts", "by", "via", "kind", "text", "set",
             "ref", "files", "data", "session", "head")
VIA_FIXED = ("human", "claude-code", "grok", "grok>claude-code", "job", "kernel")
VIA_MODULE = re.compile(r"^module:[a-z0-9][a-z0-9-]*$")
ID_RE = re.compile(r"^[0-9a-f]{12}-[0-9a-z]{4}$")
SUBJECT_RE = re.compile(r"^(\d{4}) (%s) ([0-9a-f]{12}-[0-9a-z]{4})$" % "|".join(KINDS))
ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyz"
STALE_DAYS = 7
LOG_NAME = "log.jsonl"
SPINE_WS = "0000_spine"

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "demo.json"


class Refused(Exception):
    """The kernel will not do this. The message says why, in plain words."""


# ------------------------------------------------------------------ small things

def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s):
    try:
        return datetime.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def new_id(when=None, handle=None):
    """Time-ordered id: 12 hex digits of milliseconds, then 4 characters.

    The last 4 characters are the short handle that people read (as in "k3f9")."""
    ms = int((when or now_utc()).timestamp() * 1000)
    tail = handle or "".join(secrets.choice(ALPHABET) for _ in range(4))
    return "%012x-%s" % (ms, tail)


def git(root, *args, env=None):
    full = dict(os.environ)
    if env:
        full.update(env)
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                          text=True, env=full)


def git_out(root, *args):
    r = git(root, *args)
    return r.stdout.strip() if r.returncode == 0 else ""


def find_root(explicit=None):
    """The spine is the nearest folder above the working folder that has
    workspaces/0000_spine. If there is none, it is the clone that holds this file.
    The kernel never starts a spine in some other repository."""
    if explicit or os.environ.get("SPINE_ROOT"):
        root = Path(explicit or os.environ["SPINE_ROOT"]).resolve()
        if not (root / ".git").exists():
            raise Refused("%s is not a git repository." % root)
        return root
    here = Path.cwd().resolve()
    for cand in [here, *here.parents]:
        if (cand / "workspaces" / SPINE_WS / LOG_NAME).is_file() and (cand / ".git").exists():
            return cand
    home = HERE.parent
    if (home / ".git").exists():
        return home
    raise Refused("No spine found here, and %s is not a git repository." % home)


def workspace_dirs(root):
    base = root / "workspaces"
    if not base.is_dir():
        return []
    return sorted(d for d in base.iterdir()
                  if d.is_dir() and re.match(r"^\d{4}_", d.name))


def resolve_ws(root, number):
    number = str(number).strip()
    if not re.match(r"^\d{4}$", number):
        raise Refused("A workspace is named by its 4-digit number, such as 0001. Got '%s'." % number)
    hits = [d for d in workspace_dirs(root) if d.name.startswith(number + "_")]
    if not hits:
        raise Refused("No workspace %s. Run 'show' for the list, or 'new <name>'." % number)
    if len(hits) > 1:
        raise Refused("Two folders claim number %s: %s. Fix that by hand first."
                      % (number, ", ".join(d.name for d in hits)))
    return hits[0]


def slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:48] or "workspace"


# ------------------------------------------------------------------ the lock

class Lock:
    """One lock for the whole spine. It covers the append and the commit together.

    It lives in the git folder, so it is never tracked."""
    depth = 0
    handle = None

    def __init__(self, root):
        gd = git_out(root, "rev-parse", "--absolute-git-dir")
        self.path = Path(gd) / "spine.lock"
        self.limit = float(os.environ.get("SPINE_LOCK_TIMEOUT", "60"))

    def __enter__(self):
        if Lock.depth:
            Lock.depth += 1
            return self
        f = open(self.path, "a+")
        if fcntl:
            deadline = time.monotonic() + self.limit
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        f.seek(0)
                        holder = f.read().strip() or "another writer"
                        f.close()
                        raise Refused("The spine is locked by %s for more than %.0f seconds. "
                                      "Nothing was written. Try again." % (holder, self.limit))
                    time.sleep(0.02)
        f.seek(0)
        f.truncate()
        f.write("process %d" % os.getpid())
        f.flush()
        Lock.handle = f
        Lock.depth = 1
        return self

    def __exit__(self, *exc):
        Lock.depth -= 1
        if Lock.depth == 0 and Lock.handle:
            f = Lock.handle
            f.seek(0)
            f.truncate()
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_UN)
            f.close()
            Lock.handle = None


# ------------------------------------------------------------------ read and fold

def parse_lines(text):
    """Return (lines, problems). Each line is (raw, object). An exact repeat of a
    line (a union merge can leave one) is read once. One id with two different
    contents is a problem."""
    lines, problems, seen = [], [], {}
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict) or not obj.get("id"):
                raise ValueError("not a line with an id")
        except ValueError as e:
            problems.append("row %d is not a valid line (%s)" % (n, e))
            continue
        lid = obj["id"]
        if lid in seen:
            if seen[lid] != raw:
                problems.append("id %s appears twice with different content" % lid)
            continue
        seen[lid] = raw
        lines.append((raw, obj))
    return lines, problems


def read_log(ws_dir):
    path = ws_dir / LOG_NAME
    if not path.is_file():
        return [], []
    lines, problems = parse_lines(path.read_text(encoding="utf-8"))
    return [obj for _, obj in lines], problems


def merge(base, new):
    """The latest non-null value wins. Objects merge key by key."""
    for k, v in new.items():
        if v is None:
            continue
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            merge(base[k], v)
        elif isinstance(v, dict):
            base[k] = merge({}, v)
        else:
            base[k] = v
    return base


def fold(lines):
    """Compute the position from the lines. Nothing here is ever stored."""
    state = {}
    for line in sorted(lines, key=lambda o: (str(o.get("ts", "")), str(o.get("id", "")))):
        if isinstance(line.get("set"), dict):
            merge(state, line["set"])
    return state


def outstanding(milestones):
    """The sum of the milestones that are not paid."""
    if not milestones:
        return None
    return sum(float(m.get("amount", 0)) for m in milestones
               if str(m.get("status", "outstanding")).lower() != "paid")


def open_drafts(lines):
    """A draft is closed by an act with result ok, by a decision with answer no,
    or by a newer draft that names it in ref."""
    closed = set()
    for l in lines:
        ref, data = l.get("ref"), l.get("data") or {}
        if not ref:
            continue
        if l.get("kind") == "act" and data.get("result") == "ok":
            closed.add(ref)
        elif l.get("kind") == "decision" and data.get("answer") == "no":
            closed.add(ref)
        elif l.get("kind") == "draft":
            closed.add(ref)
    return [l for l in lines if l.get("kind") == "draft" and l["id"] not in closed]


def unknown_acts(lines):
    return [l for l in lines if l.get("kind") == "act"
            and (l.get("data") or {}).get("result") == "unknown"]


def stages_of(root):
    spine_ws = root / "workspaces" / SPINE_WS
    lines, _ = read_log(spine_ws)
    st = fold(lines).get("stages")
    return st if isinstance(st, list) and st else list(DEFAULT_STAGES)


# ------------------------------------------------------------------ checks before a write

def detect_via():
    v = os.environ.get("SPINE_VIA")
    if v:
        return v
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return "claude-code"
    return "human"


def check_via(via):
    if via in VIA_FIXED or VIA_MODULE.match(via):
        return
    raise Refused("Unknown writer '%s'. Use one of: %s, or module:<name>."
                  % (via, ", ".join(VIA_FIXED)))


def check_set(root, ws_dir, changes):
    is_spine = ws_dir.name == SPINE_WS
    allowed = SET_KEYS + (SPINE_SET_KEYS if is_spine else ())
    for key, value in changes.items():
        if key not in allowed:
            hint = " It belongs to workspace 0000 only." if key in SPINE_SET_KEYS else ""
            raise Refused("Unknown key '%s' in set.%s Known keys: %s."
                          % (key, hint, ", ".join(allowed)))
        if value is None:
            continue
        if key == "stage":
            stages = stages_of(root)
            if value not in stages:
                raise Refused("Unknown stage '%s'. The stages are: %s. One line in "
                              "workspace 0000 changes the list (set stages)."
                              % (value, ", ".join(stages)))
        elif key == "due":
            try:
                date.fromisoformat(str(value))
            except ValueError:
                raise Refused("'due' must be a date as YYYY-MM-DD. Got '%s'." % value)
        elif key == "stages":
            if not (isinstance(value, list) and value
                    and all(isinstance(s, str) and s.strip() for s in value)):
                raise Refused("'stages' must be a list of names, in order.")
        elif key == "milestones":
            if not (isinstance(value, list) and all(isinstance(m, dict) for m in value)):
                raise Refused("'milestones' must be a list of objects "
                              "(label, amount, status).")
        elif key in ("consent", "settings", "modules", "intake"):
            if not isinstance(value, dict):
                raise Refused("'%s' must be an object, such as %s.training=no." % (key, key))


def describe_difference(head_text, disk_text):
    """Name what a plain file write did to a log, line by line."""
    head_lines, _ = parse_lines(head_text)
    head = {o["id"]: raw for raw, o in head_lines}
    disk, junk = {}, 0
    for raw in disk_text.splitlines():
        if not raw.strip():
            continue
        try:
            o = json.loads(raw)
            lid = o["id"]
        except (ValueError, KeyError, TypeError):
            junk += 1
            continue
        disk.setdefault(lid, raw)
    changed = [i for i in head if i in disk and disk[i] != head[i]]
    removed = [i for i in head if i not in disk]
    added = [i for i in disk if i not in head]
    return {"changed": changed, "removed": removed, "added": added, "unreadable_rows": junk}


def check_untouched(root, rel):
    """The orphan check. The file on disk must equal the file in the last commit."""
    committed = git(root, "rev-parse", "-q", "--verify", "HEAD:%s" % rel)
    if committed.returncode != 0:
        raise Refused("%s has no commit. A log starts with 'new'. Nothing was written." % rel)
    on_disk = git(root, "hash-object", "--", rel)
    if on_disk.returncode != 0:
        raise Refused("%s is in the last commit but missing on disk. Restore it with: "
                      "git restore -- %s" % (rel, rel))
    if on_disk.stdout.strip() == committed.stdout.strip():
        return
    head_text = git(root, "show", "HEAD:%s" % rel).stdout
    diff = describe_difference(head_text, (root / rel).read_text(encoding="utf-8", errors="replace"))
    parts = []
    if diff["changed"]:
        parts.append("changed: " + ", ".join(diff["changed"]))
    if diff["removed"]:
        parts.append("removed: " + ", ".join(diff["removed"]))
    if diff["added"]:
        parts.append("added with no commit: " + ", ".join(diff["added"]))
    if diff["unreadable_rows"]:
        parts.append("%d unreadable row(s)" % diff["unreadable_rows"])
    if not parts:
        parts.append("the bytes differ (white space or line ends)")
    err = Refused("%s does not equal its last commit. Lines %s. Nothing was written. "
                  "A log changes only through 'log'. Put the file back with: "
                  "git restore -- %s  Then write the correction as a new line."
                  % (rel, "; ".join(parts), rel))
    err.detail = diff
    raise err


def resolve_ref(lines, ref):
    """A ref is a full id, or the 4-character handle of a line in this log."""
    ids = [l["id"] for l in lines]
    if ref in ids:
        return ref
    hits = [i for i in ids if i.endswith("-" + ref)]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise Refused("ref '%s' names no line in this workspace." % ref)
    raise Refused("ref '%s' matches %d lines. Give the full id." % (ref, len(hits)))


def file_entry(ws_dir, given):
    p = Path(given)
    p = (p if p.is_absolute() else Path.cwd() / p).resolve()
    try:
        rel = p.relative_to(ws_dir.resolve())
    except ValueError:
        raise Refused("A named file must be inside its workspace folder (%s). Got %s."
                      % (ws_dir.name, given))
    if not p.is_file():
        raise Refused("No such file: %s" % p)
    blob = p.read_bytes()
    return {"path": rel.as_posix(), "sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob)}


# ------------------------------------------------------------------ the only write

def append(root, ws_dir, kind, text, changes=None, ref=None, files=None, data=None,
           via=None, by=None, when=None, handle=None, session=False, first=False):
    # session=False means: read it from the environment. None means: no session.
    """Append one line and commit it. Both happen inside one lock."""
    if kind not in KINDS:
        raise Refused("Unknown kind '%s'. The six kinds are: %s." % (kind, ", ".join(KINDS)))
    via = via or detect_via()
    check_via(via)
    changes = changes or {}
    rel = (ws_dir / LOG_NAME).relative_to(root).as_posix()
    number = ws_dir.name[:4]
    with Lock(root):
        check_set(root, ws_dir, changes)
        by = by or git_out(root, "config", "user.name")
        if not by:
            raise Refused("git has no user name here. Set one: git config user.name \"<you>\". "
                          "Each line is signed with it.")
        path = root / rel
        if first:
            if path.exists():
                raise Refused("%s exists already." % rel)
            lines = []
        else:
            check_untouched(root, rel)
            pairs, problems = parse_lines(path.read_text(encoding="utf-8"))
            if problems:
                raise Refused("%s is not sound: %s. Nothing was written."
                              % (rel, "; ".join(problems)))
            lines = [o for _, o in pairs]
        if ref:
            ref = resolve_ref(lines, ref)
        known = {l["id"] for l in lines}
        data = dict(data or {})
        if kind == "draft":
            data["sha256"] = hashlib.sha256((text or "").encode("utf-8")).hexdigest()
        lid = new_id(when, handle)
        while lid in known:
            if handle:
                raise Refused("id %s is in this log already. An id appears once." % lid)
            lid = new_id(when)
        line = {
            "v": VERSION, "id": lid, "ts": iso(when or now_utc()), "by": by, "via": via,
            "kind": kind, "text": text or "", "set": changes, "ref": ref or None,
            "files": files or [], "data": data,
            "session": (os.environ.get("CLAUDE_CODE_SESSION_ID") or None) if session is False else session,
            "head": git_out(root, "rev-parse", "--short=7", "HEAD") or None,
        }
        raw = json.dumps(line, ensure_ascii=False, separators=(",", ":"))
        size_before = path.stat().st_size if path.exists() else None
        with open(path, "a", encoding="utf-8") as f:
            f.write(raw + "\n")
            f.flush()
            os.fsync(f.fileno())
        env = None
        if when:
            stamp = iso(when)
            env = {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
        subject = "%s %s %s" % (number, kind, lid)
        if first:
            git(root, "add", "--", rel)
        result = None
        for _ in range(5):
            result = git(root, "commit", "-q", "--only", "-m", subject, "--", rel, env=env)
            if result.returncode == 0 or "index.lock" not in result.stderr:
                break
            time.sleep(0.2)
        if result.returncode != 0:
            # Take our own uncommitted line back, so no line is left without a commit.
            if size_before is None:
                git(root, "rm", "-q", "--cached", "--", rel)
                path.unlink()
            else:
                with open(path, "r+b") as f:
                    f.truncate(size_before)
            raise Refused("git refused the commit, so the line was not written: %s"
                          % (result.stderr.strip() or result.stdout.strip()))
        line["_commit"] = git_out(root, "rev-parse", "--short=7", "HEAD")
        return line


def ensure_spine_ws(root, when=None, by=None, via=None):
    """Workspace 0000 is the spine itself. Its first line holds the list of stages."""
    ws = root / "workspaces" / SPINE_WS
    if (ws / LOG_NAME).exists():
        return ws
    ws.mkdir(parents=True, exist_ok=True)
    append(root, ws, "note", "Spine started. Five stages.",
           changes={"name": "spine", "stages": list(DEFAULT_STAGES)},
           via=via or "kernel", by=by, when=when, session=None, first=True)
    return ws


def create_workspace(root, name, when=None, by=None, via=None, handle=None, session=False):
    if not name.strip():
        raise Refused("A workspace needs a name.")
    with Lock(root):
        ensure_spine_ws(root, when=when, by=by)
        numbers = [int(d.name[:4]) for d in workspace_dirs(root)]
        number = max(numbers + [0]) + 1
        if number > 9999:
            raise Refused("All 9,999 workspace numbers are used.")
        ws = root / "workspaces" / ("%04d_%s" % (number, slug(name)))
        ws.mkdir(parents=True)
        try:
            line = append(root, ws, "note", "Workspace created: %s." % name.strip(),
                          changes={"name": name.strip(), "stage": stages_of(root)[0]},
                          via=via, by=by, when=when, handle=handle, session=session, first=True)
        except Refused:
            if not any(ws.iterdir()):
                ws.rmdir()
            raise
        return ws, line


# ------------------------------------------------------------------ printing

def local(ts):
    dt = parse_ts(ts)
    return dt.astimezone() if dt else None


def short_day(ts):
    dt = local(ts)
    return dt.strftime("%d %b %H:%M") if dt else str(ts)


def one_line(text, width=64):
    """The first row of a text. A cut is always marked with the count that is left."""
    flat = " ".join(str(text).split())
    if len(flat) <= width:
        return flat
    return "%s [+%d characters]" % (flat[:width], len(flat) - width)


def amount(n):
    try:
        return "{:,.0f}".format(float(n))
    except (TypeError, ValueError):
        return str(n)


def days_text(due):
    try:
        d = (date.fromisoformat(str(due)) - date.today()).days
    except ValueError:
        return ""
    if d == 0:
        return "today"
    return "in %d days" % d if d > 0 else "%d days late" % -d


def age_days(lines):
    stamps = [parse_ts(l.get("ts")) for l in lines]
    stamps = [s for s in stamps if s]
    # calendar days in local time: a line of yesterday evening is 1 day old
    return (date.today() - max(stamps).astimezone().date()).days if stamps else None


def render_show(ws_dir, lines, problems):
    st = fold(lines)
    out = ["%s  %s" % (ws_dir.name[:4], st.get("name") or ws_dir.name[5:])]
    promise = st.get("promise")
    if promise or st.get("due"):
        text = promise if isinstance(promise, str) else json.dumps(promise, ensure_ascii=False) if promise else "(not stated)"
        if st.get("due"):
            text += "  Due %s (%s)." % (st["due"], days_text(st["due"]))
        out.append("PROMISED  " + text)
    else:
        out.append("PROMISED  (no promise logged)")
    ms = st.get("milestones")
    if ms:
        parts = ["%s %s %s" % (m.get("label", "?"), amount(m.get("amount")), m.get("status", "outstanding"))
                 for m in ms]
        out.append("MONEY     %s. Outstanding: %s." % ("; ".join(parts), amount(outstanding(ms))))
    out.append("STAGE     %s" % st.get("stage", "(none)"))
    nxt = st.get("next") or "(none)"
    out.append("NEXT      %s%s" % ("%s: " % st["owner"] if st.get("owner") else "", nxt))
    if st.get("type"):
        out.append("TYPE      %s" % st["type"])
    for d in open_drafts(lines):
        ch = (d.get("data") or {}).get("channel")
        out.append("DRAFT     %s%s: %s" % (d["id"][-4:], ", by %s" % ch if ch else "", one_line(d.get("text", ""))))
    for a in unknown_acts(lines):
        out.append("UNKNOWN   act %s has an unknown result. Say what happened." % a["id"][-4:])
    ordered = sorted(lines, key=lambda o: (str(o.get("ts", "")), o["id"]))
    for l in ordered[-3:]:
        out.append("LAST      %s  %-16s %-11s %s" % (short_day(l.get("ts")), l.get("via"), l.get("kind"),
                                                 one_line(l.get("text", ""))))
    age = age_days(lines)
    when = "today" if age == 0 else "1 day ago" if age == 1 else "%s days ago" % age
    out.append("%d lines. Last line %s." % (len(lines), when))
    for p in problems:
        out.append("PROBLEM   " + p)
    return "\n".join(out), st


def rank(root):
    """The worklist. A fold ranks it, not a model: drafts that wait, acts with an
    unknown result, due dates, then work that did not move."""
    rows = []
    for ws in workspace_dirs(root):
        if ws.name == SPINE_WS:
            continue
        lines, problems = read_log(ws)
        st = fold(lines)
        stages = stages_of(root)
        if st.get("stage") == stages[-1]:
            continue
        drafts, unknown, age = open_drafts(lines), unknown_acts(lines), age_days(lines)
        due = st.get("due")
        try:
            due_in = (date.fromisoformat(str(due)) - date.today()).days if due else None
        except ValueError:
            due_in = None
        if problems:
            group, why = 0, "PROBLEM: " + problems[0]
        elif drafts:
            group, why = 1, "%d draft(s) wait for your yes" % len(drafts)
        elif unknown:
            group, why = 2, "an act has an unknown result"
        elif due_in is not None:
            group, why = 3, "due %s (%s)" % (due, days_text(due))
        elif age is not None and age >= STALE_DAYS:
            group, why = 4, "no line for %d days" % age
        else:
            group, why = 5, "no date"
        rows.append({"number": ws.name[:4], "name": st.get("name") or ws.name[5:],
                     "stage": st.get("stage"), "next": st.get("next"), "owner": st.get("owner"),
                     "why": why, "_key": (group, due_in if due_in is not None else 9999,
                                          -(age or 0), ws.name)})
    rows.sort(key=lambda r: r["_key"])
    for r in rows:
        del r["_key"]
    return rows


# ------------------------------------------------------------------ the record

def record(root, ws_dir):
    """Every line with the commit that added it, and a check.

    The commit of a line is read from the commit subjects. The check compares
    that with git blame, and the last commit with the file on disk."""
    rel = (ws_dir / LOG_NAME).relative_to(root).as_posix()
    number = ws_dir.name[:4]
    log = git(root, "log", "--reverse", "--format=%H%x09%s", "--", rel)
    commits = [row.split("\t", 1) for row in log.stdout.splitlines() if "\t" in row]
    named, stray = {}, []
    for sha, subject in commits:
        m = SUBJECT_RE.match(subject)
        if m and m.group(1) == number and m.group(3) not in named:
            named[m.group(3)] = (sha, m.group(2))
        else:
            stray.append(sha[:7])
    # Which commit last wrote each line of the committed file.
    blame = git(root, "blame", "--porcelain", "HEAD", "--", rel)
    wrote, current = [], None
    for row in blame.stdout.splitlines():
        if row.startswith("\t"):
            wrote.append((current, row[1:]))
        elif re.match(r"^[0-9a-f]{40} \d+ \d+", row):
            current = row.split(" ", 1)[0]
    rows, changed, no_commit, seen = [], [], [], set()
    for sha, raw in wrote:
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            lid = obj["id"]
        except (ValueError, KeyError, TypeError):
            no_commit.append("(unreadable row)")
            continue
        if lid in seen:
            continue
        seen.add(lid)
        own = named.get(lid)
        state = "ok"
        if not own:
            state = "no commit of its own"
            no_commit.append(lid)
        elif own[0] != sha or own[1] != obj.get("kind"):
            state = "changed after its commit"
            changed.append(lid)
        rows.append({"id": lid, "ts": obj.get("ts"), "by": obj.get("by"), "via": obj.get("via"),
                     "kind": obj.get("kind"), "commit": (own[0][:7] if own else sha[:7]),
                     "text": obj.get("text", ""), "state": state})
    removed = [lid for lid in named if lid not in seen]
    # The file on disk against the last commit.
    disk = {"changed": [], "removed": [], "added": [], "unreadable_rows": 0}
    path = root / rel
    if path.is_file():
        head_text = git(root, "show", "HEAD:%s" % rel).stdout
        disk_text = path.read_text(encoding="utf-8", errors="replace")
        if head_text != disk_text:
            disk = describe_difference(head_text, disk_text)
    else:
        disk["removed"] = list(seen)
    for row in rows:
        if row["id"] in disk["changed"]:
            row["state"] = "changed on disk, not committed"
        elif row["id"] in disk["removed"]:
            row["state"] = "removed on disk, not committed"
    all_changed = sorted(set(changed) | set(disk["changed"]))
    all_removed = sorted(set(removed) | set(disk["removed"]))
    all_orphans = sorted(set(no_commit) | set(disk["added"]))
    has_remote = bool(git_out(root, "remote"))
    return {
        "workspace": number, "lines": rows, "n_lines": len(rows),
        "removed": all_removed, "changed": all_changed, "no_commit": all_orphans,
        "stray_commits": stray, "unreadable_rows": disk["unreadable_rows"],
        "commits_checked": len(commits),
        "level": 1, "level_text": "Level 1: versioned" + (
            ". A remote exists, but sync does not check it yet." if has_remote else ", no remote."),
        "ok": not (all_removed or all_changed or all_orphans or stray or disk["unreadable_rows"]),
    }


def render_record(ws_dir, rec, name):
    out = ["%s  %s" % (rec["workspace"], name)]
    for r in rec["lines"]:
        flag = "" if r["state"] == "ok" else "   <-- %s" % r["state"].upper()
        out.append("%s  %-6s %-16s %-11s %s  %s%s" % (
            short_day(r["ts"]), r["by"], r["via"], r["kind"], r["commit"],
            one_line(r["text"], 56), flag))
    out.append("")
    out.append("%d lines. %d removed. %d changed. %d commits checked. %s" % (
        rec["n_lines"], len(rec["removed"]), len(rec["changed"]),
        rec["commits_checked"], rec["level_text"]))
    for lid in rec["removed"]:
        out.append("REMOVED    %s" % lid)
    for lid in rec["changed"]:
        out.append("CHANGED    %s" % lid)
    for lid in rec["no_commit"]:
        out.append("NO COMMIT  %s  (a line that 'log' did not write)" % lid)
    for sha in rec["stray_commits"]:
        out.append("STRAY      commit %s touched this log and names no line of it" % sha)
    if rec["unreadable_rows"]:
        out.append("UNREADABLE %d row(s) on disk" % rec["unreadable_rows"])
    return "\n".join(out)


# ------------------------------------------------------------------ verbs

def parse_set(pairs):
    """--set stage=agreed  --set consent.training=no  --set 'milestones=[...]'"""
    changes = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise Refused("--set needs key=value. Got '%s'." % pair)
        key, value = pair.split("=", 1)
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = value
        parts = key.strip().split(".")
        if not all(parts):
            raise Refused("Bad key '%s'." % key)
        node = changes
        for p in parts[:-1]:
            node = node.setdefault(p, {})
            if not isinstance(node, dict):
                raise Refused("Key '%s' is set twice in one line." % key)
        node[parts[-1]] = parsed
    return changes


def emit(args, payload, text):
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(text)


def cmd_new(args):
    root = find_root(args.root)
    ws, line = create_workspace(root, " ".join(args.name), via=args.via)
    emit(args, {"ok": True, "workspace": ws.name[:4], "folder": ws.relative_to(root).as_posix(),
                "id": line["id"], "commit": line["_commit"]},
         "Created %s (%s). First line %s, commit %s."
         % (ws.name[:4], ws.relative_to(root).as_posix(), line["id"], line["_commit"]))


def cmd_log(args):
    root = find_root(args.root)
    ws = resolve_ws(root, args.number)
    if args.text_file:
        text = sys.stdin.read() if args.text_file == "-" else Path(args.text_file).read_text(encoding="utf-8")
        text = text.rstrip("\n")
    else:
        text = " ".join(args.text)
    kind = args.kind
    if kind in KERNEL_KINDS:
        raise Refused("A '%s' line is written by the kernel inside 'send' only. "
                      "'send' is not built yet." % kind)
    via = args.via or detect_via()
    if kind == "fact" and not VIA_MODULE.match(via):
        raise Refused("A fact comes from a module's feed. Give --via module:<name>.")
    changes = parse_set(args.set)
    if not text.strip() and not changes and not args.file:
        raise Refused("Nothing to log. Give a text, a --set or a --file.")
    data = {}
    if args.data:
        try:
            data = json.loads(args.data)
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            raise Refused("--data must be one JSON object.")
    files = [file_entry(ws, f) for f in (args.file or [])]
    line = append(root, ws, kind, text, changes=changes, ref=args.ref, files=files,
                  data=data, via=via)
    emit(args, {"ok": True, "workspace": ws.name[:4], "kind": kind, "id": line["id"],
                "commit": line["_commit"]},
         "Logged %s %s %s, commit %s." % (ws.name[:4], kind, line["id"], line["_commit"]))


def cmd_show(args):
    root = find_root(args.root)
    if args.record:
        if not args.number:
            raise Refused("'show --record' needs a workspace number.")
        ws = resolve_ws(root, args.number)
        rec = record(root, ws)
        lines, _ = read_log(ws)
        name = fold(lines).get("name") or ws.name[5:]
        emit(args, rec, render_record(ws, rec, name))
        return 0 if rec["ok"] else 2
    if args.number:
        ws = resolve_ws(root, args.number)
        lines, problems = read_log(ws)
        text, st = render_show(ws, lines, problems)
        emit(args, {"ok": not problems, "workspace": ws.name[:4], "position": st,
                    "open_drafts": [d["id"] for d in open_drafts(lines)],
                    "n_lines": len(lines), "problems": problems}, text)
        return 0
    rows = rank(root)
    if not rows:
        emit(args, {"ok": True, "worklist": []}, "No open workspace. Start one: new <name>.")
        return 0
    out = []
    for r in rows:
        who = "%s: " % r["owner"] if r.get("owner") else ""
        out.append("%s  %-30s %-10s %s" % (r["number"], r["name"], r["stage"] or "-", r["why"]))
        if r.get("next"):
            out.append("      next  %s%s" % (who, one_line(r["next"], 80)))
    emit(args, {"ok": True, "worklist": rows}, "\n".join(out))
    return 0


def cmd_find(args):
    root = find_root(args.root)
    words = [w.lower() for w in args.words]
    hits = []
    for ws in workspace_dirs(root):
        for fname in (LOG_NAME, "messages.jsonl"):
            path = ws / fname
            if not path.is_file():
                continue
            for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
                low = raw.lower()
                if not all(w in low for w in words):
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                hay = json.dumps([obj.get("text"), obj.get("set"), obj.get("data"), obj.get("files")],
                                 ensure_ascii=False).lower()
                if all(w in hay for w in words):
                    hits.append({"workspace": ws.name[:4], "file": fname, "id": obj.get("id"),
                                 "ts": obj.get("ts"), "by": obj.get("by"), "via": obj.get("via"),
                                 "kind": obj.get("kind"), "text": obj.get("text", ""),
                                 "set": obj.get("set") or {}})
    hits.sort(key=lambda h: (str(h["ts"]), str(h["id"])), reverse=True)
    out = []
    for h in hits:
        text = h["text"] if args.full else one_line(h["text"], 160)
        extra = "  set %s" % json.dumps(h["set"], ensure_ascii=False) if h["set"] and args.full else ""
        out.append("%s  %s  %-11s %s  %s%s" % (h["workspace"], short_day(h["ts"]), h["kind"],
                                               str(h["id"])[-4:], text, extra))
    out.append("%d line(s) found for: %s" % (len(hits), " ".join(args.words)))
    emit(args, {"ok": True, "hits": hits}, "\n".join(out))


def demo_text(text, today):
    """{+14d} and {-3d} in a fixture become a date near today, so the demo never ages."""
    def swap(m):
        d = today + timedelta(days=int(m.group(1)))
        return "%d %s" % (d.day, d.strftime("%B"))
    return re.sub(r"\{([+-]\d+)d\}", swap, text)


def demo_value(value, today):
    if isinstance(value, str):
        m = re.match(r"^([+-]\d+)d$", value)
        if m:
            return (today + timedelta(days=int(m.group(1)))).isoformat()
        return demo_text(value, today)
    if isinstance(value, list):
        return [demo_value(v, today) for v in value]
    if isinstance(value, dict):
        return {k: demo_value(v, today) for k, v in value.items()}
    return value


def cmd_seed(args):
    if not args.demo:
        raise Refused("Only 'seed --demo' is built. The first-run intake comes in a later slice.")
    fixture = json.loads(FIXTURES.read_text(encoding="utf-8"))
    target = Path(args.to).expanduser().resolve() if args.to else HERE.parent / "demo"
    if target.exists() and any(target.iterdir()):
        raise Refused("%s exists and is not empty. Remove it, or give another folder "
                      "with --to." % target)
    target.mkdir(parents=True, exist_ok=True)
    r = git(target, "init", "-q")
    if r.returncode != 0:
        raise Refused("git init failed: %s" % r.stderr.strip())
    person = fixture["by"]
    git(target, "config", "user.name", person)
    git(target, "config", "user.email", "%s@example.invalid" % person)
    git(target, "config", "commit.gpgsign", "false")
    (target / ".gitattributes").write_text("*.jsonl merge=union\n", encoding="utf-8")
    today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)

    def stamp(entry):
        hh, mm = entry["at"].split(":")
        local_time = today - timedelta(days=int(entry["days_ago"])) + timedelta(hours=int(hh), minutes=int(mm))
        return local_time.astimezone(timezone.utc)

    events = []
    for w, ws in enumerate(fixture["workspaces"]):
        for n, entry in enumerate(ws["lines"]):
            events.append((stamp(entry), w, n, ws, entry))
    events.sort(key=lambda e: e[:3])
    count, folders = 0, {}
    with Lock(target):
        first_time = events[0][0] - timedelta(minutes=1)
        git(target, "add", "--", ".gitattributes")
        git(target, "commit", "-q", "--only", "-m", "Demo spine: union merge for logs",
            "--", ".gitattributes",
            env={"GIT_AUTHOR_DATE": iso(first_time), "GIT_COMMITTER_DATE": iso(first_time)})
        ensure_spine_ws(target, when=first_time, by=person)
        count += 1
        for when, w, n, ws, entry in events:
            if n == 0:
                folder, _ = create_workspace(target, ws["name"], when=when, by=person,
                                             via=entry.get("via", "human"), handle=entry.get("handle"),
                                             session=None)
                folders[w] = folder
                count += 1
                continue
            append(target, folders[w], entry["kind"], demo_text(entry.get("text", ""), today),
                   changes=demo_value(entry.get("set") or {}, today.date()), ref=entry.get("ref"),
                   data=entry.get("data"), via=entry["via"], by=person, when=when,
                   handle=entry.get("handle"), session=entry.get("session"))
            count += 1
    script = Path(__file__).resolve()
    emit(args, {"ok": True, "demo": str(target), "lines": count, "workspaces": len(folders)},
         "Demo spine built: %s\n%d lines in %d workspaces and workspace 0000. Each line has its commit.\n"
         "Every date is relative to today, so the demo does not age.\n\nTry:\n"
         "  cd %s\n  python3 %s show\n  python3 %s show 0001\n  python3 %s show 0001 --record\n"
         "  python3 %s find deposit\n  git log --oneline"
         % (target, count, len(folders), target, script, script, script, script))


def main(argv=None):
    p = argparse.ArgumentParser(prog="spine.py", description="SpineOS kernel: the record.")
    p.add_argument("--root", help="the spine folder (default: found from the working folder)")
    sub = p.add_subparsers(dest="verb")

    def common(sp):
        sp.add_argument("--json", action="store_true", help="print one JSON result")
        return sp

    s = common(sub.add_parser("new", help="create a workspace"))
    s.add_argument("name", nargs="+")
    s.add_argument("--via")
    s.set_defaults(fn=cmd_new)

    s = common(sub.add_parser("log", help="the only write: append one line and commit it"))
    s.add_argument("number")
    s.add_argument("text", nargs="*")
    s.add_argument("--text-file", help="read the text from a file, or from standard input with -")
    s.add_argument("--kind", default="note", choices=KINDS)
    s.add_argument("--set", action="append", metavar="KEY=VALUE")
    s.add_argument("--ref", help="the id, or the 4-character handle, of the line that this one answers")
    s.add_argument("--file", action="append", help="name a file inside the workspace folder")
    s.add_argument("--data", help="one JSON object: the fixed fields of the kind")
    s.add_argument("--via", help="the writer (default: SPINE_VIA, else claude-code or human)")
    s.set_defaults(fn=cmd_log)

    s = common(sub.add_parser("show", help="fold one workspace; with no number, the worklist"))
    s.add_argument("number", nargs="?")
    s.add_argument("--record", action="store_true", help="every line with its commit, and a check")
    s.set_defaults(fn=cmd_show)

    s = common(sub.add_parser("find", help="search every log"))
    s.add_argument("words", nargs="+")
    s.add_argument("--full", action="store_true", help="print each text whole")
    s.set_defaults(fn=cmd_find)

    s = common(sub.add_parser("seed", help="seed --demo builds the demo spine"))
    s.add_argument("--demo", action="store_true")
    s.add_argument("--to", help="where to build the demo (default: demo/ beside spine/)")
    s.set_defaults(fn=cmd_seed)

    args = p.parse_args(argv)
    if not args.verb:
        p.print_help()
        return 1
    try:
        return args.fn(args) or 0
    except Refused as e:
        if getattr(args, "json", False):
            payload = {"ok": False, "refused": str(e)}
            if hasattr(e, "detail"):
                payload["detail"] = e.detail
            print(json.dumps(payload, ensure_ascii=False))
        print("REFUSED: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
