#!/usr/bin/env python3
"""check-test-direction.py — S6: reverse-direction test lint.

The forward lints (check-spec-delta, check-test-surface) compare STAGED
tests against LIVE ACs. The v58 incident (correction log 2026-07-25) shipped
a contradiction in the OTHER direction: a carried-forward test monkeypatched
``httpx.get`` to return 200 for EVERY URL, so the other script model read as
loaded, AC-104's spawn-refusal never ran, and the test asserting ``Popen``
was called could not fail. Two checks:

  1. WHOLE-WORLD MOCK — a mock, in a test this delta touches, that answers
     every URL encodes "the whole world is ready" and silently couples
     unrelated subsystems. A URL-verb mock whose callable ignores its URL
     argument, or a bare Mock(), is rejected.
  2. CARRIED-FORWARD vs NEW ACs — an AC id this delta ADDS must not be
     cited by a carried-forward test: that test's assumptions predate the
     AC, so the delta either supersedes them (restage the test) or the AC
     is not actually new (fix the bookkeeping).

When run standalone, check 1 sweeps the whole given directory (audit
mode). When run from refreeze (with --staging/--repo-tests), check 1 is
scoped to the tests this delta touches — the tests that changed or are
removed (D-116's changed-test semantics), same seam as check 2. That is
deliberate: the legacy carried suite contains pre-existing whole-world
mocks (testchat: 9, see D-128 amend). A gate that halts every refreeze on
_old_ content freezes the pipeline over content the delta is not about.
The v58-class danger is a delta that *introduces* the coupling; a carried
mock that goes untouched by the delta is scanned only when the delta
changes it. Same incident class, right trigger.

> CONFIDENCE FLAG (D-32): check 1 is the lowest-confidence mechanism in the
> gate set — deliberate, crude static analysis in the same spirit as INV-4.
> It catches the accident class (a frontier-model author following
> instructions); it does not catch determined evasion (computed attributes,
> dynamic imports). Tighten it from incidents, do not pre-harden
> speculatively.

Usage:
  check-test-direction.py --tests-dir <DIR> [--staging <DIR> \
      --approved <DIR> --repo-tests <DIR>]
Exit: 0 clean · 1 violations (listed on stderr) · 2 usage/input error
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

URL_VERBS = {"get", "post", "stream", "request", "urlopen"}
HTTP_MARKERS = ("httpx", "requests", "urllib")
AC_ID = re.compile(r"\bAC-\d+\b")
_PASSIVE_REPLACED_RE = re.compile(
    r"\b(?:superseded|replaced)\s+by\b", re.I)
_ACTIVE_REPLACES_RE = re.compile(r"\b(?:supersedes|replaces)\b", re.I)


def _is_http_module(node: ast.expr) -> bool:
    return any(m in ast.unparse(node) for m in HTTP_MARKERS)


def _name_ids(node: ast.AST | list[ast.AST]) -> set[str]:
    nodes = node if isinstance(node, list) else [node]
    return {
        n.id
        for chunk in nodes
        for n in ast.walk(chunk)
        if isinstance(n, ast.Name)
    }


def _url_blind(mock: ast.Lambda | ast.FunctionDef) -> str | None:
    """Why *mock* answers every URL, or None if it discriminates on its URL."""
    args = mock.args
    positional = [a.arg for a in args.posonlyargs + args.args]
    if not positional:
        label = "lambda" if isinstance(mock, ast.Lambda) else f"def {mock.name}"
        return f"{label} accepts no URL parameter — answers every URL"
    first = positional[0]
    if first not in _name_ids(mock.body):
        label = "lambda" if isinstance(mock, ast.Lambda) else f"def {mock.name}"
        return f"{label} never reads its URL parameter '{first}'"
    return None


def _mock_problem(mock: ast.expr, defs: dict[str, ast.FunctionDef]) -> str | None:
    """Describe a URL-blind mock site, or None if the mock looks scoped."""
    if isinstance(mock, ast.Call):
        func = mock.func
        is_mock = (
            (isinstance(func, ast.Name) and func.id in {"Mock", "MagicMock"})
            or (isinstance(func, ast.Attribute) and func.attr in {"Mock"})
        )
        if is_mock:
            return "bare Mock() — answers every URL"
        return None
    if isinstance(mock, ast.Lambda):
        return _url_blind(mock)
    if isinstance(mock, ast.Name):
        defined = defs.get(mock.id)
        if defined is not None:
            return _url_blind(defined)
    return None


def _mock_sites(tree: ast.AST) -> list[tuple[int, ast.expr]]:
    """Every (lineno, mock_expr) URL-verb mock install site in *tree*."""
    sites: list[tuple[int, ast.expr]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else (
                func.id if isinstance(func, ast.Name) else None
            )
            if name == "setattr" and len(node.args) >= 3:
                mod, verb, mock = node.args[0], node.args[1], node.args[2]
                if (
                    isinstance(verb, ast.Constant)
                    and isinstance(verb.value, str)
                    and verb.value in URL_VERBS
                    and _is_http_module(mod)
                ):
                    sites.append((node.lineno, mock))
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if (
                isinstance(target, ast.Attribute)
                and target.attr in URL_VERBS
                and _is_http_module(target.value)
            ):
                sites.append((node.lineno, node.value))
    return sites


def whole_world_findings(
    test_dir: Path, allowed: set[str] | None = None
) -> list[str]:
    """Check 1: URL-verb mock sites whose callable ignores the URL.

    *allowed* restricts the scan to delta-touched tests (rel paths like
    tests/x.py); standalone runs pass None to sweep the entire directory.
    """
    findings: list[str] = []
    for py in sorted(test_dir.glob("*.py")):
        if allowed is not None and f"tests/{py.name}" not in allowed:
            continue
        try:
            tree = ast.parse(py.read_text())
        except SyntaxError:
            continue
        defs = {
            n.name: n
            for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for lineno, mock in _mock_sites(tree):
            problem = _mock_problem(mock, defs)
            if problem:
                findings.append(f"{py}:{lineno}: {problem}")
    return findings


# --- check 2: carried-forward suite vs AC ids the delta ADDS -----------------


def _new_ac_ids(approved: Path, staging: Path) -> set[str]:
    added: set[str] = set()
    for rel in ("PRD.md", "ERD-DELTA.md"):
        p = staging / rel
        if p.is_file():
            added.update(AC_ID.findall(p.read_text()))
    known: set[str] = set()
    for rel in ("PRD.md", "ERD.md"):
        p = approved / rel
        if p.is_file():
            known.update(AC_ID.findall(p.read_text()))
    return added - known


def _changed_test_files(staging: Path, repo_tests: Path) -> set[str]:
    """Tests this delta stages as new or byte-changed (mirrors the freeze's
    CHANGED_TEST_FILES semantics: rel paths like tests/x.py, plus REMOVED)."""
    changed: set[str] = set()
    staged_tests = staging / "tests"
    if staged_tests.is_dir():
        for p in sorted(staged_tests.rglob("*")):
            if not p.is_file():
                continue
            target = repo_tests / p.name
            if not target.is_file() or target.read_bytes() != p.read_bytes():
                changed.add(f"tests/{p.name}")
    removed = staging / "REMOVED"
    if removed.is_file():
        for line in removed.read_text().splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                changed.add(s)
    return changed


def _carried_citations(
    staging: Path, approved: Path, repo_tests: Path
) -> list[str]:
    """Carried tests that cite an AC this delta introduces."""
    new = _new_ac_ids(approved, staging)
    if not new:
        return []
    changed = _changed_test_files(staging, repo_tests)
    findings: list[str] = []
    for py in sorted(repo_tests.glob("*.py")):
        rel = f"tests/{py.name}"
        if rel in changed:
            continue
        hits = sorted(set(AC_ID.findall(py.read_text())) & new)
        if hits:
            findings.append(
                f"{py}: carried-forward test cites AC id(s) {', '.join(hits)} "
                "introduced by this delta — the test's assumptions predate the "
                "AC; restage the test with the delta or retire the 'new' claim"
            )
    return findings


# --- C2b (advisory): existing tests referencing superseded ACs ---------------


def _section_body(text: str, heading: str) -> str:
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$", text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^##\s+", rest, re.M)
    return (rest[:nxt.start()] if nxt else rest).strip()


def _superseded_entries(section: str) -> list[str]:
    """Split a Superseded acceptance criteria section into bullet/entry strings."""
    # A replacement ID can begin the next line of a wrapped bullet.
    return [entry.strip() for entry in re.split(
        r"\n(?:[ \t]*\n|(?=[ \t]*(?:[-*•]|\d+[.)])\s+))", section
    ) if entry.strip()]


def _superseded_ac_ids(staging: Path, approved: Path | None = None) -> set[str]:
    """AC IDs explicitly superseded in staging/ERD-DELTA.md's
    '## Superseded acceptance criteria' section. Supports multiple AC IDs on
    one line and excludes replacement ACs."""
    erd_delta = staging / "ERD-DELTA.md"
    if not erd_delta.is_file():
        return set()
    text = erd_delta.read_text(encoding="utf-8", errors="replace")
    section = _section_body(text, "Superseded acceptance criteria")
    superseded: set[str] = set()
    unqualified: set[str] = set()
    for entry in _superseded_entries(section):
        if re.match(r"^(?:[-*•]\s*)?none\b", entry, re.I):
            continue
        # Explicit direction wins even if a changed criterion refers back to
        # the old ID. Earlier deltas need not appear in the standing PRD.
        for clause in re.split(
            r"[.;]\s+(?=AC-\d+\b)|\n(?=AC-\d+[^\n]*(?:supersed|replac))", entry, flags=re.I
        ):
            if passive := _PASSIVE_REPLACED_RE.search(clause):
                superseded.update(AC_ID.findall(clause[:passive.start()]))
            elif active := _ACTIVE_REPLACES_RE.search(clause):
                superseded.update(AC_ID.findall(clause[active.end():]))
            else:
                unqualified.update(AC_ID.findall(clause))
    if approved is not None and unqualified:
        changed = _section_body(text, "Changed acceptance criteria")
        unqualified -= set(AC_ID.findall(changed)) & _new_ac_ids(approved, staging)
    superseded.update(unqualified)
    return superseded


def _leading_comment_start(lines: list[str], start_lineno: int) -> int:
    """Walk upward from 1-based *start_lineno* through contiguous same-indent `#` lines."""
    idx = start_lineno - 1
    if idx <= 0 or idx >= len(lines):
        return start_lineno
    line = lines[idx]
    ws = line[:len(line) - len(line.lstrip())]
    prefix = ws + "#"
    while idx > 0 and lines[idx - 1].startswith(prefix):
        idx -= 1
    return idx + 1


def _class_header_acs(lines: list[str], cls: ast.ClassDef) -> set[str]:
    """AC IDs in comments directly above *cls* or in *cls*'s docstring."""
    start = min((d.lineno for d in cls.decorator_list), default=cls.lineno)
    comment_start = _leading_comment_start(lines, start)
    chunks = list(lines[comment_start - 1:start - 1])
    chunks.append(ast.get_docstring(cls) or "")
    return set(AC_ID.findall("\n".join(chunks)))


