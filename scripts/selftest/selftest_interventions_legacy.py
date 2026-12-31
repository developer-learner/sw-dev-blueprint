"""D-211 / D-212: human-intervention metrics and existing-suite regression evidence.

D-211: metrics-report.py counts hand commits to the build lane — during a
milestone (`human_edits`) and after the previous one was declared done
(`post_success_fixes`) — from the D-174 `Swbp-Role` trailers.

D-212: legacy-regression.py turns a pytest json-report of the project's
pinned pre-existing suite into a report-only record, and orchestrate.sh's
legacy_regression() (extracted and run for real) wires it into success.
"""

from __future__ import annotations

import json
from collections import Counter
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
METRICS = SCRIPTS / "metrics-report.py"
LEGACY = SCRIPTS / "legacy-regression.py"


def git(root: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=root, check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(root: Path, subject: str, role: str | None, path: str = "src/app.py") -> None:
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(p.read_text() + "x\n" if p.exists() else "x\n")
    git(root, "add", "-A")
    msg = subject + (f"\n\nSwbp-Role: {role}\nSwbp-Run: r1\n" if role else "")
    git(root, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null",
        "commit", "-qm", msg)


@pytest.fixture
def history(tmp_path):
    """Two milestones, each with one hand edit mid-run. Between them: one
    hand fix to the build lane, one hand docs commit (not the build lane)."""
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "adopted legacy code", None)               # before any milestone
    commit(tmp_path, "[refreeze v1]", "tpm", "tests/test_a.py")
    commit(tmp_path, "[task T1] attempt 1", "coder")
    commit(tmp_path, "hand tweak during the run", "human")      # human_edits (v1)
    commit(tmp_path, "[success] spec v1", "pipeline", "tasks/CURRENT.md")
    v1 = git(tmp_path, "rev-parse", "HEAD")
    commit(tmp_path, "fix what v1 shipped", None)               # post_success_fixes (v2)
    commit(tmp_path, "notes", None, "docs/notes.md")            # not build lane
    commit(tmp_path, "[refreeze v2]", "tpm", "tests/test_b.py")
    commit(tmp_path, "[task T2] attempt 1", "coder")
    commit(tmp_path, "hand tweak during v2", "human")           # human_edits (v2)
    commit(tmp_path, "[success] spec v2", "pipeline", "tasks/CURRENT.md")
    return tmp_path, v1


