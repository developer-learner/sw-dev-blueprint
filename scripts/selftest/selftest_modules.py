"""D-238: architecture first — an app's modules are designed, frozen, and
checked at their own step.

Everything M2 stopped most often at the seams between files: a wrong export,
a function the store did not provide. contracts.modules freezes each module's
exported names; the shell checks them at the task that builds the module.
"""

import importlib.util
import json
import os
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


def test_js_multiline_var_exports_and_module_gate(tmp_path):
    src = """\
export const MAP = {
  running: {
    pullDown: true,
    items: [1, 2, (3 + 4)],
  },
};
export const FIRST = {
  a: 1,
},
  SECOND = [
    "x",
    "y",
  ];
export const HANDLER = (
  ev,
  opts = { passive: false }
) => {
  return ev && opts;
};
export const NO_SEMI = {
  ok: true
}
export let later =
  {
    nested: [1, 2]
  }
export var legacy = 1
export function afterAsi() {}
"""
    f = tmp_path / "touch-map.js"
    f.write_text(src)
    assert CS.export_names(f) == [
        "FIRST", "HANDLER", "MAP", "NO_SEMI", "SECOND", "afterAsi", "later", "legacy"
    ]
    r = _module_gate(
        tmp_path,
        {"src/static/touch-map.js": {"exports": ["MAP", "FIRST", "SECOND", "HANDLER", "NO_SEMI", "later", "legacy", "afterAsi"]}},
        "src/static/touch-map.js",
        src,
    )
    assert r.returncode == 0, r.stderr
    assert "pass=1" in r.stdout and "catch=\n" in r.stdout, r.stdout


def test_js_invalid_multiline_var_exports_rejected(tmp_path):
    cases = [
        ("unclosed_brace.js", "export const BROKEN = {\n  a: 1,\n", "BROKEN"),
        ("mismatched.js", "export const BAD = {\n  a: [1 }\n];\n", "BAD"),
        ("extra_close.js", "export const EXTRA = { a: 1 }};\n", "EXTRA"),
        ("const_no_init.js", "export const NO_INIT;\n", "NO_INIT"),
        ("empty_rhs.js", "export const EMPTY = ;\n", "EMPTY"),
        ("trailing_comma.js", "export const TRAILING = 1, ;\n", "TRAILING"),
    ]
    for name, text, symbol in cases:
        f = tmp_path / name
        f.write_text(text)
        assert symbol not in CS.export_names(f), (name, CS.export_names(f))
        r = _module_gate(tmp_path / name.removesuffix(".js"), {f"src/{name}": {"exports": [symbol]}}, f"src/{name}", text)
        assert "pass=0" in r.stdout and f"does not export {symbol}" in r.stdout, (name, r.stdout)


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


# --- orchestrate.sh module_gate: the per-task interface check ----------------

ORCHESTRATE = SCRIPTS / "orchestrate.sh"


def _module_gate(tmp_path, modules, file, text):
    body = ORCHESTRATE.read_text()
    start = body.index("# BEGIN module gate")
    fn = body[start:body.index("# END module gate")]
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps({"modules": modules}))
    target = tmp_path / file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    script = (f"set -euo pipefail\nPLANE_DIR={SCRIPTS.parent}\n{fn}\n"
              f"pass=1; evidence=''; task_catch=''\nmodule_gate {file}\n"
              "printf 'pass=%s\\ncatch=%s\\nevidence=%s\\n' "
              "\"$pass\" \"$task_catch\" \"$evidence\"\n")
    return subprocess.run(["bash", "-c", script], cwd=tmp_path,
                          capture_output=True, text=True)


def test_module_gate_passes_when_every_contracted_name_is_exported(tmp_path):
    r = _module_gate(tmp_path, {"src/store.js": {"exports": ["listTasks"]}},
                     "src/store.js", "export function listTasks() {}\n")
    assert r.returncode == 0, r.stderr
    assert "pass=1" in r.stdout and "catch=\n" in r.stdout, r.stdout


