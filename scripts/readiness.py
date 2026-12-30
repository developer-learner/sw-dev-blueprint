"""D-247 and D-251. Product review evidence, independent of milestone success.

Only the conductor-facing 'show' command is exposed by swbp. The builder
records the initial verdict before triage, then seals it after finalization.
Treat the record as local engineering evidence, not a signed attestation.
"""
import argparse
import ast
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
HISTORY_FILE = Path(".measurement/readiness-history.jsonl")
BOOKKEEPING = ["tasks/CURRENT.md", ".pipeline-completions.json", ".pipeline-flakes.json",
               ".pipeline-exceptions.jsonl", ".pipeline-adherence.json", ".pipeline-reports.json"]
SHA = re.compile(r"[0-9a-f]{40,64}")
IPHONE = "iphone-safari"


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


def _append_history(data):
    if data.get("scope") not in ("full", "fallback"):
        return
    if FILE.parent.is_symlink() or HISTORY_FILE.is_symlink():
        return
    FILE.parent.mkdir(exist_ok=True)
    entry = {
        "version": 1,
        "spec": (data.get("identity") or {}).get("spec"),
        "scope": data.get("scope"),
        "phase": data.get("phase"),
        "tested": data.get("tested"),
        "at": data.get("at"),
        "verdict": data.get("verdict"),
        "runner": data.get("runner"),
        "clean": data.get("clean"),
        "failed": data.get("failed"),
        "skipped": data.get("skipped"),
    }
    with HISTORY_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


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


def _run_probe_phase(root, revision, m, phase, expected_text, reader):
    """Run a single mutation phase in a fresh, isolated temporary checkout."""
    from source_paths import read_source, write_source
    with tempfile.TemporaryDirectory(prefix=f"swbp-probe-{phase}-") as tmp:
        subprocess.run(["git", "clone", "-q", "--no-local", "--no-checkout", root, tmp], check=True)
        subprocess.run(["git", "checkout", "-q", "--detach", revision], cwd=tmp, check=True)
        try:
            os.chdir(tmp)
            text = read_source(m["file"])
            if text.count(m["find"]) != 1 or m["find"] == m["replace"]:
                return "invalid-anchor", None, None, None
            if expected_text is not None and text != expected_text:
                return "invalid-anchor", None, None, None
            if phase == "probe":
                write_source(m["file"], text.replace(m["find"], m["replace"], 1))
            elif phase == "restore":
                write_source(m["file"], text.replace(m["find"], m["replace"], 1))
                write_source(m["file"], text)
                if read_source(m["file"]) != text:
                    return "restore-failed", None, None, None
            Path(".cache").mkdir()
            report = f"{phase}.json"
            rc = subprocess.run([HERE / "sandbox-run.sh", "--rw", ".cache", "--",
                                 "pytest", "-p", "no:cacheprovider", "-p", "swbp_page_errors",
                                 "--rootdir=.", "--json-report", f"--json-report-file=.cache/{report}",
                                 "--", m["test"]], stdout=subprocess.DEVNULL, timeout=300).returncode
            if rc not in (0, 1):
                return "runner-error", None, None, text
            rows, ids, errors = reader["checked_records"](reader["read_report"](report), rc)
            if errors or ids != {m["test"]}:
                return "inconclusive", None, None, text
            row = rows[0]
            crash = row.get("call", {}).get("crash", {})
            test_path = m["test"].split("::")[0]
            valid_assert = (
                row["outcome"] == row.get("call", {}).get("outcome") == "failed"
                and row["setup"]["outcome"] == row["teardown"]["outcome"] == "passed"
                and crash.get("path") in (test_path, "/work/" + test_path, str(Path.cwd() / test_path))
                and re.match(r"^(?:assert\s|AssertionError\b)", crash.get("message", ""))
            )
            return None, rc, (row, valid_assert), text
        finally:
            os.chdir(root)


def probe_mutation(m, revision, reader):
    """Only the sandbox runs project code. No project checkout is edited."""
    root = Path.cwd()
    err, rc, info, text = _run_probe_phase(root, revision, m, "baseline", None, reader)
    if err:
        return err
    row, _ = info
    if rc or row["outcome"] != "passed":
        return "baseline-failed"

    err, rc, info, _ = _run_probe_phase(root, revision, m, "probe", text, reader)
    if err:
        return err
    if not rc:
        return "survived"
    _, valid_assert = info
    if not valid_assert:
        return "inconclusive"

    err, rc, info, _ = _run_probe_phase(root, revision, m, "restore", text, reader)
    if err:
        return err
    row, _ = info
    if rc or row["outcome"] != "passed":
        return "restore-failed"
    return "detected"


