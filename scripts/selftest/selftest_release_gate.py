"""Publication gate (.githooks/pre-push) — A2 / D-168 follow-up.

D-168 shipped a green *release* claim while the full control-plane selftest
suite was red. CI runs that suite only after a push and only once a remote
exists; the pre-push hook makes publication fail-closed instead.

The hook must verify the COMMIT BEING PUSHED, not the working tree — a red SHA
can be pushed while the checkout sits green (`git push origin other:main`).
These tests build a fixture repo with a red commit and a green commit, drive
the hook with a fake, tree-sensitive suite command, and prove the DECISION is
governed by the pushed SHA. Rule 6: the gate's logic is proven here; that it
runs the REAL suite on a real release push is proven by the default command
the hook ships with (test_default_suite_command_is_the_ci_command).
"""

import os
import sys
import shlex
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / ".githooks" / "pre-push"
ZERO = "0" * 40

# Green iff the checked-out tree's `verdict` file says "pass". This makes the
# suite result depend on WHICH tree the hook runs it in.
VERDICT_SUITE = 'test "$(cat verdict)" = pass'


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )


def _commit(repo, verdict):
    (repo / "verdict").write_text(verdict)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", verdict)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _fixture(tmp_path):
    """A repo whose HEAD/working tree is GREEN, with an earlier RED commit."""
    _git(tmp_path, "init", "-q")
    red = _commit(tmp_path, "fail")
    green = _commit(tmp_path, "pass")   # HEAD and working tree are green
    return red, green


def _run(repo, stdin, suite_cmd, protected_ref="refs/heads/main"):
    env = dict(os.environ)
    env["SWBP_RELEASE_SUITE_CMD"] = suite_cmd
    env["SWBP_RELEASE_PROTECTED_REF"] = protected_ref
    return subprocess.run(
        ["bash", str(HOOK), "origin", "file:///tmp/remote.git"],
        cwd=repo, input=stdin, env=env, capture_output=True, text=True,
    )


def _line(sha, remote="refs/heads/main"):
    return f"refs/heads/x {sha} {remote} 0\n"


def test_hook_exists_and_is_executable():
    assert HOOK.is_file(), "release-gate pre-push hook is missing"
    assert os.access(HOOK, os.X_OK), "pre-push hook must be executable"


def test_default_suite_command_is_the_ci_command():
    # The gate must run the SAME suite CI runs; if these drift, a green push
    # can pass a weaker local suite than CI enforces.
    assert "pytest scripts/selftest/selftest_*.py -q" in HOOK.read_text()


def test_push_green_commit_allows(tmp_path):
    _red, green = _fixture(tmp_path)
    r = _run(tmp_path, _line(green), suite_cmd=VERDICT_SUITE)
    assert r.returncode == 0, r.stderr


def test_push_red_commit_blocks_even_though_worktree_is_green(tmp_path):
    # THE bypass: working tree/HEAD is green, but the pushed SHA is red.
    red, _green = _fixture(tmp_path)
    r = _run(tmp_path, _line(red), suite_cmd=VERDICT_SUITE)
    assert r.returncode != 0, "the RED pushed commit must block, not the green tree"
    assert "REFUSED" in r.stderr
    assert red[:12] in r.stderr, "the message should name the commit under test"


def test_suite_result_governs_regardless_of_tree(tmp_path):
    _red, green = _fixture(tmp_path)
    assert _run(tmp_path, _line(green), suite_cmd="true").returncode == 0
    assert _run(tmp_path, _line(green), suite_cmd="false").returncode != 0


def test_non_main_push_does_not_run_the_suite(tmp_path):
    _red, green = _fixture(tmp_path)
    sentinel = tmp_path / "suite_ran"
    r = _run(
        tmp_path, _line(green, remote="refs/heads/feature"),
        suite_cmd=f"touch {sentinel}; false",
    )
    assert r.returncode == 0, "a non-release push must pass without gating"
    assert not sentinel.exists(), "the suite must not run for a non-release push"


