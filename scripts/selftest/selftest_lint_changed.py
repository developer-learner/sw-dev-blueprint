"""D-74 diff-scoped lint (scripts/lint-changed.py).

The whole-file D-74 gate rejected a correct anchored edit whenever the edited
file carried a pre-existing ("legacy") lint finding on a line the coder never
touched — and under D-59 could not touch. These tests pin the fix: the gate
reports ONLY findings on lines the task changed relative to its baseline, while
still catching anything the coder newly introduces, always flagging syntax
errors, and failing closed on a real ruff error or an uncomputable diff.

Rule 6: this proves the helper's decision logic. That orchestrate.sh feeds it
the pre-task baseline (HEAD at strike 0) is proven by the source wiring, not here.
"""

import os
import shutil
import sys
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "lint-changed.py"

pytestmark = pytest.mark.skipif(
    shutil.which("ruff") is None, reason="D-74 gate requires ruff; not installed here"
)


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )


def _repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    return tmp_path


def _commit(repo, path, body):
    (repo / path).write_text(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "x")
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _run(repo, path, baseline):
    return subprocess.run(
        ["python3", str(SCRIPT), path, baseline],
        cwd=str(repo),
        capture_output=True,
        text=True,
    )


def test_legacy_finding_grandfathered(tmp_path):
    """A pre-existing unused import survives an unrelated clean edit."""
    repo = _repo(tmp_path)
    base = _commit(repo, "m.py", "import os\n\n\ndef a():\n    return 1\n")
    # Append a clean function; the legacy `import os` line is untouched.
    (repo / "m.py").write_text("import os\n\n\ndef a():\n    return 1\n\n\ndef b():\n    return 2\n")
    r = _run(repo, "m.py", base)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == ""


def test_new_finding_on_changed_line_flagged(tmp_path):
    """A violation the edit introduces is reported."""
    repo = _repo(tmp_path)
    base = _commit(repo, "m.py", "def a():\n    return 1\n")
    (repo / "m.py").write_text("import sys\n\n\ndef a():\n    return 1\n")  # new unused import
    r = _run(repo, "m.py", base)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "F401" in r.stdout
    assert "sys" in r.stdout


def test_legacy_kept_new_flagged_together(tmp_path):
    """Only the newly-introduced finding is reported; the legacy one is not."""
    repo = _repo(tmp_path)
    base = _commit(repo, "m.py", "import os\n\n\ndef a():\n    return 1\n")
    # Keep the legacy `import os`; add a second unused import on a new line.
    (repo / "m.py").write_text("import os\nimport sys\n\n\ndef a():\n    return 1\n")
    r = _run(repo, "m.py", base)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "sys" in r.stdout
    assert "os" not in r.stdout  # legacy grandfathered


def test_new_file_whole_file_scope(tmp_path):
    """A file absent at baseline is entirely in scope (all of it is the coder's).

    Orchestrate commits the coder's file before this gate runs, so a created
    file is tracked here too — git diff then shows it wholly added.
    """
    repo = _repo(tmp_path)
    base = _commit(repo, "other.py", "x = 1\n")  # baseline has no m.py
    _commit(repo, "m.py", "import os\n\n\ndef a():\n    return 1\n")
    r = _run(repo, "m.py", base)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "os" in r.stdout


def test_none_baseline_falls_back_whole_file(tmp_path):
    """An unavailable baseline over-reports (fail-strict), never under-reports."""
    repo = _repo(tmp_path)
    _commit(repo, "m.py", "import os\n\n\ndef a():\n    return 1\n")
    r = _run(repo, "m.py", "NONE")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "os" in r.stdout


def test_syntax_error_always_reported(tmp_path):
    """E999 gates regardless of scope — an unparseable file cannot be graded."""
    repo = _repo(tmp_path)
    base = _commit(repo, "m.py", "def a():\n    return 1\n")
    (repo / "m.py").write_text("def a(:\n    return 1\n")  # syntax error
    r = _run(repo, "m.py", base)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "invalid-syntax" in r.stdout  # ruff >= 0.9; older ruff emits E999


