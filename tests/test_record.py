#!/usr/bin/env python3
"""Acceptance tests for slice 1: the record.  Run: python3 tests/test_record.py

Every verb runs in a new shell, as an agent's tool call does. No test keeps a
session, a working folder or a variable between two calls. Each test reads the
JSON result and the record itself, never only the exit code.
"""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SP = REPO / "spine" / "spine.py"
sys.path.insert(0, str(REPO / "spine"))
import spine  # noqa: E402


def shell(cwd, command):
    """One command in one new shell."""
    return subprocess.run(["/bin/sh", "-c", command], cwd=str(cwd),
                          capture_output=True, text=True)


def sp(cwd, *args):
    """One verb in one new shell. Returns (JSON result, process)."""
    cmd = " ".join(shlex.quote(a) for a in [sys.executable, str(SP), *args, "--json"])
    r = shell(cwd, cmd)
    try:
        result = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        result = None
    return result, r


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True).stdout


class TestFold(unittest.TestCase):
    """The four fold tests kept from the old code, in the new line shape."""

    def test_latest_wins(self):
        lines = [
            {"id": "a", "ts": "2026-01-01T10:00:00Z", "set": {"stage": "new", "owner": "jo"}},
            {"id": "b", "ts": "2026-01-02T10:00:00Z", "set": {"stage": "agreed"}},
            {"id": "c", "ts": "2026-01-03T10:00:00Z", "set": {"owner": "sam"}},
        ]
        st = spine.fold(lines)
        self.assertEqual(st["stage"], "agreed")
        self.assertEqual(st["owner"], "sam")

    def test_out_of_order_lines_fold_by_time(self):
        lines = [
            {"id": "b", "ts": "2026-01-05T10:00:00Z", "set": {"stage": "working"}},
            {"id": "a", "ts": "2026-01-01T10:00:00Z", "set": {"stage": "new"}},
        ]
        self.assertEqual(spine.fold(lines)["stage"], "working")

    def test_null_never_overwrites(self):
        lines = [
            {"id": "a", "ts": "2026-01-01T10:00:00Z", "set": {"owner": "jo"}},
            {"id": "b", "ts": "2026-01-02T10:00:00Z", "set": {"owner": None}},
        ]
        self.assertEqual(spine.fold(lines)["owner"], "jo")

    def test_outstanding_from_milestones(self):
        ms = [{"label": "d", "amount": 100, "status": "paid"},
              {"label": "f", "amount": 250, "status": "outstanding"}]
        self.assertEqual(spine.outstanding(ms), 250)

    def test_objects_merge_key_by_key(self):
        lines = [
            {"id": "a", "ts": "2026-01-01T10:00:00Z", "set": {"consent": {"training": "no", "quote": "yes"}}},
            {"id": "b", "ts": "2026-01-02T10:00:00Z", "set": {"consent": {"training": "yes", "quote": None}}},
        ]
        self.assertEqual(spine.fold(lines)["consent"], {"training": "yes", "quote": "yes"})


class DemoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.demo = Path(self.tmp.name).resolve() / "demo"
        result, r = sp(REPO, "seed", "--demo", "--to", str(self.demo))
        self.assertTrue(result and result["ok"], r.stderr)
        self.log1 = next(self.demo.glob("workspaces/0001_*")) / "log.jsonl"
        self.rel1 = self.log1.relative_to(self.demo).as_posix()

    def tearDown(self):
        self.tmp.cleanup()

    def lines(self, path=None):
        return [json.loads(x) for x in (path or self.log1).read_text().splitlines() if x.strip()]


