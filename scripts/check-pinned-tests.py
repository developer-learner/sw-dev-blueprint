#!/usr/bin/env python3
"""check-pinned-tests.py — a test pinned to a file must be able to fail, and must reach that file (D-338).

contracts.test_mapping pins a test to the file whose task it accepts. Green on the pin is what lets the
task, and later the milestone, count as done. Two kinds of pinned test pass every other gate while
proving nothing about their file:
  R1  a test that drives code directly but never uses anything imported from its pinned file: it calls
      another module (a correctly named test checking unrelated behaviour) or a local copy of the
      function. Reading the file's data counts as using it (`assert x in PAGE`, `module.LIMIT`);
  R2  a test whose every check (assert, pytest.raises, pytest.fail, assert*/expect calls) sits inside a
      try whose handler swallows AssertionError, Exception, BaseException or everything, or is always true
      (assert True, assert 1 == 1, assert x == x, self.assertTrue(True)), or a direct test with no check.

A test that takes fixtures, starts a process (subprocess), or calls a helper or object that its own test
file defines or imports from outside src/ may reach the file, and check it, indirectly: R1 and the
no-check half of R2 leave it alone. A src-layout import (`from pkg.mod import x` for src/pkg/mod.py)
counts as the file. Pins to non-Python files are skipped.
Limits: it cannot tell whether the assertion checks the right value, and an indirect test can still be
vacuous. It reads only the merged preview of the tests; nothing is run.

D-339, same script (--retired-failing, run in the app root): in a correction freeze, or any freeze while a build
has stopped, a frozen test that the delta takes away is run on the code as it stands. If it fails, the freeze is
refused: a test is not removed because it fails. A single parameterized case counts as a test, and a run that is
inconclusive (nothing ran, skipped, not collected) is not a pass. Retiring a passing test is reported. Only the operator
can let a failing one go, by naming it in SWBP_RETIRE_FAILING_JUSTIFIED; refreeze records that in the commit.

Usage: check-pinned-tests.py --tests DIR --contracts contracts.json
       check-pinned-tests.py --retired-failing --tests PREVIEW/tests [--approved scripts/.approved]
Exit: 0 clean, 1 findings (stderr), 2 unreadable input
"""
import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SWALLOWED = {"AssertionError", "Exception", "BaseException"}


def module_of(source_file):
    """'src/pkg/tip.py' -> 'src.pkg.tip'; a package's __init__.py is the package. None for other files."""
    if not source_file.endswith(".py"):
        return None
    parts = source_file[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) or None


def spellings(module):
    """The module as a test may import it: 'src.pkg.mod', and 'pkg.mod' in a src layout."""
    return {module, module.split(".", 1)[1]} if module.startswith("src.") and "." in module[4:] else {module}


def owner_names(tree, module):
    """Names in the test file that are bound to the owning module or to something imported from it."""
    names = set()
    for spelled in spellings(module):
        parent, _, last = spelled.rpartition(".")
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and not node.level:
                if node.module == spelled:
                    names |= {a.asname or a.name for a in node.names}
                elif node.module == parent:
                    names |= {a.asname or a.name for a in node.names if a.name == last}
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == spelled:
                        names.add(a.asname or a.name.split(".")[0])
    return names


def file_helpers(tree):
    """What the test file defines, or imports from outside src/: helpers, clients, fixtures."""
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            names |= {t.id for t in ast.walk(node) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)}
        elif isinstance(node, ast.ImportFrom) and not (node.module or "").split(".")[0] == "src":
            names |= {a.asname or a.name for a in node.names}
        elif isinstance(node, ast.Import):
            names |= {(a.asname or a.name).split(".")[0] for a in node.names if a.name.split(".")[0] != "src"}
    return names - {"pytest"}


