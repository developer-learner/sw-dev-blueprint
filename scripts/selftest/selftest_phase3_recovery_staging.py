"""Selftests for Phase 3 recovery and external staging (#12, #27, #28)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from selftest_gates import freezable_repo  # noqa: F401  (a fixture)

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


vm_recover = _load("vm_recover", SCRIPTS / "vm_recover.py")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _init_host_and_ws(tmp_path: Path) -> tuple[Path, Path]:
    host = tmp_path / "host"
    host.mkdir()
    _git(host, "init", "-b", "main")
    _git(host, "config", "user.name", "Test")
    _git(host, "config", "user.email", "test@example.com")
    (host / "app.py").write_text("x = 1\n")
    (host / ".swbp").write_text("abc123\ntrack=main\n")
    (host / "scripts" / ".approved").mkdir(parents=True)
    (host / "scripts" / ".approved" / "VERSION").write_text("3\n")
    _git(host, "add", ".")
    _git(host, "commit", "-m", "initial")

    ws = tmp_path / "nonstandard-ws"
    subprocess.run(["git", "clone", str(host), str(ws)], check=True, capture_output=True)
    _git(ws, "config", "user.name", "Test")
    _git(ws, "config", "user.email", "test@example.com")
    (ws / "app.py").write_text("x = 2\n")
    _git(ws, "add", "app.py")
    _git(ws, "commit", "-m", "workspace change")
    return host, ws


def _write_readiness(path: Path, tested_sha: str, clean: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "version": 1,
        "tested": tested_sha,
        "scope": "full",
        "verdict": 0 if clean else 1,
        "clean": clean,
    }
    checksum = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
    path.write_text(json.dumps({"record": rec, "checksum": checksum}))


def test_vm_recover_dry_run_requires_fresh_verification_without_readiness(tmp_path: Path):
    host, ws = _init_host_and_ws(tmp_path)
    report = vm_recover.inspect_recovery(host, ws)
    assert report["ok"] is True
    assert report["verification_status"] == "fresh_verification_required"
    assert report["changes"]["commit_count"] == 1
    assert report["changes"]["touched_paths"] == ["app.py"]
    # Dry-run leaves host untouched
    assert (host / "app.py").read_text() == "x = 1\n"


def test_vm_recover_apply_lands_commits_and_verified_readiness(tmp_path: Path):
    host, ws = _init_host_and_ws(tmp_path)
    ws_sha = _git(ws, "rev-parse", "HEAD")
    _write_readiness(ws / ".measurement" / "readiness.json", ws_sha, clean=True)

    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "vm_recover.py"), "--host", str(host), "--workspace", str(ws), "--apply"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["verification_status"] == "verified"
    assert data["apply"]["applied"] is True
    assert data["apply"]["readiness_imported"] is True
    assert (host / "app.py").read_text() == "x = 2\n"
    assert (host / ".measurement" / "readiness.json").is_file()
    # Backup ref exists
    assert _git(host, "rev-parse", data["apply"]["backup_ref"])
    # Workspace preserved
    assert ws.is_dir()


def test_vm_recover_rejects_blueprint_pin_mismatch(tmp_path: Path):
    host, ws = _init_host_and_ws(tmp_path)
    (ws / ".swbp").write_text("differentpin\ntrack=main\n")
    _git(ws, "add", ".swbp")
    _git(ws, "commit", "-m", "pin mismatch")

    report = vm_recover.inspect_recovery(host, ws)
    assert report["ok"] is False
    assert any("pin mismatch" in e for e in report["errors"])


def test_vm_recover_refuses_an_untracked_file_in_a_new_folder(tmp_path: Path):
    """Git lists such a folder, not the file, so the collision was missed and --apply crashed."""
    host, ws = _init_host_and_ws(tmp_path)
    for repo, text in ((ws, "theirs"), (host, "mine")):
        (repo / "new").mkdir()
        (repo / "new/a.py").write_text(text)
    _git(ws, "add", ".")
    _git(ws, "commit", "-m", "new folder")
    report = vm_recover.inspect_recovery(host, ws)
    assert report["ok"] is False and report["dirty_conflicts"] == ["new/a.py"]
    assert (host / "new/a.py").read_text() == "mine"


def test_vm_recover_names_uncommitted_work_that_stays_behind(tmp_path: Path):
    host, ws = _init_host_and_ws(tmp_path)
    assert vm_recover.inspect_recovery(host, ws)["workspace_uncommitted"] == []
    (ws / "app.py").write_text("x = 3\n")
    (ws / "draft").mkdir()
    (ws / "draft/b.py").write_text("")
    assert vm_recover.inspect_recovery(host, ws)["workspace_uncommitted"] == ["app.py", "draft/b.py"]


# --- Staging outside the repository (#28) -----------------------------------

@pytest.fixture
def outside(freezable_repo, tmp_path_factory):  # noqa: F811
    """The fixture's sound staging, moved outside the repository."""
    away = tmp_path_factory.mktemp("elsewhere") / "staging"
    shutil.move(freezable_repo / "scripts/.approved/incoming", away)
    return freezable_repo, away


