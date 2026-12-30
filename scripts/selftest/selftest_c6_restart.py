#!/usr/bin/env python3
"""C6 regression tests for restart efficiency, completion ledger, and safeguards."""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
TOOL = ROOT / "scripts" / "completion-ledger.py"

spec = importlib.util.spec_from_file_location("completion_ledger", TOOL)
ledger_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ledger_mod)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_cli(*args, cwd):
    return subprocess.run(
        [sys.executable, str(TOOL), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )


def write_task(repo: Path, tid: str, rel: str, content: bytes, tests=None, smoke=None):
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    task = {"id": tid, "file": rel, "brief": f"build {tid}", "tests": tests or ["tests/test_a.py::test_ok"]}
    if smoke:
        task["smoke_check"] = smoke
    return task, sha256_bytes(content)


class TestC6CompletionLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        (self.repo / "src").mkdir()
        (self.repo / "tests").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _setup_done_task(self, state: Path, task: dict, digest: str, spec_v: int = 10):
        state.mkdir(parents=True, exist_ok=True)
        tid = task["id"]
        fp = ledger_mod.task_fingerprint(task)
        (state / f"{tid}.status").write_text("done\n")
        (state / f"{tid}.fp").write_text(f"{fp}\n")
        (state / f"{tid}.sha256").write_text(f"{digest}\n")
        (state / f"{tid}.accepted").write_text(json.dumps({
            "file_sha256": digest,
            "how": "ran",
            "smoke": False,
            "spec": spec_v,
            "tests": len(set(task.get("tests", []))),
        }))

    def test_record_and_restore_matching_task(self):
        t1, d1 = write_task(self.repo, "T1", "src/a.py", b"x = 1\n")
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": [t1]}))
        live = self.repo / ".pipeline-state" / "tasks"
        self._setup_done_task(live, t1, d1, spec_v=237)
        ledger = self.repo / ".pipeline-completions.json"

        r = run_cli("record", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan), "--task-state", str(live), cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)

        fresh = self.repo / "fresh-state"
        r2 = run_cli("restore", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan), "--task-state", str(fresh), cwd=self.repo)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("restored 1 task(s)", r2.stdout)
        self.assertEqual((fresh / "T1.status").read_text().strip(), "done")
        self.assertFalse((fresh / "T1.unverified").exists())
        acc = json.loads((fresh / "T1.accepted").read_text())
        self.assertEqual(acc["how"], "reused")
        self.assertEqual(acc["file_sha256"], d1)

    def test_changed_source_invalidates_restore(self):
        t1, d1 = write_task(self.repo, "T1", "src/a.py", b"x = 1\n")
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": [t1]}))
        live = self.repo / ".pipeline-state" / "tasks"
        self._setup_done_task(live, t1, d1, spec_v=237)
        ledger = self.repo / ".pipeline-completions.json"
        self.assertEqual(run_cli("record", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan), "--task-state", str(live), cwd=self.repo).returncode, 0)

        (self.repo / "src/a.py").write_bytes(b"x = 2\n")
        fresh = self.repo / "fresh-state"
        r = run_cli("restore", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan), "--task-state", str(fresh), cwd=self.repo)
        self.assertEqual(r.returncode, 0)
        self.assertIn("restored 0 task(s)", r.stdout)

    def test_changed_test_mapping_invalidates_restore(self):
        t1, d1 = write_task(self.repo, "T1", "src/a.py", b"x = 1\n", tests=["tests/test_a.py::test_1"])
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": [t1]}))
        live = self.repo / ".pipeline-state" / "tasks"
        self._setup_done_task(live, t1, d1, spec_v=237)
        ledger = self.repo / ".pipeline-completions.json"
        self.assertEqual(run_cli("record", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan), "--task-state", str(live), cwd=self.repo).returncode, 0)

        t1_changed = dict(t1, tests=["tests/test_a.py::test_2"])
        plan.write_text(json.dumps({"tasks": [t1_changed]}))
        fresh = self.repo / "fresh-state"
        r = run_cli("restore", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan), "--task-state", str(fresh), cwd=self.repo)
        self.assertEqual(r.returncode, 0)
        self.assertIn("restored 0 task(s)", r.stdout)

    def test_corrupted_accepted_marks_unverified_not_trusted(self):
        t1, d1 = write_task(self.repo, "T1", "src/a.py", b"x = 1\n")
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": [t1]}))
        ledger = self.repo / ".pipeline-completions.json"
        ledger.write_text(json.dumps({
            "schema_version": 1,
            "specs": {
                "237": {
                    "tasks": {
                        "T1": {
                            "file": "src/a.py",
                            "file_sha256": d1,
                            "fingerprint": ledger_mod.task_fingerprint(t1),
                            "accepted_by": {"how": "ran", "file_sha256": d1, "spec": 237, "tests": 0, "smoke": False},
                        }
                    }
                }
            },
        }))
        fresh = self.repo / "fresh-state"
        r = run_cli("restore", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan), "--task-state", str(fresh), cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((fresh / "T1.unverified").exists())
        self.assertFalse((fresh / "T1.accepted").exists())

    def test_corrupted_ledger_fails_closed(self):
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": []}))
        ledger = self.repo / ".pipeline-completions.json"
        ledger.write_text("{not valid json")
        r = run_cli("latest", "--ledger", str(ledger), cwd=self.repo)
        self.assertNotEqual(r.returncode, 0)

    def test_restore_skips_when_live_state_present(self):
        t1, d1 = write_task(self.repo, "T1", "src/a.py", b"x = 1\n")
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": [t1]}))
        live = self.repo / "live-state"
        live.mkdir()
        (live / "T1.status").write_text("pending\n")
        ledger = self.repo / ".pipeline-completions.json"
        r = run_cli("restore", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan), "--task-state", str(live), cwd=self.repo)
        self.assertEqual(r.returncode, 0)
        self.assertIn("live task state present", r.stdout)
        self.assertEqual((live / "T1.status").read_text().strip(), "pending")

    def test_deferred_untested_task_never_reused_as_done(self):
        t1, d1 = write_task(self.repo, "T1", "src/a.py", b"x = 1\n")
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": [t1]}))
        live = self.repo / "live-state"
        live.mkdir()
        (live / "T1.status").write_text("pending\n")
        (live / "T1.untested").write_text(f"237 0 {ledger_mod.task_fingerprint(t1)} {d1}\n")
        r = run_cli("reusable", "--plan", str(plan), "--task-state", str(live), cwd=self.repo)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")

    def test_deferred_recheck_task_reusable_only_with_any_entry(self):
        t1, d1 = write_task(self.repo, "T1", "src/a.py", b"x = 1\n")
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": [t1]}))
        live = self.repo / "live-state"
        live.mkdir()
        (live / "T1.status").write_text("pending\n")
        (live / "T1.recheck").write_text("lock\n")
        (live / "T1.sha256").write_text(f"{d1}\n")

        r1 = run_cli("reusable", "--plan", str(plan), "--task-state", str(live), cwd=self.repo)
        self.assertEqual(r1.stdout.strip(), "")
        r2 = run_cli("reusable", "--any-entry", "--plan", str(plan), "--task-state", str(live), cwd=self.repo)
        self.assertEqual(r2.stdout.strip(), "T1")

    def test_corrupted_cancelled_checkpoint_does_not_crash_evidence(self):
        t1, d1 = write_task(self.repo, "T1", "src/a.py", b"x = 1\n")
        plan = self.repo / "plan.json"
        plan.write_text(json.dumps({"tasks": [t1]}))
        bad_cp = self.repo / "bad-cp"
        bad_cp.mkdir()
        (bad_cp / "spec_version").write_text("237\n")
        (bad_cp / "plan-validated.json").write_text("{corrupt")

        good_cp = self.repo / "good-cp"
        (good_cp / "tasks").mkdir(parents=True)
        (good_cp / "spec_version").write_text("237\n")
        (good_cp / "plan-validated.json").write_text(json.dumps({"tasks": [t1]}))
        (good_cp / "tasks" / "T1.status").write_text("done\n")
        (good_cp / "tasks" / "T1.sha256").write_text(f"{d1}\n")

        bad_hex_cp = self.repo / "bad-hex-cp"
        (bad_hex_cp / "tasks").mkdir(parents=True)
        (bad_hex_cp / "spec_version").write_text("237\n")
        (bad_hex_cp / "plan-validated.json").write_text(json.dumps({"tasks": [t1]}))
        (bad_hex_cp / "tasks" / "T1.status").write_text("done\n")
        (bad_hex_cp / "tasks" / "T1.sha256").write_text("not-a-sha256\n")

        ledger = self.repo / ".pipeline-completions.json"
        r = run_cli(
            "evidence", "--spec-version", "237", "--ledger", str(ledger), "--plan", str(plan),
            "--checkpoint", str(bad_cp), "--checkpoint", str(bad_hex_cp), "--checkpoint", str(good_cp),
            cwd=self.repo,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"237\tT1\t{d1}", r.stdout)
        self.assertIn("skipping unreadable checkpoint", r.stderr)


if __name__ == "__main__":
    unittest.main()