def test_module_gate_fails_the_attempt_naming_the_missing_export(tmp_path):
    """Everything M2: app.js called moveDayToPast, which store.js did not
    export. The gate names it at the store's own task."""
    r = _module_gate(
        tmp_path, {"src/store.js": {"exports": ["listTasks", "moveDayToPast"]}},
        "src/store.js", "export function listTasks() {}\nfunction moveDayToPast() {}\n")
    assert r.returncode == 0, r.stderr
    assert "pass=0" in r.stdout and "catch=module-contract" in r.stdout, r.stdout
    assert "does not export moveDayToPast" in r.stdout, r.stdout
    assert "listTasks" not in r.stdout.split("evidence=")[1].split("does not")[1], r.stdout


def test_module_gate_ignores_export_example_in_string(tmp_path):
    result = _module_gate(tmp_path, {"store.js": {"exports": ["save"]}},
                          "store.js", 'const note = "export { save }";')
    assert result.returncode == 0 and "does not export save" in result.stdout


def test_module_gate_reads_two_exports_on_one_line(tmp_path):
    result = _module_gate(tmp_path, {"store.js": {"exports": ["load", "save"]}},
                          "store.js", "export const load = 1; export const save = 2;")
    assert result.returncode == 0 and "pass=1" in result.stdout


def test_module_gate_warns_on_extra_exports(tmp_path):
    r = _module_gate(tmp_path, {"src/store.js": {"exports": ["a"]}},
                     "src/store.js", "export const a = 1, helper = 2;\n")
    assert "pass=1" in r.stdout, r.stdout
    assert "WARNING" in r.stderr and "helper" in r.stderr, r.stderr


def test_module_gate_ignores_files_without_a_module_contract(tmp_path):
    r = _module_gate(tmp_path, {"src/other.js": {"exports": ["x"]}},
                     "src/store.js", "export function y() {}\n")
    assert "pass=1" in r.stdout and r.stderr == "", (r.stdout, r.stderr)


def test_module_gate_reports_an_unreadable_module(tmp_path):
    r = _module_gate(tmp_path, {"src/store.py": {"exports": ["a"]}},
                     "src/store.py", "def a(:\n")
    assert "pass=0" in r.stdout and "catch=module-contract" in r.stdout, r.stdout
    assert "cannot read the exports" in r.stdout, r.stdout


def test_module_gate_cannot_verify_through_a_star_reexport(tmp_path):
    """An unresolved star cannot establish a promised name."""
    r = _module_gate(tmp_path, {"src/index.js": {"exports": ["a", "b"]}},
                     "src/index.js", "export * from './x.js';\nexport function a() {}\n")
    assert "pass=0" in r.stdout and "catch=module-contract" in r.stdout, r
    assert "cannot verify b" in r.stdout and "explicitly export" in r.stdout, r


def test_unresolved_star_does_not_block_explicit_contract(tmp_path):
    r = _module_gate(tmp_path, {"store.js": {"exports": ["save"]}},
                     "store.js", "export * from 'external'; export function save() {}")
    assert "pass=1" in r.stdout, r


def test_module_gate_runs_before_the_mapped_tests():
    body = ORCHESTRATE.read_text()
    loop = body[body.index("task_catch=\"\"   # D-207"):]
    gate = loop.index('module_gate "$file"')
    tests = loop.index('elif [ "${#mapped[@]}" -gt 0 ]; then')
    lint = loop.index('task_catch="lint-changed"')
    assert lint < gate < tests


def test_python_contract_requires_real_bindings(tmp_path):
    for i, body in enumerate(["", "save: int", "if False:\n    def save(): pass",
                              "save = 1\ndel save", "save.attr = 1"]):
        r = _module_gate(tmp_path / str(i), {"store.py": {"exports": ["save"]}},
                         "store.py", "__all__ = ['save']\n" + body)
        assert "pass=0" in r.stdout and "does not export save" in r.stdout, r


def test_python_all_allows_reexports_and_private_names():
    assert CS.py_export_names("from x import save\n_private=1\n"
                              "__all__: list[str] = ['save', '_private', 'ghost']") == [
                                  "_private", "save"]
    assert CS.py_export_names("__all__ = 1") is None


def test_bad_contract_cannot_be_treated_as_absent(tmp_path):
    r = _module_gate(tmp_path, {"store.py": {}}, "store.py", "x=1")
    assert "pass=0" in r.stdout and "cannot read frozen contract" in r.stdout, r


