"""Product review evidence on real Git histories and real verdict records."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
TOOL = SCRIPTS / "readiness.py"
PLANE = "a" * 40
NODE = "tests/test_app.py::test_item"


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, text=True, check=True,
                          capture_output=True).stdout.strip()


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
        "commit", "--no-gpg-sign", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def run(repo, *args, rc=0, plane=PLANE):
    r = subprocess.run([sys.executable, str(TOOL), *args], cwd=repo,
                       text=True, capture_output=True,
                       env={**os.environ, "SWBP_PLANE_SHA": plane})
    assert r.returncode == rc, (r.stdout, r.stderr)
    return r.stdout.strip()


def prepare(repo, checks=()):
    spec = repo / "scripts/.approved"
    spec.mkdir(parents=True)
    (repo / "tasks").mkdir()
    (repo / "tasks/plan.json").write_text('{"tasks":[]}')
    (repo / ".gitignore").write_text(".measurement/\n.cache/\n.pipeline-state/\n")
    (repo / ".swbp").write_text("ref=" + PLANE + "\n")
    (repo / "requirements.txt").write_text("pytest\n")
    (repo / "app.py").write_text("x = 1\n")
    (spec / "VERSION").write_text("3\n")
    (spec / "contracts.json").write_text(json.dumps({"host_checks": list(checks)}))
    (spec / "test-nodeids").write_text(NODE + "\n")
    (spec / "frozen-manifest").write_text("fixture")
    return commit(repo, "spec v3")


@pytest.fixture
def app(tmp_path):
    git(tmp_path, "init", "-qb", "main")
    git(tmp_path, "config", "user.name", "fixture")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    prepare(tmp_path)
    return tmp_path


def observe(app, scope="full", outcome="passed", node=NODE+"[one]", rc=0):
    key = run(app, "begin", scope)
    (app / ".cache").mkdir(exist_ok=True)
    row = {"nodeid": node, "outcome": outcome, "setup": {"outcome": "passed"},
           "call": {"outcome": outcome}, "teardown": {"outcome": "passed"}}
    (app / ".cache/test-report.json").write_text(json.dumps({
        "tests": [row], "exitcode": rc, "summary": {"total": 1, outcome: 1}}))
    run(app, "observe", key, str(rc), str(rc))
    return key


def finish(app, key, flake="0", legacy="-"):
    with (app / "tasks/CURRENT.md").open("a") as log:
        log.write("bookkeeping\n")
    commit(app, "[success] spec v3 (plane aaaaaaaaaaaa)")
    run(app, "finish", key, "1", flake, legacy)


def status(app, **kw):
    return json.loads(run(app, "show", "--json", **kw))["status"]


@pytest.mark.parametrize("scope", ["full", "fallback"])
def test_full_requires_finalization_and_expires(app, scope):
    key = observe(app, scope)
    assert status(app) == "incomplete"
    finish(app, key)
    assert status(app) == "ready"
    assert status(app, plane="b"*40) != "ready"
    run(app, "begin", "full")
    assert status(app) == "incomplete"


@pytest.mark.parametrize("file", ["app.py", "requirements.txt", "scripts/.approved/frozen-manifest",
                                  "tasks/plan.json", ".swbp", "extra.py"])
def test_dirty_or_replaced_candidate(app, file):
    finish(app, observe(app))
    (app / file).write_text("changed")
    assert status(app) != "ready"
    commit(app, "changed")
    assert status(app) != "ready"


def test_scoped_and_flakes(app):
    finish(app, observe(app, "scoped"))
    assert status(app) == "full-run-needed"
    finish(app, observe(app, outcome="failed", rc=1), "1")
    assert status(app) == "investigate"


def test_host_results_bound_to_candidate(app):
    (app / "scripts/.approved/contracts.json").write_text('{"host_checks":["browser"]}')
    commit(app, "host test")
    finish(app, observe(app))
    assert status(app) == "incomplete"
    run(app, "show", "--host", "browser", "fail")
    assert status(app) == "investigate"
    run(app, "show", "--host", "browser", "pass")
    assert status(app) == "ready"
    finish(app, observe(app))
    assert status(app) == "incomplete"


def test_mismatched_coverage_and_damaged_record(app):
    finish(app, observe(app, node="other.py::test_unknown"))
    assert status(app) != "ready"
    (app / ".measurement/readiness.json").write_text("{}")
    assert status(app) == "incomplete"


def test_legacy_evidence_is_current_and_requires_review(app):
    (app / "legacy-pin.json").write_text('{"files":{"tests/test_old.py":"hash"}}')
    rev = commit(app, "review legacy behavior")
    finish(app, observe(app))
    assert status(app) == "incomplete"
    key = observe(app)
    path = ".measurement/legacy-v3.json"
    (app / path).write_text(json.dumps({"spec_version":"3", "regressions":["a"],
        "run_problem":"", "skipped":0, "changed_files":[], "known_failing_seen":[]}))
    finish(app, key, legacy=path)
    assert status(app) == "review-needed"
    run(app, "show", "--review-legacy", rev)
    assert status(app) == "ready"


@pytest.mark.parametrize("fail", [0, 1])
def test_real_verdict_and_finalization(app, fail):
    """Run the shipped full verdict block and commit path with fixture test results."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    block = source[source.index("readiness_begin() {"):source.index("# --- D-77: flake triage")]
    final = source[source.index("finalize_success() {"):source.index("\ncheck_budget() {")]
    script = r'''
set -eu
PLANE_DIR="$1"
FULL_SUITE_CHECK=1
STATE_DIR=.pipeline-state
FROZEN_V=3
COMPLETION_LEDGER=.pipeline-completions.json
FLAKE_LEDGER=.pipeline-flakes.json
METRICS_REPORT_TOOL=/dev/null
FLAKE_RECORDS=""
check_budget() { :; }
record_measurement() { :; }
swbp_commit() { [ "$2" != "" ] && [ "$FAIL" = 0 ] && git commit -qm "$2"; }
run_tests() {
  READINESS_TRIES=$((READINESS_TRIES+1))
  LAST_PYTEST_RC=0
  TESTS_RC=0
}
''' + block + final + '''
echo done >> tasks/CURRENT.md
echo '{}' > "$COMPLETION_LEDGER"
finalize_success
'''
    observe(app)
    r = subprocess.run(["bash", "-c", script, "driver", str(SCRIPTS.parent)],
                       cwd=app, capture_output=True, text=True,
                       env={**os.environ, "SWBP_PLANE_SHA": PLANE, "FAIL": str(fail)})
    assert r.returncode == (3 if fail else 0), (r.stdout, r.stderr)
    assert status(app) == ("incomplete" if fail else "ready"), (r.stdout, r.stderr)


def test_newer_success_without_receipt_cannot_inherit_ready(app):
    finish(app, observe(app))
    (app / "tasks/CURRENT.md").write_text("another run")
    commit(app, "[success] spec v3 (plane aaaaaaaaaaaa)")
    assert status(app) != "ready"


def test_late_host_requirement_is_additive_and_bound_to_candidate(app):
    finish(app, observe(app))
    assert status(app) == "ready"
    run(app, "show", "--require-host", "browser")
    assert status(app) == "incomplete"
    run(app, "show", "--host", "browser", "pass")
    assert status(app) == "ready"
    run(app, "show", "--require-host", "mobile")
    assert status(app) == "incomplete"
    run(app, "show", "--host", "mobile", "fail")
    assert status(app) == "investigate"
    run(app, "show", "--require-host", "mobile")
    assert status(app) == "investigate"
    (app / "app.py").write_text("x = 3")
    commit(app, "changed")
    assert status(app) == "stale"
    assert subprocess.run([sys.executable, str(TOOL), "show", "--require-host", "browser"],
                          cwd=app, env={**os.environ, "SWBP_PLANE_SHA": PLANE}).returncode


def test_strict_readiness_requires_current_ready_candidate(app):
    run(app, "show", "--require-ready", rc=1)
    finish(app, observe(app))
    assert run(app, "show", "--require-ready").startswith("ready")
    (app / "app.py").write_text("x = 2")
    run(app, "show", "--require-ready", rc=1)


@pytest.mark.parametrize("replacement,expected", [
    ("2", "detected"), ("1 + 0", "survived"), ("1/0", "inconclusive"),
    ("(", "runner-error")])
def test_critical_probe_isolated(app, tmp_path_factory, replacement, expected):
    # Only this fixed selftest fixture runs via a local sandbox stand-in.
    import shutil
    plane = tmp_path_factory.mktemp("probe") / "scripts"
    plane.mkdir()
    for name in ("readiness.py", "source_paths.py", "test-verdict.py"):
        shutil.copy(SCRIPTS / name, plane)
    shutil.copy(SCRIPTS.parent / "Containerfile", plane.parent)
    stub = plane / "sandbox-run.sh"
    stub.write_text('#!/bin/sh\nshift 8\nexec python3 -B -m pytest "$@"\n')
    stub.chmod(0o755)
    (app / "src").mkdir()
    (app / "tests").mkdir()
    (app / "src/item.py").write_text("def x(): return 1\n")
    (app / "tests/test_app.py").write_text("from src.item import x\ndef test_item():\n    assert x() == 1\n")
    spec = app / "scripts/.approved/contracts.json"
    spec.write_text(json.dumps({"critical_mutations": [
        {"file": "src/item.py", "test": NODE, "find": "1", "replace": replacement}]}))
    commit(app, "critical check")
    observe(app, node=NODE, scope="scoped")
    # Reuse the synthetic initial report with an exact, passing full verdict.
    key = run(app, "begin", "full")
    r = subprocess.run([sys.executable, str(plane / "readiness.py"), "observe", key, "0", "0"],
                       cwd=app, env={**os.environ, "SWBP_PLANE_SHA": PLANE},
                       capture_output=True, text=True)
    assert r.returncode == 0 and expected in r.stderr, r.stderr
    finish(app, key)
    assert status(app) == ("ready" if expected == "detected" else "investigate")
    assert (app / "src/item.py").read_text() == "def x(): return 1\n"
