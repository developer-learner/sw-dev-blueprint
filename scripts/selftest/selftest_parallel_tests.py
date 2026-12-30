"""C3a: parallel execution for the initial full-suite final verdict.

Exercises scripts/parallel-tests.py and its orchestrate.sh dispatch wiring
using real temporary git repositories and a deterministic stub sandbox runner
(no live container or VM changes required).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS.parent
PARALLEL_MOD = runpy.run_path(str(SCRIPTS / "parallel-tests.py"))
VERDICT_MOD = runpy.run_path(str(SCRIPTS / "test-verdict.py"))


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    )
    return res.stdout.strip()


def _record(
    nodeid: str,
    outcome: str = "passed",
    *,
    crash_msg: str | None = None,
    page_errors: list[str] | None = None,
) -> dict:
    call_phase: dict = {"outcome": outcome}
    if crash_msg is not None:
        call_phase["crash"] = {"path": nodeid.split("::")[0], "lineno": 10, "message": crash_msg}
        call_phase["longrepr"] = crash_msg
    rec: dict = {
        "nodeid": nodeid,
        "outcome": outcome,
        "setup": {"outcome": "passed"},
        "call": call_phase,
        "teardown": {"outcome": "passed"},
    }
    if page_errors:
        rec["user_properties"] = [{"swbp_page_errors": page_errors}]
    return rec


def _report(records: list[dict], exitcode: int, collectors: list[dict] | None = None) -> dict:
    summary: dict[str, int] = {"total": len(records)}
    for rec in records:
        o = rec["outcome"]
        summary[o] = summary.get(o, 0) + 1
    return {
        "exitcode": exitcode,
        "summary": summary,
        "collectors": collectors or [],
        "tests": records,
    }


def _make_collect_report(nodeids: list[str], exitcode: int = 0,
                         failed_collector: dict | None = None) -> dict:
    by_mod: dict[str, list[str]] = {}
    for nid in nodeids:
        mod = nid.split("::", 1)[0]
        by_mod.setdefault(mod, []).append(nid)
    collectors: list[dict] = [
        {"nodeid": "", "outcome": "passed", "result": [{"nodeid": "tests", "type": "Dir"}]},
        {
            "nodeid": "tests",
            "outcome": "passed",
            "result": [{"nodeid": mod, "type": "Module"} for mod in sorted(by_mod)],
        },
    ]
    for mod, items in sorted(by_mod.items()):
        collectors.append({
            "nodeid": mod,
            "outcome": "passed",
            "result": [{"nodeid": nid, "type": "Function"} for nid in items],
        })
    if failed_collector is not None:
        collectors.append(failed_collector)
    return {
        "exitcode": exitcode,
        "summary": {"total": 0, "collected": len(nodeids)},
        "collectors": collectors,
        "tests": [],
    }


def _make_candidate_repo(tmp_path: Path, frozen_ids: list[str],
                         extra_files: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "app"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / ".gitignore").write_text(".cache/\n.pipeline-state/\n.measurement/\n.coder-archive/\n")
    (repo / "src").mkdir()
    (repo / "src/app.py").write_text("VALUE = 1\n")
    (repo / "tests").mkdir()
    (repo / "tests/test_touch_grid.py").write_text("def test_placeholder():\n    assert True\n")
    approved = repo / "scripts/.approved"
    approved.mkdir(parents=True)
    (approved / "test-nodeids").write_text("\n".join(frozen_ids) + "\n")
    (approved / "VERSION").write_text("1\n")
    (approved / "frozen-manifest").write_text("manifest\n")
    (approved / "contracts.json").write_text(json.dumps({"critical_mutations": []}))
    if extra_files:
        for rel, content in extra_files.items():
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "candidate")
    return repo


def _make_stub_plane(tmp_path: Path, stub_script: str) -> Path:
    plane = tmp_path / "plane"
    scripts_dir = plane / "scripts"
    scripts_dir.mkdir(parents=True)
    shutil.copy2(SCRIPTS / "test-verdict.py", scripts_dir / "test-verdict.py")
    shutil.copy2(SCRIPTS / "parallel-tests.py", scripts_dir / "parallel-tests.py")
    shutil.copy2(SCRIPTS / "readiness.py", scripts_dir / "readiness.py")
    if (REPO_ROOT / "Containerfile").is_file():
        shutil.copy2(REPO_ROOT / "Containerfile", plane / "Containerfile")
    sandbox = scripts_dir / "sandbox-run.sh"
    sandbox.write_text(stub_script)
    sandbox.chmod(0o755)
    return plane


STUB_SANDBOX_DRIVER = r'''#!/usr/bin/env python3
"""Deterministic stub sandbox-run.sh driven by STUB_CONFIG JSON."""
import json, os, subprocess, sys
from pathlib import Path

cfg = json.loads(Path(os.environ["STUB_CONFIG"]).read_text())
log_path = Path(os.environ["STUB_LOG"])
args = sys.argv[1:]
sep = args.index("--")
cmd = args[sep + 1:]

head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
entry = {"cwd": os.getcwd(), "head": head, "args": args}
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\n")

if "--collect-only" in cmd:
    mode = cfg.get("collect_mode", "ok")
    if mode == "container_stop":
        print("podman unavailable", file=sys.stderr)
        sys.exit(125)
    if mode == "collection_error":
        rep = cfg["collect_report"]
        Path(".cache/collect-report.json").write_text(json.dumps(rep))
        sys.exit(rep["exitcode"])
    if mode == "no_tests":
        rep = {"exitcode": 5, "summary": {"total": 0}, "collectors": [], "tests": []}
        Path(".cache/collect-report.json").write_text(json.dumps(rep))
        sys.exit(5)
    Path(".cache/collect-report.json").write_text(json.dumps(cfg["collect_report"]))
    sys.exit(0)

if "--" in cmd:
    shard = cmd[cmd.index("--") + 1:]
else:
    shard = []

worker_behaviors = cfg.get("behaviors", {})
for nid in shard:
    b = worker_behaviors.get(nid)
    if b == "ignore_term":
        import signal, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        log_path.with_suffix(".ready").touch()
        time.sleep(6)
        log_path.with_suffix(".leaked").touch()
    if b == "stop_after_peer":
        import time
        for _ in range(200):
            if log_path.with_suffix(".ready").exists():
                sys.exit(125)
            time.sleep(.025)
        sys.exit(3)
    if b == "container_stop":
        print("podman daemon lost", file=sys.stderr)
        sys.exit(125)
    if b == "hung":
        Path(".cache/running-test.json").write_text(json.dumps({"test": nid, "limit": 300}))
        Path(".cache/hung-trace.txt").write_text(
            f'Timeout (0:05:00)!\nThread 0x1:\n  File "/work/src/app.py", line 1 in run\n'
        )
        sys.exit(137)
    if b == "malformed":
        Path(".cache/test-report.json").write_text("{not valid json")
        sys.exit(0)

records = []
exitcode = 0
for nid in shard:
    b = worker_behaviors.get(nid)
    if b == "drop":
        continue
    if isinstance(b, dict) and b.get("kind") == "fail":
        exitcode = 1
        rec = {
            "nodeid": nid,
            "outcome": "failed",
            "setup": {"outcome": "passed"},
            "call": {
                "outcome": "failed",
                "crash": {"path": nid.split("::")[0], "lineno": 12, "message": b["msg"]},
                "longrepr": b["msg"],
            },
            "teardown": {"outcome": "passed"},
        }
        if b.get("page_errors"):
            rec["user_properties"] = [{"swbp_page_errors": b["page_errors"]}]
        records.append(rec)
    elif b == "fake_green_failed":
        records.append({
            "nodeid": nid,
            "outcome": "failed",
            "setup": {"outcome": "passed"},
            "call": {"outcome": "failed", "longrepr": "boom"},
            "teardown": {"outcome": "passed"},
        })
    else:
        records.append({
            "nodeid": nid,
            "outcome": "passed",
            "setup": {"outcome": "passed"},
            "call": {"outcome": "passed"},
            "teardown": {"outcome": "passed"},
        })

for extra in cfg.get("inject_extra_on", {}).get(shard[0] if shard else "", []):
    records.append({
        "nodeid": extra,
        "outcome": "passed",
        "setup": {"outcome": "passed"},
        "call": {"outcome": "passed"},
        "teardown": {"outcome": "passed"},
    })

summary = {"total": len(records)}
for rec in records:
    summary[rec["outcome"]] = summary.get(rec["outcome"], 0) + 1
Path(".cache/test-report.json").write_text(json.dumps({
    "exitcode": exitcode,
    "summary": summary,
    "collectors": [],
    "tests": records,
}))
sys.exit(exitcode)
'''


def _run_parallel(repo: Path, plane: Path, cfg: dict, workers: int = 4) -> tuple[int, str, list[dict]]:
    cfg_path = repo.parent / "stub-config.json"
    log_path = repo.parent / "stub-log.jsonl"
    if log_path.exists():
        log_path.unlink()
    cfg_path.write_text(json.dumps(cfg))
    env = {**os.environ, "STUB_CONFIG": str(cfg_path), "STUB_LOG": str(log_path)}
    subprocess.run(
        [sys.executable, str(plane / "scripts/test-verdict.py"), "prepare"],
        cwd=repo, check=True, env=env,
    )
    res = subprocess.run(
        [sys.executable, str(plane / "scripts/parallel-tests.py"),
         "--plane", str(plane), "--workers", str(workers)],
        cwd=repo, capture_output=True, text=True, env=env,
    )
    entries = [json.loads(line) for line in log_path.read_text().splitlines() if line.strip()] if log_path.exists() else []
    return res.returncode, res.stderr, entries


def _verdict(repo: Path, plane: Path, runner_rc: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(plane / "scripts/test-verdict.py"), str(runner_rc), "tests/"],
        cwd=repo, capture_output=True, text=True,
    )


# --- Individual case sharding, isolation, discovery & readiness --------------

def test_large_parametrized_file_splits_across_isolated_clones_and_passes_readiness(tmp_path):
    cases = [f"tests/test_touch_grid.py::test_cell[{i:02d}]" for i in range(18)]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)
    head_sha = _git(repo, "rev-parse", "HEAD")

    rc, stderr, log = _run_parallel(
        repo, plane, {"collect_report": _make_collect_report(cases)}, workers=4
    )
    assert rc == 0, stderr
    # 1 discovery clone + 4 worker clones, all isolated from repo and on exact HEAD.
    assert len(log) == 5
    cwds = [entry["cwd"] for entry in log]
    assert len(set(cwds)) == 5
    assert str(repo.resolve()) not in cwds
    assert all(entry["head"] == head_sha for entry in log)
    worker_entries = [e for e in log if "--collect-only" not in e["args"]]
    assert len(worker_entries) == 4
    shard_sizes = sorted(len(e["args"][e["args"].index("--", e["args"].index("--") + 1) + 1:]) for e in worker_entries)
    assert shard_sizes == [4, 4, 5, 5]
    for e in worker_entries:
        for plugin in ("no:cacheprovider", "swbp_page_errors", "swbp_hung_test", "swbp_compare"):
            assert plugin in e["args"]

    v = _verdict(repo, plane, rc)
    assert v.returncode == 0, v.stdout

    env = {**os.environ, "SWBP_PLANE_SHA": "a" * 40}
    env.pop("SWBP_PLANE_SNAPSHOT", None)
    begin = subprocess.run(
        [sys.executable, str(plane / "scripts/readiness.py"), "begin", "full"],
        cwd=repo, capture_output=True, text=True, check=True, env=env,
    )
    key = begin.stdout.strip()
    subprocess.run(
        [sys.executable, str(plane / "scripts/readiness.py"), "observe", key, "0", "0"],
        cwd=repo, check=True, env=env,
    )
    rec = json.loads((repo / ".measurement/readiness.json").read_text())["record"]
    assert rec["clean"] is True
    assert rec["expected"] == 18 and rec["executed"] == 18
    assert rec["missing"] == 0 and rec["unexpected"] == 0


def test_bare_frozen_family_expands_across_workers_and_passes(tmp_path):
    bare = ["tests/test_touch_grid.py::test_cell"]
    expanded = [f"tests/test_touch_grid.py::test_cell[p{i}]" for i in range(6)]
    repo = _make_candidate_repo(tmp_path, bare)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    rc, stderr, log = _run_parallel(
        repo, plane, {"collect_report": _make_collect_report(expanded)}, workers=3
    )
    assert rc == 0, stderr
    assert len(log) == 4  # 1 collect + 3 workers
    v = _verdict(repo, plane, rc)
    assert v.returncode == 0, v.stdout


def test_unexpected_test_discovered_and_rejected_by_verdict(tmp_path):
    frozen = ["tests/test_a.py::test_one", "tests/test_a.py::test_two"]
    discovered = [*frozen, "tests/test_sneaky.py::test_unfrozen"]
    repo = _make_candidate_repo(tmp_path, frozen)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    rc, stderr, _ = _run_parallel(
        repo, plane, {"collect_report": _make_collect_report(discovered)}, workers=2
    )
    assert rc == 0, stderr
    v = _verdict(repo, plane, rc)
    assert v.returncode == 3
    assert "INVALID_REPORT" in v.stdout
    assert "test_unfrozen" in v.stdout


# --- Failure attribution, timeouts, container stops & fail-closed guards -----

def test_worker_failure_preserves_compare_and_page_errors(tmp_path):
    cases = [f"tests/test_ui.py::test_case[{i}]" for i in range(6)]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    cfg = {
        "collect_report": _make_collect_report(cases),
        "behaviors": {
            cases[3]: {
                "kind": "fail",
                "msg": "assert 'actual' == 'expected'",
                "page_errors": ["ReferenceError: grid is not defined"],
            }
        },
    }
    rc, stderr, log = _run_parallel(repo, plane, cfg, workers=3)
    assert rc == 1, stderr
    # All 3 workers still complete so the full failing set is preserved.
    assert len(log) == 4
    v = _verdict(repo, plane, rc)
    assert v.returncode == 1
    assert cases[3] in v.stdout
    assert "ReferenceError: grid is not defined" in v.stdout
    assert "assert 'actual' == 'expected'" in v.stdout


@pytest.mark.parametrize("behavior", ["drop", "malformed", "fake_green_failed"])
def test_bad_or_incomplete_worker_evidence_fails_closed(tmp_path, behavior):
    cases = [f"tests/test_a.py::test_{i}" for i in range(4)]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    cfg = {
        "collect_report": _make_collect_report(cases),
        "behaviors": {cases[1]: behavior},
    }
    rc, _stderr, _ = _run_parallel(repo, plane, cfg, workers=2)
    assert rc == 3
    assert not (repo / ".cache/test-report.json").exists()
    v = _verdict(repo, plane, rc)
    assert v.returncode == 3


def test_unassigned_extra_test_from_worker_fails_closed(tmp_path):
    cases = [f"tests/test_a.py::test_{i}" for i in range(4)]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    shards = PARALLEL_MOD["shard_nodeids"](cases, 2)
    cfg = {
        "collect_report": _make_collect_report(cases),
        "inject_extra_on": {shards[0][0]: ["tests/test_a.py::test_ghost"]},
    }
    rc, _stderr, _ = _run_parallel(repo, plane, cfg, workers=2)
    assert rc == 3
    assert not (repo / ".cache/test-report.json").exists()


def test_merge_rejects_duplicate_nodeid_across_workers():
    cases = ["tests/test_a.py::test_0", "tests/test_a.py::test_1"]
    r0 = _report([_record(cases[0])], 0)
    r1 = _report([_record(cases[0])], 0)
    with pytest.raises(ValueError, match="unassigned|duplicate"):
        PARALLEL_MOD["merge_worker_results"](
            cases, [[cases[0]], [cases[1]]], [(0, r0), (0, r1)],
            VERDICT_MOD["checked_records"],
        )
    with pytest.raises(ValueError, match="duplicate"):
        PARALLEL_MOD["merge_worker_results"](
            cases, [[cases[0]], [cases[0]]], [(0, r0), (0, r1)],
            VERDICT_MOD["checked_records"],
        )


def test_dirty_working_tree_refused_before_running_sandbox(tmp_path):
    cases = ["tests/test_a.py::test_0", "tests/test_a.py::test_1"]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)
    (repo / "src/app.py").write_text("VALUE = 2\n")

    rc, stderr, log = _run_parallel(
        repo, plane, {"collect_report": _make_collect_report(cases)}, workers=2
    )
    assert rc == 3
    assert "uncommitted" in stderr or "not clean" in stderr
    assert log == []
    assert not (repo / ".cache/test-report.json").exists()


def test_hung_worker_propagates_timeout_diagnostics_and_never_greens(tmp_path):
    cases = [f"tests/test_a.py::test_{i}" for i in range(4)]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    cfg = {
        "collect_report": _make_collect_report(cases),
        "behaviors": {cases[2]: "hung"},
    }
    rc, _stderr, _ = _run_parallel(repo, plane, cfg, workers=2)
    assert rc == 137
    assert not (repo / ".cache/test-report.json").exists()
    v = _verdict(repo, plane, rc)
    assert v.returncode == 3
    assert v.stdout.splitlines()[0] == "HUNG_TEST"
    assert cases[2] in v.stdout


def test_worker_container_stop_propagates_125(tmp_path):
    cases = [f"tests/test_a.py::test_{i}" for i in range(4)]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    cfg = {
        "collect_report": _make_collect_report(cases),
        "behaviors": {cases[0]: "container_stop"},
    }
    rc, stderr, _ = _run_parallel(repo, plane, cfg, workers=2)
    assert rc == 125
    assert "podman daemon lost" in stderr
    assert not (repo / ".cache/test-report.json").exists()


def test_discovery_collection_error_skips_workers_and_reports_collection_error(tmp_path):
    cases = ["tests/test_a.py::test_0"]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    collect_rep = _make_collect_report(
        [],
        exitcode=2,
        failed_collector={
            "nodeid": "tests/test_a.py",
            "outcome": "failed",
            "longrepr": "SyntaxError: invalid syntax",
            "result": [],
        },
    )
    cfg = {"collect_mode": "collection_error", "collect_report": collect_rep}
    rc, _stderr, log = _run_parallel(repo, plane, cfg, workers=3)
    assert rc == 2
    assert len(log) == 1  # discovery only; zero workers started
    v = _verdict(repo, plane, rc)
    assert v.returncode == 1
    assert "COLLECTION_ERROR" in v.stdout
    assert "SyntaxError" in v.stdout


def test_discovery_no_tests_reports_no_tests(tmp_path):
    repo = _make_candidate_repo(tmp_path, ["tests/test_a.py::test_0"])
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)

    rc, _stderr, log = _run_parallel(repo, plane, {"collect_mode": "no_tests"}, workers=3)
    assert rc == 5
    assert len(log) == 1
    v = _verdict(repo, plane, rc)
    assert v.returncode == 3
    assert "NO_TESTS" in v.stdout


# --- orchestrate.sh dispatch boundaries & default-on / override guarantees ---

def test_only_initial_full_verdict_sites_enable_parallel_dispatch():
    src = (SCRIPTS / "orchestrate.sh").read_text()
    calls = [
        line.strip()
        for line in src.splitlines()
        if re.search(r"\brun_tests\b", line)
        and not line.lstrip().startswith("#")
        and "run_tests()" not in line
    ]
    flagged = [line for line in calls if "RUN_TESTS_INITIAL_FULL_VERDICT=" in line]
    assert flagged == [
        "RUN_TESTS_INITIAL_FULL_VERDICT=1 run_tests",
        "RUN_TESTS_INITIAL_FULL_VERDICT=1 run_tests",
        'RUN_TESTS_INITIAL_FULL_VERDICT="$WHOLE_SUITE" run_tests ${VERDICT_RUN_ARGS[@]+"${VERDICT_RUN_ARGS[@]}"}',
    ]
    # Scoped D-219 flake re-run, D-77 isolation, per-task, and types_only stay unflagged.
    unflagged = [line for line in calls if "RUN_TESTS_INITIAL_FULL_VERDICT=" not in line]
    assert 'run_tests ${VERDICT_RUN_ARGS[@]+"${VERDICT_RUN_ARGS[@]}"}' in unflagged
    assert 'run_tests "$fid"' in unflagged
    assert 'RUN_TESTS_TYPES_ONLY=1 run_tests "$@"' in unflagged


def _drive_run_tests(tmp_path: Path, extra_env: dict[str, str], args: list[str]) -> subprocess.CompletedProcess[str]:
    work = tmp_path / "run"
    work.mkdir(parents=True, exist_ok=True)
    (work / "src").mkdir(exist_ok=True)
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(SCRIPTS / "test-verdict.py", plane / "scripts/test-verdict.py")
    (work / "scripts/.approved").mkdir(parents=True, exist_ok=True)
    node = "tests/test_a.py::test_0"
    (work / "scripts/.approved/test-nodeids").write_text(node + "\n")
    ok_report = json.dumps(_report([_record(node)], 0))
    (plane / "scripts/sandbox-run.sh").write_text(
        f"""#!/usr/bin/env bash