def _function_ac_refs(source: str, tree: ast.Module) -> dict[str, set[str]]:
    """{node-id suffix: referenced AC IDs} for every test function in *tree*,
    including contiguous same-indent leading comments and enclosing Test* class headers."""
    from refreeze_delta import _test_spans

    lines = source.splitlines()
    spans = _test_spans(tree)
    class_acs: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            class_acs[node.name] = _class_header_acs(lines, node)
    refs: dict[str, set[str]] = {}
    for suffix, (start, end) in spans.items():
        comment_start = _leading_comment_start(lines, start)
        block = "\n".join(lines[comment_start - 1:end])
        found = set(AC_ID.findall(block))
        parts = suffix.split("::")
        if len(parts) == 3:
            found |= class_acs.get(parts[1], set())
        refs[suffix] = found
    return refs


def _superseded_advisories(
    staging: Path, approved: Path | None, repo_tests: Path
) -> list[str]:
    """Advisory-only discovery of existing test functions referencing AC IDs
    explicitly superseded in staging/ERD-DELTA.md. Includes unchanged functions
    inside partially modified test files, and excludes tests rewritten or removed."""
    superseded = _superseded_ac_ids(staging, approved)
    if not superseded or not repo_tests.is_dir():
        return []
    removed: set[str] = set()
    removed_path = staging / "REMOVED"
    if removed_path.is_file():
        for line in removed_path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                removed.add(s)
    from refreeze_delta import _test_spans, function_changes

    advisories: list[str] = []
    for py in sorted(repo_tests.rglob("*.py")):
        rel = "tests/" + py.relative_to(repo_tests).as_posix()
        if rel in removed:
            continue
        try:
            old_src = py.read_text(encoding="utf-8", errors="replace")
            if not superseded.intersection(AC_ID.findall(old_src)):
                continue
            old_refs = _function_ac_refs(old_src, ast.parse(old_src, filename=rel))
            staged = staging / rel
            if staged.is_file():
                new_src = staged.read_text(encoding="utf-8", errors="replace")
                if new_src != old_src:
                    # A comment-only relabel can leave the obsolete assertion
                    # intact. Review the original citations until the test
                    # actually changes or disappears.
                    present = _test_spans(ast.parse(new_src, filename=rel))
                    rewritten, _ = function_changes(rel, old_src, new_src)
                    old_refs = {k: v for k, v in old_refs.items()
                                if k in present and rel + k not in rewritten}
        except (OSError, SyntaxError, RecursionError) as exc:
            print(f"WARNING (S6 advisory): cannot inspect {rel}: {exc}", file=sys.stderr)
            continue
        for suffix, refs in sorted(old_refs.items()):
            nodeid = rel + suffix
            if nodeid in removed:
                continue
            for ac in sorted(refs & superseded):
                advisories.append(
                    f"{ac} is superseded in ERD-DELTA.md — review existing test {nodeid}"
                )
    return advisories


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tests-dir", required=True)
    parser.add_argument("--staging")
    parser.add_argument("--approved")
    parser.add_argument("--repo-tests")
    args = parser.parse_args()

    test_dir = Path(args.tests_dir)
    if not test_dir.is_dir():
        print("--tests-dir must be a directory", file=sys.stderr)
        return 2

    allowed: set[str] | None = None
    if args.staging and args.repo_tests:
        allowed = _changed_test_files(Path(args.staging), Path(args.repo_tests))
    findings = whole_world_findings(test_dir, allowed)
    if args.staging and args.approved and args.repo_tests:
        findings += _carried_citations(
            Path(args.staging),
            Path(args.approved),
            Path(args.repo_tests),
        )
    for finding in findings:
        print(f"S6 {finding}", file=sys.stderr)
    if args.staging and args.repo_tests:
        # This optional check cannot change the verdict of the two S6 gates.
        try:
            for advisory in _superseded_advisories(
                Path(args.staging), Path(args.approved) if args.approved else None,
                Path(args.repo_tests),
            ):
                print(f"WARNING (S6 advisory): {advisory}", file=sys.stderr)
        except (ImportError, OSError, ValueError, RecursionError) as exc:
            print(f"WARNING (S6 advisory): incomplete superseded AC scan: {exc}", file=sys.stderr)
    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