def test_unrunnable_suite_fails_closed(tmp_path):
    _red, green = _fixture(tmp_path)
    r = _run(tmp_path, _line(green), suite_cmd="swbp-nonexistent-suite-binary-xyz")
    assert r.returncode != 0, "a suite that cannot run must fail closed (block)"


def test_uncheckoutable_sha_fails_closed(tmp_path):
    _fixture(tmp_path)
    r = _run(tmp_path, _line("deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"), suite_cmd="true")
    assert r.returncode != 0, "a SHA that cannot be checked out must fail closed"


def test_branch_deletion_is_not_gated(tmp_path):
    _fixture(tmp_path)
    sentinel = tmp_path / "suite_ran"
    r = _run(tmp_path, f"(delete) {ZERO} refs/heads/main 0\n", suite_cmd=f"touch {sentinel}; false")
    assert r.returncode == 0, "a branch deletion publishes nothing to verify"
    assert not sentinel.exists()


def test_mixed_push_gates_on_the_main_ref(tmp_path):
    _red, green = _fixture(tmp_path)
    stdin = _line(green, remote="refs/heads/feature") + _line(green)
    r = _run(tmp_path, stdin, suite_cmd="false")
    assert r.returncode != 0, "any ref advancing main triggers the gate"
    assert "REFUSED" in r.stderr




# --- The suite cannot reach the repository being pushed (D-168, 2026-12-29) ---

def _state(root):
    """Every file under `root`, the .git folder and its objects too, with what is in it."""
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# What a self-test does in a folder it has just made, and what one could do in the tree it runs in.
FIXTURE_REPO = ('cd "$(mktemp -d "$TMPDIR/made.XXXXXX")" && git init -q -b main . && git config user.name fixture'
                ' && echo x > made && git add -A && git -c user.email=t@t commit -q -m made'
                ' && git branch made-by-a-test && git rev-parse --show-toplevel | grep -q "/made[.]"')
IN_ITS_TREE = ('git config user.name fixture && git config core.hooksPath elsewhere && git branch made-by-a-test'
               ' && git update-ref refs/heads/main HEAD && echo x > made && git add -A'
               ' && git -c user.email=t@t commit -q -m made && git tag made && git stash list'
               ' && echo x > "$(git rev-parse --git-common-dir)/hooks/post-commit" && ! git push -q origin HEAD:refs/heads/made')


def _linked(tmp_path):
    """A repository with a linked worktree, and a remote both can push to."""
    main, linked = tmp_path / "main", tmp_path / "linked"
    main.mkdir()
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "remote")], check=True)
    red, green = _fixture(main)
    _git(main, "config", "user.name", "owner")
    _git(main, "remote", "add", "origin", str(tmp_path / "remote"))
    _git(main, "worktree", "add", "-q", "-b", "side", str(linked), green)
    return main, linked, red, green


@pytest.mark.parametrize("suite", [FIXTURE_REPO, IN_ITS_TREE], ids=["a repository of its own", "the tree it runs in"])
@pytest.mark.parametrize("start", ["main", "linked"])
def test_the_suite_cannot_change_the_repository_being_pushed(tmp_path, monkeypatch, start, suite):
    main, linked, _red, green = _linked(tmp_path)
    folder = {"main": main, "linked": linked}[start]
    (tmp_path / "tmp").mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    if start == "linked":    # as git hands it to a hook there
        monkeypatch.setenv("GIT_DIR", _git(linked, "rev-parse", "--absolute-git-dir").stdout.strip())
    before = _state(main), _state(linked), _state(tmp_path / "remote")
    r = _run(folder, _line(green), suite_cmd=suite)
    assert r.returncode == 0, r.stderr
    assert (_state(main), _state(linked), _state(tmp_path / "remote")) == before
    assert not list((tmp_path / "tmp").glob("release-gate.*")), "the copy has to be cleaned up"


