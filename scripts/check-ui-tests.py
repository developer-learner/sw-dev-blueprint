#!/usr/bin/env python3
"""check-ui-tests.py — a freeze may not leave a UI control without a browser test (D-300),
nor a new web app without a test of its browser tab (D-315).

The CEO judges how a feature looks and feels. Whether its flows work is proved
by the suite, so every control must be used by a test that runs in a browser.
Until D-300 that was a rule in TPM-ROLE.md and nothing enforced it.

Two findings, both compared with the state before the freeze, so what was
already uncovered never blocks unrelated work:
  1. a testid in contracts.ui that no browser test names: either the freeze
     adds the control, or it removes or rewrites the last test that used it;
  2. a page file (.html, .js, ...) the freeze adds to the build while no
     browser test exists at all.
A browser test is a test file that imports playwright (the D-58 definition).
Its string literals are read, not its comments or docstrings.

Look and feel cannot be asserted. ERD-DELTA.md may waive one item per line:
    manual-only: `testid-or-file` - reason
The reason is required, and every waiver is printed.

The tab (D-315): a browser test must call check_tab from tests/tab_identity.py,
which refreeze.sh installs from the builder. It fails unless the title starts with
the app's name and the icon loads as an image. Required from the freeze that adds
an app's first page, and kept from then on. Exempt: an app without a page, and one
that had a page before it had this check. It cannot be waived.

Limits: naming a control is not proof that the test checks the right thing, and
a page written inside a Python string (Vortex's ui.py) is not seen as a new page.
One tested page is enough for the tab rule; it does not count the others.

Usage: check-ui-tests.py --old-contracts F --new-contracts F
                         --old-tests DIR --new-tests DIR [--erd-delta F] [--source DIR]
Exit: 0 clean, 1 findings (stderr), 2 unreadable input
"""
import argparse
import ast
import json
import re
import sys
from pathlib import Path

from source_paths import build_lane

PLAYWRIGHT = re.compile(r"^\s*(?:import\s+playwright|from\s+playwright[\w.]*\s+import)", re.M)
SELECTOR = re.compile(r"data-testid\s*[~|^$*]?=\s*[\"']?([\w.:-]+)")
PAGE_FILES = (".html", ".js", ".mjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".css")
WAIVER = re.compile(r"^\s*(?:[-*]\s*)?manual-only:\s*`([^`]+)`(.*)$", re.M)

TAB_HELPER = "tab_identity.py"
PAGE_TEXT = re.compile(r"<(?:html|title)\b", re.I)
PAGE_SOURCES = (".html", ".py", ".js", ".mjs", ".jsx", ".ts", ".tsx")


def contracts_at(path):
    """The contracts file, or {} before the first freeze."""
    return json.loads(path.read_text()) if path.is_file() else {}


def controls(contracts):
    return {u["testid"] for u in contracts.get("ui") or [] if isinstance(u, dict) and u.get("testid")}


def named_in_browser_tests(tests):
    """(every string a browser test file holds as a testid, whether any such file exists)."""
    names, found = set(), False
    for path in sorted(tests.rglob("*.py")) if tests.is_dir() else []:
        source = path.read_text()
        if not PLAYWRIGHT.search(source):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue                    # refreeze reports it as its own finding
        found = found or any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                             and n.name.startswith("test") for n in ast.walk(tree))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                names.add(node.value)
                names.update(SELECTOR.findall(node.value))
    return names, found


def findings(old, new, old_tests, new_tests):
    before, _ = named_in_browser_tests(old_tests)
    after, any_browser_test = named_in_browser_tests(new_tests)
    known_gap = controls(old) - before
    bare = sorted(controls(new) - after - known_gap)
    pages = []
    if not any_browser_test:
        standing = set(old.get("files") or [])
        no_edit = set(new.get("no_edit_files") or [])
        pages = sorted(f for f in new.get("files") or [] if isinstance(f, str)
                       and f.endswith(PAGE_FILES) and f not in standing | no_edit)
    return bare, pages


def declares_page(contracts, tests):
    return bool(controls(contracts) or named_in_browser_tests(tests)[1]
                or any(str(f).endswith(".html") for f in contracts.get("files") or []))


