#!/usr/bin/env python3
"""validate-plan.py — mechanical gate on the EM's task plan (D-26, D-28).

The plan (tasks/plan.json) is the EM's only channel of authority. Everything
checkable is checked here, so a bad decomposition fails at VALIDATION, not at
integration:

  - structural: schema shape, no unknown keys, no status field, id format
  - atomicity:  exactly one file per task, unique, under the build lane
  - coverage:   every file in the exact active milestone inventory has one task
  - oracle:     every frozen TPM test node-id that observably exercises this
                delta's inventory (module-level import of a task-owned module,
                or an AST-visible call to a route a task claims) is mapped to
                exactly one task; the rest are carried-forward regression
                tests, COMPUTED here — never EM-emitted (D-57) — whose
                acceptance point is the final full-suite run
  - contracts:  every referenced contract id exists in the frozen contracts
  - DAG:        dependencies exist, no self-deps, acyclic (Kahn)
  - routing:    a mapped test that exercises an HTTP route (AST-visible
                client.<method>("<path>") literal) must not be scheduled
                before the task claiming that route contract — the route
                must be claimed inside the task's dependency closure
  - freshness:  plan.erd_version == scripts/.approved/VERSION

Stdlib only (json/hashlib), matching the orchestrator's pre-flight contract.

Modes:
  validate-plan.py                          validate; exit 0/1
  validate-plan.py --topo                   validate; print task ids in topological order
  validate-plan.py --task ID --field F      print field F of task ID
                                            (F: file|brief|tests|contracts|smoke_check|fingerprint)
                                            smoke_check reads from contracts.json, not the plan
  validate-plan.py --schedule               validate once; per task in topological
                                            order print id, fingerprint and
                                            depends_on (space-joined), tab-separated
  validate-plan.py --affected DELTA.json [DELTA.json ...]
                                            print ids invalidated across re-freezes
                                            delta, including transitive dependents
  validate-plan.py --direct-hits DELTA.json [DELTA.json ...]
                                            --affected without transitive
                                            dependents, plus tasks whose brief or
                                            repair note changed (D-264/D-266)
  validate-plan.py --revised-instructions DELTA.json [DELTA.json ...]
                                            files whose brief or repair note
                                            those freezes changed (D-266)
  validate-plan.py --dependent-ids   frozen node-ids NOT mapped by the plan
                                     whose test file reaches — directly or
                                     transitively through the import graph,
                                     or via a modified conftest.py's
                                     directory subtree — a module an
                                     inventory file defines (created or
                                     modified; src/ layout aware) — the
                                     D-112 verdict adds them. Exit 1 with a
                                     reason on stderr when the selection is
                                     uncertain (missing/unparseable input);
                                     the verdict then runs the full frozen
                                     suite (D-191)
  validate-plan.py --milestone-scope DELTA.json [DELTA.json ...]
                                            print the authoritative milestone
                                            node-id scope (sorted-unique, one per
                                            line): the SAME producer the subtree
                                            scope uses for map_nodeids, consumed
                                            by orchestrate's full-emission EM
                                            prompt (D-130). Raw changed_tests are
                                            file-granular; the frozen test_mapping
                                            pins which tests the milestone owns.
  validate-plan.py --active-inventory DELTA.json [DELTA.json ...]
                                            print the exact ordered active build
                                            inventory, including skipped freezes
                                            and a legitimate empty inventory.
  validate-plan.py --active-erd-context DELTA.json [DELTA.json ...]
                                            print a semantic compact view of every
                                            active freeze's immutable ERD
                                            instructions: current narrative plus
                                            deduplicated briefs, mappings, and DAG.
  validate-plan.py --synthesize-plan [--repair PRIOR SCOPE] DELTA.json [DELTA.json ...]
                                            mechanical plan synthesis (B3-fast
                                            path): print the full plan JSON when
                                            the TPM's ERD-DELTA carries a verbatim
                                            coder brief for every inventory file,
                                            a DAG statement, and an ownership pin
                                            for every milestone node-id — one
                                            deterministic task per file, the EM
                                            never called. Exits 1 with the reasons
                                            when any piece is missing (unbriefed
                                            file, self/reference edges, unpinned
                                            scope id); the orchestrator then falls
                                            back to the EM full emission. Exits 3
                                            (D-261) when a verbatim brief exceeds
                                            MAX_BRIEF_CHARS: the orchestrator halts
                                            for the TPM instead. The plan
                                            still faces the FULL validate() gate —
                                            this command is a producer, never an
                                            authority.
  validate-plan.py --check-brief-lengths ERD-DELTA.md
                                            D-261 refreeze gate: every verbatim
                                            coder brief fits MAX_BRIEF_CHARS;
                                            exit 0/1 naming each oversized brief.
  validate-plan.py --check-finished-code INCOMING
                                            D-319 refreeze gate: no staged
                                            document or brief carries finished
                                            code for the coder to copy
  validate-plan.py --check-instructions ERD CONTRACTS TESTS_DIR
                                            D-270..D-272 refreeze gate: every brief,
                                            dependency and repair note is in a form
                                            the build reads, and test ids and table
                                            columns in briefs match what is declared;
                                            exit 0/1 naming every problem.
  validate-plan.py --test-owners            print the last stated owner file of every
                                            frozen test, from every freeze (D-273)
  validate-plan.py --repair-briefs [PLAN]   restore the TPM's verbatim briefs in a
                                            plan for the current spec (D-275)
  validate-plan.py --diagnosis FILE [CODE]  validate an EM diagnosis; print its verdict.
                                            CODE is the coder's work as it was shown:
                                            blame then needs a line of it (D-332)
  validate-plan.py --spec-preflight OLD NEW
                                                    D-78 freeze-time satisfiability: every
                                                    new/changed route and entry_point in NEW
                                                    (vs OLD, which may not exist yet) must be
                                                    implementable by NEW's contracts.files;
                                                    exit 0/1. Run by refreeze.sh BEFORE the
                                                    human approval prompt.
  validate-plan.py --subtree-scope PRIOR DELTA [DELTA...]
                                            print the delta re-plan scope (JSON)
                                            for a re-freeze: which prior tasks the
                                            delta(s) invalidate, which inventory
                                            files are new, which node-ids the EM
                                            must map, and whether the scope is
                                            trivially mechanically constructible
                                            (Cut 2: exactly one re-emit, no new
                                            files, no contract changes across any
                                            delta — the shell can build the
                                            subtree without an EM call). Loads
                                            PRIOR leniently (it validated against
                                            the PREVIOUS spec, not this one).
                                            Exits 1 with the reason whenever a
                                            subtree re-plan cannot soundly express
                                            the delta — the orchestrator then
                                            falls back to full emission.
  validate-plan.py --merge-subtree PRIOR SUBTREE SCOPE
                                            merge the EM's subtree reply over the
                                            carried-forward PRIOR plan and write
                                            tasks/plan.json ('-' as SUBTREE = the
                                            delta needed no EM tasks). The merged
                                            artifact then faces the FULL validate()
                                            gate unchanged — the D-64 bijection is
                                            a property of the validated artifact,
                                            not of who authored which part.
  validate-plan.py --construct-one-file PRIOR SCOPE [DELTA.json ...]
                                            Cut 2: print the mechanically-
                                            constructed subtree JSON for a
                                            trivial_construct scope — the prior
                                            task's contracts and depends_on
                                            carried through, tests updated to
                                            scope.map_nodeids, and any latest
                                            TPM verbatim brief preferred over
                                            the carried brief.
                                            Refuses (exit 1) if the scope is not
                                            trivial_construct. The output is fed
                                            to --merge-subtree exactly as an EM
                                            subtree reply would be.
  validate-plan.py --repair-closures [PLAN]
                                            best-effort closure auto-repair: add
                                            the depends_on edges the route /
                                            import / browser-D-64 closure checks
                                            would reject on — only when the add
                                            keeps the DAG acyclic — write the
                                            plan, print each edge. Exit 0 always;
                                            validate() runs after and is the
                                            authority. Monotone (edges only push
                                            tests later), so it can never make a
                                            bad plan pass. Run by orchestrate.sh
                                            before the gate.
"""
import ast
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from source_paths import validate_source_path

PLAN = Path("tasks/plan.json")
APPROVED = Path("scripts/.approved")
CONTRACTS = APPROVED / "contracts.json"
NODEIDS = APPROVED / "test-nodeids"
VERSION = APPROVED / "VERSION"

TASK_REQUIRED = {"id", "file", "depends_on", "brief", "contracts", "tests"}
TASK_ALLOWED = TASK_REQUIRED
MAX_BRIEF_CHARS = 2500
# D-89 (plan-gate half): threshold for the brief-overflow hint's ERD prose
# mass. Tuned against testchat history: v63's app.js section transcribed to a
# brief that fit the 2500-char plan-gate limit; v64's did not (12 behavioral
# items on one file → 2697-char brief). The freeze-time advisory was retired
# 2026-08-02 — only the plan-gate hint consumes this now, where the brief is
# actually rejected. Advisory only; the cap is the hard backstop.
ERD_MASS_ADVISORY_THRESHOLD = 2000
ERD_PATH = APPROVED / "ERD.md"
ERD_DELTA_PATH = APPROVED / "ERD-DELTA.md"

# D-133 (delta-only brief enforcement, 2026-08-11 audit item 4): an
# existing-file task's brief must describe only what THIS delta changes, never
# restate carried behavior the delta leaves untouched. em.md has said so in
# prose since v82, but prose is a suggestion, not a rule — and the mechanical
# synthesis lane (B3) copies the TPM's verbatim brief, which legitimately names
# carried symbols for context, so the check cannot simply forbid mentioning
# carried behavior. It must separate TPM-authorized context from EM-introduced
# restatement. The rule (enforced fail-closed in validate(), mirroring the D-89
# "name the source, suggest the fix" shape): for an EXISTING file whose plan
# brief DIVERGES from the TPM verbatim brief, flag any backticked code symbol
# the brief names that (a) is DEFINED in the current on-disk file — i.e.
# carried, pre-existing behavior — AND (b) appears NOWHERE in the ERD-DELTA the
# TPM authored. That symbol is behavior the delta does not change, restated.
#
# DECISIONS — the "do NOT fire / do NOT suggest" boundary (S6, 2026-08-08: an
# over-strict gate that halts every freeze is worse than none — this check
# fails OPEN unless every precondition for a sound verdict holds, and only then
# fails CLOSED with a named, bounded diagnosis):
#   * Verbatim TPM briefs are the authority. A plan brief equal (whitespace-
#     normalized) to the file's `_parse_brief_blocks` block is exempt outright,
#     so the synthesis path can NEVER be rejected by this gate (item-4
#     constraint). The symbol heuristic would already pass such a brief; the
#     explicit equality skip makes it an invariant, not an inference.
#   * No ERD-DELTA.md, or no verbatim brief block for the file → skip. Without
#     the TPM's authored delta there is no ground truth for "what the delta
#     changes"; firing blind is the S6 failure. The gate speaks only when it
#     has an authority to compare against.
#   * A new file (nothing on disk / no defined symbols) carries no behavior to
#     restate → skip. Grandfathering by construction: a symbol the delta
#     introduces is not yet defined in the file, so it can never be flagged;
#     only a symbol the file ALREADY defines can be.
#   * Only backticked identifiers that resolve to a symbol the file DEFINES
#     (def/class/function/const/let/var) fire — never prose, type names, or
#     un-backticked words. The offender list is capped (bounded diagnosis).
# The fix a fired diagnosis points to: drop the restated symbol from the brief;
# or, if the behavior genuinely changes, the TPM's ERD-DELTA must say so — that
# routes to the spec, not to an EM brief rewrite.
DELTA_ONLY_MAX_REPORT = 6
# A code identifier: the atoms we pull from a brief's backticks and match
# against a file's definitions.
_SYMBOL_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Definition sites across the project's two source languages (Python, JS): the
# left-hand side of a def/class/function/const/let/var is a symbol the file
# OWNS. Anything a brief restates from this set is carried behavior.
_DEF_RES = (
    re.compile(r"\bdef\s+([A-Za-z_]\w*)"),
    re.compile(r"\bclass\s+([A-Za-z_]\w*)"),
    re.compile(r"\bfunction\s+([A-Za-z_]\w*)"),
    re.compile(r"\b(?:const|let|var)\s+([A-Za-z_]\w*)\s*="),
)
VERDICTS = {
    "brief_wrong",
    "decomposition_wrong",
    "contract_or_test_wrong",
    "transient_or_environmental",
    "coder_error",
    "insufficient_evidence",
}
HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
# Method-agnostic registration calls (Flask .route/.add_url_rule, FastAPI
# .add_api_route) — a path literal under one of these registers the route
# for ANY method.
ROUTE_REGISTRARS = {"route", "add_api_route", "add_url_rule", "websocket"}

# Carried-forward node-ids computed by the last validate() call (D-57).
# Informational — the final full-suite run covers them regardless.
AUTO_REGRESSION: list = []

# Browser node-ids the gate auto-placed at the DAG's final task (D-64).
# Filled by validate(); the default main() branch writes the corrected
# plan back to disk so every downstream reader sees the gate-owned mapping.
AUTO_PLACED: list = []


def fail(msgs):
    for m in msgs:
        print(f"PLAN GATE FAIL: {m}", file=sys.stderr)
    sys.exit(1)


def load_json(path, what):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        fail([f"{what} not found: {path}"])
    except json.JSONDecodeError as e:
        fail([f"{what} is not valid JSON: {e}"])


def build_dir():
    d = "src/"
    try:
        for line in Path(".gate-paths").read_text().splitlines():
            if line.startswith("build="):
                raw = line.split("=", 1)[1].strip()
                raw = raw[2:] if raw.startswith("./") else raw
                d = raw.rstrip("/") + "/"
    except FileNotFoundError:
        pass
    return d


def seg_matches(t_seg, p_seg):
    """One path segment against one template segment: a {param} segment on
    either side matches anything; otherwise exact. Shared by the plan gate's
    route matcher (template vs concrete test literal) and the D-78 preflight
    (template vs registration-literal template)."""
    if t_seg.startswith("{") and t_seg.endswith("}"):
        return True
    if p_seg.startswith("{") and p_seg.endswith("}"):
        return True
    return t_seg == p_seg


def path_segs(path):
    return [s for s in path.strip("/").split("/") if s]


def contract_ids(contracts):
    ids = set(contracts.get("entry_points", []))
    for key in ("routes", "schemas", "errors", "externals", "ui"):
        for entry in contracts.get(key, []):
            if isinstance(entry, dict) and "id" in entry:
                ids.add(entry["id"])
    return ids


def contract_file_pins(contracts):
    """{contract id: owning source path} from the D-120 file pins. Routes,
    schemas, errors and ui entries pin their owning file via their "file"
    field; entry_points self-pin through their module path (src.api.threads:app
    derives to src/api/threads.py)."""
    pins = {}
    for key in ("routes", "schemas", "errors", "externals", "ui"):
        for entry in contracts.get(key, []):
            if isinstance(entry, dict) and entry.get("id") and entry.get("file"):
                pins[entry["id"]] = entry["file"]
    for ep in contracts.get("entry_points", []):
        if isinstance(ep, str) and ep.startswith("src."):
            pins[ep] = ep.split(":", 1)[0].replace(".", "/") + ".py"
    return pins


def active_delta_paths() -> list[Path]:
    """Return the current milestone's delta range (D-138)."""
    raw = os.environ.get("SWBP_ACTIVE_DELTA_FILES")
    if raw is not None:
        return [Path(line) for line in raw.splitlines() if line.strip()]
    if not VERSION.exists():
        return []
    try:
        frozen_v = int(VERSION.read_text().strip())
    except (OSError, ValueError):
        return []
    latest = APPROVED / f"DELTA-v{frozen_v}.json"
    return [latest] if latest.is_file() else []


def delta_changed_contract_ids(delta_paths: list[Path]) -> set[str]:
    """Union changed contract ids across only the active range (D-138)."""
    ids = set()
    for path in delta_paths:
        delta = load_json(path, "active milestone delta")
        changed = delta.get("changed_contract_ids", []) \
            if isinstance(delta, dict) else None
        if not isinstance(changed, list) or not all(
            isinstance(contract_id, str) for contract_id in changed
        ):
            fail([f"active milestone delta {path} has invalid "
                  "changed_contract_ids — expected an array of strings"])
        ids.update(changed)
    return ids


def active_inventory_files(
    delta_paths: list[Path], contracts: dict,
) -> list[str]:
    """Exact ordered build inventory for the active milestone (D-140).

    New freezes snapshot contracts.files in each DELTA.  A skipped-freeze
    milestone is the ordered union of those snapshots, including a genuinely
    empty snapshot.  If every delta predates the field, retain the historical
    contracts.files behavior.  During a mixed-format migration, legacy
    entries contribute only their explicit changed_files and changed-contract
    owners; accumulated standing inventory is never reintroduced.
    """
    deltas = [load_json(path, "active milestone delta") for path in delta_paths]
    if not deltas or not any("inventory_files" in d for d in deltas):
        return list(contracts.get("files", []))
    pins = contract_file_pins(contracts)
    ordered: list[str] = []
    for path, delta in zip(delta_paths, deltas):
        if "inventory_files" in delta:
            files = delta.get("inventory_files")
            if not isinstance(files, list) or not all(
                isinstance(item, str) for item in files
            ):
                fail([f"active milestone delta {path} has invalid "
                      "inventory_files — expected an array of strings"])
        else:
            files = list(delta.get("changed_files", []))
            files += [
                pins[contract_id]
                for contract_id in delta.get("changed_contract_ids", [])
                if contract_id in pins
            ]
        for file_path in files:
            if file_path not in ordered:
                ordered.append(file_path)
    return ordered


def active_contracts(contracts: dict, delta_paths: list[Path]) -> dict:
    """The frozen contracts with every active file's own rules (D-288).

    contracts.json holds per-file rules (refreeze_delta.PER_FILE_RULES) only for
    the newest freeze's files. A correction frozen mid-build replaces that list,
    so the unfinished files of the earlier freeze lost their smoke check, edit
    lock, promised exports and prototype. Each DELTA keeps its own rules; a file
    follows the newest active freeze that lists it, and contracts.json for its
    own files."""
    merged = dict(contracts)
    seen = set(contracts.get("files", []))
    for path in reversed(delta_paths):
        delta = load_json(path, "active milestone delta")
        earlier = [f for f in delta.get("inventory_files", []) if f not in seen]
        seen.update(earlier)
        for key, kept in delta.get("file_rules", {}).items():
            if not any(f in kept for f in earlier):
                continue
            if isinstance(kept, list):
                merged[key] = [*merged.get(key, []), *(f for f in earlier if f in kept)]
            else:
                merged[key] = {**merged.get(key, {}), **{f: kept[f] for f in earlier if f in kept}}
    return merged


def load_active_contracts() -> dict:
    return active_contracts(load_json(CONTRACTS, "frozen contracts"), active_delta_paths())


def _delta_version(path: Path) -> int | None:
    match = re.search(r"DELTA-v(\d+)\.json$", path.name)
    return int(match.group(1)) if match else None


