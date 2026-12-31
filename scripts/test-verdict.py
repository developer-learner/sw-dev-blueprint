#!/usr/bin/env python3
"""Host-side pytest evidence validation. Never writes diagnostics into .cache.

prepare: refuse a symlinked cache and unlink the previous report safely.
<runner-status> [selector...]: compare the untrusted report with host-observed
status and frozen node IDs. Stdout is failure IDs then bounded detail; exit
0 = pass, 1 = failed acceptance, 3 = unavailable/inconsistent evidence.
passed <node id...>: count, from the last green report, the given frozen ids that
ran and passed; exit 3 unless every one did (D-325).
interrupted: say which test a run without a report was on (D-278).
copy <dest>: copy the report to a host-owned destination without following
symlinks (the escalation bundle ships externally — a planted link would read
a read-only mount and exfiltrate its target).
This is consistency checking, not attestation of hostile in-process pytest.
"""

import ast
import json
import os
import re
import secrets
import stat
import sys
from collections import Counter
from pathlib import Path

MAX_REPORT_BYTES = 64 * 1024 * 1024
RUNNING, TRACE = "running-test.json", "hung-trace.txt"   # D-278, swbp_hung_test
OUTCOMES = ("passed", "failed", "error", "skipped", "xfailed", "xpassed")


def cache_fd() -> int:
    return os.open(".cache", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def prepare(filename: str = "test-report.json") -> None:
    try:
        os.mkdir(".cache")
    except FileExistsError:
        pass
    fd = cache_fd()
    try:
        for name in (filename, RUNNING, TRACE):
            try:
                os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass
    finally:
        os.close(fd)


def read_cache(filename: str) -> bytes:
    directory = cache_fd()
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("report must be a regular file with exactly one link")
            data = stream.read(MAX_REPORT_BYTES + 1)
            if len(data) > MAX_REPORT_BYTES:
                raise ValueError("report exceeds 64 MiB")
            return data
    finally:
        os.close(directory)


def read_report(filename: str = "test-report.json") -> dict:
    result = json.loads(read_cache(filename))
    if not isinstance(result, dict):
        raise ValueError("report is not an object")
    return result


def copy_report(dest: Path) -> None:
    data = read_cache("test-report.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(tmp, dest)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def family(node_id: str) -> str:
    """Module + bare test name, any parametrization suffix stripped (mirrors
    validate-plan.py _id_family)."""
    module, sep, name = node_id.rpartition("::")
    return (module + "::" + name.split("[", 1)[0]) if sep else node_id


def coverage_gaps(ids: set[str], expected: set[str]) -> tuple[list[str], list[str]]:
    """(missing, unexpected) between reported and frozen node-ids (D-189 as
    amended by D-223). A frozen id with a parametrization suffix must be
    reported exactly. A BARE frozen id is covered by itself or by any reported
    instance of it (`name[p0]`): test-nodeids falls back to the static AST
    shape when the sandbox collection falls short, and pytest reports every
    parametrized instance (D-116/D-124). A reported id is expected when it is
    frozen exactly or is an instance of a bare frozen id. Nothing else is
    relaxed: a frozen instance that did not run is still missing."""
    bare = {e for e in expected if family(e) == e}
    instance_of = {i: family(i) for i in ids if family(i) != i}
    covered_bare = set(instance_of.values())
    missing = sorted(e for e in expected
                     if e not in ids and not (e in bare and e in covered_bare))
    unexpected = sorted(i for i in ids
                        if i not in expected and instance_of.get(i) not in bare)
    return missing, unexpected


def expected_ids(selectors: list[str]) -> set[str]:
    frozen = {n.strip() for n in Path("scripts/.approved/test-nodeids").read_text().splitlines()
              if n.strip()}
    if not frozen:
        raise ValueError("frozen test-nodeids is empty")
    if not selectors or selectors == ["tests/"]:
        return frozen
    selected = set()
    for selector in selectors:
        matches = {n for n in frozen if n == selector or n.startswith(selector + "[")
                   or n.startswith(selector.rstrip("/") + "/")
                   or n.startswith(selector + "::")}
        if not matches:
            raise ValueError(f"selector has no frozen node IDs: {selector}")
        selected.update(matches)
    return selected


def build_dirs() -> tuple[str, ...]:
    """The build lane from .gate-paths build= (D-213), default src/."""
    try:
        for line in Path(".gate-paths").read_text().splitlines():
            if line.startswith("build="):
                dirs = tuple(d.rstrip("/") + "/" for d in line[6:].split())
                if dirs:
                    return dirs
    except OSError:
        pass
    return ("src/",)


def source_frames(phases: list[dict], limit: int = 3) -> str:
    """D-210: where in the IMPLEMENTATION a failure happened — the traceback
    frames under the build lane, innermost last — so a retry brief can point
    the coder at its own lines without showing it the frozen test's code.
    A pytest rootdir below the repo (rich: tests/pytest.ini) reports
    `../rich/x.py`; leading `../` is dropped before matching."""
    lanes = build_dirs()
    frames: list[str] = []
    for p in phases:
        tb = p.get("traceback")
        if not isinstance(tb, list):
            continue
        for entry in tb:
            if not isinstance(entry, dict):
                continue
            path, line = entry.get("path"), entry.get("lineno")
            while isinstance(path, str) and path.startswith("../"):
                path = path[3:]
            if isinstance(path, str) and path.startswith(lanes) and isinstance(line, int):
                frame = f"{path}:{line}"
                if frame not in frames:
                    frames.append(frame)
    return ", ".join(frames[-limit:])


def written_texts() -> dict[str, list[tuple[str, bool]]]:
    """{file:line: [(text, whole)]} for every text in the build lane; `whole`
    is False for a part of an f-string or a template with values in it."""
    found: dict[str, list[tuple[str, bool]]] = {}
    for lane in build_dirs():
        for path in sorted(p for p in Path(lane).rglob("*") if p.suffix in (".py", ".js", ".mjs")):
            try:
                source = path.read_text()
                tree = ast.parse(source) if path.suffix == ".py" else None
            except (OSError, SyntaxError, ValueError):
                continue
            if tree is None:
                for m in re.finditer(r""""((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)'|`([^`]*)`""", source):
                    text = next(g for g in m.groups() if g is not None)
                    line = source.count("\n", 0, m.start()) + 1
                    found.setdefault(f"{path}:{line}", []).append((text, "${" not in text))
                continue
            parts = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and isinstance(n.value, str):
                    found.setdefault(f"{path}:{n.lineno}", []).append((n.value, id(n) not in parts))
    return found


def shared(a: list[str], b: list[str]) -> int:
    """How many words two lists have in common at the start."""
    return next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))