def evidence(root: Path, milestone: str = "HEAD") -> str:
    r = subprocess.run([sys.executable, str(METRICS), "--root", str(root),
                        "--milestone", milestone, "--evidence"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_hand_fix_after_success_is_counted_against_the_next_milestone(history):
    root, _ = history
    out = evidence(root)
    assert "human_edits=1  post_success_fixes=1" in out   # the mid-v2 edit is not a fix


def test_hand_edit_during_a_milestone_is_counted_and_first_milestone_has_no_prior(history):
    root, v1 = history
    out = evidence(root, v1)
    assert "human_edits=1  post_success_fixes=n/a" in out


def test_build_lane_comes_from_gate_paths(history):
    root, _ = history
    (root / ".gate-paths").write_text("build=lib/\n")
    assert "human_edits=0  post_success_fixes=0" in evidence(root)
    (root / ".gate-paths").write_text("build=src/ docs/\n")
    assert "post_success_fixes=2" in evidence(root)   # the docs commit now counts


def test_legacy_regressions_column_reads_this_specs_record(history):
    root, _ = history
    (root / ".measurement").mkdir()
    (root / ".measurement" / "legacy-v2.json").write_text(
        json.dumps({"regressions": ["t.py::a", "t.py::b"]}))
    (root / ".measurement" / "legacy-v1.json").write_text(json.dumps({"regressions": ["x"]}))
    assert "legacy_regressions=2" in evidence(root)
    (root / ".measurement" / "legacy-v2.json").unlink()
    assert "legacy_regressions=n/a" in evidence(root)


def test_legacy_run_without_a_result_is_unknown_not_zero(history):
    """D-219: a record whose run produced no readable report carries an empty
    regressions list; that is "not checked", never "0 regressions"."""
    root, _ = history
    (root / ".measurement").mkdir()
    (root / ".measurement" / "legacy-v2.json").write_text(json.dumps(
        {"regressions": [], "run_problem": "no readable pytest report (pytest exit 4)"}))
    assert "legacy_regressions=n/a" in evidence(root)
    assert "legacy_regressions=0" not in evidence(root)


def test_old_metrics_table_gets_new_columns_without_losing_rows(history):
    root, _ = history
    old_cols = ["milestone", "date", "feature", "gate_hours", "selftest_count",
                "selftest_s", "em_calls", "em_waste", "flakes", "success_runs", "retry_runs"]
    (root / ".measurement").mkdir()
    tsv = root / ".measurement" / "metrics.tsv"
    tsv.write_text("\t".join(old_cols) + "\nold1\t2026-01-01\tv0" + "\t0" * 8 + "\n")
    r = subprocess.run([sys.executable, str(METRICS), "--root", str(root)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    lines = tsv.read_text().splitlines()
    assert lines[0].endswith("retry_runs\thuman_edits\tpost_success_fixes\tlegacy_regressions\tcoded_independent\tcoded_guided\tcoded_supplied")
    assert lines[1].startswith("old1\t") and lines[1].count("\t") == lines[0].count("\t")
    assert lines[2].split("\t")[11:14] == ["1", "1", ""]


# --- D-212: legacy-regression.py -----------------------------------------

def pin_project(root: Path, known: list[str] | None = None) -> None:
    import hashlib
    (root / "tests").mkdir(parents=True, exist_ok=True)
    files = {}
    for name, body in (("tests/test_old.py", "def test_a(): pass\n"),
                       ("tests/conftest.py", ""),
                       ("tests/.pytest_cache/README.md", "cache")):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        files[name] = hashlib.sha256(body.encode()).hexdigest()
    pin = {"files": files}
    if known is not None:
        pin["known_failing"] = known
    (root / "legacy-pin.json").write_text(json.dumps(pin))


def report(root: Path, tests: list[dict], collectors: list[dict] | None = None,
           rc: int = 1, write: bool = True) -> tuple[str, dict]:
    rpt = root / "r.json"
    if write:
        rpt.write_text(json.dumps({
            "tests": tests, "collectors": collectors or [], "exitcode": rc,
            "summary": {"total": len(tests), **Counter(t["outcome"] for t in tests)}}))
    out = root / "rec.json"
    r = subprocess.run([sys.executable, str(LEGACY), "--root", str(root), "report",
                        "--report", str(rpt), "--pytest-rc", str(rc), "--spec", "3",
                        "--out", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout, json.loads(out.read_text())


def test_targets_are_the_pinned_test_files_only(tmp_path):
    r = subprocess.run([sys.executable, str(LEGACY), "--root", str(tmp_path), "targets"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == ""          # no pin: nothing to run
    pin_project(tmp_path)
    r = subprocess.run([sys.executable, str(LEGACY), "--root", str(tmp_path), "targets"],
                       capture_output=True, text=True)
    assert r.stdout.split() == ["tests/test_old.py"]


def test_new_failures_are_regressions_known_failures_are_not(tmp_path):
    pin_project(tmp_path, known=["test_old.py::test_flaky"])
    line, rec = report(tmp_path, [
        {"nodeid": "test_old.py::test_a", "outcome": "passed"},
        {"nodeid": "test_old.py::test_b", "outcome": "failed"},
        {"nodeid": "test_old.py::test_c", "outcome": "error"},
        {"nodeid": "test_old.py::test_flaky", "outcome": "failed"},
        {"nodeid": "test_old.py::test_s", "outcome": "skipped"},
    ], collectors=[{"nodeid": "test_broken.py", "outcome": "failed"}])
    assert rec["regressions"] == ["test_broken.py", "test_old.py::test_b", "test_old.py::test_c"]
    assert rec["known_failing_seen"] == ["test_old.py::test_flaky"]
    assert (rec["passed"], rec["skipped"]) == (1, 1)
    assert "3 REGRESSION(S)" in line


def test_clean_run_says_so(tmp_path):
    pin_project(tmp_path)
    (tmp_path / "tests" / ".pytest_cache" / "README.md").unlink()   # caches come and go
    line, rec = report(tmp_path, [{"nodeid": "tests/test_old.py::test_a", "outcome": "passed"}], rc=0)
    assert rec["regressions"] == [] and "no regressions — 1 passed" in line
    assert rec["changed_files"] == []                    # cache files never count


def test_changed_pinned_file_is_reported(tmp_path):
    pin_project(tmp_path)
    (tmp_path / "tests" / "test_old.py").write_text("def test_a(): assert 0\n")
    line, rec = report(tmp_path, [{"nodeid": "tests/test_old.py::test_a", "outcome": "passed"}], rc=0)
    assert rec["changed_files"] == ["tests/test_old.py"]
    assert "1 pinned test file(s) changed" in line


def test_a_pinned_file_changed_through_refreeze_is_not_flagged(tmp_path):
    """Vortex carried its legacy tests into the frozen suite; refreeze then
    changed them. Bytes matching the frozen manifest are sanctioned; bytes
    matching neither the pin nor the manifest are still flagged."""
    import hashlib
    pin_project(tmp_path)
    body = b"def test_a(): assert 1\n"
    (tmp_path / "tests" / "test_old.py").write_bytes(body)
    fm = tmp_path / "scripts" / ".approved" / "frozen-manifest"
    fm.parent.mkdir(parents=True)
    fm.write_text(f"{hashlib.sha256(body).hexdigest()}  tests/test_old.py\n")
    _, rec = report(tmp_path, [{"nodeid": "tests/test_old.py::test_a", "outcome": "passed"}], rc=0)
    assert rec["changed_files"] == []
    (tmp_path / "tests" / "test_old.py").write_text("def test_a(): assert 2\n")
    _, rec = report(tmp_path, [{"nodeid": "tests/test_old.py::test_a", "outcome": "passed"}], rc=0)
    assert rec["changed_files"] == ["tests/test_old.py"]


def test_a_suite_that_could_not_run_is_not_reported_as_clean(tmp_path):
    pin_project(tmp_path)
    line, rec = report(tmp_path, [], rc=4, write=False)
    assert "NOT RUN" in line and rec["run_problem"]
    line, rec = report(tmp_path, [], rc=5)
    assert "NOT RUN" in line and "no tests" in rec["run_problem"]


# --- D-212: orchestrate.sh legacy_regression(), extracted and run ----------

HARNESS = r"""
set -uo pipefail
cd "$1"
PLANE_DIR="$2"; FROZEN_V=3; MEAS_DIR=.measurement
mark() { :; }
meas() { echo "$1" >> meas.log; }
eval "$(sed -n '/^legacy_regression() {/,/^}/p' "$PLANE_DIR/scripts/orchestrate.sh")"
legacy_regression || echo "legacy_regression returned nonzero"
printf 'NOTE=[%s]\n' "$LEGACY_NOTE"
"""


def run_hook(tmp_path: Path, sandbox_body: str) -> str:
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True)
    (plane / "scripts" / "orchestrate.sh").write_text((SCRIPTS / "orchestrate.sh").read_text())
    (plane / "scripts" / "legacy-regression.py").write_text(LEGACY.read_text())
    sb = plane / "scripts" / "sandbox-run.sh"
    sb.write_text("#!/usr/bin/env bash\n" + sandbox_body)
    sb.chmod(0o755)
    proj = tmp_path / "proj"
    proj.mkdir()
    if "NOPIN" not in sandbox_body:
        pin_project(proj)
    r = subprocess.run(["bash", "-c", HARNESS, "h", str(proj), str(plane)],
                       capture_output=True, text=True, timeout=60)
    assert "returned nonzero" not in r.stdout, r.stdout + r.stderr
    return r.stdout


FAILING_SUITE = """printf '%s' '{"tests": [{"nodeid": "test_old.py::test_a", "outcome": "failed"}], "exitcode":1, "summary":{"total":1,"failed":1}}' \
  > .cache/legacy-report.json
exit 1
"""


def test_success_hook_records_a_regression_without_failing(tmp_path):
    out = run_hook(tmp_path, FAILING_SUITE)
    assert "NOTE=[ Existing tests: 1 REGRESSION(S) — test_old.py::test_a" in out
    rec = json.loads((tmp_path / "proj" / ".measurement" / "legacy-v3.json").read_text())
    assert rec["regressions"] == ["test_old.py::test_a"]
    assert "legacy spec=3" in (tmp_path / "proj" / "meas.log").read_text()


def test_success_hook_reports_a_suite_that_could_not_run(tmp_path):
    out = run_hook(tmp_path, "exit 3\n")
    assert "NOTE=[ Existing tests: NOT RUN" in out


def test_success_hook_is_a_no_op_without_a_pin(tmp_path):
    out = run_hook(tmp_path, "# NOPIN\necho ran > sandbox-called\n")
    assert "NOTE=[]" in out
    assert not (tmp_path / "proj" / "sandbox-called").exists()


def test_success_path_calls_the_hook_before_writing_results():
    src = (SCRIPTS / "orchestrate.sh").read_text()
    call = src.index("  legacy_regression || true\n")
    results = src.index("${FLAKE_NOTE}${LEGACY_NOTE:-}")
    assert call < results < src.index("  finalize_success\nfi")




@pytest.mark.parametrize("rc", [1, 2, 3, 130])
def test_interrupted_legacy_report_cannot_claim_no_regressions(tmp_path, rc):
    pin_project(tmp_path)
    line, rec = report(tmp_path, [{"nodeid": "tests/test_old.py::test_a", "outcome": "passed"}], rc=rc)
    assert rec["run_problem"] and "no regressions" not in line


def test_pinned_test_file_absent_from_report(tmp_path):
    pin_project(tmp_path)
    line, rec = report(tmp_path, [{"nodeid": "tests/other.py::test_a", "outcome": "passed"}], rc=0)
    assert rec["run_problem"] and "no regressions" not in line


def test_milestone_effectiveness_assessment_tracks_all_seven_metrics(history):
    import hashlib
    root, v1 = history
    commit(root, "reopen defect in v2 auth", None, "src/app.py")
    commit(root, "[refreeze v3]", "tpm", "tests/test_c.py")
    commit(root, "[task T3] attempt 1", "coder", "src/app.py")
    commit(root, "[task T4] attempt 1", "coder", "src/other.py")
    commit(root, "[task T4] attempt 2", "coder", "src/other.py")
    commit(root, "[refreeze v4]", "tpm", "tests/test_c.py")
    commit(root, "emergency hotfix for timeout", "human", "src/app.py")
    commit(root, "[success] spec v4", "pipeline", "tasks/CURRENT.md")
    tip_sha = git(root, "rev-parse", "HEAD")

    (root / ".pipeline-completions.json").write_text(json.dumps({
        "schema_version": 1,
        "specs": {
            "4": {
                "tasks": {
                    "T3": {"file": "src/app.py", "file_sha256": "a" * 64, "fingerprint": "b" * 64},
                    "T4": {"file": "src/other.py", "file_sha256": "c" * 64, "fingerprint": "d" * 64},
                }
            }
        },
    }))

    ca = root / ".coder-archive"
    ca.mkdir()
    # T3 accepted on attempt 1; T4 took 2 attempts; T5 archived only (unaccepted).
    for name in ("4.T3.0.1.raw", "4.T4.0.1.raw", "4.T4.0.2.raw", "4.T5.0.1.raw", "4.T5.1.1.raw"):
        (ca / name).write_text("x\n")

    em = root / ".em-archive"
    for folder, meta in (
        ("2026-12-13_01_plan", "spec_version=4\nout=tasks/plan.json\noutcome=ok\nplan_gate=ok\n"),
        ("2026-12-13_02_plan", "spec_version=4\nout=tasks/plan.json\noutcome=ok\nplan_gate=rejected\n"),
        ("2026-12-13_03_diag", "spec_version=4\nout=tasks/diagnosis.json\noutcome=ok\nverdict=decomposition_wrong\ntask_id=DRIFT\n"),
        ("2026-12-13_04_diag", "spec_version=4\nout=tasks/diagnosis.json\noutcome=invalid_json\ntask_id=T4\n"),
        ("2026-12-13_05_other", "spec_version=3\nout=tasks/plan.json\noutcome=ok\nplan_gate=ok\n"),
    ):
        d = em / folder
        d.mkdir(parents=True)
        (d / "meta.txt").write_text(meta)

    meas = root / ".measurement"
    meas.mkdir(exist_ok=True)
    (meas / "counters").write_text(
        "2026-12-13T00:00:00Z\texit rc=1 phase=<none> task=<none> spec=4 elapsed=12s\n"
        "2026-12-13T00:01:00Z\texit rc=0 phase=<none> task=<none> spec=4 elapsed=10s\n"
    )
    (meas / "legacy-v4.json").write_text(json.dumps({"regressions": ["tests/test_old.py::test_reg"]}))

    # Real producer format: failed full run preserved in readiness-history.jsonl,
    # followed by a later passing checksummed readiness.json.
    (meas / "readiness-history.jsonl").write_text(
        json.dumps({
            "version": 1, "spec": "4", "scope": "full", "phase": "observed",
            "tested": "1" * 40, "at": 100, "verdict": 1, "runner": 1, "clean": False,
        }) + "\n"
    )
    passing_rec = {
        "version": 1, "scope": "full", "phase": "final", "tested": "2" * 40,
        "at": 200, "verdict": 0, "runner": 0, "clean": True,
        "identity": {"spec": "4"},
    }
    checksum = hashlib.sha256(json.dumps(passing_rec, sort_keys=True).encode()).hexdigest()
    (meas / "readiness.json").write_text(json.dumps({"checksum": checksum, "record": passing_rec}))

    (root / ".pipeline-flakes.json").write_text(json.dumps({
        "nodes": {"tests/test_b.py::test_flaky": [{"spec_version": 4}]}
    }))

    r_ro = subprocess.run(
        [sys.executable, str(METRICS), "--root", str(root), "--assessment"],
        capture_output=True, text=True,
    )
    assert r_ro.returncode == 0, r_ro.stderr
    assert not (meas / "assessment-v4.json").exists()
    data = json.loads(r_ro.stdout)

    assert data["feature"] == "v4"
    assert data["milestone_sha"] == tip_sha
    assert data["first_attempt_acceptance"] == {
        "tasks_total": 3,
        "accepted_tasks": 2,
        "unaccepted_tasks": 1,
        "first_attempt_passed": 1,
        "rate": round(1 / 3, 4),
    }
    assert data["em_interventions"]["total"] == 4
    assert data["em_interventions"]["response_valid"] == 2
    assert data["em_interventions"]["response_invalid"] == 2
    # Plan 1 passed plan_gate=ok (resolved); Plan 2 rejected (unresolved);
    # Diag 3 was decomposition_wrong with tpm_corrective_count=1 and no later plan (unresolved);
    # Diag 4 was invalid_json (unresolved).
    assert data["em_interventions"]["resolved"] == 1
    assert data["em_interventions"]["unresolved"] == 3
    assert data["em_interventions"]["plan_calls"] == {
        "total": 2, "response_valid": 1, "response_invalid": 1,
        "resolved": 1, "unresolved": 1, "unknown": 0,
    }
    assert data["em_interventions"]["diagnosis_calls"] == {
        "total": 2, "response_valid": 1, "response_invalid": 1,
        "resolved": 0, "unresolved": 2, "escalated": 0, "unknown": 0,
    }
    assert data["em_interventions"]["verdicts"] == {"decomposition_wrong": 1}
    assert data["tpm_corrective_briefs"]["count"] == 1
    assert data["tpm_corrective_briefs"]["refreezes_in_milestone"] == 2
    assert data["tpm_corrective_briefs"]["corrective_commits"][0]["subject"] == "[refreeze v4]"
    assert data["escaped_task_defects"]["total"] == 3
    assert data["escaped_task_defects"]["drift_diagnoses"] == 1
    assert data["escaped_task_defects"]["verdict_drift_runs"] == 1
    assert data["escaped_task_defects"]["accepted_verdict_flakes"] == 1
    assert data["escaped_task_defects"]["legacy_regressions"] == 1
    assert data["full_suite_only_regressions"]["count"] == 2
    assert data["full_suite_only_regressions"]["legacy_regressions"] == ["tests/test_old.py::test_reg"]
    assert data["full_suite_only_regressions"]["full_scope_runs_observed"] == 2
    assert data["full_suite_only_regressions"]["full_scope_failed_candidates"] == 1
    assert data["manual_interventions"]["count"] == 1
    assert data["manual_interventions"]["commits"][0]["subject"] == "emergency hotfix for timeout"
    assert data["reopened_defects"]["count"] == 1
    assert data["reopened_defects"]["commits"][0]["subject"] == "reopen defect in v2 auth"

    r_write = subprocess.run(
        [sys.executable, str(METRICS), "--root", str(root)],
        capture_output=True, text=True,
    )
    assert r_write.returncode == 0, r_write.stderr
    written = meas / "assessment-v4.json"
    assert written.is_file()
    assert json.loads(written.read_text()) == data

    r_v1 = subprocess.run(
        [sys.executable, str(METRICS), "--root", str(root), "--milestone", v1, "--assessment"],
        capture_output=True, text=True,
    )
    assert r_v1.returncode == 0, r_v1.stderr
    assert json.loads(r_v1.stdout)["reopened_defects"] is None


def test_assessment_coder_success_requires_acceptance_evidence(tmp_path):
    """An archived coder attempt without acceptance evidence must never count as passed."""
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "[refreeze v1]", "tpm", "tests/test_a.py")
    ca = tmp_path / ".coder-archive"
    ca.mkdir()
    (ca / "1.T1.0.1.raw").write_text("failed attempt\n")
    r = subprocess.run(
        [sys.executable, str(METRICS), "--root", str(tmp_path), "--feature", "v1", "--assessment"],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert data["first_attempt_acceptance"] == {
        "tasks_total": 1,
        "accepted_tasks": 0,
        "unaccepted_tasks": 1,
        "first_attempt_passed": 0,
        "rate": 0.0,
    }


def test_assessment_em_validity_vs_resolution_and_unknown_metrics(tmp_path):
    """Distinguish valid EM JSON from resolved interventions; report unavailable metrics as None."""
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "[refreeze v1]", "tpm", "tests/test_a.py")
    commit(tmp_path, "[task T1] attempt 2", "coder", "src/a.py")
    commit(tmp_path, "[success] spec v1", "pipeline", "tasks/CURRENT.md")

    (tmp_path / ".pipeline-completions.json").write_text(json.dumps({
        "schema_version": 1,
        "specs": {
            "1": {
                "tasks": {
                    "T1": {"file": "src/a.py", "file_sha256": "a" * 64, "fingerprint": "b" * 64},
                }
            }
        },
    }))
    em = tmp_path / ".em-archive"
    for folder, meta in (
        # First brief_wrong on T1 did NOT resolve (T1 needed a second diagnosis).
        ("2026-12-13_01_diag", "spec_version=1\nout=tasks/diagnosis.json\noutcome=ok\nverdict=brief_wrong\ntask_id=T1\n"),
        # Second brief_wrong on T1 resolved (T1 accepted, no further diagnosis or TPM refreeze).
        ("2026-12-13_02_diag", "spec_version=1\nout=tasks/diagnosis.json\noutcome=ok\nverdict=brief_wrong\ntask_id=T1\n"),
        # Escalation is valid and escalated (not resolved in-plane).
        ("2026-12-13_03_diag", "spec_version=1\nout=tasks/diagnosis.json\noutcome=ok\nverdict=contract_or_test_wrong\ntask_id=T2\n"),
    ):
        d = em / folder
        d.mkdir(parents=True)
        (d / "meta.txt").write_text(meta)

    r = subprocess.run(
        [sys.executable, str(METRICS), "--root", str(tmp_path), "--feature", "v1", "--assessment"],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)

    assert data["em_interventions"]["response_valid"] == 3
    assert data["em_interventions"]["response_invalid"] == 0
    assert data["em_interventions"]["resolved"] == 1
    assert data["em_interventions"]["unresolved"] == 1
    assert data["em_interventions"]["escalated"] == 1

    # No readiness.json and no legacy-v1.json -> unknown (None), never 0.
    fs = data["full_suite_only_regressions"]
    assert fs["count"] is None
    assert fs["legacy_regressions"] is None
    assert fs["full_scope_failed_candidates"] is None
    assert data["escaped_task_defects"]["legacy_regressions"] is None


def _metrics_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("metrics_report_d337", METRICS)
    mod = importlib.util.module_from_spec(spec)
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


def test_closing_report_lists_the_hand_repairs_after_the_last_success(history):
    """D-337: the commits post_success_fixes counts are named in the closing
    report, so a fault shipped green shows without anyone labelling it."""
    root, v1 = history
    m = _metrics_module()
    tip = git(root, "rev-parse", "HEAD")
    repairs = m.post_success_repairs(root, tip)
    assert [r["subject"] for r in repairs] == ["fix what v1 shipped"]   # docs and mid-run edits excluded
    assert m.post_success_repairs(root, v1) is None                       # nothing to count from
    assert m.post_success_repairs(root, "") is None


def test_closing_report_says_none_unknown_or_names_each_commit():
    m = _metrics_module()
    kind = {"files": 0, "first_attempt_accepted": 0, "rate": None}
    a = {"feature": "v2", "milestone": "abc", "roles": {},
         "coding": {"files": [], "by_model": {"m": {"independent": dict(kind)}}},
         "first_attempt_acceptance": {"tasks_total": 1, "first_attempt_passed": 1},
         "runs": {"total": 0, "stopped": 0, "stops": []},
         "acceptance_checks": {"tasks": None},
         "escaped_task_defects": {"accepted_verdict_flakes": 0},
         "full_suite_only_regressions": {"legacy_run_problem": None, "legacy_regressions": None},
         "exceptions": [], "duration": {"minutes_from_first_freeze": None, "minutes_building": None},
         "model_usage": []}
    assert "not known: no earlier finished milestone" in m.closing_report(a, [])
    assert m.REPAIRS_HEADING + "\n  none\n" in m.closing_report(a, [], [])
    many = [{"sha": f"a{i}", "subject": f"fix {i}", "role": "untagged"} for i in range(12)]
    text = m.closing_report(a, [], many)
    assert "12 commits changed the build lane between milestones, outside the pipeline" in text
    assert "    a0 fix 0" in text and "    a9 fix 9" in text and "a10 fix 10" not in text
    assert "and 2 more" in text


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