def source_has_page(source):
    """Is a page already built? contracts.files lists only the last freeze's files."""
    return source.is_dir() and any(
        path.suffix in PAGE_SOURCES and path.is_file()
        and PAGE_TEXT.search(path.read_text(errors="replace")) for path in source.rglob("*"))


def checks_tab(tests):
    """Does a test function call the check_tab it imported from tab_identity?"""
    for path in sorted(tests.rglob("*.py")) if tests.is_dir() else []:
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:
            continue
        names = {alias.asname or alias.name for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "tab_identity"
                 for alias in node.names if alias.name == "check_tab"}
        for test in ast.walk(tree):
            if (isinstance(test, (ast.FunctionDef, ast.AsyncFunctionDef)) and test.name.startswith("test")
                    and any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in names
                            for n in ast.walk(test))):
                return True
    return False


def tab_problem(old, new, old_tests, new_tests, source):
    """Why the browser tab of this app would go unchecked, or None (D-315)."""
    standing, helper = old_tests / TAB_HELPER, new_tests / TAB_HELPER
    had_page = bool(old) and (declares_page(old, old_tests) or source_has_page(source))
    if not standing.is_file() and (had_page or not declares_page(new, new_tests)):
        return None
    if not checks_tab(new_tests) or not helper.is_file():
        return "no browser test checks the tab's title and icon"
    genuine = [Path(__file__).with_name(TAB_HELPER)] + [standing] * standing.is_file()
    if helper.read_bytes() not in [path.read_bytes() for path in genuine]:
        return f"tests/{TAB_HELPER} was changed; do not stage it, the freeze installs it"
    return None


def waivers(text):
    """{item: reason}; a waiver without a reason is not one."""
    found = {}
    for item, rest in WAIVER.findall(text):
        reason = rest.strip(" \t-:–—.")
        if reason:
            found[item] = reason
    return found


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("--old-contracts", "--new-contracts", "--old-tests", "--new-tests"):
        ap.add_argument(name, required=True, type=Path)
    ap.add_argument("--erd-delta", type=Path)
    ap.add_argument("--source", type=Path, help="the app's source folder (default: its build lane)")
    a = ap.parse_args(argv)
    try:
        old, new = contracts_at(a.old_contracts), json.loads(a.new_contracts.read_text())
        bare, pages = findings(old, new, a.old_tests, a.new_tests)
        tab = tab_problem(old, new, a.old_tests, a.new_tests, a.source or Path(build_lane()))
        text = a.erd_delta.read_text() if a.erd_delta and a.erd_delta.is_file() else ""
    except (OSError, ValueError, AttributeError, TypeError) as error:
        print(f"UI TEST GATE: cannot read its input: {error}", file=sys.stderr)
        return 2
    allowed = waivers(text)
    for item in bare + pages:
        if item in allowed:
            print(f"WARNING: {item} is left to a person, not to a test: {allowed[item]}")
    bare = [t for t in bare if t not in allowed]
    pages = [f for f in pages if f not in allowed]
    if tab:
        print(f"TAB GATE FAIL (D-315): {tab}.\n"
              "  -> in a browser test, open the page and call check_tab(page, \"<App name>\"), with\n"
              "     `from tests.tab_identity import check_tab`. The page needs a <title> that starts with\n"
              "     the app's name and a <link rel=\"icon\"> to its own icon (docs/TPM-ROLE.md).", file=sys.stderr)
    if not bare and not pages:
        if tab:
            return 1
        print("ui test gate: every new control is used by a browser test")
        return 0
    print("UI TEST GATE FAIL: this freeze leaves UI that only a person could check:", file=sys.stderr)
    for testid in bare:
        print(f"  control `{testid}`: no browser test uses it", file=sys.stderr)
    for file in pages:
        print(f"  page file {file}: the suite has no browser test at all", file=sys.stderr)
    print("  -> stage a Playwright test that uses each one the way a person would and checks the "
          "result.\n     Only look and feel may be waived, in ERD-DELTA.md: "
          "manual-only: `item` - reason", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