def uses(fn, names):
    """Whether the test calls or reads any of these names (not counting a bare callable/isinstance probe)."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and node.id in names and isinstance(node.ctx, ast.Load):
            return True
    return False


def call_roots(fn):
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            root = node.func
            while isinstance(root, (ast.Attribute, ast.Call, ast.Subscript)):
                root = root.func if isinstance(root, ast.Call) else root.value
            if isinstance(root, ast.Name):
                yield root.id


def indirect(fn, helpers):
    if fn.args.args or fn.args.kwonlyargs or fn.args.posonlyargs:
        return True
    if any(isinstance(n, ast.Name) and n.id == "subprocess" for n in ast.walk(fn)):
        return True
    return any(name in helpers for name in call_roots(fn))


def swallows(handler):
    if any(isinstance(n, ast.Raise) for n in ast.walk(handler)):
        return False
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return handler.type is None or any(isinstance(k, ast.Name) and k.id in SWALLOWED for k in kinds)


def findings_for(fn, names, helpers, module):
    out = []
    local = {n.name for n in ast.walk(fn) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) and n is not fn and hasattr(n, "name")}
    local |= {t.id for n in ast.walk(fn) if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.For, ast.With, ast.NamedExpr))
              for t in ast.walk(n) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)}
    live = names - local
    direct = not indirect(fn, helpers - local)
    if direct and not uses(fn, live):
        why = f"{', '.join(sorted(names & local))} is redefined in the test" if names & local else "nothing from it is called or read"
        out.append(f"R1 never uses {module} ({why})")
    guarded = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Try) and any(swallows(h) for h in node.handlers):
            for stmt in node.body:
                guarded |= {id(x) for x in ast.walk(stmt)}
    checks = [n for n in ast.walk(fn) if isinstance(n, ast.Assert) or isinstance(n, ast.Call) and is_check(n)]
    if checks and all(id(c) in guarded for c in checks) or not checks and direct:
        out.append("R2 cannot fail (no assert or pytest.raises outside an exception-swallowing try)")
    elif checks and all(id(c) in guarded or always_true(c) for c in checks):
        out.append("R2 cannot fail (its only checks are always true, such as assert True)")
    return out


LITERAL = (ast.Constant, ast.Compare, ast.BoolOp, ast.UnaryOp, ast.Tuple, ast.List, ast.Set, ast.Dict,
           ast.cmpop, ast.boolop, ast.unaryop, ast.expr_context)


def literal(expr):
    """(True, value) when expr is built from literals only (no names, calls or attributes), so it can be evaluated safely."""
    if expr is None or not all(isinstance(n, LITERAL) for n in ast.walk(expr)):
        return False, None
    try:
        return True, eval(compile(ast.Expression(expr), "<literal>", "eval"), {"__builtins__": {}})  # noqa: S307 literals only
    except Exception:  # noqa: BLE001 e.g. 1 < "a"
        return False, None


def same(a, b):
    """The same expression on both sides, with nothing in it that could differ between two evaluations."""
    return a is not None and b is not None and ast.dump(a) == ast.dump(b) and not any(isinstance(n, ast.Call) for n in ast.walk(a))


def holds(expr):
    """Plainly always true: a truthy literal, a comparison of literals that holds, or x == x."""
    known, value = literal(expr)
    if known:
        return bool(value)
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and isinstance(expr.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE)):
        return same(expr.left, expr.comparators[0])
    return False


def always_true(check):
    """An assert, or an assert* method, that cannot fail whatever the code under test does."""
    if isinstance(check, ast.Assert):
        return holds(check.test)
    f = check.func
    name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
    args = check.args
    if name in ("assertTrue", "assert_") and args:
        return holds(args[0])
    if name == "assertFalse" and args:
        known, value = literal(args[0])
        return known and not value
    if name in ("assertEqual", "assertEquals", "assertIs") and len(args) >= 2:
        (ka, va), (kb, vb) = literal(args[0]), literal(args[1])
        return (ka and kb and va == vb) or same(args[0], args[1])
    if name == "assertIsNotNone" and args:
        known, value = literal(args[0])
        return known and value is not None
    return False


def is_check(call):
    """pytest.raises/fail, assert* methods (unittest, mocks), and Playwright's expect(...)."""
    f = call.func
    if isinstance(f, ast.Attribute):
        if f.attr in ("raises", "fail", "warns") and isinstance(f.value, ast.Name) and f.value.id == "pytest":
            return True
        if f.attr.startswith(("assert", "to_")):
            return True
    return isinstance(f, ast.Name) and (f.id == "expect" or f.id.startswith("assert"))