def _git_erd_delta_at_freeze(delta_path: Path) -> str | None:
    """Recover a pre-D-140 instruction slice from its freeze commit."""
    try:
        try:
            git_path = delta_path.resolve().relative_to(Path.cwd().resolve()).as_posix()
        except ValueError:
            git_path = delta_path.as_posix()
        commit = subprocess.run(
            ["git", "log", "-1", "--format=%H", "--diff-filter=A", "--",
             git_path],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        if not commit:
            return None
        return subprocess.run(
            ["git", "show", f"{commit}:{ERD_DELTA_PATH.as_posix()}"],
            capture_output=True, text=True, check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def active_erd_delta_texts(
    delta_paths: list[Path],
) -> list[tuple[int | None, str]]:
    """Per-freeze instruction slices for the active range (D-140).

    Modern freezes carry immutable ERD-DELTA-vN.md files.  Historical Git
    freezes are recovered from the commit that introduced DELTA-vN.json.
    Synthetic/pre-Git legacy fixtures retain the old current-file fallback;
    a modern delta missing its immutable snapshot fails closed.
    """
    out: list[tuple[int | None, str]] = []
    legacy_fallback = False
    for delta_path in delta_paths:
        delta = load_json(delta_path, "active milestone delta")
        version = _delta_version(delta_path)
        versioned = APPROVED / f"ERD-DELTA-v{version}.md" \
            if version is not None else None
        if versioned is not None and versioned.is_file():
            out.append((version, versioned.read_text()))
            continue
        recovered = _git_erd_delta_at_freeze(delta_path)
        if recovered is not None:
            out.append((version, recovered))
            continue
        if "inventory_files" in delta:
            if not (
                delta.get("inventory_files")
                or delta.get("changed_contract_ids")
                or delta.get("changed_tests")
            ):
                continue
            fail([f"active milestone instruction snapshot missing for "
                  f"{delta_path}: expected {versioned}; cannot safely plan "
                  "a range after losing one freeze's ERD-DELTA"])
        legacy_fallback = True
    if legacy_fallback:
        if not ERD_DELTA_PATH.is_file():
            return out
        out.append((_delta_version(delta_paths[-1]), ERD_DELTA_PATH.read_text()))
    return out


def toposort(tasks):
    """Kahn's algorithm. Returns ordered id list, or None on a cycle."""
    ids = [t["id"] for t in tasks]
    deps = {t["id"]: set(t["depends_on"]) for t in tasks}
    order = []
    ready = sorted(i for i in ids if not deps[i])
    while ready:
        n = ready.pop(0)
        order.append(n)
        newly = []
        for i in ids:
            if n in deps[i]:
                deps[i].discard(n)
                if not deps[i] and i not in order and i not in ready:
                    newly.append(i)
        ready.extend(sorted(newly))
    return order if len(order) == len(ids) else None


def fingerprint(task):
    return hashlib.sha256(
        json.dumps(task, sort_keys=True).encode()
    ).hexdigest()


def _contract_inventory_membership_errors(contracts):
    """Return carried metadata whose file is outside contracts.files.

    `no_edit_files` and `smoke_checks` are accumulated scalar surfaces: the
    staged contracts merge carries them forward when a delta omits them.  A
    later milestone may replace `files` with a smaller inventory, leaving one
    of those carried entries stranded.  The plan gate has always rejected that
    state; D-179 shares the same check with the freeze preflight so the invalid
    merged artifact is rejected before it costs a plan/refreeze cycle.

    Shape validation belongs to contracts.schema.json.  This helper only
    speaks when the relevant values have the expected container types.
    """
    raw_files = contracts.get("files", [])
    if not isinstance(raw_files, list):
        return []
    files = {f for f in raw_files if isinstance(f, str)}
    errs = []

    no_edit = contracts.get("no_edit_files", [])
    if isinstance(no_edit, list):
        stray_no_edit = sorted(
            f for f in no_edit if isinstance(f, str) and f not in files)
        if stray_no_edit:
            errs.append(
                "contracts.no_edit_files entries not in the ERD inventory "
                f"(files): {stray_no_edit}"
            )

    smoke_checks = contracts.get("smoke_checks", {})
    if isinstance(smoke_checks, dict):
        for sc_file in sorted(
                f for f in smoke_checks if isinstance(f, str) and f not in files):
            errs.append(
                f"smoke_checks key '{sc_file}' is not in contracts.files — "
                f"drop a carried check with remove.smoke_checks (D-228)"
            )
    proto = contracts.get("prototype_refs", {})
    if isinstance(proto, dict):
        for src in sorted(f for f in proto if isinstance(f, str) and f not in files):
            errs.append(
                f"prototype_refs key '{src}' is not in contracts.files — "
                f"drop a carried reference with remove.prototype_refs (D-235)"
            )
    modules = contracts.get("modules", {})
    if isinstance(modules, dict):
        for src in sorted(f for f in modules if isinstance(f, str) and f not in files):
            errs.append(
                f"modules key '{src}' is not in contracts.files — "
                f"drop a carried module with remove.modules (D-238)"
            )
    return errs


# D-238: the module gate reads exported names from JavaScript and Python
# files only (code_surface.py); a module contract on any other file could
# never be checked, so it is refused at the freeze, not discovered at a task.
MODULE_LANGUAGES = (".js", ".mjs", ".py")
_EXPORT_NAME = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


def _host_check_errors(contracts):
    checks = contracts.get("host_checks", [])
    if (not isinstance(checks, list)
            or any(not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name)
                   for name in checks) or len(checks) != len(set(checks))):
        return ["contracts.host_checks must list unique lowercase check IDs (D-247)"]
    return []


def _boundary_errors(contracts, nodeids=None):
    """Check the standing D-248 promises, including owners outside this delta."""
    mutations = contracts.get("critical_mutations", [])
    if not isinstance(mutations, list):
        return ["contracts.critical_mutations must be an array"]
    for i, m in enumerate(mutations):
        try:
            if (not isinstance(m, dict) or set(m) != {"file", "find", "replace", "test"}
                    or any(not isinstance(v, str) or "\n" in v or "\r" in v or "\0" in v
                           for v in m.values())
                    or not m["find"] or m["find"] == m["replace"] or m in mutations[:i]
                    or not m["test"].startswith("tests/") or "::" not in m["test"]
                    or (nodeids is not None and m["test"] not in nodeids)):
                raise ValueError("expected a unique one-line edit and exact frozen test ID")
            validate_source_path(m["file"])
        except (ValueError, OSError) as exc:
            return [f"contracts.critical_mutations[{i}]: {exc}"]
    boundaries = contracts.get("module_boundaries", {})
    if not isinstance(boundaries, dict):
        return ["contracts.module_boundaries must map owner files to promises"]
    errors = []
    frozen = None if nodeids is None else {_id_family(n) for n in nodeids}
    shared = contracts.get("integration_tests", {})
    if not isinstance(shared, dict):
        return ["contracts.integration_tests must map owner files to feature interactions"]
    mapping = contracts.get("test_mapping", {})
    owners = {}
    for owner, cases in shared.items():
        where = f"contracts.integration_tests[{owner}]"
        try:
            validate_source_path(owner)
            if owner not in contracts.get("files", []) and not Path(owner).is_file():
                raise ValueError("owner absent from inventory and source tree")
        except (ValueError, OSError) as exc:
            errors.append(f"{where}: {exc}")
        if not isinstance(cases, dict) or not cases:
            errors.append(f"{where} requires named feature interactions")
            continue
        for feature, entry in cases.items():
            if not feature.strip():
                errors.append(f"{where}.{feature} requires a non-blank feature name")
                continue
            if isinstance(entry, dict):
                if set(entry) != {"tests", "participants"}:
                    errors.append(f"{where}.{feature} object form requires exactly 'tests' and 'participants'")
                    continue
                pins = entry.get("tests")
                participants = entry.get("participants")
                if (not isinstance(participants, list) or not participants
                        or any(not isinstance(p, str) for p in participants)
                        or len(set(participants)) != len(participants)):
                    errors.append(f"{where}.{feature}.participants requires unique file paths")
                    continue
                bad_participant = False
                for p in participants:
                    try:
                        validate_source_path(p)
                        if p not in contracts.get("files", []) and not Path(p).is_file():
                            raise ValueError(f"{p} absent from inventory and source tree")
                    except (ValueError, OSError) as exc:
                        errors.append(f"{where}.{feature}.participants: {exc}")
                        bad_participant = True
                if bad_participant:
                    continue
            elif isinstance(entry, list):
                pins = entry
            else:
                errors.append(f"{where}.{feature} requires unique bare test families")
                continue
            if (not isinstance(pins, list) or not pins
                    or any(not isinstance(n, str) or not re.fullmatch(r"\S+::[^\[\s]+", n)
                           or _id_family(n) != n for n in pins) or len(set(pins)) != len(pins)):
                errors.append(f"{where}.{feature} requires unique bare test families")
                continue
            for pin in pins:
                if owners.setdefault(pin, owner) != owner:
                    errors.append(f"{where}.{feature}: conflicting behavior owners for {pin}")
                if frozen is not None and pin not in frozen:
                    errors.append(f"{where}.{feature}: missing frozen test {pin}")
                if isinstance(mapping, dict) and any(_id_family(n) == pin and path != owner
                                                     for n, path in mapping.items()):
                    errors.append(f"{where}.{feature}: map {pin} to its behavior owner {owner}")
    prose = {"responsibility", "owns", "compatibility", "failure"}
    for owner, spec in boundaries.items():
        where = f"contracts.module_boundaries[{owner}]"
        if (not isinstance(spec, dict) or
                set(spec) - {"baseline_tests"} != prose | {"consumers", "producer_tests"}):
            errors.append(f"{where} requires responsibility, owns, compatibility, failure, "
                          "producer_tests and consumers, with optional baseline_tests")
            continue
        for field in sorted(prose):
            if not isinstance(spec[field], str) or not spec[field].strip():
                errors.append(f"{where}.{field} must be nonblank text")
        consumers = spec["consumers"]
        if not isinstance(consumers, dict) or not consumers or owner in consumers:
            errors.append(f"{where} needs consumers distinct from the owner")
            continue
        producer = spec["producer_tests"]
        # D-255: opt in by naming the elementary behaviors that would
        # otherwise disappear behind end-to-end checks. Reuse the standing
        # producer verdict, including when only a consumer is being edited.
        if "baseline_tests" in spec:
            basics = spec["baseline_tests"]
            if (not isinstance(basics, dict) or not basics
                    or any(not isinstance(label, str) or not label.strip()
                           or not isinstance(node, str) for label, node in basics.items())
                    or len(set(basics.values())) != len(basics)):
                errors.append(f"{where}.baseline_tests requires distinct behavior -> test pairs")
            elif isinstance(producer, list):
                for label, node in basics.items():
                    if node not in producer:
                        errors.append(f"{where}.baseline_tests: {label} requires producer test {node}")
                    pins = {path for key, path in mapping.items() if _id_family(key) == node
                            and isinstance(path, str)} if isinstance(mapping, dict) else set()
                    if pins != {owner} or owners.get(node, owner) != owner:
                        errors.append(f"{where}.baseline_tests: pin {node} to {owner} in test_mapping")
        for path, tests in [(owner, producer), *consumers.items()]:
            try:
                validate_source_path(path)
                if path not in contracts.get("files", []) and not Path(path).is_file():
                    raise ValueError(f"{path} is neither inventoried nor present")
            except (ValueError, OSError) as exc:
                errors.append(f"{where}: {exc}")
            if (not isinstance(tests, list) or not tests
                    or any(not isinstance(t, str) or not re.fullmatch(r"\S+::[^\[\s]+", t)
                           or _id_family(t) != t for t in tests)
                    or len(set(tests)) != len(tests)):
                errors.append(f"{where} needs unique bare test families for {path}")
                continue
            if path != owner and isinstance(producer, list) and any(t in producer for t in tests):
                errors.append(f"{where} needs independent producer and consumer tests")
            if frozen is not None:
                for missing in sorted(set(tests) - frozen):
                    errors.append(f"{where}: {path} refers to missing frozen test {missing}")
    return errors


def _module_contract_errors(contracts):
    """D-238: contracts.modules maps a module file to {"exports": [names]}.

    The names are the module's frozen interface: the shell fails a coder task
    whose file does not export one of them. The freeze preflight and the plan
    gate both run this, so a malformed contract is refused before any plan
    or coder call."""
    modules = contracts.get("modules")
    if modules is None:
        return []
    if not isinstance(modules, dict):
        return ["contracts.modules must be an object of module file -> "
                '{"exports": [names]} (D-238)']
    errs = []
    for src, spec in sorted(modules.items()):
        where = f"contracts.modules[{src}]"
        if not str(src).endswith(MODULE_LANGUAGES):
            errs.append(f"{where}: the module gate reads JavaScript and Python "
                        f"only ({', '.join(MODULE_LANGUAGES)}) (D-238)")
        if not isinstance(spec, dict) or set(spec) != {"exports"}:
            errs.append(f'{where} must be exactly {{"exports": [names]}} (D-238)')
            continue
        names = spec["exports"]
        if not isinstance(names, list) or not names:
            errs.append(f"{where}.exports must be a non-empty list (D-238)")
            continue
        bad = [n for n in names if not isinstance(n, str) or not _EXPORT_NAME.match(n)]
        if bad:
            errs.append(f"{where}.exports has names that are not identifiers: "
                        f"{bad} (D-238)")
        dupes = sorted({n for n in names if isinstance(n, str) and names.count(n) > 1})
        if dupes:
            errs.append(f"{where}.exports names {dupes} twice (D-238)")
    return errs


def validate():
    errs = []
    plan = load_json(PLAN, "plan")
    contracts = load_json(CONTRACTS, "frozen contracts")
    if not NODEIDS.exists():
        fail(["frozen test-nodeids missing — run scripts/refreeze.sh first"])
    frozen_nodeids = [
        line.strip() for line in NODEIDS.read_text().splitlines() if line.strip()
    ]

    if not isinstance(plan, dict):
        fail(["plan must be a JSON object"])
    for key in list(plan):
        if key == "regression":
            errs.append(
                "plan carries a 'regression' key — the shell computes the "
                "carried-forward bucket itself; the EM never emits it (D-57)"
            )
        elif key not in ("version", "erd_version", "tasks"):
            errs.append(f"unknown top-level key: {key}")
    for key in ("version", "erd_version"):
        if not isinstance(plan.get(key), int) or plan.get(key, 0) < 1:
            errs.append(f"plan.{key} must be an integer >= 1")
    tasks = plan.get("tasks")
    if not isinstance(tasks, list):
        fail(errs + ["plan.tasks must be an array"])

    # freshness — a plan derived from a superseded ERD is stale
    if VERSION.exists():
        frozen_v = int(VERSION.read_text().strip())
        if isinstance(plan.get("erd_version"), int) and plan["erd_version"] != frozen_v:
            errs.append(
                f"plan is stale: erd_version={plan['erd_version']} but frozen "
                f"VERSION={frozen_v} — the EM must re-derive from the current ERD"
            )

    delta_paths = active_delta_paths()
    inventory = active_inventory_files(delta_paths, contracts)
    errs.extend(_contract_inventory_membership_errors(contracts))
    errs.extend(_module_contract_errors(contracts))
    errs.extend(_boundary_errors(contracts, frozen_nodeids))
    errs.extend(_host_check_errors(contracts))
    contracts = active_contracts(contracts, delta_paths)
    deltas = [load_json(path, "active milestone delta") for path in delta_paths]
    runnable = runnable_milestone_ids(deltas, contracts, set(frozen_nodeids))
    if not tasks:
        changed_contracts = delta_changed_contract_ids(delta_paths)
        if inventory or changed_contracts or runnable:
            fail(errs + [
                "plan.tasks may be empty only when the active milestone has "
                "no inventory files, changed contracts, or runnable changed "
                f"tests; found inventory={inventory}, "
                f"contracts={sorted(changed_contracts)}, "
                f"tests={sorted(runnable)}"
            ])
        if errs:
            fail(errs)
        AUTO_PLACED.clear()
        AUTO_REGRESSION.clear()
        return plan, []

    lane = build_dir()
    ids, files = [], []
    for i, t in enumerate(tasks):
        where = f"tasks[{i}]"
        if not isinstance(t, dict):
            errs.append(f"{where} is not an object")
            continue
        if "status" in t or "state" in t or "done" in t:
            errs.append(
                f"{where} carries a status field — the orchestrator owns all "
                "state; the EM never marks anything done (D-26)"
            )
        missing = TASK_REQUIRED - set(t)
        if missing:
            errs.append(f"{where} missing keys: {sorted(missing)}")
            continue
        unknown = set(t) - TASK_ALLOWED
        if unknown:
            errs.append(f"{where} unknown keys: {sorted(unknown)}")
        tid = t["id"]
        where = f"task {tid}"
        if not isinstance(tid, str) or not tid.startswith("T") or not tid[1:].isdigit():
            errs.append(f"{where}: id must match ^T[0-9]+$")
        ids.append(tid)
        f = t["file"]
        try:
            validate_source_path(f, lane)
        except (OSError, ValueError) as exc:
            errs.append(f"{where}: unsafe source destination: {exc}")
        files.append(f)
        if not isinstance(t["brief"], str) or not t["brief"].strip():
            errs.append(f"{where}: brief must be a non-empty string")
        elif len(t["brief"]) > MAX_BRIEF_CHARS:
            # D-89: name the file's ERD prose mass if we can compute it —
            # the future TPM should see "the spec is oversized," not "the EM
            # wrote long," so a re-freeze routes to the spec rather than
            # another actor swap.
            hint = ""
            try:
                erd_text = ERD_PATH.read_text()
                mass = _erd_mass_per_file(erd_text, contracts.get("files", []))
                fm = mass.get(f)
                if fm is not None:
                    hint = (
                        f" (the ERD section for {f} is {fm} chars"
                        + (f", above the D-89 advisory threshold "
                           f"{ERD_MASS_ADVISORY_THRESHOLD}"
                           if fm > ERD_MASS_ADVISORY_THRESHOLD else "")
                        + ")"
                    )
            except OSError:
                pass
            errs.append(
                f"{where}: brief is {len(t['brief'])} chars (max {MAX_BRIEF_CHARS}) "
                f"— split the task or tighten the brief (Rule 8)"
                + hint
            )
        elif finished := finished_brief_error(f"{where}: brief", f, t["brief"]):
            errs.append(finished)
        for key in ("depends_on", "contracts", "tests"):
            if not isinstance(t[key], list) or not all(isinstance(x, str) for x in t[key]):
                errs.append(f"{where}: {key} must be an array of strings")
        if isinstance(t.get("tests"), list) and not t["tests"]:
            smoke_checks = contracts.get("smoke_checks", {})
            if f not in smoke_checks:
                errs.append(
                    f"{where}: no mapped tests and no smoke_check in contracts for "
                    f"{f!r} — every task needs an acceptance signal"
                )

    if errs:
        fail(errs)

    # uniqueness — one task per file, one file per task
    for coll, what in ((ids, "task id"), (files, "task file")):
        dupes = sorted({x for x in coll if coll.count(x) > 1})
        if dupes:
            errs.append(f"duplicate {what}(s): {dupes} — one file per task, one task per file")

    id_set = set(ids)
    for t in tasks:
        for d in t["depends_on"]:
            if d == t["id"]:
                errs.append(f"task {t['id']} depends on itself")
            elif d not in id_set:
                errs.append(f"task {t['id']} depends on unknown task {d}")

    # ERD inventory coverage — exact bijection with contracts.files
    missing_tasks = sorted(set(inventory) - set(files))
    extra_files = sorted(set(files) - set(inventory))
    if missing_tasks:
        errs.append(f"ERD inventory files with no task: {missing_tasks}")
    if extra_files:
        errs.append(f"tasks target files not in the ERD inventory: {extra_files}")

    # smoke_check executability — every value in contracts.smoke_checks must be
    # a real shell command, not prose. bash -n only checks syntax (prose is
    # syntactically valid), so we also verify the first token resolves to an
    # executable via `command -v`.
    for sc_file, sc_cmd in contracts.get("smoke_checks", {}).items():
        result = subprocess.run(
            ["bash", "-n", "-c", sc_cmd],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            errs.append(
                f"smoke_checks['{sc_file}'] is not valid shell syntax: "
                f"{sc_cmd!r} — bash -n says: {result.stderr.strip()}"
            )
        else:
            first_token = sc_cmd.split()[0] if sc_cmd.strip() else ""
            if first_token:
                # The token comes from TPM-authored contracts.smoke_checks —
                # untrusted text. It MUST NOT be interpolated into the shell
                # word (`command -v $tok` ran `$(...)`, backticks, and
                # `foo;payload` on the host at validation time). Pass it as a
                # positional arg so bash treats it as data, never syntax; `--`
                # guards a token that begins with '-'.
                cv = subprocess.run(
                    ["bash", "-c", 'command -v -- "$1"', "bash", first_token],
                    capture_output=True, text=True
                )
                if cv.returncode != 0:
                    errs.append(
                        f"smoke_checks['{sc_file}'] is not a valid shell command: "
                        f"first token '{first_token}' is not an executable "
                        f"(command -v fails). Value: {sc_cmd!r}"
                    )

    # contract references exist
    known = contract_ids(contracts)
    for t in tasks:
        bad = sorted(set(t["contracts"]) - known)
        if bad:
            errs.append(f"task {t['id']} references unknown contract id(s): {bad}")

    # Claim minimality (finding-2): a task claims only contracts THIS
    # milestone changed plus interfaces its file's work directly depends on
    # (cross-file pins and unpinned interfaces). Unchanged contracts pinned
    # to the task's OWN file are the ride-along pattern — testchat v99: a
    # GET-side 503-mapping task claimed route:PUT/route:DELETE and every
    # schema of its file, dragging unchanged behavior into the milestone's
    # acceptance and over-invalidating later freezes (one task re-ran 20
    # node-ids repeatedly). The TPM's changed_contract_ids declaration is the
    # authority: an id never declared changed in the active D-113 range cannot
    # be claimed by the task owning its file. Greenfield leaves the check inert.
    claim_delta_paths = active_delta_paths()
    if claim_delta_paths:
        for t in tasks:
            ride = ride_along_claims(t, contracts, claim_delta_paths)
            if ride:
                errs.append(
                    f"task {t['id']} claims contract(s) {ride} that are "
                    f"unchanged in the active milestone delta range and "
                    f"pinned to its own file "
                    f"{t['file']!r} — a task claims only contracts this "
                    f"milestone changed and interfaces it directly depends "
                    f"on; unchanged self-owned contracts must not ride "
                    f"(v99: GET-only milestone claiming PUT/DELETE). Trim "
                    f"these claims or the milestone's acceptance and "
                    f"invalidation both over-reach."
                )

    # oracle projection, part 1 — mapped node-ids must exist in the frozen
    # suite and be mapped at most once. Whether every node-id that NEEDS a
    # task has one is checked after the reachability machinery below, which
    # supplies the ownership signal (D-57: the carried-forward bucket is
    # computed, never EM-emitted — testchat M6 proved transcribing 58 ids
    # into JSON is the EM tier's dominant failure mode, and the split is
    # mechanically derivable).
    mapped = [n for t in tasks for n in t["tests"]]
    frozen_set = set(frozen_nodeids)
    unknown_map = sorted(set(mapped) - frozen_set)
    if unknown_map:
        errs.append(f"mapped test node-id(s) not in the frozen suite: {unknown_map}")

    # D-131 (2026-08-08): a node-id mapped to more than one task is
    # resolved gate-owned instead of halted — but ONLY after the pinned
    # relocation and the D-64 browser rule below have settled every
    # authority-driven placement, and after AUTO_PLACED is reset, so the
    # resolution observes the final plan and its notes survive to the
    # report. The EM tier repeatedly fails to honor prose placement rules
    # for backend tests (testchat v88: the storage-quarantine node was
    # placed on BOTH the storage task and the api/threads task twice in a
    # row, despite the ERD stating one owner). Same philosophy as D-64: a
    # deterministic placement rule is gate-owned, not EM-owned. The rule:
    # the node's acceptance point is the mapped task that runs LAST in the
    # DAG (its dependency closure covers the earlier claimants), matching
    # the freeze's own "any task downstream of the node's owner" view.
    # Pinned node-ids were already moved to their declared owner above;
    # a duplicate surviving the block below is a genuine error.

    if errs:
        fail(errs)

    order = toposort(tasks)
    if order is None:
        fail(["dependency cycle detected — the plan must be a DAG"])

    # DAG-brief consistency: a brief must not reference a file created by a
    # downstream task. If T3 depends on T4's output, T4 must be in T3's
    # depends_on — otherwise the brief has a forward dependency the DAG can't
    # satisfy. This is mechanically checkable and prevents the class of error
    # where the EM writes a brief that assumes a file exists but schedules its
    # creation after the task that needs it.
    deps_of = {t["id"]: set(t["depends_on"]) for t in tasks}
    def ancestors(tid, cache={}):
        if tid in cache:
            return cache[tid]
        result = set(deps_of[tid])
        for d in list(result):
            result |= ancestors(d, cache)
        cache[tid] = result
        return result
    file_of = {t["id"]: t["file"] for t in tasks}
    errs += later_file_errors(
        {t["file"]: (t["id"], t["brief"]) for t in tasks},
        {t["file"]: [file_of[d] for d in t["depends_on"]] for t in tasks})
    # D-330: and a file it uses is one it depends on directly.
    from instruction_checks import exported_names, missing_links
    errs += missing_links(
        {t["file"]: (t["id"], t["brief"]) for t in tasks}, exported_names(contracts),
        {t["file"]: [file_of[d] for d in t["depends_on"]] for t in tasks})

    # D-133: delta-only brief enforcement for EXISTING files. See the block
    # comment by DELTA_ONLY_MAX_REPORT for the rule and its fail-open/fail-closed
    # boundary. Fires only when the TPM's ERD-DELTA gives an authoritative delta
    # description to diverge from; grandfathers verbatim TPM briefs, new files,
    # and every symbol the TPM's own delta doc names.
    if ERD_DELTA_PATH.exists() or delta_paths:
        delta_text = (
            "\n\n".join(
                text for _, text in active_erd_delta_texts(delta_paths)
            )
            if delta_paths
            else ERD_DELTA_PATH.read_text()
        )
        if delta_text:
            tpm_briefs = _parse_brief_blocks(delta_text)  # {file: (tid, brief)}
            authorized = set(_SYMBOL_RE.findall(delta_text))
            for t in tasks:
                f = t["file"]
                if f not in tpm_briefs:
                    continue  # no TPM delta brief for this file → no authority
                if " ".join(t["brief"].split()) == " ".join(tpm_briefs[f][1].split()):
                    continue  # verbatim TPM brief → synthesis authority, exempt
                defined = _file_defined_symbols(f)
                if not defined:
                    continue  # new/unreadable file → no carried behavior
                offenders = sorted(
                    (_brief_backtick_symbols(t["brief"]) & defined) - authorized
                )
                if offenders:
                    shown = offenders[:DELTA_ONLY_MAX_REPORT]
                    more = len(offenders) - len(shown)
                    errs.append(
                        f"task {t['id']} brief restates carried behavior the "
                        f"delta does not change — {f} defines {shown}"
                        + (f" (+{more} more)" if more else "")
                        + ", which the frozen ERD-DELTA never names as changed "
                        "in this delta (D-133). An existing-file brief "
                        "describes ONLY the delta: drop the restated "
                        "symbol(s), or if that behavior really changes, the "
                        "TPM's ERD-DELTA must say so (route to the spec, not "
                        "an EM brief rewrite)."
                    )

    # Route reachability (testchat M5): a mapped test that exercises an HTTP
    # route can only pass once the task claiming that route contract has run.
    # AST-scan each mapped test for client.<method>("<literal path>") calls;
    # if the matched route is claimed by a task outside this task's dependency
    # closure, the mapping is wrong — the test is scheduled before the route
    # exists, and no coder attempt can ever make it pass. Fail-open on
    # detection: dynamic paths, request helpers, routes without a method
    # field, or routes no task claims do not fire.
    route_by_key = {}
    for r in contracts.get("routes", []):
        if isinstance(r, dict) and "id" in r and "method" in r and "path" in r:
            route_by_key[(r["method"].upper(), r["path"])] = r["id"]

    def match_route(method, path):
        rid = route_by_key.get((method, path))
        if rid:
            return rid
        p_segs = path.strip("/").split("/")
        for (m, template), rid in route_by_key.items():
            if m != method:
                continue
            t_segs = template.strip("/").split("/")
            if len(t_segs) == len(p_segs) and all(
                seg_matches(ts, ps) for ts, ps in zip(t_segs, p_segs)
            ):
                return rid
        return None

    claimers = {}  # route contract id -> task ids claiming it
    for t in tasks:
        for cid in t["contracts"]:
            claimers.setdefault(cid, set()).add(t["id"])

    ast_cache = {}

    def test_routes(nodeid):
        """Route contract ids exercised via client.<method>('<path>') literals."""
        parts = nodeid.split("::")
        path, func = parts[0], parts[-1].split("[")[0]
        if path not in ast_cache:
            try:
                ast_cache[path] = ast.parse(Path(path).read_text(), filename=path)
            except (OSError, SyntaxError):
                ast_cache[path] = None
        tree = ast_cache[path]
        if tree is None:
            return set()
        fn = next((n for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and n.name == func), None)
        if fn is None:
            return set()
        hit = set()
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in HTTP_METHODS
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                rid = match_route(node.func.attr.upper(), node.args[0].value)
                if rid:
                    hit.add(rid)
        return hit

    if route_by_key:
        for t in tasks:
            closure = {t["id"]} | ancestors(t["id"])
            for nodeid in t["tests"]:
                for rid in sorted(test_routes(nodeid)):
                    owners = claimers.get(rid, set())
                    if owners and not owners & closure:
                        owner_str = "/".join(sorted(owners))
                        errs.append(
                            f"task {t['id']}: mapped test {nodeid} exercises "
                            f"{rid}, claimed by {owner_str} which is not in "
                            f"{t['id']}'s dependency closure — the test hits a "
                            f"route that does not exist yet at this point in "
                            f"the DAG. Map this test to {owner_str} or a task "
                            f"that depends on it."
                        )

    # Import reachability (same class as the route check, one artifact over):
    # pytest imports the whole test FILE at collection time, so a module-level
    # import of a module created by a downstream task fails EVERY test in the
    # file — collection error, before any test runs. Granularity is therefore
    # the file: every module a test file imports that maps onto an inventory
    # file must be owned by a task in the mapped task's dependency closure.
    # Fail-open: imports of modules outside the inventory (pre-existing code)
    # and dynamic imports are ignored.
    # Only genuine CREATES gate collection. A module that already exists at the
    # frozen baseline is importable no matter where its modifying task sits in
    # the DAG, so a test file importing it can never hit an ordering collection
    # error. Mapping a MODIFIED inventory file as "created by" its task is a
    # false positive: it forces every test importing two inventory modules into
    # one task's dependency closure — which spuriously halted M34's additive
    # two-file delta (its frozen test imports both src.services.models and
    # src.api.models). Restrict ownership to inventory files absent at baseline;
    # modifies impose no ordering constraint. (The route check above gets this
    # for free by keying only on explicitly-claimed route contracts.)
    module_owner = {}  # dotted module -> owning task id (creates only)
    for t in tasks:
        if t["file"].endswith(".py") and not Path(t["file"]).exists():
            module_owner[t["file"][:-3].replace("/", ".")] = t["id"]

    def file_imports(path):
        """Inventory-owned modules imported at module level of a test file."""
        if path not in ast_cache:
            try:
                ast_cache[path] = ast.parse(Path(path).read_text(), filename=path)
            except (OSError, SyntaxError):
                ast_cache[path] = None
        tree = ast_cache[path]
        if tree is None:
            return set()
        found = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name in module_owner:
                        found.add(a.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in module_owner:
                    found.add(node.module)
                for a in node.names:
                    cand = f"{node.module}.{a.name}"
                    if cand in module_owner:
                        found.add(cand)
        return found

    for t in tasks:
        closure = {t["id"]} | ancestors(t["id"])
        for tf in sorted({n.split("::")[0] for n in t["tests"]}):
            for mod in sorted(file_imports(tf)):
                owner = module_owner[mod]
                if owner not in closure:
                    errs.append(
                        f"task {t['id']}: mapped test file {tf} imports {mod} "
                        f"at module level, created by {owner} which is not in "
                        f"{t['id']}'s dependency closure — pytest cannot even "
                        f"collect the file before {owner} runs. Map this "
                        f"file's tests to {owner} or later, or add {owner} to "
                        f"{t['id']}'s depends_on."
                    )

    # Placement from frozen data (M35 correction): a node-id pinned by
    # contracts.test_mapping is accepted at the task owning its pinned
    # file — the TPM's declared behavioral ownership is the authority,
    # not any heuristic. The EM maps node-ids "where natural"; the gate
    # moves each pinned node-id to its declared owner, so a mis-placement
    # can never mis-gate. Unpinned node-ids fall through to the D-64
    # browser rule below.
    mapping = contracts.get("test_mapping", {}) or {}
    if not isinstance(mapping, dict):
        fail(["contracts.test_mapping must be an object mapping node-ids "
              "to the file that behaviorally owns them"])
    # D-116/D-124: match pins on the stable family, so a shape-flipped pin
    # (suffixed `name[chromium]` vs bare `name`) still resolves to its owner.
    family_map = _family_mapping(mapping)
    AUTO_PLACED.clear()
    by_file = {t["file"]: t for t in tasks}
    for owner, cases in contracts.get("integration_tests", {}).items():
        if owner in by_file:
            for entry in cases.values():
                pins = entry.get("tests", []) if isinstance(entry, dict) else entry
                if isinstance(pins, list):
                    for pin in pins:
                        family_map[pin] = owner
    # D-273: an owner the TPM stated only in this milestone's ERD-DELTA counts
    # too. The pin gate accepts it at the freeze and synthesis uses it; the
    # gate alone ignored it, so D-64 swept those tests onto the final task.
    spec_pinned = set(family_map)
    for family, owner in stated_owners(active_erd_delta_texts(delta_paths)).items():
        if owner in by_file:
            family_map.setdefault(family, owner)
    if family_map:
        for t in tasks:
            # Never take a task's only acceptance signal on the strength of an
            # ERD-DELTA row: the emptied task would fail the next validation.
            if t["file"] not in contracts.get("smoke_checks", {}):
                away = [_id_family(n) for n in t["tests"]
                        if family_map.get(_id_family(n), t["file"]) != t["file"]]
                if len(away) == len(t["tests"]) and not spec_pinned.intersection(away):
                    for family in away:
                        family_map.pop(family, None)
            moves = {}
            keep = []
            for n in t["tests"]:
                owner_file = family_map.get(_id_family(n))
                if not owner_file or owner_file == t["file"]:
                    keep.append(n)
                elif owner_file not in by_file:
                    errs.append(
                        f"task {t['id']}: test {n} is pinned by "
                        f"contracts.test_mapping to {owner_file}, which no "
                        f"task in this plan owns"
                    )
                    keep.append(n)
                else:
                    moves.setdefault(owner_file, []).append(n)
            t["tests"] = keep
            for owner_file, moved in moves.items():
                owner = by_file[owner_file]
                owner["tests"] = sorted(set(owner["tests"]).union(moved))
                AUTO_PLACED.append(
                    f"{t['id']} -> {owner['id']} (pinned by test_mapping): "
                    f"{', '.join(moved)}"
                )

    # D-64: browser tests observe the app through the DOM, not imports, so
    # the closure analysis above cannot see their dependencies — a Playwright
    # test can exercise ANY inventory file (markup, styling, and scripts all
    # shape what the browser renders). Its only safe acceptance point is a
    # task whose dependency closure contains the ENTIRE inventory, i.e. the
    # DAG's final task. testchat M15: the EM mapped a new browser test to the
    # markup task twice despite explicit ERD prose; M35: the EM repeated the
    # same mis-placement twice identically, and the closure repair could not
    # fix it (adding the edge would have closed a cycle). The placement is a
    # deterministic rule, so it is gate-owned: any browser node-id mapped to
    # a task with an incomplete closure is MOVED to the final task, not
    # rejected. The EM prompt no longer states the rule (M35 correction).
    # M35b: a node-id pinned by contracts.test_mapping is exempt — pinned
    # behavioral ownership is the authority, and this rule is only the
    # fallback for UNPINNED browser node-ids.
    def is_browser_test_file(path):
        if path not in ast_cache:
            try:
                ast_cache[path] = ast.parse(Path(path).read_text(), filename=path)
            except (OSError, SyntaxError):
                ast_cache[path] = None
        tree = ast_cache[path]
        if tree is None:
            return False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any(a.name.split(".")[0] == "playwright" for a in node.names):
                    return True
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] == "playwright":
                    return True
        return False

    all_task_ids = {t["id"] for t in tasks}
    finals = [t for t in tasks
              if ({t["id"]} | ancestors(t["id"])) == all_task_ids]
    final_task = finals[0] if len(finals) == 1 else None
    for t in tasks:
        closure = {t["id"]} | ancestors(t["id"])
        if closure == all_task_ids:
            continue
        browser_files = sorted(
            tf for tf in {n.split("::")[0] for n in t["tests"]}
            if is_browser_test_file(tf)
        )
        if not browser_files:
            continue
        if final_task is None:
            errs.append(
                f"task {t['id']}: browser test file(s) {browser_files} are "
                f"mapped here, but the DAG has no single final task — "
                f"auto-placement impossible (D-64); make the DAG converge or "
                f"map these tests to a task whose dependency closure "
                f"contains the entire inventory."
            )
            continue
        # A node-id pinned by contracts.test_mapping is exempt: its pinned
        # owner IS its acceptance point (the M35 authority), so the fallback
        # must never sweep it off that owner — otherwise the persisted plan
        # empties a task the acceptance gate then rejects on re-validation
        # (M35b: the v84 run committed exactly that emptied plan as "plan ok").
        moved = [n for n in t["tests"]
                 if n.split("::")[0] in browser_files
                 and family_map.get(_id_family(n)) is None]
        if not moved:
            continue
        t["tests"] = [n for n in t["tests"] if n not in moved]
        final_task["tests"] = sorted(final_task["tests"] + moved)
        AUTO_PLACED.append(
            f"{t['id']} -> {final_task['id']}: {', '.join(browser_files)}"
        )

    # D-131 (2026-08-08): gate-owned resolution of duplicate node-ids.
    # Everything above had its chance to place node-ids authoritatively
    # (pinned relocation, browser rule). What remains multiply-mapped is a
    # pure EM mis-placement, and the DAG can VOTE: the node's acceptance
    # point is the mapped task that runs LAST in topological order, because
    # its dependency closure contains every earlier mapped task — so it is
    # the one mapped task after which the node is provably green. That is
    # the same "downstream is acceptable" view the freeze's own acceptance
    # gate uses, so the resolution can never reject a test the freeze
    # considers well-mapped. Pinned re-adds are exempt: mapping already
    # moved each padding node to its declared owner; a node pinned by
    # test_mapping can at most be duplicated by the D-64 sweep, and D-64
    # already skips mapped (pinned) node-ids, so anything over-mapped here
    # is UNPINNED by construction. Resolve by dropping the node from every
    # mapped task except the topologically-last one.
    remapped = [n for t in tasks for n in t["tests"]]
    still = sorted({n for n in remapped if remapped.count(n) > 1})
    if still:
        order = toposort(tasks)
        if order is None:
            errs.append(
                f"test node-id(s) mapped to more than one task: {still} — "
                "and the DAG has a cycle, so D-131 cannot order the "
                "claimants; resolve the duplicate by hand"
            )
        else:
            rank = {tid: i for i, tid in enumerate(order)}
            for t in tasks:
                keep, drop = [], []
                for n in t["tests"]:
                    if n not in still:
                        keep.append(n)
                        continue
                    owners = [tt["id"] for tt in tasks if n in tt["tests"]]
                    if t["id"] != max(owners, key=rank.get):
                        drop.append(n)
                    else:
                        keep.append(n)
                if drop:
                    t["tests"] = keep
                    AUTO_PLACED.append(
                        f"{t['id']} drops overmapped (D-131, kept on LAST "
                        f"mapped task): {', '.join(sorted(set(drop)))}"
                    )
            after = [n for t in tasks for n in t["tests"]]
            gone = sorted({n for n in after if after.count(n) > 1})
            if gone:
                errs.append(
                    f"test node-id(s) mapped to more than one task: {gone}"
                )

    # Non-vacuous acceptance (M35 correction): a task with no mapped test
    # and no smoke check is rejected — enforced at plan-gate level (see
    # the "needs an acceptance signal" check above). The complementary
    # half lives at freeze time: every smoke check must be RED on the
    # unchanged file (refreeze.sh), so a vacuous check can never satisfy
    # the invariant.

    # oracle projection, part 2 (D-57) — the carried-forward split, computed
    # from the same ownership signals the reachability gates already extract:
    # an unmapped frozen node-id whose test file imports a task-owned module,
    # or whose test body hits a route some task claims, belongs to THIS delta
    # and must be mapped — decomposition incomplete. Everything else is a
    # carried-forward regression test, auto-assigned; the final full-suite
    # run is its acceptance point. Fail-open by construction: a dynamic
    # import or built-up path hides the signal, which can only move a test
    # INTO regression — it still gates the run at the end, just not per-task.
    AUTO_REGRESSION.clear()
    for n in sorted(frozen_set - set(mapped)):
        tf = n.split("::")[0]
        owned = bool(file_imports(tf))
        if not owned:
            for rid in test_routes(n):
                if claimers.get(rid):
                    owned = True
                    break
        if owned:
            errs.append(
                f"frozen node-id {n} is mapped to no task, but its test "
                f"observably exercises this delta's inventory (module import "
                f"or claimed route) — decomposition incomplete: map it to "
                f"the task after which it should pass"
            )
        else:
            AUTO_REGRESSION.append(n)

    final_mapping = {node for task in tasks for node in task["tests"]}
    missing = sorted(runnable - final_mapping)
    if missing:
        errs.append(f"required milestone tests missing from the plan: {missing}")

    if errs:
        fail(errs)

    return plan, order


def registered_route_literals(src_root):
    """AST-visible route registrations under src_root, as (METHOD-or-None,
    path-literal, file). Catches decorator and call forms alike (both are
    ast.Call): <obj>.get("/x"), <obj>.route("/x", ...), add_api_route,
    add_url_rule. Registrations without a leading-slash string literal
    (mounts, prefix-only "" paths, computed paths) are invisible — callers
    must treat absence as 'no signal', never as proof of absence."""
    root = Path(src_root)
    if not root.is_dir():
        return []
    out = []
    for f in sorted(root.rglob("*.py")):
        try:
            tree = ast.parse(f.read_text(), filename=str(f))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                    and node.args[0].value.startswith("/")):
                attr = node.func.attr
                if attr in HTTP_METHODS:
                    out.append((attr.upper(), node.args[0].value, str(f)))
                elif attr in ROUTE_REGISTRARS:
                    out.append((None, node.args[0].value, str(f)))
    return out


def literal_registers(method, path, reg_method, literal):
    """Does a registration literal serve the frozen route (method, path)?
    Routers mount under prefixes (testchat: APIRouter(prefix='/api/v1') +
    @router.get('/models')), so the literal matches any segment-aligned
    SUFFIX of the full path template, with {param} segments wild on either
    side. '/' only matches '/' exactly."""
    if reg_method is not None and method and reg_method != method:
        return False
    l_segs = path_segs(literal)
    if not l_segs:
        return path.strip("/") == ""
    p_segs = path_segs(path)
    if len(l_segs) > len(p_segs):
        return False
    tail = p_segs[len(p_segs) - len(l_segs):]
    return all(seg_matches(ts, ls) for ts, ls in zip(tail, l_segs))


GREP_FAMILY = {"grep", "egrep", "rg", "ripgrep", "ack"}


def _grep_pattern(cmd):
    """If cmd is a single grep-family invocation, return (pattern, mode) where
    mode is 'fixed' for -F/fgrep and 'regex' otherwise. Return (None, None) for
    anything else — compound commands (|, ;, &&), non-grep tools, or grep
    invocations we cannot confidently parse (a shell substitution as the
    pattern, `-e` with no argument). Silent no-signal by design: this check
    only speaks about patterns it can read.
    """
    try:
        toks = shlex.split(cmd, posix=True)
    except ValueError:
        return None, None
    if not toks:
        return None, None
    # Bail on anything that isn't a single simple command. shlex.split does not
    # split on shell operators; a literal `|`/`;`/`&&`/`||` token means the
    # command has more than one clause and we can't reason about the pattern.
    if any(t in ("|", ";", "&&", "||", "&") for t in toks):
        return None, None
    i = 0
    # `git grep …` — accept the same flag surface.
    if toks[0] == "git" and len(toks) > 1 and toks[1] == "grep":
        i = 2
        head = "grep"
    elif toks[0] == "fgrep":
        return None, "fixed"  # legacy alias; treat as fixed-string, no signal
    elif toks[0] in GREP_FAMILY:
        head = toks[0]
        i = 1
    else:
        return None, None
    mode = "regex"
    if head == "grep":
        mode = "basic"
    # Walk flags. `-e PATTERN` explicitly names the pattern; otherwise the
    # first non-flag argument is the pattern.
    while i < len(toks):
        t = toks[i]
        if t == "--":
            i += 1
            if i < len(toks):
                return toks[i], mode
            return None, None
        if t in ("-e", "--regexp"):
            if i + 1 < len(toks):
                return toks[i + 1], mode
            return None, None
        if t.startswith("--"):
            # Long options with =value are self-contained; without =, we don't
            # know if the next token is a value or the pattern. Conservative:
            # if it's a known value-taking option, skip its argument.
            if "=" not in t and t in ("--file", "--regexp", "--include",
                                       "--exclude", "--exclude-dir"):
                i += 2
                continue
            i += 1
            continue
        if t.startswith("-") and len(t) > 1:
            if "F" in t[1:]:
                mode = "fixed"
            if "E" in t[1:] or "P" in t[1:]:
                mode = "regex"
            i += 1
            continue
        return t, mode
    return None, None


_BRIGHT_QUOTES = ('"', "'")


def _quote_brittle(pattern):
    """Return the literal quote character in `pattern` that makes it
    quote-brittle, or None if the pattern is safe.

    Safe forms:
      - no literal quote characters at all
      - every literal quote appears inside a bracket expression `[...]` that
        contains BOTH `'` and `"` (so either quote in source matches)

    Brittle forms (any is enough to flag):
      - a literal quote outside any bracket expression
      - a bracket expression containing only one quote type
    """
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\" and i + 1 < n:
            # backslash-escape: the escaped char is literal, so a `\"` counts
            # as a literal quote just as a bare `"` would.
            nxt = pattern[i + 1]
            if nxt in _BRIGHT_QUOTES:
                return nxt
            i += 2
            continue
        if c == "[":
            j = i + 1
            if j < n and pattern[j] == "^":
                j += 1
            # A `]` as the first character of a bracket expression is literal.
            if j < n and pattern[j] == "]":
                j += 1
            has_dq = has_sq = False
            end = None
            while j < n:
                if pattern[j] == "\\" and j + 1 < n:
                    if pattern[j + 1] == '"':
                        has_dq = True
                    elif pattern[j + 1] == "'":
                        has_sq = True
                    j += 2
                    continue
                if pattern[j] == "]":
                    end = j
                    break
                if pattern[j] == '"':
                    has_dq = True
                elif pattern[j] == "'":
                    has_sq = True
                j += 1
            if end is None:
                # Unterminated bracket: treat the rest as ordinary chars and
                # let any bare quote fail via the outer branch.
                i += 1
                continue
            if (has_dq or has_sq) and not (has_dq and has_sq):
                return '"' if has_dq else "'"
            i = end + 1
            continue
        if c in _BRIGHT_QUOTES:
            return c
        i += 1
    return None


def _quote_agnostic_rewrite(pattern):
    """Rewrite `pattern` so every literal `'`/`"` becomes a `['\"]` char class.
    Purely advisory — printed in the failure to save the TPM a moment of
    guessing at the fix. Preserves backslash escaping so the caller can drop
    the string straight into their command."""
    out = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\" and i + 1 < n:
            nxt = pattern[i + 1]
            if nxt in _BRIGHT_QUOTES:
                out.append("['\\\"]")
                i += 2
                continue
            out.append(c)
            out.append(nxt)
            i += 2
            continue
        if c in _BRIGHT_QUOTES:
            out.append("['\\\"]")
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _erd_mass_per_file(erd_text, inventory):
    """Return {file: char_count} — the ERD prose mass attributed to each
    inventory file. Heuristic: for each file, find its first "section-start"
    mention (at line start, optionally after a bullet/heading marker,
    optionally wrapped in backticks/bold), then the section extends from that
    position to the next file's section-start (or end of text). Files with no
    section-start mention yield no entry (no signal, no advisory).

    The ERD is prose, not a schema; this is an approximation whose only job
    is to name the file whose section is heaviest at freeze time so the same
    signal doesn't have to travel through two EM plan calls (testchat M31 v64:
    12 behavioral items concentrated on src/static/app.js, brief overshot
    MAX_BRIEF_CHARS by 197 chars, ~10 min to discover post-plan)."""
    positions = {}
    for f in inventory:
        if not isinstance(f, str):
            continue
        # Line-anchored: filename must sit near the start of a line, with
        # optional list/heading markers and optional bold/backtick wrapping.
        # A mid-sentence mention doesn't open a section.
        pat = re.compile(
            r"(?:\A|\n)[ \t]*"
            r"(?:[-*+][ \t]+|\d+\.[ \t]+|#+[ \t]+|\|[ \t]*)?"
            r"(?:\*\*[ \t]*)?"
            r"[`'\"]?"
            + re.escape(f)
            + r"[`'\"]?"
        )
        m = pat.search(erd_text)
        if m:
            positions[f] = m.start()
    if not positions:
        return {}
    # A `#`-heading closes the current file's section — otherwise the last
    # file in an "As-built architecture" list absorbs the whole "Behavior
    # locked" section that follows and every file after, dominating the mass
    # measurement of the file that actually has the most prose.
    heading_positions = [m.start() for m in
                         re.finditer(r"\n#{1,6}[ \t]+", erd_text)]
    order = sorted(positions.items(), key=lambda kv: kv[1])
    mass = {}
    for i, (f, start) in enumerate(order):
        next_file = order[i + 1][1] if i + 1 < len(order) else len(erd_text)
        next_heading = next((h for h in heading_positions if h > start),
                            len(erd_text))
        mass[f] = min(next_file, next_heading) - start
    return mass


def spec_preflight(old_path, new_path):
    """D-78: freeze-time satisfiability. The plan gate's exact plan↔inventory
    bijection means a task may only target contracts.files members — so a
    new contract whose implementing file is outside the inventory is
    unimplementable by ANY EM, and every plan will be rejected. That is
    provable from the spec alone; prove it here, before a human approves the
    freeze (testchat v51/M28: ~75 minutes and two EM swaps downstream of a
    2-second check).

    D-179 also applies the plan gate's standing membership invariant to the
    complete merged contracts: carried smoke_checks/no_edit_files may not name
    a file the new milestone removed from its inventory.

    Fail-closed on the provable classes, fail-open where the spec carries no
    signal (a brand-new route family names no natural implementing file)."""
    old = {}
    if Path(old_path).is_file():
        old = load_json(Path(old_path), "current frozen contracts")
    new = load_json(Path(new_path), "staged contracts")
    files = set(new.get("files", []))
    editable = files - set(new.get("no_edit_files", []))
    editable_py = {f for f in editable if f.endswith(".py")}
    errs = _contract_inventory_membership_errors(new)
    errs.extend(_module_contract_errors(new))
    errs.extend(_boundary_errors(new))
    errs.extend(_host_check_errors(new))
    checked = 0

    # D-86: changed_files is the TPM's scope declaration and reaches the coder
    # through --affected. An entry outside the inventory can never map to a
    # task (the plan gate's bijection is over files), so it would silently
    # declare nothing; an entry that is also no_edit is self-contradictory.
    declared = new.get("changed_files", [])
    if not isinstance(declared, list):
        errs.append("changed_files must be an array of inventory file paths")
        declared = []
    for f in declared:
        checked += 1
        if f not in files:
            errs.append(
                f"changed_files names '{f}', which is not in contracts.files — "
                f"no task can target it, so declaring it scopes nothing"
            )
        elif f not in editable:
            errs.append(
                f"changed_files names '{f}', which is also in no_edit_files — "
                f"declare it in one or the other, not both"
            )

    # entry_points: the implementing file is derivable exactly — the module
    # path. New module → must be buildable (in files) or already on disk.
    # New :symbol on an on-disk module outside the inventory → same v51
    # class, one artifact smaller: no task may add the symbol.
    old_eps = set(old.get("entry_points", []))
    for ep in new.get("entry_points", []):
        if not isinstance(ep, str) or ep in old_eps:
            continue
        checked += 1
        module, _, symbol = ep.partition(":")
        mod_file = module.replace(".", "/") + ".py"
        if mod_file in files:
            continue
        p = Path(mod_file)
        if not p.is_file():
            errs.append(
                f"entry_point '{ep}': implementing file {mod_file} is neither "
                f"in contracts.files nor on disk — no task may create it"
            )
            continue
        if symbol:
            try:
                tree = ast.parse(p.read_text(), filename=mod_file)
            except SyntaxError:
                continue  # unparseable existing module: no signal
            names = set()
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef)):
                    names.add(node.name)
                elif isinstance(node, ast.Assign):
                    names.update(t.id for t in node.targets
                                 if isinstance(t, ast.Name))
                elif isinstance(node, ast.AnnAssign) and isinstance(
                        node.target, ast.Name):
                    names.add(node.target.id)
            if symbol not in names:
                errs.append(
                    f"entry_point '{ep}': symbol '{symbol}' does not exist in "
                    f"{mod_file}, which is not in contracts.files — no task "
                    f"may add it"
                )

    # routes: a route's implementing file is not named by the spec, but the
    # source tree carries the signal. Already registered → satisfiable.
    # Not registered → this delta must build it, and its natural home is
    # where its path-siblings are registered (v51: /api/v1/models/catalog
    # belongs beside GET /api/v1/models in src/api/models.py) — that file
    # must be an editable inventory member.
    def route_entries(c):
        return {r["id"]: r for r in c.get("routes", [])
                if isinstance(r, dict) and r.get("id")
                and isinstance(r.get("path"), str)}

    old_routes = route_entries(old)
    new_routes = route_entries(new)
    changed = [
        r for rid, r in sorted(new_routes.items())
        if rid not in old_routes
        or json.dumps(old_routes[rid], sort_keys=True)
        != json.dumps(r, sort_keys=True)
    ]
    if changed:
        regs = registered_route_literals(build_dir())

        def implementers(route):
            method = (route.get("method") or "").upper()
            return sorted({f for m, lit, f in regs
                           if literal_registers(method, route["path"], m, lit)})

        # Sibling evidence comes from every route we can LOCATE in source —
        # old and new alike. Restricting it to old routes would blind the
        # old={} audit form (D-79 runs the preflight with no old contracts):
        # v51's sibling, GET /api/v1/models, is in the new contracts too.
        located = {}
        for rid, r in {**old_routes, **new_routes}.items():
            impl = implementers(r)
            if impl:
                located[rid] = (path_segs(r["path"]), impl)
        for r in changed:
            checked += 1
            rid, path = r["id"], r["path"]
            if rid in located:
                continue  # already registered somewhere; satisfiable
            segs = path_segs(path)
            sibling_files = []
            for k in range(len(segs) - 1, 0, -1):
                sibs = sorted({
                    f
                    for osegs, ofiles in located.values()
                    for f in ofiles
                    if osegs[:k] == segs[:k]
                })
                if sibs:
                    sibling_files = sibs
                    break
            if sibling_files:
                if not set(sibling_files) & editable:
                    errs.append(
                        f"route '{rid}' ({path}) is new and registered "
                        f"nowhere; its path-siblings live in "
                        f"{', '.join(sibling_files)}, none of which is an "
                        f"editable contracts.files member — no task can "
                        f"implement it (the v51/M28 class). Add the "
                        f"implementing file to contracts.files."
                    )
            elif not editable_py:
                errs.append(
                    f"route '{rid}' ({path}) is new, registered nowhere, and "
                    f"contracts.files has no editable .py file that could "
                    f"register it"
                )
            # else: new route family with editable .py present — the spec
            # names no natural implementing file; no signal, fail open.

    # D-87: static-asset reachability. entry_points and routes are reached by
    # import and registration, both proved above. A stylesheet/script/template
    # is reached only by a textual reference from another file — and nothing
    # checks it, so a new asset whose only possible host is uneditable gets
    # written correctly and never loaded: the task goes green, the ACs fail,
    # and no error names the cause (testchat M31 v62 — src/static/current-chat.css,
    # linkable only from index.html, which was frozen out of the delta).
    # Same shape as the route check: reference found → satisfiable; no
    # reference and every same-suffix host uneditable → provably dead; no
    # host at all → no signal, fail open.
    old_files = set(old.get("files", []))
    new_assets = [f for f in new.get("files", [])
                  if isinstance(f, str) and f not in old_files
                  and not f.endswith(".py") and not Path(f).is_file()]
    if new_assets:
        corpus = {}
        root = Path(build_dir())
        if root.is_dir():
            for p in sorted(root.rglob("*")):
                if not p.is_file():
                    continue
                try:
                    corpus[str(p)] = p.read_text(errors="ignore")
                except OSError:
                    continue
        for f in new_assets:
            checked += 1
            base = Path(f).name
            suffix = Path(f).suffix
            if any(base in text for p, text in corpus.items() if p != f):
                continue  # something already references it
            if not suffix:
                continue  # no suffix, no sibling signal
            pat = re.compile(r"[\w./-]+" + re.escape(suffix) + r"(?![\w])")
            hosts = sorted({p for p, text in corpus.items()
                            if p != f and pat.search(text)})
            if hosts and not set(hosts) & editable:
                errs.append(
                    f"file '{f}' is new and referenced nowhere; the file(s) "
                    f"that reference {suffix} assets ({', '.join(hosts)}) are "
                    f"not editable contracts.files members — no task can wire "
                    f"it in, so it would be written and never loaded (the "
                    f"M31 class). Add the referencing file to contracts.files, "
                    f"or fold this content into a file already in scope."
                )
            # else: no host references this asset type — no signal, fail open.

    # D-88: quote-brittle smoke_checks. A spec-authored grep pattern that
    # names a literal `"` or `'` in the matched source rejects a
    # semantically-equivalent implementation using the other quote character —
    # the failure mode is a spec oracle failing a correct file, which the
    # ladder cannot recover from below the TPM (testchat M31 v61:
    # `grep -q '[data-active="true"]' …` failed a CSS that wrote
    # `[data-active='true']`; 4 coder strikes + 2 EM diagnosis calls + an
    # escalation halt, all against a file that satisfied the spec).
    # Only checked for smoke_checks that are new or changed vs `old` — a
    # carried-forward entry has already earned its way through a freeze.
    old_sc = old.get("smoke_checks", {}) if isinstance(
        old.get("smoke_checks"), dict) else {}
    for sc_file, sc_cmd in sorted(new.get("smoke_checks", {}).items()):
        if not isinstance(sc_cmd, str):
            continue
        if old_sc.get(sc_file) == sc_cmd:
            continue  # unchanged
        pattern, mode = _grep_pattern(sc_cmd)
        if pattern is None:
            continue  # not a grep-family invocation we can reason about
        if mode == "fixed":
            # -F/fgrep: char classes don't apply. Any literal quote is
            # brittle by construction; the fix is to switch to -E.
            if any(q in pattern for q in _BRIGHT_QUOTES):
                checked += 1
                errs.append(
                    f"smoke_checks['{sc_file}'] uses fixed-string matching "
                    f"(-F) on a pattern containing a literal quote, which "
                    f"rejects a semantically-equivalent implementation using "
                    f"the other quote character (the M31 v61 class). Switch "
                    f"to `grep -qE` and use a `['\\\"]` character class."
                )
            continue
        checked += 1
        offender = _quote_brittle(pattern)
        if offender is not None:
            rewrite = _quote_agnostic_rewrite(pattern)
            errs.append(
                f"smoke_checks['{sc_file}'] pattern contains a literal "
                f"{offender!r} that would reject an implementation using the "
                f"other quote character (the M31 v61 class: "
                f"`[data-active=\"true\"]` vs `[data-active='true']` is "
                f"semantically identical in HTML/CSS but byte-different, and "
                f"grep sees only bytes). Rewrite the quote(s) as a `['\\\"]` "
                f"character class, e.g. `{rewrite}`. If -E is not already set, "
                f"add it (`grep -qE`)."
            )

    if errs:
        for e in errs:
            print(f"SPEC PREFLIGHT FAIL (D-78/D-179): {e}", file=sys.stderr)
        sys.exit(1)
    print(f"spec preflight ok (D-78/D-179): {checked} new/changed contract(s) "
          f"implementable by the inventory")


