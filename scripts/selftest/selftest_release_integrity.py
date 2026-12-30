#!/usr/bin/env python3
"""Regression, mutation, and Release-188 replay tests for release integrity and automated versioning.

Proves all 12 required scenarios plus an isolated-fixture replay of Everything Release 188:
1. Unauthorized direct source edit -> Block
2. Missing or stale readiness seal -> Block
3. Verification performed on previous commit -> Block
4. GitHub push rejected -> Deployment blocked
5. Remote commit differs -> Deployment blocked
6. Modified deployment assets -> Block
7. Versioning operation changes unrelated code -> Block
8. Conflicting release numbers -> Block
9. Fabricated CEO approval -> Block
10. Failed deployment followed by retry -> Safe recovery
11. Legitimate automated version bump -> Pass without LLM calls
12. Valid end-to-end release -> Pass
13. Release 188 isolated-fixture replay -> Demonstrates exact stop points & clean new path
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

import adherence_audit  # noqa: E402
import readiness  # noqa: E402
import release_deploy  # noqa: E402
import release_eligibility  # noqa: E402
import release_version  # noqa: E402
import role_exceptions  # noqa: E402


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    merged = dict(os.environ)
    merged.setdefault("GIT_AUTHOR_NAME", "Test User")
    merged.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    merged.setdefault("GIT_COMMITTER_NAME", "Test User")
    merged.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    if env:
        merged.update(env)
    return subprocess.run(["git", *args], cwd=cwd, env=merged, capture_output=True, text=True, check=check)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_frozen_manifest(root: Path, spec_num: int, *, host_checks: list[str] | None = None) -> None:
    approved = root / "scripts/.approved"
    approved.mkdir(parents=True, exist_ok=True)
    (approved / "VERSION").write_text(f"{spec_num}\n", encoding="utf-8")
    (approved / "PRD.md").write_text(f"# PRD v{spec_num}\n", encoding="utf-8")
    (approved / "ERD-DELTA.md").write_text(
        f"# ERD Delta v{spec_num}\n\n## Changed acceptance criteria\n\nNone.\n",
        encoding="utf-8",
    )
    (approved / "contracts.json").write_text(
        json.dumps({"host_checks": host_checks or [], "critical_mutations": []}, indent=2) + "\n",
        encoding="utf-8",
    )
    (approved / "test-nodeids").write_text("tests/test_app.py::test_ok\n", encoding="utf-8")
    pinned = [
        "scripts/.approved/VERSION",
        "scripts/.approved/PRD.md",
        "scripts/.approved/ERD-DELTA.md",
        "scripts/.approved/contracts.json",
        "scripts/.approved/test-nodeids",
    ]
    if (root / ".swbp-release.json").is_file():
        pinned.append(".swbp-release.json")
    entries = []
    for rel in sorted(
        pinned + [p.relative_to(root).as_posix() for p in sorted((root / "tests").rglob("*.py"))]
    ):
        entries.append(f"{_sha256_file(root / rel)}  {rel}")
    (approved / "frozen-manifest").write_text("\n".join(entries) + "\n", encoding="utf-8")


def _make_release_config(
    *,
    require_ceo: bool = True,
    deploy_cmd: list[str] | None = None,
    verify_base_url: str = "",
    verify_paths: list[str] | None = None,
    required_host_checks: list[str] | None = None,
) -> dict:
    return {
        "version": 1,
        "scheme": "integer",
        "state_file": ".measurement/release-state.json",
        "require_ceo_approval": require_ceo,
        "required_host_checks": required_host_checks or [],
        "targets": [
            {
                "file": "src/static/sw.js",
                "pattern": r"^// release (?P<ver>\d+)$",
                "template": "// release {ver}",
                "line": 1,
            },
            {
                "file": "src/static/app.js",
                "pattern": r'^const RELEASE = "(?P<ver>\d+)";$',
                "template": 'const RELEASE = "{ver}";',
                "line": 1,
            },
        ],
        "deploy": {
            "asset_map": {
                "sw.js": "src/static/sw.js",
                "app.js": "src/static/app.js",
            },
            "command": deploy_cmd or [sys.executable, "-c", "import sys; sys.exit(0)"],
            "verify_base_url": verify_base_url,
            "verify_paths": verify_paths or [],
        },
    }


def _seal_readiness(
    root: Path,
    plane_sha: str,
    *,
    spec_num: int | None = None,
    host_checks: dict | None = None,
    commit_success: bool = True,
) -> str:
    """Create a genuine checksummed `.measurement/readiness.json` bound to HEAD (and its [success] commit)."""
    spec = spec_num if spec_num is not None else role_exceptions.frozen(root)
    if commit_success:
        tested = _git(root, "rev-parse", "HEAD").stdout.strip()
        comp_path = root / ".pipeline-completions.json"
        comp = json.loads(comp_path.read_text(encoding="utf-8")) if comp_path.is_file() else {"specs": {}}
        comp["specs"][str(spec)] = {"files": ["src/static/app.js", "src/static/sw.js"], "tests_run": 10}
        comp_path.write_text(json.dumps(comp, indent=2) + "\n", encoding="utf-8")
        _git(root, "add", ".pipeline-completions.json")
        _git(
            root,
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            f"[success] spec v{spec} (plane {plane_sha[:12]})",
            "-m",
            "Swbp-Role: pipeline",
        )
        finalized = _git(root, "rev-parse", "HEAD").stdout.strip()
    else:
        finalized = _git(root, "rev-parse", "HEAD").stdout.strip()
        tested = _git(root, "rev-parse", "HEAD^").stdout.strip()

    old_cwd = Path.cwd()
    old_plane = os.environ.get("SWBP_PLANE_SHA")
    try:
        os.chdir(root)
        os.environ["SWBP_PLANE_SHA"] = plane_sha
        ident = readiness.identity()
        data = {
            "version": 1,
            "key": "testkey",
            "scope": "full",
            "phase": "final",
            "at": time.time_ns(),
            "tested": tested,
            "finalized": finalized,
            "identity": ident,
            "verdict": 0,
            "runner": 0,
            "clean": True,
            "expected": 10,
            "executed": 10,
            "missing": 0,
            "unexpected": 0,
            "failed": 0,
            "skipped": 0,
            "attempts": 1,
            "flake": False,
            "legacy": "absent",
            "mutations": [],
            "host": host_checks or {},
            "environment": "Darwin",
        }
        readiness.save(data)
    finally:
        os.chdir(old_cwd)
        if old_plane is None:
            os.environ.pop("SWBP_PLANE_SHA", None)
        else:
            os.environ["SWBP_PLANE_SHA"] = old_plane
    return finalized


def _build_app_fixture(
    tmp_path: Path,
    *,
    initial_release: int = 187,
    spec_num: int = 237,
    require_ceo: bool = True,
    deploy_cmd: list[str] | None = None,
    verify_base_url: str = "",
    verify_paths: list[str] | None = None,
    required_host_checks: list[str] | None = None,
) -> tuple[Path, Path, str]:
    """Create an isolated builder-targeted app repo + bare origin remote."""
    origin = tmp_path / "origin.git"
    app = tmp_path / "app"
    _git(tmp_path, "init", "--bare", "-q", "-b", "main", str(origin))
    _git(tmp_path, "init", "-q", "-b", "main", str(app))
    _git(app, "config", "user.name", "Test User")
    _git(app, "config", "user.email", "test@example.com")
    _git(app, "remote", "add", "origin", str(origin))

    plane_sha = _git(REPO, "rev-parse", "HEAD").stdout.strip()
    (app / ".swbp").write_text(f"ref={plane_sha}\n", encoding="utf-8")
    (app / ".gitignore").write_text(".measurement/\n.pipeline-state/\n", encoding="utf-8")
    (app / "src/static").mkdir(parents=True)
    (app / "src/static/sw.js").write_text(
        f"// release {initial_release}\nconst CACHE = 'everything';\n",
        encoding="utf-8",
    )
    (app / "src/static/app.js").write_text(
        f'const RELEASE = "{initial_release}";\nexport function run() {{ return RELEASE; }}\n',
        encoding="utf-8",
    )
    (app / "tests").mkdir(parents=True)
    (app / "tests/test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (app / ".swbp-release.json").write_text(
        json.dumps(
            _make_release_config(
                require_ceo=require_ceo,
                deploy_cmd=deploy_cmd,
                verify_base_url=verify_base_url,
                verify_paths=verify_paths,
                required_host_checks=required_host_checks,
            ),
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (app / ".pipeline-completions.json").write_text(
        json.dumps({"specs": {str(spec_num): {"files": ["src/static/app.js", "src/static/sw.js"]}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    _write_frozen_manifest(app, spec_num, host_checks=required_host_checks)

    _git(app, "add", ".swbp", ".gitignore", "tests", "scripts/.approved", ".swbp-release.json", ".pipeline-completions.json")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        f"[refreeze v{spec_num}] initial frozen spec",
        "-m",
        "Swbp-Role: tpm\nSwbp-Model: test-tpm",
    )
    _git(app, "add", "src/static/sw.js", "src/static/app.js")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        "[task T1] initial app sources",
        "-m",
        "Swbp-Role: coder\nSwbp-Model: test-coder",
    )
    _git(
        app,
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        f"[success] spec v{spec_num} (plane {plane_sha[:12]})",
        "-m",
        "Swbp-Role: pipeline",
    )
    _git(app, "push", "-q", "-u", "origin", "main")
    return app, origin, plane_sha


def _push_with_gate(app: Path, plane_sha: str) -> subprocess.CompletedProcess[str]:
    """Run git push through the real `.githooks/pre-push` hook."""
    env = dict(os.environ, SWBP_PLANE_SHA=plane_sha)
    return subprocess.run(
        ["git", "-c", f"core.hooksPath={REPO / '.githooks'}", "push", "origin", "main"],
        cwd=app,
        env=env,
        capture_output=True,
        text=True,
    )


# ---------------------------------------------------------------------------
# 1. Unauthorized direct source edit -> Block
# ---------------------------------------------------------------------------
def test_unauthorized_direct_source_edit_blocks(tmp_path: Path):
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    base = _git(app, "rev-parse", "HEAD").stdout.strip()
    (app / "src/static/app.js").write_text(
        'const RELEASE = "188";\nexport function run() { return "hacked"; }\n',
        encoding="utf-8",
    )
    _git(app, "add", "src/static/app.js")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        "release: bump RELEASE 187 -> 188 (CEO-approved)",
        "-m",
        "Swbp-Role: human",
    )
    head = _seal_readiness(app, plane_sha, spec_num=237)
    verdict = release_eligibility.evaluate(app, commit=head, rev_spec=f"{base}..{head}")
    assert not verdict["eligible"]
    assert not verdict["checks"]["role_integrity"]["ok"]


# ---------------------------------------------------------------------------
# 2. Missing or stale readiness seal -> Block
# ---------------------------------------------------------------------------
def test_missing_and_stale_readiness_seal_blocks(tmp_path: Path):
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    head = _git(app, "rev-parse", "HEAD").stdout.strip()

    # Missing readiness seal
    v1 = release_eligibility.evaluate(app, commit=head)
    assert not v1["eligible"]
    assert not v1["checks"]["readiness"]["ok"]

    # Seal on current commit, then bump version without re-sealing -> stale seal
    _seal_readiness(app, plane_sha, commit_success=False)
    res = release_version.bump(app)
    v2 = release_eligibility.evaluate(app, commit=res["commit"], rev_spec=f"{head}..{res['commit']}")
    assert not v2["eligible"]
    assert not v2["checks"]["readiness"]["ok"]


# ---------------------------------------------------------------------------
# 3. Verification performed on previous commit -> Block
# ---------------------------------------------------------------------------
def test_verification_on_previous_commit_blocks(tmp_path: Path):
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    prev = _seal_readiness(app, plane_sha, commit_success=False)
    res = release_version.bump(app)
    new_head = res["commit"]
    assert new_head != prev

    verdict = release_eligibility.evaluate(app, commit=new_head, rev_spec=f"{prev}..{new_head}")
    assert not verdict["eligible"]
    assert not verdict["checks"]["readiness"]["ok"]


# ---------------------------------------------------------------------------
# 4. GitHub push rejected -> Deployment blocked
# ---------------------------------------------------------------------------
def test_github_push_rejected_blocks_deployment(tmp_path: Path):
    deploy_marker = tmp_path / "deployed.txt"
    deploy_cmd = [sys.executable, "-c", f"open({str(deploy_marker)!r}, 'w').write('deployed')"]
    app, origin, plane_sha = _build_app_fixture(
        tmp_path,
        require_ceo=False,
        deploy_cmd=deploy_cmd,
        verify_base_url=tmp_path.as_uri(),
        verify_paths=["sw.js", "app.js"],
    )

    # Install a pre-receive hook on origin that rejects pushes
    hook = origin / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho 'remote rejected push' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)

    release_version.bump(app)
    head = _seal_readiness(app, plane_sha, spec_num=237)

    push_res = _push_with_gate(app, plane_sha)
    assert push_res.returncode != 0

    # Because push failed, origin/main is still behind -> deployment MUST block
    with pytest.raises(release_deploy.DeployError, match="origin/main"):
        release_deploy.deploy(app, commit=head)
    assert not deploy_marker.exists()


# ---------------------------------------------------------------------------
# 5. Remote commit differs -> Deployment blocked
# ---------------------------------------------------------------------------
def test_remote_commit_differs_blocks_deployment(tmp_path: Path):
    deploy_marker = tmp_path / "deployed.txt"
    deploy_cmd = [sys.executable, "-c", f"open({str(deploy_marker)!r}, 'w').write('deployed')"]
    app, _, plane_sha = _build_app_fixture(
        tmp_path,
        require_ceo=False,
        deploy_cmd=deploy_cmd,
        verify_base_url=tmp_path.as_uri(),
        verify_paths=["sw.js", "app.js"],
    )

    release_version.bump(app)
    head = _seal_readiness(app, plane_sha, spec_num=237)

    # Do not push -> origin/main differs from candidate HEAD
    with pytest.raises(release_deploy.DeployError, match="origin/main"):
        release_deploy.deploy(app, commit=head)
    assert not deploy_marker.exists()


# ---------------------------------------------------------------------------
# 6. Modified deployment assets -> Block
# ---------------------------------------------------------------------------
def test_modified_deployment_assets_blocks(tmp_path: Path):
    deploy_marker = tmp_path / "deployed.txt"
    deploy_cmd = [sys.executable, "-c", f"open({str(deploy_marker)!r}, 'w').write('deployed')"]
    app, _, plane_sha = _build_app_fixture(
        tmp_path,
        require_ceo=False,
        deploy_cmd=deploy_cmd,
        verify_base_url=tmp_path.as_uri(),
        verify_paths=["sw.js", "app.js"],
    )
    head = _seal_readiness(app, plane_sha, commit_success=False)

    stage_dir = tmp_path / "tampered_stage"
    stage_dir.mkdir()
    (stage_dir / "sw.js").write_text("// release 187\nconst CACHE = 'TAMPERED';\n", encoding="utf-8")
    (stage_dir / "app.js").write_text((app / "src/static/app.js").read_text(encoding="utf-8"), encoding="utf-8")

    verdict = release_eligibility.evaluate(app, commit=head, deploy_dir=stage_dir)
    assert not verdict["eligible"]
    assert not verdict["checks"]["deploy_assets"]["ok"]
    assert "modified deployment asset" in verdict["checks"]["deploy_assets"]["detail"]

    with pytest.raises(release_deploy.DeployError, match="modified deployment asset"):
        release_deploy.deploy(app, commit=head, pre_staged_dir=stage_dir)
    assert not deploy_marker.exists()


# ---------------------------------------------------------------------------
# 7. Versioning operation changes unrelated code -> Block
# ---------------------------------------------------------------------------
def test_versioning_operation_changing_unrelated_code_blocks(tmp_path: Path):
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    base = _git(app, "rev-parse", "HEAD").stdout.strip()

    # Forge a commit claiming Swbp-Operation: automated-versioning while sneaking in unrelated code
    (app / "src/static/sw.js").write_text("// release 188\nconst CACHE = 'everything';\n", encoding="utf-8")
    (app / "src/static/app.js").write_text(
        'const RELEASE = "188";\nexport function run() { return "SNEAKY_EDIT"; }\n',
        encoding="utf-8",
    )
    _git(app, "add", "src/static/sw.js", "src/static/app.js")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        "[release-version] bump 187 -> 188",
        "-m",
        "Swbp-Role: pipeline\nSwbp-Operation: automated-versioning\nSwbp-Release-From: 187\nSwbp-Release-To: 188",
    )
    forged_sha = _git(app, "rev-parse", "HEAD").stdout.strip()

    ok, reason = release_version.verify_commit(app, forged_sha)
    assert not ok
    assert "impersonated author email" in reason or "outside configured release field" in reason

    head = _seal_readiness(app, plane_sha, spec_num=237)
    verdict = release_eligibility.evaluate(app, commit=head, rev_spec=f"{base}..{head}")
    assert not verdict["eligible"]
    assert not verdict["checks"]["role_integrity"]["ok"]


# ---------------------------------------------------------------------------
# 8. Conflicting release numbers -> Block
# ---------------------------------------------------------------------------
def test_conflicting_release_numbers_blocks(tmp_path: Path):
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    (app / "src/static/app.js").write_text(
        'const RELEASE = "188";\nexport function run() { return RELEASE; }\n',
        encoding="utf-8",
    )
    _git(app, "add", "src/static/app.js")
    _git(app, "commit", "-q", "-m", "[task T1] mismatch", "-m", "Swbp-Role: coder")
    head = _seal_readiness(app, plane_sha, spec_num=237)

    with pytest.raises(release_version.VersionError, match="conflicting"):
        release_version.bump(app)

    verdict = release_eligibility.evaluate(app, commit=head)
    assert not verdict["eligible"]
    assert not verdict["checks"]["version_consistency"]["ok"]


# ---------------------------------------------------------------------------
# 9. Fabricated CEO approval & unavailable verification -> Block (fail closed)
# ---------------------------------------------------------------------------
def test_fabricated_ceo_approval_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=True)
    release_version.bump(app)
    head = _seal_readiness(app, plane_sha, spec_num=237)

    # Case A: Trusted approval verification unavailable (no key) -> fail closed even with checksummed JSON
    monkeypatch.delenv("SWBP_CEO_APPROVAL_KEY", raising=False)
    monkeypatch.delenv("SWBP_CEO_APPROVAL_KEY_FILE", raising=False)
    unsigned_rec = {"version": 1, "commit": head, "approved_by": "Yusuf", "words": "Ship 188", "release_version": "188"}
    unsigned_path = app / release_eligibility.APPROVAL_FILE
    unsigned_path.parent.mkdir(parents=True, exist_ok=True)
    unsigned_path.write_text(
        json.dumps({"checksum": release_eligibility._digest(unsigned_rec), "record": unsigned_rec}),
        encoding="utf-8",
    )
    v_nokey = release_eligibility.evaluate(app, commit=head)
    assert not v_nokey["eligible"]
    assert "unavailable" in v_nokey["checks"]["ceo_approval"]["detail"]
    with pytest.raises(ValueError, match="SWBP_CEO_APPROVAL_KEY"):
        release_eligibility.write_ceo_approval(app, head, "Yusuf", "Ship 188", release_ver="188")

    # Activate trusted key; unsigned file must still be rejected
    monkeypatch.setenv("SWBP_CEO_APPROVAL_KEY", "real-secret-key")
    v_unsigned = release_eligibility.evaluate(app, commit=head)
    assert not v_unsigned["eligible"]
    assert "missing HMAC" in v_unsigned["checks"]["ceo_approval"]["detail"]

    # Case B: Missing approval file
    unsigned_path.unlink()
    v_missing = release_eligibility.evaluate(app, commit=head)
    assert not v_missing["eligible"]
    assert not v_missing["checks"]["ceo_approval"]["ok"]

    # Case C: Tampered checksum
    approval_path = release_eligibility.write_ceo_approval(app, head, "Yusuf", "Ship 188", release_ver="188")
    env_data = json.loads(approval_path.read_text(encoding="utf-8"))
    env_data["record"]["words"] = "Fabricated override"
    approval_path.write_text(json.dumps(env_data), encoding="utf-8")
    v_tampered = release_eligibility.evaluate(app, commit=head)
    assert not v_tampered["eligible"]
    assert "checksum" in v_tampered["checks"]["ceo_approval"]["detail"]

    # Case D: Agent identity instead of CEO
    release_eligibility.write_ceo_approval(app, head, "agent", "Self-approved", release_ver="188")
    v_agent = release_eligibility.evaluate(app, commit=head)
    assert not v_agent["eligible"]
    assert "invalid CEO approver" in v_agent["checks"]["ceo_approval"]["detail"]

    # Case E: Wrong HMAC signature
    release_eligibility.write_ceo_approval(app, head, "Yusuf", "Ship 188", release_ver="188")
    data = json.loads(approval_path.read_text(encoding="utf-8"))
    data["hmac"] = "0" * 64
    approval_path.write_text(json.dumps(data), encoding="utf-8")
    v_hmac = release_eligibility.evaluate(app, commit=head)
    assert not v_hmac["eligible"]
    assert "HMAC" in v_hmac["checks"]["ceo_approval"]["detail"]


# ---------------------------------------------------------------------------
# 10. Failed deployment followed by retry -> Safe recovery (+ live verify on retry & already_deployed)
# ---------------------------------------------------------------------------
def test_failed_deployment_followed_by_retry_recovers_safely(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SWBP_CEO_APPROVAL_KEY", "test-ceo-hmac-key")
    attempts_file = tmp_path / "deploy_attempts.txt"
    deployed_dir = tmp_path / "retry_deployed"
    deploy_script = tmp_path / "flaky_deploy.py"
    deploy_script.write_text(
        f"import os, pathlib, shutil, sys\n"
        f"p = pathlib.Path({str(attempts_file)!r})\n"
        f"n = int(p.read_text()) if p.exists() else 0\n"
        f"n += 1\n"
        f"p.write_text(str(n))\n"
        f"if n == 1: sys.exit(1)\n"
        f"shutil.copytree(os.environ['SWBP_DEPLOY_STAGE'], {str(deployed_dir)!r}, dirs_exist_ok=True)\n",
        encoding="utf-8",
    )
    app, _, plane_sha = _build_app_fixture(
        tmp_path,
        require_ceo=True,
        deploy_cmd=[sys.executable, str(deploy_script)],
        verify_base_url=deployed_dir.as_uri(),
        verify_paths=["sw.js", "app.js"],
    )
    release_version.bump(app)
    head = _seal_readiness(app, plane_sha, spec_num=237)
    release_eligibility.write_ceo_approval(app, head, "Yusuf", "Deploy 188", release_ver="188")

    # Push passes through release gate
    push_res = _push_with_gate(app, plane_sha)
    assert push_res.returncode == 0, push_res.stderr

    # Attempt 1 fails -> state recorded as failed for exact commit
    with pytest.raises(release_deploy.DeployError, match="attempt 1"):
        release_deploy.deploy(app, commit=head)
    state_after_fail = json.loads((app / release_deploy.DEPLOY_STATE).read_text(encoding="utf-8"))
    assert state_after_fail["status"] == "failed"
    assert state_after_fail["commit"] == head
    assert state_after_fail["attempts"] == 1

    # Attempt 2 retries safely on the SAME verified commit and verifies live assets
    second = release_deploy.deploy(app, commit=head)
    assert second["status"] == "deployed"
    assert second["commit"] == head
    assert second["attempts"] == 2
    assert int(attempts_file.read_text()) == 2

    # Attempt 3 is idempotent (already_deployed) AND still re-verifies live served assets
    third = release_deploy.deploy(app, commit=head)
    assert third["status"] == "already_deployed"
    assert int(attempts_file.read_text()) == 2

    # If live assets drift after deployment, even already_deployed MUST fail closed
    (deployed_dir / "sw.js").write_text("// drifted live asset\n", encoding="utf-8")
    with pytest.raises(release_deploy.DeployError, match="failed live asset verification"):
        release_deploy.deploy(app, commit=head)


# ---------------------------------------------------------------------------
# 11. Legitimate automated version bump -> Pass without LLM calls
# ---------------------------------------------------------------------------
def test_legitimate_automated_version_bump_zero_llm_calls(tmp_path: Path):
    app, _, _ = _build_app_fixture(tmp_path, require_ceo=False)
    base = _git(app, "rev-parse", "HEAD").stdout.strip()

    res = release_version.bump(app)
    assert res["from"] == "187"
    assert res["to"] == "188"
    assert res["llm_calls"] == 0
    assert (app / "src/static/sw.js").read_text(encoding="utf-8").startswith("// release 188\n")
    assert 'const RELEASE = "188";' in (app / "src/static/app.js").read_text(encoding="utf-8")

    ok, detail = release_version.verify_commit(app, res["commit"])
    assert ok, detail
    assert role_exceptions.direct_changes(app, ["src/"]) == []
    assert adherence_audit.release(app, f"{base}..{res['commit']}") == 0

    ledger = (app / release_version.LEDGER_FILE).read_text(encoding="utf-8").splitlines()
    assert len(ledger) == 1
    entry = json.loads(ledger[0])
    assert entry["operation"] == "automated-versioning"
    assert entry["llm_calls"] == 0
    assert entry["from"] == "187" and entry["to"] == "188"


# ---------------------------------------------------------------------------
# 12. Valid end-to-end release -> Pass
# ---------------------------------------------------------------------------
def test_valid_end_to_end_release_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SWBP_CEO_APPROVAL_KEY", "test-ceo-hmac-key")
    deployed_dir = tmp_path / "deployed_out"
    deploy_script = tmp_path / "copy_deploy.py"
    deploy_script.write_text(
        f"import os, shutil\n"
        f"shutil.copytree(os.environ['SWBP_DEPLOY_STAGE'], {str(deployed_dir)!r}, dirs_exist_ok=True)\n",
        encoding="utf-8",
    )
    app, origin, plane_sha = _build_app_fixture(
        tmp_path,
        require_ceo=True,
        deploy_cmd=[sys.executable, str(deploy_script)],
        verify_base_url=deployed_dir.as_uri(),
        verify_paths=["sw.js", "app.js"],
        required_host_checks=["iphone-safari"],
    )

    # Step 1: Automated version bump (0 LLM calls) BEFORE final verification
    bump = release_version.bump(app)
    assert bump["llm_calls"] == 0

    # Step 2: Seal readiness on exact release commit with required app-specific host check
    head = _seal_readiness(app, plane_sha, spec_num=237, host_checks={"iphone-safari": {"result": "pass"}})

    # Step 3: Commit-bound CEO release authorization
    release_eligibility.write_ceo_approval(app, head, "Yusuf", "Approved release 188", release_ver="188")

    # Step 4: Publish to GitHub through real pre-push release gate
    push_res = _push_with_gate(app, plane_sha)
    assert push_res.returncode == 0, push_res.stderr
    assert _git(origin, "rev-parse", "main").stdout.strip() == head

    # Step 5: Guarded production deploy + served-asset SHA-256 verification
    out = release_deploy.deploy(app, commit=head)
    assert out["status"] == "deployed"
    assert out["release_version"] == "188"
    assert (deployed_dir / "sw.js").read_text(encoding="utf-8").startswith("// release 188\n")
    assert (deployed_dir / "app.js").read_text(encoding="utf-8").startswith('const RELEASE = "188";')


# ---------------------------------------------------------------------------
# 13. Release 188 Incident Replay (isolated fixtures)
# ---------------------------------------------------------------------------
def test_release_188_incident_replay_and_remediation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Replays Everything Release 188 and proves every stop point in the new governance."""
    monkeypatch.setenv("SWBP_CEO_APPROVAL_KEY", "test-ceo-hmac-key")
    deployed_dir = tmp_path / "r188_deployed"
    deploy_script = tmp_path / "r188_copy.py"
    deploy_script.write_text(
        f"import os, shutil\n"
        f"shutil.copytree(os.environ['SWBP_DEPLOY_STAGE'], {str(deployed_dir)!r}, dirs_exist_ok=True)\n",
        encoding="utf-8",
    )
    app, origin, plane_sha = _build_app_fixture(
        tmp_path,
        initial_release=187,
        spec_num=237,
        require_ceo=True,
        deploy_cmd=[sys.executable, str(deploy_script)],
        verify_base_url=deployed_dir.as_uri(),
        verify_paths=["sw.js", "app.js"],
        required_host_checks=["iphone-safari"],
    )
    # 1. Seal an older readiness record (simulating stale v235 seal from Release 188)
    old_commit = _seal_readiness(
        app, plane_sha, commit_success=False, host_checks={"iphone-safari": {"result": "pass"}}
    )

    # 2. Simulate the Release 188 direct edit: refreeze v238 + Swbp-Role: human source edit
    _write_frozen_manifest(app, 238, host_checks=["iphone-safari"])
    _git(app, "add", "scripts/.approved")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        "[refreeze v238] release 188",
        "-m",
        "Swbp-Role: tpm\nSwbp-Model: antigravity",
    )
    (app / "src/static/sw.js").write_text("// release 188\nconst CACHE = 'everything';\n", encoding="utf-8")
    (app / "src/static/app.js").write_text(
        'const RELEASE = "188";\nexport function run() { return RELEASE; }\n',
        encoding="utf-8",
    )
    _git(app, "add", "src/static/sw.js", "src/static/app.js")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        "release: bump RELEASE 187 -> 188 (CEO-approved)",
        "-m",
        "Swbp-Role: human",
    )
    bad_head = _git(app, "rev-parse", "HEAD").stdout.strip()

    # Stop point A: Shared release eligibility gate catches ALL 4 Release 188 defects simultaneously
    v = release_eligibility.evaluate(
        app,
        commit=bad_head,
        rev_spec=f"{old_commit}..{bad_head}",
        require_origin_main=True,
        fetch=False,
    )
    assert not v["eligible"]
    assert not v["checks"]["readiness"]["ok"]          # Stale readiness seal (old_commit != bad_head)
    assert not v["checks"]["role_integrity"]["ok"]     # Direct edit outside coder (D-319)
    assert not v["checks"]["ceo_approval"]["ok"]       # Commit message '(CEO-approved)' is NOT valid authorization
    assert not v["checks"]["origin_main"]["ok"]        # GitHub origin/main still at old_commit

    # Stop point B: GitHub pre-push emits an advisory warning (allowing Git sync)
    # while strict enforcement remains at production deployment.
    bad_push = _push_with_gate(app, plane_sha)
    assert bad_push.returncode == 0, bad_push.stderr
    assert "ADVISORY WARNING" in bad_push.stderr

    # Stop point C: Guarded production deployment STILL strictly blocks deployment
    with pytest.raises(release_deploy.DeployError):
        release_deploy.deploy(app, commit=bad_head)
    assert not deployed_dir.exists()
    # Restore origin/main to old_commit before testing clean path from v237
    _git(app, "push", "-q", "--force", "origin", f"{old_commit}:refs/heads/main")
    assert not deployed_dir.exists()

    # Clean path from v237 using the new automated-versioning workflow (0 LLM calls):
    _git(app, "reset", "--hard", "-q", old_commit)
    bump = release_version.bump(app)
    assert bump["llm_calls"] == 0
    assert bump["from"] == "187" and bump["to"] == "188"
    good_head = _seal_readiness(app, plane_sha, spec_num=237, host_checks={"iphone-safari": {"result": "pass"}})
    release_eligibility.write_ceo_approval(app, good_head, "Yusuf", "Ship Release 188", release_ver="188")
    good_push = _push_with_gate(app, plane_sha)
    assert good_push.returncode == 0, good_push.stderr
    good_deploy = release_deploy.deploy(app, commit=good_head)
    assert good_deploy["status"] == "deployed"
    assert (deployed_dir / "sw.js").is_file()
    assert _git(origin, "rev-parse", "main").stdout.strip() == good_head


