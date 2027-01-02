"""D-345: the push check runs mypy only on Python it would check.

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
        py = shutil.which("python3") or "python3"
        (b / "mypy").write_text(
            "#!/bin/sh\necho called >> \"$MYPY_LOG\"\n"
            f"if {py} -c \"import os, sys; sys.exit(0 if any('str(' in open(os.path.join(r, f)).read() "
            "for r, _, fs in os.walk('src', followlinks=True) for f in fs if f.endswith('.py') "
            "and os.path.isfile(os.path.join(r, f))) else 1)\"; then\n"
            "  echo 'src/x.py: error: Incompatible return value'; exit 1\n"
            "fi\n"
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


def _run_tree(tmp_path, tree, mypy, extra_bin=None, extra_env=None):
    fn, block = _static_block()
    b = _bin(tmp_path, mypy)
    if extra_bin:
        for name, content in extra_bin.items():
            p = b / name
            p.write_text(content)
            p.chmod(0o755)
    log = tmp_path / "mypy.log"
    system = [d for d in os.environ["PATH"].split(os.pathsep) if not (Path(d) / "mypy").exists()]
    env = {**os.environ, "PATH": os.pathsep.join([str(b), *system]), "MYPY_LOG": str(log),
           "MYPY_CACHE_DIR": str(tmp_path / "cache"), **(extra_env or {})}
    script = "\n".join(["set -u", fn, f"TMPTREE={str(tree)!r}", "PUSH_REPO=/nonexistent", "app_ok=1",
                        block, 'echo "APP_OK=$app_ok"'])
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    calls = len(log.read_text().split()) if log.exists() else 0
    return r.stdout.strip().endswith("APP_OK=1"), calls, r.stderr


def test_a_linked_python_file_counts(tmp_path):
    """mypy follows a link to a .py file, so the hook must count it too."""
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "calc.py").write_text(BAD)
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / "calc.py").symlink_to(shared / "calc.py")
    ok, calls, err = _run_tree(tmp_path, tree, "stub")
    assert not ok and calls == 1, err


# --- failed Python source discovery falls back to running mypy --------------

def test_failed_discovery_command_falls_back_to_running_mypy(tmp_path):
    tree = _tree(tmp_path, JS_ONLY)
    ok, calls, err = _run_tree(
        tmp_path, tree, "stub",
        extra_bin={"python3": "#!/bin/sh\nexit 1\n"},
    )
    assert ok and calls == 1, err
    assert "mypy skipped" not in err


def test_unreadable_subdir_falls_back_to_running_mypy(tmp_path):
    tree = _tree(tmp_path, JS_ONLY)
    locked = tree / "src" / "locked"
    locked.mkdir()
    (locked / "calc.py").write_text(BAD)
    locked.chmod(0o000)
    try:
        if os.geteuid() == 0:
            pytest.skip("root can read chmod 000 directories")
        ok, calls, err = _run_tree(tmp_path, tree, "stub")
    finally:
        locked.chmod(0o755)
    assert calls == 1, err
    assert "mypy skipped" not in err


# --- symlinked directory behaviour (stub + verified against real mypy) ------

def test_symlinked_directory_with_python_runs_mypy(tmp_path):
    shared = tmp_path / "shared" / "sub"
    shared.mkdir(parents=True)
    (shared / "calc.py").write_text(BAD)
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / "linked").symlink_to(tmp_path / "shared")
    ok, calls, err = _run_tree(tmp_path, tree, "stub")
    assert calls == 1, err
    assert "mypy skipped" not in err


@needs_mypy
def test_real_mypy_follows_symlinked_directory_and_refuses_type_error(tmp_path):
    shared = tmp_path / "shared" / "sub"
    shared.mkdir(parents=True)
    (shared / "calc.py").write_text(BAD)
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / "linked").symlink_to(tmp_path / "shared")
    ok, _, err = _run_tree(tmp_path, tree, "real")
    assert not ok, err
    assert "Incompatible return value type" in err


@pytest.mark.parametrize("link_name", [".hidden", "node_modules", "__pycache__", "site-packages"])
def test_excluded_symlinked_directory_names_are_skipped(tmp_path, link_name):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "calc.py").write_text(BAD)
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / link_name).symlink_to(shared)
    ok, calls, err = _run_tree(tmp_path, tree, "stub")
    assert ok and calls == 0, err
    assert "mypy skipped" in err


@needs_mypy
@pytest.mark.parametrize("link_name", [".hidden", "node_modules"])
def test_real_mypy_matches_skipping_excluded_symlinked_directory_names(tmp_path, link_name):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "calc.py").write_text(BAD)
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / link_name).symlink_to(shared)
    ok, _, err = _run_tree(tmp_path, tree, "real")
    assert ok, err
    assert "There are no .py[i] files" not in err


@needs_mypy
@pytest.mark.parametrize("target_name", ["node_modules", ".secret"])
def test_real_mypy_follows_normal_symlink_pointing_to_excluded_target_name(tmp_path, target_name):
    shared = tmp_path / target_name
    shared.mkdir()
    (shared / "calc.py").write_text(BAD)
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / "linked").symlink_to(shared)
    ok, _, err = _run_tree(tmp_path, tree, "real")
    assert not ok, err
    assert "Incompatible return value type" in err


def test_symlinked_directory_cycle_without_python_skips_mypy_cleanly(tmp_path):
    tree = _tree(tmp_path, JS_ONLY)
    a = tree / "src" / "a"
    a.mkdir()
    (a / "loop").symlink_to(a)
    ok, calls, err = _run_tree(tmp_path, tree, "stub")
    assert ok and calls == 0, err
    assert "mypy skipped" in err


@needs_mypy
def test_real_mypy_symlinked_directory_cycle_without_python_passes(tmp_path):
    tree = _tree(tmp_path, JS_ONLY)
    a = tree / "src" / "a"
    a.mkdir()
    (a / "loop").symlink_to(a)
    ok, _, err = _run_tree(tmp_path, tree, "real")
    assert ok, err
    assert "There are no .py[i] files" not in err


def test_broken_non_python_symlink_is_skipped_and_broken_py_symlink_runs_mypy(tmp_path):
    tree1 = _tree(tmp_path / "c1", JS_ONLY)
    (tree1 / "src" / "broken_dir").symlink_to(tmp_path / "missing_dir")
    ok1, calls1, err1 = _run_tree(tmp_path / "c1", tree1, "stub")
    assert ok1 and calls1 == 0, err1

    tree2 = _tree(tmp_path / "c2", JS_ONLY)
    (tree2 / "src" / "broken.py").symlink_to(tmp_path / "missing.py")
    ok2, calls2, err2 = _run_tree(tmp_path / "c2", tree2, "stub")
    assert calls2 == 1, err2
    assert "mypy skipped" not in err2


def test_symlink_named_py_pointing_to_empty_directory_is_skipped(tmp_path):
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / "calc.py").symlink_to(empty_dir)
    ok, calls, err = _run_tree(tmp_path, tree, "stub")
    assert ok and calls == 0, err


# --- the link-cycle guard, on a simulated file system ----------------------
# The walk is loaded from the hook and run against a fake os module whose
# directory "src/d/up" resolves back to "src". No real links, no OS link limit
# and no clock decide the outcome: without the guard the walk revisits "src"
# and trips the listing budget.

def _walk_source():
    text = HOOK.read_text()
    start = text.index("<<'PY' 2>/dev/null || rc=$?\n") + len("<<'PY' 2>/dev/null || rc=$?\n")
    return text[start:text.index("\nPY\n", start)]


class _FakeFS:
    """Directories by inode; a path resolves name by name from "src"."""

    def __init__(self, dirs, budget=50):
        self.dirs, self.budget, self.listed = dirs, budget, []
        self.path = os.path

    def _resolve(self, path):
        parts = path.split("/")
        assert parts[0] == "src", path
        ino = 1
        for name in parts[1:]:
            entry = self.dirs[ino][name]
            if entry == "file":
                return ("file", hash(path) % 10_000 + 1_000)
            ino = entry
        return ("dir", ino)

    def stat(self, path):
        import stat as st
        kind, ino = self._resolve(path)
        mode = st.S_IFDIR | 0o755 if kind == "dir" else st.S_IFREG | 0o644
        return type("S", (), {"st_dev": 7, "st_ino": ino, "st_mode": mode})()

    def listdir(self, path):
        self.listed.append(path)
        if len(self.listed) > self.budget:
            raise RuntimeError("walk revisited a directory: " + path)
        return list(self.dirs[self._resolve(path)[1]])


def test_the_cycle_guard_stops_at_a_directory_already_on_the_path():
    ns = {}
    body = _walk_source().rstrip("\n")
    body = body[: body.rindex("\nsys.exit(")]  # define walk without running it
    exec(compile(body, "has_python_source", "exec"), ns)
    fs = _FakeFS({1: {"app.js": "file", "d": 2}, 2: {"up": 1, "view.js": "file"}})
    ns["os"] = fs
    assert ns["walk"]("src", frozenset()) is False
    assert fs.listed == ["src", "src/d"]


# --- a read error other than a broken link fails closed ---------------------
# sitecustomize on PYTHONPATH makes os.stat fail for one entry inside the
# hook's own python3, so the whole static block runs as shipped.

def _failing_stat_env(tmp_path, name, err):
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import errno, os\n"
        "_real = os.stat\n"
        "def _stat(p, *a, **k):\n"
        f"    if os.path.basename(str(p)) == {name!r}:\n"
        f"        raise OSError(errno.{err}, os.strerror(errno.{err}), p)\n"
        "    return _real(p, *a, **k)\n"
        "os.stat = _stat\n")
    return {"PYTHONPATH": str(site)}


@pytest.mark.parametrize("kind", ["dir", "link"])
@pytest.mark.parametrize("err", ["EACCES", "EIO"])
def test_a_permission_or_io_error_runs_mypy(tmp_path, kind, err):
    tree = _tree(tmp_path, JS_ONLY)
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "view.js").write_text(JS)
    if kind == "dir":
        (tree / "src" / "data").mkdir()
    else:
        (tree / "src" / "data").symlink_to(target)
    ok, calls, err_out = _run_tree(tmp_path, tree, "stub", extra_env=_failing_stat_env(tmp_path, "data", err))
    assert ok and calls == 1, err_out
    assert "mypy skipped" not in err_out


def test_a_broken_link_still_skips_under_the_injected_stat(tmp_path):
    """Control for the test above: the injection itself does not force mypy."""
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / "gone").symlink_to(tmp_path / "missing")
    ok, calls, err_out = _run_tree(tmp_path, tree, "stub", extra_env=_failing_stat_env(tmp_path, "data", "EIO"))
    assert ok and calls == 0, err_out
    assert "mypy skipped" in err_out


def test_a_self_looping_link_is_skipped_like_a_broken_one(tmp_path):
    tree = _tree(tmp_path, JS_ONLY)
    (tree / "src" / "loop").symlink_to("loop")
    ok, calls, err_out = _run_tree(tmp_path, tree, "stub")
    assert ok and calls == 0, err_out
    assert "mypy skipped" in err_out


@needs_mypy
def test_real_mypy_also_skips_a_self_looping_link(tmp_path):
    tree = _tree(tmp_path, {**JS_ONLY, "src/calc.py": GOOD})
    (tree / "src" / "loop").symlink_to("loop")
    ok, _, err_out = _run_tree(tmp_path, tree, "real")
    assert ok, err_out
