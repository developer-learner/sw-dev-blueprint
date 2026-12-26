"""D-236: the coder sees the files it depends on, what its own file already
wires, and the conventions for its file's language.

Everything M2 stopped most often at the seams between files (app.js called
moveDayToPast, which store.js did not export; rows.js and app.js disagreed on
data-action values), a later step dropped earlier wiring from app.js, and
coder.md applied Python conventions to JavaScript, HTML and CSS tasks.
"""

import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ORCHESTRATE = SCRIPTS / "orchestrate.sh"
SURFACE = SCRIPTS / "code_surface.py"


def _surface(kind, path):
    return subprocess.run([sys.executable, str(SURFACE), kind, str(path)],
                          capture_output=True, text=True, check=True).stdout.splitlines()


def test_js_interface_and_keep(tmp_path):
    js = tmp_path / "store.js"
    js.write_text(
        "export const DAY_LIMIT = 4;\n"
        "export function moveToDay(id) {\n  return id;\n}\n"
        "export async function save(list, key = 'k') {\n}\n"
        "function helper() {}\n"
        "const onDrop = (event) => event;\n"
        "frogDock.addEventListener('pointerdown', onDrop);\n"
        "switch (action) { case \"give-frog\": break; }\n")
    assert _surface("interface", js) == [
        "export const DAY_LIMIT", "export function moveToDay(id)",
        "export async function save(list, key = 'k')"]
    keep = _surface("keep", js)
    for item in ("function moveToDay", "function helper", "function onDrop",
                 "listener frogDock pointerdown", 'case "give-frog"'):
        assert item in keep, (item, keep)


def test_python_and_html_surfaces(tmp_path):
    py = tmp_path / "svc.py"
    py.write_text("LIMIT = 4\n\ndef add(a: int, b: int) -> int:\n    return a + b\n\n"
                  "def _private():\n    pass\n\nclass Store:\n"
                  "    def __init__(self, path: str):\n        pass\n"
                  "    def get(self, key):\n        pass\n")
    assert _surface("interface", py) == [
        "LIMIT = 4", "def add(a: int, b: int) -> int", "class Store",
        "    def __init__(self, path: str)", "    def get(self, key)"]
    html = tmp_path / "index.html"
    html.write_text('<ul id="day-list"></ul><button data-action="give-frog">F</button>')
    assert _surface("interface", html) == ['#day-list', '[data-action="give-frog"]']


def _fn(name):
    body = ORCHESTRATE.read_text()
    start = body.index(f"# BEGIN {name}")
    return body[start:body.index(f"# END {name}")]


def test_interface_context_pastes_dependencies(tmp_path):
    (tmp_path / "tasks").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "store.js").write_text(
        "export function moveToDay(id) {\n  return id;\n}\n" + "// pad\n" * 200)
    (tmp_path / "src" / "rows.js").write_text("export const ROW = 1;\n")
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps({"tasks": [
        {"id": "T1", "file": "src/store.js", "depends_on": []},
        {"id": "T2", "file": "src/rows.js", "depends_on": []},
        {"id": "T3", "file": "src/app.js", "depends_on": ["T1", "T2"]},
    ]}))
    script = (f"set -euo pipefail\nPLANE_DIR={SCRIPTS.parent}\n"
              f"{_fn('interface context')}\ninterface_context src/app.js\n")
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "### interface (src/store.js) — its interface" in out
    assert "export function moveToDay(id)" in out and "// pad" not in out
    assert "### interface (src/rows.js) — the whole file" in out
    assert "do not edit it" in out


def _coder_instr(tmp_path, file, existing):
    path = tmp_path / file
    path.parent.mkdir(parents=True, exist_ok=True)
    if existing is not None:
        path.write_text(existing)
    body = ORCHESTRATE.read_text()
    start = body.index("coder_instr() {")
    fn = body[start:body.index("\n}\n", start) + 2]
    script = (f"set -euo pipefail\nPLANE_DIR={SCRIPTS.parent}\n"
              f"{_fn('coder conventions')}\n{fn}\ncoder_instr {file} 'BRIEF'\n")
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_edit_mode_lists_what_to_keep_and_js_conventions(tmp_path):
    out = _coder_instr(tmp_path, "src/app.js",
                       "function makeFrog() {}\nbtn.addEventListener('click', makeFrog);\n")
    assert "This file already defines and wires: function makeFrog; listener btn click." in out
    assert "Conventions for this JavaScript file" in out
    assert "pydantic" not in out


def test_create_mode_gets_language_conventions(tmp_path):
    py = _coder_instr(tmp_path, "src/new.py", None)
    assert "Conventions for this Python file" in py and "pydantic" in py
    assert "already defines and wires" not in py
    css = _coder_instr(tmp_path, "src/site.css", None)
    assert "Conventions for this CSS file" in css


def test_coder_md_no_longer_states_python_rules_for_every_task():
    coder = (SCRIPTS.parent / ".opencode" / "prompts" / "coder.md").read_text()
    assert "pydantic" not in coder
    assert "the task message states the conventions for your file's language" in coder


def test_a_class_is_shown_with_its_fields():
    """D-307: gazette v2. `class Facts` alone made the coder guess `project`."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import code_surface
    lines = code_surface.py_interface(
        "_HIDDEN = 1\nLIMIT = 4\n\n@dataclass(frozen=True)\nclass Facts:\n    name: str\n    gap: int = 0\n"
        "    _seen: bool = False\n\n    def text(self) -> str: ...\n\n\nclass Unreadable(Exception):\n    pass\n"
        "\n\nclass Kind(Enum):\n    WORK = 'work'\n")
    assert lines == ["LIMIT = 4", "@dataclass(frozen=True) class Facts", "    name: str", "    gap: int = 0",
                     "    def text(self) -> str", "class Unreadable(Exception)", "class Kind(Enum)", "    WORK = 'work'"]
