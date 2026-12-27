"""New UI is used by a browser test (D-300), a new web app's tab is checked (D-315),
and the suite also runs as an iPhone (D-300)."""
import base64
import importlib.util
import json
import os
import subprocess
import sys
import types

import pytest

from selftest_gates import SCRIPTS
from selftest_readiness import app, commit, finish, observe, run, status  # noqa: F401

BROWSER = "from playwright.sync_api import Page\n\n\ndef test_it(page: Page):\n    {}\n"


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def gate(tmp_path, old, new, old_tests=None, new_tests=None, erd=None,
         source="PAGE = '<html>'"):
    """Run the gate on two states; contracts are given as testids and page files.
    Unless `source` says otherwise the app already has a page, so D-315 leaves it alone."""
    args = []
    for name, contracts, tests in (("old", old, old_tests), ("new", new, new_tests)):
        root = tmp_path / name
        (root / "tests").mkdir(parents=True)
        for file, text in (tests or {}).items():
            (root / "tests" / file).write_text(text)
        if contracts is not None:
            ui, files = contracts
            (root / "c.json").write_text(json.dumps(
                {"ui": [{"id": t, "testid": t} for t in ui], "files": files}))
        args += [f"--{name}-contracts", root / "c.json", f"--{name}-tests", root / "tests"]
    (tmp_path / "src").mkdir()
    (tmp_path / "src/ui.py").write_text(source)
    args += ["--source", tmp_path / "src"]
    if erd is not None:
        (tmp_path / "erd.md").write_text(erd)
        args += ["--erd-delta", tmp_path / "erd.md"]
    return subprocess.run([sys.executable, SCRIPTS / "check-ui-tests.py", *args], capture_output=True, text=True)


USES_SAVE = {"test_a.py": BROWSER.format('page.get_by_test_id("save").click()')}


def test_a_new_control_needs_a_browser_test(tmp_path):
    r = gate(tmp_path, (["save"], []), (["save", "undo"], []), USES_SAVE, USES_SAVE)
    assert r.returncode == 1 and "control `undo`" in r.stderr and "`save`" not in r.stderr


@pytest.mark.parametrize("line", ['page.get_by_test_id("undo").click()',
                                  'page.locator("[data-testid=undo]").click()',
                                  "page.locator('li [data-testid=\"undo\"]').click()"])
def test_every_way_to_name_a_control_counts(tmp_path, line):
    tests = {**USES_SAVE, "test_b.py": BROWSER.format(line)}
    assert gate(tmp_path, (["save"], []), (["save", "undo"], []), USES_SAVE, tests).returncode == 0


@pytest.mark.parametrize("text", [
    "def test_source():\n    assert 'undo'\n",                                   # reads the page's code
    BROWSER.format('pass  # page.get_by_test_id("undo")'),
    '"""Covers "undo"."""\n' + BROWSER.format("pass"),
])
def test_a_mention_is_not_a_test(tmp_path, text):
    r = gate(tmp_path, ([], []), (["undo"], []), {}, {"test_b.py": text})
    assert r.returncode == 1 and "control `undo`" in r.stderr


def test_removing_the_last_test_of_a_control_is_refused(tmp_path):
    r = gate(tmp_path, (["save"], []), (["save"], []), USES_SAVE, {})
    assert r.returncode == 1 and "control `save`" in r.stderr


def test_an_older_gap_does_not_block_other_work(tmp_path):
    r = gate(tmp_path, (["old"], ["src/a.js"]), (["old"], ["src/a.js", "src/b.py"]))
    assert r.returncode == 0, r.stderr


def test_a_first_page_without_any_browser_test_is_refused(tmp_path):
    r = gate(tmp_path, None, ([], ["src/index.html", "src/app.py"]), None,
             {"test_a.py": "def test_a():\n    pass\n"})
    assert r.returncode == 1 and "src/index.html" in r.stderr and "app.py" not in r.stderr


def test_only_a_waiver_with_a_reason_counts_and_it_is_printed(tmp_path):
    old, new = ([], []), (["swipe-feel", "undo"], [])
    r = gate(tmp_path, old, new, erd="- manual-only: `swipe-feel` - how the slide feels\nmanual-only: `undo`\n")
    assert r.returncode == 1 and "control `undo`" in r.stderr and "swipe-feel" not in r.stderr
    assert "WARNING: swipe-feel is left to a person, not to a test: how the slide feels" in r.stdout


