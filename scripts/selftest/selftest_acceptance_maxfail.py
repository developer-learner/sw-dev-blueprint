"""D-229: per-task acceptance stops a red run after a few failures.

everything v26 (2026-12-06): app.js crashed at load, and per-task acceptance
ran all 49 mapped Playwright tests to their 30s timeouts (14+ minutes)
before anyone could see the run was red. Per-task acceptance now passes
`--maxfail` to pytest, and test-verdict.py accepts the shortened report as a
red verdict. A green verdict still needs every selected test (D-189).

The real run_tests is driven through drive-runtime.sh with a stub sandbox.
"""

import json
import os
import re
import subprocess
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
NODES = [f"tests/test_ui.py::test_{i}[chromium]" for i in range(6)]


def _report(records, exitcode):
    tests = [{"nodeid": n, "outcome": o,
              **{p: {"outcome": "passed" if o == "passed" else
                     ("failed" if p == "call" else "passed")}
                 for p in ("setup", "call", "teardown")}}
             for n, o in records]
    summary = {"total": len(tests)}
    for _, o in records:
        summary[o] = summary.get(o, 0) + 1
    return {"exitcode": exitcode, "summary": summary, "collectors": [],
            "tests": tests}


def _run(tmp_path, records, runner, maxfail=None):
    approved = tmp_path / "scripts/.approved"
    approved.mkdir(parents=True, exist_ok=True)
    (approved / "test-nodeids").write_text("\n".join(NODES) + "\n")
    source = tmp_path / "injected-report.json"
    source.write_text(json.dumps(_report(records, runner)))
    env = {**os.environ, "SANDBOX_REPORT_SOURCE": str(source),
           "SANDBOX_STUB_RC": str(runner),
           "SANDBOX_ARG_LOG": str(tmp_path / "sandbox-args.txt")}
    env.pop("RUN_TESTS_MAXFAIL", None)
    env.pop("SWBP_MAXFAIL", None)
    if maxfail is not None:
        env["RUN_TESTS_MAXFAIL"] = str(maxfail)
    r = subprocess.run(
        ["bash", str(SCRIPTS / "selftest/drive-runtime.sh"), "tests",
         str(tmp_path), *NODES],
        capture_output=True, text=True, env=env)
    rc = re.search(r"^FINAL_TESTS_RC=(\d+)$", r.stdout, re.M)
    failing = re.search(r"^FINAL_FAILING=(.*)$", r.stdout, re.M)
    assert rc and failing, (r.stdout, r.stderr)
    return int(rc[1]), failing[1], r.stdout


CAPPED = [(n, "failed") for n in NODES[:3]]


def test_a_capped_red_run_is_a_red_verdict(tmp_path):
    rc, failing, out = _run(tmp_path, CAPPED, runner=1, maxfail=3)
    assert rc == 1, out
    assert failing.split("|") == NODES[:3] + ["MAXFAIL:3"]
    assert "--maxfail=3" in out


def test_without_the_cap_a_short_report_is_still_no_verdict(tmp_path):
    """The relaxation is tied to the cap the shell passed: the same short
    report from an uncapped run is incomplete evidence (D-189)."""
    rc, _failing, out = _run(tmp_path, CAPPED, runner=1)
    assert rc == 3, out
    assert "--maxfail" not in out


def test_a_short_red_report_below_the_cap_is_still_no_verdict(tmp_path):
    rc, _failing, out = _run(tmp_path, CAPPED[:2], runner=1, maxfail=3)
    assert rc == 3, out


def test_a_green_run_still_needs_every_selected_test(tmp_path):
    rc, _failing, out = _run(tmp_path, [(n, "passed") for n in NODES],
                             runner=0, maxfail=3)
    assert rc == 0, out
    rc, _failing, out = _run(tmp_path, [(n, "passed") for n in NODES[:5]],
                             runner=0, maxfail=3)
    assert rc == 3, out


def test_only_per_task_acceptance_sets_the_cap():
    """The milestone verdict, its flake triage and the full-suite check keep
    every failure: D-77 triage and DRIFT routing read the whole set."""
    src = (SCRIPTS / "orchestrate.sh").read_text()
    calls = [line for line in src.splitlines()
             if re.search(r"\brun_tests\b", line)
             and not line.lstrip().startswith("#")
             and "run_tests()" not in line]
    capped = [line for line in calls if "RUN_TESTS_MAXFAIL=" in line]
    # The third is the shared recheck of accepted files (D-280). When it is red,
    # each file runs its own capped acceptance.
    assert len(capped) == 3, capped
    task_runs = ('run_tests "${mapped[@]}"', 'run_tests "${tests[@]}"')
    assert all(any(run in line for run in task_runs) for line in capped)
    assert all("RUN_TESTS_MAXFAIL" not in line for line in calls
               if not any(run in line for run in task_runs))