def test_carried_modules_are_verified_before_verdict(tmp_path):
    body = ORCHESTRATE.read_text()
    assert 'finalize_batch\nverify_frozen_modules\n' in body
    assert '    [ "$pass" = "1" ] && module_gate "$file"' in body
    approved = tmp_path / "scripts/.approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps({
        "modules": {"store.py": {"exports": ["save"]}}}))
    (tmp_path / "store.py").write_text("def load(): pass")
    script = body[body.index("# BEGIN module gate"):body.index("# END module gate")]
    r = subprocess.run(["bash", "-c", 'set -eu\ndie() { echo "$*"; exit 1; }\n'
                        + script + '\nverify_frozen_modules'], cwd=tmp_path,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent)},
                       capture_output=True, text=True)
    assert r.returncode == 1 and "does not export save" in r.stdout, r


def test_local_star_chain_checks_actual_exports(tmp_path):
    (tmp_path / "store.js").write_text("export function load() {}\nexport default 1;")
    (tmp_path / "mid.js").write_text("export * from './store.js';")
    r = _module_gate(tmp_path, {"index.js": {"exports": ["load", "save", "default"]}},
                     "index.js", "export * from './mid.js';")
    assert "pass=0" in r.stdout and "does not export default save" in r.stdout, r


def test_star_cycle_and_conflicts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "left.js").write_text("export * from './index.js'; export const x = 1;")
    (tmp_path / "right.js").write_text("export const x = 2; export const y = 3;")
    index = tmp_path / "index.js"
    index.write_text("export * from './left.js'; export * from './right.js';")
    assert CS.export_names(index) == ["y"]


def test_star_diamond_preserves_shared_binding(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "common.js").write_text("export const shared = 1;")
    for name in ("left", "right"):
        (tmp_path / f"{name}.js").write_text("export * from './common.js';")
    index = tmp_path / "index.js"
    index.write_text("export * from './left.js'; export * from './right.js';")
    assert CS.export_names(index) == ["shared"]


BOUNDARY = dict(responsibility="Load tasks", owns="Task records",
                compatibility="Read existing strings and retain their order",
                failure="Reject invalid records without rewriting storage",
                producer_tests=["tests/test_store.py::test_read"],
                consumers={"src/b.js": ["tests/test_screen.py::test_render"]})


def test_boundary_survives_narrow_inventory_and_can_be_retired(tmp_path):
    initial = dict(BASE, module_boundaries={"src/a.js": BOUNDARY})
    delta = dict(BASE, files=["src/b.js"], erd_version=2)
    carried = json.loads(_merge(tmp_path, initial, delta).stdout)
    assert carried["module_boundaries"] == initial["module_boundaries"]
    delta["remove"] = {"module_boundaries": ["src/a.js"]}
    assert json.loads(_merge(tmp_path, initial, delta).stdout)["module_boundaries"] == {}