def _refreeze(repo: Path, *args: object, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "scripts/refreeze.sh", *map(str, args)], cwd=repo,
                          capture_output=True, text=True, env={**os.environ, **env})


def _left_behind(repo: Path) -> list[Path]:
    return list((repo / "scripts/.approved").glob("incoming/_ext-*"))


def test_external_staging_freezes_and_keeps_the_original(outside):
    repo, away = outside
    before = sorted(p.relative_to(away) for p in away.rglob("*"))
    r = _refreeze(repo, away)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (repo / "scripts/.approved/VERSION").read_text() == "2\n"
    assert (repo / "tests/test_delta.py").is_file()
    assert sorted(p.relative_to(away) for p in away.rglob("*")) == before
    assert not _left_behind(repo) and "_ext-" not in _git(repo, "show", "--stat", "HEAD")


def test_external_staging_rejects_a_symlink(outside, tmp_path_factory):
    repo, away = outside
    secret = tmp_path_factory.mktemp("s") / "secret.txt"
    secret.write_text("secret")
    (away / "PRD.md").symlink_to(secret)
    r = _refreeze(repo, away)
    assert r.returncode != 0 and "refusing symlink in external staging" in r.stderr
    assert (repo / "scripts/.approved/VERSION").read_text() == "1\n"
    assert not _left_behind(repo)


def test_a_rejected_external_staging_does_not_spoil_the_next_one(outside):
    """The imported copy used to stay in incoming/ and get the next staging refused."""
    repo, away = outside
    (away / "notes.txt").write_text("not a spec file")
    r = _refreeze(repo, away)
    assert r.returncode != 0 and "notes.txt" in r.stderr
    assert not _left_behind(repo)
    (away / "notes.txt").unlink()
    shutil.copytree(away, repo / "scripts/.approved/incoming", dirs_exist_ok=True)
    r = _refreeze(repo)
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_failure_after_the_apply_also_removes_the_copy(outside):
    repo, away = outside
    hook = repo / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    r = _refreeze(repo, away)
    assert r.returncode != 0 and "rolling back" in r.stderr
    assert (repo / "scripts/.approved/VERSION").read_text() == "1\n"
    assert not _left_behind(repo)


def test_an_external_preview_changes_nothing_and_names_the_real_path(outside):
    repo, away = outside
    r = _refreeze(repo, "--diff", away)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"scripts/refreeze.sh {away}" in r.stdout
    assert not _left_behind(repo)


def test_a_wrong_refreeze_kind_is_refused_before_anything_changes(freezable_repo):  # noqa: F811
    r = _refreeze(freezable_repo, SWBP_REFREEZE_KIND="fixes")
    assert r.returncode != 0 and "invalid SWBP_REFREEZE_KIND" in r.stderr
    assert "rolling back" not in r.stderr


def test_a_refreeze_kind_is_recorded_on_the_freeze(freezable_repo):  # noqa: F811
    r = _refreeze(freezable_repo, SWBP_REFREEZE_KIND="correction")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git(freezable_repo, "log", "-1", "--format=%(trailers:key=Swbp-Refreeze-Kind,valueonly)") == "correction"
