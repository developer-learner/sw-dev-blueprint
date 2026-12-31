"""D-278..D-280: less repeated and wasted test time, with the same acceptance.

Hung tests run in real pytest processes, readiness on real Git histories, and
the rechecks through the shipped build loop with scripted test results.
"""
import json
import os
import shutil
import subprocess
import sys
import time

import pytest

from selftest_build_correctness import CLIENT, PAGE, STORE, SW, app, set_plan  # noqa: F401
from selftest_gates import SCRIPTS, _extract_shell_function, _init_git
from selftest_readiness import NODE, PLANE, commit, finish, observe, run, status
from selftest_readiness import app as candidate  # noqa: F401

ORCHESTRATE = SCRIPTS / "orchestrate.sh"
SOURCE = ORCHESTRATE.read_text()


# --- D-278: hung tests ------------------------------------------------------

HANGS = {
    "sleep": "import time\n\ndef test_ok():\n    pass\n\ndef test_hangs():\n    time.sleep(60)\n",
    # Holds the interpreter lock: no signal handler or Python thread could run.
    "lock": "import ctypes\n\ndef test_ok():\n    pass\n\ndef test_hangs():\n"
            "    ctypes.PyDLL(None).sleep(60)\n",
    "swallows": "import time\n\ndef test_ok():\n    pass\n\ndef test_hangs():\n    while True:\n"
                "        try:\n            time.sleep(60)\n        except BaseException:\n            pass\n",
    "setup": "import pytest, time\n\n@pytest.fixture\ndef server():\n    time.sleep(60)\n\n"
             "def test_ok():\n    pass\n\ndef test_hangs(server):\n    pass\n",
    "teardown": "import pytest, time\n\n@pytest.fixture\ndef server():\n    yield\n    time.sleep(60)\n\n"
                "def test_ok():\n    pass\n\ndef test_hangs(server):\n    pass\n",
}
IDS = ["tests/test_x.py::test_ok", "tests/test_x.py::test_hangs"]


def pytest_run(repo, body, limit="1", cap="3", src=""):
    """The sandboxed command's pytest arguments, then the shipped verdict."""
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src/work.py").write_text(src)
    (repo / "scripts/.approved").mkdir(parents=True, exist_ok=True)
    (repo / "scripts/.approved/test-nodeids").write_text("\n".join(IDS) + "\n")
    (repo / "tests/test_x.py").write_text(body)
    verdict = [sys.executable, str(SCRIPTS / "test-verdict.py")]
    env = {**os.environ, "SWBP_TEST_TIMEOUT": limit, "SWBP_MAXFAIL": cap,
           "PYTHONPATH": f"{repo}:{SCRIPTS / 'pytest_plugins'}", "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run([*verdict, "prepare"], cwd=repo, check=True, env=env)
    begun = time.monotonic()
    rc = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "swbp_hung_test",
                         "--rootdir=.", "--json-report", "--json-report-file=.cache/test-report.json",
                         "tests/"], cwd=repo, env=env, capture_output=True, timeout=40).returncode
    took = time.monotonic() - begun
    r = subprocess.run([*verdict, str(rc), "tests/"], cwd=repo, env=env, capture_output=True, text=True)
    return r.returncode, r.stdout, took


@pytest.mark.parametrize("kind", HANGS)
def test_a_hung_test_ends_the_run_and_is_named(tmp_path, kind):
    rc, out, took = pytest_run(tmp_path, HANGS[kind])
    label, detail = out.splitlines()
    assert rc == 1 and label == "tests/test_x.py::test_hangs|MAXFAIL:3"
    assert "still running after 1 s" in detail and took < 20


def test_the_hang_points_at_the_line_that_never_returned(tmp_path):
    _, out, _ = pytest_run(
        tmp_path, "from src.work import wait\n\ndef test_ok():\n    pass\n\ndef test_hangs():\n    wait()\n",
        src="import time\n\n\ndef wait():\n    while True:\n        time.sleep(0.01)\n")
    assert "src/work.py:6" in out and "tests/test_x.py:7" in out


def test_a_hang_in_a_milestone_verdict_is_never_an_ordinary_failure(tmp_path):
    """Status 1 opens the flake rules (D-77). A stopped suite must stay at 3."""
    rc, out, _ = pytest_run(tmp_path, HANGS["sleep"], cap="0")
    assert rc == 3 and out.startswith("HUNG_TEST\ntests/test_x.py::test_hangs: hung")


def test_a_hang_outside_a_test_is_reported(tmp_path):
    rc, out, _ = pytest_run(tmp_path, "import time\ntime.sleep(60)\n")
    assert rc == 3 and "(collecting tests): hung" in out
    body = ("import threading, time\n\ndef test_ok():\n    pass\n\ndef test_hangs():\n"
            "    threading.Thread(target=time.sleep, args=(60,)).start()\n")
    rc, out, took = pytest_run(tmp_path, body)     # keeps the process alive after the report
    assert rc == 3 and took < 20


@pytest.mark.parametrize("limit", ["2", "0"])
def test_the_limit_is_per_test_and_can_be_turned_off(tmp_path, limit):
    body = "import time\n\ndef test_ok():\n    time.sleep(1.2)\n\ndef test_hangs():\n    time.sleep(1.2)\n"
    assert pytest_run(tmp_path, body, limit=limit)[0] == 0


def test_a_run_killed_for_another_reason_names_the_last_test(tmp_path):
    rc, out, _ = pytest_run(tmp_path, HANGS["sleep"].replace("time.sleep(60)", "import os; os._exit(137)"))
    assert rc == 3 and out.startswith("NO_REPORT\n") and "last started: tests/test_x.py::test_hangs" in out


def test_an_old_or_foreign_hang_record_is_not_evidence(tmp_path):
    assert pytest_run(tmp_path, HANGS["sleep"])[0] == 1
    assert pytest_run(tmp_path, HANGS["sleep"].replace("60", "0"))[0] == 0
    cache = tmp_path / ".cache"
    (cache / "test-report.json").unlink()
    (cache / "running-test.json").write_text('{"test": "tests/other.py::test_z", "limit": 1}')
    (cache / "hung-trace.txt").write_text("Timeout (0:00:01)!\n")
    r = subprocess.run([sys.executable, str(SCRIPTS / "test-verdict.py"), "1", "tests/"], cwd=tmp_path,
                       capture_output=True, text=True, env={**os.environ, "SWBP_MAXFAIL": "3"})
    assert r.returncode == 3


def test_a_run_that_never_starts_does_not_inherit_an_older_hang(tmp_path):
    """pytest can die before the guard loads, for example on a bad conftest."""
    assert pytest_run(tmp_path, HANGS["sleep"])[0] == 1
    tool = [sys.executable, str(SCRIPTS / "test-verdict.py")]
    env = {**os.environ, "SWBP_MAXFAIL": "3"}
    subprocess.run([*tool, "prepare"], cwd=tmp_path, check=True, env=env)
    r = subprocess.run([*tool, "4", "tests/"], cwd=tmp_path, capture_output=True, text=True, env=env)
    assert r.returncode == 3 and "test_hangs" not in r.stdout


def test_a_hung_test_still_refuses_the_freeze_and_is_named(tmp_path):
    pytest_run(tmp_path, HANGS["sleep"])
    r = subprocess.run([sys.executable, str(SCRIPTS / "test-verdict.py"), "redcheck", "1", *IDS],
                       cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 3 and "tests/test_x.py::test_hangs: hung" in r.stdout


def test_every_sandboxed_test_run_has_the_guard():
    runs = [line for name in ("orchestrate.sh", "refreeze.sh")
            for line in (SCRIPTS / name).read_text().splitlines()
            if "sandbox-run.sh" in line and " pytest " in line and "--collect-only" not in line]
    assert len(runs) == 3 and all("-p swbp_hung_test" in line for line in runs)


@pytest.mark.parametrize("value,passed", [(None, "300"), ("45", "45"), ("0", "0"), ("5m", None)])
def test_the_sandbox_passes_a_checked_limit(tmp_path, value, passed):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "podman").write_text('#!/bin/sh\necho "$@"\n')
    (tools / "sha256sum").write_text('#!/bin/sh\nexec shasum -a 256 "$@"\n')
    for tool in tools.iterdir():
        tool.chmod(0o755)
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}"}
    env.pop("SWBP_TEST_TIMEOUT", None)
    if value is not None:
        env["SWBP_TEST_TIMEOUT"] = value
    r = subprocess.run(["bash", str(SCRIPTS / "sandbox-run.sh"), "--", "true"], cwd=tmp_path,
                       capture_output=True, text=True, env=env)
    if passed is None:
        assert r.returncode == 2 and "whole seconds" in r.stderr
    else:
        assert r.returncode == 0 and f"--env SWBP_TEST_TIMEOUT={passed} " in r.stdout


# --- D-279: readiness after documentation commits ---------------------------