def test_clean_change_passes(tmp_path):
    """A clean edit on changed lines yields no findings."""
    repo = _repo(tmp_path)
    base = _commit(repo, "m.py", "def a():\n    return 1\n")
    (repo / "m.py").write_text("def a():\n    return 1\n\n\ndef b():\n    return 2\n")
    r = _run(repo, "m.py", base)
    assert r.returncode == 0, r.stdout + r.stderr


def test_unreadable_file_fails_closed(tmp_path):
    """A file ruff cannot read (E902) is always flagged, never a scope-filtered pass."""
    repo = _repo(tmp_path)
    base = _commit(repo, "m.py", "x = 1\n")
    r = _run(repo, "does-not-exist.py", base)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "E902" in r.stdout


def test_ruff_crash_returns_2(tmp_path, monkeypatch):
    """A genuine ruff crash (rc not in {0,1}) fails closed as rc=2, not a silent pass."""
    repo = _repo(tmp_path)
    base = _commit(repo, "m.py", "x = 1\n")
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "ruff").write_text("#!/bin/sh\necho boom >&2\nexit 2\n")
    (shim / "ruff").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}:{__import__('os').environ['PATH']}")
    r = _run(repo, "m.py", base)
    assert r.returncode == 2, r.stdout + r.stderr


def test_block_finding_anchored_above_the_change_is_flagged(tmp_path):
    """I001 anchors at the FIRST line of the import block; the coder's added
    import sits lower in it. The finding's range covers the changed line, so
    it is in scope (vortex v38/v43: start-row-only scoping let it through D-74
    and CI's ruff rejected it)."""
    repo = _repo(tmp_path)
    (repo / "ruff.toml").write_text('[lint]\nselect = ["I"]\n')
    base = _commit(repo, "m.py", "import os\nimport sys\n\nprint(os, sys)\n")
    (repo / "m.py").write_text("import os\nimport sys\nimport abc\n\nprint(os, sys, abc)\n")
    r = _run(repo, "m.py", base)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "I001" in r.stdout


def test_block_finding_untouched_by_the_change_stays_grandfathered(tmp_path):
    """A legacy unsorted import block the edit does not touch stays out of
    scope — range scoping widens only to findings the change overlaps."""
    repo = _repo(tmp_path)
    (repo / "ruff.toml").write_text('[lint]\nselect = ["I"]\n')
    base = _commit(repo, "m.py", "import sys\nimport os\n\n\ndef a():\n    return os, sys\n")
    (repo / "m.py").write_text(
        "import sys\nimport os\n\n\ndef a():\n    return os, sys\n\n\ndef b():\n    return 2\n")
    r = _run(repo, "m.py", base)
    assert r.returncode == 0, r.stdout + r.stderr


def test_pure_deletion_does_not_invent_findings(tmp_path):
    """The rows either side of a pure deletion now count as touched (a seam
    finding there is in scope); a clean deletion must still pass."""
    repo = _repo(tmp_path)
    (repo / "ruff.toml").write_text('[lint]\nselect = ["I"]\n')
    base = _commit(repo, "m.py", "import abc\nimport zlib\nimport os\n\nprint(abc, zlib, os)\n")
    (repo / "m.py").write_text("import abc\nimport os\n\nprint(abc, os)\n")
    r = _run(repo, "m.py", base)
    assert r.returncode == 0, r.stdout + r.stderr


# --- D-208: rules do not drift with the installed ruff version ---------------

FAKE_RUFF = """#!/bin/sh
printf '%s\\n' "$*" >> "$RUFF_ARGS_LOG"
echo '[]'
"""


def _fake_ruff(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "ruff").write_text(FAKE_RUFF)
    (bindir / "ruff").chmod(0o755)
    log = tmp_path / "ruff-args.log"
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "RUFF_ARGS_LOG": str(log)}
    return env, log


def test_no_project_config_pins_the_core_rule_set(tmp_path):
    """Without a project ruff config, ruff's OWN defaults decide — and they
    moved from 59 rules (0.15) to 413 (0.16), so the same file passed on one
    machine and failed on another. The gate pins the canonical core set."""
    (tmp_path / "r").mkdir()
    repo = _repo(tmp_path / "r")
    _commit(repo, "app.py", "x = 1\n")
    env, log = _fake_ruff(tmp_path)
    subprocess.run([sys.executable, str(SCRIPT), "app.py", "NONE"], cwd=repo,
                   capture_output=True, text=True, env=env)
    assert "--isolated --select E4,E7,E9,F" in log.read_text(), log.read_text()


