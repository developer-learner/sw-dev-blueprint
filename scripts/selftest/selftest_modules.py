"""D-238: architecture first — an app's modules are designed, frozen, and
checked at their own step.

Everything M2 stopped most often at the seams between files: a wrong export,
a function the store did not provide. contracts.modules freezes each module's
exported names; the shell checks them at the task that builds the module.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))  # validate-plan.py imports its sibling modules


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


VP = _load("validate_plan_d238", "validate-plan.py")


def _merge(tmp_path, standing, staged):
    (tmp_path / "s.json").write_text(json.dumps(standing))
    (tmp_path / "g.json").write_text(json.dumps(staged))
    return subprocess.run([sys.executable, str(SCRIPTS / "contracts-merge.py"),
                           str(tmp_path / "s.json"), str(tmp_path / "g.json")],
                          capture_output=True, text=True)


BASE = {"erd_version": 1, "files": ["src/a.js", "src/b.js"], "entry_points": []}


# --- contracts.modules: merge, membership, shape ---------------------------

def test_modules_merge_by_key_and_carry(tmp_path):
    standing = {**BASE, "modules": {"src/a.js": {"exports": ["a"]},
                                    "src/b.js": {"exports": ["b"]}}}
    staged = {**BASE, "erd_version": 2,
              "modules": {"src/b.js": {"exports": ["b", "b2"]}}}
    r = _merge(tmp_path, standing, staged)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["modules"] == {
        "src/a.js": {"exports": ["a"]}, "src/b.js": {"exports": ["b", "b2"]}}
    omitted = {**BASE, "erd_version": 2}
    r = _merge(tmp_path, standing, omitted)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["modules"] == standing["modules"]


def test_modules_remove_tombstone(tmp_path):
    standing = {**BASE, "modules": {"src/a.js": {"exports": ["a"]},
                                    "src/b.js": {"exports": ["b"]}}}
    r = _merge(tmp_path, standing, {**BASE, "erd_version": 2,
                                    "remove": {"modules": ["src/a.js"]}})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["modules"] == {"src/b.js": {"exports": ["b"]}}
    r = _merge(tmp_path, standing, {**BASE, "erd_version": 2,
                                    "remove": {"modules": ["src/zzz.js"]}})
    assert r.returncode != 0 and "not present" in r.stderr, r.stderr


def test_modules_keys_must_be_in_the_inventory():
    errs = VP._contract_inventory_membership_errors(
        {**BASE, "modules": {"src/gone.js": {"exports": ["x"]}}})
    assert any("modules key 'src/gone.js'" in e and "D-238" in e for e in errs), errs
    assert not VP._contract_inventory_membership_errors(
        {**BASE, "modules": {"src/a.js": {"exports": ["x"]}}})


def test_modules_shape_is_checked():
    ok = {**BASE, "modules": {"src/a.js": {"exports": ["listTasks", "$x"]}}}
    assert VP._module_contract_errors(ok) == []
    for bad in ({"src/a.js": ["listTasks"]},
                {"src/a.js": {"exports": []}},
                {"src/a.js": {"exports": ["not a name"]}},
                {"src/a.js": {"exports": ["a", "a"]}},
                {"src/a.js": {"exports": ["a"], "extra": 1}},
                {"src/a.css": {"exports": ["a"]}}):
        errs = VP._module_contract_errors({**BASE, "modules": bad})
        assert errs and all("D-238" in e for e in errs), (bad, errs)
    assert VP._module_contract_errors({**BASE, "modules": []})


def test_preflight_and_plan_gate_both_run_the_module_checks():
    src = (SCRIPTS / "validate-plan.py").read_text()
    assert src.count("_module_contract_errors(") >= 3, \
        "defined once, called from the plan gate and the freeze preflight"


def test_schema_declares_modules():
    schema = json.loads((SCRIPTS / "schemas" / "contracts.schema.json").read_text())
    mod = schema["properties"]["modules"]
    assert "D-238" in mod["description"]
    assert mod["additionalProperties"]["required"] == ["exports"]


# --- code_surface.py exports: the names a module really offers ---------------

CS = _load("code_surface_d238", "code_surface.py")

JS_SRC = """\
// export function commentedOut() {}
import { helper } from './helper.js';
export const STORAGE_KEY = "masterlist.tasks.v1", DAY_LIMIT = 4;
export function listTasks() { return []; }
export async function saveTask(t) {}
export function* walk() {}
export class Store {}
export let counter = 0;
export const moveDayToPast = (id) => id;
function local() {}
const internal = 1;
export {
  local as renamedLocal,
  internal,
};
export { helper as reHelper } from './helper.js';
export default function () {}
"""


def test_js_export_names(tmp_path):
    f = tmp_path / "store.js"
    f.write_text(JS_SRC)
    assert CS.export_names(f) == [
        "DAY_LIMIT", "STORAGE_KEY", "Store", "counter", "default", "internal",
        "listTasks", "moveDayToPast", "reHelper", "renamedLocal", "saveTask",
        "walk"]


def test_js_star_reexport_is_reported_as_unknowable(tmp_path):
    f = tmp_path / "index.js"
    f.write_text("export * from './store.js';\nexport function a() {}\n")
    assert CS.export_names(f) == ["*", "a"]


def test_py_export_names(tmp_path):
    f = tmp_path / "store.py"
    f.write_text(
        "from pathlib import Path\n"
        "import json as _json\n"
        "LIMIT = 4\n"
        "name: str = 'x'\n"
        "def list_tasks(): pass\n"
        "async def save(): pass\n"
        "def _private(): pass\n"
        "class Store: pass\n"
        "try:\n    import fast\nexcept ImportError:\n    fast = None\n"
        "if True:\n    def maybe(): pass\n")
    assert CS.export_names(f) == [
        "LIMIT", "Path", "Store", "fast", "list_tasks", "maybe", "name", "save"]


def test_py_all_wins(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("__all__ = ['a']\ndef a(): pass\ndef b(): pass\n")
    assert CS.export_names(f) == ["a"]


def test_unreadable_module_is_none_not_empty(tmp_path):
    f = tmp_path / "broken.py"
    f.write_text("def oops(:\n")
    assert CS.export_names(f) is None
    assert CS.export_names(tmp_path / "missing.js") is None


def test_exports_cli(tmp_path):
    f = tmp_path / "a.js"
    f.write_text("export function a() {}\nexport const b = 1;\n")
    r = subprocess.run([sys.executable, str(SCRIPTS / "code_surface.py"),
                        "exports", str(f)], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.split() == ["a", "b"], r
    (tmp_path / "bad.py").write_text("def (\n")
    r = subprocess.run([sys.executable, str(SCRIPTS / "code_surface.py"),
                        "exports", str(tmp_path / "bad.py")],
                       capture_output=True, text=True)
    assert r.returncode == 3, r