def fixed_text(message: object) -> str:
    """D-313: where a wrong text is written out, when that place cannot give the
    right one. `Vortex Is Alive` for `Gone Is Alive` came from an accepted file
    that ignored the name it was given; the failure was charged to its caller.

    Said only when it is certain: the wrong text stands in the source as a
    whole, it differs from the right one in one place, and no text in the
    source holds the words around that place next to a value."""
    message = str(message)
    pairs = [(m[2], m[1]) for m in re.finditer(
        r"^\s*(?:E\s+)?- (.+)\n(?:\s*(?:E\s+)?\?.*\n)?\s*(?:E\s+)?\+ (.+)$", message, re.M)]
    pairs += re.findall(r"At index \d+ diff: '([^'\n]+)' != '([^'\n]+)'", message)
    pairs += [(m[2], m[1]) for m in re.finditer(
        r"expected to (?:have|contain) text '([^'\n]+)'\s*Actual value: ([^\n]+)", message)]
    texts = None
    for wrong, right in pairs:
        a, b = wrong.split(), right.split()
        head = shared(a, b)
        tail = shared(a[head:][::-1], b[head:][::-1])
        if head + tail < 2 or min(len(a), len(b)) <= head + tail:
            continue
        around = [" ".join(w) for w in (a[:head], a[len(a) - tail:]) if w]
        texts = written_texts() if texts is None else texts
        places = [at for at, held in texts.items() if any(t == wrong and whole for t, whole in held)]
        if places and not any(t != wrong and any(part in t for part in around)
                              for held in texts.values() for t, _ in held):
            return (f"the wrong text '{wrong}' is written out in {', '.join(places[:3])}, where no "
                    "value given to it can change it, so the fault is there and not in its callers")
    return ""