def observe(data, verdict_rc, runner, whole_suite=False):
    """`whole_suite`: a milestone verdict selected every frozen test and the
    whole app type-checks (D-279). The report must prove it: only a clean run of
    every frozen test is recorded as full, anything less stays scoped."""
    require(data["phase"] == "started", "Wrong verdict phase")
    require(data["identity"] == identity(), "Inputs changed during tests")
    data.update(phase="observed", verdict=verdict_rc, runner=runner, clean=False)
    if (data["scope"] != "scoped" or whole_suite) and runner in (0, 1):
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
            if whole_suite:
                data["scope"] = "full"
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
    _append_history(data)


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


def _legacy_report_meta(path):
    legacy_path = Path(path)
    raw = legacy_path.read_bytes()
    record = json.loads(raw)
    return {
        "path": path,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "spec_version": str(record["spec_version"]),
        "regressions": list(record.get("regressions", [])),
        "changed_files": list(record.get("changed_files", [])),
        "skipped": int(record.get("skipped", 0)),
    }


def finish_version_bump(data):
    """Seal full-suite readiness on a verified deterministic automated-versioning HEAD."""
    import release_version
    require(data["phase"] == "observed", "Initial verdict missing")
    require(data.get("scope") == "full", "Automated-versioning readiness requires full-suite verification")
    require(data.get("verdict") == 0, "Initial verdict was not passing")
    require(data["identity"] == identity(), "Inputs changed before finalization")
    head = git("rev-parse", "HEAD")
    require(head == data["tested"], "HEAD changed since verification began")
    ok, detail = release_version.verify_commit(Path.cwd(), head)
    require(ok, f"HEAD is not a verified automated-versioning commit: {detail}")
    leg = legacy_result("-", data["identity"]["spec"])
    data.update(phase="final", finalized=head, attempts=1, flake=False, legacy=leg,
                automated_versioning=detail)
    data.pop("legacy_report", None)
    save(data)


def finish(data, tries, flake, legacy):
    require(data["phase"] == "observed", "Initial verdict missing")
    require(data["identity"] == identity(), "Inputs changed before finalization")
    version = data["identity"]["spec"]
    require(git("rev-parse", "HEAD^") == data["tested"]
            and git("log", "-1", "--format=%s").split(" (")[0] == f"[success] spec v{version}",
            "Missing matching success commit")
    leg = legacy_result(legacy, version)
    data.update(phase="final", finalized=git("rev-parse", "HEAD"), attempts=tries,
                flake=bool(flake), legacy=leg)
    if leg in ("clean", "review"):
        data["legacy_report"] = _legacy_report_meta(legacy)
    else:
        data.pop("legacy_report", None)
    save(data)


def _categorize_file(path):
    if path.startswith((".github/", ".gitlab")) or path == "Jenkinsfile":
        return "ci_config"
    if path.startswith("scripts/.approved/"):
        return "spec"
    if path.startswith("tasks/"):
        return "backlog"
    if path.startswith("docs/") or path.endswith(".md"):
        return "docs"
    if path.startswith("tests/") or Path(path).name.startswith("test_") or Path(path).name.endswith("_test.py"):
        return "tests"
    return "source"


# The only file type a commit may change without a new full run (D-279), and
# where. Markdown is never imported, executed or collected by pytest unless
# something names it. Add a type only with evidence that the same holds for it:
# pytest runs test*.txt files as doctests, for example.
DOCUMENT = re.compile(r"(?:docs/(?:[^/]+/)*|tasks/)?[^/]+\.md")
# A folder of documents that is itself built or served.
DOCS_SITE = ("docs/index.html", "docs/CNAME", "docs/.nojekyll", "docs/_config.yml",
             "docs/conf.py", "docs/mkdocs.yml", "mkdocs.yml", "mkdocs.yaml")
