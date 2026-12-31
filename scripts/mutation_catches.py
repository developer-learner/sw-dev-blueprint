#!/usr/bin/env python3
"""mutation_catches.py — try the tests that caught a planted fault before (C11a).

A mutation run spends most of its time running a whole suite only to see one
test fail. When an earlier run already found which test caught a fault, that
test can be run first. This file holds the ledger of those tests and the steps
`mutation-pass.sh --catches` takes with it:

  ledger    write the ledger from earlier results (JSON lines with file, find,
            replacement, verdict and failing_tests, as mutation campaigns keep).
  baseline  run every ledger test of a list once on the unchanged clone. Only a
            test that passes there may later count a catch.
  try       run a fault's usable ledger tests with the fault planted, and print
            KILLED, SURVIVED, INCONCLUSIVE or NONE.

Only KILLED decides a fault. It means a test that passed on the unchanged
clone now fails an assertion in its own body (AssertionError, which includes
unittest's assert methods). Any other exception in the body, such as a
TimeoutError, a setup error, a collection error, a run that times out, a
missing test or any other exit is INCONCLUSIVE, and a pass is SURVIVED: the
runner then runs the list's own suite exactly as it would have without a
ledger. A fault whose exact text is not in the ledger (new or changed) is NONE
and goes straight to that suite. So the ledger can only save time; a stale entry
costs one extra short run and never a wrong verdict.

Run as a pytest plugin (`-p mutation_catches`, with SWBP_CATCH_OUTCOMES set) it
records each test's outcome by node id, which is how `baseline` and `try` read
results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

try:                    # only the plugin half needs pytest; the ledger command does not
    import pytest
except ImportError:     # pragma: no cover
    pytest = None

LEDGER_FORMAT = 1


def key(file: str, find: str, replacement: str) -> str:
    """One fault, by its exact text. Any edit to the fault makes a new key."""
    return hashlib.sha256(f"{file}\t{find}\t{replacement}".encode("utf-8")).hexdigest()


def load(path: Path) -> dict[str, list[str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != LEDGER_FORMAT:
        raise SystemExit(f"mutation_catches: {path} is not a format-{LEDGER_FORMAT} ledger")
    return {entry["key"]: list(entry["tests"]) for entry in data["catches"]}


# --- pytest plugin: outcomes by node id -------------------------------------

_OUTCOMES: dict[str, str] = {}


def pytest_collectreport(report):  # noqa: D401 - pytest hook
    if os.environ.get("SWBP_CATCH_OUTCOMES") and report.failed:
        _OUTCOMES[f"collect:{report.nodeid}"] = "collect-error"


if pytest is not None:
    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(item, call):
        """Say on the report itself whether a failed body raised an assertion, so the
        answer survives xdist, which sends reports, not exceptions, to the controller."""
        outcome = yield
        report = outcome.get_result()
        if os.environ.get("SWBP_CATCH_OUTCOMES") and report.when == "call" and report.failed and call.excinfo:
            assertion = isinstance(call.excinfo.value, AssertionError)
            report.user_properties.append(("swbp_failure", "assertion" if assertion else call.excinfo.typename))


def pytest_runtest_logreport(report):
    if not os.environ.get("SWBP_CATCH_OUTCOMES"):
        return
    if report.when == "call":
        if report.failed:
            kind = dict(report.user_properties).get("swbp_failure", "unknown")
            _OUTCOMES[report.nodeid] = "assertion-failed" if kind == "assertion" else f"raised {kind}"
        elif report.outcome in ("passed", "skipped"):
            _OUTCOMES[report.nodeid] = report.outcome
    elif report.failed:
        _OUTCOMES[report.nodeid] = f"{report.when}-error"
    elif report.skipped:
        _OUTCOMES.setdefault(report.nodeid, "skipped")


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("SWBP_CATCH_OUTCOMES")
    # An xdist worker has `workerinput`; only the controller, which holds every report, writes.
    # (Not PYTEST_XDIST_WORKER: that is inherited when this run is itself started inside an xdist worker.)
    if path and not hasattr(session.config, "workerinput"):
        Path(path).write_text(json.dumps(_OUTCOMES, indent=1), encoding="utf-8")


# --- running tests -------------------------------------------------------------

def run(repo: Path, tests: list[str], outcomes: Path, log: Path, timeout: int) -> tuple[int | None, dict[str, str]]:
    """Run the tests by node id in repo. Return (exit code or None on timeout, outcomes)."""
    outcomes.unlink(missing_ok=True)
    here = str(Path(__file__).resolve().parent)
    env = {**os.environ, "SWBP_CATCH_OUTCOMES": str(outcomes), "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": here + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "mutation_catches", "--", *tests]
    with log.open("w", encoding="utf-8") as out:
        try:
            rc: int | None = subprocess.run(command, cwd=repo, env=env, stdout=out, stderr=subprocess.STDOUT,
                                            timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            rc = None
    found = json.loads(outcomes.read_text(encoding="utf-8")) if outcomes.is_file() else {}
    return rc, found


def judge(rc: int | None, found: dict[str, str], tests: list[str]) -> str:
    """KILLED only for an assertion that fails in a selected test's own body."""
    if rc is None or rc not in (0, 1) or any(k.startswith("collect:") for k in found):
        return "INCONCLUSIVE"
    outcomes = [found.get(test, "missing") for test in tests]
    if rc == 1 and "assertion-failed" in outcomes:
        return "KILLED"
    if rc == 0 and all(o == "passed" for o in outcomes):
        return "SURVIVED"
    return "INCONCLUSIVE"