def clip(value: object, limit: int = 240) -> str:
    """Bound a failure message, keeping its START and end and eliding the
    middle (D-221). Pytest puts the failed assertion and any custom message
    first and the long repr of the compared values after; keeping only the
    tail sent a retry the end of a page dump and cut off what was missing."""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return text[:head] + " ... " + text[-(limit - head):]


def evidence_chars() -> int:
    """D-232: the retry evidence budget, total characters for the detail
    line. The old fixed 900 cut a browser failure down to one test's
    timeout; capable seats read more. SWBP_RETRY_EVIDENCE_CHARS overrides."""
    try:
        return max(900, int(os.environ.get("SWBP_RETRY_EVIDENCE_CHARS", "3000")))
    except ValueError:
        return 3000


def page_errors(test: dict, limit: int = 3) -> str:
    """D-232: browser page and console errors the swbp_page_errors plugin
    recorded for this test (user_properties), so a load-time ReferenceError
    reaches the retry instead of the 30 s timeout it caused."""
    found: list[str] = []
    for prop in test.get("user_properties") or []:
        if isinstance(prop, dict) and isinstance(prop.get("swbp_page_errors"), list):
            found += [str(e) for e in prop["swbp_page_errors"]]
    unique = list(dict.fromkeys(found))
    return "; ".join(unique[:limit])


def collection_detail(collector: dict) -> str:
    """D-344: what a failed collector says, led by the test file it could not
    collect. pytest's own `E` lines carry the cause (the ImportError, the
    SyntaxError and its place), so they come first; the long report around them
    (paths, hints, frames inside pytest) is the fallback when there are none."""
    longrepr = str(collector.get("longrepr", ""))
    lines = [line[1:].strip() for line in longrepr.splitlines() if line.startswith("E ")]
    where = collector.get("nodeid")
    return (f"{where}: " if isinstance(where, str) and where else "") + clip(" ".join(lines) or longrepr)


def emit(rc: int, label: str, detail: str = "") -> int:
    print(re.sub(r"[\r\n]", " ", label))
    print(clip(detail, evidence_chars()))
    return rc


def skip_tolerated() -> set[str]:
    """D-215: node-ids whose SKIP is not a failure — only the D-112 dependent
    set of the milestone verdict, which the shell lists in the file named by
    SWBP_SKIP_TOLERATED_FILE. Those tests are pulled in to catch breakage; a
    platform-gated skip (rich: `Windows specific` on Linux) shows none.
    Mapped (spec) tests are never listed: for them a skip is no evidence."""
    path = os.environ.get("SWBP_SKIP_TOLERATED_FILE", "")
    if not path:
        return set()
    try:
        return {line.strip() for line in Path(path).read_text().splitlines() if line.strip()}
    except OSError:
        return set()


def interrupted() -> tuple[str, str]:
    """(test, what happened) for a run that ended without a report (D-278).

    The sandbox writes both files, so they only explain a run that is already
    red. `test` is set only when the time limit stopped a single test; a run
    that was killed for another reason names the last test it started."""
    try:
        running = json.loads(read_cache(RUNNING))
        test, limit = running["test"], running["limit"]
    except (OSError, ValueError, KeyError, TypeError):
        return "", ""
    if not isinstance(test, str) or type(limit) is not int:
        return "", ""
    try:
        trace = read_cache(TRACE).decode(errors="replace")
    except (OSError, ValueError):
        trace = ""
    if not trace.startswith("Timeout ("):
        return "", f"the run ended without a report; last started: {test}"
    lanes = (*build_dirs(), "tests/")
    frames = [f"{path}:{line}" for path, line in
              re.findall(rf'File "(?:/work/|{re.escape(os.getcwd())}/)?([^"]+)", line (\d+)', trace)
              if path.startswith(lanes)]
    at = f" [at {', '.join(dict.fromkeys(frames[:3]))}]" if frames else ""
    reason = f"hung: still running after {limit} s, so the run was stopped{at}"
    return ("" if test.startswith("(") else test), f"{test}: {reason}"