# Code that may reach a document without naming it.
MAY_READ_DOCUMENTS = re.compile("|".join([
    r"^\s*(?:from\s+|import\s+(?:[^\n]*,\s*)?)(?:docs|tasks)\b",       # a package in the folder
    r"[\"'`]docs(?:\.[^\"'`]*)?[\"'`]",                                # "docs", "docs.helper"
    r"(?:/|Path\(|open\(|dir\(|join\([^)\n]*)\s*[\"'`]tasks[\"'`]",    # "tasks" alone is a common data key
    r"(?:[\"'`*})]|%s)\.md\b",                                         # "*.md", f"{name}.md", "%s.md", ".md"
    r"\bls-files\b",
    # a search of every file below a folder, whichever folder it is
    r"\brglob\(\s*[\"'](?:\*|\*\*/\*)[\"']", r"\bglob\([^)\n]*[\"'][^\"'\n]*\*\*(?:/\*)?[\"']",
    r"\b(?:os\.walk|copytree|make_archive)\(",
    r"\b(?:glob|walk|listdir|scandir)\(\s*[\"']\.",                    # or one that starts at the root
    r"(?:Path\((?:[\"']\.[\"'])?\)|cwd\(\)|parents\[\d+\]|parent\.parent|\b(?:ROOT|REPO|BASE)\w*)\)*"
    r"\.(?:glob|iterdir|walk)\(",
]), re.M)
MENTION = re.compile(r"(?:(?<![\w.-])docs|(?<![\w./-])(?:\.{1,2}/)*tasks)/[^\s\"'`<>(),;:\]]*")


def _code(file):
    """File text without comments and docstrings, which cannot read a file.
    A docstring with an example stays: pytest can run it."""
    text = file.read_bytes().decode(errors="replace")
    if file.suffix in (".yml", ".yaml", ".toml", ".cfg", ".ini", ".sh"):
        return re.sub(r"(?m)^\s*#.*$", "", text)
    if file.suffix != ".py":
        return text
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return text
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list):
            node.body = [n for n in body if not (
                isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
                and isinstance(n.value.value, str) and ">>>" not in n.value.value)] or [ast.Pass()]
    return ast.unparse(tree)


def changed_documents(data, current_id):
    """The Markdown files committed since the tested candidate, when they are
    the only change and nothing suggests that code can read them (D-279). None
    means a new full run is needed, and is the answer in every uncertain case.

    Every other tracked file is searched, code inside docs/ included, for the
    document's path or name, its folder, a path built at run time, or a search
    that could find it. A path that arrives entirely from outside the
    repository is not recognised."""
    old_id = data.get("identity") or {}
    if any(old_id.get(k) != v for k, v in current_id.items() if k != "tree"):
        return None
    # The tested commit was clean, so its tree is what the record's hash covers.
    if not SHA.fullmatch(str(data.get("tested"))):
        return None
    raw = subprocess.check_output(
        ["git", "diff", "--raw", "--no-renames", "--no-abbrev", "-z", data["tested"], "HEAD", "--", ".",
         *(":(exclude,literal)" + p for p in BOOKKEEPING)], stderr=subprocess.DEVNULL).decode()
    fields = raw.split("\0")[:-1]
    changed = []
    for meta, path in zip(fields[::2], fields[1::2], strict=True):
        old_mode, new_mode = meta.lstrip(":").split()[:2]
        if {old_mode, new_mode} - {"000000", "100644"}:   # links, scripts, submodules
            return None
        if not DOCUMENT.fullmatch(path):   # anything else may be code
            return None
        changed.append(path)
    tracked = set(git("ls-files", "-z").split("\0")) - {""}
    if not changed or tracked.intersection(DOCS_SITE):
        return None
    names = {n for path in changed for n in (path, Path(path).name)}
    targets = {Path(path).resolve() for path in changed}
    for path in sorted(tracked):
        file = Path(path)
        if file.is_symlink():
            linked = file.resolve()
            if any(linked == t or linked in t.parents for t in targets):
                if not DOCUMENT.fullmatch(path):
                    return None
                names |= {path, file.name}
        elif not file.is_file():   # a submodule can read anything
            return None
    named = re.compile("|".join(re.escape(n) for n in sorted(names)))
    for path in sorted(tracked):
        file = Path(path)
        if (path.endswith(".md") or file.is_symlink()
                or path in (".gitignore", ".gate-paths", *BOOKKEEPING)
                or path.startswith((".githooks/", ".swbp-evidence/"))
                or (path.startswith(f"{SPEC}/") and path != f"{SPEC}/contracts.json")):
            continue
        code = _code(file)
        if named.search(code) or MAY_READ_DOCUMENTS.search(code):
            return None
        # Naming one other file in the folder is fine. Anything else is not:
        # the folder itself, a pattern, or the start of a path.
        for mention in MENTION.findall(code):
            if re.sub(r"^(?:\.{1,2}/)+", "", mention).rstrip(".") not in tracked:
                return None
    return sorted(changed)


