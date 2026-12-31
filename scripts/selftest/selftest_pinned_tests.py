"""D-338: a pinned test reaches the file it is pinned to, and can fail (scripts/check-pinned-tests.py).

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
}

BAD = {
    "calls another module (misnamed test)": ("import pytest\n\nfrom src.split import share\n\n\ndef test_it():\n    with pytest.raises(ValueError):\n        share(10, 0)\n", "R1"),
    "local copy of the function": ("from src.tip import with_tip\n\n\ndef test_it():\n    def with_tip(t, p):\n        return t * (100 + p) // 100\n    assert with_tip(1000, 15) == 1150\n", "R1"),
    "assertion swallowed": ("from src.tip import with_tip\n\n\ndef test_it():\n    try:\n        assert with_tip(1000, 15) == 1150\n    except AssertionError:\n        pass\n", "R2"),
    "no assertion at all": ("from src.tip import with_tip\n\n\ndef test_it():\n    if with_tip(999, 15) != 1149:\n        print('off')\n", "R2"),
    "swallowed even with fixtures": ("def test_it(client):\n    try:\n        assert client.get('/').status_code == 200\n    except AssertionError:\n        pass\n", "R2"),
    "exception swallowed": ("from src.tip import with_tip\n\n\ndef test_it():\n    try:\n        with_tip(1000, -5)\n    except Exception:\n        pass\n", "R2"),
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
