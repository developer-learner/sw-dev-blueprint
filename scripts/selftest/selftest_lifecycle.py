"""Whole milestones on an app set up like Everything (D-288; see lifecycle.py)."""
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys

import pytest

from lifecycle import APP, PAGE, STORE, SW, App, edit, git, make_builder, new_file

HEAD = '''from pathlib import Path
from typing import TYPE_CHECKING

from tests.tab_identity import check_tab

if TYPE_CHECKING:
    from playwright.sync_api import Page


def read(name: str) -> str:
    return Path("src/static", name).read_text()


def shown(page: "Page") -> str:
    return page.content()


class Tab:
    """The page file read as a browser would show its tab."""

    def evaluate(self, script: str) -> dict:
        icons = [{"address": "tab.svg", "loads": True}] if 'rel="icon"' in read("index.html") else []
        return {"title": read("index.html").partition("<title>")[2], "icons": icons}


'''
T = "tests/test_page.py::"
PRD = "# PRD\n\n- AC-1: WHEN a task is added, the app SHALL save it, such that it shows again.\n"
ERD = "# ERD\n\nA static page with a store, an app script and a service worker.\n"
DAG = f"- `{STORE}` depends on `{PAGE}`\n- `{APP}` depends on `{STORE}`\n- `{SW}` depends on `{APP}`"
FIRST = {PAGE: '<!doctype html>\n<title>Sim</title><link rel="icon" href="tab.svg">\n<script type="module" src="app.js"></script>',
         STORE: "export function save(task) {\n  return task;\n}",
         APP: "import { save } from './store.js';\nsave('one');",
         SW: "const FILES = ['index.html', 'app.js', 'store.js']; // release 1"}


def case(name, file, text):
    return f'\ndef test_{name}() -> None:\n    assert "{text}" in read("{file}")\n'


BASE = HEAD + case("page_loads_the_app", "index.html", "app.js") + '    check_tab(Tab(), "Sim")\n' + case("store_saves", "store.js", "save(task)")