def _id_family(node_id):
    """The stable family of a test node-id: module-prefix + bare test name,
    with any parametrization suffix stripped. Node-ids legitimately flip
    between `module::name[chromium]` and `module::name` (D-116/D-124); the
    family is the form the slice matches on, so the milestone intersection
    cannot be falsified by a presentation shape in either direction."""
    module, sep, name = node_id.rpartition("::")
    return (module + "::" + name.split("[", 1)[0]) if sep else node_id


def _family_mapping(mapping):
    """Family-keyed view of a contracts.test_mapping: {family: owner_file}.

    D-116/D-124: node-ids flip between `name[chromium]` and `name` across
    collection methods, so a raw `mapping.get(n)` misses a shape-flipped pin
    (v117: the router UI test's pinned `[chromium]` id never matched the bare
    id the static fallback recorded, so the D-124 completeness repair dropped
    it and its task entered the plan with no runnable mapped test). Match on
    the stable family instead. Two keys sharing a family (parametrized
    variants of one test) must pin the same behavioral owner — a conflict is
    a spec error, not something to silently last-win."""
    fm = {}
    for k, v in mapping.items():
        f = _id_family(k)
        if f in fm and fm[f] != v:
            fail([f"contracts.test_mapping: family {f} is pinned to two files "
                  f"({fm[f]} and {v}) — parametrized variants of one test must "
                  f"share a behavioral owner"])
        fm[f] = v
    return fm