def test_boundary_verdict_and_freeze(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SWBP_ACTIVE_DELTA_FILES", "")
    VP.APPROVED.mkdir(parents=True)
    VP.PLAN.parent.mkdir()
    producer = BOUNDARY["producer_tests"][0]
    consumer = BOUNDARY["consumers"]["src/b.js"][0]
    expected = {producer, consumer + "[old]", consumer + "[new]"}
    VP.NODEIDS.write_text("\n".join(sorted(expected | {"tests/test_x.py::test_else"})))

    def run(flag):
        return subprocess.run([sys.executable, str(SCRIPTS / "validate-plan.py"), flag],
                              text=True, capture_output=True)

    def install(spec):
        VP.CONTRACTS.write_text(json.dumps(dict(BASE, module_boundaries={"src/a.js": spec})))

    install(BOUNDARY)
    assert run("--check-boundaries").returncode == 0
    for filename in [*BASE["files"], "src/unrelated.js"]:
        VP.PLAN.write_text(json.dumps({"tasks": [{"file": filename, "tests": [producer]}]}))
        result = run("--verdict-only-ids")
        assert result.returncode == 0, result.stderr
        assert set(result.stdout.splitlines()) == (expected - {producer} if filename in BASE["files"] else set())
    for patch in [dict(compatibility=" "), dict(consumers={}), dict(owns=None),
                  dict(consumers={"src/a.js": [consumer]}),
                  dict(consumers={"src/missing.js": [consumer]}),
                  dict(consumers={"src/../bad.js": [consumer]}),
                  dict(producer_tests=[consumer]), dict(producer_tests=[consumer+"[old]"])]:
        install(dict(BOUNDARY, **patch))
        assert run("--check-boundaries").returncode != 0, patch
    install(BOUNDARY)
    VP.NODEIDS.write_text(producer)
    failure = run("--check-boundaries")
    assert failure.returncode and consumer in failure.stderr


def test_boundary_context_follows_consumer_without_route_pins(tmp_path):
    path = tmp_path / "contracts.json"
    path.write_text(json.dumps(dict(BASE, module_boundaries={"src/a.js": BOUNDARY}), indent=2))

    def context(file, *options):
        return json.loads(subprocess.check_output(
            [sys.executable, SCRIPTS / "contracts-delta.py", *options, path],
            env={**os.environ, "SWBP_CONTRACT_FILES": file}))

    assert context("src/b.js")["module_boundaries"]["src/a.js"] == BOUNDARY
    assert context("src/c.js")["module_boundaries"] == {}
    assert context("", "--index")["by_file"]["src/b.js"]["module_boundaries"] == [{"owner": "src/a.js"}]


def test_shared_path_coverage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SWBP_ACTIVE_DELTA_FILES", "")
    VP.APPROVED.mkdir(parents=True)
    VP.PLAN.parent.mkdir()
    owner = "src/a.js"
    family = "tests/test_chat.py::test_docs_web"
    pins = {owner: {"documents with search": [family]}}
    initial = dict(BASE, integration_tests=pins)
    nodes = [family+"[ok]", family+"[empty]"]
    assert not VP._boundary_errors(initial, nodes)
    assert VP._boundary_errors(initial, [])
    assert VP._boundary_errors(dict(initial, test_mapping={family: "src/b.js"}), nodes)
    assert VP._boundary_errors(dict(BASE, integration_tests={owner: {"search": []}}), nodes)
    VP.CONTRACTS.write_text(json.dumps(initial))
    VP.PLAN.write_text(json.dumps({"tasks": [{"file": owner}]}))
    assert VP.verdict_only_ids(nodes)==set(nodes)
    carried = _merge(tmp_path, initial, dict(BASE, erd_version=2))
    assert json.loads(carried.stdout)["integration_tests"] == pins


def test_integration_participants_trigger_verdict_and_validate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SWBP_ACTIVE_DELTA_FILES", "")
    VP.APPROVED.mkdir(parents=True)
    VP.PLAN.parent.mkdir()
    owner = "src/a.js"
    participant = "src/b.js"
    family = "tests/test_chat.py::test_docs_web"
    pins = {owner: {"documents with search": {"tests": [family], "participants": [participant]}}}
    contracts = dict(BASE, files=["src/a.js", "src/b.js", "src/c.js"], integration_tests=pins)
    nodes = [family + "[ok]", family + "[empty]"]
    assert not VP._boundary_errors(contracts, nodes)
    VP.CONTRACTS.write_text(json.dumps(contracts))
    # Touching only the participant (not the owner) still triggers the integration tests.
    VP.PLAN.write_text(json.dumps({"tasks": [{"file": participant}]}))
    assert VP.verdict_only_ids(nodes) == set(nodes)
    # Touching an unrelated file does not trigger them.
    VP.PLAN.write_text(json.dumps({"tasks": [{"file": "src/c.js"}]}))
    assert VP.verdict_only_ids(nodes) == set()
    # Invalid participant shapes fail boundary validation.
    for bad_entry in (
        {"tests": [family], "participants": []},
        {"tests": [family], "participants": [participant, participant]},
        {"tests": [family], "participants": ["src/missing.js"]},
        {"tests": [family], "participants": ["src/../bad.js"]},
        {"tests": [family], "participants": [participant], "extra": 1},
    ):
        bad_contracts = dict(BASE, integration_tests={owner: {"search": bad_entry}})
        assert VP._boundary_errors(bad_contracts, nodes), bad_entry


def test_integration_owner_reaches_freeze_and_synthesis(tmp_path):
    family = "tests/test_chat.py::test_docs_with_search"
    owner = "src/a.js"
    contracts = dict(BASE, integration_tests={
        owner: {"search": {"tests": [family], "participants": ["src/b.js"]}}
    })
    merged = tmp_path / "contracts.json"
    merged.write_text(json.dumps(contracts))
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    (new / "tests").mkdir(parents=True)
    (new / "tests/test_chat.py").write_text("def test_docs_with_search():\n    assert True\n")
    result = subprocess.run([sys.executable, str(SCRIPTS / "refreeze_delta.py"), "pin-gate",
                             "--old-root", str(old), "--new-root", str(new),
                             "--test-mapping", str(merged)], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    delta = {"changed_tests": [family], "changed_tests_granularity": "function"}
    case = family + "[web]"
    assert VP.synthesis_ownership([delta], contracts, [], {case}) == {case: owner}


def test_critical_mutations_validate_and_carry(tmp_path):
    node = "tests/test_cart.py::test_total"
    item = {"file": "src/a.js", "test": node, "find": "total + tax", "replace": "total"}
    initial = dict(BASE, critical_mutations=[item])
    assert not VP._boundary_errors(initial, [node])
    assert VP._boundary_errors(initial, [])
    for bad in (dict(item, file="../app"), dict(item, replace=item["find"]), dict(item, find="")):
        assert VP._boundary_errors(dict(BASE, critical_mutations=[bad]), [node])
    assert json.loads(_merge(tmp_path, initial, dict(BASE, erd_version=2)).stdout)["critical_mutations"] == [item]


def test_preview_prior_owner_runtime_and_success_boundary(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    VP.APPROVED.mkdir(parents=True)
    node = "tests/test_cart.py::test_generated"
    delta = dict(changed_tests=[node], changed_tests_granularity="function")
    (VP.APPROVED / "DELTA-v1.json").write_text(json.dumps({"inventory_files": ["src/old.py"]}))
    (VP.APPROVED / "ERD-DELTA-v1.md").write_text(
        f"## Test-to-file mapping\n* `{node}` -> `src/old.py`\n")
    VP.preview_ownership(delta, BASE, {node}, 1, "")
    assert not capsys.readouterr().err
    Path(".pipeline-completions.json").write_text('{"specs":{"1":{}}}')
    (VP.APPROVED / "DELTA-v2.json").write_text(json.dumps(delta))
    VP.CONTRACTS.write_text(json.dumps(BASE))
    VP.NODEIDS.write_text(node)
    VP.main(["--preview-collected-pins", "2"])
    assert node in capsys.readouterr().err
    Path("tests").mkdir()
    Path("tests/test_cart.py").write_text("def test_generated(): pass\n")
    VP.main(["--preview-collected-pins", "2"])
    assert not capsys.readouterr().err


def test_baselines_require_independent_tests_on_the_producer():
    owner = "src/a.js"
    create, update = "tests/test_x.py::test_create", "tests/test_x.py::test_update"
    consumer = BOUNDARY["consumers"]["src/b.js"][0]
    spec = dict(BOUNDARY, producer_tests=[create, update],
                baseline_tests={"create": create, "update": update})
    c = dict(BASE, module_boundaries={owner: spec},
             test_mapping={create: owner, update + "[chromium]": owner})
    ids = [create, update + "[chromium]", consumer]
    assert not VP._boundary_errors(c, ids)
    assert VP._boundary_errors(c, ids[1:])
    for invalid in ({}, {"create": create, "update": create}, {"create": consumer},
                    {"create": []}, {"": create}):
        spec["baseline_tests"] = invalid
        assert VP._boundary_errors(c, ids)
    spec["baseline_tests"] = {"update": update}
    c["test_mapping"][update] = "src/b.js"
    assert VP._boundary_errors(c, ids)


def test_decomposition_signal_counts_changed_families_only():
    from refreeze_delta import decomposition_warnings
    owner = "src/sync-merge.js"
    families = {f"tests/test_x.py::test_{i}" for i in range(7)}
    pins = {f + "[chromium]": owner for f in families}
    last = sorted(families)[-1]
    assert not list(decomposition_warnings(families - {last}, pins, ""))
    warning, = decomposition_warnings(families, pins, "")
    assert owner in warning and "7 changed" in warning
    erd = f"## Test-to-file mapping\n* `{last}` -> `src/fields.js`"
    assert not list(decomposition_warnings(families, pins, erd))