def no_report(expected: set[str]) -> int:
    """In a task's own run a hung frozen test is a failed test, so the coder
    gets it back like any other. In a milestone verdict it stays "no verdict":
    the rest of the suite never ran, so no flake rule may accept it."""
    test, reason = interrupted()
    cap = os.environ.get("SWBP_MAXFAIL", "0") or "0"
    if test and cap != "0" and (test in expected or family(test) in expected):
        return emit(1, f"{test}|MAXFAIL:{cap}", reason)
    return emit(3, "HUNG_TEST" if test else "NO_REPORT", reason)


def stopped_early(tests: list, runner: int) -> int:
    """The --maxfail cap when it stopped this run, else 0 (D-229).

    The shell passes the cap in SWBP_MAXFAIL only for per-task acceptance.
    A run counts as stopped when pytest reported failures (exit 1) and at
    least `cap` records failed or errored."""
    try:
        cap = int(os.environ.get("SWBP_MAXFAIL", "0") or 0)
    except ValueError:
        raise ValueError("SWBP_MAXFAIL must be an integer")
    if cap <= 0 or runner != 1:
        return 0
    bad = sum(1 for t in tests if t.get("outcome") in ("failed", "error"))
    return cap if bad >= cap else 0


def checked_records(r: dict, runner: int):
    tests, summary, collectors = r.get("tests"), r.get("summary"), r.get("collectors", [])
    if (not isinstance(tests, list) or not isinstance(summary, dict)
            or not isinstance(collectors, list)
            or any(not isinstance(c, dict) for c in collectors)):
        raise ValueError("invalid tests, summary or collectors")
    if type(r.get("exitcode")) is not int or r["exitcode"] != runner:
        raise ValueError(f"report exitcode disagrees with runner status {runner}")
    if type(summary.get("total")) is not int or summary["total"] != len(tests):
        raise ValueError("summary.total disagrees with test records")
    ids = []
    for t in tests:
        if (not isinstance(t, dict) or not isinstance(t.get("nodeid"), str)
                or not t["nodeid"] or t.get("outcome") not in OUTCOMES):
            raise ValueError("invalid test record")
        for phase in ("setup", "call", "teardown"):
            if phase in t and not isinstance(t[phase], dict):
                raise ValueError("invalid phase record")
        ids.append(t["nodeid"])
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate test node IDs")
    counts = Counter(t["outcome"] for t in tests)
    for outcome in OUTCOMES:
        count = summary.get(outcome, 0)
        if type(count) is not int or count != counts[outcome]:
            raise ValueError(f"summary.{outcome} disagrees with test records")
    failed_collectors = [c for c in collectors if c.get("outcome") == "failed"]
    return tests, set(ids), failed_collectors


