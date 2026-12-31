"""D-344: the push check runs mypy only on Python it would check.

`.githooks/pre-push` (app mode) ran `mypy --explicit-package-bases src/`
whenever mypy was installed. mypy exits 2 on a src/ with no .py or .pyi file,
so every push of a JavaScript-only app was refused on any machine with mypy,
while CI (no mypy) skipped the step and stayed green. The hook now asks first
whether src/ holds, at any depth, a file mypy would collect, and skips mypy
with a note only when it does not. Python and mixed apps are checked as before.

The hook's own static-check block is extracted and run, so these tests follow
the code that ships. A stub mypy (always present) shows when mypy is and is not
called; real mypy, where installed, shows that genuine type errors still refuse
the push.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / ".githooks" / "pre-push"
REAL_MYPY = shutil.which("mypy")
needs_mypy = pytest.mark.skipif(REAL_MYPY is None, reason="mypy is not installed")

GOOD = "def add(a: int, b: int) -> int:\n    return a + b\n"
BAD = "def add(a: int, b: int) -> int:\n    return str(a + b)\n"
JS = "export function add(a, b) { return a + b }\n"


def _static_block():
    text = HOOK.read_text()
    fn = re.search(r"^has_python_source\(\) \{.*?^\}\n", text, re.M | re.S).group(0)
    start = text.index('  if [ -d "$TMPTREE/src" ]; then\n    for tool in')
    end = text.index("\n  fi\n", start) + len("\n  fi\n")
    return fn, text[start:end]


def _tree(root, files):
    tree = root / "tree"
    for rel, body in files.items():
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(body)
    return tree


def _bin(root, mypy):
    """A PATH dir with a quiet ruff and the mypy under test: 'stub' records
    each call and fails when a checked file holds 'str(', 'real' is the
    installed mypy, None leaves mypy out."""
    b = root / "bin"
    b.mkdir()
    (b / "ruff").write_text("#!/bin/sh\nexit 0\n")
    if mypy == "stub":
        (b / "mypy").write_text(
            "#!/bin/sh\necho called >> \"$MYPY_LOG\"\n"
            "if grep -Rq 'str(' src --include='*.py'; then echo 'src/x.py: error: Incompatible return value'; exit 1; fi\n"
            "echo 'Success: no issues found'\n")
    elif mypy == "real":
        (b / "mypy").symlink_to(REAL_MYPY)
    for p in b.iterdir():
        p.chmod(0o755)
    return b


def _run(tmp_path, files, mypy):
    fn, block = _static_block()
    tree = _tree(tmp_path, files)
    b = _bin(tmp_path, mypy)
    log = tmp_path / "mypy.log"
    system = [d for d in os.environ["PATH"].split(os.pathsep) if not (Path(d) / "mypy").exists()]
    env = {**os.environ, "PATH": os.pathsep.join([str(b), *system]), "MYPY_LOG": str(log),
           "MYPY_CACHE_DIR": str(tmp_path / "cache")}
    script = "\n".join(["set -u", fn, f"TMPTREE={str(tree)!r}", "PUSH_REPO=/nonexistent", "app_ok=1",
                        block, 'echo "APP_OK=$app_ok"'])
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    calls = len(log.read_text().split()) if log.exists() else 0
    return r.stdout.strip().endswith("APP_OK=1"), calls, r.stderr


JS_ONLY = {"src/app.js": JS, "src/ui/view.js": JS, "src/index.html": "<html></html>\n"}
PY_ONLY_GOOD = {"src/pkg/core/calc.py": GOOD}
PY_ONLY_BAD = {"src/pkg/core/calc.py": BAD}
MIXED_GOOD = {**JS_ONLY, "src/server/api/calc.py": GOOD}
MIXED_BAD = {**JS_ONLY, "src/server/api/calc.py": BAD}


# --- the decision, with a stub mypy (runs everywhere, CI included) ----------

def test_a_javascript_only_app_skips_mypy_and_passes(tmp_path):
    ok, calls, err = _run(tmp_path, JS_ONLY, "stub")
    assert ok and calls == 0
    assert "mypy skipped: src/ holds no Python files" in err


@pytest.mark.parametrize("files", [PY_ONLY_GOOD, MIXED_GOOD], ids=["python", "mixed"])
def test_python_and_mixed_apps_still_run_mypy(tmp_path, files):
    ok, calls, err = _run(tmp_path, files, "stub")
    assert ok and calls == 1, err
    assert "mypy skipped" not in err


@pytest.mark.parametrize("files", [PY_ONLY_BAD, MIXED_BAD], ids=["python", "mixed"])
def test_a_failing_mypy_still_refuses_python_and_mixed_apps(tmp_path, files):
    ok, calls, err = _run(tmp_path, files, "stub")
    assert not ok and calls == 1, err


@pytest.mark.parametrize("hidden", ["node_modules/x.py", ".venv/lib/x.py", "__pycache__/x.py",
                                    "site-packages/x.py", ".x.py"])
def test_python_that_mypy_never_collects_does_not_count(tmp_path, hidden):
    ok, calls, err = _run(tmp_path, {**JS_ONLY, f"src/{hidden}": BAD}, "stub")
    assert ok and calls == 0, err


def test_a_stub_file_counts_as_python(tmp_path):
    ok, calls, _ = _run(tmp_path, {**JS_ONLY, "src/types/api.pyi": "x: int\n"}, "stub")
    assert ok and calls == 1


def test_without_mypy_the_push_check_notes_it_and_passes(tmp_path):
    ok, calls, err = _run(tmp_path, PY_ONLY_BAD, None)
    assert ok and calls == 0
    assert "mypy not installed; CI still enforces it" in err


# --- genuine type errors, with the installed mypy ---------------------------

@needs_mypy
def test_real_mypy_lets_a_javascript_only_app_through(tmp_path):
    ok, _, err = _run(tmp_path, JS_ONLY, "real")
    assert ok, err
    assert "There are no .py[i] files" not in err


@needs_mypy
@pytest.mark.parametrize("files", [PY_ONLY_GOOD, MIXED_GOOD], ids=["python", "mixed"])
def test_real_mypy_passes_correct_python(tmp_path, files):
    ok, _, err = _run(tmp_path, files, "real")
    assert ok, err


@needs_mypy
@pytest.mark.parametrize("files", [PY_ONLY_BAD, MIXED_BAD], ids=["python", "mixed"])
def test_real_mypy_refuses_a_genuine_type_error_at_any_depth(tmp_path, files):
    ok, _, err = _run(tmp_path, files, "real")
    assert not ok
    assert "Incompatible return value type" in err


def test_a_linked_python_file_counts(tmp_path):
    """mypy follows a link to a .py file, so the hook must count it too."""
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "calc.py").write_text(BAD)
    tree = tmp_path / "tree"
    (tree / "src").mkdir(parents=True)
    (tree / "src" / "app.js").write_text(JS)
    (tree / "src" / "calc.py").symlink_to(shared / "calc.py")
    fn, block = _static_block()
    b = _bin(tmp_path, "stub")
    log = tmp_path / "mypy.log"
    env = {**os.environ, "PATH": os.pathsep.join([str(b), *os.environ["PATH"].split(os.pathsep)]),
           "MYPY_LOG": str(log)}
    script = "\n".join(["set -u", fn, f"TMPTREE={str(tree)!r}", "PUSH_REPO=/nonexistent", "app_ok=1",
                        block, 'echo "APP_OK=$app_ok"'])
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=60)
    assert log.exists() and r.stdout.strip().endswith("APP_OK=0"), r.stderr