# --- commands ------------------------------------------------------------------

def tsv_faults(path: Path) -> list[tuple[str, str, str]]:
    faults = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            fields = line.split("\t")
            if len(fields) == 4:
                faults.append((fields[0], fields[1], fields[2]))
    return faults


def cmd_ledger(args) -> int:
    """Build the ledger from earlier results. A truncated test id (some result
    files cut parameters at a space) is matched against the collected ids; an id
    that matches nothing, or too many, is left out, so that fault falls back."""
    collected = [line.strip() for line in Path(args.collected).read_text().splitlines() if "::" in line]
    listed = {}
    for tsv in sorted(Path(args.lists).glob("*.tsv")):
        for fault in tsv_faults(tsv):
            listed[key(*fault)] = tsv.name
    catches: dict[str, dict] = {}
    for results in args.results:
        for line in Path(results).read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("verdict") != "KILLED" or not row.get("failing_tests"):
                continue
            k = key(row["file"], row["find"], row["replacement"])
            if k not in listed:
                continue
            tests = []
            for test in row["failing_tests"][:1]:      # the first failure is the one that stopped the run
                matches = [test] if test in collected else [c for c in collected if c.startswith(test)]
                if 0 < len(matches) <= args.max_matches:
                    tests.extend(matches)
            if tests:
                catches[k] = {"key": k, "list": listed[k], "file": row["file"], "tests": tests}
    ledger = {"format": LEDGER_FORMAT, "source": args.source,
              "note": "Tests that caught each fault in an earlier run. mutation-pass.sh --catches tries them first; "
                      "see scripts/mutation_catches.py.",
              "catches": sorted(catches.values(), key=lambda c: (c["list"], c["file"], c["key"]))}
    Path(args.out).write_text(json.dumps(ledger, indent=1) + "\n", encoding="utf-8")
    print(f"ledger: {len(catches)} faults with a catching test, of {len(listed)} listed")
    return 0


def cmd_baseline(args) -> int:
    ledger = load(Path(args.catches))
    tests = sorted({t for fault in tsv_faults(Path(args.mutants)) for t in ledger.get(key(*fault), [])})
    usable: list[str] = []
    if tests:
        rc, found = run(Path(args.repo), tests, Path(args.outcomes), Path(args.log), args.timeout)
        if rc is not None and not any(k.startswith("collect:") for k in found):
            usable = [t for t in tests if found.get(t) == "passed"]
    Path(args.usable).write_text("".join(t + "\n" for t in usable), encoding="utf-8")
    print(f"catching tests: {len(usable)} of {len(tests)} pass on the unchanged clone")
    return 0


def cmd_try(args) -> int:
    ledger = load(Path(args.catches))
    usable = set(Path(args.usable).read_text(encoding="utf-8").split("\n")) - {""}
    tests = [t for t in ledger.get(key(args.file, args.find, args.replacement), []) if t in usable]
    if not tests:
        print("NONE")
        return 0
    rc, found = run(Path(args.repo), tests, Path(args.outcomes), Path(args.log), args.timeout)
    print(judge(rc, found, tests))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    ledger = sub.add_parser("ledger")
    ledger.add_argument("--results", nargs="+", required=True)
    ledger.add_argument("--lists", required=True)
    ledger.add_argument("--collected", required=True)
    ledger.add_argument("--source", required=True)
    ledger.add_argument("--out", required=True)
    ledger.add_argument("--max-matches", type=int, default=8)
    for name in ("baseline", "try"):
        step = sub.add_parser(name)
        step.add_argument("--catches", required=True)
        step.add_argument("--repo", required=True)
        step.add_argument("--usable", required=True)
        step.add_argument("--outcomes", required=True)
        step.add_argument("--log", required=True)
        step.add_argument("--timeout", type=int, default=900)
    sub.choices["baseline"].add_argument("--mutants", required=True)
    for field in ("--file", "--find", "--replacement"):
        sub.choices["try"].add_argument(field, required=True)
    args = parser.parse_args(argv)
    return {"ledger": cmd_ledger, "baseline": cmd_baseline, "try": cmd_try}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
