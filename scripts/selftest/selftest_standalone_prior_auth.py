"""Regression and Git-history integration tests for D-347 Standalone Prior Authorization."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import adherence_audit  # noqa: E402
import role_exceptions  # noqa: E402

_mspec = importlib.util.spec_from_file_location("metrics_report", SCRIPTS / "metrics-report.py")
metrics = importlib.util.module_from_spec(_mspec)  # type: ignore[arg-type]
_mspec.loader.exec_module(metrics)  # type: ignore[union-attr]

GUARD = SCRIPTS / "check-app-guard.py"


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    full_env = {**os.environ, "GIT_AUTHOR_NAME": "Test User", "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test User", "GIT_COMMITTER_EMAIL": "test@example.com"}
    if env:
        full_env.update(env)
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=full_env)
    return done.stdout.strip()


def _commit(
    repo: Path,
    subject: str,
    files: dict[str, str],
    *,
    role: str = "",
    model: str = "",
    actor: str = "",
    auth_id: str = "",
    work: str = "",
    author_name: str = "Test User",
    author_email: str = "test@example.com",
    date_iso: str = "",
) -> str:
    for rel, body in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
        _git(repo, "add", "--", rel)
    msg_lines = [subject, ""]
    if role:
        msg_lines.append(f"Swbp-Role: {role}")
    if model:
        msg_lines.append(f"Swbp-Model: {model}")
    if actor:
        msg_lines.append(f"Swbp-Actor: {actor}")
    if auth_id:
        msg_lines.append(f"Swbp-Auth: {auth_id}")
    if work:
        msg_lines.append(f"Swbp-Work: {work}")
    env = {
        "GIT_AUTHOR_NAME": author_name,
        "GIT_AUTHOR_EMAIL": author_email,
        "GIT_COMMITTER_NAME": author_name,
        "GIT_COMMITTER_EMAIL": author_email,
    }
    if date_iso:
        env["GIT_AUTHOR_DATE"] = date_iso
        env["GIT_COMMITTER_DATE"] = date_iso
    _git(repo, "commit", "-m", "\n".join(msg_lines), env=env)
    return _git(repo, "rev-parse", "HEAD")


def _init_app(tmp_path: Path, name: str = "demo-app", origin: str = "git@example.local:org/demo-app.git") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    if origin:
        _git(repo, "remote", "add", "origin", origin)
    _commit(
        repo,
        "initial app",
        {
            ".swbp": "repo=developer-learner/sw-dev-blueprint\nref=deadbeef\ntrack=main\n",
            ".gate-paths": "build=src/\n",
            "src/app.py": "def run():\n    return 1\n",
            "src/other.py": "def helper():\n    return 2\n",
            "scripts/.approved/VERSION": "1\n",
            ".pipeline-completions.json": json.dumps({"schema_version": 1, "specs": {"1": {"tasks": {}}}}),
            ".pipeline-adherence.json": json.dumps({
                "specs": {
                    "1": {
                        "tests": "passed",
                        "rules": "followed",
                        "confirmed": [],
                        "suspected": [],
                        "insufficient": [],
                        "approved": [],
                        "breaches": [],
                    }
                }
            }),
        },
        role="pipeline",
        date_iso="2027-01-01T10:00:00Z",
    )
    return repo


def _run_guard(repo: Path, rev_range: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GUARD), "--range", rev_range],
        cwd=repo,
        capture_output=True,
        text=True,
    )


def _record_cli(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "role_exceptions.py"), "--root", str(repo), "record", *args],
        cwd=repo,
        capture_output=True,
        text=True,
    )


def _commit_exceptions(repo: Path, subject: str = "[exception] standalone prior auth", date_iso: str = "") -> str:
    _git(repo, "add", "--", ".pipeline-exceptions.jsonl")
    env = {}
    if date_iso:
        env["GIT_AUTHOR_DATE"] = date_iso
        env["GIT_COMMITTER_DATE"] = date_iso
    _git(repo, "commit", "-m", f"{subject}\n\nSwbp-Role: human\nSwbp-Model: unset", env=env)
    return _git(repo, "rev-parse", "HEAD")


# ---------------------------------------------------------------------------
# POSITIVE TESTS
# ---------------------------------------------------------------------------

def test_valid_pre_edit_standalone_prior_auth_passes_guard(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Fix background restart bug outside a milestone",
        "--work-ref", "fix/lmstudio-stays-closed",
        "--approved", "Yes, fix it directly outside a milestone",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    _commit(
        repo,
        "fix(app): stop background restart",
        {"src/app.py": "def run():\n    return 2\n"},
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/lmstudio-stays-closed",
        date_iso="2027-01-02T10:05:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 0, guard.stdout + guard.stderr
    assert "prior-authorized standalone exception" in guard.stdout
    assert "BLOCKED" not in guard.stdout


def test_post_edit_self_declared_consent_fails_closed_without_pre_edit_ancestry(tmp_path: Path) -> None:
    """Post-edit --recorded-after-edit preserves consented_at vs recorded_at honestly,
    but cannot pass as prior_authorized_standalone without pre-edit Git ancestry."""
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    edit_sha = _commit(
        repo,
        "fix(app): stop background restart",
        {"src/app.py": "def run():\n    return 2\n"},
        role="supervisor",
        model="claude-opus-5-6",
        date_iso="2027-01-02T10:05:00Z",
    )

    # Prior consent was given at 10:00Z, edit committed at 10:05Z, recorded afterwards.
    res = _record_cli(
        repo,
        "--standalone",
        "--recorded-after-edit",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Fix background restart bug outside a milestone",
        "--work-ref", "fix/lmstudio-stays-closed",
        "--approved", "Yes, fix it",
        "--consented-at", "2027-01-02T10:00:00Z",
        "--commits", edit_sha,
        "--prior-consent-evidence", "CEO replied 'Yes, fix it' at 2027-01-02T10:00:00Z before implementation began",
    )
    assert res.returncode == 0, res.stderr
    assert "historical post-edit note only" in res.stdout
    _commit_exceptions(repo, "[exception] standalone prior auth (recorded after edit)", date_iso="2027-01-02T10:10:00Z")

    # Self-declared post-edit consent MUST NOT pass as prior_authorized_standalone
    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "BLOCKED" in guard.stdout
    assert "cannot independently establish prior consent without pre-edit commit ancestry" in guard.stdout
    assert "prior-authorized standalone exception" not in guard.stdout

    # Explicit retrospective acceptance (--found-late --approved) lets it release honestly
    # while keeping the --recorded-after-edit historical note intact.
    retro = _record_cli(
        repo,
        "--found-late",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Post-edit record cannot prove prior timing in Git history; accepted retrospectively",
        "--approved", "Accepted for release",
    )
    assert retro.returncode == 0, retro.stderr
    _commit_exceptions(repo, "[exception] retrospective acceptance for post-edit commit", date_iso="2027-01-02T10:15:00Z")

    guard2 = _run_guard(repo, f"{base}..HEAD")
    assert guard2.returncode == 0, guard2.stdout + guard2.stderr
    assert "retrospectively accepted breach" in guard2.stdout
    assert "prior-authorized standalone exception" not in guard2.stdout


def test_existing_valid_milestone_authorization_still_passes(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    # Open milestone v2
    _commit(
        repo,
        "[refreeze v2] spec v2",
        {
            "scripts/.approved/VERSION": "2\n",
            "scripts/.approved/ERD-DELTA.md": "# v2\n",
            "tests/test_app.py": "def test_ok():\n    assert True\n",
        },
        role="tpm",
        model="claude-opus-5-6",
        date_iso="2027-01-02T11:00:00Z",
    )
    # Traditional milestone prior authorization (no --standalone)
    res = _record_cli(
        repo,
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Hotfix during v2 milestone",
        "--approved", "Yes, edit src/app.py in v2",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, "[exception] approved by the CEO: direct-change src/app.py", date_iso="2027-01-02T11:01:00Z")

    assert "src/app.py" in role_exceptions.approved_files(repo, "direct-change")

    _commit(
        repo,
        "fix(v2): authorized milestone direct edit",
        {"src/app.py": "def run():\n    return 99\n"},
        role="supervisor",
        model="claude-opus-5-6",
        date_iso="2027-01-02T11:02:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 0, guard.stdout + guard.stderr
    assert "BLOCKED" not in guard.stdout


def test_existing_valid_retrospective_acceptance_still_works(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    _commit(
        repo,
        "fix(app): unapproved direct edit later accepted",
        {"src/app.py": "def run():\n    return 3\n"},
        role="supervisor",
        model="claude-opus-5-6",
        date_iso="2027-01-02T10:05:00Z",
    )

    res = _record_cli(
        repo,
        "--found-late",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Edited without prior approval, disclosed afterwards",
        "--approved", "Accepted after the fact",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, "[exception] breach found late: direct-change src/app.py", date_iso="2027-01-02T10:10:00Z")

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 0, guard.stdout + guard.stderr
    assert "retrospectively accepted breach" in guard.stdout
    assert "prior-authorized standalone exception" not in guard.stdout


def test_normal_coder_and_pipeline_operations_unaffected(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    _commit(
        repo,
        "[task T1] attempt 1",
        {"src/app.py": "def run():\n    return 4\n"},
        role="coder",
        model="qwen3-coder",
        date_iso="2027-01-02T10:05:00Z",
    )
    _commit(
        repo,
        "[restore] rejected T1",
        {"src/app.py": "def run():\n    return 1\n"},
        role="pipeline",
        date_iso="2027-01-02T10:06:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 0, guard.stdout + guard.stderr
    assert "BLOCKED" not in guard.stdout


def test_standalone_authorization_does_not_contaminate_milestone_reports(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Standalone hotfix outside milestones",
        "--work-ref", "fix/standalone",
        "--approved", "Yes, standalone hotfix approved",
    )
    assert res.returncode == 0, res.stderr
    auth_commit = _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    # Must not appear in approved_files for next milestone
    assert role_exceptions.approved_files(repo, "direct-change") == set()
    # Must not appear in v1 or v2 milestone exception lists
    assert metrics.exceptions_of(repo, 0, 1, "HEAD") == []
    assert metrics.exceptions_of(repo, 1, 2, "HEAD") == []
    # Adding a standalone row must not mark v1 as touched for re-audit
    assert adherence_audit.touched(repo, f"{auth_commit}^", auth_commit, {1}) == set()


def test_five_classifications_are_distinct() -> None:
    assert role_exceptions.CLASSIFICATIONS == (
        "normal_coder",
        "prior_authorized_milestone",
        "prior_authorized_standalone",
        "retrospectively_accepted_breach",
        "unapproved_breach",
    )


# ---------------------------------------------------------------------------
# NEGATIVE TESTS
# ---------------------------------------------------------------------------

def test_unauthorized_direct_edit_fails_guard(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    _commit(
        repo,
        "fix(app): unapproved direct edit",
        {"src/app.py": "def run():\n    return 5\n"},
        role="supervisor",
        model="claude-opus-5-6",
        date_iso="2027-01-02T10:05:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "BLOCKED" in guard.stdout


def test_wrong_actor_fails_guard(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Standalone fix by Claude",
        "--work-ref", "fix/actor-check",
        "--approved", "Yes, Claude may fix it",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    # Different model commits the edit
    _commit(
        repo,
        "fix(app): edited by wrong model",
        {"src/app.py": "def run():\n    return 6\n"},
        role="supervisor",
        model="other-model-9",
        work="fix/actor-check",
        date_iso="2027-01-02T10:05:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "actor mismatch" in guard.stdout


def test_generic_role_actor_fails_closed(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    # CLI must reject generic role without specific actor/model/email
    for generic in ("supervisor", "human", "agent", "tpm"):
        res = _record_cli(
            repo,
            "--standalone",
            "--kind", "direct-change",
            "--files", "src/app.py",
            "--by", generic,
            "--why", "Generic role attempt",
            "--work-ref", "fix/generic-role",
            "--approved", "Yes, fix it directly",
        )
        assert res.returncode != 0
        assert "generic role" in res.stderr

    # Hand-crafted row with generic role must also fail closed in guard
    row = {
        "date": "2027-01-02",
        "spec": 0,
        "after": 1,
        "scope": "standalone",
        "auth_id": "abcdef012345",
        "repo": "org/demo-app",
        "repo_root": base,
        "base": base,
        "kind": "direct-change",
        "files": ["src/app.py"],
        "by": "supervisor",
        "why": "Hand-crafted generic role row",
        "work": "fix/generic-role",
        "approved": "Yes, fix it directly",
        "consented_at": "2027-01-02T10:00:00Z",
        "recorded_at": "2027-01-02T10:00:00Z",
        "found_late": False,
    }
    (repo / ".pipeline-exceptions.jsonl").write_text(json.dumps(row) + "\n")
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")
    _commit(
        repo,
        "fix(app): commit with only Swbp-Role",
        {"src/app.py": "def run():\n    return 60\n"},
        role="supervisor",
        work="fix/generic-role",
        date_iso="2027-01-02T10:05:00Z",
    )
    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "generic role" in guard.stdout


def test_wrong_repository_fails_guard(tmp_path: Path) -> None:
    repo_a = _init_app(tmp_path, name="repo-a", origin="git@example.local:org/repo-a.git")
    repo_b = _init_app(tmp_path, name="repo-b", origin="git@example.local:org/repo-b.git")
    base_b = _git(repo_b, "rev-parse", "HEAD")

    # Create valid standalone authorization in repo_a
    res = _record_cli(
        repo_a,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Fix in repo A",
        "--work-ref", "fix/repo-a",
        "--approved", "Yes, fix repo A",
    )
    assert res.returncode == 0, res.stderr
    copied_line = (repo_a / ".pipeline-exceptions.jsonl").read_text()

    # Copy that row into repo_b and commit it before editing
    (repo_b / ".pipeline-exceptions.jsonl").write_text(copied_line)
    _commit_exceptions(repo_b, date_iso="2027-01-02T10:00:00Z")
    _commit(
        repo_b,
        "fix(app): replayed auth from repo A",
        {"src/app.py": "def run():\n    return 7\n"},
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/repo-a",
        date_iso="2027-01-02T10:05:00Z",
    )

    guard = _run_guard(repo_b, f"{base_b}..HEAD")
    assert guard.returncode == 1
    assert "repository mismatch" in guard.stdout


def test_additional_unauthorized_files_fail_guard(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Fix only src/app.py",
        "--work-ref", "fix/single-file",
        "--approved", "Yes, fix src/app.py only",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    # Commit touches BOTH src/app.py and unauthorized src/other.py
    _commit(
        repo,
        "fix(app): sneaks in extra file",
        {
            "src/app.py": "def run():\n    return 8\n",
            "src/other.py": "def helper():\n    return 999\n",
        },
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/single-file",
        date_iso="2027-01-02T10:05:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "unauthorized file(s) outside scope: src/other.py" in guard.stdout


def test_unrelated_work_same_file_same_actor_fails_guard(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Fix specific bug A",
        "--work-ref", "fix/bug-a",
        "--approved", "Yes, fix bug A only",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    # Same actor edits same file WITHOUT matching Swbp-Auth / Swbp-Work trailer
    _commit(
        repo,
        "refactor(app): unrelated cleanup on same file",
        {"src/app.py": "def run():\n    return 88\n"},
        role="supervisor",
        model="claude-opus-5-6",
        date_iso="2027-01-02T10:05:00Z",
    )
    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "work binding trailer" in guard.stdout

    # Same actor edits same file with a DIFFERENT Swbp-Work trailer
    _commit(
        repo,
        "feat(app): unrelated bug B",
        {"src/app.py": "def run():\n    return 89\n"},
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/bug-b",
        date_iso="2027-01-02T10:06:00Z",
    )
    guard2 = _run_guard(repo, f"{base}..HEAD")
    assert guard2.returncode == 1
    assert "does not match" in guard2.stdout


def test_reuse_for_unrelated_work_fails_guard(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "One-time fix to src/app.py",
        "--work-ref", "fix/one-time",
        "--approved", "Yes, fix that bug once",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    # First commit consumes the standalone authorization
    _commit(
        repo,
        "fix(app): authorized first fix",
        {"src/app.py": "def run():\n    return 9\n"},
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/one-time",
        date_iso="2027-01-02T10:05:00Z",
    )
    assert _run_guard(repo, f"{base}..HEAD").returncode == 0

    # Second commit tries to reuse the same standalone authorization even with the same trailer
    _commit(
        repo,
        "feat(app): unrelated follow-up piggybacking on old auth",
        {"src/app.py": "def run():\n    return 10\n"},
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/one-time",
        date_iso="2027-01-02T10:10:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "already consumed" in guard.stdout


def test_cross_pr_authorization_reuse_fails_with_new_audit_range(tmp_path: Path) -> None:
    """An authorization consumed in merged PR #1 cannot be reused in PR #2 audited over main..PR2."""
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Single-use fix in PR #1",
        "--work-ref", "fix/pr1-only",
        "--approved", "Yes, fix it in PR #1",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    # PR #1 consumes the authorization and merges to main
    pr1_head = _commit(
        repo,
        "fix(app): PR #1 authorized edit",
        {"src/app.py": "def run():\n    return 101\n"},
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/pr1-only",
        date_iso="2027-01-02T10:05:00Z",
    )
    assert _run_guard(repo, f"{base}..{pr1_head}").returncode == 0

    # PR #2 starts from merged main (pr1_head) and tries to reuse the same authorization
    pr2_head = _commit(
        repo,
        "fix(app): PR #2 attempts to reuse PR #1 auth",
        {"src/app.py": "def run():\n    return 102\n"},
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/pr1-only",
        date_iso="2027-01-02T11:00:00Z",
    )

    # Fresh audit invocation covering ONLY pr1_head..pr2_head MUST still fail
    guard_pr2 = _run_guard(repo, f"{pr1_head}..{pr2_head}")
    assert guard_pr2.returncode == 1
    assert "already consumed" in guard_pr2.stdout