def write(repo, **files):
    for name, text in files.items():
        path = repo / name.replace("__", "/").replace("_md", ".md").replace("_py", ".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture
def ready(candidate):  # noqa: F811
    write(candidate, docs__guide_md="old\n", README_md="old\n", tasks__BACKLOG_md="old\n",
          src__item_py='"""See docs/guide.md."""\nx = {"tasks": 1}  # docs/ and README.md\n')
    commit(candidate, "docs exist")
    finish(candidate, observe(candidate))
    assert status(candidate) == "ready"
    return candidate


def test_documentation_commits_need_no_new_full_run(ready):
    write(ready, docs__guide_md="new\n", docs__deploy__v9_md="added\n", README_md="new\n",
          tasks__BACKLOG_md="new\n")
    commit(ready, "docs: one")
    (ready / "docs/guide.md").unlink()
    commit(ready, "docs: two")
    out = json.loads(run(ready, "show", "--json"))
    assert out["status"] == "ready" and out["current"] != out["finalized"]
    assert "docs/deploy/v9.md" in out["reason"] and "tasks/BACKLOG.md" in out["reason"]
    run(ready, "show", "--require-ready")


@pytest.mark.parametrize("change", [
    {"src__item_py": "x = 2\n"}, {"tests__test_new_py": "def test_n(): pass\n"},
    {"scripts__.approved__ERD_md": "changed\n"}, {"src__help_md": "shipped text\n"},
    {"requirements.txt": "pytest\nhttpx\n"}, {"tasks__plan.json": '{"tasks": [ ]}'},
])
def test_any_other_change_still_needs_one(ready, change):
    write(ready, docs__guide_md="new\n", **change)
    commit(ready, "docs: and more")
    assert status(ready) == "stale"


@pytest.mark.parametrize("reader", [
    'open("docs/guide.md")', 'Path("docs") / name', 'ROOT / "docs" / name', 'x = "guide.md"',
    'Path(".").rglob("*")', 'ROOT.glob("**/*")', 'glob("*.md")', 'os.walk(".")', 'run("git ls-files")',
])
def test_a_document_the_code_may_read_still_needs_one(candidate, reader):  # noqa: F811
    write(candidate, docs__guide_md="old\n", src__item_py=f"def f():\n    return {reader.split('x = ')[-1]}\n")
    commit(candidate, "reader")
    finish(candidate, observe(candidate))
    write(candidate, docs__guide_md="new\n")
    commit(candidate, "docs: guide")
    assert status(candidate) == "stale"


def files(repo, *versions):
    """Commit each version of the files in turn; the first one is verified."""
    for n, version in enumerate(versions):
        for name, text in version.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
        commit(repo, f"docs: {n}")
        if n == 0:
            finish(repo, observe(repo))
            assert status(repo) == "ready"


def test_code_under_docs_is_code(candidate):  # noqa: F811
    """The independent review's case: the app breaks and readiness said ready."""
    files(candidate, {"docs/helper.py": "VALUE = 1\n", "app.py": "from docs.helper import VALUE\n"},
          {"docs/helper.py": "OTHER = 1\n"})
    assert status(candidate) == "stale"


@pytest.mark.parametrize("name", [
    "docs/tool.py", "docs/a/conftest.py", "docs/build.sh", "docs/app.js", "docs/data.json", "docs/page.html",
    "docs/conf.yml", "docs/Makefile", "docs/test_examples.txt", "docs/logo.svg", "docs/guide.mdx",
    "docs/guide.MD", "docs/.env", "tasks/run.py", "tasks/deep/note.md", "notes.txt", "src/guide.md"])
def test_only_markdown_is_documentation(candidate, name):  # noqa: F811
    files(candidate, {name: "one\n"}, {name: "two\n"})
    assert status(candidate) == "stale"


HELPER = "from pathlib import Path\ndef get(n):\n    return (Path(__file__).parent / n).read_text()\n"


@pytest.mark.parametrize("others", [
    {"docs/helper.py": HELPER, "app.py": "from docs.helper import get\n"},
    {"docs/helper.py": HELPER, "app.py": "import json, docs.helper\n"},
    {"docs/helper.py": HELPER, "app.py": "m = __import__('docs.helper')\n"},
    {"docs/helper.py": "T = open('guide.md').read()\n"},
    {"app.py": "def f(n):\n    return open(f'docs/{n}.txt')\n"},
    {"app.py": "def f(n):\n    return open('../docs/g' + n)\n"},
    {"app.py": "def f(d, n):\n    return open(f'{d}/{n}.md')\n"},
    {"app.py": 'def f():\n    """\n    >>> open("docs/guide.md").read()\n    """\n'},
    {"app.py": "def f(d):\n    return list(d.rglob('*'))\n"},
    {"app.js": "const f = n => fetch(`docs/${n}`)\n"},
    {"mkdocs.yml": "site_name: x\n"}, {"docs/.nojekyll": ""}])
def test_a_hidden_way_to_read_a_document_still_needs_one(candidate, others):  # noqa: F811
    files(candidate, {"docs/guide.md": "one\n", **others}, {"docs/guide.md": "two\n"})
    assert status(candidate) == "stale"


@pytest.mark.parametrize("target", ["../docs/guide.md", "../docs"])
def test_a_link_from_the_code_to_a_document_still_needs_one(candidate, target):  # noqa: F811
    (candidate / "src").mkdir()
    (candidate / "src/help").symlink_to(target)
    files(candidate, {"docs/guide.md": "one\n"}, {"docs/guide.md": "two\n"})
    assert status(candidate) == "stale"


def test_ordinary_mentions_do_not_cost_a_run(candidate):  # noqa: F811
    """Another file in the folder, a Markdown link, a CSS class, a comment."""
    (candidate / "AGENTS.md").symlink_to("CLAUDE.md")
    files(candidate, {"docs/guide.md": "one\n", "docs/mock.html": "<p>", "CLAUDE.md": "one\n",
                      "app.js": "// see docs/mock.html.\n", "app.css": ".bubble .md p { margin: 0 }\n",
                      "app.py": "x = {'tasks': 1}  # docs/guide.md\nfor f in d.rglob('*.py'):\n    pass\n"},
          {"docs/guide.md": "two\n", "CLAUDE.md": "two\n"})
    assert status(candidate) == "ready"


def test_a_changed_builder_still_needs_one(candidate, tmp_path_factory):  # noqa: F811
    """Without an app pin only the recorded identity can notice either change."""
    (candidate / ".swbp").unlink()
    files(candidate, {"docs/guide.md": "one\n"}, {"docs/guide.md": "two\n"})
    assert status(candidate) == "ready" and status(candidate, plane="b" * 40) == "stale"
    plane = tmp_path_factory.mktemp("plane")
    shutil.copytree(SCRIPTS, plane / "scripts", ignore=shutil.ignore_patterns(".approved", "selftest", "__pycache__"))
    for recipe, expected in (((SCRIPTS.parent / "Containerfile").read_text(), "ready"), ("FROM other\n", "stale")):
        (plane / "Containerfile").write_text(recipe)
        out = subprocess.run([sys.executable, str(plane / "scripts/readiness.py"), "show", "--json"], cwd=candidate,
                             capture_output=True, text=True, env={**os.environ, "SWBP_PLANE_SHA": PLANE}).stdout
        assert json.loads(out)["status"] == expected


def test_a_published_docs_site_a_link_and_a_move_out_of_src_still_need_one(ready):
    before = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ready, text=True).strip()

    def again():
        found = status(ready)
        subprocess.run(["git", "reset", "-q", "--hard", before], cwd=ready, check=True)
        assert status(ready) == "ready"
        return found

    write(ready, **{"docs__index.html": "<h1>product</h1>"})
    commit(ready, "docs: site")
    assert again() == "stale"
    (ready / "docs/link.md").symlink_to("../src/item.py")
    commit(ready, "docs: link")
    assert again() == "stale"
    (ready / "src/item.py").rename(ready / "docs/item.py")
    commit(ready, "docs: move")
    assert again() == "stale"


def test_documentation_does_not_hide_an_unready_result(candidate):  # noqa: F811
    for outcome, rc, expected in (("failed", 1, "investigate"), ("skipped", 0, "investigate")):
        finish(candidate, observe(candidate, outcome=outcome, rc=rc))
        write(candidate, docs__guide_md=outcome)
        commit(candidate, "docs: guide")
        assert status(candidate) == expected


# --- D-279: a milestone verdict that is the whole suite ---------------------

def observe_scoped(repo, *extra, node=NODE + "[one]", outcome="passed", rc=0):
    key = run(repo, "begin", "scoped")
    (repo / ".cache").mkdir(exist_ok=True)
    (repo / ".cache/test-report.json").write_text(json.dumps({"exitcode": rc, "tests": [{
        "nodeid": node, "outcome": outcome, "setup": {"outcome": "passed"},
        "call": {"outcome": outcome}, "teardown": {"outcome": "passed"}}],
        "summary": {"total": 1, outcome: 1}}))
    run(repo, "observe", key, str(rc), str(rc), *extra)
    return key