def verdict(r: dict, runner: int, expected: set[str]) -> int:
    tests, ids, failed_collectors = checked_records(r, runner)
    if not tests and not failed_collectors:
        return emit(3, "NO_TESTS")
    missing, unexpected = coverage_gaps(ids, expected)
    stopped = stopped_early(tests, runner)
    if stopped:
        # D-229: pytest --maxfail stopped a RED run; the tests after the cap
        # never ran, so they are missing by construction. Only `missing` is
        # relaxed, and only for a run already red: a green verdict can never
        # reach the cap, so it still needs full frozen coverage (D-189).
        missing = []
    if not failed_collectors and (missing or unexpected):
        raise ValueError(f"frozen test coverage mismatch: missing={missing}, "
                         f"unexpected={unexpected}")
    failed, details = [], []
    tolerated = skip_tolerated()
    for t in tests:
        phases = [t.get(p, {}) for p in ("setup", "call", "teardown")]
        if (t["outcome"] == "skipped" and t["nodeid"] in tolerated
                and not any("wasxfail" in p for p in [t, *phases])
                and all(p.get("outcome") in ("passed", "skipped", None) for p in phases)):
            continue
        ordinary = (t["outcome"] == "passed"
                    and not any("wasxfail" in p for p in [t, *phases])
                    and all(p.get("outcome") == "passed" for p in phases))
        if ordinary:
            continue
        failed.append(t["nodeid"])
        reason, fixed = f"outcome={t['outcome']} (not an ordinary complete pass)", ""
        for p in phases:
            crash = p.get("crash") or {}
            if not isinstance(crash, dict):
                raise ValueError("invalid crash record")
            if crash.get("message") or p.get("longrepr"):
                reason = clip(crash.get("message") or p["longrepr"], 800)   # both values of swbp_compare fit
                fixed = fixed_text(crash.get("message") or p["longrepr"])
                break
        where = source_frames(phases)
        errors = page_errors(t)
        details.append(f"{t['nodeid']}: {reason}" + (f" [at {where}]" if where else "")
                       + (f"; {fixed}" if fixed else "")
                       + (f"; page errors: {clip(errors, 400)}" if errors else ""))
    if stopped:
        # A visible token, so the D-210 progress rule knows this failing set
        # is a prefix of the real one, not all of it.
        failed.append(f"MAXFAIL:{stopped}")
        details.append(f"run stopped after {stopped} failures (--maxfail, "
                       f"D-229); later mapped tests did not run")
    if failed_collectors:
        failed.append("COLLECTION_ERROR (see .cache/test-report.json)")
        details.append("collection: " + collection_detail(failed_collectors[0]))
    # D-344: pytest exits 4 when a test named on its command line cannot be
    # collected, as when its module's import fails. A task's own run names its
    # tests, so its collection error arrives as exit 4, not the 2 of a run over
    # tests/. The failed collector is the evidence either way. Exit 4 with no
    # failed collector (an unknown option, a path that does not exist) is a
    # usage error and stays RUNNER_ERROR, as do 3 and 5 and everything else.
    if runner not in (0, 1, 2) and not (runner == 4 and failed_collectors):
        return emit(3, "RUNNER_ERROR", f"pytest/sandbox exited {runner}")
    if failed:
        return emit(1, "|".join(failed), " || ".join(details[:5]))
    if runner != 0:
        return emit(3, "RUNNER_ERROR", f"pytest/sandbox exited {runner} despite passed records")
    return 0


def passed(wanted: list[str]) -> int:
    """D-325: what a file's acceptance record may claim. Counted from the report
    of the run that just ended, never from how many tests were asked for."""
    tests, ids, failed_collectors = checked_records(read_report(), 0)
    ran = {t["nodeid"] for t in tests if t["outcome"] == "passed"
           and not any("wasxfail" in p for p in [t, *(t.get(k, {}) for k in ("setup", "call", "teardown"))])
           and all(t.get(k, {}).get("outcome") == "passed" for k in ("setup", "call", "teardown"))}
    # A bare id stands for all its instances: one that did not pass breaks it.
    whole = {i for i in ran | {family(i) for i in ran}
             if i in ran or not any(family(other) == i for other in ids - ran)}
    missing = sorted(set(wanted) - whole)
    if failed_collectors or missing or not wanted:
        raise ValueError(f"no passing result for {missing or 'any test'}")
    print(len(set(wanted)))
    return 0


