"""The checks around a build, each in a real one (D-291).

Every planted fault in docs/mutation/build-guards.tsv must turn a test red.
Eight of them did not: the checks worked, and nothing would have noticed if
they had stopped working.
"""
import os
import re
import subprocess

import pytest

from lifecycle import APP, MAIN, PAGE, STORE, SW, commit_all, edit, git, new_file
from selftest_gates import SCRIPTS
from selftest_lifecycle import (BASE, SECOND, STUCK, case, freeze_second, ok,  # noqa: F401
                                released, shared, stop_on_store, vm, vm_build)

import failure_class

MUTATIONS = SCRIPTS.parent / "docs/mutation"


def second_replies():
    return {f: [edit(*change)] for f, change in SECOND.items()}


def refused(app, message):
    """The build stopped before it planned or asked a model for anything."""
    head = git(app.repo, "rev-parse", "HEAD")
    stopped = app.build()
    assert stopped.returncode == 1 and message in stopped.stdout + stopped.stderr, stopped.stdout + stopped.stderr
    assert "=== Phase: plan ===" not in stopped.stdout
    assert git(app.repo, "rev-parse", "HEAD") == head and app.models.log == []


def test_a_build_does_not_start_on_unsaved_work(released):  # noqa: F811
    app = released
    freeze_second(app)
    page = app.repo / PAGE
    before = page.read_text()
    page.write_text(before + "<!-- mine -->")
    refused(app, "working tree not clean")
    assert page.read_text().endswith("<!-- mine -->")
    page.write_text(before)
    app.models.coder = second_replies()
    ok(app.build())


def test_a_build_does_not_start_beside_a_specification_not_applied(released):  # noqa: F811
    app = released
    freeze_second(app)
    app.stage([STORE], {STORE: "Later."})
    refused(app, "staged-but-uninstalled delta")


def test_a_build_does_not_start_on_an_altered_specification(released):  # noqa: F811
    app = released
    freeze_second(app)
    contracts = app.repo / "scripts/.approved/contracts.json"
    contracts.write_text(contracts.read_text().replace("grep -q two", "grep -q one"))
    commit_all(app.repo, "a smaller promise")
    refused(app, "GATE FAIL")


def test_a_planner_that_writes_files_stops_the_build(released):  # noqa: F811
    """The planner may only answer. Whatever changes a file meanwhile is refused."""
    app = released
    freeze_second(app)

    def write_and_answer():
        (app.repo / SW).write_text("// written by the planner\n")
        return STUCK
    app.models.em = [write_and_answer]
    stopped = app.build()
    assert stopped.returncode == 1 and "EM lane/integrity gate failed" in stopped.stderr, stopped.stdout + stopped.stderr
    assert app.models.calls()[-1] == "em"


def test_a_python_file_with_a_new_lint_fault_goes_back_to_the_coder(released):  # noqa: F811
    app = released
    app.stage([MAIN], {MAIN: "Add the version."}, pins={"tests/test_main.py::test_version": MAIN},
              tests={"test_main.py": "from src.main import VERSION\n\n\ndef test_version() -> None:\n"
                                     "    assert VERSION == 2\n"},
              remove={"test_mapping": ["tests/test_page.py::test_page_loads_the_app",
                                       "tests/test_page.py::test_store_saves"], "smoke_checks": [APP, SW]},
              entry_points=["src.main:VERSION"])
    ok(app.freeze())
    app.models.coder = {MAIN: [new_file(MAIN, "import os\n\nVERSION = 2 if missing else 2"),
                               edit("VERSION = 2 if missing else 2", "VERSION = 2")]}
    out = ok(app.build()).stdout
    assert "task T1: FAIL — lint failed (D-74)" in out and app.models.calls().count(MAIN) == 2
    # D-304: the unused import beside it was removed without an attempt.
    assert "tidied by the shell (D-304)" in out and "import os" not in (app.repo / MAIN).read_text()


