"""D-290: a JavaScript file is parsed, linked and checked for unknown names."""
import json
import os
import subprocess
import sys

import pytest

from lifecycle import APP, PAGE, STORE, SW, edit
from selftest_gates import SCRIPTS
from selftest_lifecycle import (SECOND, freeze_second, ok, released, runs, shared)  # noqa: F401

STATIC = {
    "store.js": "export function save(task) { return task; }\nexport const all = [];\nexport default save;\n",
    "app.js": "import save, { all } from './store.js';\nexport const kept = save(all);\n",
    "index.html": '<script type="module" src="/static/app.js"></script><script>var release = 1;</script>',
}


@pytest.fixture
def web(tmp_path):
    for name, text in STATIC.items():
        put(tmp_path, name, text)
    return tmp_path


def put(root, name, text, under="src/static"):
    (root / under / name).parent.mkdir(parents=True, exist_ok=True)
    (root / under / name).write_text(text)


def check(root, *names, extra=(), path=None):
    env = {**os.environ, "PYTHONPATH": str(SCRIPTS / "pytest_plugins"), "PYTHONDONTWRITEBYTECODE": "1"}
    if path is not None:
        env["PATH"] = path
    r = subprocess.run([sys.executable, "-m", "swbp_js_check", *extra, "--roots", "src/", "--",
                        *(f"src/static/{n}" for n in names)], cwd=root, capture_output=True, text=True, env=env)
    assert r.returncode in (0, 1, 3), r.stdout + r.stderr
    assert (r.returncode == 0) == (r.stdout == "")
    return r.stdout.strip()


def test_working_files_pass(web):
    assert check(web, "app.js", "store.js") == ""


@pytest.mark.parametrize("app,finding", [
    ("import { save } from './store.js';\nsave(;", "app.js: does not parse: Unexpected token (2:5)"),
    ("import { all } from './store.js';\nimport { all } from './store.js';", "'all' has already been declared"),
    ("import { load } from './store.js';\nload();", "app.js:1: imports load from ./store.js, which does not export it"),
    ("import { save } from './stores.js';\nsave();", "app.js:1: imports ./stores.js, which does not exist"),
    ("export { gone } from './store.js';", "app.js:1: imports gone from ./store.js, which does not export it"),
    ("import { gone } from '/static/store.js';", "does not export it"),
    ("export function start() {\n  save('one');\n}", "app.js:2: uses save, which is not declared, imported or built in"),
    ("const f = () => { count = 1; };\nf();", "uses count"),
    ("for (const x of []) {}\nconsole.log(x);", "app.js:2: uses x"),
    ("const { a, b: [c = d] } = {};\nexport { a, c };", "app.js:1: uses d"),
    ("try { save; } catch ({ message }) { message; }\nmessage;", "app.js:2: uses message"),
    ("class A { #n = 1; go() { return this.#n + step; } }\nnew A();", "uses step"),
])
def test_a_broken_file_is_named_with_the_line(web, app, finding):
    put(web, "app.js", app)
    assert finding in check(web, "app.js")


@pytest.mark.parametrize("app", [
    "document.querySelector('#x')?.addEventListener('click', async ({ target }) => { await fetch(target.href); });",
    "if (typeof everythingStartup !== 'undefined') everythingStartup.giveBack();",
    "/* global firebase */\nfirebase.auth();",
    "console.log(release);",                                                    # from the page
    "function f() { if (g) { var g = 1; } return arguments.length + g; }\nf();",
    "outer: for (let i = 0, n = 2; i < n; i++) { for (const [k, { v = k }] of []) { if (v) continue outer; } }",
    "const o = { save: 1, all() { return this.save; }, get x() { return new.target; }, [Symbol.iterator]: 1 };\no.save;",
    "class A extends HTMLElement { static { this.y = 1; } static z = A.y; set v(n) { n; } }\nnew A();",
    "switch (1) { case 1: { break; } default: let q = 1; q++; }",
    "import * as store from './store.js';\nimport { x } from 'https://cdn.example/x.js';\nx(store.save);",
    "self.addEventListener('install', e => e.waitUntil(caches.open('v1').then(() => skipWaiting())));",
    "const load = () => import('./store.js');\nload().then(m => m.save());",
])
def test_ordinary_code_is_not_accused(web, app):
    put(web, "app.js", app)
    assert check(web, "app.js") == ""


def test_a_file_that_breaks_its_users_is_named(web):
    """store.js alone is fine; app.js, which this task did not touch, is not."""
    put(web, "store.js", STATIC["store.js"].replace("export const all", "const all"))
    assert check(web, "store.js") == "src/static/app.js:1: imports all from ./store.js, which does not export it"


def test_exports_are_followed_through_other_files(web):
    put(web, "index.js", "export * from './store.js';\nexport * as again from './store.js';\n")
    put(web, "app.js", "import { all, again } from './index.js';\nall.push(again);\n")
    assert check(web, "app.js") == ""
    put(web, "app.js", "import save from './index.js';\nsave();\n")
    assert "imports default from ./index.js" in check(web, "app.js")


def test_a_file_still_to_be_written_is_not_missing_yet(web):
    put(web, "app.js", "import { load } from './store.js';\nimport { draw } from './view.js';\ndraw(load());\n")
    both = ("--pending", "src/static/store.js", "--pending", "src/static/view.js")
    assert check(web, "app.js", extra=both) == ""
    assert "load" in check(web, "app.js", extra=both[2:]) and "view.js" in check(web, "app.js", extra=both[:2])


