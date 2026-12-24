#!/usr/bin/env python3
"""Compute and write a freeze's DELTA-v{n}.json (D-31 affected-subtree reset).

Extracted from refreeze.sh's inline heredoc so the delta computation has a real
producer test (correction-log meta-rule: adapters need a real producer test).
refreeze.sh invokes `main()` from the repo root with the previous freeze's
node-ids, changed/removed test files, and changed contract ids already written
to .pipeline-state/. The pure `compute_changed_tests` below is what the D-116
guard lives in and what the selftest pins directly.

changed_tests granularity (finding-1 fix): the delta records changed tests at
FUNCTION level, not file level. refreeze.sh snapshots each staged test file's
pre-apply source under .pipeline-state/old-tests/; the new source is the
applied tree. A runnable test is changed iff its executable function AST
changed (or it is newly added); leading test docstrings, comments, formatting,
and whitespace are nonbehavioral. A content-bearing change OUTSIDE every test function
(fixtures, helpers, imports, module constants) can alter test meaning without
any test body changing, so it conservatively falls back to file-level scope —
an over-run, never an under-run that could green a milestone without running
the affected test. Comment-only and whitespace-only changes are noise (the
v87 two-comment-line class, D-116): they cannot change meaning and never
widen the delta. DELTA files written by this producer carry
"changed_tests_granularity": "function"; consumers slice function-granular
deltas without ownership trimming (an unpinned new test must never be silently
discarded — testchat v99: the AC-161 oracle rode no test_mapping pin, so the
file-granular slice emptied its task and the default verdict could pass
without running it).
"""
from __future__ import annotations

import ast
import copy
import difflib
import json
import re
import sys
from pathlib import Path


# contracts.json rules that belong to one inventory file. A later freeze lists
# other files, so each DELTA keeps its own copy (D-288).
PER_FILE_RULES = ("smoke_checks", "no_edit_files", "prototype_refs", "modules")


def file_rules(contracts: dict) -> dict[str, object]:
    files = set(contracts.get("files", []))
    rules: dict[str, object] = {}
    for key in PER_FILE_RULES:
        value = contracts.get(key) or {}
        rules[key] = ([f for f in value if f in files] if isinstance(value, list)
                      else {f: v for f, v in value.items() if f in files})
    return rules


def family_of(node_id: str) -> str:
    """The stable family of a test node-id: module-prefix + bare test name,
    parametrization stripped. Matches validate-plan.py's _id_family."""
    module, sep, tail = node_id.rpartition("::")
    return module + "::" + tail.split("[", 1)[0] if sep else node_id


def _filtered_lines(src: str) -> list[tuple[int, str]]:
    """(original_lineno, line) pairs for every line that can carry meaning:
    non-blank, non-comment. Comment/whitespace-only changes are the D-116
    noise class and must never widen the delta, wherever they sit."""
    return [
        (i, line)
        for i, line in enumerate(src.splitlines(keepends=True), 1)
        if line.strip() and not line.strip().startswith("#")
    ]