case " $* " in *" -- mypy "*) exit 0 ;; esac
echo "CALLED=serial" >&2
cat > .cache/test-report.json <<'JSON'
{ok_report}
JSON
exit 0
"""
    )
    (plane / "scripts/sandbox-run.sh").chmod(0o755)
    (plane / "scripts/parallel-tests.py").write_text(
        f"""#!/usr/bin/env python3
import sys
from pathlib import Path
print("CALLED=parallel:" + " ".join(sys.argv[1:]), file=sys.stderr)
Path(".cache/test-report.json").write_text({ok_report!r})
sys.exit(0)
"""
    )
    (plane / "scripts/parallel-tests.py").chmod(0o755)
    src = (SCRIPTS / "orchestrate.sh").read_text()
    fn = re.search(r"^run_tests\(\) \{.*?^\}", src, re.M | re.S)
    assert fn is not None
    harness = f"""set -euo pipefail
PLANE_DIR={str(plane)!r}
die() {{ echo "DIE:$*" >&2; exit 9; }}
mark() {{ echo "MARK:$*"; }}
container_stop() {{ echo "CONTAINER_STOP:$1" >&2; exit 125; }}
{fn.group(0)}
run_tests "$@"
echo "TESTS_RC=$TESTS_RC"
"""
    env = {**os.environ}
    for k in ("SWBP_TEST_WORKERS", "RUN_TESTS_INITIAL_FULL_VERDICT", "RUN_TESTS_MAXFAIL", "RUN_TESTS_TYPES_ONLY"):
        env.pop(k, None)
    env.update(extra_env)
    return subprocess.run(
        ["bash", "-c", harness, "--", *args],
        cwd=work, capture_output=True, text=True, env=env,
    )


def test_run_tests_dispatch_default_on_and_overrides(tmp_path):
    # Default ON (9 workers) on initial full verdict with maxfail=0 and full tests/.
    r = _drive_run_tests(tmp_path / "d1", {"RUN_TESTS_INITIAL_FULL_VERDICT": "1"}, [])
    assert r.returncode == 0 and "TESTS_RC=0" in r.stdout
    assert "MARK:tests parallel initial full verdict (workers=9)" in r.stdout

    # Explicit override to 1 falls back to serial even on initial full verdict.
    r = _drive_run_tests(
        tmp_path / "d2_serial",
        {"RUN_TESTS_INITIAL_FULL_VERDICT": "1", "SWBP_TEST_WORKERS": "1"},
        [],
    )
    assert r.returncode == 0 and "TESTS_RC=0" in r.stdout
    assert "tests parallel initial full verdict" not in r.stdout

    # Explicit override to another valid worker count is honored.
    r = _drive_run_tests(
        tmp_path / "d2_custom",
        {"RUN_TESTS_INITIAL_FULL_VERDICT": "1", "SWBP_TEST_WORKERS": "4"},
        [],
    )
    assert r.returncode == 0 and "TESTS_RC=0" in r.stdout
    assert "MARK:tests parallel initial full verdict (workers=4)" in r.stdout

    # Without RUN_TESTS_INITIAL_FULL_VERDICT (e.g. D-219 flake re-run with maxfail=0): stays serial.
    r = _drive_run_tests(tmp_path / "d3", {}, ["tests/"])
    assert r.returncode == 0 and "TESTS_RC=0" in r.stdout
    assert "tests parallel initial full verdict" not in r.stdout

    # Scoped node-IDs stay serial even if flag is set under the 9-worker default.
    r = _drive_run_tests(
        tmp_path / "d4",
        {"RUN_TESTS_INITIAL_FULL_VERDICT": "1"},
        ["tests/test_a.py::test_0"],
    )
    assert r.returncode == 0 and "TESTS_RC=0" in r.stdout
    assert "tests parallel initial full verdict" not in r.stdout

    # Non-zero maxfail stays serial under the 9-worker default.
    r = _drive_run_tests(
        tmp_path / "d5",
        {"RUN_TESTS_INITIAL_FULL_VERDICT": "1", "RUN_TESTS_MAXFAIL": "3"},
        [],
    )
    assert r.returncode == 0 and "TESTS_RC=0" in r.stdout
    assert "tests parallel initial full verdict" not in r.stdout


@pytest.mark.parametrize("bad", ["0", "00", "09", "10", "9" * 100, "-1", "abc"])
def test_invalid_worker_count_dies_loudly(tmp_path, bad):
    r = _drive_run_tests(tmp_path / f"bad_{bad}", {"SWBP_TEST_WORKERS": bad}, [])
    assert r.returncode == 9
    assert "SWBP_TEST_WORKERS must be a positive integer" in r.stderr


def test_incomplete_discovery_of_a_bare_family_fails_before_launch(tmp_path):
    family = "tests/test_a.py::test_a"
    repo = _make_candidate_repo(tmp_path, [family])
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)
    report = _make_collect_report([family + "[0]"])
    report["summary"]["collected"] = 2
    rc, err, calls = _run_parallel(repo, plane, {"collect_report": report})
    assert rc == 3 and "discovery count" in err and len(calls) == 1
    assert not (repo / ".cache/test-report.json").exists()


def test_container_stop_cancels_peer_ignoring_term(tmp_path):
    cases = ["tests/test_a.py::test_a", "tests/test_a.py::test_b"]
    repo = _make_candidate_repo(tmp_path, cases)
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)
    cfg = {"collect_report": _make_collect_report(cases),
           "behaviors": dict(zip(cases, ["ignore_term", "stop_after_peer"]))}
    rc, _, _ = _run_parallel(repo, plane, cfg, workers=2)
    assert rc == 125 and (tmp_path / "stub-log.ready").exists()
    assert not (tmp_path / "stub-log.leaked").exists()
    assert not (repo / ".cache/test-report.json").exists()


def test_parallel_entry_point_rejects_unbounded_worker_count(tmp_path):
    repo = _make_candidate_repo(tmp_path, [])
    plane = _make_stub_plane(tmp_path, STUB_SANDBOX_DRIVER)
    rc, _, calls = _run_parallel(repo, plane, {}, workers=10000)
    assert rc == 3 and not calls
