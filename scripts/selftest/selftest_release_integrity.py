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
    entries = []
    for rel in sorted(
        [
            "scripts/.approved/VERSION",
            "scripts/.approved/PRD.md",
            "scripts/.approved/ERD-DELTA.md",
            "scripts/.approved/contracts.json",
        ]
        + [p.relative_to(root).as_posix() for p in sorted((root / "tests").rglob("*.py"))]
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
    app, origin, plane_sha = _build_app_fixture(tmp_path, require_ceo=False, deploy_cmd=deploy_cmd)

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
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False, deploy_cmd=deploy_cmd)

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
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=False, deploy_cmd=deploy_cmd)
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
    assert "outside configured release field" in reason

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
# 9. Fabricated CEO approval -> Block
# ---------------------------------------------------------------------------
def test_fabricated_ceo_approval_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app, _, plane_sha = _build_app_fixture(tmp_path, require_ceo=True)
    release_version.bump(app)
    head = _seal_readiness(app, plane_sha, spec_num=237)

    # Case A: Missing approval file
    v_missing = release_eligibility.evaluate(app, commit=head)
    assert not v_missing["eligible"]
    assert not v_missing["checks"]["ceo_approval"]["ok"]

    # Case B: Tampered checksum
    approval_path = release_eligibility.write_ceo_approval(app, head, "Yusuf", "Ship 188", release_ver="188")
    env_data = json.loads(approval_path.read_text(encoding="utf-8"))
    env_data["record"]["words"] = "Fabricated override"
    approval_path.write_text(json.dumps(env_data), encoding="utf-8")
    v_tampered = release_eligibility.evaluate(app, commit=head)
    assert not v_tampered["eligible"]
    assert "checksum" in v_tampered["checks"]["ceo_approval"]["detail"]

    # Case C: Agent identity instead of CEO
    release_eligibility.write_ceo_approval(app, head, "agent", "Self-approved", release_ver="188")
    v_agent = release_eligibility.evaluate(app, commit=head)
    assert not v_agent["eligible"]
    assert "invalid CEO approver" in v_agent["checks"]["ceo_approval"]["detail"]

    # Case D: Wrong HMAC when SWBP_CEO_APPROVAL_KEY is active
    monkeypatch.setenv("SWBP_CEO_APPROVAL_KEY", "real-secret-key")
    release_eligibility.write_ceo_approval(app, head, "Yusuf", "Ship 188", release_ver="188")
    data = json.loads(approval_path.read_text(encoding="utf-8"))
    data["hmac"] = "0" * 64
    approval_path.write_text(json.dumps(data), encoding="utf-8")
    v_hmac = release_eligibility.evaluate(app, commit=head)
    assert not v_hmac["eligible"]
    assert "HMAC" in v_hmac["checks"]["ceo_approval"]["detail"]


# ---------------------------------------------------------------------------
# 10. Failed deployment followed by retry -> Safe recovery
# ---------------------------------------------------------------------------
def test_failed_deployment_followed_by_retry_recovers_safely(tmp_path: Path):
    attempts_file = tmp_path / "deploy_attempts.txt"
    deploy_script = tmp_path / "flaky_deploy.py"
    deploy_script.write_text(
        f"import pathlib, sys\n"
        f"p = pathlib.Path({str(attempts_file)!r})\n"
        f"n = int(p.read_text()) if p.exists() else 0\n"
        f"n += 1\n"
        f"p.write_text(str(n))\n"
        f"sys.exit(1 if n == 1 else 0)\n",
        encoding="utf-8",
    )
    app, _, plane_sha = _build_app_fixture(
        tmp_path,
        require_ceo=True,
        deploy_cmd=[sys.executable, str(deploy_script)],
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

    # Attempt 2 retries safely on the SAME verified commit without repeating push/verification
    second = release_deploy.deploy(app, commit=head)
    assert second["status"] == "deployed"
    assert second["commit"] == head
    assert second["attempts"] == 2
    assert int(attempts_file.read_text()) == 2

    # Attempt 3 is idempotent (already_deployed)
    third = release_deploy.deploy(app, commit=head)
    assert third["status"] == "already_deployed"
    assert int(attempts_file.read_text()) == 2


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
def test_valid_end_to_end_release_passes(tmp_path: Path):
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
def test_release_188_incident_replay_and_remediation(tmp_path: Path):
    """Replays Everything Release 188 and proves every stop point in the new governance."""
    deploy_marker = tmp_path / "r188_deployed.txt"
    deploy_cmd = [sys.executable, "-c", f"open({str(deploy_marker)!r}, 'w').write('live')"]
    app, origin, plane_sha = _build_app_fixture(
        tmp_path,
        initial_release=187,
        spec_num=237,
        require_ceo=True,
        deploy_cmd=deploy_cmd,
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

    # Stop point B: GitHub pre-push gate blocks publication
    bad_push = _push_with_gate(app, plane_sha)
    assert bad_push.returncode != 0
    assert _git(origin, "rev-parse", "main").stdout.strip() == old_commit

    # Stop point C: Guarded production deployment blocks deployment
    with pytest.raises(release_deploy.DeployError):
        release_deploy.deploy(app, commit=bad_head)
    assert not deploy_marker.exists()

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
    assert deploy_marker.exists()
    assert _git(origin, "rev-parse", "main").stdout.strip() == good_head
