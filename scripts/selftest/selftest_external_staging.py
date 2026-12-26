"""Staging outside the repository, and the kind of a freeze (#28, D-283, D-286)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from selftest_gates import freezable_repo  # noqa: F401  (a fixture)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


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


@pytest.mark.parametrize("name", ["tests/._test_delta.py", "prototype/._index.html", ".DS_Store"])
def test_macos_side_files_are_named_before_any_gate_reads_them(freezable_repo, name):  # noqa: F811
    """D-301: a binary ._test_x.py crashed four gates with a decoding error and no file name."""
    stray = freezable_repo / "scripts/.approved/incoming" / name
    stray.parent.mkdir(exist_ok=True)
    stray.write_bytes(b"\x00\x05\x16\x07\xa3")
    r = _refreeze(freezable_repo, "scripts/.approved/incoming")
    said = r.stdout + r.stderr
    assert r.returncode != 0 and name in said and "macOS side files" in said
    assert "Traceback" not in said
    assert (freezable_repo / "scripts/.approved/VERSION").read_text() == "1\n"


def test_a_dirty_frozen_lane_names_the_file(freezable_repo):  # noqa: F811
    """D-301: the refusal said the lane was dirty, not what was dirty."""
    (freezable_repo / "scripts/.approved/left-over.txt").write_text("x")
    r = _refreeze(freezable_repo, "scripts/.approved/incoming")
    assert r.returncode != 0
    assert "frozen lane is dirty" in r.stderr and "scripts/.approved/left-over.txt" in r.stderr
