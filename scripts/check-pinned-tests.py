#!/usr/bin/env python3
"""check-pinned-tests.py — a test pinned to a file must be able to fail, and must reach that file (D-338).

contracts.test_mapping pins a test to the file whose task it accepts. Green on the pin is what lets the
task, and later the milestone, count as done. Two kinds of pinned test pass every other gate while
proving nothing about their file:
  R1  a test that drives code directly but never uses anything imported from its pinned file: it calls
      another module (a correctly named test checking unrelated behaviour) or a local copy of the
      function. Reading the file's data counts as using it (`assert x in PAGE`, `module.LIMIT`);
  R2  a test whose every check (assert, pytest.raises, pytest.fail, assert*/expect calls) sits inside a
      try whose handler swallows AssertionError, Exception, BaseException or everything, or a direct test
      with no check at all.

A test that takes fixtures, starts a process (subprocess), or calls a helper or object that its own test
file defines or imports from outside src/ may reach the file, and check it, indirectly: R1 and the
no-check half of R2 leave it alone. A src-layout import (`from pkg.mod import x` for src/pkg/mod.py)
counts as the file. Pins to non-Python files are skipped.
Limits: it cannot tell whether the assertion checks the right value, and an indirect test can still be
vacuous. It reads only the merged preview of the tests; nothing is run.

Usage: check-pinned-tests.py --tests DIR --contracts contracts.json
Exit: 0 clean, 1 findings (stderr), 2 unreadable input
"""
import argparse
import ast
import json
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
    return out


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


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tests", required=True, type=Path, help="the merged preview's tests/ folder")
    ap.add_argument("--contracts", required=True, type=Path)
    a = ap.parse_args(argv)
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