def test_cancelling_keeps_unsaved_work_and_a_new_start_rebuilds_everything(released):  # noqa: F811
    app = released
    freeze_second(app)
    stop_on_store(app)
    draft = app.repo / PAGE
    kept = draft.read_text()
    draft.write_text(kept + "<!-- mine -->")
    kept_out = app.swbp("cancel")
    assert kept_out.returncode and "preserve or commit local edits" in kept_out.stdout + kept_out.stderr
    assert draft.read_text().endswith("<!-- mine -->")
    draft.write_text(kept)
    assert "committed work retained" in ok(app.swbp("cancel")).stdout
    blocked = app.build()
    assert blocked.returncode and "refreeze before starting" in blocked.stdout + blocked.stderr
    app.stage(SECOND, {f: f"Change {f}." for f in SECOND}, pins={
        "tests/test_page.py::test_cache_is_new": SW, "tests/test_page.py::test_page_loads_the_app": PAGE,
        "tests/test_page.py::test_store_saves": STORE},
        tests={"test_page.py": BASE + case("cache_is_new", "sw.js", "release 2")},
        smoke_checks={APP: "grep -q two src/static/app.js"})
    ok(app.freeze())
    assert "SWBP_REBUILD_FROM_SCRATCH=1" in app.build().stderr         # a full rebuild is asked for by name
    app.models.em = []
    app.models.coder = {**second_replies(), STORE: [edit("return (task);", "return { task }; // save(task)")]}
    ok(app.build(SWBP_REBUILD_FROM_SCRATCH="1"))
    assert app.subjects()[0].startswith("[success] spec v3")


def test_commits_from_a_copy_vm_sync_did_not_start_land_through_an_ordinary_run(released):  # noqa: F811
    """What scripts/vm_recover.py was for (D-286, removed by D-291): no second
    way in. The commits are replayed in a run, tested there, and landed."""
    app = released
    freeze_second(app)
    copy = app.root / "copy"
    subprocess.run(["git", "clone", "-q", str(app.repo), str(copy)], check=True)
    git(copy, "config", "user.email", "sim@example.invalid")
    git(copy, "config", "user.name", "sim")
    (copy / PAGE).write_text((copy / PAGE).read_text().replace(*SECOND[PAGE]))
    commit_all(copy, "[human-edit] the page, done in a loose copy")
    run = ok(vm(app, "start")).stdout.split()[-1]
    ws = app.root / "vm/swbp-runs" / app.repo.name / run / "ws"
    git(ws, "config", "user.email", "sim@example.invalid")
    git(ws, "config", "user.name", "sim")
    git(ws, "fetch", "-q", str(copy), "HEAD")
    git(ws, "cherry-pick", "HEAD..FETCH_HEAD")
    app.models.coder = second_replies()
    refused = vm_build(app, run)       # D-319: not without the CEO's recorded yes
    assert refused.returncode == 1 and "needs the CEO's approval (D-319)" in refused.stderr
    ok(vm(app, "exec", run, "--", str(app.builder / "scripts/swbp"), "exception", "--app", str(ws), "--", "--kind",
          "direct-change", "--files", PAGE, "--why", "the copy was already tried", "--by", "a person", "--approved", "yes"))
    ok(vm_build(app, run))
    ok(vm(app, "land", run))
    assert app.subjects()[0].startswith("[success] spec v2")
    assert "[human-edit] the page, done in a loose copy" in app.subjects()


# --- The stop reasons and the planted-fault lists themselves -----------------

def stop_messages():
    text = (SCRIPTS / "orchestrate.sh").read_text()
    return re.findall(r'\bdie "((?:[^"\\]|\\.)*)"', text)


@pytest.mark.parametrize("message", sorted(set(stop_messages())))
def test_every_stop_message_has_a_class(message):
    """A stop recorded as "unknown" tells the supervisor nothing (D-288)."""
    if "failed on first attempt" in message:
        return      # sets its own class from the evidence, just above the stop
    assert failure_class.classify(evidence=message, stop=True)["category"] != "unknown"


@pytest.mark.skipif(bool(os.environ.get("SWBP_MUTATION_PASS")), reason="mutation-pass.sh has planted a fault")
def test_every_planted_fault_still_fits_the_code():
    """A list whose text no longer matches proves nothing, silently."""
    faults = [(path.name, number, line.split("\t")) for path in sorted(MUTATIONS.glob("*.tsv"))
              for number, line in enumerate(path.read_text().splitlines(), 1) if line and not line.startswith("#")]
    assert len(faults) > 120
    stale = [(name, number) for name, number, fields in faults
             if len(fields) != 4 or not (SCRIPTS.parent / fields[0]).is_file()
             or (SCRIPTS.parent / fields[0]).read_text().count(fields[1]) != 1]
    assert stale == []


def test_the_suite_named_in_each_list_exists():
    for path in MUTATIONS.glob("*.tsv"):
        for name in re.findall(r"scripts/selftest/\w+\.py", path.read_text()):
            assert (SCRIPTS.parent / name).is_file(), (path.name, name)