@pytest.fixture(scope="session")
def shared(tmp_path_factory):
    """The builder, and the app after a normal first milestone, made once for
    all test workers. Each test gets its own copy of the app."""
    base = tmp_path_factory.getbasetemp()
    root = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "lifecycle"
    with open(f"{root}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (root / "done").exists():
            root.mkdir()
            app = App(root / "released", make_builder(root)).create()
            first_milestone(app)
            app.close()
            (root / "done").touch()
    return root


@pytest.fixture
def released(tmp_path, shared):
    app = App(tmp_path, shared / "builder")
    shutil.copytree(shared / "released" / app.repo.name, app.repo, symlinks=True)
    yield app
    app.close()


def first_milestone(app):
    app.stage(FIRST, {f: f"Create {f}." for f in FIRST}, DAG,
              pins={T + "test_page_loads_the_app": PAGE, T + "test_store_saves": STORE},
              tests={"test_page.py": BASE}, criteria="- AC-1: WHEN a task is added, the app SHALL save it, "
              "such that it shows again.", prd=PRD, erd=ERD, routes=[], schemas=[], errors=[],
              smoke_checks={APP: "grep -q save src/static/app.js", SW: "grep -q store.js src/static/sw.js"})
    ok(app.freeze())
    app.models.coder = {f: [new_file(f, text)] for f, text in FIRST.items()}
    ok(app.build())


def ok(result):
    assert result.returncode == 0, result.stdout[-5000:] + result.stderr[-3000:]
    return result


SECOND = {PAGE: ("app.js\">", 'app.js" data-release="2">'), STORE: ("return task;", "return { task };"),
          APP: ("save('one');", "save('two');"), SW: ("release 1", "release 2")}


def freeze_second(app):
    """Four files, three of them accepted by their smoke check alone."""
    tests = BASE + case("cache_is_new", "sw.js", "release 2")
    app.stage(SECOND, {f: f"Change {f}." for f in SECOND}, DAG, pins={T + "test_cache_is_new": SW},
              tests={"test_page.py": tests},
              smoke_checks={PAGE: "grep -q data-release src/static/index.html",
                            STORE: "grep -q '{ task }' src/static/store.js",
                            APP: "grep -q two src/static/app.js"})
    ok(app.freeze())
    return tests


def freeze_repair(app, tests):
    """A correction to one file, frozen before the four files were built."""
    app.stage([STORE], {STORE: "Keep the time as well."},
              remove={"smoke_checks": [PAGE, APP, SW],      # the freeze refuses to carry these
                      "test_mapping": [T + "test_page_loads_the_app", T + "test_cache_is_new"]},
              pins={T + "test_store_keeps_the_time": STORE},
              tests={"test_page.py": tests + case("store_keeps_the_time", "store.js", "Date.now()")})
    return ok(app.freeze())


REPAIRED = {**{f: [edit(*change)] for f, change in SECOND.items()},
            STORE: [edit("return task;", "return { task }; // kept\n  // at Date.now()")]}


def test_a_correction_frozen_mid_build_is_built_with_the_unfinished_files(released):
    """Everything v166 -> v167: accepted, committed as a valid plan, then
    'could not compute affected tasks across the active delta range'."""
    app = released
    freeze_repair(app, freeze_second(app))
    ids = {f: f"T{i}" for i, f in enumerate(SECOND, 1)}
    chain = list(SECOND)
    app.models.em = [json.dumps({"version": 2, "erd_version": 3, "tasks": [
        {"id": ids[f], "file": f, "brief": f"Change {f}.", "contracts": [],
         "depends_on": [ids[chain[i - 1]]] if i else [],
         "tests": [[T + "test_page_loads_the_app"], [T + "test_store_keeps_the_time"],
                   [T + "test_store_saves"], [T + "test_cache_is_new"]][i]}
        for i, f in enumerate(chain)]})] * 3
    app.models.coder = {f: list(r) for f, r in REPAIRED.items()}
    out = ok(app.build()).stdout
    assert sorted(set(app.models.calls()) - {"em", "smoke"}) == sorted(SECOND), out
    assert app.subjects()[0].startswith("[success] spec v3")
    assert git(app.repo, "status", "--porcelain") == ""


# --- What a run that did not finish leaves behind (D-288) --------------------

STUCK = json.dumps({"verdict": "contract_or_test_wrong", "reason": "the smoke check asks for the wrong text"})


def runs(app, *args):
    out = subprocess.run([sys.executable, str(app.builder / "scripts/metrics-report.py"), "--root",
                          str(app.repo), *args], capture_output=True, text=True, env=app.env)
    return ok(out).stdout


def stop_on_store(app):
    """The coder fails twice on store.js and the EM blames the specification."""
    app.models.coder = {PAGE: list(REPAIRED[PAGE]), STORE: [edit("return task;", "return [task];"),
                                                            edit("return [task];", "return (task);")]}
    app.models.em = [STUCK] * 4
    stopped = app.build()
    assert stopped.returncode == 2, stopped.stdout[-3000:] + stopped.stderr
    return stopped


def finish_repair(app, tests):
    freeze_repair(app, tests)
    app.models.em = []
    app.models.coder = {f: list(r) for f, r in REPAIRED.items() if f != PAGE}
    app.models.coder[STORE] = [edit("return (task);", "return { task }; // kept\n  // at Date.now()")]
    return ok(app.build())


def test_a_stopped_build_says_why_and_counts_toward_the_milestone(released):
    app = released
    tests = freeze_second(app)
    stop_on_store(app)
    assert "STOPPED [specification] needs the supervisor: spec-wrong T2;" in runs(app, "--runs", "--feature", "v2")
    finish_repair(app, tests)
    row = dict(zip(*(line.split("\t") for line in
                     (app.repo / ".measurement/metrics.tsv").read_text().splitlines()[::2])))
    assert (row["feature"], row["success_runs"], row["retry_runs"]) == ("v3", "1", "1")
    found = json.loads((app.repo / ".measurement/assessment-v3.json").read_text())["runs"]
    assert (found["total"], found["stopped"]) == (2, 1) and found["stops"][0]["class"] == "specification"


def test_a_killed_build_is_counted_and_the_next_one_finishes_it(released):
    app = released
    freeze_second(app)
    app.models.coder = {f: list(r) for f, r in {**REPAIRED, STORE: [edit(*SECOND[STORE])]}.items()}
    app.models.block = STORE
    process = app.start_build()
    assert app.models.blocked.wait(60)
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    app.models.block = None
    app.models.coder[STORE] = [edit(*SECOND[STORE])]
    before = app.models.calls().count(PAGE)
    ok(app.build())
    assert app.models.calls().count(PAGE) == before == 1      # finished work is kept
    listed = runs(app, "--runs", "--feature", "v2")
    assert "no end recorded" in listed and "2 run(s), 1 stopped" in listed


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_an_interrupted_build_is_not_a_success(released, sig):
    """The exit trap saw status 0, so a closed terminal counted as a green run."""
    app = released
    freeze_second(app)
    app.models.block = PAGE
    process = app.start_build()
    assert app.models.blocked.wait(60)
    os.killpg(process.pid, sig)
    process.wait(30)
    app.models.block = None
    app.models.coder = {f: list(r) for f, r in {**REPAIRED, STORE: [edit(*SECOND[STORE])]}.items()}
    listed = runs(app, "--runs", "--feature", "v2")
    assert "STOPPED [infrastructure] interrupted while running" in listed and process.returncode, listed
    ok(app.build())


# --- The same through the VM copy-in / copy-out -----------------------------

def vm(app, *args):
    env = {**app.env, "SWBP_VM_FAKE_HOME": str(app.root / "vm")}
    (app.root / "vm").mkdir(exist_ok=True)
    return subprocess.run([str(app.builder / "scripts/vm-sync"), args[0], str(app.repo), *args[1:]],
                          capture_output=True, text=True, env=env)


def vm_build(app, run):
    ws = app.root / "vm/swbp-runs" / app.repo.name / run / "ws"
    git(ws, "config", "user.email", "sim@example.invalid")
    git(ws, "config", "user.name", "sim")
    return vm(app, "exec", run, "--", str(app.builder / "scripts/swbp"), "orchestrate", "--app", str(ws))


def test_a_discarded_run_still_counts_when_the_milestone_lands(released):
    """v167: the only failed run stayed in the VM, and deleting it would have
    left no trace that the milestone had ever stopped."""
    app = released
    freeze_second(app)
    first = ok(vm(app, "start")).stdout.split()[-1]
    app.models.coder = {PAGE: list(REPAIRED[PAGE]), STORE: [edit("return task;", "return [task];")] * 2}
    app.models.em = [STUCK] * 4
    assert vm_build(app, first).returncode == 2
    assert "1 run(s), 1 stopped" in runs(app, "--runs", "--feature", "v2")     # home before any landing
    ok(vm(app, "discard", first))
    second = ok(vm(app, "start")).stdout.split()[-1]
    app.models.em = []
    app.models.coder = {f: list(r) for f, r in {**REPAIRED, STORE: [edit(*SECOND[STORE])]}.items()}
    ok(vm_build(app, second))
    ok(vm(app, "land", second))
    assert app.subjects()[0].startswith("[success] spec v2")
    assert "2 run(s), 1 stopped" in runs(app, "--runs", "--feature", "v2")
    assert (app.repo / ".measurement/metrics.tsv").read_text().splitlines()[-1].split("\t")[9:11] == ["1", "1"]
    assert json.loads((app.repo / ".measurement/assessment-v2.json").read_text())["runs"]["stopped"] == 1
