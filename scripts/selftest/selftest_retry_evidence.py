"""D-232: a retry carries new information, or it does not happen.

Pins the evidence a coder retry gets: browser page errors (recorded by the
read-only swbp_page_errors plugin, quoted by test-verdict.py), and the
previous attempt's own diff (task_attempt_brief). The retry decision itself
(evidence_is_informative in fail_attempt) is pinned in
selftest_catch_and_report.py. No browser is needed: the plugin is driven
through a fake `page` fixture.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ORCHESTRATE = SCRIPTS / "orchestrate.sh"


def test_plugin_records_page_errors_and_leaves_other_tests_alone(tmp_path):
    """everything v26: a load-time ReferenceError reached nobody; every
    browser test reported only a timeout. The plugin stores page and
    console errors in user_properties for tests that use `page`."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text(
        "import pytest\n"
        "class Msg:\n"
        "    def __init__(self, t, x): self.type, self.text = t, x\n"
        "class Err:\n"
        "    name, message = 'ReferenceError', 'moveDayToPast is not defined'\n"
        "class FakePage:\n"
        "    def __init__(self): self.handlers = {}\n"
        "    def on(self, event, fn): self.handlers.setdefault(event, []).append(fn)\n"
        "    def load(self):\n"
        "        for fn in self.handlers.get('pageerror', []): fn(Err())\n"
        "        for fn in self.handlers.get('console', []):\n"
        "            fn(Msg('log', 'fine')); fn(Msg('error', 'bad request'))\n"
        "@pytest.fixture\n"
        "def page():\n"
        "    return FakePage()\n")
    (tmp_path / "tests" / "test_x.py").write_text(
        "def test_plain():\n    assert True\n\n"
        "def test_page(page):\n    page.load()\n    assert False, 'locator timeout'\n")
    env = {**os.environ, "PYTHONPATH": str(SCRIPTS / "pytest_plugins")}
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
         "-p", "swbp_page_errors", "--json-report",
         "--json-report-file=r.json", "tests", "-q"],
        cwd=tmp_path, capture_output=True, text=True, env=env)
    assert r.returncode == 1, (r.stdout, r.stderr)
    tests = {t["nodeid"].split("::")[1]: t
             for t in json.loads((tmp_path / "r.json").read_text())["tests"]}
    assert tests["test_plain"]["outcome"] == "passed"
    assert "user_properties" not in tests["test_plain"]
    assert tests["test_page"]["user_properties"] == [{"swbp_page_errors": [
        "ReferenceError: moveDayToPast is not defined",
        "console.error: bad request"]}]


def test_verdict_quotes_page_errors_in_the_retry_evidence(tmp_path):
    node = "tests/test_ui.py::test_frog[chromium]"
    report = {
        "exitcode": 1, "summary": {"total": 1, "failed": 1}, "collectors": [],
        "tests": [{"nodeid": node, "outcome": "failed",
                   "setup": {"outcome": "passed"}, "teardown": {"outcome": "passed"},
                   "call": {"outcome": "failed", "crash": {
                       "message": "TimeoutError: Timeout 30000ms exceeded."}},
                   "user_properties": [{"swbp_page_errors": [
                       "ReferenceError: moveDayToPast is not defined"]}]}],
    }
    (tmp_path / ".cache").mkdir()
    (tmp_path / ".cache" / "test-report.json").write_text(json.dumps(report))
    (tmp_path / "scripts/.approved").mkdir(parents=True)
    (tmp_path / "scripts/.approved/test-nodeids").write_text(node + "\n")
    r = subprocess.run([sys.executable, str(SCRIPTS / "test-verdict.py"), "1", node],
                       cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 1, r.stdout
    assert "page errors: ReferenceError: moveDayToPast is not defined" \
        in r.stdout.splitlines()[1]


def test_retry_brief_carries_the_previous_attempts_diff(tmp_path):
    """The retry sees what the failed attempt already changed, so it does
    not repeat it; a first attempt (no failure yet) carries no diff."""
    body = ORCHESTRATE.read_text()
    start = body.index("task_attempt_brief() {")
    end = body.index("\n}\n", start) + 3
    field = body.index("plan_field() {")
    plan_field = body[field:body.index("\n}\n", field) + 3]
    state = tmp_path / "state"
    state.mkdir()
    (state / "T1.lastdiff").write_text("-old line\n+new line\n")
    script = f"""set -euo pipefail
TASK_STATE=state BRIEF_DIR=briefs FROZEN_V=3 PLANE_DIR=/nonexistent
python3() {{ echo "Do the thing."; }}
{plan_field}
{body[start:end]}
echo "--FIRST--"; task_attempt_brief T1 src/a.js quiet
printf 'tests failing — AssertionError: x\\n' > state/T1.lastfail
echo "--RETRY--"; task_attempt_brief T1 src/a.js quiet
"""
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    first, retry = r.stdout.split("--RETRY--")
    assert "+new line" not in first
    assert "That attempt changed the file like this" in retry
    assert "-old line\n+new line" in retry


def test_attempt_diff_is_saved_and_cleared_with_the_failure():
    body = ORCHESTRATE.read_text()
    assert 'git show --format= HEAD -- "$file" > "$TASK_STATE/$id.lastdiff"' in body
    for marker in ('"$TASK_STATE/$id.lastfail" "$TASK_STATE/$id.lastdiff"',
                   "{accepted,strikes,revisions,fp,lastfail,lastdiff,",
                   '"$TASK_STATE/$dep.lastfail" "$TASK_STATE/$dep.lastdiff"'):
        assert marker in body, marker


def test_sandbox_mounts_the_plugins_read_only_and_runs_load_them():
    sandbox = (SCRIPTS / "sandbox-run.sh").read_text()
    assert 'PLUGIN_MOUNT=(-v "$PLANE_DIR/scripts/pytest_plugins:/swbp-plugins:ro,z")' in sandbox
    assert "--env PYTHONPATH=/work:/swbp-plugins" in sandbox
    assert "-p swbp_page_errors" in ORCHESTRATE.read_text()