def test_unreadable_contracts_are_not_a_pass(tmp_path):
    assert gate(tmp_path, ([], []), None).returncode == 2


def test_refreeze_runs_the_gate_on_the_merged_state():
    text = (SCRIPTS / "refreeze.sh").read_text()
    call = text[text.index("UI_TEST_ARGS=("):text.index("# --- S6: reverse-direction")]
    assert '--new-contracts "$INV4_CONTRACTS"' in call and '--new-tests "$PREVIEW/tests"' in call
    assert '--erd-delta "$IN/ERD-DELTA.md"' in call and "record_catch check-ui-tests; reject" in call
    assert text.index("UI_TEST_ARGS=(") < text.index("\nfinish_preflights\n")


# --- the browser tab (D-315) --------------------------------------------------

HELPER = (SCRIPTS / "tab_identity.py").read_text()
TAB_TEST = ("from playwright.sync_api import Page\n\nfrom tests.tab_identity import check_tab\n\n\n"
            "def test_tab(page: Page):\n    page.goto('/')\n    check_tab(page, 'Demo')\n")
TAB = {"test_tab.py": TAB_TEST, "tab_identity.py": HELPER}
NO_PAGE = "VALUE = 1\n"
API = {"test_api.py": "def test_a():\n    pass\n"}
FIRST_PAGE = ([], ["src/index.html"])


def test_a_new_web_app_needs_a_tab_test(tmp_path):
    r = gate(tmp_path, None, FIRST_PAGE, None, USES_SAVE)
    assert r.returncode == 1 and "TAB GATE FAIL" in r.stderr and "UI TEST GATE FAIL" not in r.stderr


def test_a_new_web_app_with_a_tab_test_passes(tmp_path):
    r = gate(tmp_path, None, FIRST_PAGE, None, TAB)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("new,tests", [(FIRST_PAGE, USES_SAVE), (([], ["src/ui.py"]), USES_SAVE),
                                       ((["save"], ["src/ui.py"]), USES_SAVE)])
def test_an_app_that_gains_its_first_page_later_needs_one_too(tmp_path, new, tests):
    r = gate(tmp_path, ([], ["src/api.py"]), new, API, tests, source=NO_PAGE)
    assert r.returncode == 1 and "TAB GATE FAIL" in r.stderr


@pytest.mark.parametrize("old", [None, ([], ["src/api.py"])])
def test_an_app_without_a_page_is_exempt(tmp_path, old):
    r = gate(tmp_path, old, ([], ["src/api.py"]), API, API, source=NO_PAGE)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("old,tests,source", [
    (([], ["src/index.html"]), USES_SAVE, NO_PAGE), ((["save"], []), USES_SAVE, NO_PAGE),
    (([], ["src/api.py"]), USES_SAVE, NO_PAGE), (([], ["src/api.py"]), API, "PAGE = '<title>x</title>'")])
def test_an_app_that_already_had_a_page_is_exempt(tmp_path, old, tests, source):
    r = gate(tmp_path, old, (["save"], ["src/index.html"]), tests, {**tests, **USES_SAVE}, source=source)
    assert r.returncode == 0, r.stderr


def test_the_tab_test_cannot_be_removed_or_weakened(tmp_path):
    for name, tests, message in (
            ("removed", USES_SAVE, "no browser test checks"),
            ("no-helper", {"test_tab.py": TAB_TEST}, "no browser test checks"),
            ("weakened", {**TAB, "tab_identity.py": "def check_tab(page, name):\n    pass\n"}, "was changed")):
        (tmp_path / name).mkdir()
        r = gate(tmp_path / name, FIRST_PAGE, FIRST_PAGE, TAB, tests)
        assert r.returncode == 1 and message in r.stderr, r.stderr