def test_problems_that_were_already_there_are_not_this_change(web):
    old = "import { gone } from './store.js';\nhelper(gone);\n"
    put(web, "app.js", old, under=".cache/js-base/src/static")
    put(web, "store.js", STATIC["store.js"], under=".cache/js-base/src/static")
    put(web, "app.js", "\n" + old + "added();\n")
    assert check(web, "app.js", extra=("--base", ".cache/js-base")) == (
        "src/static/app.js:4: uses added, which is not declared, imported or built in")


def test_a_library_other_files_use_is_known(web):
    put(web, "old.js", "firebase.initializeApp({});\n")
    put(web, "app.js", "firebase.auth();\n")
    assert check(web, "app.js") == ""


def test_without_node_the_check_says_so(web, tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "playwright.py").write_text("")       # an image without the browser layer
    assert check(web, "app.js", path=str(tmp_path / "bin")) == "no node in the sandbox image"


def test_code_in_the_file_never_runs(web):
    put(web, "app.js", "throw new Error('ran');\n")
    assert check(web, "app.js") == ""


# --- In a real build: every file here has only a text search to pass ---------

BROKEN = {
    STORE: (edit("return task;", "return { task };\n}"), edit("return { task };\n}\n}", "return { task };\n}"),
            "does not parse"),
    APP: (edit("import { save } from './store.js';\nsave('one');", "import { keep } from './store.js';\nkeep('two');"),
          edit("import { keep } from './store.js';\nkeep('two');", "import { save } from './store.js';\nsave('two');"),
          "imports keep from ./store.js"),
    SW: (edit("release 1", "release 2\nskipwaiting();"), edit("skipwaiting", "skipWaiting"), "uses skipwaiting"),
}


def test_broken_scripts_no_longer_pass_on_their_text(released):  # noqa: F811
    app = released
    freeze_second(app)
    app.models.coder = {PAGE: [edit(*SECOND[PAGE])], **{f: [bad, good] for f, (bad, good, _) in BROKEN.items()}}
    out = ok(app.build()).stdout
    for file, (_, _, finding) in BROKEN.items():
        failed = next(line for line in out.splitlines() if "FAIL — JavaScript check (D-290)" in line and f"{file}:" in line)
        assert finding in failed and app.models.calls().count(file) == 2
    assert app.subjects()[0].startswith("[success]")
    assert "js-check" in (app.repo / ".catch-ledger.json").read_text()


def test_a_script_is_checked_before_the_file_it_needs_is_written(released):  # noqa: F811
    """index.html, then app.js, then the store.js that adds what app.js uses."""
    app = released
    app.stage([APP, STORE], {APP: "Use keep.", STORE: "Export keep."}, f"- `{STORE}` depends on `{APP}`",
              smoke_checks={APP: "grep -q keep src/static/app.js", STORE: "grep -q keep src/static/store.js"},
              remove={"test_mapping": ["tests/test_page.py::test_page_loads_the_app"], "smoke_checks": [SW]})
    ok(app.freeze())
    app.models.coder = {APP: [BROKEN[APP][0]], STORE: [edit("export function save", "export const keep = save;\nexport function save")]}
    stopped = app.build()
    assert "task T1: PASS" in stopped.stdout and "task T2: PASS" in stopped.stdout, stopped.stdout + stopped.stderr
    assert app.subjects()[0].startswith("[success]"), stopped.stdout[-1500:] + stopped.stderr[-1500:]


def test_a_name_from_a_file_nobody_will_change_is_not_waited_for(released):  # noqa: F811
    app = released
    app.stage([APP, STORE], {APP: "Use save.", STORE: "Unchanged."}, f"- `{STORE}` depends on `{APP}`",
              smoke_checks={APP: "grep -q two src/static/app.js"}, no_edit_files=[STORE], changed_files=[APP],
              remove={"test_mapping": ["tests/test_page.py::test_page_loads_the_app"], "smoke_checks": [SW]})
    ok(app.freeze())
    app.models.coder = {APP: [BROKEN[APP][0], edit("import { keep } from './store.js';\nkeep('two');",
                                                     "import { save } from './store.js';\nsave('two');")]}
    app.models.em = [json.dumps({"version": 2, "erd_version": 2, "tasks": [
        {"id": "T1", "file": APP, "brief": "Use save.", "contracts": [], "depends_on": [], "tests": []},
        {"id": "T2", "file": STORE, "brief": "Unchanged.", "contracts": [], "depends_on": ["T1"],
         "tests": ["tests/test_page.py::test_store_saves"]}]})]
    assert "imports keep from ./store.js" in ok(app.build()).stdout
    assert app.models.calls().count(APP) == 2 and STORE not in app.models.calls()


def test_the_last_file_must_provide_what_an_earlier_one_waited_for(released):  # noqa: F811
    """app.js waited for a name the last file never exported."""
    app = released
    app.stage([APP, STORE], {APP: "Use keep.", STORE: "Export keep."}, f"- `{STORE}` depends on `{APP}`",
              smoke_checks={APP: "grep -q keep src/static/app.js", STORE: "grep -q later src/static/store.js"},
              remove={"test_mapping": ["tests/test_page.py::test_page_loads_the_app"], "smoke_checks": [SW]})
    ok(app.freeze())
    app.models.coder = {APP: [BROKEN[APP][0]], STORE: [edit("return task;", "return task; // later")] * 2}
    app.models.em = [json.dumps({"verdict": "contract_or_test_wrong", "reason": "keep was never promised"})] * 4
    stopped = app.build()
    assert stopped.returncode == 2 and "imports keep from ./store.js" in stopped.stdout, stopped.stdout + stopped.stderr
    assert "STOPPED [specification]" in runs(app, "--runs", "--feature", "v2")