def test_a_scoped_verdict_that_ran_everything_is_ready(candidate):  # noqa: F811
    """Everything v62: 8 mapped + 208 dependent tests were all 216 frozen
    tests, all passed, and readiness still asked for a full run."""
    finish(candidate, observe_scoped(candidate, "whole-suite"))
    assert status(candidate) == "ready"
    finish(candidate, observe_scoped(candidate))
    assert status(candidate) == "full-run-needed"


def test_a_scoped_verdict_is_not_judged_as_a_full_one(candidate):  # noqa: F811
    """Without the whole app's type check: no clean mark, no mutation probes."""
    write(candidate, **{"scripts__.approved__contracts.json": json.dumps({"critical_mutations": [
        {"file": "app.py", "find": "1", "replace": "2", "test": NODE + "[one]"}]})})
    commit(candidate, "critical test")
    observe_scoped(candidate)
    record = json.loads((candidate / ".measurement/readiness.json").read_text())["record"]
    assert record["clean"] is False and "mutations" not in record


def test_the_report_must_prove_the_whole_suite(candidate):  # noqa: F811
    with (candidate / "scripts/.approved/test-nodeids").open("a") as ids:
        ids.write("tests/test_app.py::test_other\n")
    commit(candidate, "two tests")
    finish(candidate, observe_scoped(candidate, "whole-suite"))
    assert status(candidate) == "full-run-needed"


def test_a_tolerated_skip_is_not_a_full_run(candidate):  # noqa: F811
    finish(candidate, observe_scoped(candidate, "whole-suite", outcome="skipped"))
    assert status(candidate) == "full-run-needed"