@pytest.mark.parametrize("start", ["main", "linked"])
def test_a_real_push_tests_its_own_commit_and_leaves_the_repository_alone(tmp_path, monkeypatch, start):
    """Through git itself, so with everything that git sets for a hook."""
    main, linked, red, green = _linked(tmp_path)
    folder = {"main": main, "linked": linked}[start]
    _git(main, "config", "core.hooksPath", str(HOOK.parent))
    (tmp_path / "tmp").mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))

    def settings():
        return ((main / ".git" / "config").read_bytes(), _git(main, "for-each-ref", "refs/heads", "refs/tags").stdout,
                _git(folder, "status", "--porcelain").stdout, _git(folder, "ls-files", "-s").stdout)

    def push(sha, suite):
        return subprocess.run(["git", "push", "-q", "origin", f"{sha}:refs/heads/main"], cwd=folder, capture_output=True, text=True,
                              env={**os.environ, "SWBP_RELEASE_SUITE_CMD": suite})

    before = settings()
    exact = f'test "$(git rev-parse HEAD)" = {red} && test -z "$(git status --porcelain)" && {VERDICT_SUITE}'
    assert push(red, exact).returncode != 0, "the red commit was pushed from a green folder"
    assert push(red, exact.replace("= pass", "= fail")).returncode == 0, "it was not the pushed commit that was tested"
    assert push(green, f"{FIXTURE_REPO} && cd - >/dev/null && {VERDICT_SUITE}").returncode == 0
    assert settings() == before


def test_the_suite_gets_no_git_variables(tmp_path, monkeypatch):
    main, linked, _red, green = _linked(tmp_path)
    monkeypatch.setenv("GIT_DIR", _git(linked, "rev-parse", "--absolute-git-dir").stdout.strip())
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "index"))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'user.name'='someone'")
    names = "|".join(subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True).stdout.split())
    assert "GIT_DIR" in names and "GIT_COMMON_DIR" in names
    r = _run(linked, _line(green), suite_cmd=f"! env | grep -E '^({names})='")
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("inside", [False, True], ids=["in no repository", "inside another one"])
def test_a_repository_found_only_through_a_git_variable_is_refused(tmp_path, monkeypatch, inside):
    """Without the variable the hook would check whatever repository the folder happens to be in."""
    main, _linked_, _red, green = _linked(tmp_path)
    if inside:    # and that one holds the commit too
        subprocess.run(["git", "clone", "-q", str(main), str(tmp_path / "other")], check=True)
    bare = tmp_path / "other" / "bare-folder"
    bare.mkdir(parents=True)
    monkeypatch.setenv("GIT_DIR", str(main / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(bare))
    r = _run(bare, _line(green), suite_cmd="true")
    assert r.returncode != 0 and "REFUSED" in r.stderr
    assert _run(bare, _line(green, remote="refs/heads/feature"), suite_cmd="false").returncode == 0


def test_a_shallow_repository_can_still_be_checked(tmp_path):
    main, _linked_, _red, green = _linked(tmp_path)
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{main}", str(tmp_path / "shallow")], check=True)
    r = _run(tmp_path / "shallow", _line(green), suite_cmd=f"git log --oneline | grep -c . | grep -qx 1 && {VERDICT_SUITE}")
    assert r.returncode == 0, r.stderr


def test_suite_does_not_need_pytest_in_the_hosts_default_python(tmp_path):
    """2026-12-17: Homebrew moved `python3` to a version without pytest. The
    suite itself ran, but its sandbox stand-ins called bare `python3 -m
    pytest`, so the gate refused every push of a healthy commit."""
    shim = tmp_path / "python3"
    shim.write_text('#!/bin/sh\ncase " $* " in *" -m pytest "*) echo "No module named pytest" >&2; exit 1;; esac\n'
                    f'exec {shlex.quote(sys.executable)} "$@"\n')
    shim.chmod(0o755)
    here = Path(__file__).parent
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         str(here / "selftest_flake_real_runs.py"), str(here / "selftest_readiness.py"),
         "-k", "genuine_flake or critical_probe or mutation_isolation or survived_mutation"],
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:]
    assert "8 passed" in r.stdout, r.stdout[-300:]