# ---------------------------------------------------------------------------
# 14. Mandatory live verification & rejection of --no-fetch in production deploy
# ---------------------------------------------------------------------------
def test_live_verification_mandatory_and_no_fetch_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SWBP_CEO_APPROVAL_KEY", "test-ceo-hmac-key")
    app, _, plane_sha = _build_app_fixture(
        tmp_path,
        require_ceo=False,
        verify_base_url="",
        verify_paths=[],
    )
    release_version.bump(app)
    head = _seal_readiness(app, plane_sha, spec_num=237)
    push_res = _push_with_gate(app, plane_sha)
    assert push_res.returncode == 0, push_res.stderr

    # Missing verify_base_url / verify_paths MUST fail closed before running deploy command
    with pytest.raises(release_deploy.DeployError, match="verify_base_url"):
        release_deploy.deploy(app, commit=head)

    # Production deploy CLI MUST NOT accept --no-fetch
    cli = subprocess.run(
        [sys.executable, str(SCRIPTS / "release_deploy.py"), "--root", str(app), "--no-fetch"],
        capture_output=True,
        text=True,
    )
    assert cli.returncode != 0
    assert "unrecognized arguments: --no-fetch" in cli.stderr


# ---------------------------------------------------------------------------
# 15. Frozen config & multi-commit tampering + pipeline-author impersonation -> Block
# ---------------------------------------------------------------------------
def test_multicommit_config_tampering_and_pipeline_author_impersonation_blocked(tmp_path: Path):
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    base = _git(app, "rev-parse", "HEAD").stdout.strip()
    (app / "src/static/secret.js").write_text('const SECRET = "187";\n', encoding="utf-8")
    _git(app, "add", "src/static/secret.js")
    _git(app, "commit", "-q", "-m", "[task T2] add secret.js", "-m", "Swbp-Role: coder\nSwbp-Model: test-coder")
    after_t2 = _git(app, "rev-parse", "HEAD").stdout.strip()

    # Vector A: Multi-commit tampering — Commit 1 alters .swbp-release.json without updating frozen-manifest
    cfg = json.loads((app / ".swbp-release.json").read_text(encoding="utf-8"))
    cfg["targets"].append(
        {"file": "src/static/secret.js", "pattern": r'^const SECRET = "(?P<ver>\d+)";$', "template": 'const SECRET = "{ver}";', "line": 1}
    )
    (app / ".swbp-release.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    _git(app, "add", ".swbp-release.json")
    _git(app, "commit", "-q", "-m", "tamper release config", "-m", "Swbp-Role: coder\nSwbp-Model: test-coder")

    # Automated bump MUST fail closed because .swbp-release.json is not pinned in frozen-manifest
    with pytest.raises(release_version.VersionError, match="not pinned"):
        release_version.bump(app)

    # Vector B: Multi-commit tampering — Commit 1 alters BOTH .swbp-release.json AND frozen-manifest as coder (not TPM freeze)
    _write_frozen_manifest(app, 237)
    _git(app, "add", "scripts/.approved/frozen-manifest")
    _git(app, "commit", "-q", "-m", "tamper manifest as coder", "-m", "Swbp-Role: coder\nSwbp-Model: test-coder")
    # Even if Commit 2 runs bump, check-app-guard --enforce and adherence_audit MUST block (D-40 frozen surface!)
    bump = release_version.bump(app)
    verdict = release_eligibility.evaluate(app, commit=bump["commit"], rev_spec=f"{after_t2}..{bump['commit']}", enforce_guard=True)
    assert not verdict["eligible"]
    assert not verdict["checks"]["role_integrity"]["ok"]

    # Vector C: Pipeline-author / LLM-model impersonation on a valid config
    _git(app, "reset", "--hard", "-q", base)
    (app / "src/static/sw.js").write_text("// release 188\nconst CACHE = 'everything';\n", encoding="utf-8")
    (app / "src/static/app.js").write_text('const RELEASE = "188";\nexport function run() { return RELEASE; }\n', encoding="utf-8")
    _git(app, "add", "src/static/sw.js", "src/static/app.js")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        "[release-version] bump 187 -> 188",
        "-m",
        f"Swbp-Role: pipeline\nSwbp-Model: claude-opus\nSwbp-Plane: {plane_sha}\n"
        "Swbp-Operation: automated-versioning\nSwbp-Release-From: 187\nSwbp-Release-To: 188",
        env={"GIT_AUTHOR_EMAIL": "swbp-pipeline-unset@swbp.invalid"},
    )
    impersonated_model_sha = _git(app, "rev-parse", "HEAD").stdout.strip()
    ok, reason = release_version.verify_commit(app, impersonated_model_sha)
    assert not ok
    assert "Swbp-Model=unset" in reason


