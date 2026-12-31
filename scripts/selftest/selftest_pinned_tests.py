"""D-338: a pinned test reaches the file it is pinned to, and can fail (scripts/check-pinned-tests.py).
D-339 (same script): a correction freeze does not take away a test that fails on the code as it stands.

The cases come from the product acceptance stress test (2026-12-30): each "bad" suite was frozen and built
through the real launcher and reported ready. The "good" ones are ordinary TPM test shapes that must stay
accepted, a brand-new module among them.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from lifecycle import App, make_builder

SCRIPT = Path(__file__).resolve().parents[1] / "check-pinned-tests.py"
TIP = "src/tip.py"


def run(tmp_path, tests, mapping):
    (tmp_path / "tests").mkdir(exist_ok=True)
    for name, text in tests.items():
        (tmp_path / "tests" / name).write_text(text)
    contracts = tmp_path / "contracts.json"
    contracts.write_text(json.dumps({"test_mapping": mapping}))
    return subprocess.run([sys.executable, str(SCRIPT), "--tests", str(tmp_path / "tests"), "--contracts", str(contracts)],
                          capture_output=True, text=True)


GOOD = {
    "direct call and assert": "from src.tip import with_tip\n\n\ndef test_it():\n    assert with_tip(1000, 15) == 1150\n",
    "pytest.raises": "import pytest\n\nfrom src.tip import with_tip\n\n\ndef test_it():\n    with pytest.raises(ValueError):\n        with_tip(1, -5)\n",
    "module import": "import src.tip\n\n\ndef test_it():\n    assert src.tip.with_tip(1000, 15) == 1150\n",
    "module import with alias": "import src.tip as tip\n\n\ndef test_it():\n    assert tip.with_tip(1000, 15) == 1150\n",
    "from package import module": "from src import tip\n\n\ndef test_it():\n    assert tip.with_tip(1000, 15) == 1150\n",
    "class from the module": "from src.tip import Tipper\n\n\ndef test_it():\n    t = Tipper()\n    assert t.add(1000, 15) == 1150\n",
    "fixture-driven": "def test_it(client):\n    assert client.post('/tip').status_code == 200\n",
    "subprocess": "import subprocess\nimport sys\n\n\ndef test_it():\n    out = subprocess.run([sys.executable, '-m', 'src.tip'], capture_output=True, text=True).stdout\n    assert out\n",
    "module-level client": "from fastapi.testclient import TestClient\n\nfrom src.main import app\n\nCLIENT = TestClient(app)\n\n\ndef test_it():\n    assert CLIENT.get('/tip').status_code == 200\n",
    "file helper": "def _add(n):\n    return n\n\n\ndef test_it():\n    assert _add(1) == 1\n",
    "parametrized": "import pytest\n\nfrom src.tip import with_tip\n\n\n@pytest.mark.parametrize('n', [1, 2])\ndef test_it(n):\n    assert with_tip(n, 0) == n\n",
    "reads the file's data": "from src.tip import LIMIT\n\n\ndef test_it():\n    assert LIMIT == 50\n",
    "src layout import": "from pkg.tip import PAGE\n\n\ndef test_it():\n    assert '<title>' in PAGE\n",
    "playwright expect with fixtures": "from playwright.sync_api import Page, expect\n\n\ndef test_it(page: Page):\n    page.goto('x')\n    expect(page.get_by_test_id('total')).to_have_text('1150')\n",
    "assert inside a try that re-raises": "from src.tip import with_tip\n\n\ndef test_it():\n    try:\n        assert with_tip(1000, 15) == 1150\n    except AssertionError:\n        raise\n",
    "a real check beside a leftover assert True": "from src.tip import with_tip\n\n\ndef test_it():\n    assert with_tip(1000, 15) == 1150\n    assert True\n",
    "compares two different results": "from src.tip import with_tip\n\n\ndef test_it():\n    assert with_tip(1000, 15) == with_tip(1000, 15.0)\n",
    "assert on a name": "from src.tip import with_tip\n\n\ndef test_it():\n    ok = with_tip(1000, 15) == 1150\n    assert ok\n",
}

BAD = {
    "calls another module (misnamed test)": ("import pytest\n\nfrom src.split import share\n\n\ndef test_it():\n    with pytest.raises(ValueError):\n        share(10, 0)\n", "R1"),
    "local copy of the function": ("from src.tip import with_tip\n\n\ndef test_it():\n    def with_tip(t, p):\n        return t * (100 + p) // 100\n    assert with_tip(1000, 15) == 1150\n", "R1"),
    "assertion swallowed": ("from src.tip import with_tip\n\n\ndef test_it():\n    try:\n        assert with_tip(1000, 15) == 1150\n    except AssertionError:\n        pass\n", "R2"),
    "no assertion at all": ("from src.tip import with_tip\n\n\ndef test_it():\n    if with_tip(999, 15) != 1149:\n        print('off')\n", "R2"),
    "swallowed even with fixtures": ("def test_it(client):\n    try:\n        assert client.get('/').status_code == 200\n    except AssertionError:\n        pass\n", "R2"),
    "exception swallowed": ("from src.tip import with_tip\n\n\ndef test_it():\n    try:\n        with_tip(1000, -5)\n    except Exception:\n        pass\n", "R2"),
    "assert True": ("from src.tip import with_tip\n\n\ndef test_it():\n    with_tip(1000, 15)\n    assert True\n", "R2"),
    "literal comparison": ("from src.tip import with_tip\n\n\ndef test_it():\n    with_tip(1000, 15)\n    assert 1150 == 1150\n", "R2"),
    "a result compared with itself": ("from src.tip import with_tip\n\n\ndef test_it():\n    got = with_tip(1000, 15)\n    assert got == got\n", "R2"),
    "truthy string": ("from src.tip import with_tip\n\n\ndef test_it():\n    with_tip(1000, 15)\n    assert 'tip added'\n", "R2"),
    "assertTrue(True) on a case object": ("import unittest\n\nfrom src.tip import with_tip\n\n\ndef test_it():\n    with_tip(1000, 15)\n    unittest.TestCase().assertTrue(True)\n", "R2"),
    "assert True even with fixtures": ("def test_it(client):\n    client.post('/tip')\n    assert True\n", "R2"),
}


@pytest.mark.parametrize("name", sorted(GOOD))
def test_ordinary_pinned_tests_pass(tmp_path, name):
    owner = "src/pkg/tip.py" if name == "src layout import" else TIP
    r = run(tmp_path, {"test_tip.py": GOOD[name]}, {"tests/test_tip.py::test_it": owner})
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("name", sorted(BAD))
def test_pinned_tests_that_prove_nothing_are_refused(tmp_path, name):
    text, rule = BAD[name]
    r = run(tmp_path, {"test_tip.py": text}, {"tests/test_tip.py::test_it": TIP})
    assert r.returncode == 1 and rule in r.stderr, (r.stdout, r.stderr)


def test_pins_to_other_files_and_class_methods_are_not_judged(tmp_path):
    tests = {"test_page.py": "def test_page():\n    pass\n",
             "test_tip.py": "class TestTip:\n    def test_it(self):\n        pass\n"}
    r = run(tmp_path, tests, {"tests/test_page.py::test_page": "src/static/app.js",
                              "tests/test_tip.py::TestTip::test_it": TIP})
    assert r.returncode == 0, r.stderr


def test_unreadable_contracts_is_an_input_error(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "contracts.json").write_text("{")
    r = subprocess.run([sys.executable, str(SCRIPT), "--tests", str(tmp_path / "tests"), "--contracts", str(tmp_path / "contracts.json")],
                       capture_output=True, text=True)
    assert r.returncode == 2


# --- through the shipped launcher: a new module is frozen, a misnamed test is not -------------------

TIP_CODE = "def with_tip(total: int, percent: int) -> int:\n    return (total * (100 + percent) + 50) // 100\n"


def stage(app, tests):
    app.stage([TIP], {TIP: "Create src/tip.py: with_tip(total, percent) -> int, rounded half up."}, "",
              pins={f"tests/test_tip.py::{n}": TIP for n in ("test_tip_is_added", "test_tip_rounds")},
              tests={"test_tip.py": tests}, criteria="- AC-1: WHEN a tip is given, the app SHALL add it before splitting.",
              prd="# PRD\n\n- AC-1: a tip is added.\n", erd="# ERD\n\nOne module.\n",
              routes=[], schemas=[], errors=[], entry_points=["src.tip", "src.tip:with_tip"])


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path / "app", make_builder(tmp_path / "builder-root")).create()
    yield a
    a.close()


def test_a_new_module_with_real_tests_is_frozen_and_built(app):
    stage(app, "from src.tip import with_tip\n\n\ndef test_tip_is_added() -> None:\n    assert with_tip(1000, 15) == 1150\n\n\n"
               "def test_tip_rounds() -> None:\n    assert with_tip(999, 15) == 1149\n")
    frozen = app.freeze()
    assert frozen.returncode == 0, frozen.stdout[-3000:]
    from lifecycle import new_file
    app.models.coder = {TIP: [new_file(TIP, TIP_CODE)]}
    built = app.build()
    assert built.returncode == 0 and app.subjects()[0].startswith("[success] spec v1"), built.stdout[-3000:]


def test_a_misnamed_pinned_test_is_refused_at_freeze(app):
    stage(app, "from src.tip import with_tip\n\n\ndef test_tip_is_added() -> None:\n    assert with_tip(1000, 15) == 1150\n\n\n"
               "def test_tip_rounds() -> None:\n    assert round(1148.85) == 1149\n")
    frozen = app.freeze()
    assert frozen.returncode == 1, frozen.stdout[-3000:]
    assert "test_tip_rounds -> src/tip.py: R1" in frozen.stdout + frozen.stderr


# --- D-339: a correction does not take away a test because it fails ---------------------------------

TIP_TESTS = {
    "test_tip_is_added": "def test_tip_is_added() -> None:\n    assert with_tip(1000, 15) == 1150\n",
    "test_tip_rounds": "def test_tip_rounds() -> None:\n    assert with_tip(999, 15) == 1149\n",
    "test_negative_refused": "def test_negative_refused() -> None:\n    with pytest.raises(ValueError):\n        with_tip(1000, -5)\n",
}
NAMES = tuple(TIP_TESTS)


def stage_tip(app, keep):
    """Stage the tip module with only the named tests (the rest are taken away)."""
    head = ("import pytest\n\n" if "test_negative_refused" in keep else "") + "from src.tip import with_tip\n"
    body = head + "".join("\n\n" + TIP_TESTS[n] for n in keep)
    app.stage([TIP], {TIP: "Create src/tip.py: with_tip(total, percent) -> int, rounded half up; negative raises ValueError."}, "",
              pins={f"tests/test_tip.py::{n}": TIP for n in keep}, tests={"test_tip.py": body},
              criteria="- AC-1: WHEN a tip is given, the app SHALL add it.", prd="# PRD\n\n- AC-1: a tip is added.\n",
              erd="# ERD\n\nOne module.\n", routes=[], schemas=[], errors=[], entry_points=["src.tip", "src.tip:with_tip"],
              remove={"test_mapping": [f"tests/test_tip.py::{n}" for n in NAMES if n not in keep]})


@pytest.fixture
def stopped(app):
    """A build that stopped: the coder never refuses a negative tip, so test_negative_refused fails."""
    from lifecycle import new_file
    stage_tip(app, NAMES)
    assert app.freeze().returncode == 0
    app.models.coder = {TIP: [new_file(TIP, TIP_CODE)] * 4}
    app.models.em = [json.dumps({"verdict": "contract_or_test_wrong", "reason": "the negative-tip test is out of scope"})] * 4
    assert app.build().returncode != 0, "the first build was meant to stop"
    return app


def test_a_correction_may_not_remove_a_failing_test(stopped):
    stage_tip(stopped, ("test_tip_is_added", "test_tip_rounds"))
    r = stopped.freeze(SWBP_REFREEZE_KIND="correction")
    assert r.returncode == 1, r.stdout[-3000:]
    assert "RETIRED FAILING TEST (D-339)" in r.stderr and "tests/test_tip.py::test_negative_refused" in r.stderr


def test_a_stopped_build_is_a_correction_whatever_the_freeze_says(stopped):
    stage_tip(stopped, ("test_tip_is_added", "test_tip_rounds"))
    r = stopped.freeze()
    assert r.returncode == 1 and "D-339" in r.stderr, r.stdout[-3000:]


def test_retiring_a_passing_test_is_reported_not_refused(stopped):
    stage_tip(stopped, ("test_tip_is_added", "test_negative_refused"))
    r = stopped.freeze(SWBP_REFREEZE_KIND="correction")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert "retired test (passed just now; reported, not blocked): tests/test_tip.py::test_tip_rounds" in r.stdout


def test_the_operator_can_let_a_named_failing_test_go_and_it_is_recorded(stopped):
    stage_tip(stopped, ("test_tip_is_added", "test_tip_rounds"))
    r = stopped.freeze(SWBP_REFREEZE_KIND="correction", SWBP_RETIRE_FAILING_JUSTIFIED="tests/test_tip.py::test_negative_refused")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    body = subprocess.run(["git", "-C", str(stopped.repo), "log", "-1", "--format=%B"], capture_output=True, text=True).stdout
    assert "Swbp-Retired-Failing-Justified: tests/test_tip.py::test_negative_refused" in body


def test_ordinary_retirement_after_success_is_not_judged(app):
    from lifecycle import new_file
    stage_tip(app, NAMES)
    assert app.freeze().returncode == 0
    app.models.coder = {TIP: [new_file(TIP, TIP_CODE.replace("    return", "    if percent < 0:\n        raise ValueError\n    return"))]}
    assert app.build().returncode == 0
    stage_tip(app, ("test_tip_is_added", "test_negative_refused"))
    r = app.freeze()
    assert r.returncode == 0 and "D-339" not in r.stdout + r.stderr, r.stdout[-3000:]


# --- D-339: a parameterized case is a test, and only a real pass is evidence --------------------------

def load_check():
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_pinned_tests", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def passthrough(tmp_path, monkeypatch):
    """A plane whose sandbox runs the command directly, and an app folder to run in."""
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True)
    sandbox = plane / "scripts/sandbox-run.sh"
    sandbox.write_text('#!/usr/bin/env bash\nwhile [ "$1" != "--" ]; do shift; done; shift\nexec ' + sys.executable + ' -m "$@"\n')
    sandbox.chmod(0o755)
    app = tmp_path / "app"
    (app / "tests").mkdir(parents=True)
    monkeypatch.chdir(app)
    return plane, app


def test_only_a_real_pass_counts(passthrough):
    plane, app = passthrough
    (app / "tests/test_x.py").write_text("import pytest\n\n\ndef test_ok():\n    assert 1\n\n\ndef test_bad():\n    assert 0\n\n\n"
                                         "@pytest.mark.skip\ndef test_skipped():\n    assert 0\n")
    check = load_check()
    assert check.outcome("tests/test_x.py::test_ok", plane) == "passing"
    assert check.outcome("tests/test_x.py::test_bad", plane) == "failing"
    assert check.outcome("tests/test_x.py::test_skipped", plane) == "inconclusive"      # rc 0, nothing passed
    assert check.outcome("tests/test_x.py::test_missing", plane) == "inconclusive"      # rc 4/5, nothing ran
    assert check.outcome("tests/test_gone.py::test_ok", plane) == "inconclusive"


def test_a_removed_parameterized_case_is_found_and_run(passthrough):
    plane, app = passthrough
    frozen = ("import pytest\n\n\n@pytest.mark.parametrize('n, want', [(1, 2), (2, 4), (3, 7)], ids=['one', 'two', 'three'])\n"
              "def test_double(n, want):\n    assert n * 2 == want\n")
    (app / "tests/test_d.py").write_text(frozen)
    approved = app / "scripts/.approved"
    approved.mkdir(parents=True)
    (approved / "test-nodeids").write_text("".join(f"tests/test_d.py::test_double[{c}]\n" for c in ("one", "two", "three")))
    preview = app.parent / "preview/tests"
    preview.mkdir(parents=True)
    check = load_check()
    # the correction drops the failing case 'three' and keeps the function: still refused
    (preview / "test_d.py").write_text(frozen.replace(", (3, 7)], ids=['one', 'two', 'three']", "], ids=['one', 'two']"))
    found = check.retired_failing(approved, preview, plane, set())
    assert found["failing"] == ["tests/test_d.py::test_double[three]"] and found["passing"] == [], found
    # dropping a passing case is only reported
    (preview / "test_d.py").write_text(frozen.replace("(2, 4), (3, 7)], ids=['one', 'two', 'three']", "(3, 7)], ids=['one', 'three']"))
    found = check.retired_failing(approved, preview, plane, set())
    assert found["passing"] == ["tests/test_d.py::test_double[two]"] and not found["failing"] and not found["inconclusive"], found
    # a corrected file pytest cannot list: its frozen cases are not known to stay, so a case that does not pass now is refused
    (preview / "test_d.py").write_text("import not_a_module\n" + frozen)
    found = check.retired_failing(approved, preview, plane, set())
    assert found["inconclusive"] == ["tests/test_d.py::test_double[three]"], found
    # the operator can name it
    found = check.retired_failing(approved, preview, plane, {"tests/test_d.py::test_double[three]"})
    assert found["justified"] == ["tests/test_d.py::test_double[three]"] and not found["inconclusive"], found
    assert not (app / ".cache/swbp-d339").exists()
