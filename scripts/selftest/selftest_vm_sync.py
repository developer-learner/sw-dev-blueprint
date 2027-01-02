"""D-205: copy-in / copy-out between host projects and the dev VM.

These drive the real scripts/vm-sync and scripts/vm_land.py. The "VM" is a
local directory (SWBP_VM_FAKE_HOME), so everything the VM side does — clone,
commit, bundle — is real git, and the host side is exactly what runs against
the Lima VM. The live round-trip through limactl is checked separately.

Acceptance (from the review that commissioned this):
  - each run gets an isolated snapshot;
  - only the run's commits return, never the workspace;
  - symlinks, submodules, path escapes, ignored files and conflicts with
    newer host edits are rejected;
  - a rejected or interrupted run leaves the host untouched.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
VM_SYNC = SCRIPTS / "vm-sync"
sys.path.insert(0, str(SCRIPTS))
from vm_land import path_problem  # noqa: E402

IDENT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
         "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(repo: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=check,
                          env={**os.environ, **IDENT}).stdout.strip()


def commit_file(repo: Path, rel: str, text: str, msg: str = "change") -> str:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    git(repo, "add", "-f", rel)
    git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def env(tmp_path: Path):
    host = tmp_path / "proj"
    host.mkdir()
    git(host, "init", "-q", "-b", "main")
    (host / ".gitignore").write_text(".env\n")
    commit_file(host, "app.py", "x = 1\n", "seed")
    vm = tmp_path / "vm"
    vm.mkdir()
    e = {**os.environ, **IDENT, "SWBP_VM_FAKE_HOME": str(vm)}
    return host, vm, e


def vm_sync(e: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(VM_SYNC), *args], capture_output=True,
                          text=True, env=e)


def start(host: Path, e: dict, *extra: str) -> tuple[str, Path]:
    r = vm_sync(e, "start", str(host), *extra)
    assert r.returncode == 0, (r.stdout, r.stderr)
    run = r.stdout.strip().splitlines()[-1]
    ws = Path(e["SWBP_VM_FAKE_HOME"]) / "swbp-runs" / host.name / run / "ws"
    assert (ws / ".git").is_dir()
    return run, ws


def host_state(host: Path) -> str:
    """A fingerprint of everything the host could lose: refs and file bytes."""
    h = hashlib.sha256()
    h.update(git(host, "for-each-ref", "--format=%(refname) %(objectname)").encode())
    for p in sorted(host.rglob("*")):
        if ".git" in p.relative_to(host).parts or not p.is_file():
            continue
        h.update(str(p.relative_to(host)).encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def test_round_trip_lands_only_the_runs_commits(env):
    host, _vm, e = env
    base = git(host, "rev-parse", "HEAD")
    run, ws = start(host, e)
    tip = commit_file(ws, "app.py", "x = 2\n", "vm work")
    (ws / "scratch.log").write_text("workspace junk that must not return\n")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert git(host, "rev-parse", "HEAD") == tip
    assert git(host, "rev-parse", "HEAD~1") == base
    assert (host / "app.py").read_text() == "x = 2\n"
    assert not (host / "scratch.log").exists()
    assert git(host, "for-each-ref", "refs/swbp-vm") == ""
    assert "landed" in vm_sync(e, "list", str(host)).stdout


def test_each_run_is_its_own_snapshot(env):
    host, _vm, e = env
    run1, ws1 = start(host, e)
    commit_file(ws1, "app.py", "x = 'run1'\n")
    run2, ws2 = start(host, e)
    assert run1 != run2 and ws1 != ws2
    assert (ws2 / "app.py").read_text() == "x = 1\n"


def test_uncommitted_and_ignored_host_files_stay_on_the_host(env):
    host, _vm, e = env
    (host / ".env").write_text("SECRET=1\n")
    (host / "draft.py").write_text("wip\n")
    _run, ws = start(host, e)
    assert not (ws / ".env").exists()
    assert not (ws / "draft.py").exists()


def test_copy_file_goes_in_but_never_comes_back(env):
    host, _vm, e = env
    (host / ".env").write_text("SECRET=1\n")
    run, ws = start(host, e, "--copy-file", ".env")
    assert (ws / ".env").read_text() == "SECRET=1\n"
    (ws / ".env").write_text("SECRET=changed-in-vm\n")
    commit_file(ws, "app.py", "x = 3\n")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (host / ".env").read_text() == "SECRET=1\n"


def test_nothing_to_land_is_a_clean_noop(env):
    host, _vm, e = env
    before = host_state(host)
    run, _ws = start(host, e)
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0 and "nothing to land" in r.stdout
    assert host_state(host) == before


def _rejected(host: Path, e: dict, run: str, before: str, needle: str):
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert needle in r.stderr, r.stderr
    assert host_state(host) == before, "a rejected landing changed the host"
    assert git(host, "for-each-ref", "refs/swbp-vm") == "", "quarantine ref left behind"


def test_symlink_is_rejected(env):
    host, _vm, e = env
    run, ws = start(host, e)
    (ws / "link").symlink_to("/etc/passwd")
    git(ws, "add", "link")
    git(ws, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "symlink")
    _rejected(host, e, run, host_state(host), "symlink")


def test_submodule_is_rejected(env):
    host, _vm, e = env
    run, ws = start(host, e)
    sha = git(ws, "rev-parse", "HEAD")
    git(ws, "update-index", "--add", "--cacheinfo", f"160000,{sha},vendor/sub")
    git(ws, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "gitlink")
    _rejected(host, e, run, host_state(host), "submodule")


def test_ignored_file_committed_in_the_vm_is_rejected(env):
    host, _vm, e = env
    run, ws = start(host, e)
    commit_file(ws, ".env", "SECRET=leaked\n", "commits a secret")
    _rejected(host, e, run, host_state(host), "ignores")


def test_merge_commit_is_rejected(env):
    host, _vm, e = env
    run, ws = start(host, e)
    git(ws, "checkout", "-q", "-b", "side")
    commit_file(ws, "side.py", "s = 1\n")
    git(ws, "checkout", "-q", "swbp-run")
    commit_file(ws, "main.py", "m = 1\n")
    git(ws, "-c", "core.hooksPath=/dev/null", "merge", "-q", "--no-ff", "-m", "merge", "side")
    _rejected(host, e, run, host_state(host), "merge commits")


def test_history_that_does_not_extend_the_snapshot_is_rejected(env):
    host, _vm, e = env
    run, ws = start(host, e)
    git(ws, "checkout", "-q", "--orphan", "rewritten")
    commit_file(ws, "app.py", "x = 'forged'\n", "unrelated root")
    git(ws, "branch", "-f", "swbp-run", "rewritten")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode != 0
    assert (host / "app.py").read_text() == "x = 1\n"


def test_crafted_dot_git_path_is_rejected(env):
    """Porcelain git refuses '.git' paths, but plumbing (mktree/commit-tree)
    does not — and on a case-insensitive host disk `x/.GIT/config` checks out
    as a nested repository config. The landing gate must refuse it."""
    host, _vm, e = env
    run, ws = start(host, e)

    def plumb(*args: str, stdin: str = "") -> str:
        return subprocess.run(["git", "-C", str(ws), *args], input=stdin,
                              capture_output=True, text=True, check=True,
                              env={**os.environ, **IDENT}).stdout.strip()

    blob = plumb("hash-object", "-w", "--stdin", stdin="[core]\n\thooksPath = /tmp\n")
    inner = plumb("mktree", stdin=f"100644 blob {blob}\tconfig\n")
    mid = plumb("mktree", stdin=f"040000 tree {inner}\t.GIT\n")
    base_tree = plumb("rev-parse", "HEAD^{tree}")
    entries = plumb("ls-tree", base_tree) + f"\n040000 tree {mid}\tx\n"
    top = plumb("mktree", stdin=entries)
    commit = plumb("commit-tree", top, "-p", "HEAD", "-m", "crafted")
    git(ws, "update-ref", "refs/heads/swbp-run", commit)
    _rejected(host, e, run, host_state(host), "'.git' component")


def test_unrelated_history_is_rejected_even_without_a_fast_forward(env):
    """With the host checkout on another branch, landing is a ref update, not
    a fast-forward merge — so the ancestry check alone must stop a run whose
    history does not extend the snapshot."""
    host, _vm, e = env
    run, ws = start(host, e)
    git(ws, "checkout", "-q", "--orphan", "rewritten")
    commit_file(ws, "app.py", "x = 'forged'\n", "unrelated root")
    git(ws, "branch", "-f", "swbp-run", "rewritten")
    git(host, "checkout", "-q", "-b", "elsewhere")
    before_main = git(host, "rev-parse", "main")
    _rejected(host, e, run, host_state(host), "does not extend the snapshot")
    assert git(host, "rev-parse", "main") == before_main


def test_host_branch_moved_since_snapshot_is_rejected(env):
    host, _vm, e = env
    run, ws = start(host, e)
    commit_file(ws, "app.py", "x = 'vm'\n")
    commit_file(host, "other.py", "o = 1\n", "newer host work")
    _rejected(host, e, run, host_state(host), "moved since the snapshot")


def test_uncommitted_host_edit_to_a_touched_file_is_rejected(env):
    host, _vm, e = env
    run, ws = start(host, e)
    commit_file(ws, "app.py", "x = 'vm'\n")
    (host / "app.py").write_text("x = 'my unsaved host edit'\n")
    _rejected(host, e, run, host_state(host), "uncommitted edits")
    assert (host / "app.py").read_text() == "x = 'my unsaved host edit'\n"


def test_host_on_another_branch_gets_a_ref_update_only(env):
    host, _vm, e = env
    run, ws = start(host, e)
    tip = commit_file(ws, "app.py", "x = 'vm'\n")
    git(host, "checkout", "-q", "-b", "elsewhere")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert git(host, "rev-parse", "main") == tip
    assert (host / "app.py").read_text() == "x = 1\n", "working tree must not change"


def test_interrupted_run_leaves_the_host_untouched(env):
    host, vm, e = env
    before = host_state(host)
    run, ws = start(host, e)
    commit_file(ws, "app.py", "x = 'half done'\n")
    # The VM disappears mid-run (here: its disk is gone before landing).
    import shutil
    shutil.rmtree(vm / "swbp-runs")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode != 0
    assert host_state(host) == before
    assert git(host, "for-each-ref", "refs/swbp-vm") == ""


def test_land_trusts_the_host_record_not_the_vm(env):
    host, _vm, e = env
    first = git(host, "rev-parse", "HEAD")
    commit_file(host, "app.py", "x = 'host v2'\n", "host moves before the run")
    run, ws = start(host, e)
    # The VM rewrites its own meta to claim an older base; land must ignore it.
    meta = ws.parent / "meta"
    meta.write_text(meta.read_text().replace(git(host, "rev-parse", "HEAD"), first))
    tip = commit_file(ws, "app.py", "x = 'vm'\n")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert git(host, "rev-parse", "HEAD") == tip


def test_discard_removes_the_vm_clone_and_blocks_landing(env):
    host, _vm, e = env
    run, ws = start(host, e)
    r = vm_sync(e, "discard", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not ws.exists()
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode != 0 and "discarded" in r.stderr


@pytest.mark.parametrize("path,ok", [
    ("src/app.py", True), ("a/b/c.txt", True),
    ("../escape", False), ("/abs", False), ("a//b", False), ("a/./b", False),
    (".git/hooks/post-merge", False), ("sub/.GIT/config", False),
    ("x/.Git", False), ("a\\b", False), ("", False),
])
def test_path_policy(path, ok):
    assert (path_problem(path) is None) is ok


# --- D-207: run telemetry comes home (catch ledger + metrics), nothing else ---

def _ignore_telemetry(host: Path) -> None:
    (host / ".gitignore").write_text(".env\n.catch-ledger.json\n.measurement/\n")
    git(host, "add", ".gitignore")
    git(host, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "ignore telemetry")


def _vm_telemetry(ws: Path, ledger: str | None, metrics: str | None) -> None:
    if ledger is not None:
        (ws / ".catch-ledger.json").write_text(ledger)
    if metrics is not None:
        (ws / ".measurement").mkdir(exist_ok=True)
        (ws / ".measurement" / "metrics.tsv").write_text(metrics)


LEDGER = '{"schema_version": 1, "gates": {"test-verdict": [{"spec_version": 4}]}}'
METRICS = "milestone\tfeature\nabc123\tv4\n"


def test_land_brings_home_the_runs_telemetry(env):
    host, _vm, e = env
    _ignore_telemetry(host)
    run, ws = start(host, e)
    commit_file(ws, "app.py", "x = 2\n")
    _vm_telemetry(ws, LEDGER, METRICS)
    (ws / "unlisted.log").write_text("never returns\n")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert json.loads((host / ".catch-ledger.json").read_text())["gates"] == \
        {"test-verdict": [{"spec_version": 4}]}
    assert (host / ".measurement" / "metrics.tsv").read_text() == METRICS
    assert not (host / "unlisted.log").exists()


def test_discarded_run_still_brings_home_its_catches(env):
    """Gates catch the local model mostly in runs that fail — those runs are
    discarded, and their evidence must not go with them."""
    host, _vm, e = env
    _ignore_telemetry(host)
    run, ws = start(host, e)
    _vm_telemetry(ws, LEDGER, None)
    r = vm_sync(e, "discard", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "test-verdict" in (host / ".catch-ledger.json").read_text()


def test_telemetry_is_merged_not_overwritten(env):
    host, _vm, e = env
    _ignore_telemetry(host)
    (host / ".catch-ledger.json").write_text(
        '{"schema_version": 1, "gates": {"mypy": [{"spec_version": 2}]}}')
    (host / ".measurement").mkdir()
    (host / ".measurement" / "metrics.tsv").write_text("milestone\tfeature\nold999\tv2\n")
    run, ws = start(host, e)
    _vm_telemetry(ws, LEDGER, METRICS)
    vm_sync(e, "discard", str(host), run)
    gates = json.loads((host / ".catch-ledger.json").read_text())["gates"]
    assert set(gates) == {"mypy", "test-verdict"}
    assert (host / ".measurement" / "metrics.tsv").read_text() == \
        "milestone\tfeature\nold999\tv2\nabc123\tv4\n"


def test_model_calls_come_home_once_with_known_fields_only(env):
    host, _vm, e = env
    _ignore_telemetry(host)
    call = {"ts": "2026-12-24T10:00:00Z", "role": "coder", "model": "m", "outcome": "ok", "total_tokens": 7}
    old = {**call, "ts": "2026-12-24T09:00:00Z"}
    (host / ".measurement").mkdir()
    record = host / ".measurement/llm-telemetry.jsonl"
    record.write_text(json.dumps(old, sort_keys=True) + "\n")
    for _ in range(2):
        run, ws = start(host, e)
        (ws / ".measurement").mkdir(exist_ok=True)
        (ws / ".measurement/llm-telemetry.jsonl").write_text(
            json.dumps({**call, "prompt": "text of the prompt", "prompt_tokens": "many"}) + "\nbroken\n")
        r = vm_sync(e, "discard", str(host), run)
        assert r.returncode == 0, (r.stdout, r.stderr)
    assert [json.loads(row) for row in record.read_text().splitlines()] == [old, call]


def test_metrics_with_appended_columns_merge_into_an_older_host_table(env):
    """D-211 appends metrics columns. A host table with the older header gets
    the new header and its old rows padded; a different table is refused."""
    host, _vm, e = env
    _ignore_telemetry(host)
    (host / ".measurement").mkdir()
    (host / ".measurement" / "metrics.tsv").write_text("milestone\tfeature\nold999\tv2\n")
    run, ws = start(host, e)
    _vm_telemetry(ws, None, "milestone\tfeature\thuman_edits\nabc123\tv4\t1\n")
    vm_sync(e, "discard", str(host), run)
    assert (host / ".measurement" / "metrics.tsv").read_text() == \
        "milestone\tfeature\thuman_edits\nold999\tv2\t\nabc123\tv4\t1\n"
    run, ws = start(host, e)
    _vm_telemetry(ws, None, "other\ttable\nx\ty\n")
    r = vm_sync(e, "discard", str(host), run)
    assert "header differs" in r.stderr
    assert "abc123" in (host / ".measurement" / "metrics.tsv").read_text()


def test_bad_telemetry_warns_and_never_blocks_landing(env):
    host, _vm, e = env
    _ignore_telemetry(host)
    run, ws = start(host, e)
    tip = commit_file(ws, "app.py", "x = 2\n")
    _vm_telemetry(ws, '{"schema_version": 1, "gates": {"x": [{"spec_version": 0}]}}',
                  "other\theader\nrow\tvalue\n")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert git(host, "rev-parse", "HEAD") == tip
    assert "catch ledger was rejected" in r.stderr
    assert not (host / ".catch-ledger.json").exists()


def test_telemetry_the_project_does_not_ignore_is_not_written(env):
    host, _vm, e = env  # fixture .gitignore covers only .env
    run, ws = start(host, e)
    _vm_telemetry(ws, LEDGER, METRICS)
    r = vm_sync(e, "discard", str(host), run)
    assert "not in proj's .gitignore" in r.stderr, r.stderr
    assert not (host / ".catch-ledger.json").exists()
    assert not (host / ".measurement").exists()


def test_readiness_transfers_only_after_landing_and_host_checks_stay_local(env, monkeypatch):
    import selftest_readiness as ready
    host, _vm, e = env
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    ready.prepare(host, ["audio"])
    run, ws = start(host, e)
    ready.finish(ws, ready.observe(ws))
    ready.run(ws, "show", "--host", "audio", "pass")
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (host / ".measurement/readiness.json").is_file(), r.stderr
    assert ready.status(host) == "incomplete"
    ready.run(host, "show", "--host", "audio", "pass")
    assert ready.status(host) == "ready"
    (host / "app.py").write_text("edited")
    assert ready.status(host) != "ready"


def test_vm_land_transfers_and_verifies_legacy_report(env, monkeypatch):
    import selftest_readiness as ready
    host, _vm, e = env
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    (host / "legacy-pin.json").write_text('{"files":{"tests/test_old.py":"hash"}}')
    ready.prepare(host)
    run, ws = start(host, e)
    key = ready.observe(ws)
    (ws / ".measurement/legacy-v3.json").write_text(json.dumps({
        "spec_version": "3", "regressions": ["tests/test_old.py::test_old"],
        "run_problem": "", "skipped": 0, "changed_files": [], "known_failing_seen": []}))
    ready.finish(ws, key, legacy=".measurement/legacy-v3.json")
    # A review written in the VM is not the host's: it is dropped on the way in.
    ready.run(ws, "show", "--review-legacy", git(ws, "rev-parse", "HEAD"), "--disposition", "Fine by me")
    assert ready.status(ws) == "ready"
    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (host / ".measurement/readiness.json").is_file()
    assert (host / ".measurement/legacy-v3.json").is_file()
    assert ready.status(host) == "review-needed"
    tip = git(host, "rev-parse", "HEAD")
    ready.run(host, "show", "--review-legacy", tip, "--disposition", "Reviewed legacy failure")
    assert ready.status(host) == "ready"

    # Mismatched/missing legacy report on VM must fail readiness import cleanly.
    run2, ws2 = start(host, e)
    key2 = ready.observe(ws2)
    (ws2 / ".measurement/legacy-v3.json").write_text(json.dumps({
        "spec_version": "3", "regressions": ["tests/test_old.py::test_old"],
        "run_problem": "", "skipped": 0, "changed_files": [], "known_failing_seen": []}))
    ready.finish(ws2, key2, legacy=".measurement/legacy-v3.json")
    (ws2 / ".measurement/legacy-v3.json").write_text('{"tampered": true}')
    r2 = vm_sync(e, "land", str(host), run2)
    assert r2.returncode == 0
    assert "invalid or unavailable candidate evidence" in r2.stderr


def test_vm_land_transfers_and_verifies_milestone_assessment(env, monkeypatch):
    import selftest_readiness as ready
    host, _vm, e = env
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    ready.prepare(host)
    run, ws = start(host, e)
    ready.finish(ws, ready.observe(ws))
    tip = git(ws, "rev-parse", "HEAD")
    r_m = subprocess.run(
        [sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(ws), "--feature", "v3"],
        capture_output=True, text=True,
    )
    assert r_m.returncode == 0, r_m.stderr
    assert (ws / ".measurement/assessment-v3.json").is_file()

    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    landed_assess = host / ".measurement/assessment-v3.json"
    assert landed_assess.is_file(), r.stderr
    data = json.loads(landed_assess.read_text())
    assert data["milestone_sha"] == tip
    assert data["feature"] == "v3"

    # Tampered milestone_sha on VM must be rejected and leave host untouched.
    run2, ws2 = start(host, e)
    ready.finish(ws2, ready.observe(ws2))
    r_m2 = subprocess.run(
        [sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(ws2), "--feature", "v3"],
        capture_output=True, text=True,
    )
    assert r_m2.returncode == 0, r_m2.stderr
    bad = json.loads((ws2 / ".measurement/assessment-v3.json").read_text())
    bad["milestone_sha"] = "0" * 40
    (ws2 / ".measurement/assessment-v3.json").write_text(json.dumps(bad))
    r2 = vm_sync(e, "land", str(host), run2)
    assert r2.returncode == 0
    assert "invalid or unavailable milestone assessment" in r2.stderr
    assert json.loads(landed_assess.read_text())["milestone_sha"] == tip


def test_vm_land_preserves_failed_candidate_history_for_host_recalculation(env, monkeypatch):
    import selftest_readiness as ready
    host, _vm, e = env
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    ready.prepare(host)
    run, ws = start(host, e)
    # Failed full-suite candidate followed by a passing full-suite candidate in the VM.
    ready.observe(ws, scope="full", outcome="failed", rc=1)
    ready.finish(ws, ready.observe(ws, scope="full", outcome="passed", rc=0))
    r_m = subprocess.run(
        [sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(ws), "--feature", "v3"],
        capture_output=True, text=True,
    )
    assert r_m.returncode == 0, r_m.stderr
    vm_assess = json.loads((ws / ".measurement/assessment-v3.json").read_text())
    assert vm_assess["full_suite_only_regressions"]["full_scope_runs_observed"] == 2
    assert vm_assess["full_suite_only_regressions"]["full_scope_failed_candidates"] == 1

    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (host / ".measurement/readiness-history.jsonl").is_file()
    transferred = json.loads((host / ".measurement/assessment-v3.json").read_text())

    r_recalc = subprocess.run(
        [sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(host), "--assessment", "--feature", "v3"],
        capture_output=True, text=True,
    )
    assert r_recalc.returncode == 0, r_recalc.stderr
    recalculated = json.loads(r_recalc.stdout)
    assert transferred["full_suite_only_regressions"] == recalculated["full_suite_only_regressions"]
    assert recalculated["full_suite_only_regressions"]["full_scope_runs_observed"] == 2
    assert recalculated["full_suite_only_regressions"]["full_scope_failed_candidates"] == 1
    assert recalculated["full_suite_only_regressions"]["count"] == 1


def test_vm_land_rejects_mismatched_assessment_feature_without_overwriting(env, monkeypatch):
    import selftest_readiness as ready
    host, _vm, e = env
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    ready.prepare(host)
    (host / ".measurement").mkdir(exist_ok=True)
    v1_path = host / ".measurement/assessment-v1.json"
    v1_original = {"milestone_sha": "1" * 40, "feature": "v1", "sentinel": "keep"}
    v1_path.write_text(json.dumps(v1_original))

    run, ws = start(host, e)
    ready.finish(ws, ready.observe(ws))
    tip = git(ws, "rev-parse", "HEAD")
    r_m = subprocess.run(
        [sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(ws), "--feature", "v3"],
        capture_output=True, text=True,
    )
    assert r_m.returncode == 0, r_m.stderr
    # Keep the valid v3 milestone_sha, but mislabel the feature as v1.
    mislabeled = json.loads((ws / ".measurement/assessment-v3.json").read_text())
    assert mislabeled["milestone_sha"] == tip
    mislabeled["feature"] = "v1"
    (ws / ".measurement/assessment-v3.json").write_text(json.dumps(mislabeled))

    r = vm_sync(e, "land", str(host), run)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "invalid or unavailable milestone assessment" in r.stderr
    assert json.loads(v1_path.read_text()) == v1_original
    assert not (host / ".measurement/assessment-v3.json").exists()

    # Direct --import-vm must also reject the mismatch without touching assessment-v1.json.
    r_imp = subprocess.run(
        [sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(host),
         "--import-vm", str(ws / ".measurement/assessment-v3.json"), tip],
        capture_output=True, text=True,
    )
    assert r_imp.returncode != 0
    assert "does not match milestone spec" in r_imp.stderr
    assert json.loads(v1_path.read_text()) == v1_original


def test_vm_land_handles_interrupted_run_and_earlier_spec_history(env, monkeypatch):
    import selftest_readiness as ready
    host, _vm, e = env
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    ready.prepare(host)

    # Scenario 1: interrupted full-suite run (non-0/1 verdict/runner) followed by a passing run.
    run1, ws1 = start(host, e)
    k_int = ready.run(ws1, "begin", "full")
    ready.run(ws1, "observe", k_int, "3", "130")
    ready.finish(ws1, ready.observe(ws1, scope="full", outcome="passed", rc=0))
    assert ready.status(ws1) == "ready"
    r1 = vm_sync(e, "land", str(host), run1)
    assert r1.returncode == 0, (r1.stdout, r1.stderr)
    assert ready.status(host) == "ready"
    hist1 = [json.loads(line) for line in (host / ".measurement/readiness-history.jsonl").read_text().splitlines() if line.strip()]
    assert any(h["verdict"] == 3 and h["runner"] == 130 and h["clean"] is False for h in hist1)
    assert any(h["verdict"] == 0 and h["runner"] == 0 and h["clean"] is True for h in hist1)

    # Scenario 2: failed run on v3 followed by corrective spec v4 and passing run.
    run2, ws2 = start(host, e)
    ready.observe(ws2, scope="full", outcome="failed", rc=1)
    (ws2 / "scripts/.approved/VERSION").write_text("4\n")
    ready.commit(ws2, "[refreeze v4] corrective spec")
    k_v4 = ready.observe(ws2, scope="full", outcome="passed", rc=0)
    with (ws2 / "tasks/CURRENT.md").open("a") as log:
        log.write("bookkeeping v4\n")
    ready.commit(ws2, "[success] spec v4 (plane aaaaaaaaaaaa)")
    ready.run(ws2, "finish", k_v4, "1", "0", "-")
    assert ready.status(ws2) == "ready"
    # Also simulate a truncated/corrupt line in VM history; it must not block current readiness.
    with (ws2 / ".measurement/readiness-history.jsonl").open("a") as fh:
        fh.write("{truncated\n")

    r2 = vm_sync(e, "land", str(host), run2)
    assert r2.returncode == 0, (r2.stdout, r2.stderr)
    assert ready.status(host) == "ready"
    hist2 = [json.loads(line) for line in (host / ".measurement/readiness-history.jsonl").read_text().splitlines() if line.strip()]
    assert any(h["spec"] == "3" and h["verdict"] == 1 for h in hist2)
    assert any(h["spec"] == "4" and h["verdict"] == 0 and h["clean"] is True for h in hist2)


# --- D-294: landing says whether the full run still counts -------------------
@pytest.mark.parametrize("says, expected", [
    ("ready — Ready for product review", "reuse it, do not run the full suite again"),
    ("full-run-needed — Run the full frozen suite", "full-run evidence: full-run-needed"),
    ("", "could not be read"),
])
def test_landing_reports_the_evidence_and_only_calls_a_ready_one_reusable(tmp_path, says, expected):
    tools, app, vm = tmp_path / "scripts", tmp_path / "app", tmp_path / "vm"
    shutil.copytree(SCRIPTS, tools, ignore=shutil.ignore_patterns("selftest", "__pycache__", ".approved"))
    (tools / "swbp").write_text(f"#!/bin/sh\necho '{says}'\n")
    app.mkdir()
    vm.mkdir()
    git(app, "init", "-qb", "main")
    (app / ".gitignore").write_text(".measurement/\n")
    (app / ".swbp").write_text("ref=x\n")
    git(app, "add", "-A")
    git(app, "commit", "-qm", "seed")
    (app / ".measurement").mkdir()
    (app / ".measurement/readiness.json").write_text("{}")
    env = {**os.environ, "SWBP_VM_FAKE_HOME": str(vm), "GIT_CONFIG_GLOBAL": os.devnull}

    def sync(*args: str) -> str:
        r = subprocess.run(["bash", str(tools / "vm-sync"), *args], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    run = sync("start", str(app)).splitlines()[-1]
    ws = vm / "swbp-runs/app" / run / "ws"
    (ws / "a.py").write_text("x = 1\n")
    git(ws, "add", "-A")
    git(ws, "commit", "-qm", "work")
    out = sync("land", str(app), run)
    assert expected in out
    assert ("reuse it" in out) == says.startswith("ready")


# --- D-298: CI is asked on the Mac, because the VM's copy has no remote ------

@pytest.fixture()
def ci(env, tmp_path):
    """A project with a GitHub remote; `ci("failure")` sets what CI last said."""
    host, _vm, e = env
    git(host, "remote", "add", "origin", "https://example.invalid/o/r.git")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    answer = tmp_path / "ci.json"
    (fake / "gh").write_text(f'#!/bin/sh\n[ "$1" != run ] || cat "{answer}"\n')
    (fake / "gh").chmod(0o755)
    e["PATH"] = f"{fake}:{e['PATH']}"
    e.pop("SWBP_SKIP_CI_CHECK", None)

    def says(conclusion: str) -> None:
        answer.write_text(json.dumps([{"workflowName": "CI", "conclusion": conclusion, "status": "completed",
                                       "headSha": git(host, "rev-parse", "HEAD")}]))
    return host, e, says


BUILD = ("sh", "-c", "echo built > built # orchestrate")


def test_a_run_does_not_start_on_a_red_ci(ci):
    host, e, says = ci
    says("failure")
    r = vm_sync(e, "start", str(host))
    assert r.returncode == 1 and "CI is RED on branch 'main'" in r.stderr, (r.stdout, r.stderr)
    assert not (Path(e["SWBP_VM_FAKE_HOME"]) / "swbp-runs").exists()
    assert vm_sync(e, "list", str(host)).stdout.startswith("no VM runs")
    says("success")
    start(host, e)


def test_a_build_does_not_start_once_ci_turned_red(ci):
    host, e, says = ci
    says("success")
    run, ws = start(host, e)
    says("failure")
    r = vm_sync(e, "exec", str(host), run, "--", *BUILD)
    assert r.returncode == 1 and "CI is RED" in r.stderr and not (ws / "built").exists(), (r.stdout, r.stderr)
    assert vm_sync(e, "exec", str(host), run, "--", "true").returncode == 0      # other work goes on
    says("success")
    assert vm_sync(e, "exec", str(host), run, "--", *BUILD).returncode == 0 and (ws / "built").exists()


def test_a_run_started_to_repair_a_red_ci_may_build(ci):
    host, e, says = ci
    says("failure")
    run, ws = start(host, {**e, "SWBP_SKIP_CI_CHECK": "1"})
    assert vm_sync(e, "exec", str(host), run, "--", *BUILD).returncode == 0 and (ws / "built").exists()


def test_vm_sync_exec_propagates_and_validates_run_budget(env, tmp_path):
    host, _vm, e = env
    run, _ws = start(host, e)

    # Intercept real limactl shell invocation (without SWBP_VM_FAKE_HOME) to prove
    # SWBP_RUN_BUDGET is explicitly prefixed inside the VM login shell command.
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    captured = tmp_path / "limactl-cmd.txt"
    (fake_bin / "limactl").write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" > \"{captured}\"\nexit 0\n"
    )
    (fake_bin / "limactl").chmod(0o755)
    lima_env = {k: v for k, v in e.items() if k not in ("SWBP_VM_FAKE_HOME", "SWBP_RUN_BUDGET")}
    lima_env["PATH"] = f"{fake_bin}:{lima_env['PATH']}"

    r1 = vm_sync({**lima_env, "SWBP_RUN_BUDGET": "3600"}, "exec", str(host), run, "--", "echo", "hi")
    assert r1.returncode == 0, r1.stderr
    assert "SWBP_RUN_BUDGET=3600 " in captured.read_text()

    r0 = vm_sync({**lima_env, "SWBP_RUN_BUDGET": "0"}, "exec", str(host), run, "--", "echo", "hi")
    assert r0.returncode == 0, r0.stderr
    assert "SWBP_RUN_BUDGET=0 " in captured.read_text()

    r_default = vm_sync(lima_env, "exec", str(host), run, "--", "echo", "hi")
    assert r_default.returncode == 0, r_default.stderr
    assert "SWBP_RUN_BUDGET=" not in captured.read_text()

    for bad in ("-1", "abc", "12.5"):
        r_bad = vm_sync({**lima_env, "SWBP_RUN_BUDGET": bad}, "exec", str(host), run, "--", "echo", "hi")
        assert r_bad.returncode == 1
        assert "SWBP_RUN_BUDGET" in r_bad.stderr


def test_vm_sync_exec_interrupted_137_preserves_and_sanitizes_raw_events_and_artifacts(env):
    """Interrupted VM orchestrate (exit 137) must pull & consolidate loop-raw.jsonl
    into host loop-events.jsonl and sanitize pulled artifacts without retaining raw copies."""
    host, _vm, e = env
    _ignore_telemetry(host)
    run, ws = start(host, e)

    secret = "DUMMY_VM_SECRET_9911223344"
    meas = ws / ".measurement"
    art = meas / "artifacts" / "r1"
    art.mkdir(parents=True, exist_ok=True)

    e1 = {
        "schema": "loop-event.v1",
        "event_id": "e1",
        "dedupe_key": "v1:r1:exec:1:run:started",
        "parent_event_id": "",
        "ts": "2027-01-01T12:00:00Z",
        "event_type": "run_started",
        "source_kind": "real",
        "context": {"spec_version": 1, "run_id": "r1", "exec_id": "r1-e1", "exec_seq": 1},
        "actor": {"role": "pipeline", "stage": "start"},
        "metrics": {},
        "observed": {"execution_status": "started"},
        "diagnosis": None,
        "recovery": {"recovery_layer": "none", "attempted": False, "verified_recovered": False},
        "artifacts": {},
    }
    e2_raw = {
        "event_id": "e2",
        "dedupe_key": "v1:r1:T1:a1:finished",
        "parent_event_id": "e1",
        "ts": "2027-01-01T12:00:05Z",
        "event_type": "coder_attempt_finished",
        "source_kind": "real",
        "context": {"spec_version": 1, "run_id": "r1", "exec_id": "r1-e1", "exec_seq": 1, "task_id": "T1"},
        "actor": {"role": "coder", "stage": "coder_routine"},
        "observed": {
            "execution_status": "failed",
            "failure_evidence": f"AssertionError: bad sum (API_KEY={secret})",
        },
        "artifacts": {"rejected_diff_ref": ".measurement/artifacts/r1/rejected-T1-a1.diff"},
    }
    (meas / "loop-events.jsonl").write_text(json.dumps(e1) + "\n", encoding="utf-8")
    (meas / "loop-raw.jsonl").write_text(json.dumps(e2_raw) + "\n", encoding="utf-8")
    (art / "rejected-T1-a1.diff").write_text(
        f"--- a/src/calc.py\n+++ b/src/calc.py\n+API_KEY={secret}\n+return a - b\n",
        encoding="utf-8",
    )

    # Simulate an interrupted orchestrate execution (SIGKILL -> exit 137).
    r = vm_sync(e, "exec", str(host), run, "--", "sh", "-c", "exit 137 # orchestrate")
    assert r.returncode == 137

    host_meas = host / ".measurement"
    assert (host_meas / "loop-events.jsonl").is_file()
    assert not (host_meas / "loop-raw.jsonl").exists()
    host_events = [
        json.loads(line)
        for line in (host_meas / "loop-events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [ev["event_id"] for ev in host_events] == ["e1", "e2"]
    assert "AssertionError: bad sum" in host_events[1]["observed"]["failure_evidence"]
    expected_ref = ".measurement/artifacts/r1/rejected-T1-a1.diff"
    assert host_events[1]["artifacts"].get("rejected_diff_ref") == expected_ref

    host_diff = host / host_events[1]["artifacts"]["rejected_diff_ref"]
    assert host_diff.is_file()
    diff_text = host_diff.read_text(encoding="utf-8")
    assert "+return a - b" in diff_text

    # Planted dummy secret must be absent from every pulled file on host.
    for p in host_meas.rglob("*"):
        if p.is_file():
            assert secret not in p.read_text(encoding="utf-8"), f"secret leaked in {p}"

    # Repeated synchronization (discard pulls telemetry again) must not duplicate or lose events
    # or drop the artifact association.
    r_disc = vm_sync(e, "discard", str(host), run)
    assert r_disc.returncode == 0, (r_disc.stdout, r_disc.stderr)
    host_events_after = [
        json.loads(line)
        for line in (host_meas / "loop-events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [ev["event_id"] for ev in host_events_after] == ["e1", "e2"]
    assert host_events_after[1]["artifacts"].get("rejected_diff_ref") == expected_ref
    assert not (host_meas / "loop-raw.jsonl").exists()


def test_vm_sync_never_promotes_unsanitized_artifact_and_preserves_healthy_sibling(env):
    """When sanitization fails on one pulled artifact, vm-sync must warn visibly,
    never promote the unsanitized artifact to the host, preserve healthy sanitized siblings
    and their event refs, and never alter the orchestrate/vm-sync exit status."""
    host, _vm, e = env
    _ignore_telemetry(host)
    run, ws = start(host, e)

    bad_secret = "DUMMY_UNSANITIZED_LEAK_778899"
    good_secret = "DUMMY_SIBLING_CLEAN_334455"
    meas = ws / ".measurement"
    art = meas / "artifacts" / "r2"
    art.mkdir(parents=True, exist_ok=True)
    # Binary NUL byte forces _sanitize_artifact_file_in_place to fail closed.
    (art / "bad-binary.diff").write_bytes(f"\x00+API_KEY={bad_secret}\n".encode("utf-8"))
    (art / "good-sibling.diff").write_text(f"+API_KEY={good_secret}\n+return a + b\n", encoding="utf-8")
    (meas / "loop-raw.jsonl").write_text(
        json.dumps(
            {
                "event_id": "e-mix",
                "dedupe_key": "v1:r2:T1:a1:finished",
                "ts": "2027-01-01T12:00:05Z",
                "event_type": "coder_attempt_finished",
                "context": {"spec_version": 1, "run_id": "r2", "task_id": "T1"},
                "actor": {"role": "coder", "stage": "coder_routine"},
                "observed": {"execution_status": "failed"},
                "artifacts": {
                    "bad_ref": ".measurement/artifacts/r2/bad-binary.diff",
                    "good_ref": ".measurement/artifacts/r2/good-sibling.diff",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    r = vm_sync(e, "exec", str(host), run, "--", "sh", "-c", "exit 0 # orchestrate")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "WARNING [evidence-gap]" in r.stderr
    assert "artifact sanitization failed" in r.stderr

    host_art = host / ".measurement" / "artifacts" / "r2"
    assert not (host_art / "bad-binary.diff").exists()
    assert (host_art / "good-sibling.diff").is_file()
    good_text = (host_art / "good-sibling.diff").read_text(encoding="utf-8")
    assert "+return a + b" in good_text
    assert good_secret not in good_text
    host_events = [
        json.loads(line)
        for line in (host / ".measurement" / "loop-events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(host_events) == 1
    assert "bad_ref" not in host_events[0]["artifacts"]
    assert host_events[0]["artifacts"].get("good_ref") == ".measurement/artifacts/r2/good-sibling.diff"
    for p in (host / ".measurement").rglob("*"):
        if p.is_file():
            content = p.read_bytes()
            assert bad_secret.encode("utf-8") not in content
            assert good_secret.encode("utf-8") not in content