@pytest.mark.parametrize("config", ["ruff.toml", ".ruff.toml", "pyproject.toml"])
def test_project_ruff_config_still_governs(tmp_path, config):
    (tmp_path / "r").mkdir()
    repo = _repo(tmp_path / "r")
    body = '[tool.ruff]\nline-length = 100\n' if config == "pyproject.toml" else "line-length = 100\n"
    _commit(repo, config, body)
    _commit(repo, "app.py", "x = 1\n")
    env, log = _fake_ruff(tmp_path)
    subprocess.run([sys.executable, str(SCRIPT), "app.py", "NONE"], cwd=repo,
                   capture_output=True, text=True, env=env)
    assert "--isolated" not in log.read_text(), log.read_text()


def test_pyproject_without_a_ruff_table_is_not_a_ruff_config(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "pyproject.toml", "[project]\nname = 'x'\n")
    r = subprocess.run([sys.executable, str(SCRIPT), "--rule-args"], cwd=repo,
                       capture_output=True, text=True)
    assert r.stdout.split() == ["--isolated", "--select", "E4,E7,E9,F"], r.stdout


def test_freeze_lint_gate_uses_the_same_rule_choice():
    """refreeze.sh's staged-test lint (D-67) must take its rules from the
    same helper, or the two gates drift apart again."""
    text = (SCRIPT.parent / "refreeze.sh").read_text()
    assert 'lint-changed.py" --rule-args' in text
    assert 'ruff check --no-cache $RUFF_RULE_ARGS "$IN/$f"' in text


def _tidy(repo, path, baseline):
    return subprocess.run(["python3", str(SCRIPT), "--tidy", path, baseline],
                          cwd=str(repo), capture_output=True, text=True)


def test_tidy_removes_unused_imports_and_empty_f_strings(tmp_path):
    """D-304: the fix is mechanical, so it costs no model attempt."""
    repo = _repo(tmp_path)
    base = _commit(repo, "README", "x")
    (repo / "a.py").write_text('import os\nimport sys\n\nprint(f"hello", sys.argv)\n')
    r = _tidy(repo, "a.py", base)
    assert r.returncode == 0 and "F401" in r.stdout and "F541" in r.stdout, (r.stdout, r.stderr)
    assert (repo / "a.py").read_text() == 'import sys\n\nprint("hello", sys.argv)\n'
    assert _run(repo, "a.py", "NONE").returncode == 0


def test_tidy_leaves_every_other_finding_to_the_gate(tmp_path):
    repo = _repo(tmp_path)
    base = _commit(repo, "README", "x")
    body = "def f():\n    unused = 1\n    return missing\n"
    (repo / "a.py").write_text(body)
    r = _tidy(repo, "a.py", base)
    assert r.returncode == 0 and not r.stdout and (repo / "a.py").read_text() == body
    assert _run(repo, "a.py", "NONE").returncode == 1


def test_tidy_never_touches_a_line_the_task_did_not_write(tmp_path):
    repo = _repo(tmp_path)
    base = _commit(repo, "a.py", "import os\n\nx = 1\n")
    body = "import os\nimport sys\n\nx = 1\n"
    (repo / "a.py").write_text(body)
    assert not _tidy(repo, "a.py", base).stdout
    assert (repo / "a.py").read_text() == body


def test_tidy_leaves_package_exports_alone(tmp_path):
    repo = _repo(tmp_path)
    base = _commit(repo, "README", "x")
    (repo / "__init__.py").write_text("from os import path\n")
    assert not _tidy(repo, "__init__.py", base).stdout


def test_tidy_survives_a_file_that_does_not_parse(tmp_path):
    repo = _repo(tmp_path)
    base = _commit(repo, "README", "x")
    (repo / "a.py").write_text("import os\ndef broken(:\n")
    assert _tidy(repo, "a.py", base).returncode == 0
    assert _run(repo, "a.py", "NONE").returncode == 1