def test_modifying_existing_auth_record_to_expand_scope_fails_guard(tmp_path: Path) -> None:
    """Editing an existing standalone row to widen files while keeping auth_id must be rejected."""
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Fix only src/app.py",
        "--work-ref", "fix/immutable",
        "--approved", "Yes, fix src/app.py only",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    # Tamper with the existing record in a later commit to add src/other.py while keeping auth_id
    row = json.loads((repo / ".pipeline-exceptions.jsonl").read_text().strip())
    row["files"] = ["src/app.py", "src/other.py"]
    (repo / ".pipeline-exceptions.jsonl").write_text(json.dumps(row) + "\n")
    _commit_exceptions(repo, "[exception] tampered scope expansion", date_iso="2027-01-02T10:02:00Z")

    _commit(
        repo,
        "fix(app): uses tampered expanded scope",
        {
            "src/app.py": "def run():\n    return 201\n",
            "src/other.py": "def helper():\n    return 202\n",
        },
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/immutable",
        date_iso="2027-01-02T10:05:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "modified after introduction" in guard.stdout


@pytest.mark.parametrize("bad_args", [
    ["--approved", ""],
    ["--approved", "yes"],
    ["--by", "*"],
    ["--by", "anyone"],
    ["--by", "supervisor"],
    ["--files", "src/"],
    ["--files", "src/*.py"],
    ["--consented-at", "2027-01-02"],  # date-only without time/TZ
    ["--consented-at", "not-a-timestamp"],
])
def test_missing_or_malformed_consent_and_scope_rejected_by_cli(tmp_path: Path, bad_args: list[str]) -> None:
    repo = _init_app(tmp_path)
    base_args = {
        "--kind": "direct-change",
        "--files": "src/app.py",
        "--by": "supervisor, claude-opus-5-6",
        "--why": "Test validation",
        "--approved": "Yes, fix it directly",
    }
    overrides = dict(zip(bad_args[0::2], bad_args[1::2]))
    base_args.update(overrides)
    argv = ["--standalone"]
    for k, v in base_args.items():
        argv.extend([k, v])
    res = _record_cli(repo, *argv)
    assert res.returncode != 0


def test_post_edit_without_sufficient_evidence_cannot_masquerade(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    edit_sha = _commit(
        repo,
        "fix(app): direct edit before any record",
        {"src/app.py": "def run():\n    return 11\n"},
        role="supervisor",
        model="claude-opus-5-6",
        date_iso="2027-01-02T10:05:00Z",
    )

    # Case 1: CLI rejects --recorded-after-edit without --prior-consent-evidence
    res_no_ev = _record_cli(
        repo,
        "--standalone",
        "--recorded-after-edit",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Fix bug",
        "--approved", "Yes, fix it",
        "--consented-at", "2027-01-02T10:00:00Z",
        "--commits", edit_sha,
    )
    assert res_no_ev.returncode != 0
    assert "prior_consent_evidence" in res_no_ev.stderr

    # Case 2: CLI rejects consented_at AFTER the edit commit timestamp
    res_late_ts = _record_cli(
        repo,
        "--standalone",
        "--recorded-after-edit",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Fix bug",
        "--approved", "Yes, fix it",
        "--consented-at", "2027-01-02T10:06:00Z",
        "--commits", edit_sha,
        "--prior-consent-evidence", "Attempted backdate after commit time",
    )
    assert res_late_ts.returncode != 0
    assert "consented_at" in res_late_ts.stderr

    # Case 3: Plain --standalone recorded AFTER edit without --recorded-after-edit fails guard
    res_plain = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Added after edit without evidence",
        "--approved", "Yes, fix it",
    )
    assert res_plain.returncode == 0, res_plain.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:10:00Z")

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "BLOCKED" in guard.stdout


def test_same_commit_self_approval_fails_guard(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Self-approved in same commit",
        "--work-ref", "fix/self-approve",
        "--approved", "Yes, fix it directly",
    )
    assert res.returncode == 0, res.stderr
    row_text = (repo / ".pipeline-exceptions.jsonl").read_text()

    # Commit code edit AND exception row together in one commit
    _commit(
        repo,
        "fix(app): bundled self-approval",
        {
            "src/app.py": "def run():\n    return 12\n",
            ".pipeline-exceptions.jsonl": row_text,
        },
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/self-approve",
        date_iso="2027-01-02T10:05:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "same-commit self-approval" in guard.stdout


def test_standalone_approval_cannot_authorize_subsequent_milestone(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    res = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Standalone fix before v2",
        "--work-ref", "fix/pre-v2",
        "--approved", "Yes, fix it outside a milestone",
    )
    assert res.returncode == 0, res.stderr
    _commit_exceptions(repo, date_iso="2027-01-02T10:00:00Z")

    # Start milestone v2
    _commit(
        repo,
        "[refreeze v2] spec v2",
        {
            "scripts/.approved/VERSION": "2\n",
            "scripts/.approved/ERD-DELTA.md": "# v2\n",
            "tests/test_app.py": "def test_ok():\n    assert True\n",
        },
        role="tpm",
        model="claude-opus-5-6",
        date_iso="2027-01-02T11:00:00Z",
    )

    # CLI must refuse --standalone while a milestone is open
    res_open = _record_cli(
        repo,
        "--standalone",
        "--kind", "direct-change",
        "--files", "src/app.py",
        "--by", "supervisor, claude-opus-5-6",
        "--why", "Should fail during open milestone",
        "--approved", "Yes, fix it",
    )
    assert res_open.returncode != 0
    assert "outside an open milestone" in res_open.stderr

    # Direct edit inside milestone v2 must NOT be authorized by the earlier standalone row
    _commit(
        repo,
        "fix(v2): tries to use earlier standalone auth",
        {"src/app.py": "def run():\n    return 13\n"},
        role="supervisor",
        model="claude-opus-5-6",
        work="fix/pre-v2",
        date_iso="2027-01-02T11:05:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "BLOCKED" in guard.stdout


def test_legacy_unscoped_vortex_style_row_cannot_pass_as_standalone(tmp_path: Path) -> None:
    """Reproduces the exact Vortex pattern: untrailered commit + legacy non-standalone row."""
    repo = _init_app(tmp_path, name="vortex", origin="git@example.local:developer-learner/vortex.git")
    base = _git(repo, "rev-parse", "HEAD")

    _commit(
        repo,
        "fix(discovery): a model scan no longer starts a closed LM Studio",
        {"src/app.py": "def run():\n    return 14\n"},
        author_name="Arc Elixir",
        author_email="developer.learner@outlook.com",
        date_iso="2027-01-02T15:09:49+05:30",
    )
    legacy_row = {
        "date": "2027-01-02",
        "spec": 1,
        "after": 1,
        "kind": "direct-change",
        "files": ["src/app.py"],
        "by": "supervisor, claude-opus-5-6",
        "why": "Small direct fix outside a milestone",
        "approved": "Yes, fix it",
        "found_late": False,
    }
    (repo / ".pipeline-exceptions.jsonl").write_text(json.dumps(legacy_row) + "\n")
    _commit_exceptions(repo, "[exception] approved by the CEO: direct-change src/app.py", date_iso="2027-01-02T15:10:48+05:30")

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "BLOCKED" in guard.stdout


def test_existing_role_integrity_violations_remain_detectable(tmp_path: Path) -> None:
    repo = _init_app(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    _commit(
        repo,
        "[refreeze v2] spec v2",
        {
            "scripts/.approved/VERSION": "2\n",
            "scripts/.approved/ERD-DELTA.md": "# v2\n",
            "tests/test_app.py": "def test_ok():\n    assert True\n",
        },
        role="tpm",
        model="claude-opus-5-6",
        date_iso="2027-01-02T11:00:00Z",
    )
    _commit(
        repo,
        "fix(v2): unapproved hand edit inside milestone",
        {"src/app.py": "def run():\n    return 15\n"},
        role="human",
        date_iso="2027-01-02T11:05:00Z",
    )

    guard = _run_guard(repo, f"{base}..HEAD")
    assert guard.returncode == 1
    assert "BLOCKED v2" in guard.stdout