def explain_staleness(data, current_id=None):
    if current_id is None:
        current_id = identity()
    old_id = data.get("identity") or {}
    changed_inputs = [k for k in ("tree", "builder", "spec", "manifest", "image")
                      if old_id.get(k) != current_id.get(k)]
    changed_files = []
    tested = data.get("tested")
    if tested and SHA.fullmatch(tested):
        try:
            paths = ["--", ".", *(":(exclude,literal)" + p for p in BOOKKEEPING)]
            diff = git("diff", "--name-only", f"{tested}..HEAD", *paths)
            changed_files = [f for f in diff.splitlines() if f]
        except subprocess.CalledProcessError:
            changed_files = []
    by_category = {}
    for f in changed_files:
        by_category.setdefault(_categorize_file(f), []).append(f)

    still_valid = []
    mutation_summary = None
    mutation_rerun_note = None
    if data.get("phase") == "final" and data.get("clean"):
        still_valid.append(
            f"Frozen suite at {tested[:12]}: {data.get('executed', 0)}/{data.get('expected', 0)} passed"
        )
        mutations = data.get("mutations")
        if isinstance(mutations, list) and mutations:
            detected = sum(1 for r in mutations if r == "detected")
            failed_muts = [str(r) for r in mutations if r != "detected"]
            mutation_summary = {
                "total": len(mutations),
                "detected": detected,
                "outcomes": [str(r) for r in mutations],
            }
            if detected == len(mutations):
                still_valid.append(
                    f"Critical mutations: {detected}/{len(mutations)} detected"
                )
            else:
                mutation_rerun_note = (
                    f"Critical mutations ({detected}/{len(mutations)} detected; "
                    f"non-detected: {', '.join(failed_muts)})"
                )
        passed_host = [k for k, v in (data.get("host") or {}).items()
                       if isinstance(v, dict) and v.get("result") == "pass"]
        if passed_host:
            still_valid.append("Host checks passed: " + ", ".join(sorted(passed_host)))
        if (not any(c in by_category for c in ("source", "tests", "spec"))
                and not any(k in changed_inputs for k in ("builder", "spec", "manifest", "image"))):
            still_valid.append("Runtime source, tests, and spec are unchanged")

    if (any(c in by_category for c in ("source", "tests", "spec"))
            or any(k in changed_inputs for k in ("builder", "spec", "manifest", "image"))):
        needs_rerun = ["Full frozen test suite", "Critical mutation probes", "Host checks", "Readiness seal"]
        if mutation_rerun_note:
            needs_rerun[1] = mutation_rerun_note
    else:
        needs_rerun = ["Full frozen test suite and readiness seal (only non-runtime files changed)"]
        if mutation_rerun_note:
            needs_rerun.append(mutation_rerun_note)

    return {
        "changed_inputs": changed_inputs,
        "changed_files": changed_files,
        "categories": by_category,
        "still_valid": still_valid,
        "needs_rerun": needs_rerun,
        "mutation_summary": mutation_summary,
    }