def scoped_verdict(repo, mapped, frozen, types="0", outcome="0"):
    """The shipped verdict block and its readiness call."""
    (repo / "tasks").mkdir(exist_ok=True)
    (repo / "scripts/.approved").mkdir(parents=True, exist_ok=True)
    (repo / "tasks/plan.json").write_text(json.dumps({"tasks": [{"id": "T1", "tests": mapped}]}))
    (repo / "scripts/.approved/test-nodeids").write_text("\n".join(frozen) + "\n")
    block = SOURCE[SOURCE.index("# BEGIN D-112 verdict scope"):SOURCE.index("# --- D-280: rechecks that waited")]
    script = f'''set -euo pipefail
FULL_SUITE_CHECK=0; PLANE_DIR=/nowhere; READINESS_KEY=k
check_budget() {{ :; }}
readiness_begin() {{ :; }}
run_tests() {{ echo "RUN $*"; TESTS_RC={outcome}; LAST_PYTEST_RC={outcome}; }}
types_only() {{ echo "TYPES $#"; return {types}; }}
python3() {{ case "$1" in */readiness.py) echo "OBSERVE $*" ;; *) command python3 "$@" ;; esac; }}
{block}'''
    r = subprocess.run(["bash", "-c", script], cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_a_scope_with_every_frozen_test_runs_as_the_full_suite(tmp_path):
    both = ["tests/a.py::test_a", "tests/b.py::test_b[x y]"]
    out = scoped_verdict(tmp_path, ["tests/a.py::test_a", "tests/b.py::test_b"], both)
    assert "RUN tests/\n" in out and "TYPES 0\n" in out and "k 0 0 whole-suite" in out
    # One test short, a failed type check, or a red run: exactly as before.
    out = scoped_verdict(tmp_path, both[:1], both)
    assert "RUN tests/a.py::test_a\n" in out and "TYPES" not in out and "whole-suite" not in out
    assert "k 0 0\n" in scoped_verdict(tmp_path, both, both, types="1")
    out = scoped_verdict(tmp_path, both, both, outcome="1")
    assert "TYPES" not in out and "k 1 1\n" in out


# --- D-280: rechecks of accepted files --------------------------------------

LOOP = SOURCE[SOURCE.index("# BEGIN D-299 machine faults"):SOURCE.index("# END D-299 machine faults")] + \
    SOURCE[SOURCE.index("# BEGIN D-280 shared rechecks"):SOURCE.index("# END D-280 shared rechecks")] + \
    SOURCE[SOURCE.index('RED_VERDICT_HEAD=""\nwhile :; do'):SOURCE.index("# --- D-77: flake triage")]
HARNESS = r'''
set -euo pipefail
STATE_DIR=.pipeline-state APPROVED=scripts/.approved ESC_DIR=.pipeline-state/esc FROZEN_V=2
TASK_STATE=$STATE_DIR/tasks; BRIEF_DIR=$STATE_DIR; LOG_DIR=$STATE_DIR
MAX_TASK_STRIKES=2 MAX_BRIEF_REVISIONS=1 FULL_SUITE_CHECK=${FULL:-0}
COMPLETION_LEDGER_TOOL="$PLANE_DIR/scripts/completion-ledger.py"
mkdir -p "$ESC_DIR"
counter() { [ -f "$TASK_STATE/$1.$2" ] && cat "$TASK_STATE/$1.$2" || echo 0; }
set_counter() { echo "$3" > "$TASK_STATE/$1.$2"; }
die() { echo "DIE $*"; exit 5; }
check_budget() { :; }
mark() { :; }
task_no_edit() { case " ${NO_EDIT_FILES:-} " in *" $2 "*) echo "1 frozen contracts.no_edit_files" ;; *) case " ${IMPLICIT_NO_EDIT_FILES:-} " in *" $2 "*) echo "1 not touched by delta v2" ;; *) echo 0 ;; esac ;; esac; }
task_attempt_brief() { echo brief; }
prefetch_launch() { :; }
module_gate() { echo "GATE $1"; }
prototype_gate() { :; }
js_pending_files() { :; }; js_gate() { echo "JS $1"; }
verify_frozen_modules() { :; }
finalize_batch() { [ -z "$(find "$ESC_DIR" -name bundle.md)" ] || { echo ESCALATED; exit 2; }; }
fail_attempt() { set_counter "$1" strikes $(( $(counter "$1" strikes) + 1 )); set_counter "$1" attempts $(( $(counter "$1" attempts) + 1 )); }
swbp_commit() { git add -- "$3"; git commit -qm "$2"; }
package_escalation() { mkdir -p "$ESC_DIR/$2"; : > "$ESC_DIR/$2/bundle.md"; }
repair_history() { :; }
consult_em() { DIAG_VERDICT=contract_or_test_wrong; DIAG_FILE=-; }
types_only() { echo "TYPES $MYPY_TASK_FILE"; }
run_coder() { echo "CODER $1"; CODER_RECEIPT=""; [ "${CODER_FIXES:-1}" = 1 ] && echo "good $4" > "$2" || echo "bad $4" > "$2"; }
smoke_gate() { [ -n "$1" ] || return 0; echo "SMOKE $1"; sh -c "$1" || { pass=0; evidence=smoke; task_catch=smoke-check; }; }
# tests/test_app.py passes while src/static/app.js says good, and so on. A test
# listed in FLAKY fails once more for each line of that file.
run_tests() {
  local ids=("$@") t name file; [ $# -gt 0 ] || ids=($(cat scripts/.approved/test-nodeids))
  [ "${ids[*]}" != tests/ ] || ids=($(cat scripts/.approved/test-nodeids))
  echo "RUN $(printf '%s\n' "${ids[@]}" | sed 's/.*::test_//' | tr '\n' ' ')"
  TESTS_RC=0 FAILING="" FAIL_DETAIL=""
  for t in "${ids[@]}"; do
    name=${t##*::test_}; case $name in app) file=app ;; sw*) file=sw ;; *) file=sync-*$name ;; esac
    if [ -n "${BAD_TEST:-}" ] && [ "$name" = "$BAD_TEST" ] && ! grep -q "good 2" src/static/$file.js; then
      TESTS_RC=1; FAILING="${FAILING:+$FAILING|}$t"; FAIL_DETAIL=why
    elif ! grep -q good src/static/$file.js || { [ "$name" = "${FLAKY:-}" ] && [ ! -f .pipeline-state/flaked ]; }; then
      [ "$name" != "${FLAKY:-}" ] || : > .pipeline-state/flaked
      TESTS_RC=1; FAILING="${FAILING:+$FAILING|}$t"; FAIL_DETAIL=why
    fi
  done
  LAST_PYTEST_RC=$TESTS_RC; [ -z "${NO_TESTS_RAN:-}" ] || [ "${#ids[@]}" = 1 ] || LAST_PYTEST_RC=-1
  rm -rf .cache; mkdir .cache   # the report says which tests ran, as pytest's does
  [ "$TESTS_RC" != 0 ] || [ "$LAST_PYTEST_RC" = -1 ] || python3 -c '
import json, sys
tests = [{"nodeid": i, "outcome": "passed", **{k: {"outcome": "passed"} for k in ("setup", "call", "teardown")}} for i in sys.argv[1:]]
json.dump({"exitcode": 0, "tests": tests, "summary": {"total": len(tests), "passed": len(tests)}}, open(".cache/test-report.json", "w"))' "${ids[@]}"
}
''' + "\n".join(_extract_shell_function(ORCHESTRATE, n) for n in ("clear_dependent_failures",)) + "\n" + \
    "\n".join(line for line in SOURCE.splitlines() if line.startswith(("tstat()", "set_tstat()"))) + "\n" + \
    LOOP + '\necho "END rc=$TESTS_RC failing=$FAILING"\n'
NAMES = {PAGE: "app", STORE: "keystore", CLIENT: "client", SW: "sw"}


@pytest.fixture
def milestone(app):  # noqa: F811
    """Spec v2 corrected sync-client.js (T3). The page, the key store and the
    service worker were accepted earlier and only need rechecking."""
    ids = {f: f"tests/test_{n}.py::test_{n}" for f, n in NAMES.items()}
    for file, node in ids.items():
        path, name = node.split("::")
        (app / path).write_text(f"def {name}():\n    pass\n")
        (app / file).parent.mkdir(parents=True, exist_ok=True)
        (app / file).write_text("good\n")
    approved = app / "scripts/.approved"
    (approved / "test-nodeids").write_text("\n".join(sorted(ids.values())) + "\n")
    delta = json.loads((approved / "DELTA-v2.json").read_text())
    delta["changed_files"], delta["changed_tests"] = [CLIENT], [ids[CLIENT]]
    (approved / "DELTA-v2.json").write_text(json.dumps(delta))
    (app / ".gitignore").write_text(".pipeline-state/\n.cache/\n")
    set_plan(app, app={"tests": [ids[PAGE]]}, sync_keystore={"tests": [ids[STORE]]},
             sync_client={"tests": [ids[CLIENT]]}, sw={"tests": [ids[SW]]})
    state = app / ".pipeline-state/tasks"
    state.mkdir(parents=True, exist_ok=True)
    _init_git(app)
    accept(app, "T1", PAGE), accept(app, "T2", STORE), accept(app, "T4", SW)
    return app


def accept(repo, task, file):
    state = repo / ".pipeline-state/tasks"
    (state / f"{task}.status").write_text("pending\n")
    (state / f"{task}.recheck").write_text("lock\n")
    digest = subprocess.check_output([sys.executable, str(SCRIPTS / "completion-ledger.py"),
                                      "digest", "--output", file], cwd=repo, text=True)
    (state / f"{task}.sha256").write_text(digest)


def edit(repo, file, text):
    (repo / file).write_text(text)
    commit(repo, "edit")


def build(repo, rc=0, **env):
    env = {**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "SWBP_PLANE_SHA": PLANE,
           "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json", **env}
    r = subprocess.run(["bash", "-c", HARNESS], cwd=repo, capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == rc, (r.stdout, r.stderr)
    return r.stdout


def runs(out):
    """The build's events in order: coder calls, and test runs as sorted names."""
    return [line if line.startswith("CODER") else " ".join(sorted(line.split()[1:]))
            for line in out.splitlines() if line.startswith(("CODER", "RUN"))]


def done(repo):
    return {p.stem for p in (repo / ".pipeline-state/tasks").glob("*.status") if p.read_text() == "done\n"}


def test_accepted_files_are_rechecked_together_before_the_coder(milestone):
    out = build(milestone)
    assert runs(out) == ["app keystore", "CODER T3", "client", "app client keystore sw"]
    assert out.count("GATE ") == 4 and "END rc=0" in out
    assert done(milestone) == {"T1", "T2", "T3", "T4"}
    assert not list((milestone / ".pipeline-state/tasks").glob("*.recheck"))
    r = subprocess.run([sys.executable, str(SCRIPTS / "completion-ledger.py"), "stale", "--task-state",
                        ".pipeline-state/tasks"], cwd=milestone, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == ""


def test_with_nothing_to_build_the_verdict_is_the_only_run(milestone):
    accept(milestone, "T3", CLIENT)
    delta = milestone / "scripts/.approved/DELTA-v2.json"
    delta.write_text(json.dumps({**json.loads(delta.read_text()), "changed_tests": []}))
    assert runs(build(milestone)) == ["app client keystore sw"]
    assert done(milestone) == {"T1", "T2", "T3", "T4"}


def test_a_verdict_that_ran_no_tests_accepts_no_waiting_file(milestone):
    accept(milestone, "T3", CLIENT)
    delta = milestone / "scripts/.approved/DELTA-v2.json"
    delta.write_text(json.dumps({**json.loads(delta.read_text()), "changed_tests": []}))
    assert runs(build(milestone, NO_TESTS_RAN="1")) == [
        "app client keystore sw", "app", "keystore", "client", "sw", "app client keystore sw"]


def test_a_broken_accepted_file_is_found_and_rebuilt_before_the_coder_goes_on(milestone):
    """As before: the file that no longer passes is named and repaired first."""
    edit(milestone, STORE, "bad\n")
    accept(milestone, "T2", STORE)
    assert runs(build(milestone)) == [
        "app keystore", "app", "keystore", "CODER T2", "keystore", "CODER T3", "client", "sw",
        "app client keystore sw"]


def test_a_red_verdict_names_the_waiting_file_and_judges_the_rebuilt_one(milestone):
    edit(milestone, SW, "bad\n")
    accept(milestone, "T4", SW)
    out = build(milestone)
    assert runs(out)[-5:] == ["app client keystore sw", "sw", "CODER T4", "sw", "app client keystore sw"]
    assert "END rc=0" in out


def test_a_red_verdict_is_not_retried_when_every_file_passes_alone(milestone):
    """One failure in the full run stays a red verdict for the flake rules."""
    out = build(milestone, FLAKY="sw")
    assert runs(out)[-2:] == ["app client keystore sw", "sw"]
    assert "END rc=1 failing=tests/test_app" not in out and "END rc=1 failing=tests/test_sw.py::test_sw" in out


def test_tests_this_freeze_changed_do_not_wait(milestone):
    """They are expected to fail until the file is recoded."""
    accept(milestone, "T3", CLIENT)
    edit(milestone, CLIENT, "bad\n")
    accept(milestone, "T3", CLIENT)
    assert runs(build(milestone))[:4] == ["app keystore", "client", "CODER T3", "client"]


def test_an_escalation_leaves_finished_rechecks_recorded(milestone):
    """The next freeze keeps only files whose recheck was completed."""
    # Give the service worker's recheck nothing to wait for but the page.
    plan = json.loads((milestone / "tasks/plan.json").read_text())
    tasks = {t["id"]: t for t in plan["tasks"]}
    tasks["T4"]["depends_on"], tasks["T3"]["depends_on"] = ["T1", "T2"], ["T1", "T4"]
    plan["tasks"] = [tasks[i] for i in ("T1", "T2", "T4", "T3")]
    (milestone / "tasks/plan.json").write_text(json.dumps(plan))
    commit(milestone, "plan")
    out = build(milestone, rc=2, CODER_FIXES="0")
    assert "ESCALATED" in out and runs(out)[0] == "app keystore sw"
    assert done(milestone) == {"T1", "T2", "T4"}


def test_an_unfinished_recheck_survives_a_killed_run(milestone):
    script = HARNESS.replace('check_budget() { :; }', 'check_budget() { [ "$1" != "task T3" ] || exit 9; }')
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent),
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    state = milestone / ".pipeline-state/tasks"
    assert r.returncode == 9 and "RUN" not in r.stdout
    assert (state / "T1.status").read_text() == "pending\n" and (state / "T1.recheck").exists()
    assert "END rc=0" in build(milestone)


def test_file_checks_still_run_for_each_file(milestone):
    contracts = milestone / "scripts/.approved/contracts.json"
    contracts.write_text(json.dumps({**json.loads(contracts.read_text()), "smoke_checks": {
        PAGE: f"grep -q good {PAGE}", STORE: f"grep -q better {STORE}"}}))
    commit(milestone, "smoke")
    out = build(milestone, rc=2)
    # The key store fails its own check, so it goes the ordinary way at once.
    assert out.count("SMOKE grep -q good") == 1 and runs(out)[:3] == ["keystore", "app", "CODER T2"]


def test_waiting_files_are_type_checked_before_the_verdict(tmp_path):
    """The verdict types only the files the milestone changed."""
    functions = "\n".join(_extract_shell_function(ORCHESTRATE, n) for n in ("deferred_types",))
    script = functions + '''
deferred_field() { printf 'src/a.py\\nsrc/page.js\\nsrc/b.py\\n'; }
types_only() { printf 'TYPES %s\\n' "$(tr '\\n' ' ' <<< "$MYPY_TASK_FILE")"; return 1; }
deferred_types || echo refused'''
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert r.stdout == "TYPES src/a.py src/b.py \nrefused\n"
    assert "if ! deferred_types; then recheck_alone; continue; fi" in LOOP


def test_types_only_leaves_the_verdict_alone(tmp_path):
    functions = "\n".join(_extract_shell_function(ORCHESTRATE, n) for n in ("run_tests", "types_only"))
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/sandbox-run.sh").write_text('#!/bin/sh\necho "$@" >> calls\necho "src/a.py:1: error: x"\nexit 1\n')
    (tmp_path / "scripts/sandbox-run.sh").chmod(0o755)
    (tmp_path / "src").mkdir()
    for name in ("a", "b"):
        (tmp_path / f"src/{name}.py").write_text("x = 1\n")
    script = "set -euo pipefail\nmark() { :; }\ndie() { echo DIE; exit 5; }\n" + functions + '''
PLANE_DIR=$PWD STATE_DIR=.state TESTS_RC=0 FAILING=keep FAIL_DETAIL=keep LAST_PYTEST_RC=0 READINESS_KEY=k READINESS_TRIES=1
MYPY_TASK_FILE=$'src/a.py\\nsrc/b.py' types_only group || echo red
echo "$TESTS_RC $FAILING $FAIL_DETAIL $LAST_PYTEST_RC $READINESS_TRIES"'''
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert r.stdout.splitlines()[-2:] == ["red", "0 keep keep 0 1"], (r.stdout, r.stderr)
    calls = (tmp_path / "calls").read_text()
    assert calls.count("\n") == 1 and calls.rstrip().endswith("src/a.py src/b.py")


# --- C1b: final edited task runs changed tests immediately, carried once ----

def _setup_final_edited(repo):
    """v231/v232 shape: final task T4 (sw.js) is edited and owns both a delta-
    changed test (test_sw_new) and an unchanged carried test (test_sw)."""
    changed_id = "tests/test_sw.py::test_sw_new"
    carried_id = "tests/test_sw.py::test_sw"
    (repo / "tests/test_sw.py").write_text("def test_sw():\n    pass\n\ndef test_sw_new():\n    pass\n")
    approved = repo / "scripts/.approved"
    ids = [line for line in (approved / "test-nodeids").read_text().splitlines() if line.strip()]
    ids.append(changed_id)
    (approved / "test-nodeids").write_text("\n".join(sorted(ids)) + "\n")
    delta = json.loads((approved / "DELTA-v2.json").read_text())
    delta["changed_files"] = [CLIENT, SW]
    delta["changed_tests"] = [delta["changed_tests"][0], changed_id]
    (approved / "DELTA-v2.json").write_text(json.dumps(delta))
    plan = json.loads((repo / "tasks/plan.json").read_text())
    for t in plan["tasks"]:
        if t["id"] == "T4":
            t["tests"] = [carried_id, changed_id]
    (repo / "tasks/plan.json").write_text(json.dumps(plan))
    commit(repo, "final edited task with changed + carried tests")
    state = repo / ".pipeline-state/tasks"
    (state / "T4.status").write_text("pending\n")
    for ext in ("recheck", "sha256", "accepted", "fp", "untested"):
        (state / f"T4.{ext}").unlink(missing_ok=True)


def test_c1b_final_edited_task_runs_changed_then_carried_once_in_verdict(milestone):
    """v231 shape: final edited task runs only its changed test per-task, then
    verifies its carried unchanged test once inside the full verdict."""
    _setup_final_edited(milestone)
    out = build(milestone, FULL="1")
    assert runs(out) == [
        "app keystore", "CODER T3", "client",
        "CODER T4", "sw_new",
        "app client keystore sw sw_new",
    ]
    assert "END rc=0" in out and done(milestone) == {"T1", "T2", "T3", "T4"}
    accepted = json.loads((milestone / ".pipeline-state/tasks/T4.accepted").read_text())
    assert accepted["how"] == "ran" and accepted["tests"] == 2
    assert not (milestone / ".pipeline-state/tasks/T4.untested").exists()


def test_c1b_final_edited_task_changed_test_fails_fast_before_verdict(milestone):
    """A broken changed test on the final edited task fails immediately without
    running the full suite, and retries normally."""
    _setup_final_edited(milestone)
    out = build(milestone, FULL="1", BAD_TEST="sw_new")
    assert runs(out) == [
        "app keystore", "CODER T3", "client",
        "CODER T4", "sw_new",
        "CODER T4", "sw_new",
        "app client keystore sw sw_new",
    ]
    assert "END rc=0" in out and done(milestone) == {"T1", "T2", "T3", "T4"}


def test_c1b_final_edited_task_carried_failure_in_verdict_routes_to_coder_retry(milestone):
    """When attempt 1 passes its changed test but breaks a carried test in the
    verdict, recheck_alone routes to T4's normal coder retry — not SPEC DRIFT."""
    _setup_final_edited(milestone)
    out = build(milestone, FULL="1", BAD_TEST="sw")
    assert runs(out) == [
        "app keystore", "CODER T3", "client",
        "CODER T4", "sw_new",
        "app client keystore sw sw_new",
        "sw sw_new",
        "CODER T4", "sw sw_new",
        "app client keystore sw sw_new",
    ]
    assert "END rc=0" in out and done(milestone) == {"T1", "T2", "T3", "T4"}


def test_c1b_final_edited_task_preserves_strike_limit_on_persistent_carried_failure(milestone):
    """A persistent carried failure after a fast-fail strike 1 still hits
    MAX_TASK_STRIKES=2 and escalates instead of granting extra retries."""
    _setup_final_edited(milestone)
    script = HARNESS.replace(
        'if [ -n "${BAD_TEST:-}" ] && [ "$name" = "$BAD_TEST" ] && ! grep -q "good 2" src/static/$file.js; then',
        'if { [ "$name" = "sw_new" ] && ! grep -q "good 2" src/static/$file.js; } || [ "$name" = "sw" ]; then',
    )
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"}, timeout=60)
    assert r.returncode == 2 and "ESCALATED" in r.stdout
    assert r.stdout.count("CODER T4") == 2 and "T4" not in done(milestone)


def test_c1b_final_edited_task_unrelated_verdict_failure_does_not_recode(milestone):
    """When the verdict fails on an unrelated test/flake while T4 is deferred,
    T4 passes recheck_alone without a second coder call and preserves the red verdict."""
    _setup_final_edited(milestone)
    state = milestone / ".pipeline-state/tasks"
    (state / "T1.status").write_text("done\n")
    (state / "T1.recheck").unlink(missing_ok=True)
    fp = subprocess.check_output([sys.executable, str(SCRIPTS / "validate-plan.py"),
                                  "--task", "T1", "--field", "fingerprint"], cwd=milestone, text=True)
    (state / "T1.fp").write_text(fp)
    out = build(milestone, FULL="1", FLAKY="app")
    assert runs(out) == [
        "keystore", "CODER T3", "client",
        "CODER T4", "sw_new",
        "app client keystore sw sw_new",
        "sw sw_new",
    ]
    assert out.count("CODER T4") == 1
    assert "END rc=1 failing=tests/test_app.py::test_app" in out


def test_c1b_final_edited_task_survives_interrupted_verdict_without_recoding(milestone):
    """If killed during the verdict after C1b deferral, T4 stays pending with
    .untested (and WITHOUT overwriting .sha256) so resume verifies the committed
    edit instead of calling the coder again."""
    _setup_final_edited(milestone)
    script = HARNESS.replace('check_budget() { :; }',
                             'check_budget() { [ "$1" != "feature verdict" ] || exit 9; }')
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    state = milestone / ".pipeline-state/tasks"
    assert r.returncode == 9 and (state / "T4.status").read_text() == "pending\n"
    assert (state / "T4.untested").exists() and not (state / "T4.sha256").exists()
    out = build(milestone, FULL="1")
    assert "CODER T4" not in out and "END rc=0" in out
    assert done(milestone) == {"T1", "T2", "T3", "T4"}


def test_c1b_missing_or_all_changed_delta_fails_closed_to_full_acceptance(milestone):
    """An unreadable delta fails closed in final_changed_tests, and when every
    mapped test is changed nothing is deferred."""
    _setup_final_edited(milestone)
    fn = _extract_shell_function(ORCHESTRATE, "final_changed_tests")
    r = subprocess.run(["bash", "-c", f"set -euo pipefail\n{fn}\n"
                        "SWBP_ACTIVE_DELTA_FILES=scripts/.approved/NO-SUCH.json "
                        "final_changed_tests tests/test_sw.py::test_sw"],
                       cwd=milestone, capture_output=True, text=True)
    assert r.returncode != 0
    delta_path = milestone / "scripts/.approved/DELTA-v2.json"
    delta = json.loads(delta_path.read_text())
    delta["changed_tests"].append("tests/test_sw.py::test_sw")
    delta_path.write_text(json.dumps(delta))
    commit(milestone, "all T4 tests changed")
    out = build(milestone, FULL="1")
    assert runs(out) == [
        "app keystore", "CODER T3", "client",
        "CODER T4", "sw sw_new",
        "app client keystore sw sw_new",
    ]
    assert "END rc=0" in out


def test_c1b_scoped_verdict_defers_and_routes_carried_failure_safely(milestone):
    """Under a scoped verdict (FULL=0), VERDICT_IDS covers every mapped test:
    C1b runs carried tests once when green and routes carried failures to coder retry."""
    _setup_final_edited(milestone)
    out = build(milestone, FULL="0")
    assert runs(out) == [
        "app keystore", "CODER T3", "client",
        "CODER T4", "sw_new",
        "app client keystore sw sw_new",
    ]
    assert "END rc=0" in out and done(milestone) == {"T1", "T2", "T3", "T4"}
    state = milestone / ".pipeline-state/tasks"
    (state / "T4.status").write_text("pending\n")
    for ext in ("recheck", "sha256", "accepted", "fp", "untested"):
        (state / f"T4.{ext}").unlink(missing_ok=True)
    out_red = build(milestone, FULL="0", BAD_TEST="sw")
    assert runs(out_red)[-4:] == ["app client keystore sw sw_new", "sw sw_new", "CODER T4", "sw sw_new"] or (
        "CODER T4" in out_red and "END rc=0" in out_red and out_red.count("CODER T4") == 2
    )
    assert done(milestone) == {"T1", "T2", "T3", "T4"}


def test_c1b_escalation_preserves_prior_sha256_for_restore_rejected(milestone):
    """Regression: C1b must NOT overwrite prior .sha256 before acceptance, so
    completion-ledger.py restore-rejected can roll back a C1b task that fails a
    carried test in the verdict and escalates."""
    _setup_final_edited(milestone)
    state = milestone / ".pipeline-state/tasks"
    v1_digest = subprocess.check_output([sys.executable, str(SCRIPTS / "completion-ledger.py"),
                                         "digest", "--output", SW], cwd=milestone, text=True).strip()
    (state / "T4.sha256").write_text(v1_digest + "\n")
    script = HARNESS.replace(
        'swbp_commit() { git add -- "$3"; git commit -qm "$2"; }',
        'swbp_commit() { git add -- "$3"; git commit -qm "$(printf \'%s\\n\\nSwbp-Role: coder\\nSwbp-Task: %s\' "$2" "$id")"; }',
    ).replace(
        'fail_attempt() { set_counter "$1" strikes $(( $(counter "$1" strikes) + 1 )); set_counter "$1" attempts $(( $(counter "$1" attempts) + 1 )); }',
        'fail_attempt() { set_counter "$1" strikes $(( $(counter "$1" strikes) + 1 )); set_counter "$1" attempts $(( $(counter "$1" attempts) + 1 )); '
        'python3 "$COMPLETION_LEDGER_TOOL" digest --output "$5" > "$TASK_STATE/$1.lasthash"; }',
    ).replace(
        'if [ -n "${BAD_TEST:-}" ] && [ "$name" = "$BAD_TEST" ] && ! grep -q "good 2" src/static/$file.js; then',
        'if [ "$name" = "sw" ]; then',
    )
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"}, timeout=60)
    assert r.returncode == 2 and "ESCALATED" in r.stdout, (r.stdout, r.stderr)
    assert (state / "T4.sha256").read_text().strip() == v1_digest
    rest = subprocess.run([sys.executable, str(SCRIPTS / "completion-ledger.py"), "restore-rejected",
                           "--plan", "tasks/plan.json", "--task-state", ".pipeline-state/tasks",
                           "--output", "T4"], cwd=milestone, capture_output=True, text=True)
    assert rest.returncode == 0 and rest.stdout.strip() == SW, (rest.stdout, rest.stderr)
    assert (milestone / SW).read_text() == "good\n"


def test_c1b_rejects_file_mutated_before_verdict_accept_without_touching_sha256(milestone):
    """If the C1b-deferred file mutates on disk before accept_deferred, it dies
    fail-closed without overwriting the prior .sha256."""
    _setup_final_edited(milestone)
    state = milestone / ".pipeline-state/tasks"
    v1_digest = subprocess.check_output([sys.executable, str(SCRIPTS / "completion-ledger.py"),
                                         "digest", "--output", SW], cwd=milestone, text=True).strip()
    (state / "T4.sha256").write_text(v1_digest + "\n")
    script = HARNESS.replace(
        'LAST_PYTEST_RC=$TESTS_RC;',
        f'if [ "${{#ids[@]}}" = 5 ]; then echo "tampered" > {SW}; fi; LAST_PYTEST_RC=$TESTS_RC;',
    )
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"}, timeout=60)
    assert r.returncode == 5 and "output changed during acceptance" in r.stdout
    assert (state / "T4.sha256").read_text().strip() == v1_digest


def test_the_verdict_must_have_run_the_waiting_tests():
    function = _extract_shell_function(ORCHESTRATE, "verdict_covers_deferred")

    def covers(args, last="0"):
        script = f"deferred_field() {{ printf 't::a\\nt::b\\n'; }}\nLAST_PYTEST_RC={last}\n{function}\n" \
                 f"VERDICT_RUN_ARGS=({args})\nverdict_covers_deferred"
        return subprocess.run(["bash", "-c", script]).returncode == 0

    assert covers("t::b t::a t::c") and covers("tests/") and covers("")
    assert not covers("t::a") and not covers("t::a t::bb")
    assert not covers("", last="-1")         # no test ran at all


# --- C1a: unchanged no-edit final tasks defer into the verdict --------------

def _reset_no_edit(repo, *tasks):
    """Freshly reset no-edit tasks have no .recheck or .sha256 stamp yet."""
    state = repo / ".pipeline-state/tasks"
    for t in tasks:
        (state / f"{t}.status").write_text("pending\n")
        for ext in ("recheck", "sha256", "accepted", "fp"):
            (state / f"{t}.{ext}").unlink(missing_ok=True)


def test_c1a_no_edit_final_task_runs_once_in_verdict(milestone):
    """Job 76 shape: final no-edit task has no .recheck stamp yet, yet defers
    into the verdict so its tests run once instead of twice."""
    _reset_no_edit(milestone, "T4")
    out = build(milestone, FULL="1", NO_EDIT_FILES=SW)
    assert runs(out) == ["app keystore", "CODER T3", "client", "app client keystore sw"]
    assert "CODER T4" not in out and "END rc=0" in out
    assert done(milestone) == {"T1", "T2", "T3", "T4"}
    accepted = json.loads((milestone / ".pipeline-state/tasks/T4.accepted").read_text())
    assert accepted["how"] == "ran" and accepted["tests"] == 1
    assert not (milestone / ".pipeline-state/tasks/T4.recheck").exists()


def test_c1a_non_final_no_edit_task_runs_before_editable_work(milestone):
    """A no-edit task before editable work does not wait past the coder."""
    _reset_no_edit(milestone, "T1", "T2", "T4")
    out = build(milestone, FULL="1", NO_EDIT_FILES=f"{PAGE} {STORE} {SW}")
    assert runs(out) == ["app", "keystore", "CODER T3", "client", "app client keystore sw"]
    assert "CODER T1" not in out and "CODER T2" not in out and "CODER T4" not in out


def test_c1a_no_edit_final_task_red_verdict_falls_back_and_escalates(milestone):
    """When a deferred no-edit final task fails in the verdict, it falls back
    to individual acceptance without invoking the coder and escalates cleanly."""
    edit(milestone, SW, "bad\n")
    _reset_no_edit(milestone, "T4")
    out = build(milestone, rc=2, FULL="1", NO_EDIT_FILES=SW)
    assert "CODER T4" not in out and "ESCALATED" in out
    assert runs(out)[-3:] == ["app client keystore sw", "sw", "sw"]
    assert "T4" not in done(milestone)


def test_c1a_no_edit_final_task_survives_interrupted_verdict(milestone):
    """A kill during the verdict leaves the deferred no-edit task pending
    WITHOUT writing .recheck or .sha256 (so completion-ledger never treats an
    untested file as accepted), and a resumed run verifies it cleanly."""
    _reset_no_edit(milestone, "T4")
    (milestone / ".pipeline-state/spec_version").write_text("2\n")
    (milestone / ".pipeline-state/plan-validated.json").write_text(
        (milestone / "tasks/plan.json").read_text()
    )
    script = HARNESS.replace('check_budget() { :; }',
                             'check_budget() { [ "$1" != "feature verdict" ] || exit 9; }')
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "NO_EDIT_FILES": SW,
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    state = milestone / ".pipeline-state/tasks"
    assert r.returncode == 9
    assert (state / "T4.status").read_text() == "pending\n"
    assert not (state / "T4.recheck").exists() and not (state / "T4.sha256").exists()
    # completion-ledger must NOT treat T4 as accepted or reusable before tests ran (D-266/D-267)
    ev = subprocess.run([sys.executable, str(SCRIPTS / "completion-ledger.py"), "evidence",
                         "--plan", "tasks/plan.json", "--ledger", "missing.json",
                         "--spec-version", "2", "--checkpoint", ".pipeline-state"],
                        cwd=milestone, capture_output=True, text=True, check=True)
    assert "\tT4\t" not in ev.stdout
    reu = subprocess.run([sys.executable, str(SCRIPTS / "completion-ledger.py"), "reusable",
                          "--plan", "tasks/plan.json", "--task-state", ".pipeline-state/tasks",
                          "--any-entry"], cwd=milestone, capture_output=True, text=True, check=True)
    assert "T4" not in reu.stdout.splitlines()
    out = build(milestone, FULL="1", NO_EDIT_FILES=SW)
    assert "END rc=0" in out and done(milestone) == {"T1", "T2", "T3", "T4"}


def test_c1a_no_edit_final_task_refuses_incomplete_verdict(milestone):
    """An incomplete verdict (no tests ran) must never accept a deferred no-edit task."""
    state = milestone / ".pipeline-state/tasks"
    accept(milestone, "T3", CLIENT)
    for t in ("T1", "T2", "T3"):
        (state / f"{t}.status").write_text("done\n")
        (state / f"{t}.recheck").unlink(missing_ok=True)
        fp = subprocess.check_output([sys.executable, str(SCRIPTS / "validate-plan.py"),
                                      "--task", t, "--field", "fingerprint"], cwd=milestone, text=True)
        (state / f"{t}.fp").write_text(fp)
    _reset_no_edit(milestone, "T4")
    out = build(milestone, FULL="1", NO_EDIT_FILES=SW, NO_TESTS_RAN="1")
    assert runs(out) == ["app client keystore sw", "sw", "app client keystore sw"]
    assert done(milestone) == {"T1", "T2", "T3", "T4"}


def test_c1a_no_edit_final_task_rejects_file_mutated_before_verdict_accept(milestone):
    """If the deferred no-edit file changes on disk before accept_deferred,
    Blueprint dies fail-closed rather than accepting unverified bytes."""
    _reset_no_edit(milestone, "T4")
    script = HARNESS.replace(
        'LAST_PYTEST_RC=$TESTS_RC;',
        f'if [ "${{#ids[@]}}" = 4 ]; then echo "tampered" > {SW}; fi; LAST_PYTEST_RC=$TESTS_RC;'
    )
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "NO_EDIT_FILES": SW,
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    assert r.returncode == 5 and "output changed during acceptance" in r.stdout


def test_c1a_smoke_check_fail_once_then_pass_preserves_failure_and_retry_accounting(milestone):
    """Regression: a deferred no-edit task whose smoke check fails once and
    passes on the next check must record the failure, increment strikes/attempts,
    and never run smoke_gate twice on the same attempt."""
    flaky_smoke = "test -f .pipeline-state/smoke-seen || { : > .pipeline-state/smoke-seen; exit 1; }"
    contracts = milestone / "scripts/.approved/contracts.json"
    contracts.write_text(json.dumps({**json.loads(contracts.read_text()),
                                     "smoke_checks": {SW: flaky_smoke}}))
    commit(milestone, "flaky smoke on T4")
    _reset_no_edit(milestone, "T4")
    out = build(milestone, FULL="1", NO_EDIT_FILES=SW)
    assert "task T4: FAIL — smoke" in out
    assert "task T4: PASS" in out and "END rc=0" in out
    assert out.count(f"SMOKE {flaky_smoke}") == 2
    assert (milestone / ".pipeline-state/tasks/T4.strikes").read_text().strip() == "1"
    assert (milestone / ".pipeline-state/tasks/T4.attempts").read_text().strip() == "1"
    assert done(milestone) == {"T1", "T2", "T3", "T4"}


def test_c1a_smoke_check_persistent_failure_escalates_normally(milestone):
    """A persistent smoke check failure on a deferred no-edit task still hits
    MAX_TASK_STRIKES=2 and escalates identically to main."""
    contracts = milestone / "scripts/.approved/contracts.json"
    contracts.write_text(json.dumps({**json.loads(contracts.read_text()),
                                     "smoke_checks": {SW: "false"}}))
    commit(milestone, "broken smoke on T4")
    _reset_no_edit(milestone, "T4")
    out = build(milestone, rc=2, FULL="1", NO_EDIT_FILES=SW)
    assert "ESCALATED" in out and "CODER T4" not in out
    assert out.count("SMOKE false") == 2
    assert (milestone / ".pipeline-state/tasks/T4.strikes").read_text().strip() == "2"
    assert (milestone / ".pipeline-state/tasks/T4.attempts").read_text().strip() == "2"
    assert "T4" not in done(milestone)


def test_c1a_implicit_delta_scoped_no_edit_is_not_deferred(milestone):
    """Only explicitly frozen contracts.no_edit_files defer under C1a; an
    implicitly classified 'not touched by delta' file runs in place."""
    _reset_no_edit(milestone, "T4")
    out = build(milestone, FULL="1", IMPLICIT_NO_EDIT_FILES=SW)
    assert runs(out) == ["app keystore", "CODER T3", "client", "sw", "app client keystore sw"]
    assert "CODER T4" not in out and done(milestone) == {"T1", "T2", "T3", "T4"}


def test_c1a_scoped_verdict_defers_and_falls_back_safely(milestone):
    """Under a scoped verdict (FULL=0), VERDICT_IDS covers every mapped test:
    C1a runs T4 once when green, and falls back to individual acceptance when red."""
    _reset_no_edit(milestone, "T4")
    out = build(milestone, FULL="0", NO_EDIT_FILES=SW)
    assert runs(out) == ["app keystore", "CODER T3", "client", "app client keystore sw"]
    assert done(milestone) == {"T1", "T2", "T3", "T4"}
    edit(milestone, SW, "bad\n")
    _reset_no_edit(milestone, "T4")
    out_red = build(milestone, rc=2, FULL="0", NO_EDIT_FILES=SW)
    assert "CODER T4" not in out_red and "ESCALATED" in out_red
    assert runs(out_red)[-3:] == ["app client keystore sw", "sw", "sw"]


def test_c1a_js_no_edit_recheck_rejects_invalid_changed_file(milestone):
    """Regression: a previously accepted no-edit JS file that changes on disk
    (D-245 stale recheck) must still run js_gate and die on invalid JS."""
    state = milestone / ".pipeline-state/tasks"
    for t, f in (("T1", PAGE), ("T2", STORE), ("T3", CLIENT), ("T4", SW)):
        accept(milestone, t, f)
        (state / f"{t}.status").write_text("done\n")
        (state / f"{t}.recheck").unlink(missing_ok=True)
        fp = subprocess.check_output([sys.executable, str(SCRIPTS / "validate-plan.py"),
                                      "--task", t, "--field", "fingerprint"], cwd=milestone, text=True)
        (state / f"{t}.fp").write_text(fp)
    # Tamper with previously accepted no-edit JS file -> stale_ids sets recheck=1
    edit(milestone, SW, "function broken( {\n")
    script = HARNESS.replace(
        'js_pending_files() { :; }; js_gate() { echo "JS $1"; }',
        'js_pending_files() { :; }; js_gate() { echo "JS $1"; '
        'grep -q "broken(" "$1" && { pass=0; task_catch="js-check"; evidence="js syntax error in $1"; } || true; }',
    )
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "NO_EDIT_FILES": SW,
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    assert r.returncode == 5, (r.stdout, r.stderr)
    assert f"JS {SW}" in r.stdout
    assert "No-edit task T4 requires TPM review: js syntax error" in r.stdout
    # 2. Explicit .recheck stamp on an invalid no-edit JS file must also fail js_gate
    accept(milestone, "T4", SW)
    r2 = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                        env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                             "NO_EDIT_FILES": SW,
                             "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    assert r2.returncode == 5 and f"JS {SW}" in r2.stdout
    assert "No-edit task T4 requires TPM review: js syntax error" in r2.stdout


def test_c1a_py_no_edit_recheck_rejects_invalid_changed_file(milestone):
    """Regression: a previously accepted no-edit Python file that changes on
    disk (D-245 stale recheck) must still run lint-changed (ruff) and die on
    invalid Python syntax."""
    py_file = "src/helper.py"
    py_test = "tests/test_helper.py::test_helper"
    (milestone / "src").mkdir(exist_ok=True)
    (milestone / py_file).write_text("def ok():\n    return 1\n")
    (milestone / "tests/test_helper.py").write_text("def test_helper():\n    pass\n")
    approved = milestone / "scripts/.approved"
    contracts = json.loads((approved / "contracts.json").read_text())
    contracts["files"] = [*contracts["files"], py_file]
    contracts["no_edit_files"] = [py_file]
    contracts["test_mapping"] = {**(contracts.get("test_mapping") or {}), py_test: py_file}
    (approved / "contracts.json").write_text(json.dumps(contracts))
    delta = json.loads((approved / "DELTA-v2.json").read_text())
    delta["inventory_files"] = [*delta.get("inventory_files", contracts["files"][:-1]), py_file]
    (approved / "DELTA-v2.json").write_text(json.dumps(delta))
    ids = (approved / "test-nodeids").read_text().splitlines()
    (approved / "test-nodeids").write_text("\n".join([*ids, py_test]) + "\n")
    plan = json.loads((milestone / "tasks/plan.json").read_text())
    plan["tasks"].append({"id": "T5", "file": py_file, "depends_on": ["T4"],
                          "brief": "Keep helper.", "contracts": [], "tests": [py_test]})
    (milestone / "tasks/plan.json").write_text(json.dumps(plan))
    commit(milestone, "add no-edit py task T5")
    state = milestone / ".pipeline-state/tasks"
    for t, f in (("T1", PAGE), ("T2", STORE), ("T3", CLIENT), ("T4", SW), ("T5", py_file)):
        accept(milestone, t, f)
        (state / f"{t}.status").write_text("done\n")
        (state / f"{t}.recheck").unlink(missing_ok=True)
        fp = subprocess.check_output([sys.executable, str(SCRIPTS / "validate-plan.py"),
                                      "--task", t, "--field", "fingerprint"], cwd=milestone, text=True)
        (state / f"{t}.fp").write_text(fp)
    # 1. Tamper with previously accepted no-edit Python file -> stale_ids sets recheck=1
    edit(milestone, py_file, "def broken(:\n    pass\n")
    out = build(milestone, rc=5, FULL="1", NO_EDIT_FILES=py_file)
    assert "No-edit task T5 requires TPM review: lint failed (D-74)" in out
    # 2. Explicit .recheck stamp on an invalid no-edit Python file must also fail lint
    accept(milestone, "T5", py_file)
    out2 = build(milestone, rc=5, FULL="1", NO_EDIT_FILES=py_file)
    assert "No-edit task T5 requires TPM review: lint failed (D-74)" in out2


def test_c1a_legacy_py_no_edit_survives_verdict_fallback_and_interrupt(milestone):
    """Regression: a fresh no-edit legacy Python file with a pre-existing ruff
    violation must NOT flip to recheck=1 (and crash on whole-file lint) when
    verdict fallback or interrupt occurs."""
    py_file = "src/legacy.py"
    py_test = "tests/test_legacy.py::test_legacy"
    (milestone / "src").mkdir(exist_ok=True)
    (milestone / py_file).write_text("import os\nVALUE = 1\n")  # F401 unused import
    (milestone / "tests/test_legacy.py").write_text("def test_legacy():\n    pass\n")
    approved = milestone / "scripts/.approved"
    contracts = json.loads((approved / "contracts.json").read_text())
    contracts["files"] = [*contracts["files"], py_file]
    contracts["no_edit_files"] = [py_file]
    contracts["test_mapping"] = {**(contracts.get("test_mapping") or {}), py_test: py_file}
    (approved / "contracts.json").write_text(json.dumps(contracts))
    delta = json.loads((approved / "DELTA-v2.json").read_text())
    delta["inventory_files"] = [*delta.get("inventory_files", contracts["files"][:-1]), py_file]
    (approved / "DELTA-v2.json").write_text(json.dumps(delta))
    ids = (approved / "test-nodeids").read_text().splitlines()
    (approved / "test-nodeids").write_text("\n".join([*ids, py_test]) + "\n")
    plan = json.loads((milestone / "tasks/plan.json").read_text())
    plan["tasks"].append({"id": "T5", "file": py_file, "depends_on": ["T4"],
                          "brief": "Keep legacy.", "contracts": [], "tests": [py_test]})
    (milestone / "tasks/plan.json").write_text(json.dumps(plan))
    commit(milestone, "add legacy no-edit py task T5")
    state = milestone / ".pipeline-state/tasks"
    for t, f in (("T1", PAGE), ("T2", STORE), ("T3", CLIENT), ("T4", SW)):
        accept(milestone, t, f)
        (state / f"{t}.status").write_text("done\n")
        (state / f"{t}.recheck").unlink(missing_ok=True)
        fp = subprocess.check_output([sys.executable, str(SCRIPTS / "validate-plan.py"),
                                      "--task", t, "--field", "fingerprint"], cwd=milestone, text=True)
        (state / f"{t}.fp").write_text(fp)
    _reset_no_edit(milestone, "T5")
    # 1. Unrelated verdict flake triggers recheck_alone; T5 must stay recheck=0 and pass
    script = HARNESS.replace(
        'case $name in app) file=app ;; ',
        'case $name in legacy) continue ;; app) file=app ;; ',
    )
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "NO_EDIT_FILES": py_file, "FLAKY": "app",
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    assert r.returncode == 0 and "lint failed (D-74)" not in r.stdout, (r.stdout, r.stderr)
    assert "T5" in done(milestone) and "END rc=1 failing=tests/test_app.py::test_app" in r.stdout
    # 2. Interrupt during verdict then resume must also succeed without crashing on legacy ruff
    _reset_no_edit(milestone, "T5")
    (milestone / ".pipeline-state/flaked").unlink(missing_ok=True)
    kill_script = script.replace('check_budget() { :; }',
                                 'check_budget() { [ "$1" != "feature verdict" ] || exit 9; }')
    r_kill = subprocess.run(["bash", "-c", kill_script], cwd=milestone, capture_output=True, text=True,
                            env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                                 "NO_EDIT_FILES": py_file,
                                 "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    assert r_kill.returncode == 9 and not (state / "T5.recheck").exists()
    r_res = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                           env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                                "NO_EDIT_FILES": py_file,
                                "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    assert r_res.returncode == 0 and "END rc=0" in r_res.stdout and "T5" in done(milestone)


def test_c1a_smoke_container_stop_does_not_write_recheck_stamp(milestone):
    """Regression: a container_stop (exit 125) during smoke_gate on a C1a
    no-edit task must NOT write a spurious .recheck stamp via keep_marks."""
    contracts = milestone / "scripts/.approved/contracts.json"
    contracts.write_text(json.dumps({**json.loads(contracts.read_text()),
                                     "smoke_checks": {SW: "true"}}))
    commit(milestone, "smoke on T4")
    _reset_no_edit(milestone, "T4")
    script = HARNESS.replace(
        'smoke_gate() { [ -n "$1" ] || return 0; echo "SMOKE $1"; sh -c "$1" || { pass=0; evidence=smoke; task_catch=smoke-check; }; }',
        'write_state() { :; }\nsmoke_gate() { [ -n "$1" ] || return 0; container_stop "the smoke check" "podman down"; }',
    )
    r = subprocess.run(["bash", "-c", script], cwd=milestone, capture_output=True, text=True,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "FULL": "1",
                            "NO_EDIT_FILES": SW,
                            "SWBP_ACTIVE_DELTA_FILES": "scripts/.approved/DELTA-v2.json"})
    state = milestone / ".pipeline-state/tasks"
    assert r.returncode == 5 and "machine fault" in r.stdout
    assert not (state / "T4.recheck").exists() and not (state / "T4.sha256").exists()


@pytest.mark.parametrize("edited", [False, True])
def test_deferred_history_needs_actual_passing_evidence(milestone, monkeypatch, edited):
    """A green status without T4's test record must preserve its repair history."""
    if edited:
        _setup_final_edited(milestone)
    else:
        _reset_no_edit(milestone, "T4")
    history = milestone / ".pipeline-state/repair-history.json"
    prior = {SW: {"tests/test_sw.py::test_sw": {"versions": [1]}}}
    history.write_text(json.dumps(prior))
    script = HARNESS.replace("repair_history() { :; }", _extract_shell_function(ORCHESTRATE, "repair_history"))
    script = script.replace("for i in sys.argv[1:]]", 'for i in sys.argv[1:] if not i.endswith("::test_sw")]')
    monkeypatch.setitem(build.__globals__, "HARNESS", script)
    out = build(milestone, rc=5, FULL="1", NO_EDIT_FILES="" if edited else SW)
    assert "task T4 has no proof" in out and "T4" not in done(milestone)
    assert json.loads(history.read_text()) == prior


def test_deferral_considers_each_active_freeze(tmp_path):
    """The middle freeze changes one test family. Missing evidence disallows deferral."""
    paths = [tmp_path / f"DELTA-v{i}.json" for i in (1, 2, 3)]
    for index, path in enumerate(paths):
        path.write_text(json.dumps({"changed_tests": ["t.py::test_a[x]"] if index == 1 else []}))
    env = {**os.environ, "SWBP_ACTIVE_DELTA_FILES": "".join(f"{p}\n" for p in paths)}
    funcs = "\n".join(_extract_shell_function(ORCHESTRATE, name)
                      for name in ("recheck_can_wait", "final_changed_tests"))
    script = f"""set -euo pipefail
{funcs}
APPROVED="$PWD" FROZEN_V=3 DEFER_RECHECKS=1 ceiling="" strikes=0
mapped=('t.py::test_a' 't.py::test_b')
if recheck_can_wait; then exit 9; fi
final_changed_tests "${{mapped[@]}}"
"""
    result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout == "t.py::test_a\n", result
    paths[1].unlink()
    result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and not result.stdout, result
