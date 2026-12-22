"""Selftests for Phase 3 recovery and external staging (#12, #27, #28)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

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


def test_refreeze_external_staging_rejects_symlink(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    (repo / ".gitignore").write_text("scripts/.approved/incoming/\n")
    ext = tmp_path / "ext-staging"
    ext.mkdir()
    target = tmp_path / "secret.txt"
    target.write_text("secret")
    (ext / "PRD.md").symlink_to(target)

    proc = subprocess.run(
        ["bash", str(SCRIPTS / "refreeze.sh"), str(ext)],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "symlink" in proc.stderr.lower()