def evaluate(data, args):
    current_id = identity()
    documents = []
    if data.get("identity") != current_id:
        documents = changed_documents(data, current_id)
    if documents is None:
        info = explain_staleness(data, current_id)
        cats = ", ".join(sorted(info["categories"])) or ", ".join(info["changed_inputs"]) or "inputs"
        return "stale", f"Candidate inputs changed ({cats})"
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
    latest_success = git("log", "-1", "--format=%H", "--grep=^\\[success\\]")
    if data.get("automated_versioning"):
        import release_version
        ok_vb, vb_detail = release_version.verify_commit(Path.cwd(), data["finalized"])
        require(ok_vb, f"Finalized revision is not a verified automated-versioning commit: {vb_detail}")
        require(data["finalized"] == data["tested"], "Unrelated automated-versioning verification history")
        if latest_success:
            git("merge-base", "--is-ancestor", latest_success, data["finalized"])
    else:
        require(latest_success == data["finalized"],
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
    if Path("uichecks").is_dir() and IPHONE not in checks:      # D-300: the folder is the requirement
        checks.append(IPHONE)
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
    lr = data.get("legacy_report")
    if data["legacy"] in ("clean", "review"):
        if (not isinstance(lr, dict)
                or not lr.get("path")
                or not SHA.fullmatch(str(lr.get("sha256", "")))
                or str(lr.get("spec_version")) != str(data["identity"]["spec"])):
            return "investigate", "Legacy regression report metadata missing or invalid"
        lp = Path(lr["path"])
        if lp.is_symlink() or not lp.is_file() or hashlib.sha256(lp.read_bytes()).hexdigest() != lr["sha256"]:
            return "investigate", "Legacy regression report missing or mismatched"
    if args.review_legacy:
        ref = args.review_legacy
        require(data["legacy"] == "review" and SHA.fullmatch(ref), "Expected a review commit SHA")
        disp = (args.disposition or "").strip()
        require(bool(disp), "Legacy review requires --disposition")
        require(ref in (data["tested"], data["finalized"]), "Review commit must match the verified candidate")
        data["review"] = {
            "commit": ref,
            "candidate": data["finalized"],
            "report_sha256": lr["sha256"],
            "report_path": lr["path"],
            "disposition": disp,
            "at": time.time_ns(),
        }
        save(data)
    if data["legacy"] == "review":
        rev = data.get("review")
        if (not isinstance(rev, dict)
                or rev.get("commit") not in (data["tested"], data["finalized"])
                or rev.get("candidate") != data["finalized"]
                or rev.get("report_sha256") != lr["sha256"]
                or rev.get("report_path") != lr["path"]
                or not str(rev.get("disposition", "")).strip()):
            return "review-needed", "Engineering must review the legacy results"
    require(data["legacy"] in ("absent", "clean", "review"), "Missing complete legacy run")
    for check in checks:
        if check not in data["host"]:
            return "incomplete", "Host check required: " + check
        if data["host"][check]["result"] != "pass":
            return "investigate", "Host check failed: " + check
    if documents:
        return "ready", ("Ready for product review (only documentation changed since the tested "
                         f"commit: {', '.join(documents)})")
    return "ready", "Ready for product review"


def show(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--disposition", metavar="TEXT")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--require-ready", action="store_true")
    group.add_argument("--require-host", metavar="CHECK")
    group.add_argument("--host", nargs=2, metavar=("CHECK", "pass|fail"))
    group.add_argument("--review-legacy", metavar="COMMIT")
    args = parser.parse_args(argv)
    if args.disposition is not None and not args.review_legacy:
        raise ValueError("--disposition requires --review-legacy")
    if args.review_legacy and (not args.disposition or not args.disposition.strip()):
        raise ValueError("Legacy review requires --disposition")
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
            rev = stored.get("review")
            require(isinstance(rev, dict) and rev.get("commit") == args.review_legacy
                    and bool(rev.get("disposition")), "Review was not recorded")
    result = dict(status=status, reason=reason, current=current, tested=data.get("tested"),
                  scope=data.get("scope"), finalized=data.get("finalized"))
    staleness = None
    if status == "stale" and data:
        try:
            staleness = explain_staleness(data)
        except ERRORS:
            staleness = None
    if (args.host or args.review_legacy or args.require_host is not None) and status in ("stale", "full-run-needed"):
        raise ValueError("Run full verification for this candidate first")
    if args.json:
        if staleness is not None:
            result["staleness"] = staleness
        result["evidence"] = {k: data[k] for k in (
            "identity", "validated_plan", "at", "environment", "runner", "verdict",
            "expected", "executed", "missing", "unexpected", "skipped", "failed",
            "attempts", "flake", "mutations", "legacy", "legacy_report", "host", "required_host", "review") if k in data}
        print(json.dumps(result))
    else:
        print(f"{status} — {reason}")
        print(f"Current {current[:12]}   Tested {(result['tested'] or 'unknown')[:12]}")
        if staleness is not None:
            if staleness["changed_files"]:
                print("Changed: " + ", ".join(staleness["changed_files"]))
            if staleness["still_valid"]:
                print("Still valid: " + "; ".join(staleness["still_valid"]))
            if staleness["needs_rerun"]:
                print("Needs rerun: " + ", ".join(staleness["needs_rerun"]))
    if args.require_ready and (status != "ready" or git("rev-parse", "HEAD") != current):
        sys.exit("readiness: candidate blocked")


ERRORS = (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError, IndexError)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_valid_history_entry(entry):
    if not isinstance(entry, dict):
        return False
    spec = entry.get("spec")
    if spec is not None and not (isinstance(spec, str) and spec.isdigit()):
        return False
    return (
        entry.get("version") == 1
        and entry.get("scope") in ("full", "fallback")
        and entry.get("phase") in ("observed", "final")
        and isinstance(entry.get("tested"), str)
        and bool(SHA.fullmatch(entry["tested"]))
        and _is_int(entry.get("at"))
        and _is_int(entry.get("verdict"))
        and _is_int(entry.get("runner"))
        and isinstance(entry.get("clean"), bool)
    )


def _merge_vm_history(hsrc):
    if hsrc.is_symlink() or not hsrc.is_file() or hsrc.stat().st_size > 1048576:
        print("readiness: warning — ignored invalid VM readiness history file", file=sys.stderr)
        return
    if HISTORY_FILE.is_symlink():
        print("readiness: warning — host readiness history is a symlink; skipped merge", file=sys.stderr)
        return
    incoming = []
    skipped = 0
    for line in hsrc.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if _is_valid_history_entry(entry):
            incoming.append(entry)
        else:
            skipped += 1
    if skipped:
        print(f"readiness: warning — skipped {skipped} malformed VM history entry(ies)", file=sys.stderr)
    if not incoming:
        return
    existing = []
    seen = set()
    if HISTORY_FILE.is_file():
        for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                key = (entry.get("tested"), entry.get("scope"), entry.get("at"))
                if key not in seen:
                    seen.add(key)
                    existing.append(entry)
    for entry in incoming:
        key = (entry.get("tested"), entry.get("scope"), entry.get("at"))
        if key not in seen:
            seen.add(key)
            existing.append(entry)
    FILE.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=FILE.parent, encoding="utf-8", delete=False) as out:
        for entry in existing:
            out.write(json.dumps(entry, sort_keys=True) + "\n")
    os.replace(out.name, HISTORY_FILE)