def _test_spans(tree):
    """{node-id family suffix: (start_lineno, end_lineno)} for every test
    function (def test_* and Test* class methods), including decorators."""
    spans: dict[str, tuple[int, int]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name.startswith("test"):
            start = min((d.lineno for d in node.decorator_list),
                        default=node.lineno)
            spans[f"::{node.name}"] = (start, node.end_lineno)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for m in node.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and m.name.startswith("test"):
                    start = min((d.lineno for d in m.decorator_list),
                                default=m.lineno)
                    spans[f"::{node.name}::{m.name}"] = (start, m.end_lineno)
    return spans


def _slice_lines(src: str, start: int, end: int) -> list[str]:
    return [
        ln for ln in src.splitlines(keepends=True)[start - 1:end]
        if ln.strip() and not ln.strip().startswith("#")
    ]


def _module_docstring_span(tree) -> tuple[int, int] | None:
    """(start_lineno, end_lineno) of the module docstring, or None. The module
    docstring is the first statement when it is a bare string literal — a
    documentation string that cannot change any test's runtime meaning, so an
    edit confined to it is meaning-neutral like a comment (the v103 class:
    one docstring edit re-ran five model-lifecycle tests via the file-level
    fallback). Function/class docstrings are NOT module docstrings: they live
    inside a test span and are handled by the per-function comparison."""
    body = getattr(tree, "body", [])
    if body and isinstance(body[0], ast.Expr) \
            and isinstance(getattr(body[0].value, "value", None), str):
        return (body[0].lineno, body[0].end_lineno)
    return None


def _in_span(lineno: int, span: tuple[int, int] | None) -> bool:
    return span is not None and span[0] <= lineno <= span[1]


def _semantic_function(node: ast.AST) -> str:
    """Stable function meaning for delta scope (D-140).

    Location, formatting, comments, and the function's leading docstring do
    not affect the executable test body.  Removing that docstring before the
    AST dump keeps documentation-only edits out of runnable changed_tests.
    """
    clone = copy.deepcopy(node)
    body = getattr(clone, "body", [])
    if body and isinstance(body[0], ast.Expr) \
            and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        clone.body = body[1:]
    return ast.dump(clone, include_attributes=False)


def _test_nodes(tree: ast.Module) -> dict[str, ast.AST]:
    """Test-family suffix -> function node, matching _test_spans."""
    nodes: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name.startswith("test"):
            nodes[f"::{node.name}"] = node
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and method.name.startswith("test"):
                    nodes[f"::{node.name}::{method.name}"] = method
    return nodes


def static_nodeids(root: Path) -> set[str]:
    ids = set()
    for path in (root / "tests").rglob("*.py"):
        if path.name.startswith("test_") or path.name.endswith("_test.py"):
            tree = ast.parse(path.read_text(), filename=str(path))
            ids.update(f"{path.relative_to(root)}{suffix}" for suffix in _test_nodes(tree))
    return ids


def function_changes(
    file_path: str,
    old_src: str,
    new_src: str,
) -> tuple[set[str], bool]:
    """Function-level diff of one test file.

    Returns (families, infra):
    - families: node-id families whose executable test-function AST changed or
      that are newly added (docstring/comment/formatting deltas ignored).
    - infra: True when a content-bearing line outside every test-function
      span changed (imports, fixtures, helpers, module constants) — test
      MEANING can change there without any test body changing, so the caller
      falls back to file-level scope for this file.
    A file that cannot be parsed (SyntaxError) or diffed is conservative
    infra: full file-level scope, never a silent under-scope.
    """
    old_lines = _filtered_lines(old_src)
    new_lines = _filtered_lines(new_src)
    if [ln for _, ln in old_lines] == [ln for _, ln in new_lines]:
        return set(), False
    try:
        old_tree = ast.parse(old_src, filename=file_path)
        new_tree = ast.parse(new_src, filename=file_path)
    except SyntaxError:
        return set(), True
    # A change confined to the MODULE DOCSTRING is meaning-neutral (like a
    # comment): drop the docstring's lines and re-test equality before the
    # infra check, so a docstring-only edit scopes nothing instead of tripping
    # the file-level fallback (v103 re-ran five model-lifecycle tests for one
    # docstring edit). Fixtures, imports, helpers, and module constants stay
    # meaning-bearing and keep the conservative fallback below.
    old_doc = _module_docstring_span(old_tree)
    new_doc = _module_docstring_span(new_tree)
    old_lines = [(i, ln) for i, ln in old_lines if not _in_span(i, old_doc)]
    new_lines = [(i, ln) for i, ln in new_lines if not _in_span(i, new_doc)]
    if [ln for _, ln in old_lines] == [ln for _, ln in new_lines]:
        return set(), False
    old_spans = _test_spans(old_tree)
    new_spans = _test_spans(new_tree)
    old_nodes = _test_nodes(old_tree)
    new_nodes = _test_nodes(new_tree)
    families: set[str] = set()
    for suffix in sorted(set(old_spans) | set(new_spans)):
        if suffix not in old_spans:
            families.add(file_path + suffix)          # newly added test
        elif suffix in new_spans:
            if _semantic_function(old_nodes[suffix]) \
                    != _semantic_function(new_nodes[suffix]):
                families.add(file_path + suffix)      # executable body changed
        # else: removed test — the removed node-id term below covers it
    infra = False
    matcher = difflib.SequenceMatcher(
        None, [ln for _, ln in old_lines], [ln for _, ln in new_lines])
    old_bounds = list(old_spans.values())
    new_bounds = list(new_spans.values())
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if any(
            not any(a <= old_lines[i][0] <= b for a, b in old_bounds)
            for i in range(i1, i2)
        ):
            infra = True
        if any(
            not any(a <= new_lines[j][0] <= b for a, b in new_bounds)
            for j in range(j1, j2)
        ):
            infra = True
    return families, infra


def compute_test_delta(
    old_nodeids: set[str],
    new_nodeids: set[str],
    changed_files: set[str],
    removed_files: set[str],
    old_sources: dict[str, str] | None = None,
    new_sources: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return (runnable_changed_tests, retired_tests) for one freeze.

    D-116: a node-id in (old - new) is a *real* removal only when its source
    FILE actually changed in this delta — a staged byte-different edit
    (changed_files) or a REMOVED retirement (removed_files). When the file is
    byte-identical and still present, an id that "disappeared" did so only
    because collection relabeled it: pytest's parametrized `name[chromium]`
    expands with sandbox collect success, static AST emits the bare `name`
    when it does not, so the frozen set flips shape between freezes with no
    spec change. Counting that flip re-runs finished, green work off a phantom
    delta (testchat v77: 60 relabeled node-ids in a byte-identical suite reset
    three already-done tasks). Scope the removed term to files this delta
    actually touched.

    Changed-files term (finding-1 fix): when the pre/post-apply sources are
    supplied, the surviving-id term is FUNCTION-granular — only node-ids whose
    family function_changes marks changed, plus every node-id of a file whose
    infra-level lines changed (conservative file-level fallback). Without
    sources the term falls back to file granularity (the legacy shape; the
    snapshot lives in refreeze.sh and is always supplied in production).
    """
    delta_scope_files = changed_files | removed_files
    removed = {
        n for n in (old_nodeids - new_nodeids)
        if n.split("::")[0] in delta_scope_files
    }
    if old_sources is not None and new_sources is not None:
        infra_files: set[str] = set()
        changed_families: set[str] = set()
        for f in sorted(changed_files):
            if f not in old_sources or f not in new_sources:
                infra_files.add(f)
                continue
            fams, infra = function_changes(
                f, old_sources[f], new_sources[f])
            changed_families |= fams
            if infra:
                infra_files.add(f)
        in_changed_files = {
            n for n in new_nodeids
            if n.split("::")[0] in changed_files
            and (n.split("::")[0] in infra_files
                 or family_of(n) in changed_families)
        }
    else:
        in_changed_files = {
            n for n in new_nodeids if n.split("::")[0] in changed_files
        }
    return sorted(in_changed_files), sorted(removed)


def verdict_only_tests(old_ids: set[str], runnable: list[str],
                      old_sources: dict[str, str], new_sources: dict[str, str]) -> set[str]:
    """Prove unchanged test bodies in a widened file; unknown cases stay owned."""
    candidates: dict[str, list[str]] = {}
    for node in old_ids.intersection(runnable):
        candidates.setdefault(node.split("::", 1)[0], []).append(node)
    siblings = set()
    for file, nodes in candidates.items():
        if file not in old_sources or file not in new_sources:
            continue
        try:
            before = _test_nodes(ast.parse(old_sources[file]))
            after = _test_nodes(ast.parse(new_sources[file]))
        except SyntaxError:
            continue
        unchanged = {file + suffix for suffix in before.keys() & after.keys()
                     if _semantic_function(before[suffix]) == _semantic_function(after[suffix])}
        siblings.update(n for n in nodes if family_of(n) in unchanged)
    return siblings


def compute_changed_tests(
    old_nodeids: set[str],
    new_nodeids: set[str],
    changed_files: set[str],
    removed_files: set[str],
    old_sources: dict[str, str] | None = None,
    new_sources: dict[str, str] | None = None,
) -> list[str]:
    """Legacy API: union runnable and retired ids.

    New DELTA artifacts keep the two channels separate through
    compute_test_delta(); this wrapper preserves callers that audit the old
    combined bookkeeping shape.
    """
    runnable, retired = compute_test_delta(
        old_nodeids, new_nodeids, changed_files, removed_files,
        old_sources, new_sources,
    )
    return sorted(set(runnable) | set(retired))


def _erd_pins(text: str) -> dict[str, str]:
    """Node-id -> owner-file rows from ERD-DELTA.md's '## Test-to-file mapping'
    section, in both row shapes the planner's _MAP_PIN_RE accepts:
    one-line `* ``node-id`` -> ``file``` and two-line `* ``node-id``` whose
    next non-blank line starts with `-> ``file``` (testchat's v99 shape).
    The continuation line must itself start with the arrow: a following
    bullet is the NEXT row, never this row's owner (the one-line shape used
    to borrow the next row's file — masterlist, 2026-12-05). Rows that name
    no backticked file are not pins: a mapping line without an owner
    resolves nothing."""
    pins: dict[str, str] = {}
    lines = text.splitlines()
    in_section = False
    for i, line in enumerate(lines):
        if line.startswith("## "):
            in_section = line.strip() == "## Test-to-file mapping"
            continue
        if not in_section or not line.lstrip().startswith("*"):
            continue
        ids = re.findall(r"`([^`]+)`", line)
        if not ids:
            continue
        node_id = ids[0].strip()
        m = re.search(r"`[^`]+`\s*->\s*`([^`]+)`", line)
        if m is None:
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j >= len(lines):
                continue
            m = re.match(r"\s*->\s*`([^`]+)`", lines[j])
        if m and m.group(1).strip():
            pins[node_id] = m.group(1).strip()
    return pins


_PIN_ROW_RE = re.compile(r"`([^`]+)`\s*->\s*`([^`]+)`")


def owner_history(approved: Path) -> dict[str, str]:
    """{test family: owner file}, the last owner any freeze stated (D-273):
    every ERD-DELTA-vN.md mapping row in version order, then the current pins.
    Rows are read as the planner reads them."""
    owners: dict[str, str] = {}
    versions = {int(m.group(1)): path for path in approved.glob("ERD-DELTA-v*.md")
                if (m := re.fullmatch(r"ERD-DELTA-v(\d+)\.md", path.name))}
    for version in sorted(versions):
        text = versions[version].read_text()
        section = re.search(r"^##\s+Test-to-file mapping\s*$", text, re.M)
        if section:
            owners.update({family_of(node): owner for node, owner
                           in _PIN_ROW_RE.findall(text[section.end():])})
    contracts = approved / "contracts.json"
    if contracts.is_file():
        pins = json.loads(contracts.read_text()).get("test_mapping") or {}
        owners.update({family_of(node): owner for node, owner in pins.items()})
    return owners


def pin_gate_violations(
    changed_files: list[str],
    old_sources: dict[str, str],
    new_sources: dict[str, str],
    test_mapping: dict[str, str],
    erd_delta: str,
) -> list[str]:
    """Item 1 freeze-time gate: every test function this delta ADDS or
    MODIFIES (the function-granular changed term) must carry an explicit
    owning-file pin in contracts.test_mapping or the ERD-DELTA '## Test-to-file
    mapping' section, at freeze time. A pin matches at FAMILY granularity
    (parametrization stripped), so a bare family is satisfied by a
    `name[chromium]` pin and vice versa.

    The testchat v99 hole: the AC-161 oracle was a genuinely new test riding
    no pin — the file-granular milestone slice emptied its task and the
    default verdict could pass without running it. Grandfathered by design
    (S6/D-128 lesson): infra-level file fallbacks and carried tests are NOT
    gated — requiring a pin for every test in a 50-test file whose fixture
    changed would halt the pipeline. Only functions whose own bytes changed
    must pin. Returns the sorted list of unpinned families; empty = green.
    """
    pins = {family_of(k): v for k, v in (test_mapping or {}).items() if v}
    pins.update({family_of(k): v for k, v in _erd_pins(erd_delta or "").items()})
    unpinned: set[str] = set()
    for f in changed_files:
        new_src = new_sources.get(f)
        if new_src is None:
            continue                     # removed file: no living tests to gate
        fams, _ = function_changes(f, old_sources.get(f, ""), new_src)
        unpinned |= {fam for fam in fams if fam not in pins}
    return sorted(unpinned)


CODE_SUFFIXES = (".js", ".mjs", ".py")
CONCENTRATED = 7          # D-255's number: tests one file owns before it is worth a look


def integration_pins(contracts: dict) -> dict[str, str]:
    """{test: owner file} for the tests declared in contracts.integration_tests (D-249)."""
    pins: dict[str, str] = {}
    for owner, cases in (contracts.get("integration_tests") or {}).items():
        for entry in cases.values():
            tests = entry.get("tests", []) if isinstance(entry, dict) else entry
            if isinstance(tests, list):
                for family in tests:
                    pins.setdefault(family, owner)
    return pins


def test_gaps(contracts: dict, erd_text: str, history: dict[str, str] | None = None,
              living: set[str] | None = None) -> tuple[list[str], list[str], tuple[str, int, int] | None]:
    """Where this freeze's tests leave a file it builds unwatched (D-293, advisory).

    Returns (never, older, crowded). `never`: code files that no living test
    has ever been pinned to. `older`: JavaScript files that only tests of
    earlier freezes are pinned to, so nothing new checks this change. `crowded`:
    (file, its tests, all pinned tests) when one file owns most of the tests
    while another has none, so a fault in one surfaces in the tests of the other.

    `history` is owner_history(): a corrective freeze often says "unchanged from
    vN" instead of repeating its pins. `living` limits it to tests that still exist."""
    now = {family_of(k): v for k, v in integration_pins(contracts).items()}
    now.update({family_of(k): v for k, v in (contracts.get("test_mapping") or {}).items() if v})
    now.update({family_of(k): v for k, v in _erd_pins(erd_text).items()})
    ever = {owner for family, owner in (history or {}).items()
            if living is None or family in living} | set(now.values())
    no_edit = set(contracts.get("no_edit_files") or [])
    built = sorted({f for f in contracts.get("changed_files") or []
                    if isinstance(f, str) and f.endswith(CODE_SUFFIXES)
                    and not f.endswith("__init__.py") and f not in no_edit})
    never = [f for f in built if f not in ever]
    older = [f for f in built if f in ever and f not in now.values() and not f.endswith(".py")]
    counts: dict[str, int] = {}
    for owner in now.values():
        counts[owner] = counts.get(owner, 0) + 1
    crowded = None
    if never and counts:
        owner = max(sorted(counts), key=lambda f: counts[f])
        if counts[owner] >= CONCENTRATED and counts[owner] * 2 > len(now):
            crowded = (owner, counts[owner], len(now))
    return never, older, crowded


def cmd_test_gaps(argv: list[str]) -> int:
    """test-gaps <contracts.json> [ERD-DELTA.md [approved-dir [tests-root]]]:
    print the advisory lines of test_gaps(). Exit 0; 1 only when the contracts
    cannot be read. An unreadable history only makes the warning broader."""
    try:
        contracts = json.loads(Path(argv[0]).read_text())
    except (IndexError, OSError, json.JSONDecodeError) as exc:
        print(f"test-gaps: cannot read contracts: {exc}", file=sys.stderr)
        return 1
    erd = Path(argv[1]) if len(argv) > 1 else None
    erd_text = erd.read_text() if erd is not None and erd.is_file() else ""
    history, living = None, None
    if len(argv) > 3:
        try:
            history = owner_history(Path(argv[2]))
            living = {family_of(n) for n in static_nodeids(Path(argv[3]))}
        except (OSError, ValueError, SyntaxError) as exc:
            history = None
            print(f"test-gaps: earlier test owners not read: {exc}", file=sys.stderr)
    never, older, crowded = test_gaps(contracts, erd_text, history, living)
    if never:
        print(f"WARNING (advisory): no test has ever been pinned to {len(never)} file(s) this "
              f"freeze builds: {', '.join(never)}. A fault there passes its own task and shows up "
              "later, in another file's tests or in review. Pin at least one test to each "
              "(contracts.test_mapping or the ERD-DELTA mapping).")
    if crowded:
        owner, count, total = crowded
        print(f"WARNING (advisory): {owner} owns {count} of {total} pinned tests while the file(s) "
              "above have none. Move each test to the file it really checks.")
    if older:
        print(f"WARNING (advisory): this freeze pins no test to {', '.join(older)}. Tests of "
              "earlier freezes cover them, and nothing new checks this change.")
    return 0


def _lines(p: str) -> list[str]:
    return [line for line in Path(p).read_text().splitlines() if line.strip()]


def main(argv: list[str]) -> int:
    if len(argv) > 1 and argv[1] == "pin-gate":
        return cmd_pin_gate(argv[2:])
    if len(argv) > 1 and argv[1] == "test-gaps":
        return cmd_test_gaps(argv[2:])
    if argv[1] == "static-nodeids":
        print("\n".join(sorted(static_nodeids(Path(".")))))
        return 0
    new_v, nodeids_path = int(argv[1]), argv[2]
    contracts_staged = argv[3] == "1"

    old_nodeids = set(_lines(".pipeline-state/refreeze-old-nodeids"))
    new_nodeids = set(_lines(nodeids_path))
    changed_files = set(_lines(".pipeline-state/refreeze-changed-files"))
    removed_files = set(_lines(".pipeline-state/refreeze-removed-files"))
    old_root = Path(".pipeline-state/old-tests")
    old_sources = {}
    new_sources = {}
    for f in changed_files:
        old_p = old_root / f
        if old_p.is_file():
            old_sources[f] = old_p.read_text()
        new_p = Path(f)
        if new_p.is_file():
            new_sources[f] = new_p.read_text()
    changed_tests, retired_tests = compute_test_delta(
        old_nodeids, new_nodeids, changed_files, removed_files,
        old_sources, new_sources,
    )

    siblings = verdict_only_tests(old_nodeids, changed_tests, old_sources, new_sources)
    changed_tests = sorted(set(changed_tests) - siblings)

    # Old callers that supplied no collection metadata keep legacy behavior.
    evidence = Path(".pipeline-state/refreeze-collected-files")
    uncertain = []
    if evidence.is_file():
        collected_files = set(evidence.read_text().splitlines())
        for node in retired_tests:
            file = node.split("::", 1)[0]
            if (file not in removed_files and file not in collected_files
                    and node != family_of(node) and family_of(node) in new_nodeids):
                uncertain.append(node)
        retired_tests = sorted(set(retired_tests) - set(uncertain))

    # D-86: the TPM's own scope declaration. Until D-86 this was hardcoded [],
    # so the coder's editable set was reachable only through the EM's test
    # mapping — scope, a containment boundary, set implicitly by the mid tier.
    # validate-plan.py's preflight has already proved every entry is an editable
    # inventory member, so copy it through verbatim.
    declared_files: list[str] = []
    if contracts_staged:
        contracts = json.load(open("scripts/.approved/contracts.json"))
        declared_files = [f for f in contracts.get("changed_files", []) if f]
    inventory_files: list[str] = []
    rules: dict[str, object] = {}
    if contracts_staged:
        contracts = json.load(open("scripts/.approved/contracts.json"))
        inventory_files = [f for f in contracts.get("files", []) if f]
        rules = file_rules(contracts)

    delta = {
        "changed_contract_ids": _lines(".pipeline-state/refreeze-changed-contracts"),
        "changed_tests": changed_tests,
        "retired_tests": retired_tests,
        "verdict_only_tests": sorted(siblings),
        "unconfirmed_cases": uncertain,
        "changed_tests_granularity": "function",
        "changed_files": declared_files,
        "inventory_files": inventory_files,
        "file_rules": rules,
    }
    with open(f"scripts/.approved/DELTA-v{new_v}.json", "w") as f:
        json.dump(delta, f, indent=2)
    if not (delta["changed_contract_ids"] or changed_tests or siblings or inventory_files):
        print("  D-140: this freeze carries no behavioral build work — its exact "
              "inventory may be empty and the orchestrator will synthesize a "
              "zero-task plan. If implementation is still required, declare its "
              "files in contracts.files and contracts.changed_files, then re-freeze.")
    return 0


def decomposition_warnings(changed, mapping, erd):
    """Review signal only. Count distinct changed families, never browser variants."""
    pins = {family_of(k): v for k, v in mapping.items()}
    pins.update({family_of(k): v for k, v in _erd_pins(erd).items()})
    by_file = {}
    for family in changed:
        owner = pins.get(family)
        if isinstance(owner, str):
            by_file.setdefault(owner, set()).add(family)
    for owner, tests in sorted(by_file.items()):
        if len(tests) >= 7:
            yield (f"D-255 review: {owner} owns {len(tests)} changed test families. "
                   "Check for independent responsibilities before implementation. "
                   "Pin separate basic input, update and failure tests to their producers, "
                   "and check the assembled result separately. Test count alone does not require a split.")


def cmd_pin_gate(argv: list[str]) -> int:
    """Pre-apply freezer gate (item 1): staged change files' new/modified test
    functions must carry owning-file pins. Runs from the repo root with
    --old-root . (current tree = pre-apply sources) and --new-root <staging>
    (the incoming files); pin sources are the staged contracts.json and
    ERD-DELTA.md. Exits 0 when every changed test function is pinned."""
    import argparse
    ap = argparse.ArgumentParser(
        prog="refreeze_delta.py pin-gate", description=__doc__)
    ap.add_argument("--old-root", required=True)
    ap.add_argument("--new-root", required=True)
    ap.add_argument("--test-mapping")
    ap.add_argument("--erd-delta")
    ap.add_argument("files", nargs="*")
    args = ap.parse_args(argv)
    if not args.files:
        # vortex v47: a hand-run gate given no files exited 0 having examined
        # nothing. Derive the list the way refreeze.sh does: every staged
        # file under tests/ that is new or differs from the current tree.
        tests_dir = Path(args.new_root) / "tests"
        if tests_dir.is_dir():
            for p in sorted(tests_dir.rglob("*")):
                if not p.is_file():
                    continue
                rel = p.relative_to(args.new_root).as_posix()
                old_p = Path(args.old_root) / rel
                if not old_p.is_file() or old_p.read_bytes() != p.read_bytes():
                    args.files.append(rel)
    old_sources: dict[str, str] = {}
    new_sources: dict[str, str] = {}
    for f in args.files:
        old_p = Path(args.old_root) / f
        if old_p.is_file():
            old_sources[f] = old_p.read_text()
        new_p = Path(args.new_root) / f
        if new_p.is_file():
            new_sources[f] = new_p.read_text()
    test_mapping: dict[str, str] = {}
    if args.test_mapping and Path(args.test_mapping).is_file():
        c = json.load(open(args.test_mapping))
        mapping = c.get("test_mapping", {})
        if isinstance(mapping, dict):
            test_mapping = dict(mapping)
        # D-249 declarations pin changed tests even before the full
        # boundary validator checks the collected node IDs.
        for family, owner in integration_pins(c).items():
            test_mapping.setdefault(family, owner)
    erd = ""
    if args.erd_delta and Path(args.erd_delta).is_file():
        erd = Path(args.erd_delta).read_text()
    bad = pin_gate_violations(
        args.files, old_sources, new_sources, test_mapping, erd)
    changed = {fam for f in args.files if f in new_sources
               for fam in function_changes(f, old_sources.get(f, ""), new_sources[f])[0]}
    checked = len(changed)
    for warning in decomposition_warnings(changed, test_mapping, erd):
        print(warning, file=sys.stderr)
    print(f"pin gate: {checked} changed test function(s) checked in "
          f"{len(args.files)} changed test file(s)", file=sys.stderr)
    if bad:
        print(f"PIN GATE FAIL: {len(bad)} changed test function(s) carry no "
              "owning-file pin:", file=sys.stderr)
        for fam in bad:
            print(f"  {fam}", file=sys.stderr)
        # D-273: offer the last stated owner. The TPM confirms it by staging it.
        history = owner_history(Path(args.old_root) / "scripts/.approved")
        if known := [fam for fam in bad if fam in history]:
            print("  last stated owners, to copy if still right:", file=sys.stderr)
            for fam in known:
                print(f"  * `{fam}` -> `{history[fam]}`", file=sys.stderr)
        print("  -> name each one's owner file in contracts.test_mapping or the",
              file=sys.stderr)
        print("     ERD-DELTA.md '## Test-to-file mapping' section, and restage.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
