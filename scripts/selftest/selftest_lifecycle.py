"""Whole milestones on an app set up like Everything (D-288; see lifecycle.py)."""
import fcntl
import json
import os
import shutil

import pytest

from lifecycle import APP, PAGE, STORE, SW, App, edit, git, make_builder, new_file

HEAD = '''from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.sync_api import Page


def read(name: str) -> str:
    return Path("src/static", name).read_text()


def shown(page: "Page") -> str:
    return page.content()

'''
T = "tests/test_page.py::"
PRD = "# PRD\n\n- AC-1: WHEN a task is added, the app SHALL save it, such that it shows again.\n"
ERD = "# ERD\n\nA static page with a store, an app script and a service worker.\n"
DAG = f"- `{STORE}` depends on `{PAGE}`\n- `{APP}` depends on `{STORE}`\n- `{SW}` depends on `{APP}`"
FIRST = {PAGE: '<!doctype html>\n<script type="module" src="app.js"></script>',
         STORE: "export function save(task) {\n  return task;\n}",
         APP: "import { save } from './store.js';\nsave('one');",
         SW: "const FILES = ['index.html', 'app.js', 'store.js']; // release 1"}


def case(name, file, text):
    return f'\ndef test_{name}() -> None:\n    assert "{text}" in read("{file}")\n'


BASE = HEAD + case("page_loads_the_app", "index.html", "app.js") + case("store_saves", "store.js", "save(task)")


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