def redcheck(args: list[str]) -> None:
    """D-244: an ordinary failed call is evidence of execution, not causality."""
    report = read_report("redcheck-report.json")
    print("  red-check ran via: sandbox")
    tests = report.get("tests")
    if not isinstance(tests, list) or any(
        not isinstance(t, dict) or not isinstance(t.get("nodeid"), str) for t in tests
    ):
        raise ValueError("invalid red-check test records")
    try:
        if len(args) < 2:
            raise ValueError("missing runner status or expected tests")
        runner = int(args[0])
        tests, ids, collectors = checked_records(report, runner)
        missing, unexpected = coverage_gaps(ids, set(args[1:]))
        if collectors or runner not in (0, 1) or not tests or missing or unexpected:
            raise ValueError(f"runner={runner}, collection errors={len(collectors)}, "
                             f"missing={missing}, unexpected={unexpected}")
        if runner != int(any(t["outcome"] in ("failed", "error") for t in tests)):
            raise ValueError("runner status inconsistent with test outcomes")
    except ValueError as exc:
        print(f"  red-check INCONCLUSIVE: {exc}")
        return

    passed, uncertain = [], []
    for t in tests:
        setup, call, teardown = (t.get(k, {}) for k in ("setup", "call", "teardown"))
        if (t["outcome"] not in ("passed", "failed")
                or call.get("outcome") != t["outcome"]
                or setup.get("outcome") != "passed" or teardown.get("outcome") != "passed"
                or any("wasxfail" in phase for phase in (t, setup, call, teardown))):
            uncertain.append(t["nodeid"])
        elif t["outcome"] == "passed":
            passed.append(t["nodeid"])
    if uncertain:
        print("  red-check INCONCLUSIVE (no ordinary call result):", *sorted(uncertain))
    if passed:
        print("  WARNING (D-75): delta tests ALREADY PASS before implementation:")
        for node in sorted(passed):
            print(f"    {node}")
        print("  Verify that each early pass covers existing behavior.")
    elif not uncertain:
        print("  red-check: all delta tests failed during their calls before implementation")
    if passed and not uncertain:
        # Only an unambiguous owner whose selected tests all passed may
        # qualify for M35. Include the same two pin sources as refreeze.
        from refreeze_delta import _erd_pins
        contracts = json.loads(Path("scripts/.approved/contracts.json").read_text())
        delta = os.environ.get("SWBP_REDCHECK_ERD")
        owners = {}
        for mapping in (contracts.get("test_mapping") or {},
                        _erd_pins(Path(delta).read_text()) if delta else {}):
            for node, owner in mapping.items():
                owners.setdefault(family(node), set()).add(owner)
        eligible, excluded = set(), set()
        for node in ids:
            pins = owners.get(family(node), set())
            if node in passed and len(pins) == 1:
                eligible.update(pins)
            else:
                excluded.update(pins)
        path = Path(".pipeline-state/redcheck-already-green")
        path.parent.mkdir(exist_ok=True)
        with path.open("x") as out:
            for owner in sorted(eligible - excluded):
                print(owner, file=out)


def main() -> int:
    if sys.argv[1:] in (["prepare"], ["prepare-redcheck"]):
        try:
            prepare("redcheck-report.json" if sys.argv[1] == "prepare-redcheck"
                    else "test-report.json")
        except (OSError, ValueError) as exc:
            return emit(3, "UNSAFE_CACHE", str(exc))
        return 0
    if sys.argv[1:] == ["interrupted"]:
        print(interrupted()[1])
        return 0
    if sys.argv[1:2] == ["redcheck"]:
        try:
            redcheck(sys.argv[2:])
        except FileNotFoundError as exc:
            return emit(3, "INVALID_REDCHECK_REPORT", interrupted()[1] or str(exc))
        except (OSError, ValueError, TypeError) as exc:
            return emit(3, "INVALID_REDCHECK_REPORT", str(exc))
        return 0
    if sys.argv[1:2] == ["passed"]:
        try:
            return passed(sys.argv[2:])
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            print(f"test-verdict: {exc}", file=sys.stderr)
            return 3
    if len(sys.argv) == 3 and sys.argv[1] == "copy":
        try:
            copy_report(Path(sys.argv[2]))
        except (OSError, ValueError) as exc:
            return emit(3, "UNSAFE_REPORT_COPY", str(exc))
        return 0
    try:
        report = read_report()
    except FileNotFoundError:
        try:
            return no_report(expected_ids(sys.argv[2:]))
        except (OSError, ValueError) as exc:
            return emit(3, "NO_REPORT", str(exc))
    except (OSError, ValueError) as exc:
        return emit(3, "INVALID_REPORT", str(exc))
    try:
        return verdict(report, int(sys.argv[1]), expected_ids(sys.argv[2:]))
    except (OSError, ValueError, TypeError, IndexError) as exc:
        return emit(3, "INVALID_REPORT", str(exc))


if __name__ == "__main__":
    sys.exit(main())