def main(action, *args):
    require(not FILE.parent.is_symlink(), "Invalid evidence directory")
    if action == "show":
        return show(args)
    if action == "begin":
        return begin(*args)
    if action == "import-vm":
        p = argparse.ArgumentParser()
        p.add_argument("readiness_file")
        p.add_argument("tip")
        p.add_argument("--legacy")
        p.add_argument("--history")
        ns = p.parse_args(args)
        data = load(Path(ns.readiness_file))
        require(data.get("finalized", data["tested"]) == ns.tip, "VM evidence differs from tip")
        if data.get("legacy") in ("clean", "review"):
            lr = data.get("legacy_report")
            require(isinstance(lr, dict)
                    and re.fullmatch(r"\.measurement/legacy-v\d+\.json", str(lr.get("path", "")))
                    and SHA.fullmatch(str(lr.get("sha256", ""))),
                    "VM readiness missing legacy report metadata")
            require(ns.legacy is not None, "Missing VM legacy regression report")
            lsrc = Path(ns.legacy)
            require(not lsrc.is_symlink() and lsrc.is_file() and lsrc.stat().st_size <= 1048576,
                    "Missing VM legacy regression report")
            raw = lsrc.read_bytes()
            require(hashlib.sha256(raw).hexdigest() == lr["sha256"], "VM legacy report checksum mismatch")
            rec = json.loads(raw)
            require(str(rec.get("spec_version")) == str(data["identity"]["spec"]),
                    "VM legacy report spec mismatch")
            ldst = Path(lr["path"])
            require(not ldst.parent.is_symlink(), "Invalid evidence directory")
            ldst.parent.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="wb", dir=ldst.parent, delete=False) as out:
                out.write(raw)
            os.replace(out.name, ldst)
        # A VM cannot assert host checks or a host engineering disposition.
        data["host"] = {}
        data.pop("review", None)
        save(data)
        if ns.history is not None:
            try:
                _merge_vm_history(Path(ns.history))
            except ERRORS as exc:
                print(f"readiness: warning — could not merge VM readiness history: {exc}", file=sys.stderr)
        return None
    data = load()
    require(data["key"] == args[0], "Superseded verification")
    if action == "observe":
        observe(data, int(args[1]), int(args[2]), args[3:] == ("whole-suite",))
    elif action == "finish":
        finish(data, int(args[1]), int(args[2]), args[3])
    elif action == "finish-version-bump":
        finish_version_bump(data)
    else:
        raise ValueError("Unknown verification action")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except ERRORS as error:
        sys.exit(f"readiness: {error}")