# ---------------------------------------------------------------------------
# 16. Portable production-command E2E release + distinct PR merge SHA (zero hardcoded Mac paths)
# ---------------------------------------------------------------------------
def test_production_commands_e2e_portable_and_merge_sha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Portable CI E2E test: swbp bump-release -> real pytest + readiness finish-version-bump ->
    real swbp approve-release -> distinct tree-identical PR merge SHA -> real release_deploy.py ->
    real localhost HTTP SHA-256 verification (plus negative proof that a non-identical merge SHA blocks).
    """
    import functools
    import http.server
    import threading

    served_dir = tmp_path / "live_http_root"
    served_dir.mkdir()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(served_dir))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        deploy_script = tmp_path / "http_deploy.py"
        deploy_script.write_text(
            f"import os, shutil\n"
            f"shutil.copytree(os.environ['SWBP_DEPLOY_STAGE'], {str(served_dir)!r}, dirs_exist_ok=True)\n",
            encoding="utf-8",
        )
        app, origin, plane_sha = _build_app_fixture(
            tmp_path,
            initial_release=187,
            spec_num=237,
            require_ceo=True,
            deploy_cmd=[sys.executable, str(deploy_script)],
            verify_base_url=f"http://127.0.0.1:{port}",
            verify_paths=["sw.js", "app.js"],
        )
        (app / ".gitignore").write_text(".measurement/\n.pipeline-state/\n.cache/\n__pycache__/\n*.pyc\n", encoding="utf-8")
        _git(app, "add", ".gitignore")
        _git(app, "commit", "-q", "-m", "[task T1] ignore .cache", "-m", "Swbp-Role: coder\nSwbp-Model: test-coder")
        _git(app, "push", "-q", "origin", "main")
        base_main = _git(app, "rev-parse", "HEAD").stdout.strip()

        ceo_key = "prod-e2e-ceo-signing-key"
        monkeypatch.setenv("SWBP_CEO_APPROVAL_KEY", ceo_key)
        monkeypatch.setenv("SWBP_PLANE_SHA", plane_sha)
        env = dict(os.environ, SWBP_PLANE_SHA=plane_sha, SWBP_CEO_APPROVAL_KEY=ceo_key)

        # Step 1: Real production CLI `scripts/swbp bump-release` on feature branch (0 LLM calls)
        _git(app, "checkout", "-q", "-b", "release/188")
        bump_proc = subprocess.run(
            [str(SCRIPTS / "swbp"), "bump-release", "--app", str(app), "--", "--json"],
            cwd=app,
            env=env,
            capture_output=True,
            text=True,
        )
        assert bump_proc.returncode == 0, bump_proc.stdout + bump_proc.stderr
        bump_out = json.loads(bump_proc.stdout)
        assert bump_out["from"] == "187" and bump_out["to"] == "188" and bump_out["llm_calls"] == 0
        tip_sha = bump_out["commit"]

        # Step 2: Real full-suite verification + readiness finish-version-bump (NO synthetic readiness, NO [success] commit)
        key = subprocess.check_output(
            [sys.executable, str(SCRIPTS / "readiness.py"), "begin", "full"],
            cwd=app,
            env=env,
            text=True,
        ).strip()
        (app / ".cache").mkdir(exist_ok=True)
        pt = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--json-report", "--json-report-file=.cache/test-report.json", "tests/"],
            cwd=app,
            env=env,
            capture_output=True,
            text=True,
        )
        assert pt.returncode == 0, pt.stdout + pt.stderr
        tv = subprocess.run([sys.executable, str(SCRIPTS / "test-verdict.py"), str(pt.returncode)], cwd=app, env=env, capture_output=True, text=True)
        assert tv.returncode == 0, tv.stdout + tv.stderr
        assert subprocess.run([sys.executable, str(SCRIPTS / "readiness.py"), "observe", key, str(tv.returncode), str(pt.returncode), "whole-suite"], cwd=app, env=env).returncode == 0
        assert subprocess.run([sys.executable, str(SCRIPTS / "readiness.py"), "finish-version-bump", key], cwd=app, env=env).returncode == 0

        # Step 3: Real production CLI `scripts/swbp approve-release` bound to PR head commit `tip_sha`
        approve = subprocess.run(
            [str(SCRIPTS / "swbp"), "approve-release", "--app", str(app), "--", "--commit", tip_sha, "--approved-by", "Yusuf", "--words", "Ship 188", "--json"],
            cwd=app,
            env=env,
            capture_output=True,
            text=True,
        )
        assert approve.returncode == 0, approve.stdout + approve.stderr

        # Step 4: Simulate GitHub PR `--merge` creating a DISTINCT merge commit SHA `merge_sha != tip_sha`
        _git(app, "checkout", "-q", "main")
        _git(app, "merge", "-q", "--no-ff", "-m", "Merge pull request #188 from release/188", "release/188")
        merge_sha = _git(app, "rev-parse", "HEAD").stdout.strip()
        assert merge_sha != tip_sha
        assert _git(app, "rev-parse", f"{merge_sha}^{{tree}}").stdout.strip() == _git(app, "rev-parse", f"{tip_sha}^{{tree}}").stdout.strip()
        _git(app, "push", "-q", "origin", "main")

        # Step 5: Real `scripts/release_deploy.py` deploys `merge_sha` and verifies live assets over HTTP
        dep = subprocess.run(
            [sys.executable, str(SCRIPTS / "release_deploy.py"), "--root", str(app), "--commit", merge_sha, "--json"],
            cwd=app,
            env=env,
            capture_output=True,
            text=True,
        )
        assert dep.returncode == 0, dep.stdout + dep.stderr
        dep_out = json.loads(dep.stdout)
        assert dep_out["status"] == "deployed" and dep_out["commit"] == merge_sha
        assert (served_dir / "sw.js").read_text(encoding="utf-8").startswith("// release 188\n")

        # Step 6: Negative proof — a non-identical merge commit (main moved concurrently) MUST fail closed on BOTH readiness & CEO approval
        _git(app, "reset", "--hard", "-q", base_main)
        (app / "README.md").write_text("concurrent main commit\n", encoding="utf-8")
        _git(app, "add", "README.md")
        _git(app, "commit", "-q", "-m", "concurrent main change", "-m", "Swbp-Role: human")
        _git(app, "merge", "-q", "--no-ff", "-m", "Merge PR #188 onto diverged main", "release/188")
        diverged_merge = _git(app, "rev-parse", "HEAD").stdout.strip()
        v_bad = release_eligibility.evaluate(app, commit=diverged_merge)
        assert not v_bad["eligible"]
        assert not v_bad["checks"]["ceo_approval"]["ok"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_two_consecutive_normal_refreezes_preserve_release_config_pin_and_allow_bump(tmp_path: Path):
    """Regression (Finding 1 & 6): two consecutive normal refreeze.sh runs keep .swbp-release.json
    hash-pinned in scripts/.approved/frozen-manifest, followed by a clean automated version bump.
    """
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    # Seed minimal PRD.md / ERD.md so refreeze.sh can execute two real doc refreezes (v237 -> v238 -> v239).
    (app / "scripts/.approved/PRD.md").write_text("# PRD\nInitial\n", encoding="utf-8")
    (app / "scripts/.approved/ERD.md").write_text("# ERD\nInitial\n", encoding="utf-8")
    (app / "scripts/.approved/test-nodeids").write_text("tests/test_release.py::test_release_header\n", encoding="utf-8")
    existing_gi = (app / ".gitignore").read_text(encoding="utf-8") if (app / ".gitignore").exists() else ""
    (app / ".gitignore").write_text(existing_gi + "scripts/.approved/incoming/\n", encoding="utf-8")
    _write_frozen_manifest(app, 237)
    _git(app, "add", ".gitignore", "scripts/.approved")
    _git(app, "commit", "-q", "-m", "[refreeze v237] seed docs", "-m", f"Swbp-Role: tpm\nSwbp-Model: test-tpm\nSwbp-Plane: {plane_sha}")

    env = dict(
        os.environ,
        SWBP_TPM_MODEL="test-tpm",
        SWBP_PLANE_SHA=plane_sha,
        SWBP_PLANE_DIR=str(SCRIPTS.parent),
        SWBP_PLANE_SNAPSHOT=str(SCRIPTS.parent),
        SWBP_APP_ROOT=str(app),
    )
    for step, label in ((1, "First"), (2, "Second")):
        stage = tmp_path / f"stage-{step}"
        stage.mkdir()
        prev_prd = (app / "scripts/.approved/PRD.md").read_text(encoding="utf-8")
        (stage / "PRD.md").write_text(f"{prev_prd}\n## Step {step}\n{label} normal refreeze\n", encoding="utf-8")
        proc = subprocess.run(
            ["bash", str(SCRIPTS / "refreeze.sh"), str(stage), "--auto"],
            cwd=app,
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"refreeze #{step} failed:\n{proc.stdout}\n{proc.stderr}"
        mf = (app / "scripts/.approved/frozen-manifest").read_text(encoding="utf-8")
        cfg_sha = hashlib.sha256((app / ".swbp-release.json").read_bytes()).hexdigest()
        assert f"{cfg_sha}  .swbp-release.json" in mf.splitlines(), f"refreeze #{step} dropped .swbp-release.json from frozen-manifest"

    assert (app / "scripts/.approved/VERSION").read_text(encoding="utf-8").strip() == "239"
    # Automated version bump MUST succeed right after two consecutive normal refreezes
    bump = release_version.bump(app)
    assert bump["from"] == "187" and bump["to"] == "188"
    ok, reason = release_version.verify_commit(app, bump["commit"])
    assert ok, reason
    gate = subprocess.run(["bash", str(SCRIPTS / "phase-gate.sh"), "manifest", "HEAD"], cwd=app, capture_output=True, text=True)
    assert gate.returncode == 0, gate.stdout + gate.stderr


def test_template_cannot_introduce_unrelated_changes(tmp_path: Path):
    """Regression (Finding 2): regex/template pairs that alter any non-version text or whitespace are rejected."""
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    for bad_tmpl in (
        'const RELEASE = "{ver}"; evil();',
        'const RELEASE = "{ver}"; ',
        'const RELEASE = "{ver}"\n// extra',
        'const RELEASE = "{ver}" + "{other}"',
    ):
        cfg = json.loads((app / ".swbp-release.json").read_text(encoding="utf-8"))
        cfg["targets"][1]["template"] = bad_tmpl
        (app / ".swbp-release.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        _write_frozen_manifest(app, 237)
        with pytest.raises(release_version.VersionError):
            release_version.bump(app)


def test_rejects_protected_metadata_indirect_and_symlink_paths(tmp_path: Path):
    """Regression (Finding 3): protected/metadata paths, traversal/indirect paths, and symlink escapes are rejected."""
    app, _, _ = _build_app_fixture(tmp_path, require_ceo=False)
    forbidden_paths = [
        "tests/test_release.py",
        "scripts/.approved/contracts.json",
        ".git/config",
        ".githooks/pre-push",
        ".github/workflows/ci.yml",
        ".swbp",
        ".swbp-release.json",
        ".pipeline-release-versions.jsonl",
        "../outside.js",
        "src/../tests/test_release.py",
        "src/./static/app.js",
        "/etc/passwd",
        "src/static/*.js",
        "test_root.py",
    ]
    for bad_path in forbidden_paths:
        cfg = json.loads((app / ".swbp-release.json").read_text(encoding="utf-8"))
        cfg["targets"] = [{"file": bad_path, "pattern": r'^(?P<ver>\d+)$', "template": "{ver}"}]
        (app / ".swbp-release.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        _write_frozen_manifest(app, 237)
        with pytest.raises(release_version.VersionError, match="forbidden|unsafe|indirect|glob|empty"):
            release_version.load_config(app)

    # Symlink escape inside src/ pointing to a file outside repo
    outside = tmp_path / "outside.js"
    outside.write_text('const RELEASE = "187";\n', encoding="utf-8")
    link = app / "src/static/escape.js"
    link.symlink_to(outside)
    cfg = json.loads((app / ".swbp-release.json").read_text(encoding="utf-8"))
    cfg["targets"] = [{"file": "src/static/escape.js", "pattern": r'^const RELEASE = "(?P<ver>\d+)";$', "template": 'const RELEASE = "{ver}";'}]
    (app / ".swbp-release.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    _write_frozen_manifest(app, 237)
    with pytest.raises(release_version.VersionError, match="symlink"):
        release_version.inspect_versions(app)


def test_unauthorized_release_config_change_blocked_under_default_enforcement(tmp_path: Path):
    """Regression (Finding 5): altering .swbp-release.json as coder/human is blocked under DEFAULT
    enforcement settings (without --enforce-guard) by adherence_audit D-40.
    """
    app, _, _ = _build_app_fixture(tmp_path, require_ceo=False)
    (app / "src/static/extra.js").write_text('const EXTRA = "187";\n', encoding="utf-8")
    _git(app, "add", "src/static/extra.js")
    _git(app, "commit", "-q", "-m", "[task T2] add extra", "-m", "Swbp-Role: coder\nSwbp-Model: test-coder")
    after_t2 = _git(app, "rev-parse", "HEAD").stdout.strip()

    # Coder modifies .swbp-release.json AND updates frozen-manifest outside TPM freeze
    cfg = json.loads((app / ".swbp-release.json").read_text(encoding="utf-8"))
    cfg["targets"].append(
        {"file": "src/static/extra.js", "pattern": r'^const EXTRA = "(?P<ver>\d+)";$', "template": 'const EXTRA = "{ver}";'}
    )
    (app / ".swbp-release.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    _write_frozen_manifest(app, 237)
    _git(app, "add", ".swbp-release.json", "scripts/.approved/frozen-manifest")
    _git(app, "commit", "-q", "-m", "tamper release config", "-m", "Swbp-Role: coder\nSwbp-Model: test-coder")

    bump = release_version.bump(app)
    # Default enforcement settings (without --enforce-guard) MUST BLOCK unauthorized .swbp-release.json changes.
    verdict = release_eligibility.evaluate(app, commit=bump["commit"], rev_spec=f"{after_t2}..{bump['commit']}")
    assert not verdict["eligible"], verdict
    assert not verdict["checks"]["role_integrity"]["ok"], verdict["checks"]["role_integrity"]
    assert "D-40" in verdict["checks"]["role_integrity"]["detail"] or "frozen" in verdict["checks"]["role_integrity"]["detail"] or "FREEZE_ONLY" in verdict["checks"]["role_integrity"]["detail"]


def test_pre_push_advisory_warns_while_production_deploy_strictly_blocks(tmp_path: Path):
    """Git pre-push emits an advisory warning on unsealed readiness without blocking push,
    while production deployment remains strictly fail-closed."""
    deploy_marker = tmp_path / "should_not_deploy.txt"
    app, origin, plane_sha = _build_app_fixture(
        tmp_path,
        require_ceo=True,
        deploy_cmd=[sys.executable, "-c", f"open({str(deploy_marker)!r}, 'w').write('x')"],
        verify_base_url=tmp_path.as_uri(),
        verify_paths=["sw.js", "app.js"],
    )
    res = release_version.bump(app)
    head = res["commit"]
    # Unsealed commit can be pushed to GitHub with an advisory warning
    push_res = _push_with_gate(app, plane_sha)
    assert push_res.returncode == 0, push_res.stderr
    assert "ADVISORY WARNING" in push_res.stderr
    assert _git(origin, "rev-parse", "main").stdout.strip() == head
    # Production deployment MUST still fail closed (missing readiness seal + missing CEO approval)
    with pytest.raises(release_deploy.DeployError):
        release_deploy.deploy(app, commit=head)
    assert not deploy_marker.exists()


def test_frozen_release_baseline_bounds_deploy_scan_and_enforces_post_baseline(tmp_path: Path):
    """Frozen baseline_commit in .swbp-release.json bounds deployment guard/adherence scans
    on legacy repos without weakening strict post-baseline or CLI default enforcement."""
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False)
    test_file = next((app / "tests").glob("test_*.py"))
    # 1. Inject a legacy pre-baseline unbrokered commit touching a frozen test file.
    test_file.write_text(
        test_file.read_text(encoding="utf-8") + "# legacy pre-guard edit\n",
        encoding="utf-8",
    )
    _write_frozen_manifest(app, 237)
    _git(app, "add", str(test_file.relative_to(app)), "scripts/.approved/frozen-manifest")
    _git(app, "commit", "-q", "-m", "legacy pre-guard edit without role trailer")
    legacy_head = _git(app, "rev-parse", "HEAD").stdout.strip()

    # Without baseline_commit, unbounded evaluate(..., rev_spec=None) blocks on legacy_head.
    _seal_readiness(app, plane_sha, commit_success=False)
    v_unbounded = release_eligibility.evaluate(app, commit=legacy_head)
    assert not v_unbounded["eligible"]
    assert not v_unbounded["checks"]["role_integrity"]["ok"]

    # 2. TPM refreeze sets frozen baseline_commit = legacy_head in .swbp-release.json.
    cfg = json.loads((app / ".swbp-release.json").read_text(encoding="utf-8"))
    cfg["baseline_commit"] = legacy_head
    (app / ".swbp-release.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    _write_frozen_manifest(app, 238)
    _git(app, "add", ".swbp-release.json", "scripts/.approved")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        "[refreeze v238] pin release baseline",
        "-m",
        f"Swbp-Role: tpm\nSwbp-Model: test-tpm\nSwbp-Plane: {plane_sha}",
    )

    release_version.bump(app)
    good_head = _seal_readiness(app, plane_sha)

    # Bounded by frozen baseline_commit: strict evaluate (rev_spec=None, enforce_guard=True) PASSES!
    v_bounded = release_eligibility.evaluate(app, commit=good_head)
    assert v_bounded["eligible"], v_bounded

    # 3. Any unauthorized post-baseline frozen edit is STILL strictly blocked by both evaluate() and CLI default!
    test_file.write_text(
        test_file.read_text(encoding="utf-8") + "# post-baseline tamper\n",
        encoding="utf-8",
    )
    _write_frozen_manifest(app, 238)
    _git(app, "add", str(test_file.relative_to(app)), "scripts/.approved/frozen-manifest")
    _git(app, "commit", "-q", "-m", "unauthorized post-baseline tamper", "-m", "Swbp-Role: coder")
    bad_head = _git(app, "rev-parse", "HEAD").stdout.strip()
    _seal_readiness(app, plane_sha, commit_success=False)

    v_post = release_eligibility.evaluate(app, commit=bad_head)
    assert not v_post["eligible"]
    assert not v_post["checks"]["role_integrity"]["ok"]

    # CLI default (without passing --enforce-guard) MUST also strictly block!
    cli_proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "release_eligibility.py"), "--root", str(app), "--commit", bad_head],
        cwd=app,
        capture_output=True,
        text=True,
    )
    assert cli_proc.returncode == 1, cli_proc.stdout + cli_proc.stderr

    # 4. Non-ancestor baseline_commit fails closed.
    cfg2 = json.loads((app / ".swbp-release.json").read_text(encoding="utf-8"))
    cfg2["baseline_commit"] = "0" * 40
    (app / ".swbp-release.json").write_text(json.dumps(cfg2, indent=2) + "\n", encoding="utf-8")
    _write_frozen_manifest(app, 239)
    _git(app, "add", ".swbp-release.json", "scripts/.approved")
    _git(
        app,
        "commit",
        "-q",
        "-m",
        "[refreeze v239] bogus baseline",
        "-m",
        f"Swbp-Role: tpm\nSwbp-Model: test-tpm\nSwbp-Plane: {plane_sha}",
    )
    bogus_head = _git(app, "rev-parse", "HEAD").stdout.strip()
    _seal_readiness(app, plane_sha, commit_success=False)
    v_bogus = release_eligibility.evaluate(app, commit=bogus_head)
    assert not v_bogus["eligible"]
    assert "not an ancestor" in v_bogus["checks"]["role_integrity"]["detail"]


def test_deploy_requires_nested_approval_before_running_command(tmp_path: Path) -> None:
    marker = tmp_path / "published"
    app, _, plane = _build_app_fixture(
        tmp_path, require_ceo=False,
        deploy_cmd=[sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"],
        verify_base_url="http://127.0.0.1:1", verify_paths=["app.js"],
    )
    config = app / ".swbp-release.json"
    cfg = json.loads(config.read_text())
    cfg["deploy"]["require_ceo_approval"] = True
    config.write_text(json.dumps(cfg, indent=2) + "\n")
    _write_frozen_manifest(app, 238)
    _git(app, "add", ".swbp-release.json", "scripts/.approved")
    _git(app, "commit", "-qm", "[refreeze v238] require deployment approval",
         "-m", f"Swbp-Role: tpm\nSwbp-Model: test-tpm\nSwbp-Plane: {plane}")
    release_version.bump(app)
    head = _seal_readiness(app, plane, spec_num=238)
    _git(app, "push", "-q", "origin", "main")
    with pytest.raises(release_deploy.DeployError, match="ceo_approval"):
        release_deploy.deploy(app, commit=head)
    assert not marker.exists()