def milestone_scope_ids(mapping, changed_files, changed_tests,
                        granularity="file", current_ids=None):
    """The authoritative milestone node-id set for ONE delta: which of its
    changed_tests the milestone actually owns. Raw legacy deltas carry
    changed_tests at FILE granularity — orchestrate-testchat v87: a
    2-comment-line diff in tests/test_ui.py staged 58 node-ids, of which only
    the 6 the TPM pinned were the milestone's; the other 52 were relabeled
    leftovers (D-116 class) that leaked into the EM scope and the
    invalidation set (audit 2026-08-08).

    Rule for legacy file-granular deltas: a changed test belongs to the
    milestone iff its family is among the pinned mapping keys (family-matched,
    so the slice survives either id shape), plus any pinned id whose owner
    FILE the delta staged — the D-124 completeness repair, preserved. When
    the mapping carries no pins, the slice is inert and the raw set rides.

    Rule for function-granular deltas (changed_tests_granularity ==
    "function"): the mapping NEVER trims. The producer already recorded
    precisely which test functions changed, and an unpinned NEW or MODIFIED
    test must never be silently discarded — testchat v99: the AC-161 oracle
    `test_quarantine_rename_failure_is_unavailable` rode no test_mapping pin,
    so the file-granular slice emptied its task's tests list and the default
    D-112 verdict could pass without ever running it. The mapping's only
    remaining role here is the D-124 completeness repair: a pinned id whose
    owner file the delta staged rides even if the producer dropped it.
    """
    current = set(current_ids) if current_ids is not None else None
    current_families = (
        {_id_family(c) for c in current} if current is not None else None)
    scope = set()
    for n in changed_tests:
        if current is None:
            scope.add(n)
            continue
        fam = _id_family(n)
        if fam not in current_families:
            continue
        if n == fam and n not in current:
            # A function-granular producer records a parametrized test by its
            # bare family; the frozen suite holds only the parametrized
            # node-ids, so the bare id is not runnable and the plan gate
            # rejects it (vortex v39-v42). Expand it to those node-ids.
            members = {c for c in current if _id_family(c) == fam and c != fam}
            if members:
                scope |= members
                continue
        scope.add(n)
    if mapping:
        pinned = {_id_family(k) for k in mapping}
        if granularity != "function":
            scope = {n for n in scope if _id_family(n) in pinned}
        staged = set(changed_files)
        for n, owner in mapping.items():
            if owner not in staged:
                continue
            if current is None or n in current:
                scope.add(n)
                continue
            # The pin's spelling is not a collected node-id (bare key,
            # `[chromium]` ids, or the reverse — D-116). Emit the collected
            # spellings of its family, never the pin itself: everything v25
            # (2026-12-06) froze 8 bare test_ui_frog pins against suffixed
            # ids, the repair emitted the bare keys, and the plan gate
            # rejected them as unrunnable.
            scope |= {c for c in current if _id_family(c) == _id_family(n)}
    return sorted(scope)


def _module_names(path, roots):
    """Flat and source-root import spellings, including nested build roots."""
    dotted = path[:-3].replace("/", ".").removesuffix(".__init__")
    yield dotted
    for prefix in roots:
        if dotted.startswith(prefix):
            yield dotted[len(prefix):]


class DependentLookupError(Exception):
    """The dependent-test selection is UNCERTAIN: a frozen test file or a
    source file in the import graph is missing or unparseable. The verdict
    must fall back to the full frozen suite — never silently narrow to the
    mapped union (D-191; the old silent exclusion is how vortex v43 reached
    [success] with the full suite red)."""


# Machine-generated / non-source directories the import graph never walks.
# Anything else in the tree is parsed: an unparseable .py file at verdict
# time is a signal, and a signal must not be swallowed (D-191).
_GRAPH_SKIP_DIRS = {
    ".git", ".cache", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "__pycache__", ".pipeline-state", ".em-archive", ".tpm", ".measurement",
    "node_modules", ".venv", "venv", "env",
}


