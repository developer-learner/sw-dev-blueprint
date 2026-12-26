"""D-313: a failure names the file that holds the wrong text, and the EM can
send that file back.

Gazette v7: `phrases.py` returned the brief's example, `Vortex Is Alive`, for
every project and was accepted, because its tests used the same name. The next
file, `desk.py`, was right and failed. The consult blamed `desk.py`, whose coder
then broke it.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
PHRASES = '''def headline(kind: str, name: str) -> str:
    if kind == "risen":
        return "Vortex Is Alive"
    if kind == "quiet":
        return "Nothing Happened Here Today"
    return f"Work Continues at {name}"
'''
DESK = '''from src.phrases import headline


def story(name: str, kind: str = "risen") -> str:
    return headline(kind, name)
'''


def _verdict(tmp_path, test_body, phrases=PHRASES, extra=None):
    """The detail line of a real pytest run over a small app."""
    files = {"src/__init__.py": "", "src/phrases.py": phrases, "src/desk.py": DESK, **(extra or {}),
             "tests/test_desk.py": f"from src.desk import story\n\n\ndef test_it():\n    {test_body}\n",
             "scripts/.approved/test-nodeids": "tests/test_desk.py::test_it\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / ".cache").mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SWBP_", "PYTEST_"))}
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "--rootdir=.", "-p", "no:cacheprovider",
                          "--json-report", "--json-report-file=.cache/test-report.json", "tests/test_desk.py"],
                         cwd=tmp_path, capture_output=True, text=True, env={**env, "PYTHONPATH": "."})
    assert run.returncode == 1, run.stdout
    r = subprocess.run([sys.executable, str(SCRIPTS / "test-verdict.py"), "1", "tests/test_desk.py"],
                       cwd=tmp_path, capture_output=True, text=True, env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    return r.stdout


def test_the_file_that_holds_the_wrong_text_is_named(tmp_path):
    out = _verdict(tmp_path, 'assert story("Gone") == "Gone Is Alive"')
    assert ("the wrong text 'Vortex Is Alive' is written out in src/phrases.py:3, where no value "
            "given to it can change it, so the fault is there and not in its callers") in out


def test_it_is_named_when_the_text_is_inside_a_list(tmp_path):
    out = _verdict(tmp_path, 'assert [story("Gone")] == ["Gone Is Alive"]')
    assert "is written out in src/phrases.py:3" in out


@pytest.mark.parametrize("body", [
    'assert story("Gone", "quiet") == "Gone Is Alive"',               # the caller chose the wrong kind
    'assert story("Gone", "work") == "Work Continues at Baby"',       # built from a value
    'assert story("Gone") == "Vortex Is Alive Again Today"',          # nothing stands in its place
    'assert len(story("Gone")) == 3',                                 # no text compared
])
def test_nothing_is_said_when_the_caller_can_be_at_fault(tmp_path, body):
    assert "written out" not in _verdict(tmp_path, body)


def test_nothing_is_said_when_the_right_text_can_be_built_elsewhere(tmp_path):
    other = {"src/other.py": 'def alive(name: str) -> str:\n    return f"{name} Is Alive"\n'}
    assert "written out" not in _verdict(tmp_path, 'assert story("Gone") == "Gone Is Alive"', extra=other)


def test_the_page_scripts_count_too(tmp_path, monkeypatch):
    sys.path.insert(0, str(SCRIPTS))
    import importlib
    verdict = importlib.import_module("test-verdict")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.js").write_text("const x = 1;\nlabel.textContent = 'Paper of 1 June';\n")
    monkeypatch.chdir(tmp_path)
    message = "Locator expected to have text 'Paper of 2 June'\nActual value: Paper of 1 June\nCall log:"
    assert "written out in src/a.js:2" in verdict.fixed_text(message)
    (tmp_path / "src" / "a.js").write_text("a = 'Paper of 1 June';\nb = `Paper of ${day} June`;\n")
    assert verdict.fixed_text(message) == ""


def test_the_em_can_name_the_file_and_give_its_brief():
    """A server that fills the schema in its own order could write a brief_task
    or a revised_brief, never both, while brief_task came last."""
    schema = json.loads((SCRIPTS / "schemas" / "diagnosis.schema.json").read_text())
    order = list(schema["properties"])
    assert order.index("reason") < order.index("brief_task") < order.index("revised_brief")
    consult = re.search(r"^consult_em\(\) \{.*?^\}", (SCRIPTS / "orchestrate.sh").read_text(), re.S | re.M).group(0)
    example = consult[consult.index("The verdict brief_wrong always carries"):]
    assert example.index('brief_task\\": \\"T3') < example.index('revised_brief\\": \\"<the whole new brief of T3')
