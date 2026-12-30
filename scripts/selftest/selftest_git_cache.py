"""Reused git reads inside one finish step (authorship.run_git).

A read is reused only when it names fixed objects by full id. These tests pin
three things: which reads count as fixed, that nothing which can move is ever
reused, and that the finish steps give exactly the same answers and files with
and without reuse.
"""
import os
import shutil
import subprocess
import sys

import pytest

from selftest_gates import SCRIPTS
from selftest_lifecycle import released, shared  # noqa: F401
import authorship

S = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize("args,fixed", [
    (("log", "--format=%H %s", S), True),
    (("log", "-1", "--format=%s", S + "^"), True),
    (("log", "--first-parent", "--format=%H %s", "-E", r"--grep=^\[success\] spec v[0-9]", S + "^"), True),
    (("log", S + ".." + S), True),
    (("show", S + ":src/app.py"), True),
    (("cat-file", "blob", S), True),
    (("ls-tree", "--full-tree", S, "--", "scripts/.approved/VERSION"), True),
    (("rev-parse", "--verify", "--quiet", S + "^{commit}"), True),
    (("merge-base", "--is-ancestor", S, S), True),
    (("log", "HEAD"), False),
    (("log", "main"), False),
    (("rev-parse", "HEAD"), False),
    (("log", S[:7]), False),                 # an abbreviation can become ambiguous
    (("log", "--all"), False),
    (("log", "--since=2.weeks", S), False),  # depends on the clock
    (("log", "--format=%cr", S), False),
    (("log", "-n", "1", S), False),          # an option value that is not an id: not reused
    (("status", "--porcelain"), False),
    (("diff", S), False),                    # compares with the working tree
    (("write-tree",), False),
    (("commit-tree", S, "-m", "x"), False),
])
def test_only_reads_of_fixed_objects_are_reused(args, fixed):
    assert authorship._immutable(args) is fixed


def _repo(path):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q", str(path)], check=True)

    def commit(text):
        (path / "f.txt").write_text(text)
        subprocess.run(["git", "-C", str(path), "add", "f.txt"], check=True, env=env)
        subprocess.run(["git", "-C", str(path), "commit", "-qm", text], check=True, env=env)
        return authorship.git(path, "rev-parse", "HEAD").strip()
    return commit


def test_moving_names_and_the_working_tree_are_read_again(tmp_path, monkeypatch):
    monkeypatch.delenv("SWBP_GIT_CACHE", raising=False)
    commit = _repo(tmp_path)
    first = commit("one")
    assert authorship.git(tmp_path, "log", "-1", "--format=%s", "HEAD").strip() == "one"
    second = commit("two")
    assert authorship.git(tmp_path, "log", "-1", "--format=%s", "HEAD").strip() == "two"
    assert authorship.git(tmp_path, "log", "-1", "--format=%s", first).strip() == "one"
    assert authorship.git(tmp_path, "log", "-1", "--format=%s", second).strip() == "two"
    (tmp_path / "f.txt").write_text("three")
    assert "f.txt" in authorship.git(tmp_path, "status", "--porcelain")


def test_a_failed_read_is_not_kept(tmp_path, monkeypatch):
    """An id that does not exist yet must not stay missing once it does."""
    monkeypatch.delenv("SWBP_GIT_CACHE", raising=False)
    commit = _repo(tmp_path)
    commit("one")
    blob = subprocess.run(["git", "-C", str(tmp_path), "hash-object", "--stdin"], input="later\n",
                          capture_output=True, text=True, check=True).stdout.strip()
    assert authorship.run_git(tmp_path, "cat-file", "blob", blob, text=True).returncode != 0
    subprocess.run(["git", "-C", str(tmp_path), "hash-object", "-w", "--stdin"], input="later\n",
                   capture_output=True, text=True, check=True)
    assert authorship.run_git(tmp_path, "cat-file", "blob", blob, text=True).stdout == "later\n"


def test_reuse_is_keyed_by_repository(tmp_path, monkeypatch):
    monkeypatch.delenv("SWBP_GIT_CACHE", raising=False)
    a, b = tmp_path / "a", tmp_path / "b"
    sha_a = _repo(a)("same")
    _repo(b)("other")
    assert authorship.run_git(a, "cat-file", "-t", sha_a, text=True).stdout.strip() == "commit"
    assert authorship.run_git(b, "cat-file", "-t", sha_a, text=True).returncode != 0


FINISH_STEPS = [
    ("adherence_audit.py", "--json"),
    ("adherence_audit.py", "--open", "--json"),
    ("adherence_audit.py", "--record-report"),
    ("metrics-report.py", "--milestone", "HEAD"),
    ("metrics-report.py", "--assessment"),
]


@pytest.mark.parametrize("step", FINISH_STEPS, ids=lambda s: " ".join(s))
def test_finish_steps_answer_the_same_with_and_without_reuse(released, tmp_path, step):  # noqa: F811
    seen = []
    for mode in ("0", "1"):
        copy = tmp_path / f"copy-{mode}"
        shutil.copytree(released.repo, copy, symlinks=True)
        env = {**os.environ, "SWBP_GIT_CACHE": mode}
        done = subprocess.run([sys.executable, str(SCRIPTS / step[0]), *step[1:]], cwd=copy, env=env,
                              capture_output=True, text=True)
        written = {str(p.relative_to(copy)): p.read_bytes() for p in sorted(copy.rglob("*"))
                   if p.is_file() and ".git" not in p.relative_to(copy).parts}
        seen.append((done.returncode, done.stdout, written))
    assert seen[0] == seen[1]