def _import_targets(tree, path):
    """Absolute import targets of a parsed tree, expanded to every module
    that executing the import would load: `import a.b` loads a, a.b;
    `from a.b import c` loads a, a.b and possibly a.b.c (c may be a module).
    Resolve relative imports from the importing file’s package directory."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.name)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                package = Path(path).parts[:-node.level]
                if not package:
                    raise DependentLookupError(f"cannot resolve relative import in {path}")
                base = ".".join((*package, base)).rstrip(".")
            names.add(base)
            for a in node.names:
                if a.name != "*":
                    names.add(f"{base}.{a.name}")
    out = set()
    for n in names:
        parts = n.split(".")
        for i in range(1, len(parts) + 1):
            out.add(".".join(parts[:i]))
    return out


def _server_targets(tree, path):
    """D-246: Uvicorn loads module:object without a Python import in the caller."""
    def literal(node):
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""

    for node in ast.walk(tree):
        args = []
        targets = []
        if isinstance(node, (ast.List, ast.Tuple)):
            args = [literal(arg) for arg in node.elts]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "uvicorn" and node.func.attr == "run":
                app = node.args[0] if node.args else next(
                    (kw.value for kw in node.keywords if kw.arg == "app"), None)
                targets.append(literal(app))
            elif node.func.attr in {"Popen", "run", "call", "check_call", "check_output"} and node.args:
                command = literal(node.args[0])
                if "uvicorn" in command:
                    try:
                        args = shlex.split(command)
                    except ValueError as exc:
                        raise DependentLookupError(f"invalid server command in {path}") from exc
        for i, arg in enumerate(args):
            if arg == "uvicorn" or arg.endswith("/uvicorn"):
                targets.append(next((a for a in args[i + 1:] if ":" in a), ""))
        for target in targets:
            if not re.fullmatch(r"[\w.]+:[\w.]+", target):
                raise DependentLookupError(f"cannot resolve Uvicorn application in {path}")
            yield target.split(":", 1)[0]


def _py_module_map(root, roots, asset_names, native):
    """Index module names, imports and asset mentions for each Python file,
    in flat and configured source-root spellings. Raises DependentLookupError on
    an unparseable file — a selection that cannot be computed is uncertain,
    not empty (D-191)."""
    by_name = {}
    imports_by_file = {}
    assets_by_file = {}
    launches = {}
    for p in sorted(root.rglob("*.py")):
        if any(part in _GRAPH_SKIP_DIRS for part in p.parts):
            continue
        rel = p.as_posix()
        try:
            source = p.read_text()
            tree = ast.parse(source, filename=rel)
        except (OSError, SyntaxError, ValueError) as exc:
            raise DependentLookupError(f"cannot parse {rel}: {exc}") from exc
        imports_by_file[rel] = _import_targets(tree, rel)
        if "uvicorn" in source:
            launches[rel] = set(_server_targets(tree, rel))
        # A comment or partial filename must not suppress native fallback.
        hits = {name for name in asset_names if name in source}
        if hits & native:
            literals = {Path(n.value).name for n in ast.walk(tree)
                        if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            hits -= native - literals
        assets_by_file[rel] = hits
        # pytest-playwright injects fixtures without an import in the test.
        if any(isinstance(n, ast.arg) and n.arg in {"page", "browser", "new_context",
                                                  "browser_context_args", "playwright"}
               for n in ast.walk(tree)):
            imports_by_file[rel].add("<browser fixture>")
        for name in _module_names(rel, roots):
            by_name.setdefault(name, set()).add(rel)
    for path, targets in launches.items():
        for target in targets:
            if target not in by_name:
                raise DependentLookupError(f"unknown server module {target} in {path}")
            parts = target.split(".")
            imports_by_file[path].update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    return by_name, imports_by_file, assets_by_file


def _reachable_files(sources, by_name, imports_by_file):
    """Transitive closure including imported helpers and package initializers."""
    visited = set()
    stack = list(sources)
    while stack:
        f = stack.pop()
        if f in visited:
            continue
        visited.add(f)
        for target in imports_by_file.get(f, ()):  # missing file: no edges
            stack.extend(by_name.get(target, ()))
    return visited


def dependent_node_ids(task_files, nodeids, mapped=()):
    """Frozen node-ids that DEPEND on this milestone but are not mapped to it.
    D-112 judges a milestone by "what it can touch" (dependent-based
testing), but the mapped union only covers tests the plan assigned, and the
    D-57 ownership projection counts only CREATED modules — so a frozen test
    of a modified module (vortex v43: the Stop Vortex confirm-order and
    stdlib-allowlist tests of edited ui.py and discovery.py) was neither
    mapped nor run, and [success] landed with the suite red. These ride the
    verdict as carried nodes (D-77 triage applies).

    D-191 (security plan item 4): a test file DEPENDS on the milestone when
    its transitive import closure reaches a module an inventory file defines
    (created or MODIFIED; src/-layout aware), or when an inventory file is a
    conftest.py and the test sits under that conftest's directory (pytest
    loads conftest.py without an import edge — fixtures included). Raises
    DependentLookupError when the selection is uncertain (a frozen test file
    missing from the tree, or an unparseable file in the graph) instead of
    silently dropping it; the verdict block turns that into the full-suite
    fallback.

    Non-Python inventory files (2026-12-06): no import edge reaches
    `src/static/app.js` or `index.html`, so a milestone that edits only
    frontend assets selected NO dependents, and a delta verdict passed while
    8 frozen browser tests were red (everything v24; only --full-suite caught
    it). When the inventory holds a non-Python file, two kinds of test file
    depend on it: tests using browser fixtures or importing Playwright through helpers (D-64: a browser test
    can exercise ANY inventory file — markup, styling and scripts all shape
    what the page renders), and tests that name the asset directly or via an imported bridge.
    D-246 also resolves Uvicorn launch strings. Unresolved native changes
    and server launches fall back to the full suite.
    """
    roots = {"src."} | {lane.removeprefix("./").rstrip("/").replace("/", ".") + "."
                        for lane in build_dir().split()}
    mods = {name for f in task_files if f.endswith(".py")
            for name in _module_names(f, roots)}
    conftest_dirs = [f.rsplit("/", 1)[0] if "/" in f else ""
                     for f in task_files
                     if f.endswith(".py") and Path(f).name == "conftest.py"]
    asset_names = sorted({Path(f).name for f in task_files
                          if f and not f.endswith(".py")})
    if not mods and not conftest_dirs and not asset_names:
        return []
    # Native headers can affect multiple translation units without any
    # Python reference. A filename match cannot bound that include graph.
    if any(Path(n).suffix.lower() in {".h", ".hh", ".hpp", ".hxx"} for n in asset_names):
        raise DependentLookupError("native header dependency requires the full suite")
    native = {n for n in asset_names if Path(n).suffix.lower() in {".c", ".cc", ".cpp", ".cxx"}}
    by_name, imports_by_file, assets_by_file = _py_module_map(Path("."), roots, asset_names, native)
    missing = sorted({n.split("::")[0] for n in nodeids}
                     - set(imports_by_file))
    if missing:
        raise DependentLookupError(
            f"frozen test file(s) missing from tree: {', '.join(missing)}")
    mapped = set(mapped)
    # A test implicitly depends on its ancestor conftests. Follow helpers
    # and browser imports through them too, once per test file.
    if asset_names:
        mods.update({"playwright", "<browser fixture>"})

    selected = set()
    unseen = native.copy()
    for tf in {n.split("::")[0] for n in nodeids}:
        sources = [tf, *((parent / "conftest.py").as_posix() for parent in Path(tf).parents)]
        reached = _reachable_files((f for f in sources if f in imports_by_file),
                                   by_name, imports_by_file)
        assets = {name for f in reached for name in assets_by_file[f]}
        unseen.difference_update(assets)
        if (assets or any(not d or tf.startswith(d + "/") for d in conftest_dirs)
                or any(mods.intersection(imports_by_file[f]) for f in reached)):
            selected.add(tf)
    if unseen:
        raise DependentLookupError(f"no test reaches native source(s): {sorted(unseen)}")
    return [n for n in nodeids if n not in mapped and n.split("::")[0] in selected]


def verdict_only_ids(nodeids):
    # If a later freeze relabels the family, run all surviving spellings.
    families = {_id_family(node) for path in active_delta_paths()
                for node in load_json(path, "active milestone delta").get("verdict_only_tests", [])}
    if CONTRACTS.exists():
        contracts = load_json(CONTRACTS, "contracts")
        if contracts.get("module_boundaries") or contracts.get("integration_tests"):
            errors = _boundary_errors(contracts, nodeids)
            if errors:
                fail(errors)
            touched = {task["file"] for task in load_json(PLAN, "plan")["tasks"]}
            for owner, cases in contracts.get("integration_tests", {}).items():
                for entry in cases.values():
                    pins = entry.get("tests", []) if isinstance(entry, dict) else entry
                    participants = entry.get("participants", []) if isinstance(entry, dict) else []
                    if isinstance(pins, list) and (
                        owner in touched
                        or (isinstance(participants, list) and touched.intersection(participants))
                    ):
                        families.update(pins)
            for owner, spec in contracts.get("module_boundaries", {}).items():
                if owner in touched or touched.intersection(spec["consumers"]):
                    families.update(spec["producer_tests"])
                    for tests in spec["consumers"].values():
                        families.update(tests)
    return {node for node in nodeids if _id_family(node) in families}


def cmd_verdict_only_ids():
    plan = load_json(PLAN, "plan")
    mapped = {node for task in plan["tasks"] for node in task["tests"]}
    for node in sorted(verdict_only_ids(NODEIDS.read_text().splitlines()) - mapped):
        print(node)


def cmd_dependent_ids():
    """Print dependent_node_ids for the current plan and frozen node-ids (one
    per line). Exit 0 with no output when the selection is certain and
    empty; exit 1 with the reason on stderr when it is uncertain (missing or
    unparseable input) — the verdict block falls back to the full frozen
    suite (D-191)."""
    if not PLAN.exists():
        print(f"dependent-ids: uncertain — no plan at {PLAN}", file=sys.stderr)
        return 1
    if not NODEIDS.exists():
        print(f"dependent-ids: uncertain — no frozen node-ids at {NODEIDS}",
              file=sys.stderr)
        return 1
    plan = load_json(PLAN, "plan")
    tasks = plan.get("tasks", [])
    task_files = [t.get("file", "") for t in tasks]
    missing = [f for f in task_files
               if f.endswith(".py") and not Path(f).is_file()]
    if missing:
        print("dependent-ids: uncertain — plan task file(s) missing from "
              f"tree: {', '.join(missing)}", file=sys.stderr)
        return 1
    mapped = {n for t in tasks for n in t.get("tests", [])}
    nodeids = [line.strip() for line in NODEIDS.read_text().splitlines()
               if line.strip()]
    try:
        ids = dependent_node_ids(task_files, nodeids, mapped | verdict_only_ids(nodeids))
    except DependentLookupError as exc:
        print(f"dependent-ids: uncertain — {exc}", file=sys.stderr)
        return 1
    if ids:
        print("\n".join(ids))
    return 0


def _hit_task_ids(tasks, delta, test_slice=None, transitive=True):
    """Task ids a delta invalidates: direct hits (a mapped test changed, a
    referenced contract changed, or the task's file is in the declared
    changed_files) plus transitive dependents.

    `test_slice`, when given, is the run's authoritative
    milestone_scope_ids for this delta — callers pass it when consuming
    the raw changed_tests directly would invalidate tasks the milestone
    never touched (the v87 58-id leak)."""
    changed_tests = set(test_slice
                        if test_slice is not None
                        else delta.get("changed_tests", []))
    changed_contracts = set(delta.get("changed_contract_ids", []))
    changed_files = set(delta.get("changed_files", []))
    by_id = {t["id"]: t for t in tasks}
    hit = {
        tid
        for tid, t in by_id.items()
        if set(t["tests"]) & changed_tests
        or set(t["contracts"]) & changed_contracts
        or t["file"] in changed_files
    }
    # transitive dependents are invalidated too
    grew = transitive
    while grew:
        grew = False
        for tid, t in by_id.items():
            if tid not in hit and set(t["depends_on"]) & hit:
                hit.add(tid)
                grew = True
    return hit


def cmd_affected(delta_paths, transitive=True):
    """Print the task ids the deltas invalidate. transitive=False (D-264)
    prints only direct hits: tasks whose file, mapped test or contract the
    deltas name, or whose instructions they revise (D-266), not tasks reset
    only because a dependency changes."""
    plan, _ = validate()
    contracts = load_json(CONTRACTS, "frozen contracts")
    mapping = contracts.get("test_mapping") or {}
    current_ids = {
        line.strip() for line in NODEIDS.read_text().splitlines()
        if line.strip()
    }
    hit = set()
    for delta_path in delta_paths:
        delta = load_json(Path(delta_path), "delta")
        # D-130: same authoritative milestone slice as the subtree scope —
        # relabeled leftover ids (D-116) must not reset tasks the milestone
        # did not touch, or a completed M33-class task re-runs on churn.
        slice_ids = milestone_scope_ids(
            mapping, delta.get("changed_files", []),
            delta.get("changed_tests", []),
            delta.get("changed_tests_granularity", "file"), current_ids)
        invalidation_ids = set(slice_ids) | set(delta.get("retired_tests", []))
        invalidation_ids.update(delta.get("unconfirmed_cases", []))
        if "retired_tests" not in delta:
            invalidation_ids |= set(delta.get("changed_tests", [])) - current_ids
        hit.update(_hit_task_ids(
            plan["tasks"], delta, sorted(invalidation_ids), transitive))
    if not transitive:
        revised = revised_instruction_files([Path(path) for path in delta_paths])
        hit |= {t["id"] for t in plan["tasks"] if t["file"] in revised}
    for tid in sorted(hit):
        print(tid)


def cmd_milestone_scope(delta_paths):
    """Print the authoritative milestone node-id scope (one per line,
    sorted-unique) for a set of active deltas: the SAME producer the
    subtree scope uses for map_nodeids, so the full-emission EM prompt
    and the subtree re-plan can never disagree on what the milestone
    is (D-130). Raw deltas' changed_tests are file-granular; this is the
    tiny-diff/big-file trim (58 -> 6 for orchestrate-testchat v87)."""
    contracts = load_json(CONTRACTS, "frozen contracts")
    current_ids = ({
        line.strip() for line in NODEIDS.read_text().splitlines()
        if line.strip()
    } if NODEIDS.exists() else None)
    deltas = [load_json(Path(path), f"delta {path}") for path in delta_paths]
    print("\n".join(sorted(runnable_milestone_ids(deltas, contracts, current_ids))))


def changed_contracts_section(delta_paths: list[Path]) -> str:
    """Machine-computed claim authority for the EM's active ERD context.

    The EM's contracts context (contracts-delta.py body slice) carries full
    bodies for every entry pinned to an inventory file — changed or not — so
    a weak EM claims the unchanged self-owned ones and the plan gate rejects
    the ride-alongs (vortex v14: src.vortex.app:build_app / src.vortex.ui:
    UI_PAGE; the gate names the ids on rejection, but the 4-bit EM could not
    reliably trim them and the TPM then had to hand-write a negative
    allow-list errata into the ERD-DELTA to steer it). Surfacing the DELTA
    range's changed_contract_ids union in the context the EM already reads
    makes the claim set explicit in the INPUT, not only in the rejection:
    the same union the ride-along gate enforces (D-138 range, same
    delta_changed_contract_ids authority — no second source of truth).
    Ids render backtick-quoted, one per line: contract_ids()' unpinned-id
    naming check is a substring match on this file, and the quotes keep it
    exact (a changed id is then legitimately claimable; an unchanged one is
    not named and stays out of the verbatim list).
    """
    changed = sorted(delta_changed_contract_ids(delta_paths))
    out = [
        "## Changed contracts (machine-computed from the active DELTA range)",
        "",
    ]
    if changed:
        out.append(
            "The milestone's DELTA snapshots declare these contracts changed:")
        out.extend(f"- `{contract_id}`" for contract_id in changed)
        out.append("")
        out.append(
            "Claim rule: a task claims only ids listed here, plus cross-file "
            "interfaces its work directly depends on (pinned to another file, "
            "or unpinned). A contract pinned to the task's OWN file that is "
            "not listed here must not be claimed — the plan gate rejects "
            "ride-along claims (v99: a GET-only milestone claiming PUT/DELETE "
            "dragged unchanged behavior into acceptance and invalidation)."
        )
    else:
        out.append(
            "The milestone's DELTA snapshots declare NO contracts changed. "
            "Claim no self-owned contract: a task's contracts array holds "
            "only cross-file interfaces its work directly depends on (pinned "
            "to another file, or unpinned) — or is empty."
        )
    return "\n".join(out)


def cmd_active_erd_context(delta_paths):
    """Emit the compact, complete active ERD instruction packet (D-166),
    closed by the machine-computed changed-contracts claim authority."""
    paths = [Path(path) for path in delta_paths]
    contracts = load_json(CONTRACTS, "frozen contracts")
    if not active_inventory_files(paths, contracts):
        print("(active milestone has no behavioral build inventory)")
        return
    deltas_by_version = {
        version: load_json(path, "active milestone delta")
        for path in paths
        if (version := _delta_version(path)) is not None
    }
    print(compact_active_erd_context(
        active_erd_delta_texts(paths), deltas_by_version))
    print()
    print(changed_contracts_section(paths))


def cmd_active_inventory(delta_paths):
    """Print the exact active build inventory, one file per line."""
    contracts = load_json(CONTRACTS, "frozen contracts")
    print("\n".join(active_inventory_files(
        [Path(path) for path in delta_paths], contracts)))


_BRIEF_RE = re.compile(r"^###\s+(T\d+)\s*[—-]\s*(\S+?)\s*(?:\s*\([^)]*\))?\s*$")
_MAP_PIN_RE = re.compile(r"`([^`]+)`\s*->\s*`([^`]+)`")


def _parse_brief_blocks(text):
    """{file: (task_id, brief)} from the TPM's "## Coder briefs (verbatim)"
    section. A block opens with `### T<n> — <file> (<label>)` and runs to the
    next heading or end of document; the body is kept verbatim (trimmed of
    leading/trailing blank lines) — the TPM's exact wording is the coder's
    brief, no EM paraphrase in the mechanical lane."""
    out = {}
    m = re.search(r"^##\s+Coder briefs \(verbatim\)\s*$", text, re.M)
    if not m:
        return out
    section = text[m.end():]
    lines = section.splitlines(keepends=True)
    heads = [(i, line) for i, line in enumerate(lines)
             if re.match(r"^#{2,3}\s", line)]
    for k, (ln, line) in enumerate(heads):
        hm = _BRIEF_RE.match(line)
        if not hm:
            continue
        start = sum(len(line) for line in lines[:ln + 1])
        end = sum(len(line) for line in lines[:heads[k + 1][0]]) \
            if k + 1 < len(heads) else len(section)
        body = section[start:end].strip()
        if not body:
            continue
        out[hm.group(2)] = (hm.group(1), body)
    return out


_BRIEF_LABEL_RE = re.compile(
    r"^###\s+T\d+\s*[—-]\s*(\S+?)\s*\(([^)]*)\)\s*$", re.M)
_REPLACES_RE = re.compile(r"\breplaces\b", re.I)


def _replacing_brief_files(text):
    """Files whose brief heading carries a `replaces` label, e.g.
    `### T11 — src/static/app.js (replaces)` (D-230): the TPM declares that
    this brief restates the file's whole change and retires every earlier
    brief for it in the active range."""
    m = re.search(r"^##\s+Coder briefs \(verbatim\)\s*$", text, re.M)
    if not m:
        return set()
    return {hm.group(1) for hm in _BRIEF_LABEL_RE.finditer(text[m.end():])
            if _REPLACES_RE.search(hm.group(2))}


def _is_planning_only_delta(delta):
    """A freeze that changes no file, test or contract: its briefs are a
    restatement for the plan, never new work (the B3 synthesis rule)."""
    return not any(delta.get(key) for key in (
        "changed_files", "changed_tests", "retired_tests", "unconfirmed_cases", "verdict_only_tests",
        "changed_contract_ids",
    ))


def active_brief_segments(erd_texts, deltas_by_version=None):
    """{file: [(label, task_id, brief), ...]} — the coder-brief segments in
    force across the active freeze range, oldest first (D-166, D-230).

    The ONE rule both plan synthesis and the EM context use, so the plan
    and the EM's view of it cannot disagree. A later freeze's brief for a
    file is appended to the earlier ones (behavioral freezes add
    incremental instructions), except that it REPLACES them when its
    freeze is planning-only or its heading is labeled `(replaces)`. A
    segment identical to one already in force is not repeated.
    `deltas_by_version` None means no delta is known to be planning-only.
    """
    segments = {}
    for version, body in erd_texts:
        label = f"v{version}" if version is not None else "unversioned"
        if deltas_by_version is None:
            planning_only = False
        else:
            planning_only = _is_planning_only_delta(
                deltas_by_version.get(version, {}))
        replacing = _replacing_brief_files(body)
        for file_path, (task_id, brief) in _parse_brief_blocks(body).items():
            current = segments.get(file_path)
            if current is None or planning_only or file_path in replacing:
                segments[file_path] = [(label, task_id, brief)]
            elif all(brief != b for _, _, b in current):
                current.append((label, task_id, brief))
    return segments


def revised_instruction_files(new_paths: list[Path]) -> set[str]:
    """Files whose instructions changed in `new_paths`, the freezes after the
    one their accepted bytes passed (D-266). changed_files is hand-declared
    and only read when contracts are staged, so a corrected brief or repair
    note alone never marked its file. Restated text is not a revision."""
    from repair_history import directed_files, directive_in

    new = {_delta_version(path) for path in new_paths}
    paths = sorted({*active_delta_paths(), *new_paths},
                   key=lambda path: _delta_version(path) or 0)
    deltas = {_delta_version(path): load_json(path, "active milestone delta")
              for path in paths}
    texts = active_erd_delta_texts(paths)
    old = [(version, text) for version, text in texts if version not in new]

    def briefs(rows):
        # Joined: consolidating stacked briefs into one is a restatement.
        return {file: " ".join(" ".join(brief for _, _, brief in segments).split())
                for file, segments in active_brief_segments(rows, deltas).items()}

    def notes(rows):
        found = {}
        for _, text in rows:
            for file in directed_files(text):
                for kind in ("diagnosis", "strategy"):
                    if value := directive_in(text, file, kind):
                        found[file, kind] = " ".join(value.split())
        return found

    before, after = briefs(old), briefs(texts)
    revised = {file for file in after if after[file] != before.get(file)}
    before, after = notes(old), notes(texts)
    revised |= {file for file, kind in after
                if after[file, kind] != before.get((file, kind))}
    return revised


def _brief_backtick_symbols(brief):
    """Identifier tokens a brief names inside backticks — the symbols it claims
    to describe. Only backticked spans count: un-backticked prose ("keep the
    retry loop running") never contributes, so D-133 fires on symbol
    references, not on English about behavior."""
    syms = set()
    for span in re.findall(r"`([^`]+)`", brief):
        syms.update(_SYMBOL_RE.findall(span))
    return syms


def _file_defined_symbols(path):
    """The symbols the current on-disk file DEFINES (def/class/function/
    const/let/var). None when the file is absent or unreadable — a new file
    the delta creates has nothing to restate, so D-133 skips it. A brief
    symbol in this set is carried, pre-existing behavior."""
    try:
        text = Path(path).read_text()
    except OSError:
        return None
    out = set()
    for rx in _DEF_RES:
        out.update(rx.findall(text))
    return out


BRIEF_TOO_LONG_RC = 3


# D-324: testchat v164. Briefs of 2216 to 2488 characters lost the rules at
# their end, and the planner's fuller rewrite of one no longer fitted.
CROWDED_BRIEF_CHARS = 2000


def crowded_brief_warnings(briefs):
    """D-324: a brief this near the limit works less well; say so before the build."""
    return [
        f"verbatim brief {tid} — {file_path} is {len(brief)} of {MAX_BRIEF_CHARS} chars: the coder "
        "tends to miss rules in a full brief, and the EM has no room to add to it. Consider two smaller files"
        for file_path, (tid, brief) in sorted(briefs.items())
        if CROWDED_BRIEF_CHARS < len(brief) <= MAX_BRIEF_CHARS
    ]


def later_file_errors(briefs, edges):
    """A brief may name another task's file only when that task comes first.
    One rule for the plan gate and the freeze (D-324). `briefs` is
    {file: (task_id, brief)}, `edges` {file: [files it depends on]}."""
    def earlier(file_path):
        seen, stack = set(), list(edges.get(file_path, []))
        while stack:
            dep = stack.pop()
            if dep not in seen:
                seen.add(dep)
                stack += edges.get(dep, [])
        return seen

    return [
        f"task {tid} brief references '{other}' which is created by {other_id} — but {other_id} "
        f"is not an ancestor of {tid} in the DAG. Either add it to depends_on or rewrite the brief "
        "to not assume that file exists."
        for file_path, (tid, brief) in briefs.items()
        for other, (other_id, _) in briefs.items()
        if other != file_path and other in brief and other not in earlier(file_path)
    ]


def oversized_brief_errors(briefs):
    """D-261: a TPM verbatim brief longer than MAX_BRIEF_CHARS can never
    pass the plan gate. Name each one (task id, file, length) so the TPM
    tightens or splits it; the EM must never paraphrase it into a plan.
    `briefs` is {file: (task_id, brief)}."""
    return [
        f"verbatim brief {tid} — {file_path} is {len(brief)} chars "
        f"(max {MAX_BRIEF_CHARS}); tighten or split it and restage"
        for file_path, (tid, brief) in sorted(briefs.items())
        if len(brief) > MAX_BRIEF_CHARS
    ]


def cmd_check_brief_lengths(erd_path):
    """Refreeze gate (D-261): every verbatim brief block in the staged
    ERD-DELTA fits MAX_BRIEF_CHARS. A nearly full one is a warning (D-324)."""
    briefs = _parse_brief_blocks(Path(erd_path).read_text())
    for warning in crowded_brief_warnings(briefs):
        print(f"WARNING: {warning}", file=sys.stderr)
    errs = oversized_brief_errors(briefs)
    if errs:
        fail(errs)


def _staged_delta_preview(contracts, tests_dir):
    """What the DELTA file of a freeze now being staged will hold, as far as
    _is_planning_only_delta needs it."""
    from refreeze_delta import function_changes

    before = load_json(CONTRACTS, "frozen contracts") if CONTRACTS.exists() else {}
    tests = Path(tests_dir)
    changed = set()
    for name in {p.relative_to(root) for root in (tests, Path("tests"))
                 for p in root.rglob("*.py")}:
        old, new = (root / name for root in (Path("tests"), tests))
        sources = [p.read_text() if p.is_file() else "" for p in (old, new)]
        if sources[0] != sources[1]:
            changed |= function_changes(f"tests/{name}", *sources)[0]
    # A freeze that stages no contracts declares no files of its own (D-86).
    return {"changed_files": [] if contracts == before else contracts.get("changed_files", []),
            "changed_tests": sorted(changed)}


def stacked_brief_findings(text, contracts, active, inventory, tests_dir):
    """(warnings, errors) for briefs this freeze adds to earlier ones in the
    open milestone (D-276). The build delivers them joined; past MAX_BRIEF_CHARS it halts."""
    if not active:
        return [], []
    deltas = {_delta_version(path): load_json(path, "active milestone delta") for path in active}
    deltas[None] = _staged_delta_preview(contracts, tests_dir)
    segments = active_brief_segments([*active_erd_delta_texts(active), (None, text)], deltas)
    warnings, errors = [], []
    for file_path, segs in sorted(segments.items()):
        if len(segs) < 2:
            continue
        size = len("\n\n".join(brief.strip() for _, _, brief in segs))
        earlier = ", ".join(label for label, _, _ in segs if label != "unversioned")
        advice = (f"If this freeze restates the whole change, head it "
                  f"`### {segs[-1][1]} — {file_path} (replaces)`")
        if size > MAX_BRIEF_CHARS and file_path in inventory:
            errors.append(
                f"the brief for {file_path} is added to the brief from {earlier}, still in "
                f"force in this milestone: {size} chars together (max {MAX_BRIEF_CHARS}), so "
                f"the build would halt. {advice}; otherwise shorten or split it")
        elif segs[-1][0] == "unversioned":
            warnings.append(
                f"the brief for {file_path} is added to the brief from {earlier}, still in "
                f"force in this milestone: the coder gets both ({size} of {MAX_BRIEF_CHARS} "
                f"chars). {advice}")
    return warnings, errors


def cmd_check_instructions(erd_path, contracts_path, tests_dir):
    """Refreeze gate (D-269..D-272, D-276): report every staged instruction the build
    would drop or could not satisfy, all at once. `tests_dir` is the suite as
    this freeze leaves it; a table its fixtures create is a declaration."""
    from instruction_checks import (
        brief_errors, column_errors, dag_errors, declared_columns, exported_names,
        homeless_names, missing_links, source_testids, testid_findings)
    from repair_history import note_errors

    text = Path(erd_path).read_text()
    contracts = load_json(Path(contracts_path), "contracts")
    briefs = _parse_brief_blocks(text)
    active = open_milestone_deltas()
    inventory = set(contracts.get("files", []))
    if active:
        inventory.update(active_inventory_files(active, contracts))
    edges, unplaced, spans = _read_delta_dag(text, briefs)
    errors = brief_errors(text, _BRIEF_RE, inventory, contracts.get("no_edit_files", []))
    errors += dag_errors(text, briefs, edges, spans, unplaced, inventory)
    if edges:   # without a stated order the EM still sets it
        order = {file: list(deps) for file, deps in edges.items()}
        for _, earlier in active_erd_delta_texts(active) if active else []:
            for file, deps in _parse_delta_dag(earlier, _parse_brief_blocks(earlier)).items():
                order.setdefault(file, []).extend(deps)
        errors += later_file_errors(briefs, order)
        errors += missing_links(briefs, exported_names(contracts), order)
    errors += note_errors(text, inventory)
    stacked, too_long = stacked_brief_findings(text, contracts, active, inventory, tests_dir)
    errors += too_long
    files = [path for tree in (tests_dir, *build_dir().split())
             for path in sorted(Path(tree).rglob("*"))
             if path.is_file() and path.suffix in
             {".py", ".js", ".mjs", ".html", ".sql", ".swift"}]
    tables = declared_columns(
        [path.read_text(errors="ignore") for path in files]
        + [brief for _, brief in briefs.values()], contracts.get("schemas"))
    errors += column_errors(briefs, tables)
    errors += homeless_names(
        briefs, exported_names(contracts), edges,
        {file: Path(file).read_text(errors="ignore") for file in briefs if Path(file).is_file()})
    locked = {entry["testid"] for entry in contracts.get("ui", [])
              if isinstance(entry, dict) and isinstance(entry.get("testid"), str)}
    unlocked, warnings = testid_findings(
        briefs, locked, source_testids(p for p in files if Path(tests_dir) not in p.parents))
    for warning in [*stacked, *warnings]:
        print(f"WARNING: {warning}", file=sys.stderr)
    for error in [*errors, *unlocked]:
        print(f"INSTRUCTION FAIL: {error}", file=sys.stderr)
    if errors or unlocked:
        sys.exit(1)
    print(f"instructions ok: {len(briefs)} brief(s), "
          f"{sum(map(len, edges.values()))} dependency edge(s) read")


# D-262: one statement may list several dependencies. The first edge alone
# used to match, silently dropping the rest (Everything M3.5).
_DAG_DEPENDS_RE = re.compile(
    r"`([^`\n]+)`\s+depends on\s+"
    r"(`[^`\n]+`(?:\s*(?:,\s*(?:and\s+)?|and\s+)`[^`\n]+`)*)")


# D-270: a step's label may hold hyphens (`T1 (proof-client.js) -> T2`). The old
# pattern stopped at the first one and dropped the rest of the chain. A chain
# may wrap onto the next line, but never past a blank line, list item or heading.
_ORDER_STEP = r"T\d+(?:[^->\n]|-(?!>)|\n(?!\s*(?:\n|[-*#])))*"
_TASK_ORDER_RE = re.compile(
    rf"Task order:\s*((?:{_ORDER_STEP}->\s*)+T\d+(?:\s*\([^)\n]*\))?)")
_STEP_LABEL_RE = re.compile(r"\s*(T\d+)(?:\s*\(\s*`?([^\s`)]+)`?\s*\))?")


def _read_delta_dag(text, brief_files):
    """(edges, unplaced step ids, spans read) from the delta's DAG prose:
      - "`<file> depends on <file>`" statements, whose right side may list
        several files: "`a` depends on `b`, `c` and `d`" (D-262)
      - "Task order: T1 (label) -> T2 (label) -> ..." chains
    A step is the file its id briefs in this delta. A repair freeze orders
    tasks it does not re-brief, so such a step is the file its label names:
    a path, or a file name that only one file in this delta has (D-270)."""
    edges = {}
    spans = []
    for m in _DAG_DEPENDS_RE.finditer(text):
        edges.setdefault(m.group(1), []).extend(re.findall(r"`([^`\n]+)`", m.group(2)))
        spans.append(m.span())
    ids = [tid for tid, _ in brief_files.values()]
    by_id = {tid: f for f, (tid, _) in brief_files.items() if ids.count(tid) == 1}
    named = set(brief_files) | set(edges) | {d for deps in edges.values() for d in deps}

    def step_file(tid, label):
        if tid in by_id or not label:
            return by_id.get(tid)
        if "/" in label:
            return label
        same_name = [f for f in named if f.rsplit("/", 1)[-1] == label]
        return same_name[0] if len(same_name) == 1 else None

    unplaced = []
    for chain in _TASK_ORDER_RE.finditer(text):
        spans.append(chain.span())
        steps = [m.groups() for s in chain.group(1).split("->")
                 if (m := _STEP_LABEL_RE.match(s))]
        files = [step_file(*step) for step in steps]
        unplaced += [tid for (tid, _), f in zip(steps, files) if f is None]
        for prev, cur in zip(files, files[1:]):
            if prev and cur:
                edges.setdefault(cur, []).append(prev)
    return edges, unplaced, spans


def _parse_delta_dag(text, brief_files):
    """Dependency edges {file: [dep, ...]} from the delta's DAG prose. Files
    must resolve to inventory files; the callers refuse the others."""
    return _read_delta_dag(text, brief_files)[0]


def stated_owners(erd_texts):
    """{test family: file} from the "## Test-to-file mapping" rows of
    `erd_texts`, oldest first: the newest statement wins (D-273). A family one
    freeze gives to two files is ambiguous and has no stated owner."""
    owners = {}
    for _, body in erd_texts:
        local = {}
        for node_id, file_path in _parse_mapping_pins(body).items():
            local.setdefault(_id_family(node_id), set()).add(file_path)
        for family, files in local.items():
            owners[family] = files.pop() if len(files) == 1 else None
    return {family: owner for family, owner in owners.items() if owner}


def cmd_test_owners():
    """Print the last stated owner of every frozen test, across all freezes
    (D-273). contracts.test_mapping holds current pins only, so a TPM
    re-pinning an old test had to reconstruct its owner from history."""
    from refreeze_delta import owner_history

    owners = owner_history(APPROVED)
    unowned = []
    for family in sorted({_id_family(line.strip())
                          for line in NODEIDS.read_text().splitlines() if line.strip()}):
        if family in owners:
            print(f"* `{family}` -> `{owners[family]}`")
        else:
            unowned.append(family)
    if unowned:
        print(f"no owner was ever stated for {len(unowned)} test(s):", file=sys.stderr)
        for family in unowned:
            print(f"  {family}", file=sys.stderr)


def _parse_mapping_pins(text):
    """{node-id: file} from the TPM's "## Test-to-file mapping" section —
    the delta-side pin table the frozen contracts.json test_mapping cannot
    yet hold (a NEW test added by this delta is frozen only after the
    freeze; its ownership pin lives here first)."""
    m = re.search(r"^##\s+Test-to-file mapping\s*$", text, re.M)
    if not m:
        return {}
    return dict(_MAP_PIN_RE.findall(text[m.end():]))


_TOP_SECTION_RE = re.compile(r"^##\s+([^\n]+?)\s*$", re.M)
_MAPPING_ROW_RE = re.compile(
    r"(?m)^[ \t]*(?:[*-]\s*)?`[^`\n]+`[ \t]*(?:\n[ \t]*)?"
    r"->[ \t]*`[^`\n]+`[ \t]*(?:\n|$)"
)
_DAG_EDGE_LINE_RE = re.compile(
    r"(?m)^.*`[^`\n]+`\s+depends on\s+`[^`\n]+`.*(?:\n|$)"
)
_TASK_ORDER_LINE_RE = re.compile(r"(?m)^.*Task order:.*(?:\n|$)")
_HISTORICAL_SPEC_HEADINGS = {
    "Changed acceptance criteria",
    "Superseded acceptance criteria",
}


def _top_sections(text):
    """Return preamble plus ordered top-level Markdown sections."""
    matches = list(_TOP_SECTION_RE.finditer(text))
    if not matches:
        return text.strip(), []
    preamble = text[:matches[0].start()].strip()
    sections = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections.append((match.group(1).strip(), text[match.end():end].strip()))
    return preamble, sections


def compact_active_erd_context(erd_texts, deltas_by_version=None):
    """Semantically compact model-facing active-freeze instructions (D-166).

    Versioned ERD deltas remain immutable and plan synthesis still consumes
    every raw slice.  This renderer changes only the model-facing view:
    historical preambles, changed-file inventories, and assumptions are audit
    narrative already superseded by the current capsule and active JSON
    inventory. Historical AC changes remain versioned; repeated coder briefs,
    ownership pins, and DAG edges are emitted once in first-seen order. Unique
    incremental execution instructions remain byte-for-byte present. A
    one-freeze milestone keeps its original body.

    D-230: coder briefs come from active_brief_segments, the rule plan
    synthesis uses, so a brief a later freeze replaced (planning-only
    freeze, or a `(replaces)` label) is dropped from the model's view as it
    is from the plan. Before, every distinct brief stayed: everything
    v23..v28 carried five `app.js` briefs and pushed em-context past its
    budget.
    """
    texts = list(erd_texts)
    if not texts:
        return "(active milestone has no ERD instructions)"
    if len(texts) == 1:
        version, body = texts[0]
        label = f"v{version}" if version is not None else "unversioned"
        return f"## Active freeze instructions — {label}\n{body.rstrip()}"

    retained_sections = []
    seen_sections = set()
    brief_rows = []
    seen_briefs = set()
    in_force = {
        (file_path, brief)
        for file_path, segs in active_brief_segments(
            texts, deltas_by_version).items()
        for _, _, brief in segs
    }
    mapping_rows = []
    seen_mappings = set()
    dag_edges = []
    seen_edges = set()
    residual_rows = []
    seen_residuals = set()
    latest_preamble = ""

    for index, (version, body) in enumerate(texts):
        label = f"v{version}" if version is not None else "unversioned"
        is_latest = index == len(texts) - 1
        preamble, sections = _top_sections(body)
        latest_preamble = preamble

        for file_path, (task_id, brief) in _parse_brief_blocks(body).items():
            key = (file_path, brief)
            if key in in_force and key not in seen_briefs:
                seen_briefs.add(key)
                brief_rows.append((label, task_id, file_path, brief))

        for node_id, file_path in _parse_mapping_pins(body).items():
            key = (node_id, file_path)
            if key not in seen_mappings:
                seen_mappings.add(key)
                mapping_rows.append(key)

        local_briefs = _parse_brief_blocks(body)
        for file_path, dependencies in _parse_delta_dag(body, local_briefs).items():
            for dependency in dependencies:
                key = (file_path, dependency)
                if key not in seen_edges:
                    seen_edges.add(key)
                    dag_edges.append(key)

        for heading, section_body in sections:
            if heading == "Coder briefs (verbatim)":
                continue
            if heading == "Test-to-file mapping":
                residual = _MAPPING_ROW_RE.sub("", section_body).strip()
                if is_latest and residual and residual not in seen_residuals:
                    seen_residuals.add(residual)
                    residual_rows.append((label, heading, residual))
                continue
            if "DAG" in heading:
                residual = _DAG_EDGE_LINE_RE.sub("", section_body)
                residual = _TASK_ORDER_LINE_RE.sub("", residual).strip()
                if is_latest and residual and residual not in seen_residuals:
                    seen_residuals.add(residual)
                    residual_rows.append((label, heading, residual))
                continue
            if not is_latest and heading not in _HISTORICAL_SPEC_HEADINGS:
                continue
            key = (heading, section_body)
            if key not in seen_sections:
                seen_sections.add(key)
                retained_sections.append((label, heading, section_body))

    first_version = texts[0][0]
    last_version = texts[-1][0]
    first_label = f"v{first_version}" if first_version is not None else "unversioned"
    last_label = f"v{last_version}" if last_version is not None else "unversioned"
    out = [f"## Active freeze instructions — compacted {first_label}..{last_label}"]
    if latest_preamble:
        out.extend(["", f"<!-- latest freeze preamble: {last_label} -->", latest_preamble])
    for label, heading, section_body in retained_sections + residual_rows:
        out.extend(["", f"<!-- active freeze section: {label} -->", f"## {heading}"])
        if section_body:
            out.extend(["", section_body])
    if mapping_rows:
        out.extend(["", "## Test-to-file mapping (active, deduplicated)", ""])
        out.extend(f"* `{node_id}` -> `{file_path}`" for node_id, file_path in mapping_rows)
    if dag_edges:
        out.extend(["", "## Task DAG (active, deduplicated)", ""])
        out.extend(f"`{file_path}` depends on `{dependency}`"
                   for file_path, dependency in dag_edges)
    if brief_rows:
        out.extend(["", "## Coder briefs (active, deduplicated)"])
        for label, task_id, file_path, brief in brief_rows:
            out.extend(["", f"### {label}/{task_id} — {file_path}", "", brief])

    compact = "\n".join(out).rstrip() + "\n"
    raw = "\n\n".join(
        f"## Active freeze instructions — "
        f"{f'v{version}' if version is not None else 'unversioned'}\n{body.rstrip()}"
        for version, body in texts
    ) + "\n"
    return compact if len(compact.encode()) <= len(raw.encode()) else raw.rstrip()


def runnable_milestone_ids(deltas, contracts, current_ids):
    scope = []
    for d in deltas:
        scope += milestone_scope_ids(
            contracts.get("test_mapping") or {},
            d.get("changed_files", []),
            d.get("changed_tests", []),
            d.get("changed_tests_granularity", "file"), current_ids)
    runnable = set(scope)
    if current_ids is not None:
        # Completeness repair can add historical pin spellings. Emit the
        # collected cases for a bare pin, or the bare AST id for a case pin.
        by_family = {}
        for n in current_ids:
            by_family.setdefault(_id_family(n), set()).add(n)
        runnable = set()
        for n in scope:
            family = _id_family(n)
            if n in current_ids:
                runnable.add(n)
            elif n == family:
                runnable.update(by_family.get(family, ()))
            elif family in current_ids:
                runnable.add(family)
    return runnable


def synthesis_ownership(deltas, contracts, erd_texts, current_ids, extra_nodes=()):
    runnable = runnable_milestone_ids(deltas, contracts, current_ids)
    pins = dict(contracts.get("test_mapping") or {})
    for _, body in erd_texts:
        pins.update(_parse_mapping_pins(body))
    owners = _family_mapping(pins)
    for owner, cases in contracts.get("integration_tests", {}).items():
        for entry in cases.values():
            tests = entry.get("tests", []) if isinstance(entry, dict) else entry
            if isinstance(tests, list):
                for family in tests:
                    if owners.setdefault(family, owner) != owner:
                        fail([f"conflicting integration test ownership for {family}"])
    return {n: owners.get(_id_family(n)) for n in sorted(runnable.union(extra_nodes))}


def preview_synthesis_pins(root, contracts_path, erd, *files):
    """Advisory only. Include earlier unresolved freezes in the comparison."""
    from refreeze_delta import compute_test_delta, static_nodeids, verdict_only_tests

    root = Path(root)
    contracts = load_json(Path(contracts_path), "preview contracts")
    current = static_nodeids(root)
    old_sources = {f: Path(f).read_text() for f in files if Path(f).is_file()}
    new_sources = {f: (root / f).read_text() for f in files if (root / f).is_file()}
    changed, _ = compute_test_delta(set(), current, set(files), set(), old_sources, new_sources)
    old_ids = set(NODEIDS.read_text().splitlines()) if NODEIDS.exists() else set()
    changed = sorted(set(changed) - verdict_only_tests(old_ids, changed, old_sources, new_sources))
    delta = {"changed_files": contracts.get("changed_files", []),
             "changed_tests": changed, "changed_tests_granularity": "function"}
    body = Path(erd).read_text() if Path(erd).is_file() else ""
    version = int(VERSION.read_text()) if VERSION.exists() else 0
    preview_ownership(delta, contracts, current, version, body)


def preview_boundaries(root, contracts_path):
    """Advisory only (D-269): the D-248 check needs collected node-ids, which
    exist after the apply. Static ids carry no parameter cases, so a critical
    mutation's case is taken on trust when its test function exists."""
    from refreeze_delta import static_nodeids

    contracts = load_json(Path(contracts_path), "preview contracts")
    current = static_nodeids(Path(root))
    families = {_id_family(n) for n in current}
    mutations = contracts.get("critical_mutations", [])
    cases = {m["test"] for m in mutations if isinstance(m, dict)
             and isinstance(m.get("test"), str) and _id_family(m["test"]) in families
             } if isinstance(mutations, list) else set()
    already = set(_boundary_errors(contracts))      # the spec preflight's findings
    for error in _boundary_errors(contracts, current | cases):
        if error not in already:
            print(f"WARNING: the apply will reject this: {error}", file=sys.stderr)


def open_milestone_deltas(version=None):
    """Delta files frozen since the last completed spec, oldest first."""
    if version is None:
        version = int(VERSION.read_text()) if VERSION.exists() else 0
    ledger = Path(".pipeline-completions.json")
    baseline = 0
    if ledger.exists():
        baseline = max(map(int, load_json(ledger, "completion ledger")["specs"]), default=0)
    paths = [APPROVED / f"DELTA-v{i}.json" for i in range(baseline + 1, version + 1)]
    return [p for p in paths if p.is_file()]


def warn_uncheckable_files(contracts, version):
    """Name each file an earlier freeze of this milestone left unfinished that no
    pinned test and no smoke check can accept (D-288)."""
    paths = open_milestone_deltas(version)
    merged = active_contracts(contracts, paths)
    owners = synthesis_ownership(
        [load_json(path, "open milestone delta") for path in paths], merged,
        active_erd_delta_texts(paths), set(NODEIDS.read_text().splitlines()))
    for f in active_inventory_files(paths, merged):
        if f not in contracts.get("files", []) and f not in merged.get("smoke_checks", {}) \
                and f not in owners.values():
            print(f"WARNING: {f} is unfinished from an earlier freeze and has no check of its own. Pin a "
                  "test to it or stage a smoke check, or planning may stop.", file=sys.stderr)


def preview_ownership(delta, contracts, current, version, body, runtime_only=False):
    paths = open_milestone_deltas(version)
    history = active_erd_delta_texts(paths) if paths else []
    ownership = synthesis_ownership([delta], contracts, history + [(None, body)], current)
    inventory = set(contracts.get("files", []))
    if paths:
        inventory.update(active_inventory_files(paths, contracts))
    if runtime_only:
        from refreeze_delta import static_nodeids
        static = {_id_family(n) for n in static_nodeids(Path("."))}
    for n, owner in ownership.items():
        if runtime_only and _id_family(n) in static:
            continue
        if owner not in inventory:
            reason = f"owner {owner} outside this freeze's inventory" if owner else "no ownership pin"
            print(f"WARNING: synthesis ownership: {n}: {reason}", file=sys.stderr)


def _check_acceptance_dag(body, briefs, task_ids, edges, unplaced):
    """Only explicit, fully parsed dependencies can place an unbriefed task."""
    if unplaced:
        fail([f"--synthesize-plan: ambiguous Task order step(s) {sorted(set(unplaced))}"])
    # Even an empty heading names a task. Do not silently renumber it.
    for line in body.splitlines():
        if (m := _BRIEF_RE.match(line)) and task_ids.get(m[2]) != m[1]:
            fail([f"--synthesize-plan: ambiguous task id {m[1]} for {m[2]}"])
    preamble, sections = _top_sections(body)
    text = "\n".join([preamble, *(part for title, part in sections
                                 if title != "Coder briefs (verbatim)")])
    declared, _, spans = _read_delta_dag(text, briefs)
    if declared != edges:
        fail(["--synthesize-plan: ambiguous dependency inside a coder brief"])
    # The shared parser can read a prefix of a list. Require the entire
    # declaration, including any additional targets, to be understood.
    parsed = dict(spans)
    roots = set()
    for m in re.finditer(r"`([^`\n]+)`\s+depends\s+on\s+", text, re.I):
        if re.match(r"(?:nothing|none)[ \t]*[.;]?[ \t]*$", text[m.end():], re.I | re.M):
            roots.add(m[1])
        elif m.start() not in parsed or not re.match(
                r"[ \t]*[.;]?[ \t]*$", text[parsed[m.start()]:], re.M):
            fail([f"--synthesize-plan: ambiguous dependency statement for {m[1]}"])
    for start in re.finditer(r"Task order:", text, re.I):
        chain = _TASK_ORDER_RE.match(text, start.start())
        if not chain or not re.match(r"[ \t]*[.;]?[ \t]*$", text[chain.end():], re.M):
            fail(["--synthesize-plan: ambiguous Task order declaration"])
        for step in chain[1].split("->"):
            m = _STEP_LABEL_RE.fullmatch(step.rstrip())
            if not m or (m[2] and any(
                    m[2] in (path, Path(path).name) and tid != m[1]
                    for path, tid in task_ids.items())):
                fail([f"--synthesize-plan: ambiguous Task order step {step.strip()}"])
    return roots


def _acceptance_only_brief(file_path: str) -> str:
    """Deterministic minimal brief for an explicitly frozen unchanged file
    (C2a): never carries forward obsolete implementation instructions and never
    manufactures dependencies, contracts, tests or acceptance criteria."""
    return (
        f"No edits permitted for {file_path} (explicitly frozen as unchanged); "
        "run acceptance checks only."
    )


def _unchanged_no_brief_ineligible(
    missing: list[str],
    paths: list[Path],
    deltas: list[dict],
    contracts: dict,
    repair_inputs,
) -> list[str]:
    """Return missing-brief files NOT eligible for C2a mechanical
    acceptance-only synthesis. Fail-closed on any missing, malformed or
    out-of-scope input."""
    if repair_inputs is not None or len(paths) != 1 or len(deltas) != 1:
        return list(missing)
    no_edit = contracts.get("no_edit_files", [])
    contract_files = contracts.get("files", [])
    delta_changed = deltas[0].get("changed_files")
    contract_changed = contracts.get("changed_files", [])
    for field in (no_edit, contract_files, delta_changed, contract_changed,
                  deltas[0].get("changed_contract_ids")):
        if not isinstance(field, list) or not all(isinstance(x, str) for x in field):
            return list(missing)
    no_edit_set = set(no_edit)
    contract_files_set = set(contract_files)
    changed_set = set(delta_changed) | set(contract_changed)
    return [
        f for f in missing
        if f not in no_edit_set
        or f not in contract_files_set
        or f in changed_set
        or not (Path(f).is_file() and not Path(f).is_symlink())
    ]


def cmd_synthesize_plan(delta_paths, repair_inputs=None):
    """Mechanical plan synthesis (B3): when the TPM's ERD-DELTA carries the
    complete decomposition — verbatim briefs except for eligible no-edit files,
    a DAG statement, and a test-to-file pin for every milestone node-id — the
    plan is fully determined and no EM call is needed. This command prints
    that plan JSON to stdout; ensure_plan then runs the full validate() gate
    over it and the gate (not this command) is the authority. On any missing
    piece it refuses (exit 1, reasons on stderr) and the orchestrator falls
    back to the EM full emission with the reasons as context — the EM is
    exception-only in the mechanical lane.

    Ownership rules (all gate-checked afterwards by validate()):
      - one task per inventory file, using a frozen brief or acceptance only
      - tests = milestone_scope_ids(node-ids whose owner file is this task's:
        frozen test_mapping ∪ ERD-DELTA Test-to-file mapping) — plus, per
        D-124's v99 fix, a NEW test pinned in the delta's mapping section
        rides even when the legacy file-granular slice dropped it
      - contracts = changed_contract_ids pinned to this task's file
        (D-120 pins / entry-point self-pins); ride-along claims are never
        synthesized
      - depends_on = the delta's DAG prose (`A` depends on `B` statements and
        Task-order chains), resolved to brief-file tasks
    """
    paths = [Path(p) for p in delta_paths]
    deltas = [load_json(path, f"delta {path}") for path in paths]
    contracts = load_json(CONTRACTS, "frozen contracts")
    files = active_inventory_files(paths, contracts)
    current_ids = ({
        line.strip() for line in NODEIDS.read_text().splitlines()
        if line.strip()
    } if NODEIDS.exists() else None)
    if not files:
        scope = set()
        for delta in deltas:
            scope.update(milestone_scope_ids(
                contracts.get("test_mapping") or {},
                delta.get("changed_files", []),
                delta.get("changed_tests", []),
                delta.get("changed_tests_granularity", "file"), current_ids,
            ))
        changed_contracts = {
            contract_id for delta in deltas
            for contract_id in delta.get("changed_contract_ids", [])
        }
        if scope or changed_contracts:
            fail(["--synthesize-plan: empty active inventory conflicts with "
                  f"runnable tests {sorted(scope)} or changed contracts "
                  f"{sorted(changed_contracts)}"])
        frozen_v = int(VERSION.read_text().strip()) if VERSION.exists() else 1
        print(json.dumps({
            "version": 1, "erd_version": frozen_v, "tasks": [],
        }, indent=2))
        return
    erd_texts = active_erd_delta_texts(paths)
    # A planning-only/doc-only repair, or a brief labeled `(replaces)`,
    # restates the complete brief and supersedes the historical copy;
    # behavioral freezes otherwise accumulate their incremental
    # instructions across the active range (active_brief_segments, D-230).
    briefs = verbatim_briefs(paths, deltas)
    # D-261: an over-long verbatim brief (single or accumulated across the
    # active range) is a TPM spec defect. Refuse with a distinct exit code so
    # the orchestrator halts instead of handing planning to the EM, which
    # would paraphrase every brief to fit (Everything v92).
    oversized = oversized_brief_errors(
        {f: briefs[f] for f in files if f in briefs})
    if oversized:
        for m in oversized:
            print(f"PLAN GATE FAIL: --synthesize-plan: {m}", file=sys.stderr)
        sys.exit(BRIEF_TOO_LONG_RC)
    missing = [f for f in files if f not in briefs]
    auto_no_edit: set[str] = set()
    if missing:
        ineligible = _unchanged_no_brief_ineligible(
            missing, paths, deltas, contracts, repair_inputs,
        )
        if ineligible:
            fail(["--synthesize-plan: no verbatim coder brief for "
                  f"{len(ineligible)} inventory file(s): {sorted(ineligible)} — TPM "
                  "briefs for every file are the mechanical-lane precondition; "
                  "the EM must emit the full plan"])
        auto_no_edit = set(missing)
    if auto_no_edit:
        supplied_ids = [briefs[f][0] for f in files if f in briefs]
        if len(set(supplied_ids)) != len(supplied_ids):
            fail(["--synthesize-plan: duplicate task id(s) across supplied "
                  "verbatim briefs — cannot allocate missing task ids "
                  "unambiguously"])
        used_ids = set(supplied_ids)
        task_ids = {}
        next_num = 1
        for f in files:
            if f in briefs:
                task_ids[f] = briefs[f][0]
            else:
                while f"T{next_num}" in used_ids:
                    next_num += 1
                tid = f"T{next_num}"
                task_ids[f] = tid
                used_ids.add(tid)
                next_num += 1
    else:
        ids = [briefs[f][0] for f in files]
        if len(set(ids)) != len(ids):
            ids = [f"T{i}" for i in range(1, len(files) + 1)]
        task_ids = dict(zip(files, ids))
    if repair_inputs:
        prior = _load_plan_lenient(repair_inputs[0])
        scope = load_json(Path(repair_inputs[1]), "subtree scope")
        previous = {t["file"]: t for t in prior["tasks"]}
        reserved = {t["id"] for t in prior["tasks"]}
        if len(previous) != len(prior["tasks"]) or len(reserved) != len(previous):
            fail(["ambiguous prior plan: repeated task id or file"])
        # Local brief labels describe the new DAG. Resolve its edges by file
        # before emitting persistent ids, including when a new file takes T1.
        used = reserved | {task_ids[f] for f in files if f not in previous}
        fresh = (f"T{i}" for i in range(1, len(used) + len(files) + 1)
                 if f"T{i}" not in used)
        for file in files:
            if file in previous:
                task_ids[file] = previous[file]["id"]
            elif task_ids[file] in reserved:
                task_ids[file] = next(fresh)

    edges = {}
    no_deps = set()
    for _, body in erd_texts:
        local_briefs = _parse_brief_blocks(body)
        local_edges, unplaced, _ = _read_delta_dag(body, local_briefs)
        if auto_no_edit:
            no_deps = _check_acceptance_dag(
                body, local_briefs, task_ids, local_edges, unplaced)
        for file_path, deps_for_file in local_edges.items():
            edges.setdefault(file_path, []).extend(deps_for_file)
    unknown = sorted(set(edges) - set(files))
    if unknown:
        fail(["--synthesize-plan: DAG prose references non-inventory file(s) "
              f"{unknown} — no task can own their dependency edges"])
    targets = {d for deps in edges.values() for d in deps}
    unknown_t = sorted(targets - set(files))
    if unknown_t:
        fail(["--synthesize-plan: DAG prose depends on non-inventory file(s) "
              f"{unknown_t} — no task can claim those dependency edges"])
    if len(files) > 1 and not edges:
        fail(["--synthesize-plan: no DAG statement in ERD-DELTA (no "
              "`<file> depends on <file>` line and no Task-order chain) — "
              "dependencies are semantic, never assumed empty; the EM must "
              "emit the full plan"])
    if auto_no_edit:
        conflicting_dag = sorted(
            f for f in auto_no_edit if f in no_deps and edges.get(f))
        if conflicting_dag:
            fail(["--synthesize-plan: conflicting DAG statements for "
                  f"unchanged file(s) {conflicting_dag} (both `depends on "
                  "nothing` and explicit dependencies)"])
        if len(files) > 1:
            placed = set(edges) | targets | (no_deps & set(files))
            omitted_dag = sorted(f for f in auto_no_edit if f not in placed)
            if omitted_dag:
                fail(["--synthesize-plan: unchanged file(s) "
                      f"{omitted_dag} have no unambiguous DAG placement in "
                      "ERD-DELTA"])
    deps = {f: sorted({task_ids[d] for d in edges.get(f, [])}) for f in files}
    for f in files:
        if task_ids[f] in deps[f]:
            fail([f"--synthesize-plan: self-dependency in DAG prose for {f}"])

    ownership = synthesis_ownership(deltas, contracts, erd_texts, current_ids)
    unpinned = [n for n, owner in ownership.items() if not owner]
    if unpinned:
        fail(["--synthesize-plan: milestone node-id(s) with no ownership pin "
              f"in test_mapping or the delta's Test-to-file mapping: "
              f"{unpinned} — the EM must place them"])

    changed_contracts = set()
    for d in deltas:
        changed_contracts |= set(d.get("changed_contract_ids", []))
    cpins = contract_file_pins(contracts)

    if auto_no_edit:
        changed_owned = sorted(
            f for f in auto_no_edit
            if any(cpins.get(c) == f for c in changed_contracts))
        if changed_owned:
            fail(["--synthesize-plan: unchanged file(s) "
                  f"{changed_owned} own changed contract(s) in this delta — "
                  "cannot synthesize acceptance-only task without a brief"])
        smoke_checks = contracts.get("smoke_checks", {})
        if not isinstance(smoke_checks, dict):
            fail(["--synthesize-plan: invalid contracts.smoke_checks — "
                  "cannot verify acceptance signal for unchanged file(s)"])
        no_acceptance = sorted(
            f for f in auto_no_edit
            if not any(owner == f for owner in ownership.values())
            and not (isinstance(smoke_checks.get(f), str)
                     and smoke_checks[f].strip()))
        if no_acceptance:
            fail(["--synthesize-plan: no existing acceptance signal (no owned "
                  "milestone tests and no frozen smoke_check) for unchanged "
                  f"file(s) {no_acceptance}"])

    tasks = []
    for f in files:
        brief = (_acceptance_only_brief(f) if f in auto_no_edit
                 else briefs[f][1])
        tasks.append({
            "id": task_ids[f],
            "file": f,
            "depends_on": deps[f],
            "brief": brief,
            "contracts": sorted(c for c in changed_contracts
                                if cpins.get(c) == f),
            "tests": sorted(n for n, owner in ownership.items() if owner == f),
        })
    if auto_no_edit and toposort(tasks) is None:
        fail(["--synthesize-plan: dependency cycle detected in ERD-DELTA DAG"])
    version = 1
    if repair_inputs:
        carried_files = {t["file"] for t in scope["carried"]}
        if previous.keys() - set(files):
            fail(["repair synthesis cannot preserve a task outside the inventory"])
        for task in tasks:
            old = previous.get(task["file"])
            if old is None:
                continue
            if old["id"] != task["id"]:
                fail([f"repair synthesis would renumber {old['id']} ({task['file']})"])
            # D-275: a carried task is rebuilt from the frozen brief and order.
            # The prior plan's copy may hold EM wording or edges an earlier
            # closure repair added; refusing over them sent planning to the EM.
            if task["file"] in carried_files:
                task["contracts"] = sorted(
                    {*task["contracts"], *carried_claims(old, contracts, paths)})
        # The subtree also owes still-runnable tests from the previous plan.
        # Historical parameter spellings resolve against this freeze.
        required = runnable_milestone_ids(
            [{"changed_tests": scope["map_nodeids"]
              + [n for file in carried_files for n in previous[file]["tests"]],
              "changed_tests_granularity": "function"}],
            {}, current_ids)
        # Keep runnable cases on their prior owner unless this freeze
        # explicitly repins them. Never infer an owner for a new test.
        prior_owners = {n: t["file"] for t in prior["tasks"] for n in t["tests"]}
        current_owners = synthesis_ownership(deltas, contracts, erd_texts, current_ids, required)
        assigned = {n for t in tasks for n in t["tests"]}
        for task in tasks:
            for node in sorted(required - assigned):
                if (current_owners[node] or prior_owners.get(node)) == task["file"]:
                    task["tests"].append(node)
                    assigned.add(node)
            task["tests"].sort()
        missing = required - assigned
        if missing:
            fail([f"repair synthesis would drop carried tests: {sorted(missing)}"])
        for i, task in enumerate(tasks):        # same content: keep its bytes
            old = previous.get(task["file"])
            if old and all(old[k] == task[k] if isinstance(old[k], str)
                           else set(old[k]) == set(task[k]) for k in task):
                tasks[i] = old
        version = prior["version"] + 1
    frozen_v = 1
    if VERSION.exists():
        try:
            frozen_v = int(VERSION.read_text().strip())
        except ValueError:
            pass
    print(json.dumps({
        "version": version,
        "erd_version": frozen_v,
        "tasks": tasks,
    }, indent=2))


def _load_plan_lenient(path, what="prior plan"):
    """Structural load of a plan that validated against a PREVIOUS spec —
    the full validate() would rightly reject it as stale, but the subtree
    machinery only needs its task graph to be well-formed."""
    plan = load_json(Path(path), what)
    if not isinstance(plan, dict) or not isinstance(plan.get("tasks"), list) \
            or not plan["tasks"]:
        fail([f"{what}: not a plan-shaped object (non-empty tasks array required)"])
    errs = []
    for i, t in enumerate(plan["tasks"]):
        if not isinstance(t, dict):
            errs.append(f"{what}: tasks[{i}] is not an object")
            continue
        missing = TASK_REQUIRED - set(t)
        if missing:
            extra = sorted(set(t) - TASK_REQUIRED)
            errs.append(
                f"{what}: tasks[{i}] missing required key(s) {sorted(missing)}"
                + (f"; has unexpected {extra} (task keys are exactly "
                   f"{sorted(TASK_REQUIRED)})" if extra else ""))
            continue
        if not isinstance(t["id"], str) or not isinstance(t["file"], str):
            errs.append(f"{what}: tasks[{i}]: id and file must be strings")
        for key in ("depends_on", "contracts", "tests"):
            if not isinstance(t[key], list) \
                    or not all(isinstance(x, str) for x in t[key]):
                errs.append(f"{what}: task {t.get('id')}: {key} must be an "
                            f"array of strings")
    if errs:
        fail(errs)
    return plan


def ride_along_claims(task, contracts, delta_paths):
    """The contracts `task` claims on its own file that no active freeze
    changed. The plan gate rejects them; a task carried from an earlier
    milestone still has that milestone's claims and drops them (D-277)."""
    if not delta_paths:
        return []
    changed = delta_changed_contract_ids(delta_paths)
    pins = contract_file_pins(contracts)
    return sorted(c for c in task["contracts"]
                  if pins.get(c) == task["file"] and c not in changed)


def carried_claims(task, contracts, delta_paths):
    dropped = ride_along_claims(task, contracts, delta_paths)
    return [c for c in task["contracts"] if c not in dropped]


def cmd_subtree_scope(prior_path, delta_paths):
    """What must a delta re-plan cover? Computed against the prior plan and
    the CURRENT frozen spec. Prints a scope JSON for the orchestrator.
    Refuses (exit 1, reason on stderr) whenever a subtree re-plan cannot
    soundly express the delta; the caller falls back to full emission."""
    prior = _load_plan_lenient(prior_path)
    contracts = load_json(CONTRACTS, "frozen contracts")
    if not NODEIDS.exists():
        fail(["frozen test-nodeids missing — run scripts/refreeze.sh first"])
    current_ids = {
        line.strip() for line in NODEIDS.read_text().splitlines() if line.strip()
    }
    inventory = active_inventory_files([Path(p) for p in delta_paths], contracts)
    tasks = prior["tasks"]
    prior_files = {t["file"] for t in tasks}
    removed = sorted(prior_files - set(inventory))
    if removed:
        fail([f"subtree scope refused: file(s) left the inventory: {removed} "
              f"— carried briefs and dependencies may assume them; re-plan "
              f"in full"])
    deltas = [load_json(Path(p), f"delta {p}") for p in delta_paths]
    mapping = contracts.get("test_mapping") or {}
    hit = set()
    direct = set()
    changed_tests = set()
    contract_changed = False
    for d in deltas:
        # D-130: the delta's authoritative milestone slice (mapping ∩
        # changed tests, family-matched) drives BOTH what invalidates and
        # what the EM maps. Raw changed_tests are file-granular: a tiny
        # diff in a big test file stages every node-id it contains, but
        # only the pinned test-level set is this milestone's work — the
        # rest (relabeled leftovers, D-116) must neither re-plan carried
        # tasks nor enter map_ids (audit 2026-08-08: v87 staged 6 real +
        # 52 relabeled; the run re-emitted and re-mapped all 58).
        slice_ids = milestone_scope_ids(
            mapping, d.get("changed_files", []), d.get("changed_tests", []),
            d.get("changed_tests_granularity", "file"), current_ids)
        invalidation_ids = set(slice_ids) | set(d.get("retired_tests", []))
        invalidation_ids.update(d.get("unconfirmed_cases", []))
        if "retired_tests" not in d:
            invalidation_ids |= set(d.get("changed_tests", [])) - current_ids
        hit |= _hit_task_ids(tasks, d, sorted(invalidation_ids))
        direct |= _hit_task_ids(tasks, d, sorted(invalidation_ids), transitive=False)
        changed_tests |= set(slice_ids)
        if d.get("changed_contract_ids"):
            contract_changed = True
    # A new predecessor can move an acceptance-only task into the affected
    # subtree. Resolve the frozen graph by path, never by its local T labels.
    locked = set(active_contracts(contracts, [Path(p) for p in delta_paths]).get("no_edit_files", []))
    new_owners = set(inventory) - prior_files
    if new_owners and locked & prior_files:
        for path in delta_paths:
            version = _delta_version(Path(path))
            snapshot = APPROVED / f"ERD-DELTA-v{version}.md"
            if snapshot.is_file():
                body = snapshot.read_text()
                edges = _parse_delta_dag(body, _parse_brief_blocks(body))
                moved = [f for f in locked & prior_files if new_owners.intersection(edges.get(f, []))]
                hit |= _hit_task_ids(tasks, {"changed_files": moved})
                direct |= {t["id"] for t in tasks if t["file"] in moved}
    # D-277: a locked file reached only because a file it depends on changes
    # has nothing to re-plan. --affected still resets and rechecks it.
    hit -= {t["id"] for t in tasks if t["file"] in locked} - direct
    reemit = [{"file": t["file"], "keep_id": t["id"]}
              for t in tasks if t["id"] in hit]
    new_files = sorted(new_owners)
    # Node-ids the EM must (re)map: the deltas' still-current changed tests,
    # plus everything previously mapped to a task being re-emitted. Any
    # changed id that was previously mapped belongs to a hit task by
    # construction (the mapping intersection is what made the task hit), so
    # nothing here is still mapped on a carried task — no overmap possible.
    current_families = {_id_family(c) for c in current_ids}
    map_ids = sorted(
        {n for n in changed_tests if _id_family(n) in current_families}
        | {n for t in tasks if t["id"] in hit for n in t["tests"]
           if _id_family(n) in current_families}
    )
    if map_ids and not (reemit or new_files):
        fail(["subtree scope refused: the delta changes mapped/new tests but "
              "re-plans no file — the mappings would have to land on carried "
              "tasks, which a subtree reply cannot express; re-plan in full"])
    carried = [{"id": t["id"], "file": t["file"], "depends_on": t["depends_on"]}
               for t in tasks if t["id"] not in hit]
    # Cut 2: mechanical-construction eligibility. When the delta re-plans
    # exactly ONE existing file with no contract changes across any delta in
    # the range, no judgment survives for the EM to add — the file's carried
    # brief and contracts still describe what it does, and the D-59 edit-mode
    # coder receives its current content anyway. The shell can build the
    # subtree from the prior task + the delta's new node-ids; if the new
    # tests demand behavior the carried brief doesn't cover, mapped tests
    # go red and the escalation ladder summons the EM at its consult rung
    # (D-70) — exactly where its judgment is real. New files stay EM-only
    # (contract selection is a semantic call the shell can't make).
    trivial_construct = (
        len(reemit) == 1
        and not new_files
        and not contract_changed
    )
    print(json.dumps({
        "prior_version": prior.get("version", 1),
        "reemit": reemit,
        "new_files": new_files,
        "map_nodeids": map_ids,
        "carried": carried,
        "em_needed": bool(reemit or new_files),
        "trivial_construct": trivial_construct,
    }, indent=2))


def cmd_construct_one_file(prior_path, scope_path, delta_paths=()):
    """Cut 2 mechanical constructor. Reads the prior plan + subtree scope and
    prints a subtree JSON with exactly one task. Contracts and dependencies
    carry from the prior task, plus any dependency the active deltas state;
    tests update to scope.map_nodeids. The TPM's verbatim briefs in force for
    this file (active_brief_segments) replace the carried brief. Refuses
    non-trivial scopes so the eligibility check lives with the scope logic
    (single source of truth)."""
    scope = load_json(Path(scope_path), "subtree scope")
    if not scope.get("trivial_construct"):
        fail(["scope is not trivial_construct — mechanical construction "
              "refused; the EM subtree emission path applies"])
    if not VERSION.exists():
        fail(["frozen VERSION missing — run scripts/refreeze.sh first"])
    frozen_v = int(VERSION.read_text().strip())
    prior = _load_plan_lenient(prior_path)
    r = scope["reemit"][0]
    prior_task = next((t for t in prior["tasks"] if t["id"] == r["keep_id"]),
                      None)
    if prior_task is None:
        fail([f"scope.reemit references keep_id {r['keep_id']} which is not "
              f"in the prior plan"])
    brief = prior_task["brief"]
    deps = set(prior_task["depends_on"])
    if delta_paths:
        paths = [Path(delta_path) for delta_path in delta_paths]
        # D-276: the briefs in force, as synthesis and the EM see them. The
        # newest alone erased the unbuilt instruction it was added to.
        brief = verbatim_briefs(paths).get(r["file"], (None, brief))[1]
        ids = {t["file"]: t["id"] for t in prior["tasks"]}
        for _, body in active_erd_delta_texts(paths):
            edges = _parse_delta_dag(body, _parse_brief_blocks(body))
            deps |= {ids[f] for f in edges.get(r["file"], []) if f in ids}
    task = {
        "id": r["keep_id"],
        "file": r["file"],
        "depends_on": sorted(deps),
        "brief": brief,
        "contracts": carried_claims(
            prior_task, load_json(CONTRACTS, "frozen contracts"), active_delta_paths()),
        "tests": scope["map_nodeids"],
    }
    print(json.dumps({
        "version": 1,               # --merge-subtree renumbers
        "erd_version": frozen_v,    # --merge-subtree overwrites
        "tasks": [task],
    }))


def cmd_merge_subtree(prior_path, subtree_path, scope_path):
    """Merge the EM's subtree reply over the carried-forward prior plan and
    write tasks/plan.json. '-' as SUBTREE means the delta needed no EM
    tasks (docs-only / test-removal-only re-freeze): carried tasks merge
    mechanically with zero EM involvement.

    Id discipline is REJECTED, never repaired: a task for a re-planned file
    must carry that file's prior id (carried depends_on references stay
    valid by construction), and a new-file task id must collide with
    nothing. Silent renumbering would make depends_on references ambiguous
    — a wrong id is validator feedback for the EM's revision, not something
    to guess around. The merged artifact then faces the FULL validate()
    gate, unchanged."""
    prior = _load_plan_lenient(prior_path)
    scope = load_json(Path(scope_path), "subtree scope")
    if not VERSION.exists():
        fail(["frozen VERSION missing — run scripts/refreeze.sh first"])
    frozen_v = int(VERSION.read_text().strip())
    current_ids = set()
    if NODEIDS.exists():
        current_ids = {
            line.strip() for line in NODEIDS.read_text().splitlines()
            if line.strip()
        }
    keep_id = {r["file"]: r["keep_id"] for r in scope.get("reemit", [])}
    allowed = set(keep_id) | set(scope.get("new_files", []))
    hit_ids = set(keep_id.values())
    carried = [t for t in prior["tasks"] if t["id"] not in hit_ids]
    carried_ids = {t["id"] for t in carried}

    sub_tasks = []
    if subtree_path == "-":
        if allowed:
            fail([f"empty subtree ('-') but the scope requires tasks for: "
                  f"{sorted(allowed)}"])
    else:
        sub = load_json(Path(subtree_path), "subtree reply")
        if not isinstance(sub, dict) or not isinstance(sub.get("tasks"), list):
            fail(["subtree reply: a tasks array is required"])
        sub_tasks = sub["tasks"]
        errs = []
        for i, t in enumerate(sub_tasks):
            if not isinstance(t, dict):
                errs.append(f"subtree reply: tasks[{i}] is not an object")
            elif TASK_REQUIRED - set(t):
                missing = sorted(TASK_REQUIRED - set(t))
                extra = sorted(set(t) - TASK_REQUIRED)
                errs.append(
                    f"subtree reply: tasks[{i}] missing required key(s) {missing}"
                    + (f"; has unexpected {extra} (task keys are exactly "
                       f"{sorted(TASK_REQUIRED)})" if extra else ""))
        if errs:
            fail(errs)
        sub_files = [t["file"] for t in sub_tasks]
        dupes = sorted({f for f in sub_files if sub_files.count(f) > 1})
        if dupes:
            fail([f"subtree reply plans the same file twice: {dupes}"])
        over = sorted(set(sub_files) - allowed)
        if over:
            fail([f"subtree reply plans file(s) outside the delta scope: "
                  f"{over} — emit tasks ONLY for: {sorted(allowed)}"])
        missing = sorted(allowed - set(sub_files))
        if missing:
            fail([f"subtree reply is missing task(s) for: {missing}"])
        errs = []
        used = set(carried_ids)
        for t in sub_tasks:
            if t["file"] in keep_id:
                if t["id"] != keep_id[t["file"]]:
                    errs.append(
                        f"subtree reply: the task for {t['file']} must keep "
                        f"the carried plan's id {keep_id[t['file']]}, got "
                        f"{t['id']} — carried tasks reference that id")
            elif t["id"] in used:
                errs.append(
                    f"subtree reply: new-file task id {t['id']} collides "
                    f"with a carried task id — use a fresh T-id")
            used.add(t["id"])
        if errs:
            fail(errs)

    all_ids = carried_ids | {t["id"] for t in sub_tasks}
    current_families = {_id_family(c) for c in current_ids}
    contracts = load_json(CONTRACTS, "frozen contracts")
    for t in carried:
        t["contracts"] = carried_claims(t, contracts, active_delta_paths())
        # Stale mappings cannot survive on carried tasks by construction
        # (a removed id was mapped -> its task was hit -> re-emitted), but
        # the delta files are computed by refreeze.sh — filter defensively
        # rather than trust a second tool's invariant.
        t["tests"] = [n for n in t["tests"]
                      if _id_family(n) in current_families]
        t["depends_on"] = [d for d in t["depends_on"] if d in all_ids]
    merged = {
        "version": int(prior.get("version", 1)) + 1,
        "erd_version": frozen_v,
        "tasks": carried + sub_tasks,
    }
    PLAN.parent.mkdir(parents=True, exist_ok=True)
    PLAN.write_text(json.dumps(merged, indent=2) + "\n")
    print(f"merged: {len(carried)} carried + {len(sub_tasks)} subtree "
          f"task(s) -> {PLAN} (erd_version {frozen_v}, "
          f"version {merged['version']})")


def finished_brief_error(name, file, brief):
    """D-319: why this brief may not go to the coder, "" when it may. The one
    question for a frozen brief, a plan the EM wrote and a revised brief."""
    from finished_code import brief_error
    from role_exceptions import approved_files

    path = Path(file) if isinstance(file, str) else None
    known = path.read_text(errors="replace") if path and path.is_file() else ""
    return brief_error(name, brief, known, file in approved_files(Path("."), "supplied-code"))


def cmd_check_finished_code(incoming, contracts_path=None):
    """Refreeze gate (D-319): no staged document hands the coder finished code."""
    from finished_code import contract_errors, document_errors

    staged = Path(incoming)
    contracts = {}
    if contracts_path is not None:
        contracts = load_json(Path(contracts_path), "contracts")
    elif (staged / "contracts.json").is_file():
        contracts = load_json(staged / "contracts.json", "staged contracts")
    standing = "\n".join(path.read_text(errors="replace") for name in ("PRD.md", "ERD.md", "contracts.json")
                         if (path := APPROVED / name).is_file())
    code = "\n".join(path.read_text(errors="replace") for tree in build_dir().split()
                     for path in sorted(Path(tree).rglob("*"))
                     if path.is_file() and path.suffix in {".py", ".js", ".mjs", ".html", ".css", ".sql", ".swift"})
    known, errors, fingerprint_errors = standing + "\n" + code, [], []
    for name in ("PRD.md", "ERD.md", "ERD-DELTA.md"):
        if not (staged / name).is_file():
            continue
        text = (staged / name).read_text()
        if name == "ERD-DELTA.md" and "SWBP-HIERARCHY-V1 " in text:
            import hierarchy
            try:
                labels = _parse_brief_blocks(text)
                if contracts_path is not None:
                    frozen = hierarchy.load_frozen_contracts(contracts_path)
                else:
                    frozen = hierarchy.load_frozen_contracts(staged_dir=staged)
                packets = list(hierarchy.inventories(text, frozen=frozen))
                if not packets:
                    raise ValueError("missing hierarchical inventory")
                for packet in packets:
                    hierarchy.validate(packet)
                    if labels.get(packet["file"], ("", ""))[1] != hierarchy.label(packet):
                        fingerprint_errors.append(
                            f"{packet['file']}: hierarchical brief fingerprint does not match inventory/contracts "
                            "— regenerate with hierarchy.py render --contracts <path>"
                        )
                        continue
                    packet_known = (
                        Path(packet["file"]).read_text(errors="replace")
                        if Path(packet["file"]).is_file()
                        else ""
                    )
                    try:
                        hierarchy.check_authorship(packet, known=packet_known)
                    except ValueError as exc:
                        errors.append(f"hierarchical handoff: {exc}")
            except (ValueError, TypeError, KeyError) as exc:
                errors.append(f"hierarchical handoff: {exc}")
        for file, (task_id, brief) in sorted(_parse_brief_blocks(text).items()):
            errors.append(finished_brief_error(f"{name}, brief {task_id} for {file}", file, brief))
            text = text.replace(brief, "", 1)
        errors += document_errors(name, text, known)
    errors = [e for e in [*errors, *contract_errors(contracts, known)] if e]
    for error in fingerprint_errors:
        print(f"HIERARCHICAL FINGERPRINT MISMATCH: {error}", file=sys.stderr)
    for error in errors:
        print(f"FINISHED CODE: {error}", file=sys.stderr)
    if fingerprint_errors or errors:
        sys.exit(1)


def _brief_task_errors(d):
    """D-234: `brief_task` names the task whose brief a brief_wrong verdict
    revises when the failure surfaced on a later task (everything v24/v27:
    T12's browser tests failed because of T11's app.js). It must be the
    consulted task or one it depends on, transitively; a DRIFT consult
    (all tasks passed, the verdict run failed) may name any task."""
    target = d.get("brief_task")
    if target is None:
        return []
    if not isinstance(target, str) or not target.strip():
        return ["diagnosis.brief_task must be a non-empty task id"]
    if d.get("verdict") != "brief_wrong":
        return ["diagnosis.brief_task is only valid with verdict brief_wrong"]
    try:
        tasks = json.loads(PLAN.read_text()).get("tasks", [])
    except (OSError, json.JSONDecodeError):
        return [f"diagnosis.brief_task {target}: cannot read {PLAN}"]
    deps = {t.get("id"): set(t.get("depends_on", [])) for t in tasks
            if isinstance(t, dict)}
    if target not in deps:
        return [f"diagnosis.brief_task {target} is not a task in the plan"]
    consulted = d.get("task_id")
    if consulted in ("DRIFT", target):
        return []
    seen, stack = set(), list(deps.get(consulted, ()))
    while stack:
        t = stack.pop()
        if t not in seen:
            seen.add(t)
            stack.extend(deps.get(t, ()))
    if target not in seen:
        return [f"diagnosis.brief_task {target} is not a task {consulted} "
                f"depends on — only an earlier task in its dependency chain "
                f"can cause its failure"]
    return []


def _code_quote_errors(d, code):
    """D-332: blame needs a line of the code that failed. Testchat v165: seven
    diagnoses in a row blamed the brief, each with a guess at what the coder
    "likely" wrote; the code said otherwise."""
    if d.get("verdict") not in ("brief_wrong", "coder_error") or d.get("brief_task") not in (None, d.get("task_id")):
        return []

    def plain(text):   # without the marks and numbers coder-work puts in front
        lines = (re.sub(r"^\s*(?:[+-]\s*)?(?:\d+\s*)?\|", "", line) for line in text.splitlines())
        return [line for raw in lines if (line := " ".join(raw.split()))]

    known = "\n".join(plain(Path(code).read_text(errors="replace")))
    quoted = plain(str(d.get("code_quote") or ""))
    if sum(map(len, quoted)) < 8:
        return [f"verdict {d['verdict']} needs code_quote: the line that causes the failure, copied "
                "from coder-work. If no line shows the cause, the verdict is insufficient_evidence"]
    return [f"diagnosis.code_quote is not in coder-work: {line[:120]!r}. Copy the line exactly as coder-work shows it; "
            "if no line shows the cause, the verdict is insufficient_evidence"
            for line in quoted if line not in known]


def cmd_diagnosis(path, code=None):
    d = load_json(Path(path), "diagnosis")
    errs = []
    if not isinstance(d, dict):
        fail(["diagnosis must be a JSON object"])
    unknown = set(d) - {"task_id", "verdict", "reason", "revised_brief", "brief_task", "code_quote"}
    if unknown:
        errs.append(f"diagnosis unknown keys: {sorted(unknown)}")
    for key in ("task_id", "verdict", "reason"):
        if not isinstance(d.get(key), str) or not d.get(key, "").strip():
            errs.append(f"diagnosis.{key} must be a non-empty string")
    if d.get("verdict") not in VERDICTS:
        errs.append(f"diagnosis.verdict must be one of {sorted(VERDICTS)}")
    if d.get("verdict") == "brief_wrong" and not str(d.get("revised_brief", "")).strip():
        errs.append("verdict brief_wrong requires a non-empty revised_brief")
    errs.extend(_brief_task_errors(d))
    if code:
        errs.extend(_code_quote_errors(d, code))
    rb = d.get("revised_brief", "")
    if isinstance(rb, str) and len(rb) > MAX_BRIEF_CHARS:
        errs.append(
            f"diagnosis.revised_brief is {len(rb)} chars (max {MAX_BRIEF_CHARS}) "
            f"— Rule 8 applies to revised briefs too; a revised brief must not "
            f"reintroduce the overload the plan gate rejects"
        )
    if isinstance(rb, str) and rb.strip() and not errs:
        try:
            tasks = json.loads(PLAN.read_text()).get("tasks", [])
        except (OSError, json.JSONDecodeError):
            tasks = []
        target = d.get("brief_task") or d["task_id"]
        file = next((t.get("file") for t in tasks if isinstance(t, dict) and t.get("id") == target), None)
        errs += [e for e in [finished_brief_error("diagnosis.revised_brief", file, rb)] if e]
    if errs:
        fail(errs)
    print(d["verdict"])


# ---------------------------------------------------------------------------
# Closure auto-repair (D-64 browser / import / route). Best-effort PRE-PASS,
# run by orchestrate.sh BEFORE the validate() gate. Only ADDS depends_on edges
# (monotone: tests schedule later, never earlier) and only when the addition
# keeps the DAG acyclic; a would-be cycle is reverted and left for validate()
# to reject — identical to no repair. validate() runs UNCHANGED after this and
# is the authority: a bug here can never make a bad plan pass, only fail to
# repair. Detection mirrors validate()'s route/import/browser closure checks.
# ---------------------------------------------------------------------------
def _closure_needs(tasks, contracts):
    """[(task_id, frozenset(owner_ids the task's closure must gain))] for every
    edge validate() would reject the plan for lacking: a mapped test's route or
    import, a file the brief names, or one final task for browser tests (D-64)."""
    deps_of = {t["id"]: set(t.get("depends_on", [])) for t in tasks}

    def ancestors(tid):
        out, stack = set(), list(deps_of.get(tid, ()))
        while stack:
            d = stack.pop()
            if d in out:
                continue
            out.add(d)
            stack.extend(deps_of.get(d, ()))
        return out

    all_ids = {t["id"] for t in tasks}
    cache = {}

    def tree(path):
        if path not in cache:
            try:
                cache[path] = ast.parse(Path(path).read_text(), filename=path)
            except (OSError, SyntaxError):
                cache[path] = None
        return cache[path]

    route_by_key = {}
    for r in contracts.get("routes", []):
        if isinstance(r, dict) and {"id", "method", "path"} <= set(r):
            route_by_key[(r["method"].upper(), r["path"])] = r["id"]

    def match_route(method, path):
        rid = route_by_key.get((method, path))
        if rid:
            return rid
        p = path.strip("/").split("/")
        for (m, tmpl), rid in route_by_key.items():
            if m != method:
                continue
            ts = tmpl.strip("/").split("/")
            if len(ts) == len(p) and all(
                a == b or (a[:1] == "{" and a[-1:] == "}")
                for a, b in zip(ts, p)
            ):
                return rid
        return None

    claimers = {}
    for t in tasks:
        for cid in t.get("contracts", []):
            claimers.setdefault(cid, set()).add(t["id"])

    def test_routes(nodeid):
        p = nodeid.split("::")[0]
        func = nodeid.split("::")[-1].split("[")[0]
        tr = tree(p)
        if tr is None:
            return set()
        fn = next((n for n in ast.walk(tr)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and n.name == func), None)
        if fn is None:
            return set()
        hit = set()
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in HTTP_METHODS
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                rid = match_route(node.func.attr.upper(), node.args[0].value)
                if rid:
                    hit.add(rid)
        return hit

    module_owner = {}
    for t in tasks:
        if t["file"].endswith(".py") and not Path(t["file"]).exists():
            module_owner[t["file"][:-3].replace("/", ".")] = t["id"]

    def file_imports(tf):
        tr = tree(tf)
        if tr is None:
            return set()
        found = set()
        for node in tr.body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name in module_owner:
                        found.add(a.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in module_owner:
                    found.add(node.module)
                for a in node.names:
                    cand = f"{node.module}.{a.name}"
                    if cand in module_owner:
                        found.add(cand)
        return found

    def is_browser(tf):
        tr = tree(tf)
        if tr is None:
            return False
        for node in ast.walk(tr):
            if isinstance(node, ast.Import) and any(
                    a.name.split(".")[0] == "playwright" for a in node.names):
                return True
            if (isinstance(node, ast.ImportFrom) and node.module
                    and node.module.split(".")[0] == "playwright"):
                return True
        return False

    needs = []
    browser = False
    for t in tasks:
        closure = {t["id"]} | ancestors(t["id"])
        test_files = {n.split("::")[0] for n in t.get("tests", [])}
        for nodeid in t.get("tests", []):
            for rid in test_routes(nodeid):
                owners = claimers.get(rid, set())
                if owners and not (owners & closure):
                    needs.append((t["id"], frozenset(owners)))
        for tf in test_files:
            for mod in file_imports(tf):
                owner = module_owner[mod]
                if owner not in closure:
                    needs.append((t["id"], frozenset({owner})))
        browser = browser or any(is_browser(tf) for tf in test_files)
        for other in tasks:
            if (other["id"] not in closure and isinstance(t.get("brief"), str)
                    and other["file"] in t["brief"]):
                needs.append((t["id"], frozenset({other["id"]})))
    # D-64 needs one final task: validate() moves unpinned browser tests to it.
    # Only when the DAG has several ends does an order have to be added, and
    # then the task that already runs last waits for the other ends. Making the
    # tested task wait instead scheduled sync-keystore.js after the service
    # worker that precaches it (Everything M2.2, D-274). Settle the edges above
    # first: they can remove an end or change which task is last.
    order = toposort(tasks)
    if browser and not needs and order:
        ends = all_ids - {d for deps in deps_of.values() for d in deps}
        if len(ends) > 1:
            needs.append((order[-1], frozenset(ends - {order[-1]})))
    return needs


def _repair_apply(tasks, needs_fn):
    """Add depends_on edges to satisfy needs_fn(tasks), skipping any addition
    that would create a cycle (toposort None). Fixpoint, bounded by task count.
    Returns [(task_id, [added_ids])]. Pure w.r.t. detection — unit-tested with a
    synthetic needs_fn."""
    by_id = {t["id"]: t for t in tasks}
    repairs = []
    for _ in range(len(tasks) + 1):
        progressed = False
        for tid, owners in needs_fn(tasks):
            task = by_id.get(tid)
            if task is None:
                continue
            add = {o for o in owners if o != tid and o in by_id} \
                - set(task["depends_on"])
            if not add:
                continue
            saved = list(task["depends_on"])
            task["depends_on"] = sorted(set(task["depends_on"]) | add)
            if toposort(tasks) is None:
                task["depends_on"] = saved          # would cycle — leave for validate()
            else:
                repairs.append((tid, sorted(add)))
                progressed = True
        if not progressed:
            break
    return repairs


def cmd_repair_closures(plan_path=None):
    """Best-effort closure auto-repair. Adds the depends_on edges the
    route/import/brief/browser checks would otherwise reject on (when
    acyclic), writes the repaired plan, and prints each edge added. Exit 0
    always — validate() is the authority and runs after."""
    p = Path(plan_path) if plan_path else PLAN
    try:
        plan = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not all(
            isinstance(t, dict) and "id" in t and "file" in t
            and isinstance(t.get("depends_on"), list) for t in tasks):
        return
    contracts = load_json(CONTRACTS, "frozen contracts")
    repairs = _repair_apply(tasks, lambda ts: _closure_needs(ts, contracts))
    if repairs:
        p.write_text(json.dumps(plan, indent=2) + "\n")
        for tid, add in repairs:
            print(f"closure-repair: {tid} depends_on += {add}")


def verbatim_briefs(paths, deltas=None):
    """{file: (task_id, brief)}: every active verbatim brief as the coder must
    receive it, earlier additions included (active_brief_segments, D-230)."""
    deltas = deltas or [load_json(path, f"delta {path}") for path in paths]
    by_version = {version: delta for path, delta in zip(paths, deltas)
                  if (version := _delta_version(path)) is not None}
    return {
        file_path: (segs[0][1], "\n\n".join(b.strip() for _, _, b in segs))
        for file_path, segs in active_brief_segments(
            active_erd_delta_texts(paths), by_version).items()
    }


def cmd_repair_briefs(plan_path=None):
    """Put the TPM's verbatim brief back wherever a plan for this spec reworded
    it (D-275). A file without one keeps the EM's brief. Exit 0 always —
    validate() is the authority and runs after."""
    p = Path(plan_path) if plan_path else PLAN
    try:
        plan = json.loads(p.read_text())
        frozen_v = int(VERSION.read_text().strip())
    except (OSError, ValueError):
        return
    if not isinstance(plan, dict) or plan.get("erd_version") != frozen_v:
        return
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not all(isinstance(t, dict) for t in tasks):
        return
    briefs = verbatim_briefs(active_delta_paths())
    restored = [t for t in tasks if isinstance(t.get("file"), str)
                and t["file"] in briefs and t.get("brief") != briefs[t["file"]][1]]
    for t in restored:
        t["brief"] = briefs[t["file"]][1]
    if restored:
        p.write_text(json.dumps(plan, indent=2) + "\n")
        print("brief-repair: approved wording restored for "
              + ", ".join(sorted(t["file"] for t in restored)))


def cmd_repair_contracts(plan_path=None):
    """Best-effort contract-id repair. Drops any task contracts entry that is
    not a registered id in contracts.json (monotone: removal only), writes
    the repaired plan, and prints each id dropped. Exit 0 always — validate()
    is the authority and runs after."""
    p = Path(plan_path) if plan_path else PLAN
    try:
        plan = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not all(
            isinstance(t, dict) and "id" in t
            and isinstance(t.get("contracts"), list) for t in tasks):
        return
    contracts = load_json(CONTRACTS, "frozen contracts")
    known = contract_ids(contracts)
    drops = []
    for t in tasks:
        keep = [c for c in t["contracts"] if c in known]
        if len(keep) != len(t["contracts"]):
            drops.append((t["id"], sorted(set(t["contracts"]) - known)))
            t["contracts"] = keep
    if drops:
        p.write_text(json.dumps(plan, indent=2) + "\n")
        for tid, dropped in drops:
            print(f"contract-repair: {tid} dropped {dropped}")


def accept_plan():
    """Judge the plan that will be built: the one with the gate's own test
    placement applied (D-288). Placement can leave a task with no check, so a
    plan judged before it passed, was committed as validated, and was refused by
    every later reader. Returns the placement notes. A refused plan is left as
    the EM wrote it."""
    original = PLAN.read_text() if PLAN.exists() else ""
    placed = []
    plan, _ = validate()
    try:
        while AUTO_PLACED:
            if len(placed) > len(plan["tasks"]) * 10:
                fail(["the gate's test placement does not settle"])
            placed += AUTO_PLACED
            PLAN.write_text(json.dumps(plan, indent=2) + "\n")
            plan, _ = validate()
    except SystemExit:
        PLAN.write_text(original)
        print("PLAN GATE FAIL: the errors above are about the plan after the gate "
              f"placed its tests: {'; '.join(placed)}", file=sys.stderr)
        raise
    return placed


VIEW_FIELDS = ("file", "tests", "smoke_check", "brief")


VIEW_NAME = "schedule-view"
VIEW_MARKER = ".swbp-schedule-view"
VIEW_ENTRY = re.compile(r"^T[0-9]+\.(?:" + "|".join(VIEW_FIELDS) + r")$")


def view_problem(view: Path) -> str | None:
    """Why `view` is not a folder this tool may write or clear, or None.

    The scheduling cache is owned, never borrowed: its name is VIEW_NAME (or
    the VIEW_NAME.tmp<pid> sibling write_view builds it in), and an existing
    one is a real folder holding VIEW_MARKER and nothing but the files
    write_view writes. Anything else at that path is someone else's, so the
    tool refuses instead of deleting it."""
    if view.name != VIEW_NAME and not re.fullmatch(re.escape(VIEW_NAME) + r"\.tmp[0-9]+", view.name):
        return f"--details must name a folder called {VIEW_NAME}, not {view.name!r}"
    if not os.path.lexists(view):
        return None
    if view.is_symlink() or not view.is_dir():
        return f"{view} exists and is not a schedule view folder"
    marker = view / VIEW_MARKER
    if marker.is_symlink() or not marker.is_file():
        return f"{view} has no {VIEW_MARKER} marker, so this tool did not write it"
    for entry in view.iterdir():
        name = entry.name
        if entry.is_symlink() or not entry.is_file() or not (
                name in (VIEW_MARKER, "plan.json") or VIEW_ENTRY.match(name)):
            return f"{view} holds {name!r}, which a schedule view never holds"
    return None


def clear_view(view: Path) -> None:
    """Remove a schedule view so that nothing of an earlier pass can be read.

    Only a folder that view_problem() accepts is cleared, one known file at a
    time and then the empty folder: never a recursive delete, and never a path
    the caller merely named (a refusal fails the call and deletes nothing)."""
    problem = view_problem(view)
    if problem:
        fail([f"refusing to clear the schedule view: {problem}"])
    if not os.path.lexists(view):
        return
    for entry in view.iterdir():
        entry.unlink()
    view.rmdir()


def write_view(view: Path, plan: dict, plan_bytes: bytes) -> None:
    """C9: `--task ID --field F` output for the scheduling pass, in files.

    `<id>.<field>` holds exactly the bytes `--task ID --field F` prints for
    this validation; `plan.json` holds the plan bytes it was validated from.
    The loop reads a value only while tasks/plan.json is byte-identical to
    that copy and asks validate-plan.py otherwise, so a re-plan inside a pass
    is never answered from the old view. The gate holds every id to
    ^T[0-9]+$, so an id is a plain file name. Written to a sibling and
    renamed, so a reader never sees half a view."""
    if (PLAN.read_bytes() if PLAN.is_file() else b"") != plan_bytes:
        return  # the plan moved during validation: no view this pass
    smoke = load_active_contracts().get("smoke_checks", {})
    tmp = view.with_name(f"{view.name}.tmp{os.getpid()}")
    clear_view(tmp)
    tmp.mkdir(parents=True)
    (tmp / VIEW_MARKER).write_bytes(b"")
    (tmp / "plan.json").write_bytes(plan_bytes)
    for task in plan["tasks"]:
        tid = task["id"]
        values = {"file": task["file"], "tests": "\n".join(task["tests"]),
                  "smoke_check": smoke.get(task["file"], ""), "brief": task["brief"]}
        for field in VIEW_FIELDS:
            # print()'s own encoding, so the bytes match a live query's
            (tmp / f"{tid}.{field}").write_bytes(
                (values[field] + "\n").encode(sys.stdout.encoding or "utf-8", sys.stdout.errors or "strict"))
    clear_view(view)
    tmp.rename(view)


def main(argv):
    if argv == ["--check-boundaries"]:
        contracts = load_json(CONTRACTS, "contracts")
        errors = _boundary_errors(contracts, NODEIDS.read_text().splitlines())
        if errors:
            fail(errors)
        return
    if argv[:1] == ["--preview-boundaries"] and len(argv) == 3:
        preview_boundaries(argv[1], argv[2])
        return
    if argv[:1] == ["--preview-collected-pins"]:
        version = int(argv[1])
        delta = load_json(APPROVED / f"DELTA-v{version}.json", "frozen delta")
        contracts = load_json(CONTRACTS, "contracts")
        snapshot = APPROVED / f"ERD-DELTA-v{version}.md"
        preview_ownership(delta, contracts, set(NODEIDS.read_text().splitlines()),
                          version - 1, snapshot.read_text() if snapshot.exists() else "", True)
        warn_uncheckable_files(contracts, version)
        return
    if argv[:1] == ["--preview-synthesis-pins"]:
        preview_synthesis_pins(*argv[1:])
        return
    if argv == ["--active-contracts"]:
        print(json.dumps(load_active_contracts(), indent=2))
        return
    if not argv:
        placed = accept_plan()
        print("plan ok")
        if AUTO_REGRESSION:
            print(
                f"validate-plan: {len(AUTO_REGRESSION)} carried-forward "
                f"node-id(s) auto-assigned to regression (final full-suite "
                f"acceptance, D-57)", file=sys.stderr,
            )
        if placed:
            print(
                "validate-plan: gate-owned placement (test_mapping/D-64/"
                f"D-131) — node-ids moved to their acceptance task: "
                f"{'; '.join(placed)}",
                file=sys.stderr,
            )
        return
    if argv[0] == "--topo":
        _, order = validate()
        print("\n".join(order))
        return
    if argv == ["--validated"]:
        # The plan as every --task query sees it: gate-owned placement and
        # repairs applied in memory. completion-ledger.py fingerprints this
        # view, the one the task loop wrote each .fp from (everything v24:
        # placement moved 7 pinned tests onto T6 in memory only, the ledger
        # fingerprinted the on-disk T6, and record died "stale").
        plan, _ = validate()
        print(json.dumps(plan, indent=2))
        return
    if argv[:1] == ["--schedule"] and (len(argv) == 1 or (len(argv) == 3 and argv[1] == "--details")):
        # C7: the task loop's scheduling pass read --topo, then one --task
        # call per done task (fingerprint) and per candidate (depends_on),
        # each re-running this same validate() on unchanged inputs. One call
        # answers them all from one validation; the values are exactly what
        # --task ID --field fingerprint|depends_on print for that plan.
        # C9: --details DIR also writes, from the same validation, the bytes
        # `--task ID --field file|tests|smoke_check|brief` print, one file per
        # task and field, plus the plan they were read from (see write_view).
        view = Path(argv[2]) if len(argv) == 3 else None
        if view is not None:
            clear_view(view)  # a plan that fails the gate leaves no view behind
        before = PLAN.read_bytes() if PLAN.is_file() else b""
        plan, order = validate()
        by_id = {t["id"]: t for t in plan["tasks"]}
        for tid in order:
            task = by_id[tid]
            print(f"{tid}\t{fingerprint(task)}\t{' '.join(task['depends_on'])}")
        if view is not None:
            write_view(view, plan, before)
        return
    if argv[0] == "--task" and len(argv) == 4 and argv[2] == "--field":
        plan, _ = validate()
        tid, field = argv[1], argv[3]
        task = next((t for t in plan["tasks"] if t["id"] == tid), None)
        if task is None:
            fail([f"no such task: {tid}"])
        if field == "fingerprint":
            print(fingerprint(task))
        elif field in ("tests", "contracts", "depends_on"):
            print("\n".join(task[field]))
        elif field in ("file", "brief"):
            print(task[field])
        elif field == "smoke_check":
            print(load_active_contracts().get("smoke_checks", {}).get(task["file"], ""))
        else:
            fail([f"unknown field: {field}"])
        return
    if argv[0] == "--affected" and len(argv) >= 2:
        cmd_affected(argv[1:])
        return
    if argv[0] == "--direct-hits" and len(argv) >= 2:
        cmd_affected(argv[1:], transitive=False)
        return
    if argv[0] == "--revised-instructions" and len(argv) >= 2:
        print("\n".join(sorted(revised_instruction_files([Path(p) for p in argv[1:]]))), end="")
        return
    if argv == ["--verdict-only-ids"]:
        return cmd_verdict_only_ids()
    if argv[0] == "--dependent-ids" and len(argv) == 1:
        raise SystemExit(cmd_dependent_ids())
    if argv[0] == "--milestone-scope" and len(argv) >= 2:
        cmd_milestone_scope(argv[1:])
        return
    if argv[0] == "--active-erd-context" and len(argv) >= 2:
        cmd_active_erd_context(argv[1:])
        return
    if argv[0] == "--active-inventory" and len(argv) >= 2:
        cmd_active_inventory(argv[1:])
        return
    if argv[:2] == ["--synthesize-plan", "--repair"] and len(argv) >= 5:
        cmd_synthesize_plan(argv[4:], repair_inputs=argv[2:4])
        return
    if argv[0] == "--synthesize-plan" and len(argv) >= 2:
        cmd_synthesize_plan(argv[1:])
        return
    if argv[0] == "--subtree-scope" and len(argv) >= 3:
        cmd_subtree_scope(argv[1], argv[2:])
        return
    if argv[0] == "--merge-subtree" and len(argv) == 4:
        cmd_merge_subtree(argv[1], argv[2], argv[3])
        return
    if argv[0] == "--construct-one-file" and len(argv) >= 3:
        cmd_construct_one_file(argv[1], argv[2], argv[3:])
        return
    if argv[0] == "--repair-closures" and len(argv) <= 2:
        cmd_repair_closures(argv[1] if len(argv) == 2 else None)
        return
    if argv[0] == "--repair-briefs" and len(argv) <= 2:
        cmd_repair_briefs(argv[1] if len(argv) == 2 else None)
        return
    if argv == ["--test-owners"]:
        cmd_test_owners()
        return
    if argv[0] == "--repair-contracts" and len(argv) <= 2:
        cmd_repair_contracts(argv[1] if len(argv) == 2 else None)
        return
    if argv[0] == "--diagnosis" and len(argv) in (2, 3):
        cmd_diagnosis(*argv[1:])
        return
    if argv[0] == "--check-brief-lengths" and len(argv) == 2:
        cmd_check_brief_lengths(argv[1])
        return
    if argv[0] == "--check-finished-code" and len(argv) >= 2:
        rest = argv[1:]
        contracts_path = None
        positional = []
        i = 0
        while i < len(rest):
            if rest[i] == "--contracts" and i + 1 < len(rest):
                contracts_path = rest[i + 1]
                i += 2
            elif rest[i].startswith("--contracts="):
                contracts_path = rest[i].split("=", 1)[1]
                i += 1
            else:
                positional.append(rest[i])
                i += 1
        if len(positional) == 1:
            cmd_check_finished_code(positional[0], contracts_path=contracts_path)
            return
    if argv[0] == "--check-instructions" and len(argv) == 4:
        cmd_check_instructions(*argv[1:])
        return
    if argv[0] == "--spec-preflight" and len(argv) == 3:
        spec_preflight(argv[1], argv[2])
        return
    fail([f"usage error: {' '.join(argv)} (see module docstring)"])


if __name__ == "__main__":
    main(sys.argv[1:])