def test_a_later_version_of_the_check_does_not_fail_a_standing_app(tmp_path):
    older = {**TAB, "tab_identity.py": HELPER + "# older\n"}
    r = gate(tmp_path, FIRST_PAGE, FIRST_PAGE, older, older)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("text", [
    TAB_TEST.replace("    check_tab(", "    # check_tab("),
    TAB_TEST.replace("from tests.tab_identity import check_tab", "def check_tab(*_):\n    pass"),
    TAB_TEST.replace("def test_tab", "def helper"),
])
def test_only_a_test_that_calls_the_builders_check_counts(tmp_path, text):
    r = gate(tmp_path, None, FIRST_PAGE, None, {**TAB, **USES_SAVE, "test_tab.py": text})
    assert r.returncode == 1 and "TAB GATE FAIL" in r.stderr


@pytest.fixture(scope="module")
def browser():
    """A real browser. CI must have one; elsewhere the tests that need it are skipped."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if os.environ.get("CI"):
            raise
        pytest.skip("playwright is not installed")
    with sync_playwright() as playwright:
        running = playwright.chromium.launch()
        yield running
        running.close()


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><circle cx="8" cy="8" r="8"/></svg>'
ICON = '<link rel="icon" href="/icon">'


@pytest.mark.parametrize("head,icon,problem", [
    ("<title>Demo</title>" + ICON, ("image/png", PNG), None),
    ("<title>Demo: today</title>" + ICON, ("image/svg+xml", SVG), None),
    ('<title>Demo</title><link rel="shortcut icon" href="/icon">', ("image/png", PNG), None),
    ("<title>My Demo</title>" + ICON, ("image/png", PNG), "must start with 'Demo'"),
    (ICON, ("image/png", PNG), "must start with 'Demo'"),
    ("<title>Demo</title>", ("image/png", PNG), "no <link"),
    ('<title>Demo</title><link rel="icon" href="">', ("image/png", PNG), "does not load"),
    ("<title>Demo</title>" + ICON, None, "does not load"),
    ("<title>Demo</title>" + ICON, ("text/html", b"<html>not found</html>"), "does not load"),
    ("<title>Demo</title>" + ICON, ("image/png", PNG[:40]), "does not load"),
])
def test_the_check_reads_the_tab_in_a_real_browser(browser, head, icon, problem):
    check_tab = load(SCRIPTS / "tab_identity.py").check_tab
    page = browser.new_page()

    def serve(route):
        if route.request.url.endswith("/icon"):
            if icon is None:
                return route.fulfill(status=404, body="gone")
            return route.fulfill(content_type=icon[0], body=icon[1])
        return route.fulfill(content_type="text/html", body=f"<!doctype html><html><head>{head}</head></html>")
    page.route("**/*", serve)
    page.goto("http://demo.test/")
    try:
        if problem is None:
            check_tab(page, "Demo")
        else:
            with pytest.raises(AssertionError, match=problem):
                check_tab(page, "Demo")
    finally:
        page.close()


def test_the_check_needs_a_name():
    with pytest.raises(AssertionError, match="needs the app's name"):
        load(SCRIPTS / "tab_identity.py").check_tab(None, " ")


# --- the iPhone run ---------------------------------------------------------

@pytest.fixture
def check(tmp_path, monkeypatch):
    """iphone_check with pytest replaced: `check.go(exit code)` returns (rc, command, recorded)."""
    module = load(SCRIPTS / "iphone_check.py")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SWBP_IPHONE_ANY_OS", "1")
    monkeypatch.setattr(module, "environment", lambda: "python")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text("def test_offline():\n    pass\n")
    (tmp_path / "uichecks").mkdir()

    def go(rc, extra=(), dirty="", failed=(), alone=()):
        """`failed`: tests the run reports; `alone`: exit codes of their repeats, in order."""
        seen = types.SimpleNamespace(command=None, recorded=None, repeats=0)
        codes = iter(alone)

        def fake(command, **_):
            command = [str(c) for c in command]
            if command[0] == "git":
                return types.SimpleNamespace(stdout=dirty, returncode=0)
            if "--host" in command:
                seen.recorded = command[-2:]
                return types.SimpleNamespace(stdout="", stderr="", returncode=0)
            if seen.command:
                seen.repeats += 1
                assert "-n 0" in " ".join(command)
                return types.SimpleNamespace(returncode=next(codes))
            seen.command = command
            module.FAILED.write_text("".join(f"{t}\n" for t in failed))
            return types.SimpleNamespace(returncode=rc)
        monkeypatch.setattr(module.subprocess, "run", fake)
        seen.rc = module.main(list(extra))
        return seen
    return types.SimpleNamespace(go=go, root=tmp_path)


def test_the_run_is_an_iphone_in_webkit_and_its_verdict_is_recorded(check):
    (check.root / "uichecks/test_own.py").write_text("")
    good = check.go(0)
    joined = " ".join(good.command)
    assert "--browser webkit --device iPhone 15 -k webkit" in joined and joined.endswith("tests uichecks")
    assert "-p swbp_iphone" in joined and "-p swbp_hung_test" in joined
    assert good.rc == 0 and good.recorded == ["iphone-safari", "pass"]
    bad = check.go(1)
    assert bad.rc == 1 and bad.recorded == ["iphone-safari", "fail"]


@pytest.mark.parametrize("rc", [2, 3, 4, 5])
def test_a_run_without_a_verdict_is_never_a_pass(check, rc):
    seen = check.go(rc)
    assert seen.rc == 2 and seen.recorded is None


def test_a_failure_counts_unless_it_passes_alone_every_time(check, capsys):
    one = ["tests/test_a.py::test_x[webkit]"]
    flaky = check.go(1, failed=one, alone=[0, 0, 0])
    assert flaky.rc == 0 and flaky.recorded == ["iphone-safari", "pass"]
    assert "FLAKY: tests/test_a.py::test_x[webkit]" in capsys.readouterr().out
    real = check.go(1, failed=one, alone=[0, 0, 1])
    assert real.rc == 1 and real.recorded == ["iphone-safari", "fail"]
    many = check.go(1, failed=[f"tests/test_a.py::test_{i}" for i in range(4)])
    assert many.rc == 1 and many.repeats == 0
    assert check.go(1).rc == 1                      # failed without naming a test


def test_a_partial_or_uncommitted_run_is_not_recorded(check):
    assert check.go(0, extra=["tests/test_a.py"]).recorded is None
    assert check.go(0, dirty=" M src/app.js").recorded is None


def test_skipped_tests_are_named_need_a_reason_and_must_exist(check, capsys):
    skips = check.root / "uichecks/not-on-iphone.txt"
    skips.write_text("# why\ntests/test_a.py::test_offline  no network switch\n")
    seen = check.go(0)
    assert "--deselect=tests/test_a.py::test_offline" in seen.command
    assert "not run as an iPhone: tests/test_a.py::test_offline: no network switch" in capsys.readouterr().out
    for bad in ("tests/test_a.py::test_offline\n", "tests/test_a.py::test_gone  renamed\n"):
        skips.write_text(bad)
        seen = check.go(0)
        assert seen.rc == 1 and seen.command is None


def test_an_app_with_iphone_checks_is_not_ready_without_them(app):  # noqa: F811
    (app / "uichecks").mkdir()
    (app / "uichecks/not-on-iphone.txt").write_text("# none\n")
    commit(app, "iphone checks")
    finish(app, observe(app))
    assert status(app) == "incomplete" and "Host check required: iphone-safari" in run(app, "show")
    run(app, "show", "--host", "iphone-safari", "fail")
    assert status(app) == "investigate"
    run(app, "show", "--host", "iphone-safari", "pass")
    assert status(app) == "ready"


def test_the_service_worker_runs_only_for_tests_that_use_it(monkeypatch):
    fake = types.ModuleType("playwright.sync_api")
    fake.Browser = type("Browser", (), {"new_context": lambda self, **kw: Context(kw)})
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    plugin = load(SCRIPTS / "pytest_plugins/swbp_iphone.py")
    module = types.SimpleNamespace(WAIT="navigator.serviceWorker.ready", OTHER="x")

    def item(function, marked=False):
        return types.SimpleNamespace(function=function, module=module,
                                     get_closest_marker=lambda name: name if marked else None)
    for function, marked, blocked in ((plain, False, True), (uses_string, False, False),
                                      (plain, True, False), (plain, False, True)):
        plugin.pytest_runtest_setup(item(function, marked))
        context = fake.Browser().new_context()
        assert (context.args.get("service_workers") == "block") is blocked
        assert "17px" in context.script


class Context:
    def __init__(self, args):
        self.args = args

    def add_init_script(self, script):
        self.script = script


def plain(page):
    page.goto("/")


def uses_string(page, WAIT=None):
    page.evaluate(WAIT)