class TestDemo(DemoCase):
    def test_demo_builds_and_reads(self):
        # every workspace has a clean record, and one commit for each line
        total = 0
        for ws in sorted(self.demo.glob("workspaces/*")):
            rec, _ = sp(self.demo, "show", ws.name[:4], "--record")
            self.assertTrue(rec["ok"], rec)
            self.assertEqual(rec["commits_checked"], rec["n_lines"])
            total += rec["n_lines"]
        commits = int(git(self.demo, "rev-list", "--count", "HEAD").strip())
        self.assertEqual(commits, total + 1)      # + the one commit for .gitattributes
        # the line shape of section 4.4, and UTC time
        for line in self.lines():
            self.assertEqual(tuple(line.keys()), spine.LINE_KEYS)
            self.assertRegex(line["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual({l["kind"] for l in self.lines()}, set(spine.KINDS))
        # the fold, the worklist and the search
        one, _ = sp(self.demo, "show", "0001")
        self.assertEqual(one["position"]["stage"], "working")
        self.assertEqual(one["position"]["milestones"][0]["status"], "paid")
        self.assertEqual(one["open_drafts"], [])
        work, _ = sp(self.demo, "show")
        numbers = [w["number"] for w in work["worklist"]]
        self.assertEqual(numbers[0], "0004")                 # a draft waits there
        self.assertNotIn("0002", numbers)                    # closed
        found, _ = sp(self.demo, "find", "page", "list")
        self.assertTrue(any(h["workspace"] == "0001" for h in found["hits"]))

    def test_demo_dates_are_relative(self):
        from datetime import date
        one, _ = sp(self.demo, "show", "0001")
        due = date.fromisoformat(one["position"]["due"])
        self.assertEqual((due - date.today()).days, 14)

    def test_unknown_key_and_stage_are_refused(self):
        before = self.log1.read_bytes()
        for bad in ("colour=red", "stage=done", "stages=[\"a\"]"):
            result, r = sp(self.demo, "log", "0001", "x", "--set", bad)
            self.assertFalse(result["ok"], bad)
            self.assertEqual(r.returncode, 2)
        self.assertEqual(self.log1.read_bytes(), before)
        # one line in workspace 0000 changes the list of stages
        ok, _ = sp(self.demo, "log", "0000", "Add a stage.", "--set",
                   'stages=["new","agreed","working","review","delivered","closed"]')
        self.assertTrue(ok["ok"])
        ok, _ = sp(self.demo, "log", "0001", "In review.", "--set", "stage=review")
        self.assertTrue(ok["ok"])

    def test_kernel_kinds_and_bad_writers_are_refused(self):
        for args in (["--kind", "act"], ["--kind", "decision"], ["--kind", "fact"],
                     ["--via", "somebody"]):
            result, _ = sp(self.demo, "log", "0001", "x", *args)
            self.assertFalse(result["ok"], args)

    def test_new_takes_the_next_number(self):
        result, _ = sp(self.demo, "new", "Quay Road Florist")
        self.assertEqual(result["workspace"], "0005")
        rec, _ = sp(self.demo, "show", "0005", "--record")
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["n_lines"], 1)
        subject = git(self.demo, "log", "-1", "--format=%s").strip()
        self.assertEqual(subject, "0005 note %s" % result["id"])


class TestRecord(DemoCase):
    def test_1_edited_old_line_is_refused_at_the_next_log(self):
        old = self.lines()[2]
        text = self.log1.read_text()
        self.assertIn("18,000", text)
        self.log1.write_text(text.replace("18,000", "28,000"))     # a plain edit of an old line
        result, r = sp(self.demo, "log", "0001", "A new note.")
        self.assertFalse(result["ok"])
        self.assertIn(old["id"], result["refused"])                # the refusal names the line
        self.assertIn(old["id"], result["detail"]["changed"])
        self.assertEqual(self.log1.read_text().count("\n"), 8)     # nothing was appended
        rec, r = sp(self.demo, "show", "0001", "--record")         # and the record names it
        self.assertFalse(rec["ok"])
        self.assertIn(old["id"], rec["changed"])
        # the same edit, committed with plain git, is named by the record too
        shell(self.demo, "git commit -q -am 'a quiet edit'")
        rec, _ = sp(self.demo, "show", "0001", "--record")
        self.assertFalse(rec["ok"])
        self.assertIn(old["id"], rec["changed"])
        self.assertEqual(len(rec["stray_commits"]), 1)

    def test_2_record_prints_every_line_with_its_commit(self):
        result, _ = sp(self.demo, "log", "0001", "Home page built.", "--set", "next=Build the menu page.")
        self.assertTrue(result["ok"])
        rec, _ = sp(self.demo, "show", "0001", "--record")
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["n_lines"], 9)
        self.assertEqual([r["id"] for r in rec["lines"]], [l["id"] for l in self.lines()])
        for row in rec["lines"]:
            # the commit that the record prints is the commit that added the line
            subject = git(self.demo, "log", "-1", "--format=%s", row["commit"]).strip()
            self.assertEqual(subject, "0001 %s %s" % (row["kind"], row["id"]))
            added = [x for x in git(self.demo, "show", "--format=", "--unified=0", row["commit"],
                                    "--", self.rel1).splitlines()
                     if x.startswith("+") and not x.startswith("+++")]
            self.assertEqual(len(added), 1)
            self.assertEqual(json.loads(added[0][1:])["id"], row["id"])
        text = shell(self.demo, "%s %s show 0001 --record" % (shlex.quote(sys.executable),
                                                             shlex.quote(str(SP)))).stdout
        self.assertIn("9 lines. 0 removed. 0 changed. 9 commits checked.", text)
        for row in rec["lines"]:
            self.assertIn(row["commit"], text)

    def test_3_four_writers_one_hundred_writes(self):
        before = int(git(self.demo, "rev-list", "--count", "HEAD").strip())
        n_before = len(self.lines())
        failures, written = [], []

        def writer(w):
            for i in range(25):
                result, r = sp(self.demo, "log", "0001", "writer %d, write %d" % (w, i))
                if result and result.get("ok"):
                    written.append(result["id"])
                else:
                    failures.append((w, i, r.stderr.strip()))

        threads = [threading.Thread(target=writer, args=(w,)) for w in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(failures, [])
        self.assertEqual(len(set(written)), 100)
        self.assertEqual(len(self.lines()), n_before + 100)
        self.assertEqual(int(git(self.demo, "rev-list", "--count", "HEAD").strip()), before + 100)
        # each of the 100 commits adds exactly one line, removes none, and names that line
        rows = git(self.demo, "log", "-100", "--format=%H%x09%s", "--", self.rel1).splitlines()
        self.assertEqual(len(rows), 100)
        named = set()
        for row in rows:
            sha, subject = row.split("\t")
            diff = git(self.demo, "show", "--format=", "--unified=0", sha).splitlines()
            files = [x for x in diff if x.startswith("+++ ")]
            added = [x for x in diff if x.startswith("+") and not x.startswith("+++")]
            removed = [x for x in diff if x.startswith("-") and not x.startswith("---")]
            self.assertEqual(files, ["+++ b/" + self.rel1])
            self.assertEqual(len(added), 1, subject)
            self.assertEqual(removed, [], subject)
            line = json.loads(added[0][1:])
            self.assertEqual(subject, "0001 note %s" % line["id"])
            named.add(line["id"])
        self.assertEqual(named, set(written))
        rec, _ = sp(self.demo, "show", "0001", "--record")
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["n_lines"], n_before + 100)
        self.assertEqual(git(self.demo, "status", "--porcelain").strip(), "")

    def test_4_line_from_a_plain_file_write_is_refused(self):
        forged = dict(self.lines()[-1], id="01a1e0000000-zzzz", text="I was never logged.")
        with open(self.log1, "a") as f:
            f.write(json.dumps(forged, separators=(",", ":")) + "\n")
        commits = git(self.demo, "rev-list", "--count", "HEAD")
        result, r = sp(self.demo, "log", "0001", "A real note.")
        self.assertFalse(result["ok"])
        self.assertEqual(result["detail"]["added"], ["01a1e0000000-zzzz"])
        self.assertEqual(git(self.demo, "rev-list", "--count", "HEAD"), commits)   # no commit
        self.assertNotIn("A real note.", self.log1.read_text())                    # no append
        rec, _ = sp(self.demo, "show", "0001", "--record")
        self.assertFalse(rec["ok"])
        self.assertIn("01a1e0000000-zzzz", rec["no_commit"])
        # after the file is put back, the next log works
        shell(self.demo, "git restore -- " + shlex.quote(self.rel1))
        result, _ = sp(self.demo, "log", "0001", "A real note.")
        self.assertTrue(result["ok"])

    def test_an_id_appears_once(self):
        # the same id with other content, committed with plain git: log refuses the file
        forged = dict(self.lines()[1], text="Other words under an old id.")
        with open(self.log1, "a") as f:
            f.write(json.dumps(forged, separators=(",", ":")) + "\n")
        shell(self.demo, "git commit -q -am 'forge'")
        result, _ = sp(self.demo, "log", "0001", "A note.")
        self.assertFalse(result["ok"])
        self.assertIn("appears twice", result["refused"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