def check(root, mapping):
    """root: the folder that holds tests/ (node ids are relative to it)."""
    found = []
    parsed = {}
    for node_id, owner in sorted(mapping.items()):
        file, _, name = node_id.partition("::")
        name = name.split("[", 1)[0]
        module = module_of(str(owner))
        if not module or "::" in name or not name:
            continue
        path = Path(root) / file
        if file not in parsed:
            try:
                parsed[file] = ast.parse(path.read_text()) if path.is_file() else None
            except SyntaxError:
                parsed[file] = None          # the lint gate reports syntax on its own
        tree = parsed[file]
        if tree is None:
            continue
        fn = next((n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name), None)
        if fn is None:                       # a method of a test class, or not in this preview
            continue
        for problem in findings_for(fn, owner_names(tree, module), file_helpers(tree), module):
            found.append(f"{node_id} -> {owner}: {problem}")
    return found


def present_tests(tests_dir):
    """Node ids (file::name, file::Class::name) of the test functions in a tests/ folder, read without running anything."""
    ids = set()
    root = Path(tests_dir).parent
    for f in Path(tests_dir).rglob("*.py"):
        try:
            tree = ast.parse(f.read_text(errors="replace"))
        except SyntaxError:
            continue
        rel = f.relative_to(root).as_posix()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                ids.add(f"{rel}::{node.name}")
            elif isinstance(node, ast.ClassDef):
                ids |= {f"{rel}::{node.name}::{m.name}" for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
    return ids


def unfinished_build():
    """The newest [task] commit is not covered by a later [success]: the build stopped and this freeze corrects it."""
    def last(grep):
        return subprocess.run(["git", "log", "-1", "--format=%H", f"--grep={grep}"], capture_output=True, text=True).stdout.strip()
    task, success = last(r"^\[task "), last(r"^\[success\]")
    if not task:
        return False
    return not success or subprocess.run(["git", "merge-base", "--is-ancestor", task, success], capture_output=True).returncode != 0


STAGE = Path(".cache/swbp-d339")


def preview_cases(preview_tests, files, plane):
    """The parameterized case ids (file::name[case]) the corrected suite holds for these files, listed by pytest
    itself on a copy of the preview inside the app (so its imports resolve). None for a file it cannot list."""
    shutil.rmtree(STAGE, ignore_errors=True)
    shutil.copytree(preview_tests, STAGE / "tests")
    try:
        out = {}
        for f in sorted(files):
            run = subprocess.run([str(Path(plane) / "scripts/sandbox-run.sh"), "--rw", ".cache", "--", "pytest", "--collect-only", "-q",
                                  "-p", "no:cacheprovider", "--rootdir=.", str(STAGE / "tests" / f)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
            prefix = f"{STAGE.as_posix()}/"
            ids = {line.strip()[len(prefix):] for line in run.stdout.splitlines() if line.strip().startswith(prefix) and "::" in line}
            out[f] = ids if run.returncode == 0 else None
        return out
    finally:
        shutil.rmtree(STAGE, ignore_errors=True)


def taken_away(frozen, preview_tests, plane):
    """Frozen node ids the corrected suite no longer has: whole functions (read from the preview), and single
    parameterized cases of a function that stays (listed by pytest). Returns (gone, unlisted): unlisted are cases
    whose file pytest could not list, so whether they stay is not known."""
    present = present_tests(preview_tests)
    gone = {i for i in frozen if i.split("[", 1)[0] not in present}
    cases = {i for i in frozen if "[" in i and i not in gone}
    unlisted = set()
    if cases:
        listed = preview_cases(preview_tests, {i.split("::", 1)[0][len("tests/"):] for i in cases}, plane)
        for i in cases:
            have = listed.get(i.split("::", 1)[0][len("tests/"):])
            if have is None:
                unlisted.add(i)
            elif i not in have:
                gone.add(i)
    return sorted(gone), sorted(unlisted)


def outcome(node_id, plane):
    """passing (exactly this one test ran and passed), failing, or inconclusive (nothing ran, it was skipped, or it
    could not be collected): only a real pass counts as evidence that the test is not failing."""
    run = subprocess.run([str(Path(plane) / "scripts/sandbox-run.sh"), "--", "pytest", "-q", "-rN", "-p", "no:cacheprovider",
                          "--rootdir=.", node_id], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    summary = (run.stdout.strip().splitlines() or [""])[-1]
    if run.returncode == 0 and re.fullmatch(r"=*\s*1 passed(, \d+ warnings?)? in [\d.]+s( \([\d:]+\))?\s*=*", summary):
        return "passing"
    if run.returncode == 1 and re.search(r"\b1 failed\b", summary):
        return "failing"
    return "inconclusive"


def retired_failing(approved, preview_tests, plane, justified):
    """D-339: in a correction (SWBP_REFREEZE_KIND=correction, or a build that stopped), a frozen test or parameterized
    case that this delta takes away must be shown to pass on the code as it stands. Each one is run on the current tree,
    so the evidence is the test itself, not anyone's account of it. Returns {outcome: [node ids]} with the outcomes
    passing, failing, inconclusive, and justified (failing or inconclusive, but named by the operator)."""
    nodeids = Path(approved) / "test-nodeids"
    result = {"passing": [], "failing": [], "inconclusive": [], "justified": []}
    if not nodeids.is_file():
        return result
    gone, unlisted = taken_away(set(nodeids.read_text().split()), preview_tests, plane)
    for node_id in gone:
        found = outcome(node_id, plane)
        result["justified" if found != "passing" and node_id in justified else found].append(node_id)
    for node_id in unlisted:  # it may or may not stay: unless it passes now, it is not known to be safe to lose
        found = outcome(node_id, plane)
        if found != "passing":
            result["justified" if node_id in justified else "inconclusive"].append(node_id)
    return result


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tests", required=True, type=Path, help="the merged preview's tests/ folder")
    ap.add_argument("--contracts", type=Path)
    ap.add_argument("--retired-failing", action="store_true", help="D-339: run in the app root during a correction freeze")
    ap.add_argument("--approved", type=Path, default=Path("scripts/.approved"))
    ap.add_argument("--plane", type=Path, default=Path(__file__).resolve().parent.parent)
    a = ap.parse_args(argv)
    if a.retired_failing:
        if os.environ.get("SWBP_REFREEZE_KIND") != "correction" and not unfinished_build():
            return 0
        justified = set(filter(None, os.environ.get("SWBP_RETIRE_FAILING_JUSTIFIED", "").replace(",", " ").split()))
        found = retired_failing(a.approved, a.tests, a.plane, justified)
        for i in found["passing"]:
            print(f"retired test (passed just now; reported, not blocked): {i}")
        for i in found["justified"]:
            print(f"retired test that did not pass, let go by SWBP_RETIRE_FAILING_JUSTIFIED: {i}")
        if found["failing"] or found["inconclusive"]:
            print("RETIRED FAILING TEST (D-339): this correction takes away tests that are not shown to pass on the code as it stands:", file=sys.stderr)
            for i in found["failing"]:
                print(f"  {i}  (fails)", file=sys.stderr)
            for i in found["inconclusive"]:
                print(f"  {i}  (inconclusive: it did not run and pass here, or its corrected file could not be listed)", file=sys.stderr)
            print("  -> keep each test and correct the code or the test's own body; a test is not removed because it fails.\n"
                  "     Only when someone other than the author of this correction has decided it should go, the operator\n"
                  "     names it in SWBP_RETIRE_FAILING_JUSTIFIED (recorded in the freeze commit).", file=sys.stderr)
            return 1
        return 0
    if a.contracts is None:
        ap.error("--contracts is required")
    try:
        mapping = json.loads(a.contracts.read_text()).get("test_mapping") or {}
        if not isinstance(mapping, dict):
            raise ValueError("test_mapping is not an object")
    except (OSError, ValueError) as error:
        print(f"PINNED TEST CHECK: cannot read its input: {error}", file=sys.stderr)
        return 2
    found = check(a.tests.parent, mapping)
    if not found:
        print(f"pinned test check: {len(mapping)} pinned test(s) reach their file and can fail")
        return 0
    print("PINNED TEST CHECK FAIL (D-338): these pinned tests prove nothing about the file they accept:", file=sys.stderr)
    for line in found:
        print(f"  {line}", file=sys.stderr)
    print("  -> call the pinned file's code from the test and assert on what it returns or raises, or pin the\n"
          "     test to the file it really exercises.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
