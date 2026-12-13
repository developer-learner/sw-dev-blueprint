"""D-247 and D-251. Product review evidence, independent of milestone success.

Only the conductor-facing 'show' command is exposed by swbp. The builder
records the initial verdict before triage, then seals it after finalization.
Treat the record as local engineering evidence, not a signed attestation.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import runpy
import secrets
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
SPEC = Path("scripts/.approved")
FILE = Path(".measurement/readiness.json")
BOOKKEEPING = ["tasks/CURRENT.md", ".pipeline-completions.json", ".pipeline-flakes.json"]
SHA = re.compile(r"[0-9a-f]{40,64}")


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL).decode().strip()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path=FILE):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 1048576,
            "No usable verification record")
    envelope = json.loads(path.read_text())
    data = envelope["record"]
    require(data["version"] == 1 and envelope["checksum"] == digest(data),
            "Damaged verification record")
    return data


def save(data):
    require(not FILE.parent.is_symlink(), "Invalid evidence directory")
    FILE.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=FILE.parent, delete=False) as out:
        json.dump({"checksum": digest(data), "record": data}, out, sort_keys=True, indent=2)
    os.replace(out.name, FILE)


def identity():
    """Hash committed sources, modes, tests, spec, plan and stack inputs."""
    require(not git("status", "--porcelain", "--untracked-files=all"), "Uncommitted changes")
    plane = os.environ["SWBP_PLANE_SHA"]
    require(SHA.fullmatch(plane), "Missing builder revision")
    if Path(".swbp").exists():
        require(f"ref={plane}" in Path(".swbp").read_text().splitlines(), "Builder pin differs")
    paths = ["--", ".", *(":(exclude,literal)" + p for p in BOOKKEEPING)]
    tree = git("ls-files", "--stage", "-z", *paths)
    spec = (SPEC / "VERSION").read_text().strip()
    manifest = hashlib.sha256((SPEC / "frozen-manifest").read_bytes()).hexdigest()
    # Same recipe identity as sandbox-run.sh --image, also available on macOS.
    override = Path("Containerfile").exists()
    recipe = Path("Containerfile") if override else HERE.parent / "Containerfile"
    stack = hashlib.sha256(b"override\n" if override else b"canonical\n")
    stack.update(recipe.read_bytes())
    if Path("requirements.txt").exists():
        stack.update(Path("requirements.txt").read_bytes())
    return dict(tree=digest(tree), builder=plane, spec=spec, manifest=manifest,
                image="swbp-sandbox:" + stack.hexdigest()[:12])


def begin(scope):
    key = secrets.token_hex(16)
    # Invalidate the previous result even if snapshotting now fails.
    data = dict(version=1, key=key, scope=scope, phase="started", at=time.time_ns(),
                tested=git("rev-parse", "HEAD"), host={}, environment=platform.system())
    save(data)
    data["identity"] = identity()
    # Rebuild the validated view only in the pipeline process, where the
    # active delta range is available. The raw plan is also tree-bound.
    if os.environ.get("SWBP_PLANE_SNAPSHOT"):
        validated = subprocess.check_output([sys.executable, HERE / "validate-plan.py", "--validated"])
        data["validated_plan"] = digest(json.loads(validated))
    save(data)
    print(key)


def probe_mutation(m, revision, reader):
    """Only the sandbox runs project code. No project checkout is edited."""
    from source_paths import read_source, write_source
    root = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="swbp-probe-") as tmp:
        subprocess.run(["git", "clone", "-q", "--no-local", "--no-checkout", root, tmp], check=True)
        subprocess.run(["git", "checkout", "-q", "--detach", revision], cwd=tmp, check=True)
        try:
            os.chdir(tmp)
            text = read_source(m["file"])
            if text.count(m["find"]) != 1 or m["find"] == m["replace"]:
                return "invalid-anchor"
            Path(".cache").mkdir()
            for phase in ("baseline", "probe"):
                if phase == "probe":
                    write_source(m["file"], text.replace(m["find"], m["replace"], 1))
                report = f"{phase}.json"
                rc = subprocess.run([HERE / "sandbox-run.sh", "--rw", ".cache", "--",
                                     "pytest", "-p", "no:cacheprovider", "-p", "swbp_page_errors",
                                     "--rootdir=.", "--json-report", f"--json-report-file=.cache/{report}",
                                     "--", m["test"]], stdout=subprocess.DEVNULL, timeout=300).returncode
                if rc not in (0, 1):
                    return "runner-error"
                rows, ids, errors = reader["checked_records"](reader["read_report"](report), rc)
                if errors or ids != {m["test"]}:
                    return "inconclusive"
                if phase == "baseline":
                    if rc or rows[0]["outcome"] != "passed":
                        return "baseline-failed"
                elif not rc:
                    return "survived"
            row = rows[0]
            call = row["call"]
            crash = call.get("crash", {})
            test_path = m["test"].split("::")[0]
            if (row["outcome"] == call["outcome"] == "failed"
                    and row["setup"]["outcome"] == row["teardown"]["outcome"] == "passed"
                    and crash.get("path") in (test_path, "/work/" + test_path, str(Path.cwd() / test_path))
                    and re.match(r"^(?:assert\s|AssertionError\b)", crash.get("message", ""))):
                return "detected"
            return "inconclusive"
        finally:
            os.chdir(root)


def observe(data, verdict_rc, runner):
    require(data["phase"] == "started", "Wrong verdict phase")
    require(data["identity"] == identity(), "Inputs changed during tests")
    data.update(phase="observed", verdict=verdict_rc, runner=runner, clean=False)
    if data["scope"] != "scoped" and runner in (0, 1):
        reader = runpy.run_path(str(HERE / "test-verdict.py"))
        report = reader["read_report"]()
        expected = reader["expected_ids"]([])
        tests, ids, _ = reader["checked_records"](report, runner)
        missing, unexpected = reader["coverage_gaps"](ids, expected)
        result = 3
        if not missing and not unexpected:
            with contextlib.redirect_stdout(io.StringIO()):
                result = reader["verdict"](report, runner, expected)
        data.update(expected=len(expected), executed=len(ids), missing=len(missing),
                    unexpected=len(unexpected), cases=digest(sorted(ids)),
                    failed=sum(t["outcome"] in ("failed", "error") for t in tests),
                    skipped=sum(t["outcome"] != "passed" for t in tests
                                if t["outcome"] not in ("failed", "error")),
                    clean=(verdict_rc == result == runner == 0
                           and all(t["outcome"] == "passed" for t in tests)))
        if data["clean"]:
            data["mutations"] = []
            for m in json.loads((SPEC / "contracts.json").read_text()).get("critical_mutations", []):
                try:
                    result = (probe_mutation(m, data["tested"], reader)
                              if m["test"] in ids else "missing-test")
                except (*ERRORS, subprocess.TimeoutExpired, AttributeError) as exc:
                    result = f"error: {type(exc).__name__}"
                data["mutations"].append(result)
                print(f"critical mutation {m['file']} {m['test']}: {result}", file=sys.stderr)
    save(data)


def legacy_result(path, version):
    if not any(p.exists() for p in (SPEC / "legacy-pin.json", Path("legacy-pin.json"))):
        return "absent"
    if path != f".measurement/legacy-v{version}.json":
        return "missing"
    record = json.loads(Path(path).read_text())
    if record["run_problem"] or str(record["spec_version"]) != version:
        return "missing"
    if record["skipped"] or record["regressions"] or record["changed_files"]:
        return "review"
    return "clean"


def finish(data, tries, flake, legacy):
    require(data["phase"] == "observed", "Initial verdict missing")
    require(data["identity"] == identity(), "Inputs changed before finalization")
    version = data["identity"]["spec"]
    require(git("rev-parse", "HEAD^") == data["tested"]
            and git("log", "-1", "--format=%s").split(" (")[0] == f"[success] spec v{version}",
            "Missing matching success commit")
    data.update(phase="final", finalized=git("rev-parse", "HEAD"), attempts=tries,
                flake=bool(flake), legacy=legacy_result(legacy, version))
    save(data)


def evaluate(data, args):
    if data.get("identity") != identity():
        return "stale", "Candidate inputs changed"
    if data["scope"] == "scoped":
        return "full-run-needed", "Run the full frozen suite"
    require(data["scope"] in ("full", "fallback"), "Unknown scope")
    if data.get("verdict") == 1:
        return "investigate", "Initial verdict failed or needed flake triage"
    if data["phase"] != "final":
        return "incomplete", "Full verification or finalization unfinished"
    require(SHA.fullmatch(data["finalized"]) and SHA.fullmatch(data["tested"]),
            "Invalid verification revision")
    git("merge-base", "--is-ancestor", data["finalized"], "HEAD")
    require(git("log", "-1", "--format=%H", "--grep=^\\[success\\]") == data["finalized"],
            "A later success has no matching evidence")
    require(git("rev-parse", data["finalized"] + "^") == data["tested"],
            "Unrelated verification history")
    if (data["flake"] or data["attempts"] != 1 or data["failed"] or data["skipped"]):
        return "investigate", "Full suite required retries or had non-passes"
    require(data["clean"] is True and data["runner"] == data["verdict"] == 0
            and data["expected"] > 0 and data["executed"] > 0
            and data["missing"] == data["unexpected"] == 0, "Incomplete test coverage")
    contracts = json.loads((SPEC / "contracts.json").read_text())
    mutations = contracts.get("critical_mutations", [])
    require(isinstance(mutations, list), "Invalid critical mutations")
    results = data.get("mutations", [])
    if results != ["detected"] * len(mutations):
        return "investigate", f"Critical mutation checks need review: {results}"
    checks = contracts.get("host_checks", [])
    require(isinstance(checks, list) and all(isinstance(name, str) for name in checks),
            "Invalid host checks")
    extra = data.get("required_host", [])
    require(isinstance(extra, list) and all(isinstance(n, str) and
            re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", n) for n in extra), "Invalid additional checks")
    checks = checks + extra
    if args.require_host is not None:
        name = args.require_host
        require(re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name), "Invalid host check ID")
        if name not in checks:
            data["required_host"] = extra + [name]
            checks.append(name)
            save(data)
    if args.host:
        name, outcome = args.host
        require(name in checks and outcome in ("pass", "fail"), "Unknown host check or result")
        data["host"][name] = dict(result=outcome, os=platform.system(), at=time.time_ns())
        save(data)
    if args.review_legacy:
        ref = args.review_legacy
        require(data["legacy"] == "review" and SHA.fullmatch(ref), "Expected a review commit SHA")
        git("merge-base", "--is-ancestor", ref, "HEAD")
        data["review"] = ref
        save(data)
    if data["legacy"] == "review" and not data.get("review"):
        return "review-needed", "Engineering must review the legacy results"
    require(data["legacy"] in ("absent", "clean", "review"), "Missing complete legacy run")
    for check in checks:
        if check not in data["host"]:
            return "incomplete", "Host check required: " + check
        if data["host"][check]["result"] != "pass":
            return "investigate", "Host check failed: " + check
    return "ready", "Ready for product review"


def show(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--require-ready", action="store_true")
    group.add_argument("--require-host", metavar="CHECK")
    group.add_argument("--host", nargs=2, metavar=("CHECK", "pass|fail"))
    group.add_argument("--review-legacy", metavar="COMMIT")
    args = parser.parse_args(argv)
    data = {}
    current = git("rev-parse", "HEAD")
    try:
        data = load()
        status, reason = evaluate(data, args)
    except ERRORS as exc:
        if args.host or args.review_legacy or args.require_host is not None:
            raise
        status, reason = "incomplete", str(exc) if type(exc) is ValueError else "No valid evidence"
    if args.host or args.review_legacy or args.require_host is not None:
        stored = load()
        if args.require_host is not None:
            frozen = json.loads((SPEC / "contracts.json").read_text()).get("host_checks", [])
            require(args.require_host in stored.get("required_host", []) + frozen,
                    "Host requirements need a finalized full run")
        elif args.host:
            name, outcome = args.host
            require(stored["host"].get(name, {}).get("result") == outcome,
                    "Host evidence requires a finalized full run")
        else:
            require(stored.get("review") == args.review_legacy, "Review was not recorded")
    result = dict(status=status, reason=reason, current=current, tested=data.get("tested"),
                  scope=data.get("scope"), finalized=data.get("finalized"))
    if (args.host or args.review_legacy or args.require_host is not None) and status in ("stale", "full-run-needed"):
        raise ValueError("Run full verification for this candidate first")
    if args.json:
        result["evidence"] = {k: data[k] for k in (
            "identity", "validated_plan", "at", "environment", "runner", "verdict",
            "expected", "executed", "missing", "unexpected", "skipped", "failed",
            "attempts", "flake", "mutations", "legacy", "host", "required_host", "review") if k in data}
        print(json.dumps(result))
    else:
        print(f"{status} — {reason}")
        print(f"Current {current[:12]}   Tested {(result['tested'] or 'unknown')[:12]}")
    if args.require_ready and (status != "ready" or git("rev-parse", "HEAD") != current):
        sys.exit("readiness: candidate blocked")


ERRORS = (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError, IndexError)


def main(action, *args):
    require(not FILE.parent.is_symlink(), "Invalid evidence directory")
    if action == "show":
        return show(args)
    if action == "begin":
        return begin(*args)
    if action == "import-vm":
        data = load(Path(args[0]))
        require(data.get("finalized", data["tested"]) == args[1], "VM evidence differs from tip")
        # A VM cannot assert host checks or a host engineering disposition.
        data["host"] = {}
        data.pop("review", None)
        return save(data)
    data = load()
    require(data["key"] == args[0], "Superseded verification")
    if action == "observe":
        observe(data, int(args[1]), int(args[2]))
    elif action == "finish":
        finish(data, int(args[1]), int(args[2]), args[3])
    else:
        raise ValueError("Unknown verification action")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except ERRORS as error:
        sys.exit(f"readiness: {error}")
