"""selftest_gates.py — template self-tests for the two Python gate scripts.

These test the CONTROL PLANE, not the project: validate-plan.py and
check-test-surface.py are pure functions over JSON and file trees, and a
validator that wrongly passes fails open. This file is the cheap-to-carry
slice of "test the template itself" — the bash orchestration stays covered
by dry runs until an incident says otherwise (correction-log habit: tighten
from incidents, do not pre-harden speculatively). That incident arrived:
testchat M23's consult dead-ended on a schema-invalid EM diagnosis, so
consult_em is now exercised here too, via drive-consult.sh (D-71).

Deliberately NOT named test_*.py so project and control-plane suites stay
visibly separate. Production collection and execution are explicitly
confined to tests/, so this file cannot leak into the frozen oracle. Run:

    pytest scripts/selftest/selftest_gates.py -q

CI runs this in its own `selftest` job, unconditionally — the skeleton guard
does not apply because these tests need no project src/ or requirements.
"""
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
VALIDATE_PLAN = SCRIPTS / "validate-plan.py"
CHECK_SURFACE = SCRIPTS / "check-test-surface.py"
APPLY_BLOCKS = SCRIPTS / "apply-edit-blocks.py"
COMPLETION_LEDGER = SCRIPTS / "completion-ledger.py"
FLAKE_LEDGER = SCRIPTS / "flake-ledger.py"
REFREEZE_DELTA = SCRIPTS / "refreeze_delta.py"

# refreeze_delta is underscore-named precisely so its delta computation (and the
# D-116 relabel guard inside it) can be imported and unit-tested directly.
sys.path.insert(0, str(SCRIPTS))
import refreeze_delta  # noqa: E402  (SCRIPTS must be on sys.path first)

# Derived from the script under test, never hardcoded: a cap bump must not
# break these tests (it did once — 2000→2500 left two tests asserting the
# old boundary).
MAX_BRIEF = int(re.search(
    r"^MAX_BRIEF_CHARS = (\d+)", VALIDATE_PLAN.read_text(), re.M).group(1))

CONTRACTS = {
    "files": ["src/a.py", "src/b.py"],
    "entry_points": ["src.a", "src.b:handler"],
    "routes": [
        {"id": "route-items", "path": "/items"},
        {"id": "route-item", "path": "/items/{item_id}"},
    ],
}
NODEIDS = ["tests/test_a.py::test_one", "tests/test_b.py::test_two"]


def good_plan():
    return {
        "version": 1,
        "erd_version": 1,
        "tasks": [
            {
                "id": "T1",
                "file": "src/a.py",
                "depends_on": [],
                "brief": "implement a",
                "contracts": ["src.a"],
                "tests": ["tests/test_a.py::test_one"],
            },
            {
                "id": "T2",
                "file": "src/b.py",
                "depends_on": ["T1"],
                "brief": "implement b",
                "contracts": ["src.b:handler", "route-items"],
                "tests": ["tests/test_b.py::test_two"],
            },
        ],
    }


@pytest.fixture
def repo(tmp_path):
    """Minimal repo layout that validate-plan.py's cwd-relative paths expect."""
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps(CONTRACTS))
    (approved / "test-nodeids").write_text("\n".join(NODEIDS) + "\n")
    (approved / "VERSION").write_text("1\n")
    (tmp_path / "tasks").mkdir()
    return tmp_path


def run_validate(repo, plan, *args, env=None):
    (repo / "tasks" / "plan.json").write_text(json.dumps(plan))
    run_env = os.environ.copy()
    run_env.pop("SWBP_ACTIVE_DELTA_FILES", None)
    if env:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), *args],
        cwd=repo, capture_output=True, text=True, env=run_env,
    )


def run_surface(tmp_path, contracts, test_source):
    contracts_path = tmp_path / "contracts.json"
    contracts_path.write_text(json.dumps(contracts))
    tests_dir = tmp_path / "frozen-tests"
    tests_dir.mkdir()
    (tests_dir / "test_x.py").write_text(test_source)
    return subprocess.run(
        [sys.executable, str(CHECK_SURFACE),
         "--tests-dir", str(tests_dir), "--contracts", str(contracts_path)],
        capture_output=True, text=True,
    )


# --- validate-plan.py -------------------------------------------------------

def test_valid_plan_passes(repo):
    r = run_validate(repo, good_plan())
    assert r.returncode == 0, r.stderr
    assert "plan ok" in r.stdout


def test_dependency_cycle_fails(repo):
    plan = good_plan()
    plan["tasks"][0]["depends_on"] = ["T2"]
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "cycle" in r.stderr


def test_status_field_rejected(repo):
    plan = good_plan()
    plan["tasks"][0]["status"] = "done"
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "status field" in r.stderr


def test_stale_erd_version_fails(repo):
    plan = good_plan()
    plan["erd_version"] = 2
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "stale" in r.stderr


def test_unmapped_frozen_nodeid_fails(repo):
    """An unmapped node-id whose test file imports a task-owned module is a
    decomposition hole (D-57: only observably-owned tests demand a mapping)."""
    plan = good_plan()
    plan["tasks"][1]["tests"] = []
    (repo / "tests").mkdir()
    (repo / "tests" / "test_b.py").write_text(
        "import src.b\n"
        "def test_two():\n"
        "    assert True\n"
    )
    # smoke_check now lives in contracts, not in the plan
    contracts = CONTRACTS.copy()
    contracts["smoke_checks"] = {"src/b.py": "python3 -c 'import src.b'"}
    (repo / "scripts" / ".approved" / "contracts.json").write_text(json.dumps(contracts))
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "mapped to no task" in r.stderr
    assert "decomposition incomplete" in r.stderr


def test_unknown_contract_id_fails(repo):
    plan = good_plan()
    plan["tasks"][0]["contracts"] = ["src.nonexistent"]
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "unknown contract id" in r.stderr


# --- Finding-2: claim minimality (unchanged self-owned contracts) ------------
# testchat v99: a GET-side 503-mapping task claimed route:PUT/route:DELETE
# and every schema of its file, dragging unchanged behavior into the
# milestone's acceptance and over-invalidating later freezes (one task re-ran
# 20 node-ids repeatedly). A task claims only contracts a delta declared
# changed plus interfaces it directly depends on (cross-file pins, unpinned
# interfaces). The TPM's changed_contract_ids declaration is the authority.

def _repo_with_changed_contract(repo, changed_ids):
    approved = repo / "scripts" / ".approved"
    contracts = dict(CONTRACTS)
    contracts["routes"] = [
        {"id": "route-items", "path": "/items", "file": "src/b.py"},
        {"id": "route-item", "path": "/items/{item_id}", "file": "src/b.py"},
    ]
    contracts["changed_files"] = ["src/b.py"]
    (approved / "contracts.json").write_text(json.dumps(contracts))
    (approved / "DELTA-v1.json").write_text(json.dumps(
        {"changed_contract_ids": changed_ids,
         "changed_tests": [], "changed_files": ["src/b.py"]}))
    return contracts


def test_unchanged_self_owned_contract_claim_rejected(repo):
    """T2 (src/b.py) claims route-items — pinned to its OWN file but never
    declared changed in any delta: the ride-along pattern, rejected with
    the ids named so the EM revision trims them."""
    _repo_with_changed_contract(repo, ["route-item"])
    plan = good_plan()
    plan["tasks"][1]["contracts"] = ["src.b:handler", "route-items", "route-item"]
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "route-items" in r.stderr
    assert "unchanged in the active milestone delta range" in r.stderr


def test_historical_contract_change_is_not_current_claim_authority(repo):
    """A historical self-owned change cannot ride the current milestone."""
    approved = repo / "scripts" / ".approved"
    _repo_with_changed_contract(repo, ["route-items"])
    (approved / "VERSION").write_text("2\n")
    (approved / "DELTA-v2.json").write_text(json.dumps({
        "changed_contract_ids": ["route-item"],
        "changed_tests": [],
        "changed_files": ["src/b.py"],
    }))
    plan = good_plan()
    plan["erd_version"] = 2
    plan["tasks"][0]["contracts"] = []
    plan["tasks"][1]["contracts"] = ["route-items", "route-item"]
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "claims contract(s) ['route-items']" in r.stderr


def test_skipped_freeze_contract_claim_uses_full_active_range(repo):
    """Every delta since the last success remains current claim authority."""
    approved = repo / "scripts" / ".approved"
    _repo_with_changed_contract(repo, [])
    (approved / "VERSION").write_text("3\n")
    v2 = approved / "DELTA-v2.json"
    v3 = approved / "DELTA-v3.json"
    v2.write_text(json.dumps({
        "changed_contract_ids": ["route-items"],
        "changed_tests": [],
        "changed_files": ["src/b.py"],
    }))
    v3.write_text(json.dumps({
        "changed_contract_ids": ["route-item"],
        "changed_tests": [],
        "changed_files": ["src/b.py"],
    }))
    plan = good_plan()
    plan["erd_version"] = 3
    plan["tasks"][0]["contracts"] = []
    plan["tasks"][1]["contracts"] = ["route-items", "route-item"]
    r = run_validate(repo, plan, env={
        "SWBP_ACTIVE_DELTA_FILES": f"{v2}\n{v3}\n",
    })
    assert r.returncode == 0, r.stderr


def test_changed_contract_claim_allowed(repo):
    """An id the delta declared changed is claimable by the task owning its
    file — the milestone's own surface."""
    _repo_with_changed_contract(repo, ["route-item"])
    plan = good_plan()
    plan["tasks"][0]["contracts"] = []
    plan["tasks"][1]["contracts"] = ["route-item"]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


def test_cross_file_pinned_claim_allowed(repo):
    """An unchanged contract pinned to ANOTHER file is a directly-required
    interface — the dependency channel, not a ride-along. T1 (src/a.py)
    may claim route-items owned by src/b.py unchanged."""
    _repo_with_changed_contract(repo, ["route-item"])
    plan = good_plan()
    plan["tasks"][0]["contracts"] = ["route-items"]
    plan["tasks"][1]["contracts"] = ["route-item"]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


def test_claim_gate_inert_without_delta_stack(repo):
    """Greenfield: no DELTA files yet means no TPM declaration to enforce
    against — every claim rides (the existing good_plan fixture passes
    unchanged)."""
    r = run_validate(repo, good_plan())
    assert r.returncode == 0, r.stderr


# --- Claim authority in the EM's active ERD context (D-173) -----------------
# The ride-along gate above names the offending ids on REJECTION; the
# vortex v14/v15 double-halt showed a weak EM still cannot reliably trim
# from a rejection alone, so the TPM hand-wrote a negative allow-list
# errata into the ERD-DELTA. The structural fix surfaces the same union
# (delta_changed_contract_ids over the active range) in the context the EM
# already reads, so the claim set is explicit in the input.

def _active_erd_context(repo, *delta_names):
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--active-erd-context",
         *[f"scripts/.approved/{name}" for name in delta_names]],
        cwd=repo, capture_output=True, text=True,
    )


def test_active_erd_context_surfaces_changed_contracts(repo):
    """The changed set is rendered into the EM's ERD context: the changed
    id is listed, the unchanged self-owned id is not, and the claim rule
    names the gate it is steering against."""
    approved = repo / "scripts" / ".approved"
    (approved / "DELTA-v1.json").write_text(json.dumps({
        "changed_contract_ids": ["src.b:handler"],
        "changed_tests": [], "changed_files": ["src/b.py"],
    }))
    (approved / "ERD-DELTA.md").write_text("# ERD-DELTA\nchange b\n")
    r = _active_erd_context(repo, "DELTA-v1.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "## Changed contracts (machine-computed from the active DELTA range)" \
        in r.stdout
    assert "`src.b:handler`" in r.stdout
    assert "- `src.a`" not in r.stdout
    assert "must not be claimed" in r.stdout
    # The prose slice stays intact ahead of the machine section.
    assert "# ERD-DELTA\nchange b" in r.stdout


def test_active_erd_context_empty_changed_set_forbids_self_owned_claims(repo):
    """A delta that changes no contracts says so explicitly — the exact
    case where a weak EM is most tempted to claim its file's whole
    registered surface."""
    approved = repo / "scripts" / ".approved"
    (approved / "DELTA-v1.json").write_text(json.dumps({
        "changed_contract_ids": [],
        "changed_tests": ["tests/test_b.py::test_two"],
        "changed_files": ["src/b.py"],
    }))
    (approved / "ERD-DELTA.md").write_text("# ERD-DELTA\ntests only\n")
    r = _active_erd_context(repo, "DELTA-v1.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "declare NO contracts changed" in r.stdout
    assert "Claim no self-owned contract" in r.stdout


def test_active_erd_context_unions_skipped_freeze_range(repo):
    """A skipped-freeze milestone (every delta since the last success) is
    the union of its changed sets — the same D-138 range the gate enforces,
    so the EM's input and the gate's authority cannot drift."""
    approved = repo / "scripts" / ".approved"
    (approved / "VERSION").write_text("3\n")
    (approved / "DELTA-v1.json").write_text(json.dumps({
        "changed_contract_ids": ["src.a"],
        "changed_tests": [], "changed_files": ["src/a.py"],
    }))
    (approved / "DELTA-v2.json").write_text(json.dumps({
        "changed_contract_ids": ["src.b:handler"],
        "changed_tests": [], "changed_files": ["src/b.py"],
    }))
    (approved / "DELTA-v3.json").write_text(json.dumps({
        "changed_contract_ids": [],
        "changed_tests": ["tests/test_a.py::test_one"],
        "changed_files": ["src/a.py"],
    }))
    (approved / "ERD-DELTA.md").write_text("# ERD-DELTA\nrange\n")
    r = _active_erd_context(repo, "DELTA-v1.json", "DELTA-v2.json",
                            "DELTA-v3.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "`src.a`" in r.stdout
    assert "`src.b:handler`" in r.stdout


def test_file_outside_build_lane_fails(repo):
    plan = good_plan()
    plan["tasks"][0]["file"] = "tests/test_a.py"
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "build lane" in r.stderr


def test_duplicate_task_file_fails(repo):
    plan = good_plan()
    plan["tasks"][1]["file"] = "src/a.py"
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "one file per task" in r.stderr


def test_topo_respects_dependencies(repo):
    r = run_validate(repo, good_plan(), "--topo")
    assert r.returncode == 0, r.stderr
    order = r.stdout.split()
    assert order.index("T1") < order.index("T2")


def test_gate_paths_overrides_build_lane(repo):
    (repo / ".gate-paths").write_text("build=app/\ntest=spec/\n")
    contracts = dict(CONTRACTS, files=["app/a.py", "app/b.py"])
    (repo / "scripts" / ".approved" / "contracts.json").write_text(json.dumps(contracts))
    plan = good_plan()
    plan["tasks"][0]["file"] = "app/a.py"
    plan["tasks"][1]["file"] = "app/b.py"
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


def test_dag_brief_forward_dependency_fails(repo):
    """A brief that references a file created by a downstream task is rejected."""
    plan = good_plan()
    # T1 brief references src/b.py, which T2 creates — but T2 is not an ancestor of T1
    plan["tasks"][0]["brief"] = "implement a, load config from src/b.py"
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "src/b.py" in r.stderr
    assert "not an ancestor" in r.stderr


def test_smoke_check_prose_rejected(repo):
    """A contracts.smoke_checks value that is prose (not a shell command) is rejected."""
    contracts = CONTRACTS.copy()
    contracts["smoke_checks"] = {"src/b.py": "Verify that src/b.py contains a handler function"}
    (repo / "scripts" / ".approved" / "contracts.json").write_text(json.dumps(contracts))
    # remove the node-id for T2 so it doesn't fail on "unmapped" before reaching smoke check
    (repo / "scripts" / ".approved" / "test-nodeids").write_text("tests/test_a.py::test_one\n")
    plan = good_plan()
    plan["tasks"][1]["tests"] = []
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "not a valid shell command" in r.stderr


def test_smoke_check_valid_command_passes(repo):
    """A valid shell command in contracts.smoke_checks passes the gate."""
    contracts = CONTRACTS.copy()
    contracts["smoke_checks"] = {"src/b.py": "grep -q 'handler' src/b.py"}
    (repo / "scripts" / ".approved" / "contracts.json").write_text(json.dumps(contracts))
    (repo / "scripts" / ".approved" / "test-nodeids").write_text("tests/test_a.py::test_one\n")
    plan = good_plan()
    plan["tasks"][1]["tests"] = []
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "not a valid shell command" not in r.stderr


def test_smoke_check_injection_does_not_execute(repo, tmp_path):
    """A smoke_checks value whose first token is a command-substitution must
    NOT execute on the host during validation (blocker #2). The token is
    passed to `command -v` as data, so the payload never runs; the value is
    still rejected (it is not a real executable)."""
    canary = tmp_path / "CANARY"
    contracts = CONTRACTS.copy()
    # A single whitespace-free token (so split()[0] is the whole payload) that
    # would `touch` the canary if interpolated into the shell word — ${IFS}
    # supplies the argument separator without a literal space.
    contracts["smoke_checks"] = {"src/b.py": "foo;touch${IFS}" + str(canary)}
    (repo / "scripts" / ".approved" / "contracts.json").write_text(json.dumps(contracts))
    (repo / "scripts" / ".approved" / "test-nodeids").write_text("tests/test_a.py::test_one\n")
    plan = good_plan()
    plan["tasks"][1]["tests"] = []
    r = run_validate(repo, plan)
    assert not canary.exists(), "smoke_check payload executed on the host (injection)"
    assert r.returncode == 1
    assert "not a valid shell command" in r.stderr


def test_brief_over_max_chars_rejected(repo):
    """A brief exceeding MAX_BRIEF_CHARS is rejected."""
    plan = good_plan()
    plan["tasks"][0]["brief"] = "x" * (MAX_BRIEF + 1)
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert f"{MAX_BRIEF + 1} chars" in r.stderr
    assert "Rule 8" in r.stderr


def test_brief_at_max_chars_passes(repo):
    """A brief exactly at MAX_BRIEF_CHARS passes."""
    plan = good_plan()
    plan["tasks"][0]["brief"] = "x" * MAX_BRIEF
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


def test_regression_key_rejected(repo):
    """D-57: the EM never emits the carried-forward bucket — the shell
    computes it. A plan carrying a 'regression' key is rejected outright."""
    plan = good_plan()
    plan["regression"] = ["tests/test_page.py::test_carried"]
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "regression" in r.stderr
    assert "never emits" in r.stderr


def test_carried_forward_auto_assigned(repo):
    """D-57: an unmapped node-id with no ownership signal (no task-owned
    import, no claimed route) is a carried-forward regression test — the
    plan passes with it unmapped, and validate reports the auto-assignment."""
    (repo / "scripts" / ".approved" / "test-nodeids").write_text(
        "\n".join(NODEIDS + ["tests/test_page.py::test_carried"]) + "\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_page.py").write_text(
        "from src.main import app\n"  # pre-existing module, not in inventory
        "def test_carried():\n"
        "    assert True\n"
    )
    plan = good_plan()
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "1 carried-forward" in r.stderr


def test_unmapped_route_test_fails(repo):
    """D-57 ownership via routes: an unmapped node-id whose test hits a
    route some task claims belongs to this delta and must be mapped."""
    contracts = dict(CONTRACTS, routes=[
        {"id": "route-items", "method": "GET", "path": "/items"},
    ])
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(contracts))
    (repo / "scripts" / ".approved" / "test-nodeids").write_text(
        "\n".join(NODEIDS + ["tests/test_items.py::test_list"]) + "\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_items.py").write_text(
        "def test_list(client):\n"
        "    assert client.get('/items').status_code == 200\n"
    )
    plan = good_plan()  # T2 claims route-items; test_list is unmapped
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "tests/test_items.py::test_list" in r.stderr
    assert "decomposition incomplete" in r.stderr


# --- route reachability (testchat M5) ----------------------------------------

ROUTE_CONTRACTS = {
    "files": ["src/a.py", "src/b.py"],
    "entry_points": ["src.a", "src.b:handler"],
    "routes": [
        {"id": "route:GET /widgets", "method": "GET", "path": "/widgets"},
    ],
}
ROUTE_NODEIDS = [
    "tests/test_w.py::test_service",
    "tests/test_w.py::test_route",
]


def route_repo(repo, test_source):
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(ROUTE_CONTRACTS))
    (repo / "scripts" / ".approved" / "test-nodeids").write_text(
        "\n".join(ROUTE_NODEIDS) + "\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_w.py").write_text(test_source)


def route_plan(t1_tests, t2_tests):
    return {
        "version": 1,
        "erd_version": 1,
        "tasks": [
            {
                "id": "T1",
                "file": "src/a.py",
                "depends_on": [],
                "brief": "implement service layer",
                "contracts": ["src.a"],
                "tests": t1_tests,
            },
            {
                "id": "T2",
                "file": "src/b.py",
                "depends_on": ["T1"],
                "brief": "implement route",
                "contracts": ["src.b:handler", "route:GET /widgets"],
                "tests": t2_tests,
            },
        ],
    }


def test_route_test_scheduled_before_route_exists_fails(repo):
    """testchat M5: a test hitting a route was mapped to the service task, but
    the route is created by a LATER task — the test can never pass there."""
    route_repo(repo, (
        "def test_service(client):\n"
        "    assert client.get('/widgets').status_code == 200\n"
        "def test_route(client):\n"
        "    assert True\n"
    ))
    plan = route_plan(
        t1_tests=["tests/test_w.py::test_service"],  # hits the route — wrong task
        t2_tests=["tests/test_w.py::test_route"],
    )
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "route:GET /widgets" in r.stderr
    assert "dependency closure" in r.stderr
    assert "T2" in r.stderr


def test_route_test_mapped_to_claiming_task_passes(repo):
    """The same route-hitting test mapped to the task that claims the route."""
    route_repo(repo, (
        "def test_service(client):\n"
        "    assert True\n"
        "def test_route(client):\n"
        "    assert client.get('/widgets').status_code == 200\n"
    ))
    plan = route_plan(
        t1_tests=["tests/test_w.py::test_service"],
        t2_tests=["tests/test_w.py::test_route"],
    )
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


def test_browser_test_auto_placed_at_final_task(repo):
    """M35: a browser (Playwright-importing) test mapped to a NON-final task
    is moved to the DAG's final task by the gate, not rejected — the
    placement is deterministic, so it is gate-owned (D-64). The fix is
    written back to tasks/plan.json so downstream readers see it."""
    (repo / "tests").mkdir()
    (repo / "tests" / "test_browser.py").write_text(
        "from playwright.sync_api import sync_playwright\n"
        "def test_sees_page():\n"
        "    assert True\n"
    )
    (repo / "scripts" / ".approved" / "test-nodeids").write_text(
        "tests/test_a.py::test_one\n"
        "tests/test_b.py::test_two\n"
        "tests/test_browser.py::test_sees_page\n"
    )
    plan = good_plan()
    plan["tasks"][0]["tests"] = [
        "tests/test_a.py::test_one",
        "tests/test_browser.py::test_sees_page",
    ]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "gate-owned placement (test_mapping/D-64/D-131)" in r.stderr
    assert "T1 -> T2" in r.stderr
    on_disk = json.loads((repo / "tasks" / "plan.json").read_text())
    placed = [t["id"] for t in on_disk["tasks"]
              if "tests/test_browser.py::test_sees_page" in t["tests"]]
    assert placed == ["T2"]
    assert "tests/test_browser.py::test_sees_page" not in on_disk["tasks"][0]["tests"]


def test_revised_plan_cannot_swap_out_a_required_parameter_case(repo):
    approved = repo / "scripts/.approved"
    family = "tests/test_ui.py::test_drag"
    owed, sibling, extra = (family + suffix for suffix in ("[left]", "[right]", "[extra]"))
    (approved / "test-nodeids").write_text("\n".join([*NODEIDS, owed, sibling, extra]))
    (approved / "DELTA-v1.json").write_text(json.dumps({
        "changed_contract_ids": ["src.a", "src.b:handler", "route-items"],
        "changed_tests": [owed, sibling, family + "[retired]"],
        "changed_tests_granularity": "function",
    }))
    plan = good_plan()
    plan["tasks"][0]["tests"].extend([owed, sibling])
    result = run_validate(repo, plan)
    assert result.returncode == 0, result.stderr
    plan["version"] += 1
    plan["tasks"][0]["tests"][-1] = extra
    result = run_validate(repo, plan)
    assert result.returncode == 1
    assert f"required milestone tests missing from the plan: {[sibling]}" in result.stderr


def test_pins_for_multiple_owners_settle_in_one_validation(repo):
    approved = repo / "scripts/.approved"
    plan = good_plan()
    tasks = plan["tasks"]
    for i, name in enumerate(("c", "d"), 3):
        tasks.append(dict(id=f"T{i}", file=f"src/{name}.py", depends_on=[f"T{i-1}"],
                          brief=f"implement {name}", contracts=[f"src.{name}"],
                          tests=[f"tests/test_{name}.py::test_original"]))
    pins = {f"tests/test_shared.py::test_pin_{task['id']}": task["file"]
            for task in tasks[:3]}
    expected = {t["file"]: set(t["tests"]) for t in tasks}
    for node, owner in pins.items():
        expected[owner].add(node)
    tasks[-1]["tests"].extend(pins)
    contracts = dict(CONTRACTS, files=list(expected), test_mapping=pins,
                     entry_points=[*CONTRACTS["entry_points"], "src.c", "src.d"])
    (approved / "contracts.json").write_text(json.dumps(contracts))
    (approved / "test-nodeids").write_text("\n".join(n for t in tasks for n in t["tests"]))

    result = run_validate(repo, plan)
    assert result.returncode == 0, result.stderr
    path = repo / "tasks/plan.json"
    first = path.read_bytes()
    assert {t["file"]: set(t["tests"]) for t in json.loads(first)["tasks"]} == expected
    result = subprocess.run([sys.executable, str(VALIDATE_PLAN)], cwd=repo, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert path.read_bytes() == first


def test_ledger_fingerprints_the_validated_plan_the_task_loop_used(repo):
    """everything v24 (2026-12-06): gate-owned placement moved pinned tests
    onto T6 in memory only. The task loop wrote T6.fp from that validated
    view (`--task --field fingerprint`), the ledger fingerprinted the raw
    tasks/plan.json, and `record` died "fingerprint is missing or stale"
    after a green run. Both now read the same view (`--validated`)."""
    (repo / "tests").mkdir()
    (repo / "tests" / "test_browser.py").write_text(
        "from playwright.sync_api import sync_playwright\n"
        "def test_sees_page():\n    assert True\n")
    (repo / "scripts" / ".approved" / "test-nodeids").write_text(
        "tests/test_a.py::test_one\ntests/test_b.py::test_two\n"
        "tests/test_browser.py::test_sees_page\n")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("A = 1\n")
    (repo / "src" / "b.py").write_text("B = 1\n")
    plan = good_plan()
    plan["tasks"][0]["tests"] = ["tests/test_a.py::test_one",
                                 "tests/test_browser.py::test_sees_page"]
    (repo / "tasks" / "plan.json").write_text(json.dumps(plan))
    env = {k: v for k, v in os.environ.items() if k != "SWBP_ACTIVE_DELTA_FILES"}
    state = repo / ".pipeline-state" / "tasks"
    state.mkdir(parents=True)
    for tid in ("T1", "T2"):
        fp = subprocess.run(
            [sys.executable, str(VALIDATE_PLAN), "--task", tid, "--field",
             "fingerprint"], cwd=repo, env=env, capture_output=True, text=True)
        assert fp.returncode == 0, fp.stderr
        output = repo / next(t["file"] for t in plan["tasks"] if t["id"] == tid)
        (state / f"{tid}.sha256").write_text(hashlib.sha256(output.read_bytes()).hexdigest())
        (state / f"{tid}.fp").write_text(fp.stdout)
        (state / f"{tid}.status").write_text("done\n")
    snap = subprocess.run([sys.executable, str(VALIDATE_PLAN), "--validated"],
                          cwd=repo, env=env, capture_output=True, text=True)
    assert snap.returncode == 0, snap.stderr
    (repo / "plan-validated.json").write_text(snap.stdout)
    for task in json.loads(snap.stdout)["tasks"]:
        (state / f"{task['id']}.accepted").write_text(json.dumps({
            "file_sha256": (state / f"{task['id']}.sha256").read_text().strip(), "how": "ran", "spec": 1,
            "tests": len(task["tests"]), "smoke": True}))

    def record(plan_path):
        return subprocess.run(
            [sys.executable, str(COMPLETION_LEDGER), "record",
             "--spec-version", "1", "--ledger", str(repo / "ledger.json"),
             "--plan", str(plan_path), "--task-state", str(state)],
            cwd=repo, capture_output=True, text=True)

    raw = record(repo / "tasks" / "plan.json")
    assert raw.returncode != 0 and "stale" in raw.stderr   # the v24 failure
    r = record(repo / "plan-validated.json")
    assert r.returncode == 0, r.stderr


def test_both_ledger_calls_read_the_validated_plan():
    source = (SCRIPTS / "orchestrate.sh").read_text()
    for action in ("restore", "record"):
        i = source.index(f'python3 "$COMPLETION_LEDGER_TOOL" {action} \\')
        call = source[i:source.index("|| die", i)]
        assert '--plan "$STATE_DIR/plan-validated.json"' in call, action
        snap = source.rindex("validate-plan.py\" --validated >", 0, i)
        assert i - snap < 400, action


# --- C9: the completion row the audit judged is the one committed ------------
# adherence_gate records the row into a copy of the ledger, then the audit
# judges that copy. The success path keeps the copy only while nothing the
# record reads has changed (record_inputs); any change records again, which
# re-checks every accepted digest against the current bytes.

def _ledger_functions():
    source = (SCRIPTS / "orchestrate.sh").read_text()
    start = source.index("record_inputs() {")
    return source[start:source.index("# END role gate", start)]


LEDGER_RUN = r'''
set -euo pipefail
STATE_DIR=.pipeline-state TASK_STATE=.pipeline-state/tasks COMPLETION_LEDGER=.pipeline-completions.json
BUILD_DIRS=(src/) FROZEN_V=2 PLANE_DIR="$1" COMPLETION_LEDGER_TOOL="$1/scripts/completion-ledger.py"
die() { echo "DIE: $*"; exit 3; }
%s
proposed="$STATE_DIR/completions-proposed.json"
cp "$COMPLETION_LEDGER" "$proposed"
python3 "$PLANE_DIR/scripts/validate-plan.py" --validated > "$STATE_DIR/plan-validated.json"
python3 "$COMPLETION_LEDGER_TOOL" record --spec-version "$FROZEN_V" --ledger "$proposed" \
  --plan "$STATE_DIR/plan-validated.json" --task-state "$TASK_STATE" >/dev/null
record_inputs > "$STATE_DIR/record-inputs"
eval "$2"
if ! keep_judged_ledger; then
  python3 "$PLANE_DIR/scripts/validate-plan.py" --validated > "$STATE_DIR/plan-validated.json" || die "validate"
  python3 "$COMPLETION_LEDGER_TOOL" record --spec-version "$FROZEN_V" --ledger "$COMPLETION_LEDGER" \
    --plan "$STATE_DIR/plan-validated.json" --task-state "$TASK_STATE" || die "record"
fi
'''


def _ledger_app(repo):
    (repo / "src").mkdir()
    (repo / "src/a.py").write_text("A = 1\n")
    (repo / "src/b.py").write_text("B = 1\n")
    (repo / "tasks/plan.json").write_text(json.dumps(good_plan()))
    env = {k: v for k, v in os.environ.items() if k != "SWBP_ACTIVE_DELTA_FILES"}
    snap = subprocess.run([sys.executable, str(VALIDATE_PLAN), "--validated"],
                          cwd=repo, env=env, capture_output=True, text=True)
    assert snap.returncode == 0, snap.stderr
    state = repo / ".pipeline-state/tasks"
    state.mkdir(parents=True)
    for task in json.loads(snap.stdout)["tasks"]:
        digest = hashlib.sha256((repo / task["file"]).read_bytes()).hexdigest()
        fp = hashlib.sha256(json.dumps(task, sort_keys=True).encode()).hexdigest()
        (state / f"{task['id']}.sha256").write_text(digest)
        (state / f"{task['id']}.fp").write_text(fp + "\n")
        (state / f"{task['id']}.status").write_text("done\n")
        (state / f"{task['id']}.accepted").write_text(json.dumps({
            "file_sha256": digest, "how": "ran", "spec": 2, "tests": len(task["tests"]), "smoke": True}))
    (repo / ".pipeline-completions.json").write_text('{"schema_version": 1, "specs": {}}\n')
    return env


def _run_ledger(repo, env, between=":"):
    return subprocess.run(["bash", "-c", LEDGER_RUN % _ledger_functions(), "x", str(SCRIPTS.parent), between],
                          cwd=repo, env=env, capture_output=True, text=True)


def test_success_keeps_the_ledger_the_audit_judged(repo):
    env = _ledger_app(repo)
    reference = repo / "reference.json"
    reference.write_bytes((repo / ".pipeline-completions.json").read_bytes())
    r = _run_ledger(repo, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "kept the record the audit judged" in r.stdout
    subprocess.run([sys.executable, str(COMPLETION_LEDGER), "record", "--spec-version", "2",
                    "--ledger", str(reference), "--plan", ".pipeline-state/plan-validated.json",
                    "--task-state", ".pipeline-state/tasks"], cwd=repo, check=True, capture_output=True)
    assert (repo / ".pipeline-completions.json").read_bytes() == reference.read_bytes()
    assert not (repo / ".pipeline-state/completions-proposed.json").exists()


@pytest.mark.parametrize("between, outcome", [
    ("echo 'A = 9' > src/a.py", "DIE: record"),             # accepted bytes changed
    ("echo junk > .pipeline-state/tasks/T2.fp", "DIE: record"),  # evidence changed
    ("echo extra >> tasks/plan.json", "DIE: validate"),     # plan changed
    ("echo '{\"schema_version\": 1, \"specs\": {\"1\": {}}}' > .pipeline-completions.json", "DIE: record"),
    ("mkdir -p src/x && echo 'X = 1' > src/x/new.py", "recorded 2 task(s)"),  # new code, still valid
])
def test_success_records_again_when_an_input_changed_after_the_audit(repo, between, outcome):
    env = _ledger_app(repo)
    r = _run_ledger(repo, env, between)
    assert "inputs changed after the audit" in r.stdout, r.stdout + r.stderr
    assert outcome in r.stdout + r.stderr


def test_the_gate_digests_the_inputs_right_after_its_record():
    source = (SCRIPTS / "orchestrate.sh").read_text()
    gate = source[source.index("adherence_gate() {"):source.index("# END role gate")]
    record = gate.index('--plan "$STATE_DIR/plan-validated.json" --task-state "$TASK_STATE"')
    digest = gate.index('record_inputs > "$STATE_DIR/record-inputs"')
    audit = gate.index("adherence_audit.py\" --gate")
    assert record < digest < audit
    assert "  if ! keep_judged_ledger; then\n" in source


def test_browser_test_already_on_final_task_untouched(repo):
    """A browser test already mapped to the final task is left alone."""
    (repo / "tests").mkdir()
    (repo / "tests" / "test_browser.py").write_text(
        "from playwright.sync_api import sync_playwright\n"
        "def test_sees_page():\n"
        "    assert True\n"
    )
    (repo / "scripts" / ".approved" / "test-nodeids").write_text(
        "tests/test_a.py::test_one\n"
        "tests/test_b.py::test_two\n"
        "tests/test_browser.py::test_sees_page\n"
    )
    plan = good_plan()
    plan["tasks"][1]["tests"] = [
        "tests/test_b.py::test_two",
        "tests/test_browser.py::test_sees_page",
    ]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr
    on_disk = json.loads((repo / "tasks" / "plan.json").read_text())
    by_id = {t["id"]: t for t in on_disk["tasks"]}
    assert "tests/test_browser.py::test_sees_page" in by_id["T2"]["tests"]


def test_d64_leaves_mapping_pinned_nodeid_at_owner(repo):
    """M35b regression: a node-id PINNED by contracts.test_mapping to a
    NON-final task stays at its pinned owner — D-64 is the fallback for
    unpinned browser node-ids only, and must not sweep a pinned one off
    its owner. (The v84 run died here: T1's pinned tests were moved to
    the final task, the emptied plan was persisted after "plan ok", and
    the re-validation on the committed plan failed the acceptance gate.)"""
    (repo / "tests").mkdir()
    (repo / "tests" / "test_browser.py").write_text(
        "from playwright.sync_api import sync_playwright\n"
        "def test_sees_page():\n"
        "    assert True\n"
    )
    (repo / "scripts" / ".approved" / "test-nodeids").write_text(
        "tests/test_a.py::test_one\n"
        "tests/test_b.py::test_two\n"
        "tests/test_browser.py::test_sees_page\n"
    )
    contracts = dict(CONTRACTS)
    contracts["test_mapping"] = {
        "tests/test_a.py::test_one": "src/a.py",
        "tests/test_b.py::test_two": "src/b.py",
        "tests/test_browser.py::test_sees_page": "src/a.py",
    }
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(contracts))
    plan = good_plan()
    plan["tasks"][0]["tests"] = ["tests/test_browser.py::test_sees_page"]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr
    on_disk = json.loads((repo / "tasks" / "plan.json").read_text())
    by_id = {t["id"]: t for t in on_disk["tasks"]}
    assert "tests/test_browser.py::test_sees_page" in by_id["T1"]["tests"]
    assert "tests/test_browser.py::test_sees_page" not in by_id["T2"]["tests"]


def test_mapping_pins_nodeid_to_owner_task(repo):
    """M35 correction: a node-id pinned by contracts.test_mapping is
    accepted at the task owning its pinned file, wherever the EM mapped
    it — declared behavioral ownership is the authority, not the EM's
    guess. The receiving task must still gate something itself (the
    non-vacuous invariant), so a smoke check covers the emptied task."""
    contracts = dict(CONTRACTS, smoke_checks={"src/b.py": "grep -q . src/b.py"})
    contracts["test_mapping"] = {
        "tests/test_b.py::test_two": "src/a.py",
        "tests/test_a.py::test_one": "src/a.py",
    }
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(contracts))
    plan = good_plan()
    plan["tasks"][1]["tests"] = [
        "tests/test_b.py::test_two",      # mis-placed by the EM on T2
    ]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "(pinned by test_mapping)" in r.stderr
    assert "T2 -> T1" in r.stderr
    on_disk = json.loads((repo / "tasks" / "plan.json").read_text())
    by_id = {t["id"]: t for t in on_disk["tasks"]}
    assert "tests/test_b.py::test_two" in by_id["T1"]["tests"]
    assert "tests/test_b.py::test_two" not in by_id["T2"]["tests"]


def test_mapping_pinned_owner_outside_plan_fails(repo):
    """A node-id pinned to a file no task owns is a spec defect: the
    declaration says this delta must exercise a file it does not plan."""
    contracts = dict(CONTRACTS)
    contracts["test_mapping"] = {"tests/test_b.py::test_two": "src/nope.py"}
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(contracts))
    r = run_validate(repo, good_plan())
    assert r.returncode == 1
    assert "no task in this plan owns" in r.stderr


def test_d131_overmapped_unpinned_nodeid_resolved_gate_owned(repo):
    """D-131: a node-id mapped to more than one UNPINNED task is resolved
    by the gate instead of halted — the node's acceptance point is the
    mapped task that runs LAST in the DAG (its dependency closure covers
    the earlier claimants), matching the freeze's own "downstream is
    acceptable" view. The resolution is written back to plan.json and
    reported, exactly like the D-64 browser rule. testchat v88 died here:
    the storage-quarantine node was mapped to BOTH the storage task and
    the api/threads task twice in a row, and the closure repair could not
    help because the DAG vote (last mapped task) was the only sound rule."""
    plan = good_plan()
    plan["tasks"][0]["tests"] = [
        "tests/test_a.py::test_one",
        "tests/test_b.py::test_two",   # over-mapped: also on T2
    ]
    plan["tasks"][1]["tests"] = [
        "tests/test_b.py::test_two",
    ]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "T1 drops overmapped (D-131" in r.stderr
    on_disk = json.loads((repo / "tasks" / "plan.json").read_text())
    by_id = {t["id"]: t for t in on_disk["tasks"]}
    assert "tests/test_b.py::test_two" in by_id["T2"]["tests"]
    assert "tests/test_b.py::test_two" not in by_id["T1"]["tests"]


def test_d131_overmapped_pinned_nodeid_left_to_mapping(repo):
    """D-131 must never sweep a PINNED node-id off its declared owner,
    even when an earlier task also mapped it — the declared behavioral
    owner is the authority (any placement on an earlier task is simply
    freed there by the M35 relocation, not by the DAG vote)."""
    contracts = dict(CONTRACTS)
    contracts["test_mapping"] = {"tests/test_b.py::test_two": "src/a.py"}
    contracts["smoke_checks"] = {"src/b.py": "python3 -c 'import src.b'"}   # T2's own check (D-288)
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(contracts))
    plan = good_plan()
    plan["tasks"][0]["tests"] = [
        "tests/test_a.py::test_one",
        "tests/test_b.py::test_two",   # pinned to src/a.py -> T1 is owner
    ]
    plan["tasks"][1]["tests"] = [
        "tests/test_b.py::test_two",   # duplicate on a later task
    ]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr
    on_disk = json.loads((repo / "tasks" / "plan.json").read_text())
    by_id = {t["id"]: t for t in on_disk["tasks"]}
    assert "tests/test_b.py::test_two" in by_id["T1"]["tests"]
    assert "tests/test_b.py::test_two" not in by_id["T2"]["tests"]


def test_d131_overmapped_with_dag_cycle_reports_duplicate(repo):
    """If the DAG has a cycle the plan fails at the cycle gate before the
    D-131 vote ever runs — a duplicate is never silently resolved to an
    arbitrary winner."""
    plan = good_plan()
    plan["tasks"][0]["depends_on"] = ["T2"]
    plan["tasks"][1]["depends_on"] = ["T1"]
    plan["tasks"][0]["tests"] = ["tests/test_a.py::test_one"]
    plan["tasks"][1]["tests"] = [
        "tests/test_b.py::test_two",
        "tests/test_a.py::test_one",
    ]
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "dependency cycle detected" in r.stderr


def test_task_gating_nothing_rejected(repo):
    """M35 correction: a task with no mapped test and no smoke check can
    never be proven or disproven — its acceptance is theater and a broken
    implementation would sail through green. Rejected."""
    plan = good_plan()
    plan["tasks"][0]["tests"] = []
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "every task needs an acceptance signal" in r.stderr
    assert "src/a.py" in r.stderr


def run_spec_delta(staging, approved, repo, version=2):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "check-spec-delta.py"),
         "--staging", str(staging), "--approved", str(approved),
         "--repo", str(repo), "--current-version", str(version)],
        cwd=repo, capture_output=True, text=True,
    )


@pytest.fixture
def delta_repo(tmp_path):
    """approved spec at v2 + a staging dir holding the v3 delta candidate."""
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    staging = tmp_path / "scripts" / ".approved" / "incoming"
    staging.mkdir()
    (approved / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"],
        "changed_files": [],
    }))
    (approved / "test-nodeids").write_text(
        "tests/test_a.py::test_one\n")
    (approved / "PRD.md").write_text("# PRD\nAC-1\n")
    return tmp_path, approved, staging


def _stage_delta(staging, mapping):
    (staging / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"],
        "changed_files": ["src/a.py"],
        "test_mapping": mapping,
    }))
    (staging / "ERD-DELTA.md").write_text(
        "## Changed acceptance criteria\nAC-1\n"
        "## Superseded acceptance criteria\nNone\n"
        "## Changed files\nsrc/a.py\n"
        "## Test-to-file mapping\nAC-1 -> src/a.py\n"
    )


def test_spec_delta_valid_test_mapping_passes(delta_repo):
    """A test_mapping whose keys are frozen node-ids and whose pinned
    files are in contracts.files is well-formed."""
    _, approved, staging = delta_repo
    _stage_delta(staging, {"tests/test_a.py::test_one": "src/a.py"})
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "behavioral"


def test_spec_delta_mapping_unknown_nodeid_fails(delta_repo):
    """A mapping key that is not a frozen node-id is a spec defect: the
    gate cannot honor a placement for a test that does not exist."""
    _, approved, staging = delta_repo
    _stage_delta(staging, {"tests/test_a.py::test_ghost": "src/a.py"})
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 1
    assert "unknown node-id" in r.stderr


def test_spec_delta_mapping_chromium_suffix_matches_bare_nodeid(delta_repo):
    """D-116/D-124 family tolerance: testchat v106 froze test-nodeids with
    bare node-ids while contracts.test_mapping kept `name[chromium]` keys;
    the pin gate must match on the family so a suffixed key pins a bare
    frozen node-id (and vice versa)."""
    _, approved, staging = delta_repo
    _stage_delta(staging, {"tests/test_a.py::test_one[chromium]": "src/a.py"})
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "behavioral"


def test_spec_delta_mapping_bare_key_matches_parametric_nodeid(delta_repo):
    """The reverse flip — a bare key must also pin a frozen node-id frozen
    with a `[chromium]` suffix (collection shape flips both ways)."""
    _, approved, staging = delta_repo
    (approved / "test-nodeids").write_text(
        "tests/test_a.py::test_one[chromium]\n")
    _stage_delta(staging, {"tests/test_a.py::test_one": "src/a.py"})
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "behavioral"


def test_spec_delta_mapping_pins_a_test_added_by_this_freeze(delta_repo):
    """2026-12-06: the key check read only the PREVIOUS freeze's node-ids,
    so a pin on a test this freeze adds was refused as unknown. Keys are
    checked against the suite as it will be after the freeze."""
    _, approved, staging = delta_repo
    (staging / "tests").mkdir()
    (staging / "tests" / "test_a.py").write_text(
        "def test_one():\n    pass\n\n\ndef test_new():\n    pass\n")
    _stage_delta(staging, {"tests/test_a.py::test_new": "src/a.py",
                           "tests/test_a.py::test_one": "src/a.py"})
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr


def test_spec_delta_mapping_pin_on_a_test_this_freeze_removes_fails(delta_repo):
    """The reverse: a test dropped from its restaged file (or its file
    listed in REMOVED) leaves the suite, so a pin on it is a ghost."""
    _, approved, staging = delta_repo
    (approved / "test-nodeids").write_text(
        "tests/test_a.py::test_one\ntests/test_b.py::test_two\n")
    (staging / "tests").mkdir()
    (staging / "tests" / "test_a.py").write_text("def test_other():\n    pass\n")
    (staging / "REMOVED").write_text("tests/test_b.py\n")
    _stage_delta(staging, {"tests/test_a.py::test_one": "src/a.py",
                           "tests/test_b.py::test_two": "src/a.py"})
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 1
    assert "unknown node-id tests/test_a.py::test_one" in r.stderr
    assert "unknown node-id tests/test_b.py::test_two" in r.stderr


def test_spec_delta_mapping_check_reports_an_unparseable_staged_test(delta_repo):
    _, approved, staging = delta_repo
    (staging / "tests").mkdir()
    (staging / "tests" / "test_a.py").write_text("def test_one(:\n")
    _stage_delta(staging, {"tests/test_a.py::test_one": "src/a.py"})
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 1
    assert "tests/test_a.py does not parse" in r.stderr


def test_spec_delta_mapping_file_outside_inventory_fails(delta_repo):
    """A mapping pinned to a file outside contracts.files claims the
    delta exercises work the freeze does not plan."""
    _, approved, staging = delta_repo
    _stage_delta(staging, {"tests/test_a.py::test_one": "src/nope.py"})
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 1
    assert "not in contracts.files" in r.stderr


def test_spec_delta_rejects_accumulated_prior_milestone_inventory(delta_repo):
    """A one-file milestone must not silently retain old inventory members.
    Every planned file is either changed now or explicitly no-edit; otherwise
    mechanical synthesis recreates irrelevant tasks for prior milestones."""
    _, approved, staging = delta_repo
    (staging / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py", "src/old.py"],
        "changed_files": ["src/a.py"],
        "test_mapping": {"tests/test_a.py::test_one": "src/a.py"},
    }))
    (staging / "ERD-DELTA.md").write_text(
        "## Changed acceptance criteria\nAC-1\n"
        "## Superseded acceptance criteria\nNone\n"
        "## Changed files\nsrc/a.py\n"
        "## Test-to-file mapping\nAC-1 -> src/a.py\n"
    )
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 1
    assert "src/old.py" in r.stderr
    assert "accumulated prior-milestone files" in r.stderr


def test_spec_delta_allows_explicit_no_edit_inventory_member(delta_repo):
    """An acceptance-only file is relevant when the TPM names it no-edit;
    the minimality gate rejects unexplained carry, not deliberate ratification."""
    _, approved, staging = delta_repo
    (staging / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py", "src/ratified.py"],
        "changed_files": ["src/a.py"],
        "no_edit_files": ["src/ratified.py"],
        "test_mapping": {"tests/test_a.py::test_one": "src/a.py"},
    }))
    (staging / "ERD-DELTA.md").write_text(
        "## Changed acceptance criteria\nAC-1\n"
        "## Superseded acceptance criteria\nNone\n"
        "## Changed files\nsrc/a.py\n"
        "## Test-to-file mapping\nAC-1 -> src/a.py\n"
    )
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr


def _stage_pinned_delta(staging, routes):
    (staging / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"],
        "changed_files": ["src/a.py"],
        "routes": routes,
    }))
    (staging / "ERD-DELTA.md").write_text(
        "## Changed acceptance criteria\nAC-1\n"
        "## Superseded acceptance criteria\nNone\n"
        "## Changed files\nsrc/a.py\n"
        "## Test-to-file mapping\nAC-1 -> src/a.py\n"
    )


def test_spec_delta_new_pinned_entry_passes_pin_gate(delta_repo):
    """A new or changed entry carrying a src/*.py file pin (D-120) is
    well-formed — the pin is what makes the milestone slice possible."""
    _, approved, staging = delta_repo
    _stage_pinned_delta(staging, [
        {"id": "route:GET /a", "path": "/a", "method": "GET",
         "file": "src/a.py"},
    ])
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("pin,valid", [
    ("app/a.py", True), ("shared/a.py", True), ("src/a.py", False), ("app/../a.py", False),
    ("app/a.js", False), ("application/a.py", False),
])
def test_spec_delta_pin_uses_configured_source_folder(delta_repo, pin, valid):
    repo, approved, staging = delta_repo
    (repo / ".gate-paths").write_text("build=./app/ ./shared/\n")
    _stage_pinned_delta(staging, [{"id": "route:GET /a", "file": pin}])
    result = run_spec_delta(staging, approved, repo)
    assert result.returncode == (0 if valid else 1), result.stderr
    if not valid:
        assert "app/...py or shared/...py path" in result.stderr


def test_spec_delta_new_unpinned_entry_fails_pin_gate(delta_repo):
    """A new or changed entry without a file pin defeats the slice: the EM
    would silently lose the entry's body when files outside the milestone
    inventory are trimmed."""
    _, approved, staging = delta_repo
    _stage_pinned_delta(staging, [
        {"id": "route:GET /a", "path": "/a", "method": "GET"},
    ])
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 1
    assert "carries no file pin" in r.stderr
    assert "(D-120)" in r.stderr


def test_spec_delta_carried_unchanged_entry_exempt_from_pin_gate(delta_repo):
    """Carried-unchanged entries (byte-identical to the frozen copy) keep
    the slice safe without a pin: nothing new is being added, so nothing
    can be lost by the trim."""
    _, approved, staging = delta_repo
    (approved / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"],
        "changed_files": [],
        "routes": [{"id": "route:GET /a", "path": "/a", "method": "GET"}],
    }))
    _stage_pinned_delta(staging, [
        {"id": "route:GET /a", "path": "/a", "method": "GET"},
        {"id": "route:POST /b", "path": "/b", "method": "POST",
         "file": "src/a.py"},
    ])
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr


# --- D-122: DELTA-vN bookkeeping completeness -------------------------------
# The DELTA-vN file is the orchestrator's ONLY scope source (subtree reset,
# verdict scope, red-check). A freeze whose changes the bookkeeping cannot
# see is lost to the run — the v82 class: ERD-DELTA.md claimed a test
# UPDATED while the freeze staged no bytes for its file, so DELTA-v82
# recorded changed_tests: [] and the milestone's stated work was invisible.
# Ergo: a claimed update must ship its bytes, and a contracts change must
# carry visible scope (declared changed_files, staged test bytes, or entry
# deltas) or the freeze is a lie-green risk.

def _stage_claim_delta(staging, marker="(UPDATED)"):
    (staging / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"],
        "changed_files": ["src/a.py"],
        "test_mapping": {"tests/test_a.py::test_one": "src/a.py"},
    }))
    (staging / "ERD-DELTA.md").write_text(
        "## Changed acceptance criteria\nAC-1\n"
        "## Superseded acceptance criteria\nNone\n"
        "## Changed files\nsrc/a.py\n"
        "## Test-to-file mapping\n"
        f"- tests/test_a.py::test_one {marker} -> src/a.py\n"
    )


def test_spec_delta_updated_claim_without_staged_bytes_fails(delta_repo):
    """The v82 shape: ERD-DELTA.md marks a frozen test UPDATED but the
    freeze stages no bytes for its file — the DELTA-vN bookkeeping would
    record no test change, and the milestone's claim vanishes from scope."""
    _, approved, staging = delta_repo
    _stage_claim_delta(staging)
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 1
    assert "(D-122)" in r.stderr
    assert "tests/test_a.py" in r.stderr


def test_spec_delta_updated_claim_with_staged_bytes_passes(delta_repo):
    """A claimed update that actually stages changed bytes for the test's
    file is complete: the DELTA-vN walk will see it."""
    _, approved, staging = delta_repo
    repo = staging.parents[2]
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("def test_one():\n    assert True\n")
    (staging / "tests").mkdir()
    (staging / "tests" / "test_a.py").write_text("def test_one():\n    assert False\n")
    _stage_claim_delta(staging)
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr


def test_spec_delta_invisible_contract_change_fails(delta_repo):
    """A freeze touching only bookkeeping-invisible contract keys (e.g.
    test_mapping) with no declared changed_files, no staged test bytes, and
    no entry deltas would bookkeep as changed_contract_ids: [] — the
    orchestrator could never scope the freeze at all."""
    _, approved, staging = delta_repo
    (staging / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"],
        "changed_files": [],
        "test_mapping": {"tests/test_a.py::test_one": "src/a.py"},
    }))
    (staging / "ERD-DELTA.md").write_text(
        "## Changed acceptance criteria\nnone\n"
        "## Superseded acceptance criteria\nNone\n"
        "## Changed files\nnone\n"
        "## Test-to-file mapping\nunchanged\n"
    )
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 1
    assert "invisible to the DELTA-vN bookkeeping" in r.stderr
    assert "(D-122)" in r.stderr


def test_spec_delta_invisible_contract_change_with_visible_scope_passes(delta_repo):
    """The same invisible-key change is complete once the freeze declares
    the changed files the mapping pins — the bookkeeping sees the scope."""
    _, approved, staging = delta_repo
    (staging / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"],
        "changed_files": ["src/a.py"],
        "test_mapping": {"tests/test_a.py::test_one": "src/a.py"},
    }))
    (staging / "ERD-DELTA.md").write_text(
        "## Changed acceptance criteria\nnone\n"
        "## Superseded acceptance criteria\nNone\n"
        "## Changed files\nsrc/a.py\n"
        "## Test-to-file mapping\n"
        "- tests/test_a.py::test_one -> src/a.py\n"
    )
    r = run_spec_delta(staging, approved, staging.parents[2])
    assert r.returncode == 0, r.stderr


def run_contracts_delta(contracts_path, tmp_path):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "contracts-delta.py"), str(contracts_path)],
        cwd=tmp_path, capture_output=True, text=True,
    )


def test_contracts_delta_no_pins_emits_full_file(tmp_path):
    """Inert activation: while no entry carries a file pin (the backfill is
    TPM-seat, D-120), the generator must emit the full file — the trim must
    not bite before the pins land."""
    source = tmp_path / "contracts.json"
    payload = {
        "files": ["src/a.py"],
        "routes": [{"id": "route:GET /a", "path": "/a", "method": "GET"}],
        "entry_points": ["src.main:app"],
    }
    source.write_text(json.dumps(payload))
    r = run_contracts_delta(source, tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == json.dumps(payload)


def test_contracts_delta_slices_out_of_scope_pins(tmp_path):
    """D-120: with pins present, the slice keeps in-inventory pinned entries
    and every unpinned entry in full; out-of-inventory pinned entries are
    omitted entirely (the review-cut `out_of_scope` index is gone) and
    entry_points derive to their owning module. The slice never exceeds the
    source it was generated from."""
    source = tmp_path / "contracts.json"
    source.write_text(json.dumps({
        "files": ["src/a.py"],
        "changed_files": ["src/a.py"],
        "routes": [
            {"id": "route:GET /a", "path": "/a", "method": "GET",
             "file": "src/a.py"},
            {"id": "route:GET /b", "path": "/b", "method": "GET",
             "file": "src/b.py"},
            {"id": "route:GET /old", "path": "/old", "method": "GET"},
        ],
        "schemas": [
            {"id": "schema:A", "file": "src/a.py"},
            {"id": "schema:B", "file": "src/b.py"},
        ],
        "errors": [
            {"id": "err:A", "file": "src/a.py"},
            {"id": "err:B", "file": "src/b.py", "shape": "plain text"},
        ],
        "ui": [
            {"id": "ui:keep", "testid": "keep", "file": "src/a.py"},
            {"id": "ui:drop", "testid": "drop", "file": "src/b.py"},
            {"id": "ui:carry", "testid": "carry"},
        ],
        "entry_points": [
            "src.a:app",
            "src.b:handler",
            "not-a-module",
        ],
    }))
    r = run_contracts_delta(source, tmp_path)
    assert r.returncode == 0, r.stderr
    kept = json.loads(r.stdout)
    assert kept["files"] == ["src/a.py"]
    assert [e["id"] for e in kept["routes"]] == [
        "route:GET /a", "route:GET /old"]
    assert [e["id"] for e in kept["schemas"]] == ["schema:A"]
    assert [e["id"] for e in kept["errors"]] == ["err:A"]
    assert [e["id"] for e in kept["ui"]] == ["ui:keep", "ui:carry"]
    assert kept["entry_points"] == ["src.a:app", "not-a-module"]
    assert "out_of_scope" not in kept, (
        "the D-120 slice must not carry an out-of-scope index")
    assert "route:GET /b" not in r.stdout and "schema:B" not in r.stdout
    assert "err:B" not in r.stdout and "ui:drop" not in r.stdout
    assert "src.b:handler" not in r.stdout
    assert len(r.stdout.encode()) <= len(source.read_bytes()), (
        "the slice must never exceed its source")


def test_contracts_delta_missing_input_fails(tmp_path):
    r = run_contracts_delta(tmp_path / "absent.json", tmp_path)
    assert r.returncode == 1


def _run_contracts_delta_in(sources, tmp_path, env=None):
    """Run contracts-delta.py in a tree where the contracts file shares a
    directory with the given DELTA snapshots (real repos keep DELTA-vN.json
    beside contracts.json under scripts/.approved)."""
    cwd = tmp_path / "repo"
    cwd.mkdir()
    for name, payload in sources.items():
        (cwd / name).write_text(json.dumps(payload))
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "contracts-delta.py"),
         str(cwd / "contracts.json")],
        cwd=cwd, capture_output=True, text=True, env=env,
    )


def _pinned_contracts(files):
    return {
        "files": list(files),
        # any_pinned true (D-120): entry carries a file pin
        "routes": [{"id": f"route:{i}", "path": f"/{i}", "method": "GET",
                    "file": f} for i, f in enumerate(files)],
        "errors": [
            {"id": "carried", "status": 500},
        ],
        "entry_points": ["src.main:app"],
    }


def test_contracts_delta_default_uses_newest_active_inventory(tmp_path):
    """D-140: with a modern DELTA snapshot beside the contracts file, the
    standalone default slices against ITS inventory_files — never the standing
    contracts.files array."""
    sources = {
        "contracts.json": _pinned_contracts(["src/a.py", "src/b.py", "src/c.py"]),
        "DELTA-v1.json": {"version": 1, "inventory_files": ["src/a.py"]},
    }
    r = _run_contracts_delta_in(sources, tmp_path)
    assert r.returncode == 0, r.stderr
    kept = json.loads(r.stdout)
    assert kept["files"] == ["src/a.py", "src/b.py", "src/c.py"]
    assert [e["id"] for e in kept["routes"]] == ["route:0"]
    assert "route:1" not in r.stdout and "route:2" not in r.stdout


def test_contracts_delta_modern_empty_inventory_keeps_no_standing_pins(tmp_path):
    """v105 class: a consolidation snapshot with inventory_files: [] keeps NO
    standing pinned entry — the slice is not the accumulated surface no matter
    what contracts.files says. Unpinned carries still pass (D-120 conservative
    carry)."""
    sources = {
        "contracts.json": _pinned_contracts(["src/a.py", "src/b.py"]),
        "DELTA-v3.json": {"version": 3, "inventory_files": []},
    }
    r = _run_contracts_delta_in(sources, tmp_path)
    assert r.returncode == 0, r.stderr
    kept = json.loads(r.stdout)
    assert kept["files"] == ["src/a.py", "src/b.py"]
    assert not kept["routes"]
    assert [e["id"] for e in kept["errors"]] == ["carried"]  # unpinned carry
    assert "route:0" not in r.stdout and "route:1" not in r.stdout


def test_contracts_delta_malformed_inventory_fails_closed(tmp_path):
    """A modern snapshot whose inventory_files is not an array of strings never
    silently re-slices against standing surface — it fails closed."""
    sources = {
        "contracts.json": _pinned_contracts(["src/a.py"]),
        "DELTA-v2.json": {"version": 2, "inventory_files": "src/a.py"},
    }
    r = _run_contracts_delta_in(sources, tmp_path)
    assert r.returncode == 1


def test_contracts_delta_all_legacy_keeps_standing_default(tmp_path):
    """D-140 backward compat: with only legacy DELTAs (no inventory_files) or
    none at all, the historical contracts.files behavior is preserved."""
    sources = {
        "contracts.json": _pinned_contracts(["src/a.py", "src/b.py"]),
        "DELTA-v1.json": {"version": 1, "changed_files": ["src/a.py"],
                          "changed_contract_ids": []},
    }
    r = _run_contracts_delta_in(sources, tmp_path)
    assert r.returncode == 0, r.stderr
    kept = json.loads(r.stdout)
    assert [e["id"] for e in kept["routes"]] == ["route:0", "route:1"]


def test_contracts_delta_default_picks_numeric_newest_snapshot(tmp_path):
    """The newest snapshot is NUMERIC, not lexicographic: DELTA-v105.json is
    newer than DELTA-v99.json even though '1' < '9' sorts v99 later."""
    sources = {
        "contracts.json": _pinned_contracts(["src/a.py", "src/b.py"]),
        "DELTA-v99.json": {"version": 99, "changed_files": ["src/a.py"]},
        "DELTA-v105.json": {"version": 105, "inventory_files": ["src/a.py"]},
    }
    r = _run_contracts_delta_in(sources, tmp_path)
    assert r.returncode == 0, r.stderr
    kept = json.loads(r.stdout)
    assert [e["id"] for e in kept["routes"]] == ["route:0"]
    assert "route:1" not in r.stdout


def test_route_check_fails_open_on_dynamic_path(repo):
    """A dynamically-built path is invisible to the AST scan — no false fire."""
    route_repo(repo, (
        "def test_service(client):\n"
        "    path = '/wid' + 'gets'\n"
        "    assert client.get(path).status_code == 200\n"
        "def test_route(client):\n"
        "    assert True\n"
    ))
    plan = route_plan(
        t1_tests=["tests/test_w.py::test_service"],
        t2_tests=["tests/test_w.py::test_route"],
    )
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


def test_route_param_template_matches(repo):
    """A literal path matching a {param} route template is attributed."""
    contracts = dict(ROUTE_CONTRACTS, routes=[
        {"id": "route:GET /widgets/{wid}", "method": "GET", "path": "/widgets/{wid}"},
    ])
    (repo / "scripts" / ".approved" / "contracts.json").write_text(json.dumps(contracts))
    (repo / "scripts" / ".approved" / "test-nodeids").write_text(
        "\n".join(ROUTE_NODEIDS) + "\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_w.py").write_text(
        "def test_service(client):\n"
        "    assert client.get('/widgets/123').status_code == 200\n"
        "def test_route(client):\n"
        "    assert True\n"
    )
    plan = route_plan(
        t1_tests=["tests/test_w.py::test_service"],
        t2_tests=["tests/test_w.py::test_route"],
    )
    plan["tasks"][1]["contracts"] = ["src.b:handler", "route:GET /widgets/{wid}"]
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "route:GET /widgets/{wid}" in r.stderr


# --- import reachability ------------------------------------------------------

def test_import_of_downstream_module_fails(repo):
    """A test file importing a module created by a downstream task cannot even
    be collected — mapping any of its tests to an earlier task is rejected."""
    route_repo(repo, (
        "from src.b import handler\n"
        "def test_service(client):\n"
        "    assert True\n"
        "def test_route(client):\n"
        "    assert True\n"
    ))
    plan = route_plan(
        t1_tests=["tests/test_w.py::test_service"],  # file imports T2's module
        t2_tests=["tests/test_w.py::test_route"],
    )
    r = run_validate(repo, plan)
    assert r.returncode == 1
    assert "src.b" in r.stderr
    assert "cannot even collect" in r.stderr


def test_import_of_own_or_ancestor_module_passes(repo):
    """Imports of the mapped task's own module (or an ancestor's) are fine."""
    route_repo(repo, (
        "import src.a\n"
        "from src.b import handler\n"
        "def test_service(client):\n"
        "    assert True\n"
        "def test_route(client):\n"
        "    assert True\n"
    ))
    plan = route_plan(
        t1_tests=[],  # T1 covered by smoke_check instead
        t2_tests=["tests/test_w.py::test_service", "tests/test_w.py::test_route"],
    )
    contracts = dict(ROUTE_CONTRACTS, smoke_checks={"src/a.py": "grep -q . src/a.py"})
    (repo / "scripts" / ".approved" / "contracts.json").write_text(json.dumps(contracts))
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


def test_import_outside_inventory_ignored(repo):
    """Imports of pre-existing modules (not in the build inventory) never fire."""
    route_repo(repo, (
        "from src.main import app\n"
        "def test_service(client):\n"
        "    assert True\n"
        "def test_route(client):\n"
        "    assert True\n"
    ))
    plan = route_plan(
        t1_tests=["tests/test_w.py::test_service"],
        t2_tests=["tests/test_w.py::test_route"],
    )
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


def test_import_of_preexisting_modified_module_passes(repo):
    """M34 regression: a test file importing a MODIFIED inventory module — one
    already present at the frozen baseline — imposes no DAG-ordering constraint.
    The module is importable at collection time whatever the task order, so
    mapping the test to an earlier task must not fire. Mirrors
    test_import_of_downstream_module_fails, differing ONLY in that src/b.py
    exists on disk (a modify, not a create). Before the fix this false-halted
    M34's additive two-file delta, whose one test file imports both inventory
    modules."""
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "b.py").write_text("def handler():\n    return None\n")
    route_repo(repo, (
        "from src.b import handler\n"  # T2's module, but it already exists
        "def test_service(client):\n"
        "    assert True\n"
        "def test_route(client):\n"
        "    assert True\n"
    ))
    plan = route_plan(
        t1_tests=["tests/test_w.py::test_service"],  # mapped to T1, earlier task
        t2_tests=["tests/test_w.py::test_route"],
    )
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


# --- diagnosis: Rule 8 applies to revised briefs ------------------------------

def run_diagnosis(repo, diag):
    p = repo / "diag.json"
    p.write_text(json.dumps(diag))
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--diagnosis", str(p)],
        cwd=repo, capture_output=True, text=True,
    )


def test_diagnosis_oversized_revised_brief_rejected(repo):
    """The revision path must not bypass the plan gate's brief-length cap."""
    r = run_diagnosis(repo, {
        "task_id": "T1", "verdict": "brief_wrong",
        "reason": "brief was wrong", "revised_brief": "y" * (MAX_BRIEF + 1),
    })
    assert r.returncode == 1
    assert f"{MAX_BRIEF + 1} chars" in r.stderr
    assert "Rule 8" in r.stderr


def test_diagnosis_valid_brief_wrong_passes(repo):
    r = run_diagnosis(repo, {
        "task_id": "T1", "verdict": "brief_wrong",
        "reason": "brief was wrong", "revised_brief": "implement a correctly",
    })
    assert r.returncode == 0, r.stderr
    assert "brief_wrong" in r.stdout


def test_diagnosis_valid_transient_or_environmental_passes(repo):
    r = run_diagnosis(repo, {
        "task_id": "T1",
        "verdict": "transient_or_environmental",
        "reason": "the exact unchanged commit passed the controlled re-probe",
    })
    assert r.returncode == 0, r.stderr
    assert "transient_or_environmental" in r.stdout


WORK = "+    1| def used(data):\n+    2|     ids = data.get(\"page_ids\")\n-     |     return data\n+    3|     return ids\n"
BRIEFED = {"verdict": "brief_wrong", "revised_brief": "look anywhere in the text"}


@pytest.mark.parametrize("diag,error", [
    ({"verdict": "coder_error", "code_quote": 'ids = data.get("page_ids")'}, ""),
    ({"verdict": "coder_error", "code_quote": '+    2|     ids  = data.get("page_ids")\n+    3|     return ids'}, ""),
    ({"verdict": "coder_error", "code_quote": "-     |     return data"}, ""),
    ({**BRIEFED, "code_quote": 'ids = data.get("page_ids")'}, ""),
    ({"verdict": "coder_error", "code_quote": "ids = json.loads(text)"}, "is not in coder-work"),   # a guess
    ({"verdict": "coder_error"}, "needs code_quote"),
    ({"verdict": "coder_error", "code_quote": "ids"}, "needs code_quote"),
    (BRIEFED, "needs code_quote"),
    ({**BRIEFED, "code_quote": "the coder likely uses a list"}, "is not in coder-work"),
    ({"verdict": "insufficient_evidence"}, ""),
    ({"verdict": "contract_or_test_wrong"}, ""),
])
def test_blame_needs_a_line_of_the_code(repo, diag, error):
    """D-332: testchat v165, seven diagnoses, each a guess that blamed the brief."""
    (repo / "work").write_text(WORK)
    (repo / "diag.json").write_text(json.dumps({"task_id": "T1", "reason": "r", **diag}))
    r = subprocess.run([sys.executable, str(VALIDATE_PLAN), "--diagnosis", "diag.json", "work"],
                       cwd=repo, capture_output=True, text=True)
    assert (r.returncode, error in r.stderr) == (1 if error else 0, True), r.stderr
    assert run_diagnosis(repo, {"task_id": "T1", "reason": "r", **diag}).returncode == 0, "nothing was judged"


def test_plan_may_reference_ui_and_external_contract_ids(repo):
    """D-58 halt (testchat M7): the EM correctly listed the ui:* contracts a
    frontend task implements and the gate rejected them as unknown ids —
    every id-bearing contracts array must feed the known-id set."""
    contracts = {
        **CONTRACTS,
        "ui": [{"id": "ui:send", "testid": "send-btn", "description": "send"}],
        "externals": [{"id": "external:svc", "probe": "curl x", "capture": "captures/x.json"}],
    }
    (repo / "scripts" / ".approved" / "contracts.json").write_text(json.dumps(contracts))
    plan = good_plan()
    plan["tasks"][1]["contracts"] = ["src.b:handler", "ui:send", "external:svc"]
    r = run_validate(repo, plan)
    assert r.returncode == 0, r.stderr


# --- check-test-surface.py (INV-4) ------------------------------------------

def test_clean_surface_passes(tmp_path):
    r = run_surface(tmp_path, CONTRACTS, (
        "import src.a\n"
        "from src.b import handler\n"
        "def test_items(client):\n"
        "    assert client.get('/items').status_code == 200\n"
    ))
    assert r.returncode == 0, r.stderr
    assert "INV-4 ok" in r.stdout


def test_unlocked_module_import_fails(tmp_path):
    r = run_surface(tmp_path, CONTRACTS, "import src.internal\n")
    assert r.returncode == 1
    assert "src.internal" in r.stderr


def test_unlocked_symbol_import_fails(tmp_path):
    r = run_surface(tmp_path, CONTRACTS, "from src.b import secret_helper\n")
    assert r.returncode == 1
    assert "src.b:secret_helper" in r.stderr


def test_undeclared_route_fails(tmp_path):
    r = run_surface(tmp_path, CONTRACTS, (
        "def test_admin(client):\n"
        "    client.get('/admin')\n"
    ))
    assert r.returncode == 1
    assert "/admin" in r.stderr


def test_param_route_template_matches(tmp_path):
    r = run_surface(tmp_path, CONTRACTS, (
        "def test_item(client):\n"
        "    client.get('/items/123')\n"
        "    client.get(f'/items/{item_id}')\n"
    ))
    assert r.returncode == 0, r.stderr


# --- check-test-surface.py UI extension (D-58) ------------------------------

CONTRACTS_UI = {
    **CONTRACTS,
    "ui": [
        {"id": "ui:send", "testid": "send-btn", "description": "send button"},
        {"id": "ui:input", "testid": "message-input", "description": "message box"},
    ],
}

UI_PREAMBLE = "from playwright.sync_api import Page\n"


def test_ui_locked_testid_passes(tmp_path):
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE
        + "def test_send(page: Page):\n"
        + "    page.get_by_test_id('message-input').fill('hi')\n"
        + "    page.get_by_test_id('send-btn').click()\n"
    ))
    assert r.returncode == 0, r.stderr


def test_ui_unlocked_testid_fails(tmp_path):
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE + "def test_x(page):\n    page.get_by_test_id('sidebar').click()\n"
    ))
    assert r.returncode == 1
    assert "sidebar" in r.stderr


def test_ui_raw_css_selector_fails(tmp_path):
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE + "def test_x(page):\n    page.locator('.chat-bubble').click()\n"
    ))
    assert r.returncode == 1
    assert ".chat-bubble" in r.stderr


def test_ui_data_testid_selector_literal_passes(tmp_path):
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE
        + "def test_x(page):\n"
        + "    page.locator('[data-testid=\"send-btn\"]').click()\n"
    ))
    assert r.returncode == 0, r.stderr


def test_ui_role_locator_fails(tmp_path):
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE + "def test_x(page):\n    page.get_by_role('button').click()\n"
    ))
    assert r.returncode == 1
    assert "role/text/label" in r.stderr


def test_ui_page_action_bare_tag_selector_fails(tmp_path):
    """Audit find 2026-07-11: page.click("button") is idiomatic Playwright and
    carried no rejectable prefix — the receiver rule must catch it."""
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE + "def test_x(page):\n    page.click('button')\n"
    ))
    assert r.returncode == 1
    assert "button" in r.stderr


def test_ui_page_action_attribute_selector_fails(tmp_path):
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE + "def test_x(page):\n    page.fill('input[type=submit]', 'x')\n"
    ))
    assert r.returncode == 1
    assert "input[type=submit]" in r.stderr


def test_ui_page_action_locked_testid_literal_passes(tmp_path):
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE
        + "def test_x(page):\n"
        + "    page.click('[data-testid=\"send-btn\"]')\n"
    ))
    assert r.returncode == 0, r.stderr


def test_ui_locator_object_action_value_not_flagged(tmp_path):
    """get_by_test_id(...).fill('some text') takes a VALUE, not a selector —
    the page-receiver rule must not false-positive on locator-object actions."""
    r = run_surface(tmp_path, CONTRACTS_UI, (
        UI_PREAMBLE
        + "def test_x(page):\n"
        + "    page.get_by_test_id('message-input').fill('button')\n"
    ))
    assert r.returncode == 0, r.stderr


def test_ui_rules_ignore_non_playwright_files(tmp_path):
    """A backend test using .locator-ish strings is untouched by the UI gate."""
    r = run_surface(tmp_path, CONTRACTS_UI, (
        "def test_items(client):\n"
        "    assert client.get('/items').status_code == 200\n"
    ))
    assert r.returncode == 0, r.stderr


# --- apply-edit-blocks.py (D-59) ---------------------------------------------

TARGET_SRC = "line one\nline two\nline three\nline four\n"


def run_apply(tmp_path, reply):
    (tmp_path / "src").mkdir(exist_ok=True)
    target = tmp_path / "src/target.py"
    target.write_text(TARGET_SRC)
    reply_f = tmp_path / "reply.raw"
    reply_f.write_text(reply)
    r = subprocess.run(
        [sys.executable, str(APPLY_BLOCKS), "src/target.py", str(reply_f)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    return r, target.read_text()


def test_apply_clean_block(tmp_path):
    r, out = run_apply(tmp_path,
        "<<<<<<< SEARCH\nline two\n=======\nline two\nline 2.5\n>>>>>>> REPLACE\n")
    assert r.returncode == 0, r.stderr
    assert "line 2.5" in out


def test_apply_missing_anchor_fails_closed(tmp_path):
    r, out = run_apply(tmp_path,
        "<<<<<<< SEARCH\nno such line\n=======\nx\n>>>>>>> REPLACE\n")
    assert r.returncode == 1
    assert "not found" in r.stderr
    assert out == TARGET_SRC  # untouched


def test_apply_ambiguous_anchor_fails_closed(tmp_path):
    (tmp_path / "src").mkdir(exist_ok=True)
    target = tmp_path / "src/target.py"
    target.write_text("dup\nmid\ndup\n")
    reply_f = tmp_path / "reply.raw"
    reply_f.write_text("<<<<<<< SEARCH\ndup\n=======\nDUP\n>>>>>>> REPLACE\n")
    r = subprocess.run(
        [sys.executable, str(APPLY_BLOCKS), "src/target.py", str(reply_f)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode == 1
    assert "ambiguous" in r.stderr
    assert target.read_text() == "dup\nmid\ndup\n"


@pytest.mark.parametrize("opener,closer", [
    ("<<< SEARCH", ">>>>>>> REPLACE"), ("<<<<<<<< SEARCH ", ">>> REPLACE")])
def test_a_marker_with_other_arrows_is_still_a_marker(tmp_path, opener, closer):
    """D-310: gazette v10 lost its last try to a short opener."""
    r, out = run_apply(tmp_path, f"{opener}\nline two\n=======\nline 2\n{closer}\n")
    assert r.returncode == 0, r.stderr
    assert out == TARGET_SRC.replace("line two", "line 2")


def test_a_marker_inside_a_line_or_a_cut_block_is_refused(tmp_path):
    for reply in ("say <<< SEARCH\nline two\n=======\nx\n>>> REPLACE\n", "<<< SEARCH\nline two\n=======\nx\n"):
        r, out = run_apply(tmp_path, reply)
        assert r.returncode == 1 and out == TARGET_SRC


def run_apply_whole(tmp_path, reply, *flags):
    (tmp_path / "src").mkdir(exist_ok=True)
    target = tmp_path / "src/target.py"
    target.write_text(TARGET_SRC)
    (tmp_path / "reply.raw").write_text(reply)
    r = subprocess.run([sys.executable, str(APPLY_BLOCKS), "src/target.py", "reply.raw", *flags],
                       cwd=tmp_path, capture_output=True, text=True)
    return r, target.read_text()


WHOLE = "=== FILE: src/target.py ===\nnew one\nnew two\n=== END FILE ===\n"


def test_a_complete_file_is_accepted_while_the_file_is_new(tmp_path):
    """D-308: gazette v8 refused a right answer unread, twice, over its form."""
    r, out = run_apply_whole(tmp_path, WHOLE, "--new-this-milestone")
    assert r.returncode == 0, r.stderr
    assert out.rstrip("\n") == "new one\nnew two"


def test_a_complete_file_never_replaces_earlier_accepted_work(tmp_path):
    r, out = run_apply_whole(tmp_path, WHOLE)
    assert r.returncode == 1 and out == TARGET_SRC
    assert "earlier milestone" in r.stderr and "SEARCH/REPLACE" in r.stderr


@pytest.mark.parametrize("reply", [
    WHOLE.replace("=== END FILE ===\n", ""),
    WHOLE.replace("src/target.py", "src/other.py"),
    "Here it is:\n" + WHOLE,
    "=== FILE: src/target.py ===\n\n=== END FILE ===\n",
    "just prose"])
def test_an_incomplete_or_misaddressed_file_is_refused(tmp_path, reply):
    r, out = run_apply_whole(tmp_path, reply, "--new-this-milestone")
    assert r.returncode == 1 and out == TARGET_SRC


def test_a_file_is_new_until_a_milestone_accepted_it(tmp_path):
    source = (SCRIPTS / "orchestrate.sh").read_text()
    body = source.split("# BEGIN D-308 new-file test", 1)[1].split("\n", 1)[1].split("# END D-308", 1)[0]

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
                       cwd=tmp_path, check=True, capture_output=True)

    def add(name, subject):
        (tmp_path / name).write_text(subject)
        git("add", name)
        git("commit", "-q", "-m", subject)

    def is_new(name):
        return subprocess.run(["bash", "-c", body + f"\nnew_this_milestone {name}"], cwd=tmp_path).returncode == 0

    git("init", "-q")
    add("seeded.py", "chore: seed")
    add("a.py", "[task T1] attempt 1")
    assert is_new("a.py") and not is_new("seeded.py")
    add("log", "[success] spec v1 (plane abc)")
    add("b.py", "[task T2] attempt 1")
    add("b.py", "[task T2] attempt 2")
    add("a.py", "[task T1] attempt 2")
    assert is_new("b.py")
    assert not is_new("a.py") and not is_new("seeded.py") and not is_new("missing.py")


def test_apply_ambiguity_checked_against_original_not_mutated_text(tmp_path):
    """Audit find 2026-07-11: an anchor ambiguous in the ORIGINAL file must
    fail even when an earlier block in the same reply consumes one of its
    occurrences and makes it look unique in the mutated text."""
    (tmp_path / "src").mkdir(exist_ok=True)
    target = tmp_path / "src/target.py"
    original = "dup\nmid\ndup\n"
    target.write_text(original)
    reply_f = tmp_path / "reply.raw"
    reply_f.write_text(
        "<<<<<<< SEARCH\ndup\nmid\n=======\nCHANGED\n>>>>>>> REPLACE\n"
        "<<<<<<< SEARCH\ndup\n=======\nDUP\n>>>>>>> REPLACE\n"
    )
    r = subprocess.run(
        [sys.executable, str(APPLY_BLOCKS), "src/target.py", str(reply_f)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode == 1
    assert "ambiguous" in r.stderr
    assert target.read_text() == original  # untouched


def test_apply_overlapping_blocks_fail_closed(tmp_path):
    """Two blocks whose anchors are each unique in the original but consume
    each other's text (here: identical repeated blocks) must abort with the
    target untouched, not half-apply."""
    (tmp_path / "src").mkdir(exist_ok=True)
    target = tmp_path / "src/target.py"
    original = "alpha\nbeta\ngamma\n"
    target.write_text(original)
    reply_f = tmp_path / "reply.raw"
    reply_f.write_text(
        "<<<<<<< SEARCH\nbeta\n=======\nBETA\n>>>>>>> REPLACE\n"
        "<<<<<<< SEARCH\nbeta\n=======\nBETA2\n>>>>>>> REPLACE\n"
    )
    r = subprocess.run(
        [sys.executable, str(APPLY_BLOCKS), "src/target.py", str(reply_f)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode == 1
    assert "overlap" in r.stderr
    assert target.read_text() == original


def test_apply_truncated_block_fails_closed(tmp_path):
    r, out = run_apply(tmp_path, "<<<<<<< SEARCH\nline two\n=======\nline TWO\n")
    assert r.returncode == 1
    assert "truncated" in r.stderr or "malformed" in r.stderr
    assert out == TARGET_SRC


def test_apply_no_changes_is_noop(tmp_path):
    r, out = run_apply(tmp_path, "=== NO CHANGES ===\n")
    assert r.returncode == 0, r.stderr
    assert out == TARGET_SRC
    assert "no changes" in r.stdout


def test_apply_empty_reply_fails(tmp_path):
    r, out = run_apply(tmp_path, "I could not decide what to do.\n")
    assert r.returncode == 1
    assert "no edit blocks" in r.stderr


def test_apply_tool_call_reply_names_the_failure(tmp_path):
    """An agent-trained coder answering with a tool invocation instead of
    edits (vortex v42/v43 Flash Next) gets a failure that says exactly that,
    so the retry brief can correct it; the file is left untouched."""
    r, out = run_apply(tmp_path, "<tool_call>\n<function=Read>\n</function>\n</tool_call>\n")
    assert r.returncode == 1
    assert "tool call" in r.stderr and "no tools" in r.stderr
    assert out == TARGET_SRC


def test_coder_attempt_brief_never_asks_for_a_tool_action():
    """The coder has no tools (coder.md). The attempt brief and the retry note
    must not tell it to re-open or read the file — agent-trained models answer
    that wording with a tool call instead of edit blocks."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    start = source.index('attempt_brief="$brief')
    region = source[start:source.index('printf \'%s\' "$attempt_brief"', start)]
    assert "re-open" not in region
    assert "read its CURRENT state" not in region
    assert "no tools" in region


def test_missing_contracts_is_usage_error(tmp_path):
    tests_dir = tmp_path / "frozen-tests"
    tests_dir.mkdir()
    r = subprocess.run(
        [sys.executable, str(CHECK_SURFACE),
         "--tests-dir", str(tests_dir), "--contracts", str(tmp_path / "absent.json")],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode == 2


# ---------------------------------------------------------------------------
# D-68: check-swallowed-errors.py — silent error swallows fail, justified pass
# ---------------------------------------------------------------------------

CHECK_SWALLOW = SCRIPTS / "check-swallowed-errors.py"


def run_swallow(tmp_path, name, source):
    f = tmp_path / name
    f.write_text(source)
    return subprocess.run(
        [sys.executable, str(CHECK_SWALLOW), str(f)],
        capture_output=True, text=True,
    )


def test_swallow_py_bare_except_pass_fails(tmp_path):
    r = run_swallow(tmp_path, "m.py",
        "try:\n    save()\nexcept OSError:\n    pass\n")
    assert r.returncode == 1
    assert "justification comment" in r.stdout


def test_swallow_py_commented_pass_passes(tmp_path):
    r = run_swallow(tmp_path, "m.py",
        "try:\n    unlink()\nexcept OSError:  # best-effort cleanup\n    pass\n")
    assert r.returncode == 0, r.stdout


def test_swallow_py_handled_except_passes(tmp_path):
    r = run_swallow(tmp_path, "m.py",
        "try:\n    save()\nexcept OSError as e:\n    log(e)\n")
    assert r.returncode == 0, r.stdout


def test_swallow_js_empty_catch_callback_fails(tmp_path):
    r = run_swallow(tmp_path, "m.js",
        "fetch(url).then(ok).catch(function () {});\n")
    assert r.returncode == 1
    assert "empty .catch() callback" in r.stdout


def test_swallow_js_arrow_catch_fails(tmp_path):
    r = run_swallow(tmp_path, "m.js", "p.catch(() => {});\n")
    assert r.returncode == 1


def test_swallow_js_comment_in_catch_passes(tmp_path):
    r = run_swallow(tmp_path, "m.js",
        "p.catch(function () { /* offline is fine; retried on next action */ });\n")
    assert r.returncode == 0, r.stdout


def test_swallow_js_empty_catch_block_fails(tmp_path):
    r = run_swallow(tmp_path, "m.js",
        "try { work(); } catch (e) {}\n")
    assert r.returncode == 1
    assert "empty catch block" in r.stdout


def test_swallow_js_handled_catch_passes(tmp_path):
    r = run_swallow(tmp_path, "m.js",
        "try { work(); } catch (e) { report(e); }\n")
    assert r.returncode == 0, r.stdout


def test_swallow_other_filetype_ignored(tmp_path):
    r = run_swallow(tmp_path, "m.css", "catch (e) {}\n")
    assert r.returncode == 0


# --- check-swallowed-errors.py: per-change scoping (audit 2026-08-11 item 2) -
# The gate examined the ENTIRE edited file, so a pre-existing swallow the coder
# never touched could block a task whose change lands elsewhere. Findings are
# now scoped to the delta's changed region (git diff <base> -> working tree,
# base HEAD), with a whole-file fallback whenever there is no tracked baseline
# (never weakens a finding in a changed region — only reports more).

# A file with a pre-existing bare-except swallow at line 3 (committed, left
# untouched) and, after the coder's edit, a NEW swallow at line 9.
_SWALLOW_BASE = "try:\n    a()\nexcept OSError:\n    pass\n\ndef g():\n    return 1\n"
_SWALLOW_EDIT = ("try:\n    a()\nexcept OSError:\n    pass\n\ndef g():\n"
                 "    try:\n        b()\n    except OSError:\n        pass\n")


def _git_repo_with_edit(tmp_path, name, baseline, edited):
    """Init a repo, commit `baseline` as `name`, then overwrite it with
    `edited` (the coder's uncommitted working-tree change)."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@t"],
                   check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "t"],
                   check=True)
    (tmp_path / name).write_text(baseline)
    subprocess.run(["git", "-C", str(tmp_path), "add", name], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "base"],
                   check=True)
    (tmp_path / name).write_text(edited)
    return tmp_path


def _run_swallow_in(repo, *args):
    return subprocess.run(
        [sys.executable, str(CHECK_SWALLOW), *args],
        cwd=repo, capture_output=True, text=True,
    )


def test_scoped_swallow_reports_only_changed_region(tmp_path):
    """The NEW swallow (line 9, in the coder's changed hunk) is reported; the
    pre-existing swallow (line 3, unchanged) no longer blocks the task."""
    repo = _git_repo_with_edit(tmp_path, "m.py", _SWALLOW_BASE, _SWALLOW_EDIT)
    r = _run_swallow_in(repo, "m.py")
    assert r.returncode == 1, r.stdout
    assert "m.py:9:" in r.stdout          # changed region — never weakened
    assert "m.py:3:" not in r.stdout      # unchanged region — dropped


def test_scoped_swallow_no_scope_reports_whole_file(tmp_path):
    """--no-scope restores the whole-file behavior: both swallows reported."""
    repo = _git_repo_with_edit(tmp_path, "m.py", _SWALLOW_BASE, _SWALLOW_EDIT)
    r = _run_swallow_in(repo, "--no-scope", "m.py")
    assert r.returncode == 1
    assert "m.py:3:" in r.stdout and "m.py:9:" in r.stdout


def test_scoped_swallow_untracked_file_reports_whole_file(tmp_path):
    """No tracked baseline (untracked file) -> whole-file fallback, so a swallow
    is never silently dropped when the change region can't be computed."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "n.py").write_text(_SWALLOW_EDIT)  # never committed
    r = _run_swallow_in(tmp_path, "n.py")
    assert r.returncode == 1
    assert "n.py:3:" in r.stdout and "n.py:9:" in r.stdout


def test_scoped_swallow_explicit_changed_lines(tmp_path):
    """--changed-lines scopes without git: a finding whose span intersects the
    given range is kept; a range excluding every finding drops them all."""
    repo = _git_repo_with_edit(tmp_path, "m.py", _SWALLOW_BASE, _SWALLOW_EDIT)
    kept = _run_swallow_in(repo, "--changed-lines", "m.py=6-10", "m.py")
    assert kept.returncode == 1 and "m.py:9:" in kept.stdout
    assert "m.py:3:" not in kept.stdout
    dropped = _run_swallow_in(repo, "--changed-lines", "m.py=1-2", "m.py")
    assert dropped.returncode == 0, dropped.stdout


# --- consult_em: D-71 diagnosis hardening (bash, via drive-consult.sh) -------
# The M23 incident this covers: the EM's one production diagnosis came back
# schema-invalid (empty task_id) and the run dead-ended with no retry. D-71
# removes task_id from the reply surface (shell stamps it) and grants one
# retry carrying the validator's errors. These drive the REAL consult_em
# extracted from orchestrate.sh against a scripted fake EM.

DRIVE_CONSULT = SCRIPTS / "selftest" / "drive-consult.sh"

VALID_DIAG = {"verdict": "decomposition_wrong", "reason": "T2 split is wrong"}


def run_consult(tmp_path, replies, task_id="T7", evidence="failed 2 attempts on src/x.py", judged=""):
    rdir = tmp_path / "replies"
    rdir.mkdir()
    for i, reply in enumerate(replies, 1):
        raw = reply if isinstance(reply, str) else json.dumps(reply)
        (rdir / str(i)).write_text(raw)
    return subprocess.run(
        ["bash", str(DRIVE_CONSULT), str(tmp_path), task_id, evidence, judged],
        capture_output=True, text=True,
    )


def consult_calls(tmp_path):
    return int((tmp_path / ".calls").read_text())


def consult_artifact(tmp_path, task_id="T7"):
    p = tmp_path / ".pipeline-state" / f"diagnosis-{task_id}.json"
    return json.loads(p.read_text())


def test_consult_valid_first_reply_one_call(tmp_path):
    r = run_consult(tmp_path, [VALID_DIAG])
    assert r.returncode == 0, r.stderr
    assert consult_calls(tmp_path) == 1
    assert "VERDICT=decomposition_wrong" in r.stdout
    # task_id was never asked of the model; the shell stamped it
    assert consult_artifact(tmp_path)["task_id"] == "T7"


@pytest.mark.parametrize("file,rule", [("src/x.py", "never Any"), ("src/static/x.js", "never var"), ("notes.txt", "")])
def test_the_consult_knows_the_rules_of_the_coder(tmp_path, file, rule):
    """D-323: testchat v164. A revised brief asked for Any, which the coder's own
    rules forbid, so it refused the brief."""
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks/plan.json").write_text(json.dumps({"tasks": [{"id": "T7", "file": file, "brief": "b"}]}))
    r = run_consult(tmp_path, [VALID_DIAG])
    assert r.returncode == 0, r.stderr
    prompt = (tmp_path / "prompts" / "1").read_text()
    assert rule in prompt and ("must also keep these rules" in prompt) == bool(rule)


def test_consult_schema_invalid_then_valid_recovers(tmp_path):
    r = run_consult(tmp_path, [{"verdict": "bogus", "reason": "x"}, VALID_DIAG])
    assert r.returncode == 0, r.stderr
    assert consult_calls(tmp_path) == 2
    # the retry prompt carries the validator's exact complaint back to the EM
    retry_prompt = (tmp_path / "prompts" / "2").read_text()
    assert "verdict must be one of" in retry_prompt
    assert consult_artifact(tmp_path)["task_id"] == "T7"


def _judged(tmp_path):
    for name, text in {"src/x.py": "def f():\n    return [page_id]\n", "tasks/plan.json": json.dumps(
            {"tasks": [{"id": "T7", "file": "src/x.py", "brief": "Return the id."}]}),
            "scripts/.approved/contracts.json": json.dumps({"schemas": [
                {"id": "schema:PageId", "file": "src/x.py", "fields": {"id": "one string"}}]}),
            "delta.json": json.dumps({"changed_contract_ids": ["schema:PageId"]})}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)


def test_the_consult_sees_the_code_and_a_guess_is_sent_back(tmp_path, monkeypatch):
    """D-332: the planted defect is the list around the id."""
    _judged(tmp_path)
    monkeypatch.setenv("SWBP_ACTIVE_DELTA_FILES", "delta.json")
    r = run_consult(tmp_path, [
        {"code_quote": "return ids.split()", "reason": "the coder likely splits it", "verdict": "coder_error"},
        {"code_quote": "return [page_id]", "reason": "a list, not the id", "verdict": "coder_error"}], judged="src/x.py")
    assert r.returncode == 0 and "CALLS=2 VERDICT=coder_error" in r.stdout, (r.stdout, r.stderr)
    first, second = ((tmp_path / "prompts" / n).read_text() for n in "12")
    assert "+    2|     return [page_id]" in first and "id: one string" in first
    assert "is not in coder-work: 'return ids.split()'" in second and "insufficient_evidence" in second


def test_a_consult_without_judged_code_asks_for_no_line(tmp_path):
    _judged(tmp_path)
    r = run_consult(tmp_path, [{"reason": "the reply held no edit block", "verdict": "coder_error"}])
    assert "CALLS=1 VERDICT=coder_error" in r.stdout, r.stderr
    assert "### coder-work" not in (tmp_path / "prompts/1").read_text()


def test_the_diagnosis_shows_what_the_coder_changed(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.email=s@l", "-c", "user.name=s", *args], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    old = [f"line {n}" for n in range(1, 101)]
    path = tmp_path / "a.py"
    path.write_text("\n".join(old))
    git("add", "-A")
    git("commit", "-qm", "[success] spec v1")
    path.write_text("\n".join([*old[:49], "line fifty", *old[50:]]))
    git("commit", "-qam", "[task T1] attempt 1")

    def work(**env):
        return subprocess.run([sys.executable, str(SCRIPTS / "code_surface.py"), "work", "a.py"], cwd=tmp_path,
                              env={**os.environ, **env}, capture_output=True, text=True, check=True).stdout
    out = work()
    assert "-     | line 50\n+   50| line fifty\n    51| line 51" in out
    assert "| line 38\n" in out and "| line 37\n" not in out and "| line 63\n" not in out
    assert work(SWBP_CONSULT_CODE_CHARS="60") == "  ...\n-     | line 50\n+   50| line fifty\n"
    assert "(cut here" in work(SWBP_CONSULT_CODE_CHARS="30")


@pytest.mark.parametrize("verdict,revisions,strikes,said", [
    ("coder_error", "1", "0", "same brief"), ("insufficient_evidence", "-", "2", "ESCALATED insufficient-evidence T1")])
def test_neither_new_verdict_touches_the_brief(tmp_path, verdict, revisions, strikes, said):
    """D-332: the real branch of the task loop."""
    source = ORCHESTRATE.read_text()
    start = source.index('  case "$DIAG_VERDICT" in\n    coder_error)')
    section = source[start:source.index("  esac\ndone", start)] + "  esac\n"
    (tmp_path / "d.json").write_text(json.dumps(
        {"verdict": verdict, "code_quote": "return  [page_id]", "reason": "a list, not the id"}))
    (tmp_path / "T1.lastfail").write_text("AssertionError\n")
    code = f"""set -eu
id=T1 revs=0 evidence=e file=src/x.py DIAG_VERDICT={verdict} DIAG_FILE=d.json TASK_STATE=.
set_counter() {{ echo "$3" > "$2"; }}
set_tstat() {{ echo "$2" > status; }}
revise_task_brief() {{ echo REVISED; }}
package_escalation() {{ echo "ESCALATED $1 $2"; }}
die() {{ exit 1; }}
{section}"""
    r = subprocess.run(["bash", "-c", code], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and said in r.stdout and "REVISED" not in r.stdout, (r.stdout, r.stderr)

    def state(name, default):
        return (tmp_path / name).read_text().strip() if (tmp_path / name).exists() else default
    assert (state("revisions", "-"), state("strikes", "2")) == (revisions, strikes)
    assert ("The line found at fault: return [page_id] — a list, not the id" in state("T1.lastfail", "")) \
        == (verdict == "coder_error")
    assert state("status", "") == ("escalated" if verdict == "insufficient_evidence" else "")


def test_the_loop_says_when_there_is_code_to_judge():
    assert '"$([ "$coder_ok" != 1 ] || printf \'%s\' "$file")"' in ORCHESTRATE.read_text()


def test_consult_non_json_then_valid_recovers(tmp_path):
    r = run_consult(
        tmp_path, ["I think the brief is wrong, because...", VALID_DIAG])
    assert r.returncode == 0, r.stderr
    assert consult_calls(tmp_path) == 2
    assert "not parseable JSON" in (tmp_path / "prompts" / "2").read_text()


def test_consult_two_invalid_replies_halt_bounded(tmp_path):
    # a third scripted reply proves the loop never takes a third bite
    r = run_consult(
        tmp_path, [{"verdict": "bogus"}, {"reason": "still bad"}, VALID_DIAG])
    assert r.returncode != 0
    assert consult_calls(tmp_path) == 2
    assert "after one retry" in r.stderr


def test_two_invalid_replies_hand_over_one_file_not_the_build(tmp_path, monkeypatch):
    """D-303: gazette v2. A waiting file did not depend on the failed one."""
    monkeypatch.setenv("WITH_ESCALATION", "1")
    for task, code in (("T7", 0), ("DRIFT", 1)):
        work = tmp_path / task
        work.mkdir()
        r = run_consult(work, [{"verdict": "bogus"}, {"reason": "still bad"}], task_id=task)
        assert r.returncode == code, (r.stdout, r.stderr)
        assert consult_calls(work) == 2
    assert "ESCALATED invalid-diagnosis T7" in (r := run_consult_text(tmp_path / "again"))
    assert "VERDICT=invalid_diagnosis" in r
    loop = ORCHESTRATE.read_text()
    assert 'invalid_diagnosis)\n      set_tstat "$id" escalated' in loop


def run_consult_text(work):
    work.mkdir()
    return run_consult(work, [{"verdict": "bogus"}, {"reason": "still bad"}]).stdout


def test_consult_model_task_id_overwritten(tmp_path):
    r = run_consult(tmp_path, [dict(VALID_DIAG, task_id="T99")])
    assert r.returncode == 0, r.stderr
    assert consult_artifact(tmp_path)["task_id"] == "T7"


def test_consult_transient_verdict_is_schema_valid_and_prompt_is_strict(tmp_path):
    diag = {
        "verdict": "transient_or_environmental",
        "reason": "the named model service was unavailable during both attempts",
    }
    r = run_consult(tmp_path, [diag])
    assert r.returncode == 0, r.stderr
    assert consult_calls(tmp_path) == 1
    assert "VERDICT=transient_or_environmental" in r.stdout
    prompt = (tmp_path / "prompts" / "1").read_text()
    assert "never use merely because the cause is uncertain" in prompt
    assert "no automatic retry or re-probe" in prompt
    assert '"verdict": "brief_wrong"' in prompt and "without revised_brief the reply is refused" in prompt


def test_transient_verdict_halts_with_operator_record_and_no_tpm_route(tmp_path):
    """D-169: an environmental diagnosis is neither a hidden retry nor a
    spec accusation. Execute the real halt helper under strict mode and pin
    its operator record, reset-for-explicit-rerun behavior, and exit status."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    fn = re.search(
        r"^halt_transient_or_environmental\(\) \{.*?^\}$",
        source,
        re.M | re.S,
    )
    assert fn, "transient/environmental halt helper not found — extractor drift"
    assert (
        'transient_or_environmental)\n'
        '      halt_transient_or_environmental "$id" "$file" "$evidence" "$DIAG_FILE"'
    ) in source

    state = tmp_path / ".pipeline-state"
    state.mkdir()
    diag = state / "diagnosis-T7.json"
    diag.write_text(json.dumps({
        "task_id": "T7",
        "verdict": "transient_or_environmental",
        "reason": "the exact unchanged commit passed a controlled re-probe",
    }))
    runner = f"""#!/usr/bin/env bash
set -euo pipefail
cd "$1"
STATE_DIR=.pipeline-state
TASK_STATE="$STATE_DIR/tasks"
FROZEN_V=12
mkdir -p "$TASK_STATE"
set_counter() {{ printf '%s\n' "$3" > "$TASK_STATE/$1.$2"; }}
die() {{ echo "FAIL: $*" >&2; exit 1; }}
{fn.group(0)}
halt_transient_or_environmental T7 src/x.py "service unavailable" "$STATE_DIR/diagnosis-T7.json"
"""
    r = subprocess.run(
        ["bash", "-c", runner, "selftest", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 1
    assert "no automatic retry or re-probe" in r.stderr
    review = state / "operator-review" / "T7.md"
    assert review.is_file()
    review_text = review.read_text()
    assert "service unavailable" in review_text
    assert "passed a controlled re-probe" in review_text
    assert "did not retry, re-probe, revise the plan, or escalate to the TPM" in review_text
    assert (state / "tasks" / "T7.strikes").read_text().strip() == "0"
    assert not (state / "escalations").exists()


def test_exhausted_brief_allowance_escalates_before_consult():
    """Do not demand a revised brief that the next branch must discard."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    task_loop = source[source.index("# EM consult (only when"):
                       source.index("# --- batch halt")]
    cap_check = task_loop.index('[ "$revs" -ge "$MAX_BRIEF_REVISIONS" ]')
    consult = task_loop.index('consult_em "$id"')
    assert cap_check < consult
    before_consult = task_loop[cap_check:consult]
    assert 'package_escalation "caps-exhausted"' in before_consult
    assert "without another EM consult" in before_consult


def test_caps_exhausted_branch_survives_strict_mode(tmp_path):
    """Regression: M33 v76 (2026-08-02) died silently mid-T1 because D-114's
    exhausted-allowance branch called package_escalation with 3 args; the
    function's `local diag="$4"` under `set -euo pipefail` aborted the whole
    script with no HALT, no escalation, no final timing mark. The source-
    order test above did not catch it — every predecessor observed the
    write, not the write. This test extracts the REAL function and the REAL
    call site, wires the minimum fixtures they read, and runs the branch
    under strict mode. Any future regression to a 3-arg shape (or any
    other mandatory-positional omission) crashes here loudly instead of
    silently on the next milestone run."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    # Real function.
    fn = re.search(r"^package_escalation\(\) \{.*?^\}$", source, re.M | re.S)
    assert fn, "package_escalation not found — extractor drift"
    fn_body = fn.group(0)
    # Real call site, as it appears in the source. We match the block that
    # wraps it so a future rewrite of variable names is still detected.
    branch = re.search(
        r'if \[ "\$revs" -ge "\$MAX_BRIEF_REVISIONS" \]; then'
        r".*?"
        r'package_escalation "caps-exhausted"[^\n]*',
        source, re.S,
    )
    assert branch, "exhausted-allowance branch not found — extractor drift"
    # Isolate just the package_escalation invocation line, verbatim.
    call_line = re.search(
        r'package_escalation "caps-exhausted"[^\n]*', branch.group(0)
    ).group(0)

    # Minimum fixtures the function reads.
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps({
        "tasks": [{"id": "T1", "file": "src/x.py", "contracts": [], "tests": []}]
    }))
    (tmp_path / "scripts" / ".approved").mkdir(parents=True)
    (tmp_path / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps({"entry_points": [], "routes": [], "schemas": [], "errors": []})
    )

    runner = f"""#!/usr/bin/env bash
set -euo pipefail
cd {tmp_path}
STATE_DIR=.pipeline-state
ESC_DIR=$STATE_DIR/escalations
FROZEN_V=76
APPROVED=scripts/.approved
mkdir -p "$ESC_DIR"

{fn_body}

# Reproduce the exact caller shape.
id=T1
evidence="two failed coder attempts on src/x.py; token cap + mixed-mode reply"
{call_line}
"""
    r = subprocess.run(["bash", "-c", runner], capture_output=True, text=True)
    assert r.returncode == 0, (
        "exhausted-allowance branch aborted under strict mode — "
        f"stderr:\n{r.stderr}\nstdout:\n{r.stdout}"
    )
    bundle = tmp_path / ".pipeline-state" / "escalations" / "T1" / "bundle.md"
    assert bundle.is_file(), (
        "no escalation bundle produced — the branch ran but wrote nothing"
    )
    text = bundle.read_text()
    assert "caps-exhausted" in text
    assert "T1" in text


def test_escalation_bundle_carries_milestone_slice(tmp_path):
    """D-118: a TPM-bound escalation must carry the milestone slice it
    revises against — the standing summary (D-116) and the frozen
    ERD-DELTA.md (D-107). Finding-7 moved that slice from INSIDE each
    per-item bundle (where batching duplicated it N times) to ONCE at the
    batch top in finalize_batch: the per-item bundle carries evidence and
    contract references only; the shared context block precedes every item."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    fn = re.search(r"^package_escalation\(\) \{.*?^\}$", source, re.M | re.S)
    assert fn, "package_escalation not found — extractor drift"
    fn_body = fn.group(0)
    fin = re.search(r"^finalize_batch\(\) \{.*?^\}$", source, re.M | re.S)
    assert fin, "finalize_batch not found — extractor drift"
    fin_body = fin.group(0)
    branch = re.search(
        r'if \[ "\$revs" -ge "\$MAX_BRIEF_REVISIONS" \]; then'
        r".*?"
        r'package_escalation "caps-exhausted"[^\n]*',
        source, re.S,
    )
    assert branch, "exhausted-allowance branch not found — extractor drift"
    call_line = re.search(
        r'package_escalation "caps-exhausted"[^\n]*', branch.group(0)
    ).group(0)

    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps({
        "tasks": [{"id": "T1", "file": "src/x.py", "contracts": [], "tests": []}]
    }))
    (tmp_path / "scripts" / ".approved").mkdir(parents=True)
    (tmp_path / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps({"entry_points": [], "routes": [], "schemas": [], "errors": []})
    )
    (tmp_path / "scripts" / ".approved" / "ERD.md").write_text(
        "## Model-selector invariant\n\nstanding-marker-line\n")
    (tmp_path / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
        "# ERD-DELTA\n\ndelta-marker-line\n")

    runner = f"""#!/usr/bin/env bash
set -euo pipefail
cd {tmp_path}
STATE_DIR=.pipeline-state
ESC_DIR=$STATE_DIR/escalations
FROZEN_V=82
APPROVED=scripts/.approved
mkdir -p "$ESC_DIR"

{fn_body}

{fin_body}

id=T1
evidence="two failed coder attempts on src/x.py"
{call_line}
finalize_batch
"""
    r = subprocess.run(["bash", "-c", runner], capture_output=True, text=True)
    assert r.returncode == 2, f"finalize_batch must halt with rc 2\nstderr:\n{r.stderr}"
    batch = (tmp_path / ".pipeline-state" / "escalations" / "BATCH.md").read_text()
    assert "## Shared milestone context (applies to every item below — D-118)" in batch
    assert "### Standing summary" in batch
    assert batch.count("standing-marker-line") == 1, (
        "the standing summary must appear EXACTLY once in the batch")
    assert "### ERD-DELTA.md (spec v82) — the authoritative current-change slice" in batch
    assert batch.count("delta-marker-line") == 1, (
        "ERD-DELTA must appear EXACTLY once in the batch")
    assert batch.index("delta-marker-line") < batch.index("## Escalation:"), (
        "the shared context must precede every per-item section")
    per_item = (tmp_path / ".pipeline-state" / "escalations" / "T1" /
                "bundle.md").read_text()
    assert "standing-marker-line" not in per_item and "delta-marker-line" not in per_item, (
        "finding-7: the per-item bundle must NOT re-copy the milestone slice")
    assert "Milestone slice" not in per_item


def stage_consult_full_fixtures(tmp_path):
    """plan.json + contracts.json + ERD.md so both the scoped and the full
    consult context branches have real files to ship (D-116)."""
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps({
        "spec_version": 116,
        "milestone": "M116",
        "tasks": [
            {"id": "T7", "file": "src/x.py",
             "brief": "consulted-task-brief-marker: change x to y",
             "contracts": [], "tests": []},
            {"id": "T8", "file": "src/z.py",
             "brief": "other-task-brief-marker", "contracts": [], "tests": []},
        ],
    }))
    (tmp_path / "scripts" / ".approved").mkdir(parents=True)
    (tmp_path / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps({"entry_points": [], "routes": [], "schemas": [],
                    "errors": [], "test_mapping": {}}))
    (tmp_path / "scripts" / ".approved" / "ERD.md").write_text(
        "## Model-selector invariant\n\nkeep me\n")
    (tmp_path / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
        "# ERD-DELTA M116\n\nchange x\n")


def test_consult_scoped_context_ships_task_entry_not_full_plan(tmp_path):
    """D-116: a task consult ships that task's plan entry (plus standing
    summary + delta), never the full plan, standing ERD, or contracts."""
    stage_consult_full_fixtures(tmp_path)
    r = run_consult(tmp_path, [VALID_DIAG])
    assert r.returncode == 0, r.stderr
    prompt = (tmp_path / "prompts" / "1").read_text()
    assert "### task-entry (" in prompt
    assert "consulted-task-brief-marker" in prompt
    assert "### plan (" not in prompt
    assert "### contracts" not in prompt


def test_consult_drift_keeps_full_plan_and_contracts(tmp_path):
    """D-116: a DRIFT consult judges the whole decomposition, so it keeps
    the full plan + contracts + delta context."""
    stage_consult_full_fixtures(tmp_path)
    r = run_consult(tmp_path, [VALID_DIAG], task_id="DRIFT", evidence="spec drift")
    assert r.returncode == 0, r.stderr
    prompt = (tmp_path / "prompts" / "1").read_text()
    assert "### plan (" in prompt
    assert "### contracts" in prompt


def test_consult_failing_test_files_attached_to_context(tmp_path):
    """D-116: evidence-grepped failing test files ship as labeled blocks."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ui.py").write_text("def test_thing(): pass\n")
    r = run_consult(
        tmp_path, [VALID_DIAG],
        evidence="2 attempts failed; tests/test_ui.py::test_thing red",
    )
    assert r.returncode == 0, r.stderr
    prompt = (tmp_path / "prompts" / "1").read_text()
    assert "### failing-test (tests/test_ui.py)" in prompt
    assert "def test_thing" in prompt


def test_coder_context_never_ships_contracts():
    """D-116: the coder's brief is self-contained (Rule 8) — run_coder's
    context is brief + existing file, never the frozen contracts."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    assert 'coder_prompt "$file" "$instr" > "$LOG_DIR' in source, \
        "run_coder must build its context via coder_prompt (D-216)"
    body = re.search(r"^coder_prompt\(\) \{(.*?)^\}", source, re.S | re.M).group(1)
    assert re.findall(r'build_context[^\n]*', body) == ['build_context "existing:$1"'], \
        "coder context must be the existing file + brief only"
    assert '"ERD:$APPROVED/ERD.md"' not in source
    assert '"ERD:$APPROVED/ERD.md"' not in source.replace(
        '"standing:${STANDING_SUMMARY:-$APPROVED/ERD.md}"', "",
    ), "a raw standing-ERD label survived the D-116 relabel"


def test_em_context_sites_use_standing_summary():
    """D-116: every EM call site ships the generated standing summary under
    the `standing:` label; the full standing ERD is never the EM context."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    labels = re.findall(r'"standing:\$\{STANDING_SUMMARY:-\$APPROVED/ERD\.md\}"', source)
    assert len(labels) == 6, f"expected 6 standing-label sites (4 plan/drift + 2 consult branches), got {len(labels)}"
    assert 'python3 "$PLANE_DIR/scripts/standing-summary.py"' in source
    assert 'STANDING_SUMMARY="$STATE_DIR/standing-summary.md"' in source


def test_standing_summary_keeps_invariants_collapses_architecture(tmp_path):
    """D-116: the generator keeps standing rules verbatim and collapses the
    accumulated as-built prose to a per-file map. The review cut appended
    surfaces entirely: oracle mappings, smoke tours, risk registers, and
    file inventories do not belong in milestone context, and descriptions
    are capped at a word boundary (no tail-token bleed)."""
    erd = tmp_path / "ERD.md"
    erd.write_text(
        "## Model-selector invariant\n\n**MUST NEVER** be disabled.\n\n"
        "## As-built architecture — front end\n\n"
        "* **`src/static/chrome.js`** — themes, a very long description that "
        "should be truncated because it repeats the accumulated milestone "
        "detail the summary exists to drop, and it goes on and on past the "
        "truncation threshold with no informational value left in it.\n"
        "* **`src/static/catalog.js`** — dropdown lifecycle.\n\n"
        "## File inventory\n\n| file | owner |\n|------|-------|\n"
    )
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "standing-summary.py"), str(erd)],
        capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stderr
    assert "**MUST NEVER** be disabled." in out.stdout
    assert "## File map" in out.stdout
    assert "- `src/static/catalog.js` — dropdown lifecycle." in out.stdout
    assert "- `src/static/chrome.js` — themes, a very long description that " \
        "should be truncated because it repeats the accumulated milestone " \
        "detail the summary exists to..." in out.stdout
    assert "no informational value left in it" not in out.stdout, (
        "the 140-char cap must cut the tail, not ship it")
    assert "## File inventory" not in out.stdout, (
        "appendix surfaces are dropped, not retained")
    assert "| file | owner |" not in out.stdout
    assert len(out.stdout.encode()) <= len(erd.read_bytes()), (
        "the summary must never exceed its source")


def test_standing_summary_missing_erd_exits_nonzero(tmp_path):
    """D-116: a missing ERD must fail the generator so the orchestrator's
    fallback to the full standing ERD is the loud, explicit path."""
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "standing-summary.py"),
         str(tmp_path / "nope.md")],
        capture_output=True, text=True,
    )
    assert out.returncode == 1


def test_plan_mapped_ids_is_the_delta_scope(tmp_path):
    """D-119: plan_mapped_ids extracts the dedup union of plan-mapped
    node-ids in task order — the same union the D-112 verdict uses. Carried
    node-ids never appear in the plan, so the plan's union IS the delta
    scope for re-plan calls."""
    src = (SCRIPTS / "orchestrate.sh").read_text()
    helper = re.search(r"^plan_mapped_ids\(\) \{.*?^\}", src, re.M | re.S)
    assert helper, "plan_mapped_ids not found — extractor drift"
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps({
        "tasks": [
            {"id": "T1", "file": "src/a.py", "tests": ["n1", "n2"]},
            {"id": "T2", "file": "src/b.py", "tests": ["n2", "n3"]},
        ],
    }))
    runner = f"""#!/usr/bin/env bash
set -euo pipefail
cd {tmp_path}
{helper.group(0)}
plan_mapped_ids"""
    r = subprocess.run(["bash", "-c", runner], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "n1, n2, n3"


def test_replan_contexts_scope_nodeids_not_full_file():
    """D-119 + D-124: decomp-wrong and drift re-plan calls print the scoped
    plan-mapped list and no longer ship the full test-nodeids file; the
    greenfield plan emission ships the delta-scoped set (union of the active
    deltas' changed_tests), falling back to the full file only when no
    active delta range exists."""
    src = (SCRIPTS / "orchestrate.sh").read_text()
    assert src.count("test-nodeids:${NODEIDS_SCOPE:-$APPROVED/test-nodeids}") == 1, (
        "greenfield emission must scope test-nodeids with the D-124 delta "
        "fallback"
    )
    assert src.count("test-nodeids:$APPROVED/test-nodeids") == 0, (
        "no site may ship the full test-nodeids file unconditionally"
    )
    assert src.count("$(plan_mapped_ids)") == 2, (
        "expected the scoped list at decomp-wrong AND drift re-plan"
    )
    assert src.count("the shell routes carried coverage itself (D-119)") == 2
    # D-233: both re-plan prompts name the tests the gate will require, so
    # the EM is not told to keep "required" tests it cannot identify.
    assert src.count("These are REQUIRED and must stay mapped") == 2
    assert src.count("$(required_milestone_ids)") == 2


def test_prompt_files_match_d116_context_rules():
    """D-116: coder.md no longer promises pasted contracts; em.md names the
    standing summary + delta as the arriving context."""
    coder = (SCRIPTS.parent / ".opencode" / "prompts" / "coder.md").read_text()
    assert "The frozen contracts" not in coder
    assert "Match interfaces exactly against the contracts pasted" not in coder
    em = (SCRIPTS.parent / ".opencode" / "prompts" / "em.md").read_text()
    assert "`standing` block plus `ERD-delta`" in em
    assert "minimal summary of the standing architecture" in em


def run_tpm_pack(tmp_path, with_delta=True, with_summary_generator=True):
    """D-117 fixture: a fake repo tree with tpm-pack.sh + the two python
    helpers it calls, so the real script runs against a controlled spec."""
    repo = tmp_path / "repo"
    (repo / "scripts" / ".approved").mkdir(parents=True)
    (repo / "scripts" / "schemas").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    for name in ("tpm-pack.sh", "spec_artifacts.py", "context-budget.py"):
        shutil.copy(SCRIPTS / name, repo / "scripts" / name)
    if with_summary_generator:
        shutil.copy(SCRIPTS / "standing-summary.py",
                    repo / "scripts" / "standing-summary.py")
    (repo / "scripts" / ".approved" / "VERSION").write_text("117\n")
    (repo / "scripts" / ".approved" / "PRD.md").write_text(
        "# PRD\n\n## What fixture is\n\n"
        "Fixture is a local product with one current milestone.\n\n"
        "## Acceptance criteria\n\n"
        "* **AC-OLD:** DISTINCT_ACCUMULATED_PRODUCT_DETAIL that the capsule "
        "exists to collapse, long enough as standing prose to prove the "
        "generated slice is smaller than its source artifact.\n")
    (repo / "scripts" / ".approved" / "ERD.md").write_text(
        "## Model-selector invariant\n\nkeep me\n\n"
        "## As-built architecture — front end\n\n"
        "* **`src/static/app.js`** — the whole accumulated milestone detail "
        "that the summary exists to drop, going on and on past the "
        "truncation threshold with no informational value left in it.\n")
    if with_delta:
        (repo / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
            "# ERD-DELTA M117\n\n"
            "## Changed acceptance criteria\n\n"
            "* **AC-117:** change app.js\n")
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        '{"files": ["src/static/app.js"], "smoke_checks": [], '
        '"test_mapping": {}}\n')
    (repo / "docs" / "TPM-ROLE.md").write_text("# TPM role\n")
    (repo / "scripts" / "schemas" / "contracts.schema.json").write_text("{}\n")
    return subprocess.run(
        ["bash", str(repo / "scripts" / "tpm-pack.sh")],
        capture_output=True, text=True, cwd=str(repo),
    )


def test_tpm_pack_ships_milestone_slice_not_standing_erd(tmp_path):
    """The full PRD remains visible; ERD context stays milestone-scoped."""
    r = run_tpm_pack(tmp_path, with_delta=True)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "=== CONTEXT FILE: scripts/.approved/ERD-DELTA.md ===" in out
    assert "per-file map" in out
    assert "- `src/static/app.js` — the whole accumulated milestone detail " \
        "that the summary exists to drop, going on and on past the " \
        "truncation threshold with no..." in out
    assert "=== CONTEXT FILE: scripts/.approved/ERD.md ===" not in out
    assert "no informational value left in it" not in out
    assert "=== CONTEXT FILE: scripts/.approved/PRD.md ===" in out
    assert "Fixture is a local product with one current milestone." in out
    assert "AC-117" in out
    assert "AC-OLD" in out
    assert "DISTINCT_ACCUMULATED_PRODUCT_DETAIL" in out
    assert "=== CONTEXT FILE: scripts/.approved/contracts.json ===" in out


def test_tpm_pack_no_delta_ships_standing_summary_not_full_erd(tmp_path):
    """D-147 amended: no-delta still trims ERD but always ships full PRD."""
    r = run_tpm_pack(tmp_path, with_delta=False)
    assert r.returncode == 0, r.stderr
    assert "standing-summary.md (generated from ERD.md" in r.stdout
    assert "=== CONTEXT FILE: scripts/.approved/ERD.md ===" not in r.stdout
    assert "=== CONTEXT FILE: scripts/.approved/ERD-DELTA.md ===" not in r.stdout
    assert "AC-OLD" in r.stdout
    assert "DISTINCT_ACCUMULATED_PRODUCT_DETAIL" in r.stdout


def run_tpm_view(tmp_path, with_escalation=True):
    """D-162 fixture: a fake child repo with tpm-view.sh + spec_artifacts.py,
    so the real script runs against a controlled tree."""
    repo = tmp_path / "repo"
    (repo / "scripts" / ".approved" / "captures").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    (repo / ".tpm").mkdir(parents=True)
    (repo / ".pipeline-state" / "escalations" / "t1").mkdir(parents=True)
    for name in ("tpm-view.sh", "spec_artifacts.py"):
        shutil.copy(SCRIPTS / name, repo / "scripts" / name)
    (repo / "scripts" / ".approved" / "PRD.md").write_text("# PRD\n")
    (repo / "scripts" / ".approved" / "ERD.md").write_text("# ERD\n")
    (repo / "scripts" / ".approved" / "contracts.json").write_text("{}\n")
    (repo / "scripts" / ".approved" / "captures" / "probe.log").write_text("raw\n")
    (repo / "tests" / "test_a.py").write_text("def test_a(): assert 1\n")
    (repo / "docs" / "TPM-ROLE.md").write_text("# TPM role\n")
    if with_escalation:
        (repo / ".pipeline-state" / "escalations" / "BATCH.md").write_text(
            "# BATCH\nsrc/api/foo.py:12 broken\nbundle evidence text\n")
        (repo / ".pipeline-state" / "escalations" / "t1" / "bundle.md").write_text(
            "frozen test excerpt\nsrc/services/x.py quoted\n")
    return subprocess.run(
        ["bash", str(repo / "scripts" / "tpm-view.sh")],
        capture_output=True, text=True, cwd=str(repo))


def test_tpm_view_materializes_spec_tests_escalations_without_src(tmp_path):
    """D-162: the materialized view carries the spec policy set, the frozen
    tests, TPM-ROLE.md and a sanitized escalation batch — and no src/."""
    r = run_tpm_view(tmp_path)
    assert r.returncode == 0, r.stderr
    view = tmp_path / "repo" / ".tpm" / "view"
    assert (view / "PRD.md").exists()
    assert (view / "ERD.md").exists()
    assert (view / "contracts.json").exists()
    assert (view / "captures" / "probe.log").exists()
    assert (view / "tests" / "test_a.py").exists()
    assert (view / "TPM-ROLE.md").exists()
    assert not (view / "src").exists()
    assert (view / "outbox").is_symlink()
    assert (view / "outbox").resolve() \
        == (tmp_path / "repo" / ".tpm" / "outbox").resolve()


def test_tpm_view_sanitizes_src_lines_and_rebuild_is_deterministic(tmp_path):
    """D-162: escalation copies drop src/ path lines; a rebuild removes
    stale files (deterministic materialization, no accumulation)."""
    r = run_tpm_view(tmp_path)
    assert r.returncode == 0, r.stderr
    view = tmp_path / "repo" / ".tpm" / "view"
    batch = (view / "escalations" / "BATCH.md").read_text()
    assert "src/api/foo.py:12 broken" not in batch
    assert "bundle evidence text" in batch
    bundle = (view / "escalations" / "t1-bundle.md").read_text()
    assert "src/services/x.py quoted" not in bundle
    assert "frozen test excerpt" in bundle
    (view / "stale.md").write_text("x")
    r2 = subprocess.run(
        ["bash", str(tmp_path / "repo" / "scripts" / "tpm-view.sh")],
        capture_output=True, text=True, cwd=str(tmp_path / "repo"))
    assert r2.returncode == 0, r2.stderr
    assert not (view / "stale.md").exists()


def test_tpm_view_warns_and_succeeds_without_frozen_spec(tmp_path):
    """D-162: a tree with no scripts/.approved (template repo, pre-freeze)
    warns per absent artifact and still builds tests/ + TPM-ROLE.md."""
    r = run_tpm_view(tmp_path)
    assert r.returncode == 0, r.stderr
    repo = tmp_path / "repo"
    shutil.rmtree(repo / "scripts" / ".approved")
    r2 = subprocess.run(
        ["bash", str(repo / "scripts" / "tpm-view.sh")],
        capture_output=True, text=True, cwd=str(repo))
    assert r2.returncode == 0, r2.stderr
    assert "no scripts/.approved/PRD.md to materialize" in r2.stderr
    view = repo / ".tpm" / "view"
    assert not (view / "PRD.md").exists()
    assert (view / "tests" / "test_a.py").exists()
    assert (view / "TPM-ROLE.md").exists()
    assert not (view / "src").exists()


def test_tpm_pack_generator_failure_falls_back_to_full_erd(tmp_path):
    """D-117: summary generation failure falls back to the full standing
    ERD, and the warning goes to stderr — the bundle is a verbatim relay
    (D-49), so it must stay clean."""
    r = run_tpm_pack(tmp_path, with_delta=True, with_summary_generator=False)
    assert r.returncode == 0, r.stderr
    assert "=== CONTEXT FILE: scripts/.approved/ERD.md ===" in r.stdout
    assert "standing summary generation failed" in r.stderr
    assert "standing summary generation failed" not in r.stdout


def test_edit_mode_output_budget_has_no_hardcoded_call_site():
    """The old 4096 literal was hardcoded at the run_coder call site.
    After D-117, the coder edit-mode budget is a validated env var and the
    call site must reference $SWBP_CODER_EDIT_MAX_OUTPUT — never a bare
    integer. This is the regression check that a future edit doesn't
    silently reintroduce the literal alongside the env var."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    assert re.search(
        r'^SWBP_CODER_EDIT_MAX_OUTPUT="\$\{SWBP_CODER_EDIT_MAX_OUTPUT:-20480\}"$',
        source, re.M,
    ), "declaration missing or default changed"
    run_coder = source[source.index("run_coder() {"):
                       source.index("# --- D-115: protocol failures", 0)
                       if "# --- D-115: protocol failures" in source
                       else source.index("consult_em() {")]
    boundary = re.search(r'SWBP_MAX_OUTPUT="\$out_budget"', run_coder)
    assert boundary, "SWBP_MAX_OUTPUT plumb line moved — extractor drift"
    edit_budget = re.search(
        r'\[ -n "\$existing" \] && out_budget="\$SWBP_CODER_EDIT_MAX_OUTPUT"',
        run_coder,
    )
    assert edit_budget, (
        "run_coder no longer sources out_budget from SWBP_CODER_EDIT_MAX_OUTPUT — "
        "either the env var was removed or a hardcoded literal snuck back"
    )
    # No stray literal 4096 remains at the SWBP_MAX_OUTPUT= assignment.
    assert not re.search(r"out_budget=4096\b", run_coder), \
        "hardcoded 4096 reappeared in run_coder"


def test_edit_mode_budget_validates_input_strictly(tmp_path):
    """SWBP_CODER_EDIT_MAX_OUTPUT must halt on empty/zero/negative/non-int.
    Silent repair (defaulting a bad value to 4096) would hide config drift —
    exactly the class of "detected but not enforced" defect Rule 6 warns
    against. Extracts the validation block and drives it against every
    invalid shape."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    validation = re.search(
        r'case "\$SWBP_CODER_EDIT_MAX_OUTPUT" in.*?esac',
        source, re.S,
    )
    assert validation, "validation block moved or removed"
    prelude = 'die() { echo "$*" >&2; exit 1; }\n'
    script = prelude + validation.group(0)

    def run_with(val):
        return subprocess.run(
            ["bash", "-c", f'set -euo pipefail\nSWBP_CODER_EDIT_MAX_OUTPUT={val!r}\n{script}\necho ACCEPTED'],
            capture_output=True, text=True,
        )

    # Rejects: empty, non-integer, zero, negative (leading '-' is non-digit),
    # decimal (non-digit), whitespace.
    for bad in ("", "abc", "0", "-1", "3.5", "   ", "8192a", "1 2"):
        r = run_with(bad)
        assert r.returncode != 0, f"silently accepted bad value {bad!r}: {r.stdout}"
        assert "SWBP_CODER_EDIT_MAX_OUTPUT must be a positive integer" in r.stderr, \
            f"die message missing for {bad!r}: {r.stderr}"
        assert "ACCEPTED" not in r.stdout, f"proceeded past validation for {bad!r}"
    # Accepts: 4096 (default), 8192 (diagnostic), 1 (smallest positive).
    for good in ("4096", "8192", "1"):
        r = run_with(good)
        assert r.returncode == 0, f"rejected valid value {good}: {r.stderr}"
        assert "ACCEPTED" in r.stdout, f"failed to proceed past validation for {good}"


def test_edit_mode_budget_reaches_llm_call(tmp_path):
    """End-to-end plumb through the REAL run_coder (drive-coder extracts it):
    SWBP_CODER_EDIT_MAX_OUTPUT set at run entry must reach the llm-call
    boundary as SWBP_MAX_OUTPUT with the same value, for edit-mode
    (existing-file) calls only. Create-mode calls must still export
    SWBP_MAX_OUTPUT="" (D-59's "no per-call override" contract). The stub
    llm-call.sh records the env value the shell handed it — the exact
    boundary the real llm-call would consume. No run_coder logic is
    re-implemented here; the entry default mirrors orchestrate.sh:51."""
    # Edit mode needs a pre-existing file and a NO-CHANGES reply (applier
    # noop, so the budget assertion is what this test is about).
    src = tmp_path / "src"
    src.mkdir()
    (src / "x.py").write_text("X = 1\n")

    def drive(budget, preexist):
        if preexist:
            (tmp_path / "replies").mkdir(exist_ok=True)
            (tmp_path / "replies" / "1").write_text("=== NO CHANGES ===\n")
        env = {**os.environ, "SWBP_CODER_EDIT_MAX_OUTPUT": budget}
        return subprocess.run(
            ["bash", str(DRIVE_CODER), str(tmp_path), "T7",
             "src/x.py", "0", budget],
            capture_output=True, text=True, env=env,
        )

    def seen(r):
        assert "ENVLOG:" in r.stdout, (r.stdout, r.stderr)
        return [line for line in r.stdout.splitlines()
                if line.startswith("SWBP_MAX_OUTPUT=")][0]

    # Override reaches the boundary: edit mode sees 8192.
    assert seen(drive("8192", preexist=True)) == "SWBP_MAX_OUTPUT=8192"
    # Default (mirrored from orchestrate.sh entry, D-217): edit mode sees 20480.
    (tmp_path / "envlog").unlink(missing_ok=True)
    # A budget-only FIFTH arg with no env override is not how the test drives
    # the default; drive the harness default by passing nothing over env.
    default = subprocess.run(
        ["bash", str(DRIVE_CODER), str(tmp_path), "T7", "src/x.py", "0", "20480"],
        capture_output=True, text=True,
    )
    assert seen(default) == "SWBP_MAX_OUTPUT=20480"
    # Create mode ignores the override; SWBP_MAX_OUTPUT is empty.
    fresh = tmp_path / "create"
    fresh.mkdir()
    create_env = {**os.environ, "SWBP_CODER_EDIT_MAX_OUTPUT": "8192"}
    (fresh / "replies").mkdir()
    (fresh / "replies" / "1").write_text("Y = 2\n")
    created = subprocess.run(
        ["bash", str(DRIVE_CODER), str(fresh), "T7",
         "src/new.py", "0", "8192"],
        capture_output=True, text=True, env=create_env,
    )
    assert seen(created) == "SWBP_MAX_OUTPUT="


def test_feature_summary_names_unaccounted_time_on_silent_crash(tmp_path):
    """Regression: the first feature-summary reported "wall clock: 409s"
    for the M33 crash while the real run lasted 869s. Reporting through-
    last-event as wall clock hides silent halts — the exact defect
    measurement is supposed to surface. When the exit trap did not run
    and no run-exit.log exists, the tool must still detect the gap using
    filesystem mtimes, and label the delta unaccounted rather than
    swallowing it into "overhead"."""
    import time
    (tmp_path / "scripts" / ".approved").mkdir(parents=True)
    (tmp_path / "scripts" / ".approved" / "VERSION").write_text("76\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t",
         "add", "-A"], check=True)
    refreeze_ts = int(time.time()) - 900   # refreeze 15 minutes ago
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-q", "-m", "[refreeze v76]",
         "--date", f"@{refreeze_ts} +0000"],
        env={**os.environ,
             "GIT_COMMITTER_DATE": f"@{refreeze_ts} +0000",
             "GIT_AUTHOR_DATE": f"@{refreeze_ts} +0000"},
        check=True,
    )
    state = tmp_path / ".pipeline-state"
    (state / "logs").mkdir(parents=True)
    timings = state / "logs" / "timings.tsv"
    timings.write_text(
        "19:00:00\t0s\trun start (budget 1200s)\n"
        "19:00:01\t1s\tpre-flight done (spec v76)\n"
        "19:00:01\t1s\tem-call start -> tasks/plan.json\n"
        "19:06:49\t409s\tcoder T1 attempt 1 start (src/services/storage.py)\n"
    )
    # Simulate the actual M33 silent-halt: pipeline started ~600s ago,
    # last logged event 409s into the run, real activity ended 100s ago
    # (the trap did not run, so real end must be inferred from mtimes).
    now = time.time()
    run_start = now - 600
    real_end = now - 100
    os.utime(timings, (run_start, run_start))
    fresh = state / "phase"
    fresh.write_text("")
    os.utime(fresh, (real_end, real_end))

    r = subprocess.run(
        ["python3", str(SCRIPTS / "feature-summary.py")],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    assert "UNACCOUNTED:" in r.stdout, r.stdout
    # The tool must not report "409s" as wall clock when the run kept running.
    assert re.search(r"wall clock: (?!409s)\d+s", r.stdout), (
        f"tool reported the through-last-event count as wall clock:\n{r.stdout}"
    )


def test_run_exit_trap_records_every_termination_path(tmp_path):
    """Regression: M33 v76 crashed with no HALT and no evidence — nothing
    downstream could tell "died mid-task" from "halted for the operator".
    The EXIT trap must record rc, phase, task target, and last timings row
    on every path (success, die, uncaught error), so run-exit.log is a
    reliable ground truth for the next feature-summary. Not an escalation
    substitute: unexpected rc must not fabricate a bundle."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    measurement_fn = re.search(
        r"^record_measurement\(\) \{.*?^\}$", source, re.M | re.S,
    )
    assert measurement_fn, "record_measurement not found — extractor drift"
    fn = re.search(r"^record_exit\(\) \{.*?^\}$", source, re.M | re.S)
    assert fn, "record_exit not found — extractor drift"
    fn_body = measurement_fn.group(0) + "\n\n" + fn.group(0)
    trap_line = re.search(r"^trap 'record_exit \"\$BASH_COMMAND\"' EXIT\nset -E\ntrap .* ERR$", source, re.M)
    assert trap_line, "EXIT trap not installed"

    state = tmp_path / ".pipeline-state"
    (state / "logs").mkdir(parents=True)
    (state / "phase").write_text("task-T2\n")
    (state / "task_target").write_text("src/api/threads.py\n")
    (state / "logs" / "timings.tsv").write_text(
        "19:25:25\t409s\tcoder T1 attempt 1 start (src/services/storage.py)\n"
    )

    def run(scenario: str) -> tuple[int, str]:
        script = f"""#!/usr/bin/env bash
set -euo pipefail
STATE_DIR={state}
LOG_DIR=$STATE_DIR/logs
MEAS_DIR={tmp_path / ".measurement"}
RUN_T0=$(date +%s)
run_elapsed() {{ echo $(( $(date +%s) - RUN_T0 )); }}
meas() {{ printf '%s\\t%s\\n' "$(date -u +%FT%TZ)" "$1" >> "$MEAS_DIR/counters" 2>/dev/null || true; }}
plan_revisions_used() {{ echo 0; }}
FROZEN_V=77

{fn_body}

{trap_line.group(0)}
{scenario}
"""
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        exit_log = (state / "logs" / "run-exit.log")
        return r.returncode, (exit_log.read_text() if exit_log.is_file() else "")

    # 1) clean exit: rc=0 recorded
    (state / "logs" / "run-exit.log").unlink(missing_ok=True)
    rc, log = run("SUCCESS_RECORDED=1; record_measurement 0 '' ''; exit 0")
    assert rc == 0 and "rc=0" in log and "phase=task-T2" in log
    assert "task=src/api/threads.py" in log
    assert "coder T1 attempt 1 start" in log
    assert (tmp_path / ".measurement" / "counters").is_file(), \
        "measurement summary row must be captured on clean exit"

    # 2) uncaught error (simulates the M33 crash): rc!=0 recorded, no bundle
    (state / "logs" / "run-exit.log").unlink(missing_ok=True)
    rc, log = run("false  # simulate unbounded-variable-style abort")
    assert rc == 1 and "rc=1" in log and "phase=task-T2" in log
    assert "reason=crashed (exit 1) while running: false" in log
    assert not (state / "escalations").exists(), \
        "trap must not fabricate an escalation on unexpected exit"

    # 3) explicit die-style: rc=1 recorded even with a wildly divergent phase
    (state / "phase").write_text("plan\n")
    (state / "logs" / "run-exit.log").unlink(missing_ok=True)
    rc, log = run("DIE_MESSAGE=halted; exit 3")
    assert rc == 3 and "rc=3" in log and "phase=plan" in log and "reason=halted" in log

    # 4) a signal: the status is an older command's, here a success
    (state / "logs" / "run-exit.log").unlink(missing_ok=True)
    rc, log = run("true; kill -TERM $$; sleep 1")
    assert rc == -signal.SIGTERM and "rc=130" in log and "failure_class=infrastructure" in log


def test_success_metrics_are_persisted_before_teardown_and_report(tmp_path):
    """Regression: the success path used to delete timings.tsv, run the
    idempotent metrics reporter, and only then let the EXIT trap persist the
    current rc=0 row. The milestone row therefore froze without its own run.

    Exercise the production measurement producer through the real ordering:
    capture -> teardown -> metrics-report -> EXIT trap. The report must count
    the current success once, retain its timing copy, and the trap must not
    append a duplicate terminal event.
    """
    source = (SCRIPTS / "orchestrate.sh").read_text()
    measurement_fn = re.search(
        r"^record_measurement\(\) \{.*?^\}$", source, re.M | re.S,
    )
    exit_fn = re.search(r"^record_exit\(\) \{.*?^\}$", source, re.M | re.S)
    assert measurement_fn and exit_fn, "measurement producer extractor drift"

    capture_at = source.index('  record_measurement 0 "" ""')
    recorded_at = source.index("  SUCCESS_RECORDED=1", capture_at)
    teardown_at = source.index('  rm -rf "$STATE_DIR"', recorded_at)
    report_at = source.index(
        '  if ! python3 "$METRICS_REPORT_TOOL"', teardown_at,
    )
    assert capture_at < recorded_at < teardown_at < report_at

    state = tmp_path / ".pipeline-state"
    logs = state / "logs"
    logs.mkdir(parents=True)
    (logs / "timings.tsv").write_text(
        "10:00:00\t0s\trun start (budget 1200s)\n"
        "10:00:05\t5s\tpre-flight done (spec v106)\n"
        "10:00:20\t20s\tpytest selftest\n"
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "--allow-empty", "-m", "[success] spec v106"],
        cwd=tmp_path, check=True,
    )

    script = f"""#!/usr/bin/env bash
set -euo pipefail
STATE_DIR="{state}"
LOG_DIR="$STATE_DIR/logs"
MEAS_DIR="{tmp_path / '.measurement'}"
METRICS_REPORT_TOOL="{SCRIPTS / 'metrics-report.py'}"
RUN_T0=$(date +%s)
run_elapsed() {{ echo $(( $(date +%s) - RUN_T0 )); }}
meas() {{ printf '%s\\t%s\\n' "$(date -u +%FT%TZ)" "$1" >> "$MEAS_DIR/counters" 2>/dev/null || true; }}
plan_revisions_used() {{ echo 0; }}
FROZEN_V=106

{measurement_fn.group(0)}

{exit_fn.group(0)}

trap 'record_exit' EXIT
record_measurement 0 "" ""
SUCCESS_RECORDED=1
rm -rf "$STATE_DIR"
python3 "$METRICS_REPORT_TOOL" --root "$PWD" --milestone HEAD --feature "v$FROZEN_V"
exit 0
"""
    result = subprocess.run(
        ["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)

    counters = (tmp_path / ".measurement" / "counters").read_text()
    assert counters.count("exit rc=0") == 1, counters
    timing_copies = list((tmp_path / ".measurement").glob("timings-*.tsv"))
    assert len(timing_copies) == 1
    assert "pytest selftest" in timing_copies[0].read_text()

    rows = (tmp_path / ".measurement" / "metrics.tsv").read_text().splitlines()
    assert len(rows) == 2
    metrics = dict(zip(rows[0].split("\t"), rows[1].split("\t")))
    assert metrics["feature"] == "v106"
    assert metrics["success_runs"] == "1"
    assert metrics["retry_runs"] == "0"
    assert metrics["selftest_count"] == "1"


def test_metrics_guard_binds_to_this_runs_success_commit(tmp_path):
    """P3-5: `--milestone HEAD` must bind to the commit THIS run made. A
    subject-only `git log -1 --format=%s` check passes when the PREVIOUS
    milestone already carries a `[success] spec vN` subject and today's
    commit did not land. The guard requires the pre-commit SHA to advance AND
    the new subject to be exact. Arm A: the commit lands -> row recorded.
    Arm B (M2b criterion 4): a failing pre-commit hook aborts the [success]
    commit -> finalize_success exits 3 (validated-but-unfinalized) before the
    metrics guard, HEAD unchanged, no row bound to the stale HEAD."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    guard = re.search(
        r"^  # P3-5: the metrics row must bind to THIS milestone's \[success\] commit.*?"
        r"^  exit 0$",
        source, re.M | re.S,
    )
    assert guard, "P3-5 metrics guard not found in orchestrate.sh — extractor drift"
    block = guard.group(0)

    def run_arm(arm, hook_aborts):
        arm_dir = tmp_path / arm
        arm_dir.mkdir()
        state = arm_dir / ".pipeline-state"
        mea = arm_dir / ".measurement"
        logs = state / "logs"
        logs.mkdir(parents=True)
        (logs / "timings.tsv").write_text(
            "10:00:00\t0s\trun start (budget 1200s)\n"
            "10:00:05\t5s\tpre-flight done (spec v106)\n"
        )
        subprocess.run(["git", "init", "-q"], cwd=arm_dir, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=arm_dir, check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=arm_dir, check=True)
        # seed HEAD with the PRIOR milestone's commit: a subject-only guard
        # would pass against it once today's commit fails
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t",
             "commit", "-q", "--allow-empty", "-m", "[success] spec v105"],
            cwd=arm_dir, check=True,
        )
        if hook_aborts:
            hooks = arm_dir / ".git" / "hooks"
            hooks.mkdir(exist_ok=True)
            (hooks / "pre-commit").write_text("#!/usr/bin/env bash\nexit 1\n")
            (hooks / "pre-commit").chmod(0o755)
        # The production path `git add`s the success artifacts before the
        # guard; stage a file the same way so the commit actually fires.
        (state / "ledger.md").write_text("row\n")
        subprocess.run(["git", "add", ".pipeline-state/ledger.md"],
                       cwd=arm_dir, check=True)
        script = """#!/usr/bin/env bash
set -euo pipefail
# T7 M1 (D-174): the extracted guard block commits through the broker.
source {broker}
STATE_DIR="{state}"
LOG_DIR="$STATE_DIR/logs"
MEAS_DIR="{mea}"
METRICS_REPORT_TOOL="{tool}"
FROZEN_V=106
__GUARD_BLOCK__
""".format(state=state, mea=mea, tool=SCRIPTS / "metrics-report.py",
           broker=SCRIPTS / "git-provenance.sh")
        script = script.replace("__GUARD_BLOCK__", block)
        return subprocess.run(
            ["bash", "-c", script], cwd=arm_dir, capture_output=True, text=True,
        )

    r = run_arm("a", hook_aborts=False)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "metrics row NOT recorded" not in r.stderr
    rows = (tmp_path / "a" / ".measurement" / "metrics.tsv").read_text().splitlines()
    assert len(rows) == 2 and "feature" in rows[0], rows
    metrics = dict(zip(rows[0].split("\t"), rows[1].split("\t")))
    assert metrics["feature"] == "v106"
    head = subprocess.run(
        ["git", "log", "-1", "--format=%s"], cwd=tmp_path / "a",
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert head == "[success] spec v106", "arm A must advance HEAD"

    r = run_arm("b", hook_aborts=True)
    # M2b criterion 4: a failed [success] commit is no longer swallowed — it
    # exits 3 before the metrics guard, so no row binds to the stale HEAD.
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "FINALIZATION FAILED" in r.stderr, r.stderr
    assert not (tmp_path / "b" / ".measurement" / "metrics.tsv").exists(), \
        "a failed [success] commit must not produce a row bound to a stale HEAD"
    head = subprocess.run(
        ["git", "log", "-1", "--format=%s"], cwd=tmp_path / "b",
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert head == "[success] spec v105", \
        "the ARM B guard must not have committed anything"


def test_plan_revisions_helper_precedes_early_exit_trap():
    """The EXIT trap runs on preflight failures, before the plan phase.

    The Vortex M1 preflight exposed the ordering defect: record_measurement()
    called plan_revisions_used(), but that helper's definition was below the
    preflight and had not executed yet. Pin the load order directly so a
    future source move cannot reintroduce `command not found` on early exits.
    """
    source = (SCRIPTS / "orchestrate.sh").read_text()
    helper = source.index("plan_revisions_used() {")
    exit_trap = source.index("trap 'record_exit ")
    plan_phase = source.index("# --- Plan phase:")
    assert helper < exit_trap < plan_phase
    assert source.count("plan_revisions_used() {") == 1


def test_orchestrate_exit_row_carries_fault_role():
    """The terminal measurement row must name the fault attribution.

    Vortex backlog: a failed milestone's counters row recorded rc + phase
    but not whether the EM, coder, TPM, or the pipeline was at fault —
    post-hoc analysis required a human to read archived transcripts.
    FAULT_ROLE is set at each terminal halt site (the seat the operator
    looks at) and defaults to the harness itself; the exit row carries it."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    # The exit row field + the harness default.
    assert "fault_role=${FAULT_ROLE:-pipeline}" in source
    assert 'FAULT_ROLE="pipeline"' in source
    # Success attributes to no seat.
    none_at = source.index('FAULT_ROLE="none"')
    assert none_at < source.index('  record_measurement 0 "" ""')
    # Batch halt -> the TPM rung owns the next action.
    tpm_at = source.index('FAULT_ROLE="tpm"')
    assert tpm_at < source.index("  exit 2\n}", tpm_at)
    # Fail-fast task halt -> the coder's transcripts are the evidence.
    coder_at = source.index('FAULT_ROLE="coder"')
    assert coder_at < source.index(
        "die \"task $id failed on first attempt", coder_at)
    # Both EM-invalid halts (plan revisions, diagnosis retry) attribute to EM:
    # the nearest FAULT_ROLE assignment before each die is the em one.
    for die in ('die "plan invalid after $revs EM revisions',
                'die "EM diagnosis for $id still invalid after one retry'):
        die_at = source.index(die)
        em_at = source.rindex('FAULT_ROLE="em"', 0, die_at)
        assert source.rindex("FAULT_ROLE=", 0, die_at) == em_at, die
    # The D-169 positive-evidence verdict halts for operator review.
    env_at = source.index('FAULT_ROLE="environment"')
    assert env_at < source.index(
        "die \"task $id diagnosed transient/environmental", env_at)


def test_archive_em_meta_records_model_id(tmp_path):
    """Every archived EM call must record WHICH model produced it.

    Vortex backlog: .em-archive recorded outcomes but not the model, so
    failures could not be correlated with model versions post-hoc.
    SWBP_EM_MODEL is the D-105 runtime contract; archive_em stamps it into
    meta.txt (unset when the env var is absent, never a silent blank)."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    fn = re.search(r"^archive_em\(\) \{.*?^\}$", source, re.M | re.S)
    assert fn, "archive_em extractor drift"

    def run(model_env):
        archive = tmp_path / f"arch-{model_env or 'unset'}"
        logdir = tmp_path / "logs"
        logdir.mkdir(exist_ok=True)
        (logdir / "em-last.prompt").write_text("p")
        script = f"""#!/usr/bin/env bash
set -euo pipefail
ARCHIVE_DIR="{archive}"
LOG_DIR="{logdir}"
FROZEN_V=9
APPROVED=/nonexistent
{'export SWBP_EM_MODEL=' + repr(model_env) if model_env else 'unset SWBP_EM_MODEL'}
{fn.group(0)}
archive_em plan.json ok
"""
        (tmp_path / "harness.sh").write_text(script)
        subprocess.run(["bash", str(tmp_path / "harness.sh")],
                       check=True, capture_output=True, text=True)
        meta = next(archive.glob("*/meta.txt"))
        return meta.read_text()

    assert "em_model=mtplx-27b\n" in run("mtplx-27b")
    assert "em_model=unset\n" in run(None)


def test_full_suite_execution_is_confined_to_tests_directory():
    """No-argument run_tests cannot discover archives or selftests.

    Static pin: orchestrate.sh hard-refuses to run on macOS (the VM
    boundary, D-55), so this seam's static shape is pinned here and its
    runtime behavior by test_run_tests_invokes_pytest_only_on_tests_dir
    below (drive-runtime.sh stubs sandbox-run.sh and records the real
    argv). Keep the two in step; the behavioral test is the evidence, this
    grep is the cheap backstop against a rename."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    block = source[source.index("run_tests() {"):
                   source.index("# --- Plan phase")]
    assert 'test_args=(tests/)' in block
    assert '"${test_args[@]}"' in block


def test_run_tests_invokes_pytest_only_on_tests_dir(tmp_path):
    """Real run_tests (drive-runtime extracts it from orchestrate.sh) hands
    the sandbox runner a pytest argv whose collectable paths are all under
    tests/ — both for the no-arg full-suite default and for node-id runs."""
    arg_log = tmp_path / "sandbox-args.log"
    env = {**os.environ, "SANDBOX_ARG_LOG": str(arg_log), "SANDBOX_STUB_RC": "0"}
    r = subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "tests", str(tmp_path)],
        capture_output=True, text=True, env=env,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    args = arg_log.read_text().splitlines()
    assert args and args[0] == "--rw" and "pytest" in args
    # "--" separates the sandbox-run options from the pytest command; the
    # only positional args in that pytest argv are collectable paths.
    sep = args.index("--")
    pytest_args = args[sep + 1:]
    assert pytest_args[0] == "pytest"
    pathy = [a for a in pytest_args[1:]
             if a == "tests/" or a.endswith(".py") or "::" in a]
    assert pathy == ["tests/"], args
    assert all(p == "tests/" or p.startswith("tests/") for p in pathy)


def test_plan_prompt_names_every_required_schema_key():
    # This seam is intentionally a source pin, not an extracted artifact:
    # the EM plan prompt is a bash template with live interpolation at call
    # time (Set erd_version to $FROZEN_V, ${verrs:+ ...}). Pulling it into a
    # static file would require eval-style templating in the model-call path
    # — a worse trade than the one-line anchor cost on prompt rewording.
    # linkbox M1 (2026-07-16): the EM omitted the required top-level
    # "version" key on BOTH fresh-plan emissions — the prompt's checklist
    # named erd_version but not version, and with no plan-being-revised to
    # copy the key from, the local EM follows the checklist literally.
    # Prompt-schema drift: every key the schema requires must be named in
    # the emission prompt.
    orch = (SCRIPTS / "orchestrate.sh").read_text()
    prompt = re.search(
        r'"Decompose the frozen ERD into atomic ONE-FILE tasks.*?"',
        orch, re.S).group(0)
    schema = json.loads((SCRIPTS / "schemas" / "plan.schema.json").read_text())
    for key in schema["required"]:
        # word-boundary match: "version" must not be satisfied by the
        # "erd_version" mention (the exact vacuity that hid this defect)
        assert re.search(rf"(?<![A-Za-z_]){re.escape(key)}(?![A-Za-z_])", prompt), (
            f"plan.schema.json requires top-level '{key}' but the "
            f"ensure_plan emission prompt never names it")


# --- phase-gate.sh manifest phase (fixes c139cbc) ----------------------------
# Frozen-integrity gate for the pre-commit / conductor path. Three failure
# modes the review found (2026-07-16) and c139cbc fixed:
#   #3 an absent frozen-manifest silently skipped the check (fail-open)
#   #4 a hand-added test file escaped the pin yet ran in the full suite
#   plus a regression pin: gitignored bytecode caches must not false-positive
PHASE_GATE = SCRIPTS / "phase-gate.sh"


def _init_git(repo):
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    # Local identity so refreeze.sh's D-151 fail-closed preflight sees a
    # configured machine (it reads `git config user.email`, which falls back
    # to global config — absent on CI runners, so a fixture without local
    # identity dies at the preflight instead of the check under test).
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"],
        cwd=repo, check=True,
    )
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-qm", "fixture"],
        cwd=repo, check=True,
    )


@pytest.fixture()
def frozen_repo(tmp_path):
    """A post-refreeze child: control-plane manifests, a frozen VERSION,
    one pinned test file on disk. Just enough for phase-gate to run."""
    (tmp_path / "scripts" / ".approved").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts" / "phase-gate.sh").write_bytes(PHASE_GATE.read_bytes())
    (tmp_path / "scripts" / "phase-gate.sh").chmod(0o755)

    (tmp_path / "tests" / "test_x.py").write_text("def test_ok(): pass\n")
    (tmp_path / "scripts" / ".approved" / "VERSION").write_text("1\n")

    # Hash via hashlib, not the sha256sum binary — this fixture must build on
    # a stock macOS host too (the very platform whose missing sha256sum the
    # portable hash_file() below exists for). Format matches sha256sum output.
    def _hash(rel):
        return hashlib.sha256((tmp_path / rel).read_bytes()).hexdigest() + \
            "  " + rel

    (tmp_path / "scripts" / ".approved" / "frozen-manifest").write_text(
        _hash("tests/test_x.py") + "\n")
    (tmp_path / "scripts" / ".manifest-template").write_text(
        _hash("scripts/phase-gate.sh") + "\n")
    (tmp_path / "scripts" / ".manifest-project").write_text("")

    _init_git(tmp_path)
    return tmp_path


def _run_gate(repo, phase="manifest"):
    return subprocess.run(
        ["bash", "scripts/phase-gate.sh", phase, "HEAD"],
        cwd=repo, capture_output=True, text=True,
    )


def test_phase_gate_manifest_baseline_passes(frozen_repo):
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_phase_gate_frozen_manifest_absent_but_version_present_fails(frozen_repo):
    """The whole check used to be wrapped in `[ -f FROZEN ]`, which turned
    deleting the manifest itself into a silent skip. c139cbc fixed the
    trigger to VERSION presence."""
    (frozen_repo / "scripts" / ".approved" / "frozen-manifest").unlink()
    r = _run_gate(frozen_repo)
    assert r.returncode == 1
    assert "frozen-manifest is missing" in r.stdout


def test_phase_gate_pinned_file_tampered_fails(frozen_repo):
    (frozen_repo / "tests" / "test_x.py").write_text("def test_ok(): return 42\n")
    r = _run_gate(frozen_repo)
    assert r.returncode == 1
    assert "frozen spec tampered" in r.stdout


def test_phase_gate_unpinned_test_file_fails(frozen_repo):
    """INV-1 addition coverage — the hash loop catches modification and
    deletion of pinned files, but a fresh tests/test_y.py was invisible
    to the manifest yet ran in the full frozen suite."""
    (frozen_repo / "tests" / "test_stowaway.py").write_text("def test_x(): pass\n")
    r = _run_gate(frozen_repo)
    assert r.returncode == 1
    assert "unpinned test file" in r.stdout
    assert "test_stowaway.py" in r.stdout


def test_phase_gate_gitignored_bytecode_does_not_trip(frozen_repo):
    """Regression pin: the fix uses git ls-files (gitignore-respecting) on
    the disk side so pytest's __pycache__/.pytest_cache don't flag as
    unpinned on any child that has ever run tests."""
    (frozen_repo / ".gitignore").write_text("__pycache__/\n")
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t",
         "add", ".gitignore"],
        cwd=frozen_repo, check=True,
    )
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-qm", "gitignore"],
        cwd=frozen_repo, check=True,
    )
    (frozen_repo / "tests" / "__pycache__").mkdir()
    (frozen_repo / "tests" / "__pycache__" / "test_x.cpython-314.pyc").write_bytes(b"\x00")
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, r.stdout


# --- portable hash in phase-gate.sh (D-152 failure class) --------------------
# The gate runs from the pre-commit hook wherever the CEO commits, including a
# stock macOS host that ships shasum but not sha256sum. The old bare
# `sha256sum` call resolved empty there and every pinned file "mismatched" —
# a fail-closed brick with a misleading tamper message that invites loosening
# the gate. These pin the fallback both ways via a PATH stubbin (house pattern
# from the 2026-07-27 housekeeping incident): every external command the gate
# needs is symlinked into a shadow dir, minus the hasher being simulated away.

_GATE_CMDS = ["bash", "awk", "comm", "cut", "find", "git", "grep", "sort"]


def _stubbin(tmp_path, cmds):
    """PATH-shadow dir symlinking exactly `cmds` (resolved on the host)."""
    stub = tmp_path / f".stubbin-{'-'.join(cmds)}"
    stub.mkdir()
    for c in cmds:
        resolved = shutil.which(c)
        assert resolved, f"host lacks {c}; stubbin fixture cannot run"
        os.symlink(resolved, stub / c)
    return stub


def _run_gate_with_path(repo, bin_dir):
    env = os.environ.copy()
    env["PATH"] = str(bin_dir)
    return subprocess.run(
        ["bash", "scripts/phase-gate.sh", "manifest", "HEAD"],
        cwd=repo, capture_output=True, text=True, env=env,
    )


def test_phase_gate_shasum_only_environment_passes(frozen_repo):
    """No sha256sum on PATH, shasum present — the stock-macOS shape: the
    fallback must produce identical verdicts (green here; the tamper case is
    covered by the binary-present tests above)."""
    r = _run_gate_with_path(frozen_repo, _stubbin(frozen_repo,
                                                  [*_GATE_CMDS, "shasum"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_phase_gate_no_hasher_fails_closed_clearly(frozen_repo):
    """Neither binary exists — fail closed WITH the clear message naming the
    missing tool, never a hash-mismatch noise wall that reads as tampering.
    The message must reach stderr: hash_file runs inside $(...), so a stdout
    echo would be captured and swallowed by the set -e halt."""
    r = _run_gate_with_path(frozen_repo, _stubbin(frozen_repo, _GATE_CMDS))
    assert r.returncode == 1
    assert "no sha256sum or shasum found" in r.stderr
    assert "tampered" not in (r.stdout + r.stderr)


def test_phase_gate_shasum_only_tamper_still_detected(frozen_repo):
    """The fallback must not just pass — it must detect. Tampering under the
    shasum-only environment fails with the same verdict as the GNU path."""
    (frozen_repo / "tests" / "test_x.py").write_text("def test_ok(): return 42\n")
    r = _run_gate_with_path(frozen_repo, _stubbin(frozen_repo,
                                                  [*_GATE_CMDS, "shasum"]))
    assert r.returncode == 1
    assert "frozen spec tampered" in r.stdout


# --- one hasher call for a whole manifest (C9) ---------------------------------
# phase-gate.sh hashes every pinned file in one sha256sum/shasum call and pairs
# the digests with the manifest by order. These pin that pairing on a manifest
# of many files: the verdict and the named file must be exactly those of the
# old one-file-at-a-time loop, whichever entry changed.

def _pin_many(repo, count=12, extra=()):
    names = [f"tests/test_{i:02d}.py" for i in range(count)] + list(extra)
    for i, rel in enumerate(names):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(f"def test_{i}(): pass\n" * (i + 1))
    names.append("tests/test_x.py")
    (repo / "scripts" / ".approved" / "frozen-manifest").write_text("".join(
        hashlib.sha256((repo / rel).read_bytes()).hexdigest() + "  " + rel + "\n"
        for rel in names))
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    return names


@pytest.mark.parametrize("hasher", ["sha256sum", "shasum"])
def test_phase_gate_names_the_one_changed_file_among_many(frozen_repo, hasher):
    names = _pin_many(frozen_repo)
    stub = _stubbin(frozen_repo, [*_GATE_CMDS, hasher])
    assert _run_gate_with_path(frozen_repo, stub).returncode == 0
    for changed in (names[0], names[6], names[-1]):
        before = (frozen_repo / changed).read_bytes()
        (frozen_repo / changed).write_text("changed\n")
        r = _run_gate_with_path(frozen_repo, stub)
        assert r.returncode == 1
        assert f"frozen spec tampered — {changed} changed" in r.stdout
        (frozen_repo / changed).write_bytes(before)


def test_phase_gate_reports_the_first_changed_entry_in_manifest_order(frozen_repo):
    names = _pin_many(frozen_repo)
    (frozen_repo / names[9]).write_text("later\n")
    (frozen_repo / names[4]).unlink()
    r = _run_gate(frozen_repo)
    assert r.returncode == 1
    assert f"frozen spec tampered — {names[4]} changed" in r.stdout
    assert names[9] not in r.stdout


def test_phase_gate_pairs_odd_file_names(frozen_repo):
    names = _pin_many(frozen_repo, 4, extra=("docs/with space.md", "docs/back\\slash.md"))
    assert _run_gate(frozen_repo).returncode == 0, _run_gate(frozen_repo).stdout
    (frozen_repo / "docs/with space.md").write_text("x\n")
    r = _run_gate(frozen_repo)
    assert r.returncode == 1 and "docs/with space.md changed" in r.stdout
    assert names


def test_phase_gate_falls_back_when_the_batch_cannot_be_paired(frozen_repo):
    """A hasher answer that does not pair line for line with the files (here:
    one digest missing) must not shift the comparison; the gate hashes each
    file alone and still finds the changed one."""
    names = _pin_many(frozen_repo)
    real = shutil.which("sha256sum")
    stub = _stubbin(frozen_repo, _GATE_CMDS)
    (stub / "sha256sum").write_text(
        "#!/bin/bash\n"
        f'if [ "$#" -gt 2 ]; then "{real}" "$@" | {shutil.which("sed")} 1d; exit 0; fi\n'
        f'exec "{real}" "$@"\n')
    (stub / "sha256sum").chmod(0o755)
    assert _run_gate_with_path(frozen_repo, stub).returncode == 0
    (frozen_repo / names[5]).write_text("changed\n")
    r = _run_gate_with_path(frozen_repo, stub)
    assert r.returncode == 1 and f"{names[5]} changed" in r.stdout


# --- portable hash across the maintenance scripts (D-152 family) -------------
# phase-gate.sh is the enforcement point and regen-manifest.sh the repair
# command it points at; both run wherever a commit happens (the sync-layer
# copies went with stage F, D-218). Each carries an inline copy of the
# portable helper — selftest fixtures copy
# scripts by BYTES, so no shared lib — which makes silent divergence possible;
# these tests pin both directions: every copy keeps both branches, and the
# regen/repair path produces identical output under shasum-only PATH.

_PORTABLE_HASH_SCRIPTS = [
    "phase-gate.sh", "regen-manifest.sh",
]


def test_portable_hash_helper_present_in_every_maintenance_script():
    """A script that loses its sha256sum branch or its shasum fallback
    silently reintroduces the macOS brick. sandbox-run.sh is deliberately
    absent: Linux-by-design (podman in the VM), boundary documented inline."""
    for name in _PORTABLE_HASH_SCRIPTS:
        text = (SCRIPTS / name).read_text()
        assert "command -v sha256sum" in text, f"{name}: GNU branch missing"
        assert "shasum -a 256" in text, f"{name}: shasum fallback missing"


def test_regen_manifest_shasum_only_output_matches_gnu(tmp_path):
    """The repair command must work on stock macOS and produce byte-identical
    manifest lines ("<hash>  <path>") to the GNU path — a format drift here
    would fail phase-gate's `IFS='  '` reader with confusing mismatches."""
    repo = tmp_path
    (repo / "scripts").mkdir()
    target = repo / "control.txt"
    target.write_text("payload\n")
    expected = hashlib.sha256(target.read_bytes()).hexdigest() + "  control.txt"
    # Manifest pre-seeded with a STALE hash: regen must overwrite it.
    manifest = repo / "scripts" / ".manifest-project"
    manifest.write_text(f"{'0' * 64}  control.txt\n")
    stub = _stubbin(repo, ["bash", "rm", "mv", "wc", "tr", "shasum"])
    env = os.environ.copy()
    env["PATH"] = str(stub)
    r = subprocess.run(
        ["bash", str(SCRIPTS / "regen-manifest.sh"), str(manifest)],
        cwd=repo, capture_output=True, text=True, env=env,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert manifest.read_text().strip() == expected




# --- placeholder-completeness gate (D-160) ---------------------------------
# BLUEPRINT.md Step 7 mechanized: bootstrap.sh arms `.placeholder-gate`, and
# phase-gate `manifest` fails when the tree still carries a Step-7 hit. The
# template repo itself never runs bootstrap.sh, so its intentional skeleton
# rows are exempt by construction — the gate is dormant without the marker.


def _write_md(repo, name, text):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)


def test_placeholder_gate_dormant_without_marker(frozen_repo):
    """No marker -> no enforcement: the template repo (and any repo that
    skipped bootstrap) can carry skeleton rows without blocking commits."""
    _write_md(frozen_repo, "docs/TEMPLATE.md", "## [PLACEHOLDER] block\n")
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, r.stdout


def test_placeholder_gate_blocks_hits_when_armed(frozen_repo):
    _write_md(frozen_repo, "docs/TEMPLATE.md", "## [PLACEHOLDER] block\n")
    (frozen_repo / ".placeholder-gate").write_text("")
    r = _run_gate(frozen_repo)
    assert r.returncode == 1
    assert "placeholder tokens survived" in r.stdout
    assert "PLACEHOLDER" in r.stdout


def test_placeholder_gate_passes_clean_when_armed(frozen_repo):
    _write_md(frozen_repo, "docs/TEMPLATE.md", "## Fully filled block\n")
    (frozen_repo / ".placeholder-gate").write_text("")
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, r.stdout


def test_placeholder_gate_ignores_code_subscripts_when_armed(frozen_repo):
    """A bracket right after an identifier or '.' is code, not a placeholder:
    vortex v43's freeze was rolled back because a coder brief in ERD-DELTA.md
    annotated `list[DiscoveredModel]`. A real placeholder beside it still hits."""
    _write_md(frozen_repo, "docs/TEMPLATE.md",
              "    fresh: Callable[[], list[DiscoveredModel]]\n"
              "    x = cache[Key]; y = obj.items[Foo]\n")
    (frozen_repo / ".placeholder-gate").write_text("")
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, r.stdout
    _write_md(frozen_repo, "docs/OTHER.md", "list[Model] and a [PROJECT_NAME] slot\n")
    r = _run_gate(frozen_repo)
    assert r.returncode == 1
    assert "PROJECT_NAME" in r.stdout


def test_placeholder_gate_ignores_markdown_links_when_armed(frozen_repo):
    _write_md(frozen_repo, "docs/TEMPLATE.md", "[see docs](docs/ARCHITECTURE.md)\n")
    (frozen_repo / ".placeholder-gate").write_text("")
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, r.stdout


def test_placeholder_gate_exempts_project_trail_when_armed(frozen_repo):
    """Verbatim-record surfaces (doc-consistency.sh parity): a mature
    child's project-trail history quotes tokens like `[refreeze vN]` —
    those are records, not unfilled slots, and never exist in a fresh
    child, so exempting them costs nothing on the protected case."""
    _write_md(
        frozen_repo, "project-trail/2026-08-15-milestone.md",
        "closed by `[success v99]` at 23:14\n",
    )
    (frozen_repo / ".placeholder-gate").write_text("")
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, r.stdout


def test_placeholder_gate_exempts_correction_log_rows_when_armed(frozen_repo):
    """Date-led table rows are correction-log entries (verbatim by rule);
    the same filter must NOT exempt a real unfilled [NAME] on a
    non-date-led row like CLAUDE.md's Key Contacts table."""
    _write_md(
        frozen_repo, "CLAUDE.md",
        "| 2026-06-04 | ...; `[NAME]` survived. | grep-gate |\n"
        "| Product owner | [NAME] |\n",
    )
    (frozen_repo / ".placeholder-gate").write_text("")
    r = _run_gate(frozen_repo)
    assert r.returncode == 1
    assert "Product owner" in r.stdout


def test_placeholder_gate_exempts_session_notes_and_archives_when_armed(frozen_repo):
    """A mature child's session notes quote commit subjects
    (`[refreeze vN]`) and its .em-archive holds archived EM plans — both
    are verbatim/archive surfaces that do not exist in a fresh child."""
    _write_md(
        frozen_repo, "tasks/CURRENT.md",
        "## State at 2026-08-15\n- closed by `d7caf3b [refreeze v83]`\n",
    )
    _write_md(
        frozen_repo, ".em-archive/2026-08-15_plan/plan.json",
        '{"brief": "carry forward, class [SourceLink] verbatim"}\n',
    )
    _write_md(
        frozen_repo, ".venv-linux/lib/python3.12/site-packages/fastapi/SKILL.md",
        "async def stream_items() -> AsyncIterable[Item]:\n",
    )
    (frozen_repo / ".placeholder-gate").write_text("")
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, r.stdout


def test_placeholder_gate_exempts_date_led_row_alone_when_armed(frozen_repo):
    """Absence assertion (Rule 6): the date-led row BY ITSELF must not trip
    the gate — the mixed test above passes even if the filter is broken
    (the Product owner row guarantees rc=1), so this is the detecting
    direction. Grep prefixes hits with path:line:, so the filter must
    account for `./file:NN:` before the `|`."""
    _write_md(
        frozen_repo, "CLAUDE.md",
        "| 2026-06-04 | ...; `[NAME]` survived. | grep-gate |\n",
    )
    (frozen_repo / ".placeholder-gate").write_text("")
    r = _run_gate(frozen_repo)
    assert r.returncode == 0, r.stdout


# --- refreeze.sh REMOVED whitelist (fixes 64535e3) --------------------------
# The `case "$f" in tests/*.py)` whitelist accepted `tests/../scripts/foo.py`
# because bash case-globs match '/'. 64535e3 rejects traversal before the
# pattern check. We exercise refreeze in --diff mode: it runs the same
# staging validation (including the REMOVED check) but applies nothing —
# so we can test the freeze door without a real interactive terminal.
REFREEZE = SCRIPTS / "refreeze.sh"


def _PIN_ROW(name):
    """A two-line mapping row pinning `tests/test_delta.py::<name>` to
    src/app.py — the fixture's staged delta test file (item-1 pin gate:
    every added/modified test function needs an owning-file pin)."""
    return (
        f"* `tests/test_delta.py::{name}`\n"
        "  -> `src/app.py`\n"
    )


VALID_ERD_DELTA = (
    "# Current milestone\n\n"
    "## Changed acceptance criteria\n\n"
    "None.\n\n"
    "## Superseded acceptance criteria\n\n"
    "None.\n\n"
    "## Changed files\n\n"
    "- src/app.py\n"
    "- src/api/chat.py\n"
    "- src/api/models.py\n\n"
    "## Test-to-file mapping\n\n"
    + _PIN_ROW("test_param")
)


@pytest.fixture()
def stageable_repo(tmp_path):
    """A repo with the machinery refreeze needs to reach the REMOVED
    validation: an existing frozen spec (v1), plus a staging dir. We
    keep the staging minimal (just a REMOVED file) because we want the
    REMOVED validation to fire, not the delta plumbing beyond it."""
    (tmp_path / "scripts" / ".approved" / "incoming").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts").mkdir(exist_ok=True)
    for name in (
        "git-provenance.sh",
        "refreeze.sh", "test-verdict.py",
        "phase-gate.sh",
        "spec_artifacts.py",
        "check-spec-delta.py",
    ):
        target = tmp_path / "scripts" / name
        target.write_bytes((SCRIPTS / name).read_bytes())
        if name.endswith(".sh"):
            target.chmod(0o755)

    # A prior freeze exists (VERSION>0), so REMOVED entries can refer to
    # files that must be present in the tree.
    (tmp_path / "scripts" / ".approved" / "VERSION").write_text("1\n")
    (tmp_path / "tests" / "test_real.py").write_text("def test_ok(): pass\n")
    # frozen-manifest is regenerated by refreeze, so any content is fine
    # for the pre-apply validation phase we're exercising.
    (tmp_path / "scripts" / ".approved" / "frozen-manifest").write_text("")
    # Real children gitignore the staging dir; the unignored case has its
    # own dedicated test (staging-exclusion gate).
    (tmp_path / ".gitignore").write_text("scripts/.approved/incoming/\n")

    _init_git(tmp_path)
    return tmp_path


def _run_refreeze_diff(repo):
    return subprocess.run(
        ["bash", "scripts/refreeze.sh", "--diff", "scripts/.approved/incoming"],
        cwd=repo, capture_output=True, text=True,
    )


def test_refreeze_removed_rejects_traversal(stageable_repo):
    """The specific defeat the review found: `tests/../scripts/x.py`
    matched the `tests/*.py` case-glob (bash case-globs match '/') and
    would have `rm -f`'d the traversed path at apply. The fix rejects
    traversal *before* the pattern, with a distinct 'no traversal'
    message — a generic "not tests/*.py" reject at some later stage
    isn't the invariant we want to pin (unfixed code failed later for a
    different reason, which a looser assertion would have passed)."""
    # A "victim" file at the traversed target so the pre-fix code would
    # have passed the [ -f "$f" ] existence check and continued into the
    # apply path. Reproduces the exact vulnerability shape.
    (stageable_repo / "scripts" / "x_victim.py").write_text("victim\n")
    (stageable_repo / "scripts" / ".approved" / "incoming" / "REMOVED").write_text(
        "tests/../scripts/x_victim.py\n"
    )
    r = _run_refreeze_diff(stageable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "no traversal" in combined, combined


@pytest.mark.parametrize("bad_path", [
    "/etc/passwd",                 # absolute
    "../scripts/refreeze.sh",      # simple parent-escape
    "tests/../../etc/passwd",      # not tests/*.py at all
])
def test_refreeze_removed_rejects_non_tests_paths(stageable_repo, bad_path):
    """Base whitelist — both pre-fix and post-fix reject these. Kept as
    a regression pin so a future rewrite doesn't loosen the whitelist."""
    (stageable_repo / "scripts" / ".approved" / "incoming" / "REMOVED").write_text(
        bad_path + "\n"
    )
    r = _run_refreeze_diff(stageable_repo)
    assert r.returncode != 0
    combined = r.stdout + r.stderr
    assert "REMOVED entries must be" in combined, combined


def test_refreeze_removed_accepts_plain_tests_path(stageable_repo):
    """The tightening must not break the legitimate case."""
    (stageable_repo / "scripts" / ".approved" / "incoming" / "REMOVED").write_text(
        "tests/test_real.py\n"
    )
    r = _run_refreeze_diff(stageable_repo)
    # --diff mode may still fail late (delta plumbing needs more staging),
    # but it must NOT fail at the REMOVED whitelist.
    combined = r.stdout + r.stderr
    assert "REMOVED entries must be" not in combined, combined


# --- D-116: node-id relabel must not widen the delta -------------------------
# testchat v77 refreeze: the frozen suite was byte-identical, but collection
# flipped 60 node-ids from pytest's parametrized `name[chromium]` to static
# AST's bare `name`. The old (old - new) "removed" term counted all 60 as
# retirements, so the delta reset three already-done, green tasks. The guard
# scopes the removed term to files this delta actually staged; these pin it on
# the producer directly (the delta runs post-apply, past --diff, so a real
# producer test is the only way to exercise it hermetically).

# 60 relabeled ids, exactly the tonight shape, in a byte-identical suite.
_FLICKER_OLD = {f"tests/test_ui.py::test_case_{i}[chromium]" for i in range(60)}
_FLICKER_NEW = {f"tests/test_ui.py::test_case_{i}" for i in range(60)}


def test_relabel_in_unchanged_file_does_not_widen_delta():
    """The bug: no file staged, ids only relabeled -> zero changed_tests.
    Pre-guard this returned all 60 `[chromium]` ids."""
    out = refreeze_delta.compute_changed_tests(
        old_nodeids=_FLICKER_OLD,
        new_nodeids=_FLICKER_NEW,
        changed_files=set(),
        removed_files=set(),
    )
    assert out == [], out


def test_reverse_relabel_also_does_not_widen():
    """The flip runs both ways (AST-bare frozen, later pytest-parametrized).
    Neither direction may widen when no file was staged."""
    out = refreeze_delta.compute_changed_tests(
        old_nodeids=_FLICKER_NEW,   # bare
        new_nodeids=_FLICKER_OLD,   # parametrized
        changed_files=set(),
        removed_files=set(),
    )
    assert out == [], out


def test_genuine_removed_file_still_counts():
    """A real retirement (file in REMOVED) must still invalidate its ids —
    the guard narrows the removed term, it must not delete it."""
    out = refreeze_delta.compute_changed_tests(
        old_nodeids={"tests/test_gone.py::test_x", "tests/test_keep.py::test_a"},
        new_nodeids={"tests/test_keep.py::test_a"},
        changed_files=set(),
        removed_files={"tests/test_gone.py"},
    )
    assert out == ["tests/test_gone.py::test_x"], out


def test_edited_file_counts_only_functions_whose_bytes_changed():
    """Finding-1 (function-level delta): a staged edit that removes test_b
    and leaves test_a byte-identical carries ONLY the removed id (the removed
    term) — never unchanged test_a: its behavior did not change, so the
    milestone must not re-run it. (Pre-fix the changed-files term carried
    every id in a staged file.)"""
    old_src = (
        "def test_a():\n"
        "    assert True\n"
        "\n"
        "def test_b():\n"
        "    assert True\n"
    )
    new_src = (
        "def test_a():\n"
        "    assert True\n"
    )
    out = refreeze_delta.compute_changed_tests(
        old_nodeids={"tests/test_x.py::test_a", "tests/test_x.py::test_b"},
        new_nodeids={"tests/test_x.py::test_a"},
        changed_files={"tests/test_x.py"},
        removed_files=set(),
        old_sources={"tests/test_x.py": old_src},
        new_sources={"tests/test_x.py": new_src},
    )
    assert out == ["tests/test_x.py::test_b"], out


def test_relabel_and_real_edit_are_separated():
    """The decisive composition: one untouched file's ids relabel while another
    file is genuinely edited. Only the edited file's ids enter the delta; the
    phantom relabel is excluded."""
    out = refreeze_delta.compute_changed_tests(
        old_nodeids={
            "tests/test_ui.py::test_send[chromium]",   # untouched, relabeled
            "tests/test_edit.py::test_old",            # genuinely edited away
        },
        new_nodeids={
            "tests/test_ui.py::test_send",             # untouched, relabeled
            "tests/test_edit.py::test_new",            # genuinely edited in
        },
        changed_files={"tests/test_edit.py"},
        removed_files=set(),
    )
    assert out == ["tests/test_edit.py::test_new", "tests/test_edit.py::test_old"], out
    assert not any("test_ui.py" in n for n in out), out


# --- Finding-1: function-level changed tests ---------------------------------
# testchat v99: the file-granular delta listed all 12 storage tests; the
# genuinely new AC-161 oracle (test_quarantine_rename_failure_is_unavailable)
# rode no test_mapping pin, the milestone slice dropped it, its task's tests
# list came out empty, and the default verdict could pass without running it.
# The producer now records changed tests at FUNCTION level (byte-diff per
# test-function span, comment noise filtered) with a conservative file-level
# fallback for infra changes. These pin the granularity seam directly.

def _src_a_v1():
    return (
        "import pytest\n"
        "\n"
        "def test_first():\n"
        "    assert True\n"
        "\n"
        "def test_second():\n"
        "    assert True\n"
        "\n"
        "def test_third():\n"
        "    assert True\n"
    )


def test_only_the_edited_function_is_changed():
    old_src = _src_a_v1()
    new_src = old_src.replace("    assert True\n", "    assert False\n", 1)
    fams, infra = refreeze_delta.function_changes(
        "tests/test_a.py", old_src, new_src)
    assert fams == {"tests/test_a.py::test_first"}
    assert infra is False


def test_new_function_rides():
    old_src = _src_a_v1()
    new_src = old_src + "\ndef test_added():\n    assert True\n"
    fams, infra = refreeze_delta.function_changes(
        "tests/test_a.py", old_src, new_src)
    assert "tests/test_a.py::test_added" in fams
    assert infra is False


def test_comment_only_change_is_noise():
    """The v87/D-116 class: a comment edit — at module level OR inside a
    function — cannot change test meaning and must not widen the delta."""
    old_src = _src_a_v1()
    new_src = old_src + "# a new comment line\n"
    fams, infra = refreeze_delta.function_changes(
        "tests/test_a.py", old_src, new_src)
    assert fams == set()
    assert infra is False
    ids = {"tests/test_a.py::test_first", "tests/test_a.py::test_second",
           "tests/test_a.py::test_third"}
    out = refreeze_delta.compute_changed_tests(
        old_nodeids=ids, new_nodeids=ids,
        changed_files={"tests/test_a.py"}, removed_files=set(),
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
    )
    assert out == [], out


def test_module_level_fixture_change_falls_back_to_file():
    """A content-bearing change OUTSIDE every test function (fixture, helper,
    import, module constant) can alter test meaning without any test body
    changing — conservative file-level fallback: every id in the file rides.
    An over-run is safe; an under-run could green a milestone without running
    the affected test."""
    old_src = (
        "import pytest\n"
        "\n"
        "@pytest.fixture\n"
        "def f():\n"
        "    return 1\n"
        "\n"
        + _src_a_v1()
    )
    new_src = old_src.replace("    return 1\n", "    return 2\n", 1)
    fams, infra = refreeze_delta.function_changes(
        "tests/test_a.py", old_src, new_src)
    assert fams == set()
    assert infra is True
    ids = {"tests/test_a.py::test_first", "tests/test_a.py::test_second",
           "tests/test_a.py::test_third"}
    out = refreeze_delta.compute_changed_tests(
        old_nodeids=ids, new_nodeids=ids,
        changed_files={"tests/test_a.py"}, removed_files=set(),
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
    )
    assert out == sorted(ids), out


def test_module_docstring_only_change_is_noise():
    """v103: a module-docstring edit is meaning-neutral like a comment and must
    NOT trip the file-level fallback (it re-ran five model-lifecycle tests for
    one changed body). Distinct from the fixture case above, which still falls
    back — see test_module_level_fixture_change_falls_back_to_file."""
    old_src = '"""Model-lifecycle tests."""\n' + _src_a_v1()
    new_src = old_src.replace(
        '"""Model-lifecycle tests."""\n',
        '"""Model-lifecycle tests. Rewritten docstring, no body change."""\n', 1)
    fams, infra = refreeze_delta.function_changes(
        "tests/test_a.py", old_src, new_src)
    assert fams == set()
    assert infra is False
    ids = {"tests/test_a.py::test_first", "tests/test_a.py::test_second",
           "tests/test_a.py::test_third"}
    out = refreeze_delta.compute_changed_tests(
        old_nodeids=ids, new_nodeids=ids,
        changed_files={"tests/test_a.py"}, removed_files=set(),
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
    )
    assert out == [], out


def test_module_docstring_change_does_not_mask_a_real_body_change():
    """Stripping the module docstring must not swallow a concurrent real edit:
    a docstring rewrite PLUS one changed test body scopes exactly that test."""
    old_src = '"""Model-lifecycle tests."""\n' + _src_a_v1()
    new_src = old_src.replace(
        '"""Model-lifecycle tests."""\n', '"""Rewritten."""\n', 1).replace(
        "def test_second():\n    assert True\n",
        "def test_second():\n    assert False\n", 1)
    fams, infra = refreeze_delta.function_changes(
        "tests/test_a.py", old_src, new_src)
    assert fams == {"tests/test_a.py::test_second"}
    assert infra is False


def test_decorator_change_counts_as_function_change():
    """Parametrization decorators belong to the function's span: changing the
    parameter list changes the test's meaning and must ride."""
    old_src = _src_a_v1()
    new_src = old_src.replace(
        "def test_first():\n",
        "@pytest.mark.parametrize('x', [1])\ndef test_first():\n", 1)
    fams, infra = refreeze_delta.function_changes(
        "tests/test_a.py", old_src, new_src)
    assert fams == {"tests/test_a.py::test_first"}
    assert infra is False


# --- Item 1: freeze-time owning-file pin gate --------------------------------
# testchat v99: the genuinely new AC-161 oracle rode no test_mapping pin, the
# file-granular milestone slice emptied its task, and the default verdict
# could pass without running it. The gate REQUIRES every new/modified test
# function to carry an owning-file pin at freeze time (contracts.test_mapping
# or the ERD-DELTA '## Test-to-file mapping' section); infra fallbacks and
# carried tests stay grandfathered. These pin the gate on its producer.

_ERD_MAPPING = (
    "## Test-to-file mapping\n"
    "\n"
    "Now-approved node IDs pin exactly:\n"
    "\n"
    "* `tests/test_a.py::test_second`\n"
    "  -> `src/api/a.py` (AC-1; after storage).\n"
    "* `tests/test_a.py::test_third[chromium]`\n"
    "  -> `src/static/a.js`\n"
    "* `tests/test_a.py::test_unpinned_row`\n"
    "  -> (no owner named)\n"
)


def test_erd_pins_parse_two_line_rows():
    pins = refreeze_delta._erd_pins(_ERD_MAPPING)
    assert pins == {
        "tests/test_a.py::test_second": "src/api/a.py",
        "tests/test_a.py::test_third[chromium]": "src/static/a.js",
    }


def test_erd_pins_parse_one_line_rows_without_borrowing_the_next_owner():
    """A one-line row pins its own file. Before the fix the parser looked only
    at the NEXT line, so each one-line row took the following row's owner and
    the last row got none (masterlist, 2026-12-05). Mixed shapes and an
    ownerless one-line row followed by a pinned row must not bleed either."""
    erd = (
        "## Test-to-file mapping\n"
        "\n"
        "* `tests/test_a.py::test_one` -> `src/a.py`\n"
        "* `tests/test_a.py::test_two` -> `src/b.py` (AC-2)\n"
        "* `tests/test_a.py::test_three`\n"
        "  -> `src/c.py`\n"
        "* `tests/test_a.py::test_four` -> (no owner named)\n"
        "* `tests/test_a.py::test_five` -> `src/e.py`\n"
    )
    assert refreeze_delta._erd_pins(erd) == {
        "tests/test_a.py::test_one": "src/a.py",
        "tests/test_a.py::test_two": "src/b.py",
        "tests/test_a.py::test_three": "src/c.py",
        "tests/test_a.py::test_five": "src/e.py",
    }


def test_erd_pins_agree_with_the_planner_parser():
    """Freeze-time pins and plan-time pins come from the same section; the
    two parsers must resolve every row shape to the same owner."""
    erd = (
        "## Test-to-file mapping\n\n"
        "* `tests/t.py::test_x` -> `src/x.py`\n"
        "* `tests/t.py::test_y`\n  -> `src/y.py`\n"
        "* `tests/t.py::test_z` -> `src/z.py`\n"
    )
    planner = _vp_module()._parse_mapping_pins(erd)
    assert refreeze_delta._erd_pins(erd) == planner


def test_new_function_without_pin_fails_gate():
    old_src = _src_a_v1()
    new_src = old_src + "\ndef test_added():\n    assert True\n"
    bad = refreeze_delta.pin_gate_violations(
        changed_files=["tests/test_a.py"],
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
        test_mapping={},
        erd_delta="",
    )
    assert bad == ["tests/test_a.py::test_added"], bad


def test_modified_function_without_pin_fails_gate():
    old_src = _src_a_v1()
    new_src = old_src.replace("    assert True\n", "    assert False\n", 1)
    bad = refreeze_delta.pin_gate_violations(
        changed_files=["tests/test_a.py"],
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
        test_mapping={},
        erd_delta="",
    )
    assert bad == ["tests/test_a.py::test_first"], bad


def test_new_function_pinned_in_test_mapping_passes():
    old_src = _src_a_v1()
    new_src = old_src + "\ndef test_added():\n    assert True\n"
    bad = refreeze_delta.pin_gate_violations(
        changed_files=["tests/test_a.py"],
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
        test_mapping={"tests/test_a.py::test_added": "src/services/a.py"},
        erd_delta="",
    )
    assert bad == [], bad


def test_new_function_pinned_in_erd_mapping_passes():
    """The exact v99 hole closed: a NEW test pinned ONLY in the delta's
    '## Test-to-file mapping' section (never in test_mapping) must satisfy
    the gate — that is the placement the milestone slice drops otherwise."""
    old_src = _src_a_v1()
    new_src = old_src + "\ndef test_added():\n    assert True\n"
    erd = _ERD_MAPPING + (
        "* `tests/test_a.py::test_added`\n"
        "  -> `src/services/a.py` (AC-161; NEW this delta).\n"
    )
    bad = refreeze_delta.pin_gate_violations(
        changed_files=["tests/test_a.py"],
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
        test_mapping={},
        erd_delta=erd,
    )
    assert bad == [], bad


def test_parametrized_pin_satisfies_bare_family():
    """Pins match at family granularity: the family the diff produces is
    bare (`test_third`), the pin may be parametrized (`test_third[chromium]`)
    — and the reverse direction too."""
    old_src = _src_a_v1()
    new_src = old_src.replace(
        "def test_third():\n",
        "@pytest.mark.parametrize('x', [1])\ndef test_third():\n", 1)
    bad = refreeze_delta.pin_gate_violations(
        changed_files=["tests/test_a.py"],
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
        test_mapping={},
        erd_delta=_ERD_MAPPING,
    )
    assert bad == [], bad


def test_brand_new_file_gates_every_function():
    """A brand-new test file has no old source: every test function in it is
    newly added, so every one must be pinned — a new file of 3 tests with 2
    pins must fail naming the unpinned third."""
    new_src = _src_a_v1()
    bad = refreeze_delta.pin_gate_violations(
        changed_files=["tests/test_a.py"],
        old_sources={},
        new_sources={"tests/test_a.py": new_src},
        test_mapping={
            "tests/test_a.py::test_first": "src/services/a.py",
            "tests/test_a.py::test_second": "src/api/a.py",
        },
        erd_delta="",
    )
    assert bad == ["tests/test_a.py::test_third"], bad


def test_infra_change_is_grandfathered():
    """A content-bearing change outside every test function (fixture, helper)
    falls back to file-level scope — the tests themselves did not change, so
    the pin gate must NOT demand pins for them (S6/D-128 lesson: a hard halt
    on untouched content freezes the pipeline)."""
    old_src = (
        "@pytest.fixture\n"
        "def f():\n"
        "    return 1\n"
        "\n"
        + _src_a_v1()
    )
    new_src = old_src.replace("    return 1\n", "    return 2\n", 1)
    bad = refreeze_delta.pin_gate_violations(
        changed_files=["tests/test_a.py"],
        old_sources={"tests/test_a.py": old_src},
        new_sources={"tests/test_a.py": new_src},
        test_mapping={},
        erd_delta="",
    )
    assert bad == [], bad


def test_removed_file_gates_nothing():
    """A file that only disappears this delta has no living tests to pin."""
    bad = refreeze_delta.pin_gate_violations(
        changed_files=["tests/test_gone.py"],
        old_sources={"tests/test_gone.py": _src_a_v1()},
        new_sources={},
        test_mapping={},
        erd_delta="",
    )
    assert bad == [], bad


def test_pin_gate_cli_exits_1_with_unpinned_listing(tmp_path):
    """The CLI contract refreeze.sh calls: exit 1 on unpinned families with
    the family names on stderr; the listing must include the file path."""
    old = tmp_path / "tests"
    old.mkdir()
    (old / "test_a.py").write_text(_src_a_v1())
    new = tmp_path / "in"
    (new / "tests").mkdir(parents=True)
    (new / "tests" / "test_a.py").write_text(
        _src_a_v1() + "\ndef test_added():\n    assert True\n")
    proc = subprocess.run(
        [sys.executable, str(REFREEZE_DELTA), "pin-gate",
         "--old-root", str(tmp_path), "--new-root", str(new),
         "--test-mapping", str(new / "contracts.json"),
         "--erd-delta", str(new / "ERD-DELTA.md"),
         "tests/test_a.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "test_added" in proc.stderr, proc.stderr
    assert "test_a.py" in proc.stderr, proc.stderr
    assert "PIN GATE FAIL" in proc.stderr, proc.stderr


def test_pin_gate_cli_exits_0_when_pinned(tmp_path):
    old = tmp_path / "tests"
    old.mkdir()
    (old / "test_a.py").write_text(_src_a_v1())
    new = tmp_path / "in"
    (new / "tests").mkdir(parents=True)
    (new / "tests" / "test_a.py").write_text(
        _src_a_v1() + "\ndef test_added():\n    assert True\n")
    (new / "contracts.json").write_text(json.dumps({
        "test_mapping": {"tests/test_a.py::test_added": "src/services/a.py"},
    }))
    proc = subprocess.run(
        [sys.executable, str(REFREEZE_DELTA), "pin-gate",
         "--old-root", str(tmp_path), "--new-root", str(new),
         "--test-mapping", str(new / "contracts.json"),
         "tests/test_a.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_pin_gate_cli_without_files_derives_them_from_staging(tmp_path):
    """vortex v47: a hand-run `pin-gate` that omitted the file list exited 0
    having examined nothing, while the freeze later rejected the same delta.
    With no files named, the gate derives the changed test files from the
    staging dir exactly as refreeze.sh does (new or differing under tests/)."""
    old = tmp_path / "tests"
    old.mkdir()
    (old / "test_a.py").write_text(_src_a_v1())
    (old / "test_same.py").write_text(_src_a_v1())
    new = tmp_path / "in"
    (new / "tests").mkdir(parents=True)
    (new / "tests" / "test_a.py").write_text(
        _src_a_v1() + "\ndef test_added():\n    assert True\n")
    (new / "tests" / "test_same.py").write_text(_src_a_v1())
    proc = subprocess.run(
        [sys.executable, str(REFREEZE_DELTA), "pin-gate",
         "--old-root", str(tmp_path), "--new-root", str(new)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "test_added" in proc.stderr, proc.stderr
    assert "1 changed test file(s)" in proc.stderr, proc.stderr


def test_pin_gate_cli_reports_how_much_it_checked(tmp_path):
    """A pass that examined nothing must be visible as such: the gate always
    prints how many changed test functions and files it checked."""
    new = tmp_path / "in"
    new.mkdir()
    proc = subprocess.run(
        [sys.executable, str(REFREEZE_DELTA), "pin-gate",
         "--old-root", str(tmp_path), "--new-root", str(new)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "0 changed test function(s)" in proc.stderr, proc.stderr
    assert "0 changed test file(s)" in proc.stderr, proc.stderr


# --- validate-plan.py --spec-preflight (D-78) --------------------------------
# testchat M28 v51: a spec froze GET /api/v1/models/catalog with no
# implementing file in contracts.files; the plan gate's exact bijection made
# it unimplementable by ANY EM, discovered ~75 minutes downstream. The
# preflight proves that from the spec alone, pre-approval. These tests pin
# the v51 reproduction and each fail-open boundary.

V51_SRC = (
    "router = APIRouter(prefix='/api/v1')\n"
    "\n"
    "@router.get('/models')\n"
    "def list_models():\n"
    "    return []\n"
)


def preflight_repo(tmp_path, src=V51_SRC):
    (tmp_path / "src" / "api").mkdir(parents=True)
    if src is not None:
        (tmp_path / "src" / "api" / "models.py").write_text(src)
    return tmp_path


def run_preflight(repo, old, new):
    old_p = repo / "old-contracts.json"
    if old is not None:
        old_p.write_text(json.dumps(old))
    new_p = repo / "new-contracts.json"
    new_p.write_text(json.dumps(new))
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--spec-preflight",
         str(old_p), str(new_p)],
        cwd=repo, capture_output=True, text=True,
    )


V51_OLD = {
    "erd_version": 1,
    "files": ["src/api/chat.py"],
    "entry_points": [],
    "routes": [{"id": "route:GET /api/v1/models",
                "method": "GET", "path": "/api/v1/models"}],
}


def v51_new(files):
    return {
        "erd_version": 2,
        "files": files,
        "entry_points": [],
        "routes": V51_OLD["routes"] + [
            {"id": "route:GET /api/v1/models/catalog",
             "method": "GET", "path": "/api/v1/models/catalog",
             "file": "src/api/models.py"}],
    }


def v51_incoming_partial(files):
    """D-136 staged-merge shape of v51_new: stage ONLY the new catalog route
    (the carried GET /api/v1/models entry rides from standing, and re-staging
    it byte-identical would trip the merge's touched-unchanged guard). The
    merged result equals v51_new, so the D-78 preflight still fires on the
    catalog route whose implementing file is outside the inventory."""
    return {
        "erd_version": 2,
        "files": files,
        "no_edit_files": files,
        "entry_points": [],
        "routes": [
            {"id": "route:GET /api/v1/models/catalog",
             "method": "GET", "path": "/api/v1/models/catalog",
             "file": "src/api/models.py"}],
    }


def test_preflight_v51_sibling_file_outside_inventory_fails(tmp_path):
    """The exact v51 shape: new route, registered nowhere, whose path-sibling
    (GET /api/v1/models) is registered in a file absent from contracts.files.
    The failure must name that file — it IS the fix."""
    repo = preflight_repo(tmp_path)
    r = run_preflight(repo, V51_OLD, v51_new(["src/api/chat.py"]))
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "v51/M28 class" in r.stderr, r.stderr
    assert "src/api/models.py" in r.stderr, r.stderr


def test_preflight_v51_fix_file_in_inventory_passes(tmp_path):
    """The v53 recut shape: same delta plus the implementing file."""
    repo = preflight_repo(tmp_path)
    r = run_preflight(
        repo, V51_OLD, v51_new(["src/api/chat.py", "src/api/models.py"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


@pytest.mark.parametrize("field,value", [
    ("no_edit_files", ["src/manager.py"]),
    ("smoke_checks", {"src/manager.py": "true"}),
])
def test_preflight_rejects_carried_metadata_outside_new_inventory(
        tmp_path, field, value):
    """Vortex v27: D-136 carried unchanged scalar metadata from the prior
    milestone after `files` narrowed. Freeze passed, then the plan gate rejected
    the same membership mismatch one cycle later. The merged freeze artifact
    must face that invariant before any plan call."""
    repo = preflight_repo(tmp_path)
    old = v51_new(["src/api/chat.py", "src/manager.py"])
    old[field] = value
    new = v51_new(["src/api/chat.py"])
    new[field] = value  # byte-identical carry; only the inventory changed
    r = run_preflight(repo, old, new)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "D-179" in r.stderr, r.stderr
    assert "src/manager.py" in r.stderr, r.stderr
    if field == "no_edit_files":
        assert "not in the ERD inventory" in r.stderr, r.stderr
    else:
        assert "not in contracts.files" in r.stderr, r.stderr


def test_preflight_allows_carried_metadata_inside_new_inventory(tmp_path):
    """The new check rejects stale membership, not carried metadata itself."""
    repo = preflight_repo(tmp_path)
    old = v51_new(["src/api/chat.py"])
    old["no_edit_files"] = ["src/api/chat.py"]
    old["smoke_checks"] = {"src/api/chat.py": "true"}
    new = json.loads(json.dumps(old))
    new["erd_version"] = 3
    r = run_preflight(repo, old, new)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_sibling_file_no_edit_declared_fails(tmp_path):
    """In the inventory but no_edit (D-65) is NOT implementable — the
    orchestrator never invokes the coder for no-edit files."""
    repo = preflight_repo(tmp_path)
    new = v51_new(["src/api/chat.py", "src/api/models.py"])
    new["no_edit_files"] = ["src/api/models.py"]
    r = run_preflight(repo, V51_OLD, new)
    assert r.returncode != 0, (r.stdout, r.stderr)


def test_preflight_route_already_registered_passes(tmp_path):
    """A route the source already serves is satisfiable regardless of the
    inventory — carried-forward surface, not delta work."""
    repo = preflight_repo(tmp_path, src=V51_SRC.replace(
        "@router.get('/models')", "@router.get('/models/catalog')"))
    r = run_preflight(repo, V51_OLD, v51_new(["src/api/chat.py"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_new_route_family_fails_open_with_editable_py(tmp_path):
    """A brand-new path family names no natural implementing file — no
    signal, so an editable .py in the inventory is accepted."""
    repo = preflight_repo(tmp_path)
    new = v51_new(["src/api/chat.py"])
    new["routes"] = [{"id": "route:GET /webhooks/incoming",
                      "method": "GET", "path": "/webhooks/incoming"}]
    r = run_preflight(repo, V51_OLD, new)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_new_route_no_editable_py_fails(tmp_path):
    """...but an inventory that could not register ANY route fails closed."""
    repo = preflight_repo(tmp_path)
    new = v51_new(["src/static/index.html"])
    new["routes"] = [{"id": "route:GET /webhooks/incoming",
                      "method": "GET", "path": "/webhooks/incoming"}]
    r = run_preflight(repo, V51_OLD, new)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "no editable .py" in r.stderr, r.stderr


def test_preflight_new_entry_point_module_uncreatable_fails(tmp_path):
    """A new entry_point whose module file is neither on disk nor in the
    inventory: no task may create it."""
    repo = preflight_repo(tmp_path)
    new = v51_new(["src/api/chat.py"])
    new["routes"] = V51_OLD["routes"]  # isolate the entry-point check
    new["entry_points"] = ["src.services.catalog"]
    r = run_preflight(repo, V51_OLD, new)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "src/services/catalog.py" in r.stderr, r.stderr


def test_preflight_new_symbol_on_uninventoried_module_fails(tmp_path):
    """The one-artifact-smaller v51: a new :symbol on an on-disk module that
    no task may edit."""
    repo = preflight_repo(tmp_path)
    new = v51_new(["src/api/chat.py"])
    new["routes"] = V51_OLD["routes"]  # isolate the entry-point check
    new["entry_points"] = ["src.api.models:list_model_catalog"]
    r = run_preflight(repo, V51_OLD, new)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "list_model_catalog" in r.stderr, r.stderr


def test_preflight_existing_symbol_outside_inventory_passes(tmp_path):
    """Locking an ALREADY-EXISTING symbol is pure surface declaration —
    no implementation work needed, inventory irrelevant."""
    repo = preflight_repo(tmp_path)
    new = v51_new(["src/api/chat.py"])
    new["routes"] = V51_OLD["routes"]  # isolate the entry-point check
    new["entry_points"] = ["src.api.models:list_models"]
    r = run_preflight(repo, V51_OLD, new)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_audit_form_old_empty_catches_v51(tmp_path):
    """The D-79 form: old={} (whole frozen spec audited against the tree).
    Sibling evidence must come from the NEW contracts' locatable routes,
    or the mid-run audit would fail open and miss v51."""
    repo = preflight_repo(tmp_path)
    r = run_preflight(repo, {}, v51_new(["src/api/chat.py"]))
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "v51/M28 class" in r.stderr, r.stderr


def test_preflight_initial_freeze_fails_open(tmp_path):
    """v1: no prior contracts, no source tree. Routes with an editable .py
    in the inventory must pass — everything is buildable from nothing."""
    (tmp_path / "src").mkdir()
    new = v51_new(["src/main.py"])
    new["erd_version"] = 1
    r = run_preflight(tmp_path, None, new)
    assert r.returncode == 0, (r.stdout, r.stderr)


# --- ensure_plan: D-79 spec-defect rung (bash, via drive-plan.sh) ------------
# M28: two different EM models failed identically at the plan gate because
# the spec was unimplementable — the ladder only knew how to escalate the
# ACTOR. The rung audits the puzzle after the plan budget is exhausted:
# audit fails -> exit 2 + TPM bundle, no more EM calls; audit passes ->
# the pre-existing actor-path halt (exit 1), unchanged.

DRIVE_PLAN = SCRIPTS / "selftest" / "drive-plan.sh"


def plan_workdir(tmp_path, contracts, replies, src=None):
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps(contracts))
    (approved / "test-nodeids").write_text("\n".join(NODEIDS) + "\n")
    (approved / "VERSION").write_text(str(contracts["erd_version"]) + "\n")
    (tmp_path / "replies").mkdir()
    for i, reply in enumerate(replies, 1):
        (tmp_path / "replies" / str(i)).write_text(reply)
    if src is not None:
        (tmp_path / "src" / "api").mkdir(parents=True)
        (tmp_path / "src" / "api" / "models.py").write_text(src)
    return tmp_path


def run_drive_plan(workdir):
    return subprocess.run(
        ["bash", str(DRIVE_PLAN), str(workdir)],
        capture_output=True, text=True,
    )


def test_plan_spec_defect_routes_to_tpm_bundle(tmp_path):
    """Unsatisfiable spec + exhausted plan budget -> SPEC DEFECT: exit 2,
    a spec-defect bundle in the batch, and exactly MAX_PLAN_REVISIONS EM
    calls consumed — the rung must not invite more attempts."""
    contracts = dict(v51_new(["src/api/chat.py"]), erd_version=1)
    work = plan_workdir(tmp_path, contracts, ["{}", "{}"], src=V51_SRC)
    r = run_drive_plan(work)
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "SPEC DEFECT (D-79)" in r.stdout, r.stdout
    batch = work / ".pipeline-state" / "escalations" / "BATCH.md"
    assert batch.is_file(), r.stdout
    content = batch.read_text()
    assert "spec-defect — SPEC-DEFECT" in content, content
    assert "v51/M28 class" in content, content        # audit output embedded
    assert "no EM consult" in content, content        # honest diagnosis section
    assert (work / ".calls").read_text().strip() == "2", r.stdout


def test_plan_exhaustion_satisfiable_spec_halts_actor_path(tmp_path):
    """Same exhaustion, but the spec is fine (route already registered in
    source) -> the pre-existing halt: exit 1, no bundle, and the message
    says the audit cleared the spec."""
    contracts = dict(v51_new(["src/api/chat.py"]), erd_version=1)
    registered = V51_SRC.replace(
        "@router.get('/models')",
        "@router.get('/models')\ndef _list():\n    return []\n\n"
        "@router.get('/models/catalog')")
    work = plan_workdir(tmp_path, contracts, ["{}", "{}"], src=registered)
    r = run_drive_plan(work)
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "plan invalid after 2 EM revisions" in r.stderr, r.stderr
    assert "found no unsatisfiable contract" in r.stderr, r.stderr
    assert not (work / ".pipeline-state" / "escalations" / "BATCH.md").exists()


def test_plan_valid_first_emit_needs_no_rung(tmp_path):
    """Harness sanity: a valid first plan exits 0 after one EM call and the
    rung never runs."""
    work = plan_workdir(tmp_path, dict(CONTRACTS, erd_version=1),
                        [json.dumps(good_plan())])
    r = run_drive_plan(work)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    assert "CALLS=1 PLAN=ok" in r.stdout, r.stdout
    assert "SPEC DEFECT" not in r.stdout, r.stdout


def test_plan_full_emit_scopes_nodeids_to_active_delta(tmp_path):
    """D-124: the full-emission EM call ships the delta-scoped node-id set
    (union of changed_tests across the active range, the D-119 map-nodeids
    scope), not the accumulated suite; with no active delta it falls back to
    the whole test-nodeids file. Here the suite holds 4 node-ids and the
    delta names 2: the prompt must carry exactly those 2, the plan maps
    them, and validation passes."""
    plan = good_plan()
    plan["erd_version"] = 2
    work = plan_workdir(tmp_path, dict(CONTRACTS, erd_version=2),
                        [json.dumps(plan)])
    (work / "scripts" / ".approved" / "test-nodeids").write_text(
        "tests/test_a.py::test_one\n"
        "tests/test_b.py::test_two\n"
        "tests/test_a.py::test_extra1\n"
        "tests/test_b.py::test_extra2\n")
    (work / "scripts" / ".approved" / "DELTA-v2.json").write_text(json.dumps({
        "changed_tests": ["tests/test_a.py::test_one",
                          "tests/test_b.py::test_two"],
        "changed_files": ["src/a.py", "src/b.py"],
        "changed_contract_ids": ["src.a", "src.b:handler", "route-items"],
    }))
    r = run_drive_plan(work)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    assert "CALLS=1 PLAN=ok" in r.stdout, r.stdout
    prompt = (work / "prompts" / "1").read_text()
    header, section = prompt.split("### test-nodeids", 1)[1].split("```", 1)
    assert "nodeids-scope.txt" in header, prompt
    assert "tests/test_a.py::test_one" in section, prompt
    assert "tests/test_b.py::test_two" in section, prompt
    assert "test_extra1" not in section and "test_extra2" not in section, prompt
    # Contract ids are scoped by owner-file too: the route ids have no owner
    # file and no frontend, so the flat dump must not ship them (the raw
    # contracts.json context block may still name them — that file is whole).
    flat = prompt.split("copy verbatim): ", 1)[1].split(" ERD-DELTA", 1)[0]
    assert "route-items" not in flat, prompt
    assert "src.b:handler" in flat, prompt
    # The scope file itself must exist (the build block ran), while the
    # no-delta fallback stays covered by test_plan_valid_first_emit_needs_no_rung.
    assert (work / ".pipeline-state" / "nodeids-scope.txt").is_file(), (
        r.stdout)


def test_nodeids_scope_union_includes_pinned_mapping_entries(tmp_path):
    """D-124 completeness half: the EM's delta-scoped node-id union must be
    a superset of every node-id contracts.test_mapping pins to a file ANY
    active delta staged, even when refreeze_delta's changed_tests omits it
    (a relabel/drop regression in the D-116 computation). The gate reads
    full truth and would reject an un-mapped pinned id — but an EM that
    never sees the id cannot map it correctly, so the shipped scope must
    repair the union from the frozen mapping, not just echo changed_tests.
    Here test_b.py::test_two is mapped to src/b.py (in changed_files) yet
    absent from that delta's changed_tests."""
    plan = good_plan()
    plan["erd_version"] = 2
    contracts = dict(CONTRACTS, erd_version=2)
    contracts["test_mapping"] = {
        "tests/test_b.py::test_two": "src/b.py",
        "tests/test_a.py::test_one": "src/a.py",
    }
    work = plan_workdir(tmp_path, contracts, [json.dumps(plan)])
    (work / "scripts" / ".approved" / "test-nodeids").write_text(
        "tests/test_a.py::test_one\n"
        "tests/test_b.py::test_two\n")
    (work / "scripts" / ".approved" / "DELTA-v2.json").write_text(json.dumps({
        "changed_tests": ["tests/test_a.py::test_one"],
        "changed_files": ["src/a.py", "src/b.py"],
        "changed_contract_ids": ["src.a", "src.b:handler", "route-items"],
    }))
    r = run_drive_plan(work)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    prompt = (work / "prompts" / "1").read_text()
    header, section = prompt.split("### test-nodeids", 1)[1].split("```", 1)
    assert "nodeids-scope.txt" in header, prompt
    assert "tests/test_b.py::test_two" in section, prompt


# --- Phase 3: verbatim contract-id rule (bash prompt text, static guard) ------
# 5 of 32 archived plan-gate rejections were invented contract ids — dotted
# path guesses like "src.api.models" for "src/api/models.py", all in subtree
# re-plans. The never-invent rule existed in prose but was inoperative; the
# shell now prints the flat verbatim id list (contract_ids) next to the rule
# at every plan-emission site. These guards keep all four sites and the
# drive-plan.sh mirror intact — a dropped site is a silent regression, and
# the same set -u trap that caught EM_TASK_KEYS would fire if the mirror
# went missing (the drive-plan tests above exercise the rule at runtime).

ORCHESTRATE = SCRIPTS / "orchestrate.sh"
DRIVE_PLAN_SH = SCRIPTS / "selftest" / "drive-plan.sh"


def test_orchestrate_em_context_fallbacks_are_loud(tmp_path):
    """D-116/120: a generator failure at an EM context site must fall back
    to the full artifact LOUDLY — a silent fallback would let a broken trim
    masquerade as the trim working (the untriggered-safeguard trap). Pinned
    as text because the block lives in orchestrate's main flow, outside the
    drive-extracted functions: the success echo, the WARNING line, the
    fallback assignment, and the input guard must all survive together."""
    src = (SCRIPTS / "orchestrate.sh").read_text()
    assert "generated summary (${wc -l < \"$STANDING_SUMMARY\" | tr -d ' '} lines" not in src
    # success echo for standing summary
    assert ("echo \"  standing context: generated summary" in src), src
    assert ("STANDING_SUMMARY=\"$APPROVED/ERD.md\"" in src), src
    assert ("WARNING: standing summary generation failed — EM context "
            "falls back to the full standing ERD" in src), src
    # success echo for contracts slice
    assert ("echo \"  contracts context: generated active-milestone slice" in src), src
    assert ("CONTRACTS_DELTA=\"$APPROVED/contracts.json\"" in src), src
    assert ("WARNING: contracts slice generation failed — EM context falls "
            "back to the full contracts.json" in src), src
    # both guards: generation only attempted when the input exists, and the
    # else branch (fallback) always emits the WARNING + full-file assignment
    assert src.count("WARNING: standing summary generation failed") == 1
    assert src.count("WARNING: contracts slice generation failed") == 1
    gens = src[src.index("STANDING_SUMMARY=\"$STATE_DIR/standing-summary.md\""):
               src.index("CONTRACTS_DELTA=\"$STATE_DIR/contracts-delta.json\"")]
    assert 'if [ -f "$APPROVED/ERD.md" ]' in gens
    assert "else" in gens
    assert 'python3 "$PLANE_DIR/scripts/standing-summary.py"' in gens


def test_contract_id_rule_present_at_all_plan_sites():
    orch = ORCHESTRATE.read_text()
    assert "EM_CONTRACT_ID_RULE=" in orch, "rule var missing"
    assert "contract_ids() {" in orch, "id-list helper missing"
    assert orch.count("$EM_CONTRACT_ID_RULE") == 4, (
        "rule must appear at all 4 plan-emission sites"
    )
    assert orch.count("$(contract_ids)") == 4, (
        "verbatim id list must be injected at all 4 plan-emission sites"
    )
    assert "never convert a file path to dotted form" in orch
    assert 'os.environ.get("SWBP_CONTRACT_FILES")' in orch, (
        "contract ids must use the exact active inventory, not standing files"
    )
    assert '"${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}"' in orch, (
        "contract ids must recognize every active freeze's instruction packet"
    )


def test_contracts_delta_wired_at_plan_sites():
    """The milestone slice (D-120) must reach all four plan-emission sites
    and only them: the DRIFT/SPEC-DEFECT consult keeps the full file (D-116,
    it judges the whole decomposition)."""
    orch = ORCHESTRATE.read_text()
    assert orch.count(
        "contracts:${CONTRACTS_DELTA:-$APPROVED/contracts.json}") == 4, (
        "milestone slice must ship at all 4 plan-emission sites"
    )
    assert orch.count('"contracts:$APPROVED/contracts.json"') == 1, (
        "exactly one site keeps the full file — the DRIFT/SPEC-DEFECT consult"
    )
    assert orch.count("scripts/contracts-delta.py") == 1, (
        "pre-flight generation block missing"
    )
    assert "contracts slice generation failed" in orch, (
        "fallback WARNING missing — failure must never silently drop context"
    )


def test_contract_id_rule_mirrored_in_drive_plan():
    dp = DRIVE_PLAN_SH.read_text()
    assert "EM_CONTRACT_ID_RULE=" in dp, "drive-plan mirror missing"
    assert 'eval "$(extract contract_ids)"' in dp, (
        "contract_ids helper must be extracted in drive-plan"
    )


def test_repair_contracts_wired_before_gate():
    orch = ORCHESTRATE.read_text()
    closure = ('[ -f tasks/plan.json ] && python3 "$PLANE_DIR/scripts/validate-plan.py" '
               "--repair-closures tasks/plan.json || true")
    contracts = ('[ -f tasks/plan.json ] && python3 "$PLANE_DIR/scripts/validate-plan.py" '
                 "--repair-contracts tasks/plan.json || true")
    assert contracts in orch, "repair-contracts pre-gate call site missing"
    assert orch.count("--repair-contracts") == 1, (
        "exactly one repair-contracts call site"
    )
    lines = orch.splitlines()
    for i, ln in enumerate(lines):
        if closure in ln:
            assert contracts in lines[i + 1], (
                "repair-contracts must sit directly after --repair-closures "
                "inside ensure_plan (drive-plan extracts the whole body — the "
                "EM_TASK_KEYS regression class)"
            )
            break
    else:
        raise AssertionError("closure pre-pass line missing")


def test_measurement_sink_wired():
    orch = ORCHESTRATE.read_text()
    assert 'MEAS_DIR=".measurement"' in orch, (
        "durable measurement sink (.measurement) must exist in orchestrate"
    )
    assert 'meas() { printf' in orch, "meas() helper missing"
    assert 'meas "exit rc=$rc' in orch, (
        "record_exit must append the terminal summary row (drift would blind "
        "the milestone-run after-measurement)"
    )
    assert 'meas "identical_retry"' in orch, (
        "identical-retry counter missing from ensure_plan reject path"
    )
    assert 'meas "spec_defect"' in orch, "spec-defect counter missing at D-79"
    assert "plan-feedback-hash" in orch, "feedback fingerprint state missing"
    assert '"$MEAS_DIR/timings-$(date -u +%FT%TZ).tsv"' in orch, (
        "timings copy missing from record_exit"
    )


# --- preflight: TPM scope declaration (D-86) ---------------------------------
# changed_files reaches the coder's editable set through --affected. An entry
# the plan gate can never map to a task declares nothing, silently — the
# failure mode D-86 exists to remove, so it must not be reintroduced by a typo.

INDEX_HTML = (
    "<html><head>\n"
    '<link rel="stylesheet" href="/static/style.css">\n'
    "</head><body></body></html>\n"
)


def asset_repo(tmp_path, index=INDEX_HTML):
    static = tmp_path / "src" / "static"
    static.mkdir(parents=True)
    (static / "index.html").write_text(index)
    (static / "style.css").write_text("body { margin: 0; }\n")
    return tmp_path


def asset_contracts(files, no_edit=None, changed=None):
    c = {"erd_version": 2, "files": files, "entry_points": []}
    if no_edit is not None:
        c["no_edit_files"] = no_edit
    if changed is not None:
        c["changed_files"] = changed
    return c


ASSET_OLD = asset_contracts(["src/static/index.html", "src/static/style.css"])


def test_preflight_changed_files_outside_inventory_fails(tmp_path):
    """A declared file absent from contracts.files can never map to a task
    (the plan gate's bijection is over files), so it scopes nothing."""
    r = run_preflight(
        asset_repo(tmp_path), ASSET_OLD,
        asset_contracts(["src/static/index.html"],
                        changed=["src/static/app.js"]))
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "not in contracts.files" in r.stderr, r.stderr


def test_preflight_changed_files_also_no_edit_fails(tmp_path):
    """Declaring a file both in-scope and unchanged is self-contradictory."""
    r = run_preflight(
        asset_repo(tmp_path), ASSET_OLD,
        asset_contracts(["src/static/index.html", "src/static/style.css"],
                        no_edit=["src/static/style.css"],
                        changed=["src/static/style.css"]))
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "no_edit_files" in r.stderr, r.stderr


def test_preflight_changed_files_editable_member_passes(tmp_path):
    r = run_preflight(
        asset_repo(tmp_path), ASSET_OLD,
        asset_contracts(["src/static/index.html", "src/static/style.css"],
                        no_edit=["src/static/style.css"],
                        changed=["src/static/index.html"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_absent_changed_files_is_not_an_error(tmp_path):
    """The field is optional — every pre-D-86 spec must still freeze."""
    r = run_preflight(asset_repo(tmp_path), ASSET_OLD,
                      asset_contracts(["src/static/index.html"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


# --- preflight: static-asset reachability (D-87) -----------------------------
# testchat M31 v62: the spec added src/static/current-chat.css to the
# inventory. The only <link> lives in index.html, which the delta could not
# reach, and style.css was no_edit — so the coder would have written a correct
# stylesheet nothing could ever load, the task would go green, and the ACs
# would fail naming nothing. Routes and entry_points are proved reachable by
# registration and import; an asset's only signal is a textual reference.

def test_preflight_new_asset_with_no_editable_host_fails(tmp_path):
    """The exact v62 shape. The failure must name the host file — it IS the
    fix (put index.html in the inventory, or fold the content into scope)."""
    r = run_preflight(
        asset_repo(tmp_path), ASSET_OLD,
        asset_contracts(["src/static/style.css", "src/static/current-chat.css"],
                        no_edit=["src/static/style.css"]))
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "current-chat.css" in r.stderr, r.stderr
    assert "src/static/index.html" in r.stderr, r.stderr


def test_preflight_new_asset_with_editable_host_passes(tmp_path):
    """Same delta with index.html pulled into the inventory: a task can add
    the <link>, so the asset is reachable."""
    r = run_preflight(
        asset_repo(tmp_path), ASSET_OLD,
        asset_contracts(["src/static/index.html", "src/static/style.css",
                         "src/static/current-chat.css"],
                        no_edit=["src/static/style.css"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_new_asset_already_referenced_passes(tmp_path):
    """A host that already names the asset needs no edit at all."""
    repo = asset_repo(tmp_path, index=INDEX_HTML.replace(
        "</head>", '<link rel="stylesheet" href="/static/current-chat.css">\n</head>'))
    r = run_preflight(
        repo, ASSET_OLD,
        asset_contracts(["src/static/style.css", "src/static/current-chat.css"],
                        no_edit=["src/static/style.css"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_new_asset_no_host_fails_open(tmp_path):
    """No file in the tree references assets of this type — the spec carries
    no signal about where the reference belongs. Fail open, as D-78 does for
    a brand-new route family."""
    repo = asset_repo(tmp_path, index="<html><head></head><body></body></html>")
    r = run_preflight(
        repo, ASSET_OLD,
        asset_contracts(["src/static/style.css", "src/static/current-chat.css"],
                        no_edit=["src/static/style.css"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_new_python_file_is_not_an_asset(tmp_path):
    """.py files are reached by import, which the entry_point check already
    proves — the asset rule must not double-gate them."""
    r = run_preflight(
        asset_repo(tmp_path), ASSET_OLD,
        asset_contracts(["src/static/index.html", "src/services/new.py"]))
    assert r.returncode == 0, (r.stdout, r.stderr)


# --- preflight: quote-brittle smoke_checks (D-88) ----------------------------
# testchat M31 v61: the frozen contract carried
#   grep -q '[data-active="true"]' src/static/current-chat.css
# The coder wrote `[data-active='true']` — byte-different, semantically
# identical CSS. The spec oracle failed a correct file; the ladder cannot
# recover from a spec defect below the TPM rung. Cost: 4 coder strikes + 2 EM
# diagnosis calls + an escalation halt. Provable at freeze time: only the
# robustness class of the pattern is checkable, and that is exactly what
# failed.

BRITTLE_CONTRACT = {
    "erd_version": 2,
    "files": ["src/static/current-chat.css"],
    "entry_points": [],
    "smoke_checks": {
        "src/static/current-chat.css":
            "grep -q '\\[data-active=\"true\"\\]' src/static/current-chat.css"
    },
}
SAFE_CONTRACT = {
    "erd_version": 2,
    "files": ["src/static/current-chat.css"],
    "entry_points": [],
    "smoke_checks": {
        "src/static/current-chat.css":
            "grep -qE \"\\[data-active=['\\\"]true['\\\"]\\]\""
            " src/static/current-chat.css"
    },
}


def test_preflight_v61_double_quote_in_grep_pattern_fails(tmp_path):
    """The exact v61 shape: a literal `\"` inside a grep pattern rejects a
    single-quoted implementation. The failure must name the entry AND print
    a quote-agnostic rewrite — the rewrite IS the fix."""
    r = run_preflight(tmp_path, {}, BRITTLE_CONTRACT)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "src/static/current-chat.css" in r.stderr, r.stderr
    assert "M31 v61" in r.stderr, r.stderr
    # The rewrite guidance carries the char class that would have worked.
    assert "['\\\"]" in r.stderr, r.stderr


def test_preflight_v61_fix_char_class_passes(tmp_path):
    """The corrected form: `['\"]` covers either quote character. Same delta
    that failed above must pass once rewritten."""
    r = run_preflight(tmp_path, {}, SAFE_CONTRACT)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_brittle_single_quote_pattern_fails(tmp_path):
    """Symmetric direction: literal `'` in the pattern is equally brittle."""
    contract = {
        "erd_version": 2, "files": ["src/x.py"], "entry_points": [],
        "smoke_checks": {"src/x.py": "grep -q \"attr='val'\" src/x.py"},
    }
    r = run_preflight(tmp_path, {}, contract)
    assert r.returncode != 0, (r.stdout, r.stderr)


def test_preflight_single_quote_only_bracket_class_fails(tmp_path):
    """A bracket expression with only ONE quote type is still brittle — the
    fix requires BOTH quotes so the alternative implementation matches."""
    contract = {
        "erd_version": 2, "files": ["src/x.py"], "entry_points": [],
        "smoke_checks": {"src/x.py": "grep -qE \"attr=[']val[']\" src/x.py"},
    }
    r = run_preflight(tmp_path, {}, contract)
    assert r.returncode != 0, (r.stdout, r.stderr)


def test_preflight_no_quotes_in_pattern_passes(tmp_path):
    """A pattern that names no quote at all is not this class of defect."""
    contract = {
        "erd_version": 2, "files": ["src/x.py"], "entry_points": [],
        "smoke_checks": {"src/x.py": "grep -q handler src/x.py"},
    }
    r = run_preflight(tmp_path, {}, contract)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_fixed_string_grep_with_quote_fails(tmp_path):
    """`grep -F` cannot express a character class; a literal quote in a
    fixed-string pattern is brittle by construction. The fix is to switch
    to `-E`, which the failure names."""
    contract = {
        "erd_version": 2, "files": ["src/x.py"], "entry_points": [],
        "smoke_checks": {
            "src/x.py": "grep -qF 'attr=\"true\"' src/x.py"},
    }
    r = run_preflight(tmp_path, {}, contract)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "grep -qE" in r.stderr, r.stderr


def test_preflight_carried_forward_brittle_pattern_passes(tmp_path):
    """A pre-existing brittle smoke_check unchanged in the delta must NOT
    fail the freeze — the class is grandfathered, same convention as
    entry_points/routes only checking new/changed."""
    old = {
        "erd_version": 1,
        "files": ["src/static/current-chat.css"],
        "entry_points": [],
        "smoke_checks": BRITTLE_CONTRACT["smoke_checks"],
    }
    new = {**BRITTLE_CONTRACT, "erd_version": 2}
    r = run_preflight(tmp_path, old, new)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_non_grep_smoke_check_passes(tmp_path):
    """A smoke_check that isn't a grep-family invocation carries no signal
    for this gate — fail open (no false positives on `python3 -c ...`,
    `test -f …`, compound pipelines)."""
    contract = {
        "erd_version": 2, "files": ["src/x.py"], "entry_points": [],
        "smoke_checks": {
            "src/x.py": "python3 -c 'import src.x; assert src.x.OK == \"yes\"'"},
    }
    r = run_preflight(tmp_path, {}, contract)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_preflight_compound_command_bails(tmp_path):
    """A compound command (`grep … && grep …`) has more than one pattern and
    reasoning about it correctly is out of scope — bail rather than
    false-positive on a legitimate multi-step check."""
    contract = {
        "erd_version": 2, "files": ["src/x.py"], "entry_points": [],
        "smoke_checks": {
            "src/x.py": "grep -q handler src/x.py && grep -q result src/x.py"},
    }
    r = run_preflight(tmp_path, {}, contract)
    assert r.returncode == 0, (r.stdout, r.stderr)


# --- plan gate: brief-overflow ERD hint (D-89, plan-gate half) ---------------
# The freeze-time D-89 advisory was retired 2026-08-02 (measured ~0.04s, one
# advisory print, one python subprocess per freeze); only the plan-gate
# overflow hint consumes ERD_MASS now, at the point the brief is actually
# rejected.

# Derived from the script under test — a threshold bump must not require
# retuning these tests (same discipline as MAX_BRIEF above).
ERD_THRESHOLD = int(re.search(
    r"^ERD_MASS_ADVISORY_THRESHOLD = (\d+)", VALIDATE_PLAN.read_text(),
    re.M).group(1))


def test_plan_gate_brief_overflow_names_erd_mass(tmp_path):
    """D-89 back-half: the plan-gate halt message for a >MAX_BRIEF_CHARS
    brief names the file's ERD section size, so a future TPM restage
    routes to spec size (`the spec is oversized`) rather than another
    actor swap (`the EM wrote long`)."""
    # Stand up a repo layout the plan gate expects: scripts/.approved/{VERSION,
    # contracts.json, test-nodeids, ERD.md}, and tasks/plan.json.
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "VERSION").write_text("2")
    contracts = {
        "erd_version": 2,
        "files": ["src/app.py"],
        "entry_points": [],
        "routes": [],
    }
    (approved / "contracts.json").write_text(json.dumps(contracts))
    (approved / "test-nodeids").write_text("tests/test_app.py::test_x\n")
    heavy = "x" * (ERD_THRESHOLD + 700)
    (approved / "ERD.md").write_text(
        "# ERD\n\n## As-built\n\n"
        f"* `src/app.py` — {heavy}\n"
    )
    (tmp_path / "tasks").mkdir()
    long_brief = "y" * (MAX_BRIEF + 50)
    plan = {
        "erd_version": 2,
        "tasks": [{
            "id": "T1", "file": "src/app.py",
            "depends_on": [], "brief": long_brief,
            "contracts": [], "tests": ["tests/test_app.py::test_x"],
        }],
    }
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps(plan))
    (tmp_path / ".gate-paths").write_text("src/\n")
    r = subprocess.run(
        [sys.executable, str(VALIDATE_PLAN)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    # The base error is still there — this is a plan-gate defect regardless.
    assert "brief is" in combined and "max" in combined, combined
    # The hint that D-89 adds: the file's ERD section size.
    assert "ERD section for src/app.py" in combined, combined
    assert "D-89" in combined, combined


# --- refreeze.sh wires the preflight before approval (D-78) ------------------

def refreeze_scripts(repo):
    for name in ("validate-plan.py", "source_paths.py", "instruction_checks.py", "finished_code.py", "guidance_audit.py", "role_exceptions.py", "repair_history.py", "check-test-surface.py", "check-ui-tests.py",
                 "check-swallowed-errors.py", "check-spec-delta.py",
                 "check-ac-postconditions.py", "check-test-direction.py",
                 "refreeze_delta.py", "contracts-merge.py",
                 "check-prd-additive.py"):
        (repo / "scripts" / name).write_bytes((SCRIPTS / name).read_bytes())
    (repo / "scripts" / ".approved" / "incoming"
     / "ERD-DELTA.md").write_text(VALID_ERD_DELTA)


def test_refreeze_diff_mode_runs_preflight(stageable_repo):
    """refreeze --diff must reject a v51-shaped delta BEFORE printing a
    DIFF-SHA — the CEO never reviews a doomed spec."""
    repo = stageable_repo
    refreeze_scripts(repo)
    (repo / "src" / "api").mkdir(parents=True)
    (repo / "src" / "api" / "models.py").write_text(V51_SRC)
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(V51_OLD))
    (repo / "scripts" / ".approved" / "incoming" / "contracts.json").write_text(
        json.dumps(v51_incoming_partial(["src/api/chat.py"])))
    r = _run_refreeze_diff(repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "D-78" in combined, combined
    assert "DIFF-SHA" not in combined, combined


def test_refreeze_diff_rejects_merged_carried_metadata_outside_inventory(
        stageable_repo):
    """End-to-end D-179 pin: refreeze must validate the D-136 MERGED artifact.
    The staged partial intentionally omits the scalar metadata, so this test
    would pass if refreeze inspected only the raw delta instead of the carry."""
    repo = stageable_repo
    refreeze_scripts(repo)
    approved = repo / "scripts" / ".approved"
    standing = {
        "erd_version": 1,
        "files": ["src/app.py", "src/manager.py"],
        "entry_points": [],
        "routes": [],
        "schemas": [],
        "errors": [],
        "ui": [],
        "no_edit_files": ["src/manager.py"],
        "smoke_checks": {"src/manager.py": "true"},
    }
    (approved / "contracts.json").write_text(json.dumps(standing))
    staged = {
        "erd_version": 2,
        "files": ["src/app.py"],
        "changed_files": ["src/app.py"],
        "entry_points": [],
    }
    (approved / "incoming" / "contracts.json").write_text(json.dumps(staged))

    r = _run_refreeze_diff(repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "D-179" in combined, combined
    assert "src/manager.py" in combined, combined
    assert "DIFF-SHA" not in combined, combined


def test_refreeze_diff_flag_position_is_readonly(freezable_repo):
    """`--diff` must be a read-only preview at ANY argv position.
    Regression: the flag was only recognized as the FIRST argument, so
    `refreeze.sh <staging-dir> --diff` silently ran the full apply — the
    "preview" committed a new freeze version (vortex v23 incident). The
    PREVIEW-ONLY marker proves the run entered diff mode rather than merely
    failing early in auto mode; HEAD + VERSION prove it mutated nothing."""
    repo = freezable_repo
    head_before = subprocess.run(["git", "rev-parse", "HEAD"],
                                 cwd=repo, capture_output=True, text=True).stdout.strip()
    r = subprocess.run(
        ["bash", "scripts/refreeze.sh", "scripts/.approved/incoming", "--diff"],
        cwd=repo, capture_output=True, text=True,
    )
    combined = r.stdout + r.stderr
    assert "PREVIEW ONLY — nothing was applied" in combined, combined
    head_after = subprocess.run(["git", "rev-parse", "HEAD"],
                                cwd=repo, capture_output=True, text=True).stdout.strip()
    assert head_after == head_before, "flag-last --diff must not commit"
    assert (repo / "scripts" / ".approved" / "VERSION").read_text() == "1\n"





# --- refreeze.sh D-68 debt sweep at freeze time (D-80) -----------------------
# M28: models.py's pre-existing unjustified handler failed T11's D-68 gate
# mid-run, forcing the v54 recut — the debt was on record since 07-17 but
# nothing surfaced it at spec time. The sweep prints it at the human gate,
# advisory: the freeze still proceeds (a DIFF-SHA is still offered).

def debt_delta(repo, app_source):
    """Stage a minimal contracts-only delta whose inventory holds src/app.py
    with the given source. No routes/entry_points, so the D-78 preflight
    stays out of the way."""
    refreeze_scripts(repo)
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text(app_source)
    contracts = {"erd_version": 2, "files": ["src/app.py"], "entry_points": [],
                 "no_edit_files": ["src/app.py"]}
    (repo / "scripts" / ".approved" / "incoming" / "contracts.json").write_text(
        json.dumps(contracts))


def test_refreeze_debt_sweep_warns_and_still_freezes(stageable_repo):
    debt_delta(stageable_repo,
               "def f():\n"
               "    try:\n"
               "        risky()\n"
               "    except Exception:\n"
               "        pass\n")
    r = _run_refreeze_diff(stageable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "WARNING (D-80)" in r.stdout, r.stdout
    assert "src/app.py:4" in r.stdout, r.stdout      # names file AND line
    assert "DIFF-SHA" in r.stdout, r.stdout          # advisory, not a blocker


def test_refreeze_debt_sweep_silent_on_justified_swallow(stageable_repo):
    debt_delta(stageable_repo,
               "def f():\n"
               "    try:\n"
               "        risky()\n"
               "    except Exception:\n"
               "        pass  # best-effort cleanup; failure is safe to drop\n")
    r = _run_refreeze_diff(stageable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "WARNING (D-80)" not in r.stdout, r.stdout
    assert "DIFF-SHA" in r.stdout, r.stdout


# --- refreeze.sh --diff repeat-preview detector (verify-loop guard) ----------
# A back-to-back IDENTICAL --diff (same DIFF-SHA, no apply between) is the
# signature of an agent re-confirming green instead of applying. The detector
# escalates the message on the second identical preview so the output CHANGES
# — the signal the original verify-loop lacked. Single-slot: the note keys on
# the immediately preceding preview's SHA, recorded in .pipeline-state scratch.

def test_refreeze_diff_first_preview_is_clean(stageable_repo):
    """Negative-space half (Rule 6): the FIRST preview must NOT carry the
    repeat note — otherwise the escalation is vacuous (always present)."""
    debt_delta(stageable_repo,
               "def f():\n"
               "    try:\n"
               "        risky()\n"
               "    except Exception:\n"
               "        pass  # best-effort cleanup; failure is safe to drop\n")
    first = _run_refreeze_diff(stageable_repo)
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert "already previewed" not in first.stdout, first.stdout


def test_refreeze_diff_repeat_preview_escalates(stageable_repo):
    """The second identical preview names the loop. Its premise — that the
    two DIFF-SHAs are equal — is asserted explicitly, so the escalation is
    proven to fire on a genuine repeat, not by luck."""
    debt_delta(stageable_repo,
               "def f():\n"
               "    try:\n"
               "        risky()\n"
               "    except Exception:\n"
               "        pass  # best-effort cleanup; failure is safe to drop\n")
    first = _run_refreeze_diff(stageable_repo)
    second = _run_refreeze_diff(stageable_repo)
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert "already previewed" in second.stdout, second.stdout
    sha1 = re.search(r"DIFF-SHA: ([0-9a-f]+)", first.stdout)
    sha2 = re.search(r"DIFF-SHA: ([0-9a-f]+)", second.stdout)
    assert sha1 and sha2 and sha1.group(1) == sha2.group(1), (
        first.stdout, second.stdout)


# --- run_coder: gate-failure propagation (review blocker #1, drive-coder.sh) -
# The 2026-07-16 pre-publish review's worst finding: run_coder is always
# invoked as an if-condition, which suppresses `set -e` for its whole body,
# and the task lane gate at its tail had no explicit failure handling — a
# failing gate was silently ignored and the caller committed the file anyway.
# Fixed with an explicit `|| die` (hard halt, D-15/D-22). The same bug class
# had already been fixed once in em_call (D-71) and recurred here; these
# tests are the mechanical guard against a third occurrence. The harness
# reproduces the exact calling shape (if-condition + commit-on-success).

DRIVE_CODER = SCRIPTS / "selftest" / "drive-coder.sh"

CODER_GOOD_REPLY = (
    "=== FILE: src/x.py ===\n"
    "def f():\n"
    "    return 1\n"
    "=== END FILE ===\n"
)


def run_coder_drive(tmp_path, reply, gate_rc, task_file="src/x.py"):
    rdir = tmp_path / "replies"
    rdir.mkdir(exist_ok=True)
    (rdir / "1").write_text(reply)
    return subprocess.run(
        ["bash", str(DRIVE_CODER), str(tmp_path), "T7", task_file, str(gate_rc)],
        capture_output=True, text=True,
    )


def coder_commit_count(tmp_path):
    return int(subprocess.run(
        ["git", "rev-list", "--count", "HEAD"],
        cwd=tmp_path, capture_output=True, text=True,
    ).stdout.strip())


def test_coder_gate_pass_writes_and_commits(tmp_path):
    r = run_coder_drive(tmp_path, CODER_GOOD_REPLY, gate_rc=0)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "RC=0" in r.stdout
    assert coder_commit_count(tmp_path) == 2  # fixture + [task T7]
    assert (tmp_path / "src" / "x.py").read_text().startswith("def f():")


def test_coder_gate_failure_is_hard_halt_and_nothing_committed(tmp_path):
    """THE blocker-#1 pin. A failing lane gate must kill the run via die
    (exit, which escapes the set -e suppression) BEFORE the call site can
    commit. Pre-fix behavior: run_coder returned 0, the file was committed,
    and the harness would print RC=0 COMMITS=2 — every assertion below
    fails against that code."""
    r = run_coder_drive(tmp_path, CODER_GOOD_REPLY, gate_rc=1)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "hard halt" in r.stderr
    assert "RC=" not in r.stdout          # die fired before the call site resumed
    assert coder_commit_count(tmp_path) == 1  # fixture only — no [task] commit


def test_coder_wrong_path_reply_is_strike_not_commit(tmp_path):
    """Reply naming a different path than the task = coder FAILURE (return 1,
    strike evidence), never a write and never a commit. The parser's failure
    reason must reach CODER_EVIDENCE — the sentinel-parser exits via
    sys.exit(msg) to stderr, so the capture at orchestrate.sh:386 needs 2>&1
    to reach the retry brief and the EM consult (D-73/D-71). Pre-fix
    behavior: EVIDENCE was empty on every create-mode failure, the retry
    brief carried no failure note, and the EM diagnosed from bare context
    (the M25 misdiagnosis class D-73 also fixed)."""
    wrong = CODER_GOOD_REPLY.replace("src/x.py", "src/other.py")
    r = run_coder_drive(tmp_path, wrong, gate_rc=0)
    assert r.returncode == 0, (r.stdout, r.stderr)   # harness survives; strike path
    assert "RC=1" in r.stdout
    assert coder_commit_count(tmp_path) == 1
    assert not (tmp_path / "src" / "x.py").exists()
    assert not (tmp_path / "src" / "other.py").exists()
    # EVIDENCE=- is drive-coder's sentinel for an empty capture — the exact
    # pre-fix defect. The nonempty message names the wrong path so a retry
    # brief can actually diagnose.
    assert "EVIDENCE=coder wrote to 'src/other.py'" in r.stdout


def archive_names(tmp_path):
    arch = tmp_path / ".coder-archive"
    return sorted(p.name for p in arch.glob("*")) if arch.exists() else []


def test_coder_evidence_archive_survives_brief_revision(tmp_path):
    """Phase 6: every coder attempt's raw+log is archived under
    <spec_version>.<task>.<brief-rev>.<attempt>.{raw,log}. A brief_wrong
    revision resets the strike counter (drive-coder paths key off it), so a
    same-slot retry after a revision would OVERWRITE the flat log file the
    run used — the archive is what keeps the earlier brief's transcript.
    Assert both revisions' transcripts coexist under distinct names.
    P3-1: the archive lives in .coder-archive/ OUTSIDE .pipeline-state —
    a simulated success teardown (rm -rf .pipeline-state) must not erase
    the evidence (the pre-P3-1 location, $LOG_DIR/archive, died that way)."""
    r = run_coder_drive(tmp_path, CODER_GOOD_REPLY, gate_rc=0)
    assert r.returncode == 0, (r.stdout, r.stderr)
    first = archive_names(tmp_path)
    assert "42.T7.0.1.raw" in first, first          # version=42 (drive-coder FROZEN_V)
    assert "42.T7.0.1.log" in first, first
    assert (tmp_path / ".coder-archive" / "42.T7.0.1.raw"
            ).read_text() == CODER_GOOD_REPLY
    # P3-1: the success teardown must not touch the evidence archive.
    import shutil
    shutil.rmtree(tmp_path / ".pipeline-state")
    assert "42.T7.0.1.raw" in archive_names(tmp_path), \
        "coder evidence must survive rm -rf .pipeline-state (P3-1)"
    # Simulate a brief_wrong revision: the EM bumps revisions and resets
    # strikes to 0, so the next attempt is again "attempt 1" of a new brief.
    (tmp_path / ".pipeline-state" / "tasks").mkdir(parents=True)
    (tmp_path / ".pipeline-state" / "tasks" / "T7.revisions").write_text("1")
    (tmp_path / ".pipeline-state" / "tasks" / "T7.strikes").write_text("0")
    # Reset the created file so the second drive is CREATE-mode again (edit
    # mode needs SEARCH/REPLACE blocks, a different reply shape entirely).
    (tmp_path / "src" / "x.py").unlink()
    (tmp_path / "replies" / "2").write_text(CODER_GOOD_REPLY)  # stub reply #2
    r = run_coder_drive(tmp_path, CODER_GOOD_REPLY, gate_rc=0)
    assert r.returncode == 0, (r.stdout, r.stderr)
    second = archive_names(tmp_path)
    assert "42.T7.0.1.raw" in second               # first brief's transcript retained
    assert "42.T7.1.1.raw" in second               # second brief, distinct name
    assert (tmp_path / ".coder-archive" / "42.T7.1.1.raw"
            ).read_text() == CODER_GOOD_REPLY


# --- runtime verdict/state guards -------------------------------------------

DRIVE_RUNTIME = SCRIPTS / "selftest" / "drive-runtime.sh"


def _runtime_git_commit(repo, subject):
    marker = repo / "history"
    marker.write_text(marker.read_text() + subject + "\n" if marker.exists()
                      else subject + "\n")
    subprocess.run(["git", "add", "history"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.email=selftest@local",
         "-c", "user.name=selftest", "commit", "-qm", subject],
        cwd=repo, check=True,
    )


def test_run_tests_rejects_stale_green_report_when_sandbox_fails(tmp_path):
    """A failed run must not replay the previous invocation's green JSON
    report. The runner deletes the report before launch: a container that never
    ran stops the build (D-299), and one that was killed leaves NO_REPORT."""
    cache = tmp_path / ".cache"
    cache.mkdir()
    (cache / "test-report.json").write_text(json.dumps({
        "summary": {"total": 1, "passed": 1},
        "tests": [{"nodeid": "tests/test_old.py::test_old",
                   "outcome": "passed"}],
        "collectors": [],
    }))
    for rc in ("125", "126", "127"):
        r = subprocess.run(
            ["bash", str(DRIVE_RUNTIME), "tests", str(tmp_path)],
            capture_output=True, text=True, env={**os.environ, "SANDBOX_STUB_RC": rc},
        )
        assert r.returncode == 1 and "FINAL_" not in r.stdout, (r.stdout, r.stderr)
        assert f"the test container could not run the tests (exit {rc})" in r.stderr
    r = subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "tests", str(tmp_path)],
        capture_output=True, text=True, env={**os.environ, "SANDBOX_STUB_RC": "137"},
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "FINAL_TESTS_RC=3" in r.stdout
    assert "FINAL_FAILING=NO_REPORT" in r.stdout


@pytest.mark.parametrize("rc,types_only,stops", [("125", "0", True), ("137", "0", True), ("2", "0", False),
                                                 ("125", "1", False)])
def test_run_tests_a_type_check_that_never_ran_is_not_a_type_error(tmp_path, rc, types_only, stops):
    """D-299: it was charged to the coder as a mypy failure. Beside a verdict
    (types only) it is red, but does not end the run."""
    (tmp_path / ".cache").mkdir()
    r = subprocess.run(["bash", str(DRIVE_RUNTIME), "tests", str(tmp_path)], capture_output=True, text=True,
                       env={**os.environ, "SANDBOX_MYPY_RC": rc, "RUN_TESTS_TYPES_ONLY": types_only})
    assert ("FINAL_FAILING=mypy:src" in r.stdout) != stops, (r.stdout, r.stderr)
    assert ("could not run the type check" in r.stderr) == stops == (r.returncode == 1)


def test_run_tests_mypy_gate_fails_closed(tmp_path):
    """D-129: a type error in src/ fails the acceptance with its own
    classification (FAILING=mypy:src, rc=1) — never NO_REPORT, and pytest
    is not launched when the type gate already red."""
    cache = tmp_path / ".cache"
    cache.mkdir(exist_ok=True)
    (cache / "test-report.json").write_text(json.dumps({
        "summary": {"total": 1, "passed": 1},
        "tests": [{"nodeid": "tests/test_old.py::test_old",
                   "outcome": "passed"}],
        "collectors": [],
    }))
    arg_log = tmp_path / "args.log"
    env = {**os.environ, "SANDBOX_MYPY_RC": "1",
           "SANDBOX_ARG_LOG": str(arg_log), "SANDBOX_STUB_RC": "0"}
    r = subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "tests", str(tmp_path)],
        capture_output=True, text=True, env=env,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "FINAL_TESTS_RC=1" in r.stdout, r.stdout
    assert "FINAL_FAILING=mypy:src" in r.stdout, r.stdout
    # pytest must NOT have been launched once the type gate failed
    args = arg_log.read_text().splitlines()
    assert args == ["--", "mypy", "--explicit-package-bases",
                    "--cache-dir=/tmp/mypy-cache", "src/"], args


def test_run_tests_mypy_gate_green_runs_pytest(tmp_path):
    """D-129: with the mypy gate green, the acceptance proceeds to pytest
    exactly as before (the mypy invocation precedes it; the report decides)."""
    source = tmp_path / "fresh-report.json"
    source.write_text(json.dumps({
        "exitcode": 0,
        "summary": {"total": 1, "passed": 1},
        "tests": [{"nodeid": "tests/test_new.py::test_new",
                   "outcome": "passed",
                   **{p: {"outcome": "passed"}
                       for p in ("setup", "call", "teardown")}}],
        "collectors": [],
    }))
    _frozen_nodeids(tmp_path, "tests/test_new.py::test_new")
    arg_log = tmp_path / "args.log"
    env = {**os.environ, "SANDBOX_REPORT_SOURCE": str(source),
           "SANDBOX_ARG_LOG": str(arg_log), "SANDBOX_STUB_RC": "0",
           "SANDBOX_MYPY_RC": "0"}
    r = subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "tests", str(tmp_path)],
        capture_output=True, text=True, env=env,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "FINAL_TESTS_RC=0" in r.stdout, r.stdout
    args = arg_log.read_text().splitlines()
    assert args[0] == "--rw" and "pytest" in args, args


# --- run_tests mypy type gate: per-change scoping (audit 2026-08-11 item 2) --
# The whole-tree `mypy src/` on every acceptance run let a type error in a file
# the task never touched block its verdict. A targeted run (node-ids passed)
# now scopes mypy to the active delta's changed source files; the full-suite
# regression check (no node-ids) keeps the whole-tree check, and a targeted run
# whose active delta changed no src/*.py has nothing new to type-check — the
# gate is skipped rather than paying whole-app mypy (review 2026-08-13 P2).
# Unknown delta state still falls back to the whole tree: absence of state
# reads as unknown, never as nothing-to-do. drive-runtime.sh calls run_tests
# with no args and sets no ACTIVE_DELTA_FILES, so it cannot reach the scoped
# path — this focused driver extracts the SAME run_tests (anti-drift) and
# drives it with a delta range + node-ids. mypy is a sandbox-only tool (it
# does not exist on the dev host — the correction-log class of a template
# selftest growing a transitive tool dependency without CI installs), so the
# stub FAKES the mypy outcome via SANDBOX_MYPY_RC exactly like the
# drive-runtime stub; the arg log still pins EXACTLY which targets the gate
# selected, which is the scoping contract (a regression that leaked src/z.py
# into a scoped call changes the arg line and fails these tests).

_SCOPED_STUB = (
    "#!/usr/bin/env bash\n"
    "[ -z \"${SANDBOX_ARG_LOG:-}\" ] || printf '%s\\n' \"$@\" >> \"$SANDBOX_ARG_LOG\"\n"
    "case \" $* \" in\n"
    "  *\" -- mypy \"*)\n"
    "    exit \"${SANDBOX_MYPY_RC:-0}\" ;;\n"
    "esac\n"
    "[ -z \"${SANDBOX_REPORT_SOURCE:-}\" ] || cp \"$SANDBOX_REPORT_SOURCE\" .cache/test-report.json\n"
    "exit \"${SANDBOX_STUB_RC:-0}\"\n"
)

_SCOPED_DRIVER = (
    "set -euo pipefail\n"
    "cd \"__WORK__\"\n"
    "PLANE_DIR=$(pwd -P)\n"
    "mark() { :; }\n"
    "ACTIVE_DELTA_FILES=(__ACTIVE__)\n"
    "DELTA_SCOPED=1\n"
    "__LANE__\n"
    "eval \"$(sed -n '/^run_tests() {/,/^}/p' \"__ORCH__\")\"\n"
    "run_tests __IDS__\n"
    "echo \"FINAL_TESTS_RC=$TESTS_RC\"\n"
    "echo \"FINAL_FAILING=$FAILING\"\n"
)

_MYPY_CLEAN_SRC = "def f(x: int) -> int:\n    return x\n"
_MYPY_ERR_SRC = 'x: int = "not an int"\n'


def _drive_scoped_run_tests(tmp_path, *, src_files, deltas, node_ids,
                            mypy_rc=0, lane="", outcome="passed"):
    """Invoke the real run_tests with a scoped delta range. src_files:
    {relpath: source}; deltas: list of delta dicts (written as delta-N.json and
    passed as ACTIVE_DELTA_FILES); node_ids: run_tests args ([] = full-suite);
    mypy_rc: the faked mypy outcome (0 green / 1 red — mypy is a sandbox-only
    tool and does not exist on the dev host). Returns (CompletedProcess,
    arg_log Path). The arg log holds every sandbox call IN ORDER: on a mypy-red
    run that is only the mypy invocation (pytest never launches — targets
    assertable); on a green run it is the mypy line followed by the pytest
    invocation."""
    work = tmp_path
    (work / "scripts").mkdir(parents=True, exist_ok=True)
    (work / ".cache").mkdir(exist_ok=True)
    (work / "scripts/test-verdict.py").write_bytes((SCRIPTS / "test-verdict.py").read_bytes())
    stub = work / "scripts" / "sandbox-run.sh"
    stub.write_text(_SCOPED_STUB)
    stub.chmod(0o755)
    for rel, body in src_files.items():
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    delta_paths = []
    for i, d in enumerate(deltas):
        dp = work / f"delta-{i}.json"
        dp.write_text(json.dumps(d))
        delta_paths.append(str(dp))
    report = work / "pass-report.json"
    red = outcome == "failed"
    if outcome != "missing":
        report.write_text(json.dumps({
            "exitcode": int(red),
            "summary": {"total": 1, outcome: 1},
            "tests": [{"nodeid": "tests/test_a.py::t", "outcome": outcome,
                       **{p: {"outcome": outcome if p == "call" else "passed"}
                           for p in ("setup", "call", "teardown")}}],
            "collectors": [],
        }))
    _frozen_nodeids(work, "tests/test_a.py::t")
    arg_log = work / "args.log"
    driver = (_SCOPED_DRIVER
              .replace("__WORK__", str(work))
              .replace("__ACTIVE__", " ".join(f'"{p}"' for p in delta_paths))
              .replace("__ORCH__", str(ORCHESTRATE))
              .replace("__LANE__", lane)
              .replace("__IDS__", " ".join(f'"{n}"' for n in node_ids)))
    env = {**os.environ, "SANDBOX_REPORT_SOURCE": str(report),
           "SANDBOX_ARG_LOG": str(arg_log), "SANDBOX_STUB_RC": str(int(red)),
           "SANDBOX_MYPY_RC": str(mypy_rc)}
    r = subprocess.run(["bash", "-c", driver], capture_output=True, text=True,
                       env=env)
    return r, arg_log


def _mypy_call_line(arg_log):
    return arg_log.read_text().splitlines()


def test_scoped_mypy_ignores_unrelated_error(tmp_path):
    """Headline: a targeted run type-checks only the delta's changed source
    file. src/z.py carries a (stubbed red) type error but the delta touches
    only src/a.py, so the gate stays GREEN — the unrelated error no longer
    blocks the verdict. (Whole-tree `mypy src/` would have gone red on
    src/z.py.) The arg log pins the scoping: mypy is invoked with src/a.py
    exactly, never src/ or src/z.py."""
    r, arg_log = _drive_scoped_run_tests(
        tmp_path,
        src_files={"src/a.py": _MYPY_CLEAN_SRC, "src/z.py": _MYPY_ERR_SRC},
        deltas=[{"changed_files": ["src/a.py"]}],
        node_ids=["tests/test_a.py::t"],
        mypy_rc=0,
    )
    assert "FINAL_TESTS_RC=0" in r.stdout, (r.stdout, r.stderr)
    lines = _mypy_call_line(arg_log)
    assert lines[:5] == [
        "--", "mypy", "--explicit-package-bases",
        "--cache-dir=/tmp/mypy-cache", "src/a.py"], lines
    assert "pytest" in lines, lines


def test_scoped_mypy_error_in_scoped_file_fails_closed(tmp_path):
    """D-129 preserved: a type error in a file the delta DOES touch still fails
    the verdict, with mypy targeting exactly that file (never src/)."""
    r, arg_log = _drive_scoped_run_tests(
        tmp_path,
        src_files={"src/a.py": _MYPY_CLEAN_SRC, "src/z.py": _MYPY_ERR_SRC},
        deltas=[{"changed_files": ["src/z.py"]}],
        node_ids=["tests/test_a.py::t"],
        mypy_rc=1,
    )
    assert "FINAL_TESTS_RC=1" in r.stdout, (r.stdout, r.stderr)
    assert "FINAL_FAILING=mypy:src/z.py" in r.stdout, r.stdout
    assert _mypy_call_line(arg_log) == [
        "--", "mypy", "--explicit-package-bases",
        "--cache-dir=/tmp/mypy-cache", "src/z.py"], _mypy_call_line(arg_log)


@pytest.mark.parametrize("outcome", ["passed", "failed", "missing"])
def test_a_type_error_does_not_hide_a_failing_test(tmp_path, outcome):
    """D-323: testchat v164. The coder spent a try on types alone; nothing said
    a mapped test was red as well."""
    r, arg_log = _drive_scoped_run_tests(
        tmp_path, src_files={"src/z.py": _MYPY_ERR_SRC}, deltas=[{"changed_files": ["src/z.py"]}],
        node_ids=["tests/test_a.py::t"], mypy_rc=1, outcome=outcome,
        lane="MYPY_TASK_FILE=src/z.py; RUN_TESTS_AFTER_TYPES=1",
    )
    assert "FINAL_TESTS_RC=1" in r.stdout, (r.stdout, r.stderr)
    both = "FINAL_FAILING=mypy:src/z.py|tests/test_a.py::t" in r.stdout.splitlines()
    assert both == (outcome == "failed"), r.stdout
    assert both or "FINAL_FAILING=mypy:src/z.py" in r.stdout.splitlines(), r.stdout
    assert "pytest" in _mypy_call_line(arg_log)
    assert not list(tmp_path.glob("**/mypy-green/*")), "a red type check is never kept as green"


def test_the_task_acceptance_asks_for_both_reports():
    """D-323."""
    assert 'MYPY_TASK_FILE="$file" RUN_TESTS_AFTER_TYPES=1 ' in ORCHESTRATE.read_text()


def test_scoped_mypy_full_suite_checks_whole_tree(tmp_path):
    """The full-suite regression check (run_tests with no node-ids) keeps the
    whole-tree `src/` check: src/z.py's error is caught and labelled mypy:src,
    exactly as before the scoping change."""
    r, arg_log = _drive_scoped_run_tests(
        tmp_path,
        src_files={"src/a.py": _MYPY_CLEAN_SRC, "src/z.py": _MYPY_ERR_SRC},
        deltas=[{"changed_files": ["src/a.py"]}],
        node_ids=[],
        mypy_rc=1,
    )
    assert "FINAL_TESTS_RC=1" in r.stdout, (r.stdout, r.stderr)
    assert "FINAL_FAILING=mypy:src" in r.stdout, r.stdout
    assert _mypy_call_line(arg_log) == [
        "--", "mypy", "--explicit-package-bases",
        "--cache-dir=/tmp/mypy-cache", "src/"], _mypy_call_line(arg_log)


def test_scoped_mypy_no_src_change_skips_gate(tmp_path):
    """Review 2026-08-13 P2: a targeted run whose active delta changed no
    src/*.py (only a test file) has nothing new to type-check, so the gate is
    SKIPPED — the whole-app fallback is gone. mypy_rc=1 provokes the stub: if
    the gate regressed to a whole-tree call the arg log would show it and the
    verdict would go red; a clean run shows no mypy line and pytest alone
    decides."""
    r, arg_log = _drive_scoped_run_tests(
        tmp_path,
        src_files={"src/a.py": _MYPY_CLEAN_SRC, "src/z.py": _MYPY_ERR_SRC},
        deltas=[{"changed_files": ["tests/test_a.py"]}],
        node_ids=["tests/test_a.py::t"],
        mypy_rc=1,
    )
    assert "FINAL_TESTS_RC=0" in r.stdout, (r.stdout, r.stderr)
    lines = _mypy_call_line(arg_log)
    assert not any("mypy" in line for line in lines), lines
    assert any("pytest" in line for line in lines), lines


def test_scoped_mypy_follows_the_declared_build_lane(tmp_path):
    """D-213: an adopted app keeps its own layout (rich-adoption: rich/). The
    delta's changed rich/table.py is type-checked; before, only src/ counted,
    so the gate silently skipped the app's real code."""
    r, arg_log = _drive_scoped_run_tests(
        tmp_path,
        src_files={"rich/table.py": _MYPY_CLEAN_SRC},
        deltas=[{"changed_files": ["rich/table.py"]}],
        node_ids=["tests/test_a.py::t"], mypy_rc=0, lane="BUILD_DIRS=(rich/)")
    assert "FINAL_TESTS_RC=0" in r.stdout, (r.stdout, r.stderr)
    assert _mypy_call_line(arg_log)[:5] == [
        "--", "mypy", "--explicit-package-bases",
        "--cache-dir=/tmp/mypy-cache", "rich/table.py"], _mypy_call_line(arg_log)


def test_full_suite_mypy_checks_the_declared_build_lane(tmp_path):
    r, arg_log = _drive_scoped_run_tests(
        tmp_path,
        src_files={"rich/table.py": _MYPY_ERR_SRC},
        deltas=[{"changed_files": ["rich/table.py"]}],
        node_ids=[], mypy_rc=1, lane="BUILD_DIRS=(rich/)")
    assert "FINAL_FAILING=mypy:rich" in r.stdout, r.stdout
    assert _mypy_call_line(arg_log)[-1] == "rich/", _mypy_call_line(arg_log)


@pytest.mark.parametrize("task_file,ok", [("rich/table.py", True), ("src/x.py", False),
                                          ("rich/notes.md", False)])
def test_task_scoped_mypy_target_must_be_python_in_the_lane(tmp_path, task_file, ok):
    r, arg_log = _drive_scoped_run_tests(
        tmp_path,
        src_files={"rich/table.py": _MYPY_CLEAN_SRC, "src/x.py": _MYPY_CLEAN_SRC,
                   "rich/notes.md": "x"},
        deltas=[{"changed_files": ["rich/table.py"]}],
        node_ids=["tests/test_a.py::t"], mypy_rc=0,
        lane=f"BUILD_DIRS=(rich/); MYPY_TASK_FILE={task_file}; die() {{ echo DIED: $*; exit 9; }}")
    if ok:
        assert "FINAL_TESTS_RC=0" in r.stdout, (r.stdout, r.stderr)
        assert task_file in _mypy_call_line(arg_log)
    else:
        assert "DIED: invalid task-scoped mypy target" in r.stdout, (r.stdout, r.stderr)


def test_a_file_that_is_not_python_is_not_judged_by_python_types(tmp_path):
    """D-305: gazette v3. A type error in desk.py failed paper.css, twice."""
    kwargs = dict(src_files={"src/desk.py": _MYPY_ERR_SRC},
                  deltas=[{"changed_files": ["src/desk.py", "src/paper.css"]}],
                  node_ids=["tests/test_a.py::t"], mypy_rc=1)
    r, _ = _drive_scoped_run_tests(tmp_path, lane='MYPY_TASK_FILE=""', **kwargs)
    assert "FINAL_TESTS_RC=0" in r.stdout, (r.stdout, r.stderr)
    # The task loop is what sets the empty scope.
    loop = ORCHESTRATE.read_text()
    assert '''*)    MYPY_TASK_FILE="" RUN_TESTS_MAXFAIL=''' in loop


def test_build_lane_is_read_from_gate_paths(tmp_path):
    """The pre-flight parse: space-separated build= dirs, default src/, and
    an absolute or '..' entry refused."""
    src = ORCHESTRATE.read_text()
    start = src.index("BUILD_DIRS=()\n")
    end = src.index("done\n", start) + len("done\n")
    snippet = src[start:end]
    def lane(gate_paths):
        (tmp_path / ".gate-paths").write_text(gate_paths)
        return subprocess.run(
            ["bash", "-c", "set -u; die() { echo DIED; exit 9; }\n" + snippet
             + 'echo "LANE=${BUILD_DIRS[*]}"'], cwd=tmp_path, capture_output=True, text=True).stdout
    assert "LANE=rich/" in lane("build=rich/\ntest=tests/\n")
    assert "LANE=a/ b/" in lane("build=a/ b/\n")
    assert "LANE=src/" in lane("test=tests/\n")
    assert "DIED" in lane("build=../elsewhere/\n")
    assert "DIED" in lane("build=/abs/\n")


def test_scoped_mypy_unions_changed_src_across_deltas(tmp_path):
    """A multi-delta range (a re-freeze spanning versions) type-checks the
    UNION of changed source files, deduped and in first-seen order."""
    r, arg_log = _drive_scoped_run_tests(
        tmp_path,
        src_files={"src/a.py": _MYPY_CLEAN_SRC, "src/z.py": _MYPY_ERR_SRC},
        deltas=[{"changed_files": ["src/a.py"]},
                {"changed_files": ["src/z.py", "src/a.py"]}],
        node_ids=["tests/test_a.py::t"],
        mypy_rc=1,
    )
    assert "FINAL_TESTS_RC=1" in r.stdout, (r.stdout, r.stderr)
    assert "FINAL_FAILING=mypy:src/a.py,src/z.py" in r.stdout, r.stdout
    assert _mypy_call_line(arg_log) == [
        "--", "mypy", "--explicit-package-bases",
        "--cache-dir=/tmp/mypy-cache", "src/a.py", "src/z.py"], \
        _mypy_call_line(arg_log)


def _run_with_json_report(tmp_path, report):
    source = tmp_path / "fresh-report.json"
    source.write_text(json.dumps(report))
    env = {**os.environ, "SANDBOX_REPORT_SOURCE": str(source),
           "SANDBOX_STUB_RC": "0"}
    return subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "tests", str(tmp_path)],
        capture_output=True, text=True, env=env,
    )


def _frozen_nodeids(work, *ids):
    """Write the frozen node-ID set the verdict now requires (D-189): the
    report must cover exactly these IDs (or the selected subset)."""
    approved = work / "scripts" / ".approved"
    approved.mkdir(parents=True, exist_ok=True)
    (approved / "test-nodeids").write_text("\n".join(ids) + "\n")


def _actual_pytest_json_report(tmp_path, test_source):
    fixture = tmp_path / "report-fixture"
    fixture.mkdir()
    test_file = fixture / "test_actual_report.py"
    test_file.write_text(test_source)
    report = tmp_path / "actual-report.json"
    generated = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-q",
         "-p", "no:cacheprovider", "--json-report",
         f"--json-report-file={report}"],
        cwd=fixture, capture_output=True, text=True,
    )
    assert generated.returncode == 0, (generated.stdout, generated.stderr)
    assert report.is_file(), "pytest-json-report produced no report"
    return report


def _run_report_file(tmp_path, report):
    # The frozen set is derived from the generated report: these tests pin
    # schema/OUTCOME handling of a real plugin report, not coverage (the
    # frozen-set check is pinned by selftest_acceptance_boundaries.py).
    r = json.loads(report.read_text())
    _frozen_nodeids(tmp_path, *[t["nodeid"] for t in r.get("tests", [])])
    env = {**os.environ, "SANDBOX_REPORT_SOURCE": str(report),
           "SANDBOX_STUB_RC": "0"}
    return subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "tests", str(tmp_path)],
        capture_output=True, text=True, env=env,
    )


def test_run_tests_accepts_real_pytest_json_report(tmp_path):
    """Compatibility is exercised against the installed reporting plugin,
    not only hand-built dictionaries that can drift from its real schema."""
    report = _actual_pytest_json_report(
        tmp_path, "def test_real_pass():\n    assert True\n"
    )
    r = _run_report_file(tmp_path, report)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "FINAL_TESTS_RC=0" in r.stdout


def test_run_tests_rejects_real_skipped_report_and_ci_installs_plugin(tmp_path):
    """The real plugin's skipped shape must stay red, and the unconditional
    selftest job must install that plugin even in a bare template repo."""
    report = _actual_pytest_json_report(
        tmp_path,
        "import pytest\n\n"
        "@pytest.mark.skip(reason='compatibility fixture')\n"
        "def test_real_skip():\n    assert True\n",
    )
    r = _run_report_file(tmp_path, report)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "FINAL_TESTS_RC=1" in r.stdout
    assert "test_actual_report.py::test_real_skip" in r.stdout
    workflow = (SCRIPTS.parent / ".github" / "workflows" / "ci.yml").read_text()
    install = re.search(r"run:\s*pip install ([^\n]+)", workflow)
    assert install and "pytest-json-report" in install.group(1), workflow


def test_run_tests_rejects_skipped_and_xfailed_outcomes(tmp_path):
    """Frozen acceptance is fail-closed: a collected test that did not
    ordinarily pass cannot make the task or full suite green."""
    _frozen_nodeids(tmp_path, "tests/test_x.py::test_skipped",
                    "tests/test_x.py::test_xfail")
    r = _run_with_json_report(tmp_path, {
        "exitcode": 0,
        "summary": {"total": 2, "skipped": 1, "xfailed": 1},
        "tests": [
            {"nodeid": "tests/test_x.py::test_skipped",
             "outcome": "skipped"},
            {"nodeid": "tests/test_x.py::test_xfail",
             "outcome": "xfailed"},
        ],
        "collectors": [],
    })
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "FINAL_TESTS_RC=1" in r.stdout
    assert "tests/test_x.py::test_skipped" in r.stdout
    assert "tests/test_x.py::test_xfail" in r.stdout


def test_run_tests_rejects_xfail_marked_pass(tmp_path):
    """An XPASS may be encoded as outcome=passed plus wasxfail metadata.
    It is still not an ordinary frozen-oracle pass."""
    _frozen_nodeids(tmp_path, "tests/test_x.py::test_xpass")
    r = _run_with_json_report(tmp_path, {
        "exitcode": 0,
        "summary": {"total": 1, "passed": 1},
        "tests": [{
            "nodeid": "tests/test_x.py::test_xpass",
            "outcome": "passed",
            "call": {"wasxfail": "known defect"},
        }],
        "collectors": [],
    })
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "FINAL_TESTS_RC=1" in r.stdout
    assert "tests/test_x.py::test_xpass" in r.stdout


def test_state_guard_allows_intentional_post_success_cleanup(tmp_path):
    """The success path deliberately removes .pipeline-state. A prior task
    followed by a newer success commit is therefore a legitimate fresh start,
    not evidence of mid-milestone state loss."""
    subprocess.run(["git", "init", "-q", "."], cwd=tmp_path, check=True)
    _runtime_git_commit(tmp_path, "[task T1] attempt 1")
    _runtime_git_commit(tmp_path, "[success] spec v1")
    r = subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "state", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "STATE_GUARD=pass" in r.stdout


def test_state_guard_still_halts_on_mid_milestone_loss(tmp_path):
    """A task newer than the most recent success means work was in flight
    when its state vanished. The fail-closed loss guard must still halt."""
    subprocess.run(["git", "init", "-q", "."], cwd=tmp_path, check=True)
    _runtime_git_commit(tmp_path, "[task T1] attempt 1")
    _runtime_git_commit(tmp_path, "[success] spec v1")
    _runtime_git_commit(tmp_path, "[task T2] attempt 1")
    r = subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "state", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "task-state is empty" in r.stderr


def test_state_guard_explicit_rebuild_override_is_named_and_loud(tmp_path):
    """An intentional rebuild has a real escape path instead of the old
    ineffective instruction to delete an already-empty directory."""
    subprocess.run(["git", "init", "-q", "."], cwd=tmp_path, check=True)
    _runtime_git_commit(tmp_path, "[task T1] attempt 1")
    env = {**os.environ, "SWBP_REBUILD_FROM_SCRATCH": "1"}
    r = subprocess.run(
        ["bash", str(DRIVE_RUNTIME), "state", str(tmp_path)],
        capture_output=True, text=True, env=env,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "SWBP_REBUILD_FROM_SCRATCH=1" in r.stdout
    assert "STATE_GUARD=pass" in r.stdout


# --- D-108 durable completion ledger ----------------------------------------


def _completion_fixture(tmp_path):
    tasks = [
        {
            "id": "T1",
            "file": "src/a.py",
            "depends_on": [],
            "brief": "implement a",
            "contracts": ["src.a"],
            "tests": ["tests/test_a.py::test_one"],
        },
        {
            "id": "T2",
            "file": "src/b.py",
            "depends_on": ["T1"],
            "brief": "implement b",
            "contracts": ["src.b"],
            "tests": ["tests/test_b.py::test_two"],
        },
    ]
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps({
        "version": 1,
        "erd_version": 1,
        "tasks": tasks,
    }))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("A = 1\n")
    (tmp_path / "src" / "b.py").write_text("B = 2\n")
    state = tmp_path / ".pipeline-state" / "tasks"
    state.mkdir(parents=True)
    for task in tasks:
        fingerprint = hashlib.sha256(
            json.dumps(task, sort_keys=True).encode()
        ).hexdigest()
        (state / f"{task['id']}.status").write_text("done\n")
        (state / f"{task['id']}.fp").write_text(f"{fingerprint}\n")
        (state / f"{task['id']}.sha256").write_text(
            hashlib.sha256((tmp_path / task["file"]).read_bytes()).hexdigest())
        (state / f"{task['id']}.accepted").write_text(json.dumps({
            "file_sha256": (state / f"{task['id']}.sha256").read_text().strip(), "how": "ran", "spec": 1,
            "tests": len(task.get("tests", [])), "smoke": True}))
    return tasks


def _run_completion(tmp_path, action):
    return subprocess.run(
        [sys.executable, str(COMPLETION_LEDGER), action,
         "--spec-version", "1"],
        cwd=tmp_path, capture_output=True, text=True,
    )


def _run_prior_spec_resolution(tmp_path, current_spec, *, rebuild=False):
    """Execute the exact D-113 resolver extracted from orchestrate.sh."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    block = source.split(
        "# BEGIN D-113 prior-spec resolution (selftest extracts this function)\n",
        1,
    )[1].split("# END D-113 prior-spec resolution", 1)[0]
    env = {
        **os.environ,
        "STATE_DIR": str(tmp_path / ".pipeline-state"),
        "TASK_STATE": str(tmp_path / ".pipeline-state" / "tasks"),
        "COMPLETION_LEDGER": str(tmp_path / ".pipeline-completions.json"),
        "COMPLETION_LEDGER_TOOL": str(COMPLETION_LEDGER),
        "FROZEN_V": str(current_spec),
        "SWBP_REBUILD_FROM_SCRATCH": "1" if rebuild else "0",
    }
    script = f"""set -euo pipefail
read_state() {{ [ -f "$STATE_DIR/$1" ] && cat "$STATE_DIR/$1" || true; }}
die() {{ echo "FAIL: $*" >&2; exit 1; }}
{block}
LAST_V=$(resolve_last_spec_version)
echo "LAST_V=$LAST_V"
if [ "$LAST_V" != "$FROZEN_V" ]; then echo "SPEC_ADVANCED=1"; else echo "SPEC_ADVANCED=0"; fi
"""
    return subprocess.run(
        ["bash", "-c", script], cwd=tmp_path,
        capture_output=True, text=True, env=env,
    )


def _run_active_delta_resolution(
    tmp_path, last_spec, current_spec, available_versions,
    baseline_spec=None,
):
    source = (SCRIPTS / "orchestrate.sh").read_text()
    block = source.split(
        "# BEGIN D-113 active-delta range (selftest extracts this block)\n",
        1,
    )[1].split("# END D-113 active-delta range", 1)[0]
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True, exist_ok=True)
    for version in available_versions:
        (approved / f"DELTA-v{version}.json").write_text("{}\n")
    env = {
        **os.environ,
        "APPROVED": str(approved),
        "LAST_V": str(last_spec),
        "DELTA_BASELINE_V": str(
            last_spec if baseline_spec is None else baseline_spec
        ),
        "FROZEN_V": str(current_spec),
        "SPEC_ADVANCED": str(int(last_spec != current_spec)),
    }
    script = f"""set -euo pipefail
die() {{ echo "FAIL: $*" >&2; exit 1; }}
{block}
printf 'DELTA=%s\n' "${{ACTIVE_DELTA_FILES[@]}}"
python3 -c 'import os; print("ACTIVE_ENV=" + os.environ.get(
    "SWBP_ACTIVE_DELTA_FILES", "").replace("\\n", "|"))'
"""
    return subprocess.run(
        ["bash", "-c", script], cwd=tmp_path,
        capture_output=True, text=True, env=env,
    )


def _run_completion_transition(tmp_path, current_spec):
    """Run the exact resolver, active-range, restore, and reset composition."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    resolver = source.split(
        "# BEGIN D-113 prior-spec resolution (selftest extracts this function)\n",
        1,
    )[1].split("# END D-113 prior-spec resolution", 1)[0]
    active_range = source.split(
        "# BEGIN D-113 active-delta range (selftest extracts this block)\n",
        1,
    )[1].split("# END D-113 active-delta range", 1)[0]
    affected_helpers = source.split(
        "# BEGIN D-113 affected helpers (selftest extracts this block)\n",
        1,
    )[1].split("# END D-113 affected helpers", 1)[0]

    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True, exist_ok=True)
    for version in range(2, current_spec + 1):
        (approved / f"DELTA-v{version}.json").write_text("{}\n")
    # This boundary stub asserts the shell supplies the full skipped range;
    # validate-plan's real multi-delta union is tested separately below.
    validator = tmp_path / "scripts" / "validate-plan.py"
    validator.write_text(
        "import pathlib, sys\n"
        "names = [pathlib.Path(p).name for p in sys.argv[2:]]\n"
        f"assert names == {[f'DELTA-v{v}.json' for v in range(2, current_spec + 1)]!r}, names\n"
        "print('T1')\n"
    )
    env = {
        **os.environ,
        "STATE_DIR": str(tmp_path / ".pipeline-state"),
        "TASK_STATE": str(tmp_path / ".pipeline-state" / "tasks"),
        "BRIEF_DIR": str(tmp_path / ".pipeline-state" / "briefs"),
        "COMPLETION_LEDGER": str(tmp_path / ".pipeline-completions.json"),
        "COMPLETION_LEDGER_TOOL": str(COMPLETION_LEDGER),
        "APPROVED": str(approved),
        "FROZEN_V": str(current_spec),
    }
    script = f"""set -euo pipefail
mkdir -p "$TASK_STATE" "$BRIEF_DIR"
PLANE_DIR=$(pwd -P)
read_state() {{ [ -f "$STATE_DIR/$1" ] && cat "$STATE_DIR/$1" || true; }}
write_state() {{ printf '%s\n' "$2" > "$STATE_DIR/$1"; }}
set_tstat() {{ printf '%s\n' "$2" > "$TASK_STATE/$1.status"; }}
die() {{ echo "FAIL: $*" >&2; exit 1; }}
{resolver}
LAST_V=$(resolve_last_spec_version)
SPEC_ADVANCED=0
if [ "$FROZEN_V" != "$LAST_V" ]; then SPEC_ADVANCED=1; fi
DELTA_BASELINE_V="$LAST_V"
{active_range}
{affected_helpers}
compute_active_delta_scope
python3 "$COMPLETION_LEDGER_TOOL" restore --spec-version "$FROZEN_V" \
  --ledger "$COMPLETION_LEDGER" --task-state "$TASK_STATE"
if [ "$SPEC_ADVANCED" = "1" ]; then reset_active_delta_tasks; fi
write_state spec_version "$FROZEN_V"
"""
    return subprocess.run(
        ["bash", "-c", script], cwd=tmp_path,
        capture_output=True, text=True, env=env,
    )


def test_completion_ledger_records_and_restores_exact_outputs(tmp_path):
    """A successful run survives state cleanup and restores task markers only
    when both the task definition and its output bytes still match."""
    _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    ledger = json.loads(
        (tmp_path / ".pipeline-completions.json").read_text()
    )
    assert set(ledger["specs"]["1"]["tasks"]) == {"T1", "T2"}

    state = tmp_path / ".pipeline-state" / "tasks"
    for path in state.iterdir():
        path.unlink()
    restored = _run_completion(tmp_path, "restore")
    assert restored.returncode == 0, (restored.stdout, restored.stderr)
    assert "restored 2 task(s)" in restored.stdout
    assert (state / "T1.status").read_text().strip() == "done"
    assert (state / "T1.sha256").read_text().strip() == hashlib.sha256(b"A = 1\n").hexdigest()
    assert (state / "T2.status").read_text().strip() == "done"


def test_completion_ledger_rejects_stale_file_and_plan_fingerprints(tmp_path):
    """History is a cache, never an assertion: changed output bytes and changed
    task definitions both stay pending for the live acceptance loop."""
    tasks = _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    state = tmp_path / ".pipeline-state" / "tasks"
    for path in state.iterdir():
        path.unlink()

    (tmp_path / "src" / "a.py").write_text("A = 99\n")
    tasks[1]["brief"] = "changed definition"
    plan = json.loads((tmp_path / "tasks" / "plan.json").read_text())
    plan["tasks"] = tasks
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps(plan))

    restored = _run_completion(tmp_path, "restore")
    assert restored.returncode == 0, (restored.stdout, restored.stderr)
    assert "restored 0 task(s)" in restored.stdout
    assert not list(state.glob("*.status"))


def test_completion_ledger_never_overwrites_live_runtime_state(tmp_path):
    """A crash checkpoint is newer evidence than durable history. If any task
    state exists, restore must leave the whole live checkpoint untouched."""
    _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    state = tmp_path / ".pipeline-state" / "tasks"
    for path in state.iterdir():
        path.unlink()
    (state / "T1.status").write_text("pending\n")

    restored = _run_completion(tmp_path, "restore")
    assert restored.returncode == 0, (restored.stdout, restored.stderr)
    assert "live task state present" in restored.stdout
    assert (state / "T1.status").read_text() == "pending\n"
    assert not (state / "T2.status").exists()


def test_post_success_new_freeze_uses_ledger_version_for_delta_reset(tmp_path):
    """Success deletes runtime spec_version. The next freeze must recover the
    prior successful version from durable history, otherwise an affected task
    whose test body changed under the same node-id can be restored as done
    before the delta reset gets a chance to invalidate it."""
    _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    state = tmp_path / ".pipeline-state"
    for path in (state / "tasks").iterdir():
        path.unlink()

    resolved = _run_prior_spec_resolution(tmp_path, current_spec=2)
    assert resolved.returncode == 0, (resolved.stdout, resolved.stderr)
    assert "LAST_V=1" in resolved.stdout
    assert "SPEC_ADVANCED=1" in resolved.stdout


def test_prior_spec_resolution_fails_closed_on_damaged_ledger(tmp_path):
    """A corrupt durable baseline cannot silently fall back to current spec;
    that would recreate the skipped-delta-reset defect."""
    (tmp_path / ".pipeline-completions.json").write_text(
        '{"schema_version": 1, "specs": []}\n'
    )
    resolved = _run_prior_spec_resolution(tmp_path, current_spec=2)
    assert resolved.returncode != 0
    assert "ledger specs is not an object" in resolved.stderr
    assert "could not supply the prior spec version" in resolved.stderr


def test_empty_task_checkpoint_uses_ledger_not_runtime_version(tmp_path):
    """A lone runtime spec_version can survive partial state loss. With no
    task markers it must not suppress replay of the last success's deltas."""
    _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    state = tmp_path / ".pipeline-state"
    for path in (state / "tasks").iterdir():
        path.unlink()
    (state / "spec_version").write_text("2\n")

    resolved = _run_prior_spec_resolution(tmp_path, current_spec=2)
    assert resolved.returncode == 0, (resolved.stdout, resolved.stderr)
    assert "LAST_V=1" in resolved.stdout
    assert "SPEC_ADVANCED=1" in resolved.stdout


def test_explicit_rebuild_keeps_success_baseline_for_delta_scope(tmp_path):
    """A rebuild discards reusable task completion, not the last successful
    spec that defines which frozen deltas belong to the unfinished milestone.
    Otherwise a doc-only latest freeze produces an empty node-id scope and B3
    emits tasks with no acceptance signals (Vortex v20)."""
    _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    state = tmp_path / ".pipeline-state"
    (state / "spec_version").write_text("3\n")

    resolved = _run_prior_spec_resolution(
        tmp_path, current_spec=3, rebuild=True,
    )
    assert resolved.returncode == 0, (resolved.stdout, resolved.stderr)
    assert "LAST_V=1" in resolved.stdout
    assert "SPEC_ADVANCED=1" in resolved.stdout

    active = _run_active_delta_resolution(
        tmp_path, last_spec=1, current_spec=3, available_versions=(2, 3),
    )
    assert active.returncode == 0, (active.stdout, active.stderr)
    assert "DELTA-v2.json" in active.stdout
    assert "DELTA-v3.json" in active.stdout


def test_active_delta_range_spans_every_freeze_since_success(tmp_path):
    resolved = _run_active_delta_resolution(
        tmp_path, last_spec=1, current_spec=3, available_versions=(2, 3)
    )
    assert resolved.returncode == 0, (resolved.stdout, resolved.stderr)
    assert "DELTA=" in resolved.stdout
    assert "DELTA-v2.json" in resolved.stdout
    assert "DELTA-v3.json" in resolved.stdout
    active_env = resolved.stdout.split("ACTIVE_ENV=", 1)[1].strip()
    assert "DELTA-v2.json|" in active_env
    assert "DELTA-v3.json|" in active_env


def test_active_delta_range_fails_closed_when_history_is_missing(tmp_path):
    resolved = _run_active_delta_resolution(
        tmp_path, last_spec=1, current_spec=3, available_versions=(3,)
    )
    assert resolved.returncode != 0
    assert "missing" in resolved.stderr
    assert "DELTA-v2.json" in resolved.stderr


def test_active_delta_range_survives_same_spec_resume(tmp_path):
    """After the first reset writes runtime spec v3, retries still need the
    v1 success baseline so D-65 keeps both v2 and v3 tasks editable."""
    resolved = _run_active_delta_resolution(
        tmp_path, last_spec=3, current_spec=3,
        available_versions=(2, 3), baseline_spec=1,
    )
    assert resolved.returncode == 0, (resolved.stdout, resolved.stderr)
    assert "DELTA-v2.json" in resolved.stdout
    assert "DELTA-v3.json" in resolved.stdout


def test_success_cleanup_to_two_freezes_restores_then_resets_delta_hit(tmp_path):
    """Full D-113 composition: v1 success is cleaned, v2 changes T1 under
    the same task fingerprint, v3 is reached, exact matches restore, and the
    unioned reset returns T1—not unrelated T2—to pending."""
    _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    task_state = tmp_path / ".pipeline-state" / "tasks"
    for path in task_state.iterdir():
        path.unlink()

    transitioned = _run_completion_transition(tmp_path, current_spec=3)
    assert transitioned.returncode == 0, (
        transitioned.stdout, transitioned.stderr
    )
    assert (task_state / "T1.status").read_text() == "pending\n"
    assert (task_state / "T2.status").read_text() == "done\n"
    assert (tmp_path / ".pipeline-state" / "spec_version").read_text() == "3\n"


@pytest.mark.parametrize("bad_version", ["0", "01"])
def test_completion_ledger_rejects_noncanonical_spec_versions(
    tmp_path, bad_version
):
    """Zero collides with latest's no-history sentinel and leading zeroes
    create multiple spellings for one milestone; neither is trustworthy."""
    (tmp_path / ".pipeline-completions.json").write_text(json.dumps({
        "schema_version": 1,
        "specs": {bad_version: {"tasks": {}}},
    }))
    latest = subprocess.run(
        [sys.executable, str(COMPLETION_LEDGER), "latest"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert latest.returncode != 0
    assert "invalid ledger spec version" in latest.stderr


def test_orchestrator_orders_completion_restore_and_record_safely():
    """Restore must precede delta invalidation; record must precede runtime
    cleanup; and the explicit rebuild path must bypass durable history."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    plan = source.index('echo "=== Phase: plan ==="')
    restore = source.index('"$COMPLETION_LEDGER_TOOL" restore', plan)
    delta_reset = source.index('if [ "$SPEC_ADVANCED" = "1" ]', restore)
    record = source.index('"$COMPLETION_LEDGER_TOOL" record', delta_reset)
    # M2b criterion 4: runtime teardown (rm -rf "$STATE_DIR") moved into
    # finalize_success; the completion-ledger record must still precede the
    # call that triggers teardown.
    cleanup = source.index('finalize_success', record)
    assert plan < restore < delta_reset < record < cleanup
    restore_guard = source[source.rfind("if ", plan, restore):restore]
    assert "SWBP_REBUILD_FROM_SCRATCH" in restore_guard
    assert source.count('scripts/validate-plan.py" --affected') == 1
    assert 'write_state delta_baseline_spec "$DELTA_BASELINE_V"' in source
    preflight = source[source.index("# --- Re-freeze detection"):plan]
    assert 'LAST_V=$(resolve_last_spec_version)' in preflight
    assert 'LAST_V="$FROZEN_V"' not in preflight
    assert source.count(
        "ensure_plan\n        compute_active_delta_scope\n"
        "        reset_active_delta_tasks"
    ) == 1
    assert source.count(
        "ensure_plan\n  compute_active_delta_scope\n"
        "  reset_active_delta_tasks"
    ) == 1


# --- D-111 durable recurring-flake history ---------------------------------


def _run_flake_ledger(tmp_path, action, *args):
    return subprocess.run(
        [sys.executable, str(FLAKE_LEDGER), action,
         "--ledger", str(tmp_path / ".pipeline-flakes.json"), *args],
        cwd=tmp_path, capture_output=True, text=True,
    )


def test_flake_ledger_records_specs_idempotently_and_counts(tmp_path):
    nodeid = "tests/test_flake.py::test_a"
    for spec in ("1", "1", "2"):
        recorded = _run_flake_ledger(
            tmp_path, "record", "--spec-version", spec,
            "--nodeid", nodeid, "--isolation-passes", "1",
        )
        assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    counted = _run_flake_ledger(tmp_path, "count", "--nodeid", nodeid)
    assert counted.returncode == 0, (counted.stdout, counted.stderr)
    assert counted.stdout.strip() == "2"
    ledger = json.loads((tmp_path / ".pipeline-flakes.json").read_text())
    assert [event["spec_version"] for event in ledger["nodes"][nodeid]] == [1, 2]


def test_flake_ledger_projected_counts_spec_versions(tmp_path):
    """Verify projected counts across spec versions: absent ledger spec2 -> 1; record spec1; project spec1 -> 1; project spec2 -> 2."""
    nodeid = "tests/test_flake.py::test_a"

    projected = _run_flake_ledger(
        tmp_path, "projected-count", "--spec-version", "2",
        "--nodeid", nodeid,
    )
    assert projected.returncode == 0, (projected.stdout, projected.stderr)
    assert projected.stdout.strip() == "1"

    recorded = _run_flake_ledger(
        tmp_path, "record", "--spec-version", "1",
        "--nodeid", nodeid, "--isolation-passes", "1",
    )
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)

    projected1 = _run_flake_ledger(
        tmp_path, "projected-count", "--spec-version", "1",
        "--nodeid", nodeid,
    )
    assert projected1.returncode == 0, (projected1.stdout, projected1.stderr)
    assert projected1.stdout.strip() == "1"

    projected2 = _run_flake_ledger(
        tmp_path, "projected-count", "--spec-version", "2",
        "--nodeid", nodeid,
    )
    assert projected2.returncode == 0, (projected2.stdout, projected2.stderr)
    assert projected2.stdout.strip() == "2"


def test_flake_ledger_fails_closed_when_history_is_malformed(tmp_path):
    ledger = tmp_path / ".pipeline-flakes.json"
    ledger.write_text('{"schema_version": 1, "nodes": []}\n')
    counted = _run_flake_ledger(
        tmp_path, "count", "--nodeid", "tests/test_flake.py::test_a"
    )
    assert counted.returncode != 0
    assert "ledger nodes is not an object" in counted.stderr


# --- D-77 flake triage: the highest-blast-radius branch in orchestrate.sh ----
# This block is the ONLY code that converts a red frozen suite into `exit 0`
# + `[success]` commit + `rm -rf` of `.pipeline-state`; per Rule 9 (D-81,
# gate strength proportional to blast radius) it needs the same drive-*.sh
# coverage the lower-consequence rungs already have. The 2026-07-22 review
# flagged its zero-test state; these seven tests pin the five untested
# behaviors from that finding:
#   (a) one mapped node among many unmapped keeps the DRIFT path
#   (b) COLLECTION_ERROR bypasses the flake path entirely
#   (c) FAILING/FAIL_DETAIL survive the isolation loop's run_tests clobber
#       (both when isolation ran, and when it never entered)
#   (d) the fbfc1f0 budget-skip emits skip evidence instead of dying
#   (e) the flake path builds FLAKE_NOTE for the [success] block downstream
# D-100 adds the minimum mechanical flake signal: every failing carried node
# must pass at least one isolation run; 0/2 and budget-skipped isolation stay
# red. The 2/2 threshold remains deliberately rejected.

DRIVE_DRIFT = SCRIPTS / "selftest" / "drive-drift.sh"

FLAKE_PLAN = {
    "version": 1,
    "erd_version": 1,
    "tasks": [
        {"id": "T1", "file": "src/a.py", "brief": "atomic delta work",
         "depends_on": [], "contracts": [],
         "tests": ["tests/test_delta.py::test_new"]},
    ],
}


def run_drive_drift(tmp_path, *, tests_rc=1, failing="", fail_detail="",
                    rt_outcomes="", swbp_elapsed=0, swbp_budget=0,
                    frozen_v=3, plan=None, rt_failing_on_red="",
                    verdict_args=""):
    (tmp_path / "tasks").mkdir(exist_ok=True)
    (tmp_path / "tasks" / "plan.json").write_text(
        json.dumps(plan if plan is not None else FLAKE_PLAN))
    env = {**os.environ,
           "TESTS_RC": str(tests_rc),
           "FAILING": failing,
           "FAIL_DETAIL": fail_detail,
           "RT_OUTCOMES": rt_outcomes,
           "SWBP_ELAPSED": str(swbp_elapsed),
           "SWBP_RUN_BUDGET": str(swbp_budget),
           "FROZEN_V": str(frozen_v),
           "RT_FAILING_ON_RED": rt_failing_on_red,
           "VERDICT_ARGS": verdict_args}
    return subprocess.run(
        ["bash", str(DRIVE_DRIFT), str(tmp_path)],
        capture_output=True, text=True, env=env,
    )


def _kv(stdout, key):
    """Extract the harness's `KEY=value` line."""
    for line in stdout.splitlines():
        if line.startswith(f"{key}="):
            return line[len(key) + 1:]
    return None


def test_flake_all_unmapped_flips_red_to_green(tmp_path):
    """Every failure is a carried-forward, plan-unmapped node -> the block
    treats the suite as flake-green: TESTS_RC flipped 0, FLAKE_NOTE populated,
    WARNING printed. This is the one branch that overrides a red suite.
    Two isolation runs, then one suite-order re-run (D-219)."""
    r = run_drive_drift(
        tmp_path, failing="tests/test_flake.py::test_a",
        rt_outcomes="0:0:0",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "0"
    assert "WARNING (D-77)" in r.stdout
    assert _kv(r.stdout, "FLAKE_NOTE").startswith("WARNING (D-77)")
    assert "2/2 isolated passes" in r.stdout
    assert "suite-order re-run green" in r.stdout
    assert _kv(r.stdout, "RT_CALLS") == "3"


def test_flake_failing_again_in_suite_order_keeps_drift(tmp_path):
    """D-219: test A leaves state that breaks test B; B passes alone. The
    isolated passes alone would call it a flake — the same-order re-run
    fails B again, so it is an interaction defect and the suite stays red."""
    nodeid = "tests/test_flake.py::test_b"
    r = run_drive_drift(
        tmp_path, failing=nodeid, rt_outcomes="0:0:1",
        rt_failing_on_red=f"tests/test_other.py::test_x|{nodeid}",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"
    assert _kv(r.stdout, "FLAKE_NOTE") == ""
    assert f"suite-order re-run red again (repeated: {nodeid})" in r.stdout
    assert _kv(r.stdout, "FINAL_FAILING") == nodeid       # original evidence restored
    assert _kv(r.stdout, "RT_CALLS") == "3"


def test_flake_suite_order_rerun_red_on_other_nodes_keeps_drift(tmp_path):
    """A re-run that goes red on different nodes is more instability, not
    evidence of a flake: stay red and say the originals did not repeat."""
    r = run_drive_drift(
        tmp_path, failing="tests/test_flake.py::test_a", rt_outcomes="0:0:1",
        rt_failing_on_red="tests/test_other.py::test_x",
    )
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"
    assert "the same nodes did not repeat" in r.stdout
    assert _kv(r.stdout, "FLAKE_NOTE") == ""


def test_flake_suite_order_rerun_uses_the_verdict_scope(tmp_path):
    """The re-run repeats the verdict's own node-ids in their order, not a
    different scope (D-219)."""
    scope = "tests/test_delta.py::test_new tests/test_flake.py::test_a"
    r = run_drive_drift(
        tmp_path, failing="tests/test_flake.py::test_a", rt_outcomes="0:0:0",
        verdict_args=scope,
    )
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "0"
    assert _kv(r.stdout, "RT_LAST_ARGS") == scope


def test_verdict_block_records_the_scope_the_flake_rerun_repeats():
    """The verdict block must record its run scope where the triage reads it."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    verdict = source[source.index("# BEGIN D-112 verdict scope"):
                     source.index("# END D-112 verdict scope")]
    triage = source[source.index("# BEGIN D-77 flake triage"):
                    source.index("# END D-77 flake triage")]
    assert 'VERDICT_RUN_ARGS=(${VERDICT_IDS[@]+"${VERDICT_IDS[@]}"} ${DEP_IDS[@]+"${DEP_IDS[@]}"})' in verdict
    assert 'run_tests ${VERDICT_RUN_ARGS[@]+"${VERDICT_RUN_ARGS[@]}"}' in verdict
    assert 'run_tests ${VERDICT_RUN_ARGS[@]+"${VERDICT_RUN_ARGS[@]}"}' in triage
    assert 'SWBP_SKIP_TOLERATED_FILE="$VERDICT_SKIP_TOLERATED"' in triage


def test_flake_reproducing_twice_keeps_drift(tmp_path):
    """An unmapped failure that reproduces in both isolation runs is not
    mechanically demonstrated to be a flake. Keep the frozen suite red."""
    r = run_drive_drift(
        tmp_path, failing="tests/test_flake.py::test_a",
        rt_outcomes="1:1",   # both isolation retries fail
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"
    assert "0/2 isolated passes" in r.stdout
    assert _kv(r.stdout, "FLAKE_NOTE") == ""


def test_flake_one_isolated_pass_allows_flake_green(tmp_path):
    """The D-77 compromise: plan-unmapped plus at least one isolated pass
    provides mechanical flake evidence without demanding deterministic 2/2."""
    r = run_drive_drift(
        tmp_path, failing="tests/test_flake.py::test_a",
        rt_outcomes="1:0:0",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "0"
    assert "1/2 isolated passes" in r.stdout
    assert _kv(r.stdout, "FLAKE_NOTE").startswith("WARNING (D-77)")


def test_flake_recurring_threshold_keeps_suite_red_for_escalation(tmp_path):
    """Two prior accepted occurrences plus this isolated-pass occurrence hit
    the default threshold of three. The bypass closes and the existing drift
    ladder receives a red suite with explicit recurring-flake evidence."""
    nodeid = "tests/test_flake.py::test_a"
    for spec in ("1", "2"):
        recorded = _run_flake_ledger(
            tmp_path, "record", "--spec-version", spec,
            "--nodeid", nodeid, "--isolation-passes", "1",
        )
        assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    r = run_drive_drift(
        tmp_path, failing=nodeid, rt_outcomes="1:0:0",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"
    assert "recurring flake threshold reached" in r.stdout
    assert _kv(r.stdout, "FLAKE_NOTE") == ""


def test_flake_same_spec_rerun_does_not_reach_recurring_threshold(tmp_path):
    """Same-spec idempotency: re-recording the same spec versions for a nodeid
    does not increment the occurrence count toward the recurring threshold."""
    nodeid = "tests/test_flake.py::test_a"
    for spec in ("1", "2"):
        recorded = _run_flake_ledger(
            tmp_path, "record", "--spec-version", spec,
            "--nodeid", nodeid, "--isolation-passes", "1",
        )
        assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    r = run_drive_drift(
        tmp_path, failing=nodeid, rt_outcomes="1:0:0", frozen_v=2,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "0"
    assert _kv(r.stdout, "RECURRING_FLAKE") == "0"
    assert "recurring flake threshold reached" not in r.stdout


def test_recurring_flake_bypasses_em_and_routes_to_tpm_bundle():
    """Once history mechanically proves a chronic frozen-oracle defect, the
    shell packages it before the generic EM drift-consult branch."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    drift = source.index("drift_evidence=")
    recurring = source.index('if [ "$RECURRING_FLAKE" = "1" ]', drift)
    em_consult = source.index('consult_em "DRIFT"', recurring)
    block = source[recurring:em_consult]
    assert 'package_escalation "recurring-flake" "DRIFT"' in block
    assert "finalize_batch" in block


def test_flake_one_mapped_among_many_keeps_drift(tmp_path):
    """A single delta-mapped failing node — even alongside many unmapped
    ones — is never flake-green: the DRIFT path is preserved. Since D-268
    the nodes are re-run alone to name the failure, and the first one that
    fails again ends it, so real drift costs one extra run."""
    r = run_drive_drift(
        tmp_path,
        failing="tests/test_flake.py::test_a|tests/test_delta.py::test_new",
        rt_outcomes="1",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"    # DRIFT preserved
    assert _kv(r.stdout, "FLAKE_NOTE") == ""
    assert _kv(r.stdout, "RT_CALLS") == "1"          # reproduced alone: stop


def test_flake_mapped_node_is_never_green_even_when_every_rerun_passes(tmp_path):
    r = run_drive_drift(
        tmp_path,
        failing="tests/test_flake.py::test_a|tests/test_delta.py::test_new",
        rt_outcomes="0:0:0:0:0",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"
    assert _kv(r.stdout, "FLAKE_NOTE") == ""
    assert _kv(r.stdout, "FLAKE_RECORDS") == ""


def test_flake_collection_error_bypasses_the_whole_block(tmp_path):
    """A pytest collection error means we cannot even enumerate failures —
    treating it as a flake would silently swallow syntax breakage in the
    test suite. The block's guard bans COLLECTION_ERROR outright: the
    whole flake branch is skipped, DRIFT stands, no isolation runs fire."""
    r = run_drive_drift(
        tmp_path,
        failing="COLLECTION_ERROR (see .cache/test-report.json)",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"
    assert _kv(r.stdout, "FLAKE_NOTE") == ""
    assert _kv(r.stdout, "RT_CALLS") == "0"
    assert "WARNING (D-77)" not in r.stdout


def test_flake_budget_skip_keeps_drift_without_evidence(tmp_path):
    """If isolation cannot run, no mechanical flake evidence exists. Record
    the budget skip and keep the original frozen-suite failure red."""
    r = run_drive_drift(
        tmp_path,
        failing="tests/test_flake.py::test_a|tests/test_flake.py::test_b",
        rt_outcomes="",   # must not be consumed
        swbp_elapsed=2000, swbp_budget=1000,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"
    assert "isolation runs skipped — over SWBP_RUN_BUDGET" in r.stdout
    assert _kv(r.stdout, "RT_CALLS") == "0"
    assert _kv(r.stdout, "FLAKE_NOTE") == ""


def test_flake_failing_and_detail_survive_isolation_clobber(tmp_path):
    """The real run_tests clobbers FAILING/FAIL_DETAIL on every call. The
    block saves them before the isolation loop and restores after, so the
    downstream DRIFT/[success] paths see the original evidence. Without
    the restore, the DRIFT message would name only the LAST isolated
    node-id and its detail would be empty. This test enters the isolation
    loop (all unmapped) and asserts the restore fired."""
    r = run_drive_drift(
        tmp_path, failing="tests/test_flake.py::test_a",
        fail_detail="original detail preserved across isolation",
        rt_outcomes="0:0:0",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_FAILING") == "tests/test_flake.py::test_a"
    assert _kv(r.stdout, "FINAL_FAIL_DETAIL") == \
        "original detail preserved across isolation"


def test_flake_failing_and_detail_untouched_when_a_mapped_node_failed(tmp_path):
    """With a mapped node in the failure, the original FAILING/FAIL_DETAIL
    still arrive at the DRIFT handler unmodified. This is the symmetric pin
    to the all-carried case above: same guarantee, different code path."""
    r = run_drive_drift(
        tmp_path,
        failing="tests/test_flake.py::test_a|tests/test_delta.py::test_new",
        fail_detail="original detail",
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "FINAL_FAILING") == \
        "tests/test_flake.py::test_a|tests/test_delta.py::test_new"
    assert _kv(r.stdout, "FINAL_FAIL_DETAIL") == "original detail"


# --- D-112: verdict scope — milestone done = the delta's mapped tests --------
# The final verdict re-runs ONLY the union of plan-mapped node-ids (the
# dependent set); the full frozen suite is an on-demand regression check via
# --full-suite. Pinned here because this is what makes "a feature is judged
# by what it can touch" mechanical (CEO ruling 2026-08-06, DECISIONS D-112).

DRIVE_VERDICT = SCRIPTS / "selftest" / "drive-verdict.sh"

VERDICT_PLAN = {
    "version": 1,
    "erd_version": 1,
    "tasks": [
        {"id": "T1", "file": "src/a.py", "brief": "a", "depends_on": [],
         "contracts": [],
         "tests": ["tests/test_delta.py::test_a",
                   "tests/test_delta.py::test_shared"]},
        {"id": "T2", "file": "src/b.py", "brief": "b", "depends_on": ["T1"],
         "contracts": [],
         "tests": ["tests/test_delta.py::test_shared",
                   "tests/test_delta.py::test_b"]},
    ],
}


def run_drive_verdict(tmp_path, *, full_suite=0, rt_outcomes="0", plan=None):
    (tmp_path / "tasks").mkdir(exist_ok=True)
    (tmp_path / "tasks" / "plan.json").write_text(
        json.dumps(plan if plan is not None else VERDICT_PLAN))
    env = {**os.environ,
           "FULL_SUITE_CHECK": str(full_suite),
           "RT_OUTCOMES": rt_outcomes}
    return subprocess.run(
        ["bash", str(DRIVE_VERDICT), str(tmp_path)],
        capture_output=True, text=True, env=env,
    )


def test_verdict_default_runs_only_mapped_union(tmp_path):
    """Milestone verdict = the delta's dependent set: the plan-mapped union,
    deduplicated, in task order — never the whole suite."""
    r = run_drive_verdict(tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "RT_CALLS") == "1"
    assert _kv(r.stdout, "RT_ARGS") == (
        "tests/test_delta.py::test_a tests/test_delta.py::test_shared "
        "tests/test_delta.py::test_b")
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "0"


def test_verdict_full_suite_check_runs_whole_suite(tmp_path):
    """--full-suite keeps the pre-D-112 scope as an on-demand regression
    check: run_tests is invoked with no args (the whole tests/ tree)."""
    r = run_drive_verdict(tmp_path, full_suite=1)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "RT_CALLS") == "1"
    assert _kv(r.stdout, "RT_ARGS") == ""
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "0"


def test_verdict_no_mapped_tests_runs_nothing_and_greens(tmp_path):
    """A milestone whose plan maps zero tests (smoke-only tasks) skips the
    verdict run: per-task acceptance is the verdict — never a vacuous full
    suite run, never a false red from an unset TESTS_RC."""
    r = run_drive_verdict(tmp_path, plan={
        "version": 1, "erd_version": 1,
        "tasks": [{"id": "T1", "file": "src/a.py", "brief": "a",
                   "depends_on": [], "contracts": [], "tests": []}]})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "RT_CALLS") == "0"
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "0"


def test_verdict_mapped_failure_stays_red_without_flake_triage(tmp_path):
    """A red verdict in mapped scope is drift by definition (every node was
    accepted per-task): exactly one run, no D-77 isolation retries, and
    TESTS_RC stays 1 for the downstream DRIFT path."""
    r = run_drive_verdict(tmp_path, rt_outcomes="1")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _kv(r.stdout, "RT_CALLS") == "1"
    assert _kv(r.stdout, "FINAL_TESTS_RC") == "1"


def test_verdict_banners_are_scope_aware():
    """The success and drift banners must not claim the 'full frozen suite'
    in mapped scope — the milestone verdict is the mapped set (D-112), and
    only the on-demand --full-suite mode keeps the old claim."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    banner_start = source.rindex('if [ "$TESTS_RC" -eq 0 ]; then')
    # M2b criterion 4: teardown moved into finalize_success (called at the end
    # of this block); slice the banner region up to that call.
    banner = source[banner_start:source.index('finalize_success', banner_start)]
    assert '"  ALL FROZEN TESTS PASS — feature done"' in banner
    assert '"  ALL DELTA-MAPPED TESTS PASS — feature done"' in banner
    assert '"  PER-TASK ACCEPTANCE PASSED — feature done"' in banner
    drift = source[source.index("# tasks green but the verdict red"):
                   source.index('consult_em "DRIFT"')]
    assert "delta-mapped verdict run is red" in drift
    assert "full-suite regression check is red" in drift


# --- check_ci_health: D-85, the external verdict -----------------------------
# CI is the only check running outside this pipeline's own gates, so it is the
# only thing that catches what the gates structurally cannot (types, lint,
# packaging). Nothing consumed its verdict until D-85: testchat ran RED for 7
# days / 46 runs on one mypy error and shipped `[success] spec v56` during the
# blackout (2026-07-24). These tests pin the verdict mapping, which is the part
# of a CI-health gate that goes wrong: green passes, red halts, and every
# "cannot tell" path says INCONCLUSIVE and proceeds rather than implying green
# (Rule 4 / Rule 6 — an unobtainable answer is not a passing answer).

DRIVE_CI = SCRIPTS / "selftest" / "drive-ci.sh"


def run_drive_ci(tmp_path, *, runs=None, gh_rc=0, no_gh=False,
                 no_remote=False, detached=False, env=None):
    if runs is not None:
        (tmp_path / "gh-output").write_text(json.dumps(runs))
    if gh_rc:
        (tmp_path / "gh-rc").write_text(str(gh_rc))
    for flag, on in (("no-gh", no_gh), ("no-remote", no_remote),
                     ("detached", detached)):
        if on:
            (tmp_path / flag).touch()
    return subprocess.run(
        ["bash", str(DRIVE_CI), str(tmp_path)],
        capture_output=True, text=True, env={**os.environ, **(env or {})},
    )


def _run(name, conclusion, status="completed"):
    return {"workflowName": name, "conclusion": conclusion, "status": status}


def test_ci_green_passes(tmp_path):
    r = run_drive_ci(tmp_path, runs=[_run("CI", "success")])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "RC=0" in r.stdout
    assert "green" in r.stdout


def test_ci_red_halts_the_run(tmp_path):
    """THE pin. A completed failing workflow must die before any model call —
    pre-D-85 behavior was to proceed, which is how a [success] shipped on a
    red build for seven days."""
    r = run_drive_ci(tmp_path, runs=[_run("CI", "failure")])
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "RC=" not in r.stdout          # die fired; the caller never resumed
    assert "CI is RED" in r.stderr
    assert "SWBP_SKIP_CI_CHECK=1" in r.stderr   # the escape hatch is named


def test_ci_red_not_masked_by_newer_green_sibling_workflow(tmp_path):
    """gh returns newest-first across ALL workflows. Checking only the single
    newest run would let a green sibling workflow (which runs on every push and
    finishes in ~8s) mask a red CI — precisely the blackout D-85 exists to
    prevent. The newest run of EACH workflow is what counts."""
    r = run_drive_ci(tmp_path, runs=[
        _run("check-drift", "success"),   # newer, green
        _run("CI", "failure"),            # older, red — must still halt
    ])
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "CI is RED" in r.stderr
    assert "CI" in r.stderr


def test_ci_stale_red_superseded_by_newer_green_same_workflow(tmp_path):
    """The converse: a workflow that failed and was then re-run green is
    green. Only the newest run per workflow is consulted, so an old red must
    not halt a fixed build."""
    r = run_drive_ci(tmp_path, runs=[
        _run("CI", "success"),   # newest
        _run("CI", "failure"),   # the earlier failure, already fixed
    ])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "RC=0" in r.stdout


def test_ci_pending_is_not_a_failure(tmp_path):
    """A run still in flight is unknown, not red — halting on it would block
    every push-then-run sequence."""
    r = run_drive_ci(tmp_path, runs=[_run("CI", None, status="in_progress")])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "in flight" in r.stdout


def test_ci_no_runs_yet_proceeds(tmp_path):
    r = run_drive_ci(tmp_path, runs=[])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "no CI runs" in r.stdout


def test_ci_no_remote_skips(tmp_path):
    """The 2026-07-14 meta-rule: a gate that lives only in CI does not exist
    until a remote does. A child with no remote must not be blocked."""
    r = run_drive_ci(tmp_path, no_remote=True, runs=[_run("CI", "failure")])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "no 'origin' remote" in r.stdout


def test_ci_missing_gh_is_inconclusive_not_green(tmp_path):
    """Rule 4: a check that did not run must SAY so. The wording must not
    imply the build is green."""
    r = run_drive_ci(tmp_path, no_gh=True)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "INCONCLUSIVE" in r.stdout
    assert "not installed" in r.stdout
    assert "green" not in r.stdout


def test_ci_gh_failure_is_inconclusive_not_green(tmp_path):
    """Unauthenticated / offline gh exits nonzero and writes its complaint to
    stderr, leaving stdout EMPTY — so no runs are supplied here. (Scripting a
    failing gh that also emits valid JSON on stdout is not a real state; the
    function would then have real data and rightly act on it.) Same contract:
    inconclusive and proceed, never a silent pass presented as green."""
    r = run_drive_ci(tmp_path, gh_rc=1)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "INCONCLUSIVE" in r.stdout
    assert "green" not in r.stdout


@pytest.mark.parametrize("conclusion", ["timed_out", "startup_failure"])
def test_ci_that_did_not_finish_its_checks_is_red(tmp_path, conclusion):
    r = run_drive_ci(tmp_path, runs=[_run("CI", conclusion)])
    assert r.returncode != 0 and "CI is RED" in r.stderr, (r.stdout, r.stderr)


def test_ci_a_cancelled_run_does_not_hide_the_red_one_before_it(tmp_path):
    r = run_drive_ci(tmp_path, runs=[_run("CI", "cancelled"), _run("CI", "failure")])
    assert r.returncode != 0 and "CI is RED" in r.stderr, (r.stdout, r.stderr)


@pytest.mark.parametrize("contained,rc", [(True, 1), (False, 0)])
def test_ci_new_branch_answers_for_the_default_branch_it_contains(tmp_path, contained, rc):
    """D-298: CI never ran on a new branch, so its red base went unnoticed. A
    red commit the branch does not contain is not its problem."""
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path,
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    git("checkout", "-q", "-b", "elsewhere")
    git("commit", "-q", "--allow-empty", "-m", "not in the new branch")
    red = git("rev-parse", "main" if contained else "elsewhere")
    git("update-ref", "refs/remotes/origin/main", red)
    git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git("checkout", "-q", "-b", "feature", "main")
    (tmp_path / "gh-output-feature").write_text("[]")
    r = run_drive_ci(tmp_path, runs=[{**_run("CI", "failure"), "headSha": red}])
    assert r.returncode == rc, (r.stdout, r.stderr)
    assert ("CI is RED on branch 'main'" in r.stderr) == contained


def test_ci_override_skips_even_a_red_build(tmp_path):
    """Running the pipeline is often exactly how a red CI gets fixed; a gate
    with no override there is a deadlock, not a safeguard."""
    r = run_drive_ci(tmp_path, runs=[_run("CI", "failure")],
                     env={"SWBP_SKIP_CI_CHECK": "1"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "SKIPPED" in r.stdout
    assert "RC=0" in r.stdout


# --- refreeze oracle confinement --------------------------------------------
# Collection is confined to tests/, staged files are content-classified, and
# generated tests execute only through the Linux sandbox. The fixture uses a
# local sandbox adapter so this behavior stays testable without containers;
# production has no host fallback.


@pytest.fixture()
def freezable_repo(tmp_path):
    """A repo complete enough for refreeze.sh to run the FULL apply path:
    a prior freeze v1 (VERSION, contracts, node-ids, manifest), one carried
    test, and staging holding one new test file. The staged test is
    parametrized AND trivially passing on purpose: AST sees one id where
    pytest collection expands two (the collection pin), and D-75 must run
    it and fire the already-passing warning (the red-check pin)."""
    approved = tmp_path / "scripts" / ".approved"
    (approved / "incoming" / "tests").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    # Real children gitignore the staging dir (vortex did NOT — that gap let
    # staged artifacts ride `git add -A` into the v1 freeze commit). The
    # fixture mirrors a correct child; the unignored case has its own test.
    (tmp_path / ".gitignore").write_text("scripts/.approved/incoming/\n")
    for name in (
        "git-provenance.sh",
        "refreeze.sh", "test-verdict.py",
        "refreeze_delta.py",
        "contracts-merge.py",
        "check-prd-additive.py",
        "check-test-surface.py", "check-ui-tests.py",
        "spec_artifacts.py",
        "check-spec-delta.py",
        "check-ac-postconditions.py",
        "check-test-direction.py",
        "validate-plan.py", "source_paths.py", "instruction_checks.py", "finished_code.py", "guidance_audit.py", "role_exceptions.py", "repair_history.py",
        "catch-ledger.py", "lint-changed.py",
    ):
        target = tmp_path / "scripts" / name
        target.write_bytes((SCRIPTS / name).read_bytes())
        if name.endswith(".sh"):
            target.chmod(0o755)
    schemas = tmp_path / "scripts" / "schemas"
    schemas.mkdir()
    (schemas / "contracts.schema.json").write_bytes(
        (SCRIPTS / "schemas" / "contracts.schema.json").read_bytes())
    sandbox = tmp_path / "scripts" / "sandbox-run.sh"
    sandbox.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"export PYTHONPATH='{SCRIPTS / 'pytest_plugins'}'\n"   # as the real sandbox does
        "while [ \"$#\" -gt 0 ]; do\n"
        "  case \"$1\" in --rw) shift 2 ;; --) shift; break ;; *) break ;; esac\n"
        "done\n"
        "exec \"$@\"\n"
    )
    sandbox.chmod(0o755)
    (approved / "VERSION").write_text("1\n")
    (approved / "contracts.json").write_text(json.dumps({
        "files": ["src/app.py"], "entry_points": [], "routes": [],
        "schemas": [], "errors": [], "erd_version": 1,
    }))
    (tmp_path / "tests" / "test_carried.py").write_text(
        "def test_carried():\n    assert True\n")
    (approved / "test-nodeids").write_text(
        "tests/test_carried.py::test_carried\n")
    # regenerated by refreeze; any content satisfies the pre-apply phase
    (approved / "frozen-manifest").write_text("")
    (approved / "ERD-DELTA.md").write_text("# Previous milestone\n")
    (approved / "incoming" / "tests" / "test_delta.py").write_text(
        "import pytest\n"
        "\n"
        "\n"
        '@pytest.mark.parametrize("x", ["a", "b"])\n'
        "def test_param(x):\n"
        "    assert True\n"
    )
    (approved / "incoming" / "ERD-DELTA.md").write_text(VALID_ERD_DELTA)
    _init_git(tmp_path)
    # refreeze's own `git commit -m "[refreeze vN]"` needs repo identity
    subprocess.run(["git", "config", "user.email", "t@t"],
                   cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"],
                   cwd=tmp_path, check=True)
    return tmp_path


def _run_refreeze_install(repo):
    """Auto install: every mechanical preflight green → the freeze applies
    (D-95). D-121 removed the --approve (D-42 hash-bound) and --interactive
    human-approval paths entirely, so the plain invocation is the only
    non-interactive way through the apply path."""
    return subprocess.run(
        ["bash", "scripts/refreeze.sh", "scripts/.approved/incoming"],
        cwd=repo, capture_output=True, text=True,
    )


def test_refreeze_diff_accepts_import_widened_unpinned_siblings(freezable_repo):
    """Shared-setup siblings ride the verdict without an owner."""
    repo = freezable_repo
    carried = repo / "tests" / "test_carried.py"
    body = "".join(f"def test_{n}():\n    assert True\n\n\n"
                   for n in ("carried", "sib_a", "sib_b"))
    carried.write_text("LIMIT = 1\n\n\n" + body)
    (repo / "scripts/.approved/test-nodeids").write_text("".join(
        f"tests/test_carried.py::test_{n}\n" for n in ("carried", "sib_a", "sib_b")))
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "carried siblings"], cwd=repo, check=True)
    staged = repo / "scripts/.approved/incoming/tests/test_carried.py"
    staged.write_text("LIMIT = 2\n\n\n" + body.replace(
        "assert True", "assert 1 == 1", 1))
    erd = repo / "scripts/.approved/incoming/ERD-DELTA.md"
    erd.write_text(erd.read_text() + "* `tests/test_carried.py::test_carried`\n"
                   "    -> `src/app.py`\n")
    r = subprocess.run(
        ["bash", "scripts/refreeze.sh", "--diff", "scripts/.approved/incoming"],
        cwd=repo, capture_output=True, text=True)
    combined = r.stdout + r.stderr
    assert "PREVIEW ONLY — nothing was applied" in combined, combined
    warned = [ln for ln in r.stderr.splitlines()
              if ln.startswith("WARNING: synthesis ownership:")]
    assert warned == [], combined


@pytest.mark.parametrize("per_file_collects", [True, False])
def test_refreeze_recovers_cases_when_suite_collection_fails(freezable_repo, per_file_collects):
    repo = freezable_repo
    approved = repo / "scripts/.approved"
    file = "tests/test_carried.py"
    family = file + "::test_carried"
    original = "import pytest\n\n\n@pytest.mark.parametrize('x', [1, 2])\ndef test_carried(x):\n    assert x\n"
    (repo / file).write_text(original)
    (approved / "test-nodeids").write_text(f"{family}[1]\n{family}[2]\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "existing cases"], cwd=repo, check=True)
    (approved / "incoming" / file).write_text("# revised comment\n" + original)
    sandbox = repo / "scripts/sandbox-run.sh"
    stub = sandbox.read_text()
    stub = stub.replace('exec "$@"', 'if [[ "$*" == *"--collect-only"* ]]; then\n'
                        '  if [[ "$2" == "tests/" ]]; then echo "tests/fake.py::partial"; exit 2; fi\n'
                        + ('' if per_file_collects else '  exit 2\n')
                        + 'fi\nexec "$@"')
    sandbox.write_text(stub)
    result = _run_refreeze_install(repo)
    assert result.returncode == 0, result.stdout + result.stderr
    delta = json.loads((approved / "DELTA-v2.json").read_text())
    assert delta["retired_tests"] == []
    assert delta["unconfirmed_cases"] == ([] if per_file_collects else [family + "[1]", family + "[2]"])
    assert "tests/fake.py" not in (approved / "test-nodeids").read_text()


@pytest.mark.parametrize("stage_contracts", [True, False])
def test_refreeze_pin_gate_reads_standing_pins(freezable_repo, stage_contracts):
    """D-134 backlog (vortex v49 review): refreeze passed only the STAGED
    contracts to the pin gate, so a modified test whose pin lives in the
    standing contracts (carried under D-136) was reported unpinned. The gate
    now reads the merged contracts, or the standing file when none are
    staged, as D-224's preview does."""
    repo = freezable_repo
    approved = repo / "scripts" / ".approved"
    standing = json.loads((approved / "contracts.json").read_text())
    standing["test_mapping"] = {
        "tests/test_carried.py::test_carried": "src/app.py"}
    (approved / "contracts.json").write_text(json.dumps(standing))
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "standing pin"], cwd=repo, check=True)
    (approved / "incoming" / "tests" / "test_carried.py").write_text(
        "def test_carried():\n    assert 1 == 1\n")
    if stage_contracts:
        (approved / "incoming" / "contracts.json").write_text(json.dumps({
            "files": ["src/app.py"], "changed_files": ["src/app.py"],
            "entry_points": [], "erd_version": 2}))
    r = _run_refreeze_diff(repo)
    combined = r.stdout + r.stderr
    assert "PIN GATE FAIL" not in combined, combined
    assert "owning-file pin gate rejected" not in combined, combined


def test_refreeze_collection_is_sandboxed_and_confined(freezable_repo):
    """Parametrized ids expand in the sandbox, while a test-shaped archive
    outside tests/ can never enter the frozen oracle."""
    decoy = freezable_repo / "project-trail" / "old" / "tests"
    decoy.mkdir(parents=True)
    (decoy / "test_decoy.py").write_text(
        "def test_must_not_be_collected():\n    assert True\n")
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "via sandbox" in r.stdout, r.stdout
    frozen = (freezable_repo / "scripts" / ".approved" / "test-nodeids").read_text()
    assert "tests/test_delta.py::test_param[a]" in frozen, frozen
    assert "tests/test_delta.py::test_param[b]" in frozen, frozen
    assert "test_must_not_be_collected" not in frozen, frozen


def test_refreeze_redcheck_runs_only_in_sandbox(freezable_repo):
    """The red check is conclusive through the sandbox and has no host arm."""
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "red-check ran via: sandbox" in r.stdout, r.stdout
    assert "INCONCLUSIVE" not in r.stdout, r.stdout
    assert "ALREADY PASS" in r.stdout, r.stdout
    assert "test_param" in r.stdout, r.stdout


def _stage_contracts_smoke(repo, cmd):
    """Stage a contracts change (v2) adding one smoke check; returns the
    approve-path result for the staged freeze. src/app.py exists with a
    pre-existing symbol, mirroring the M35 shape (a file in the inventory
    whose current content must NOT satisfy the check)."""
    approved = repo / "scripts" / ".approved"
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text(
        "def preexisting():\n    pass\n")
    contracts = json.loads((approved / "contracts.json").read_text())
    contracts["erd_version"] = 2
    contracts["smoke_checks"] = {"src/app.py": cmd}
    contracts["changed_files"] = []
    (approved / "incoming" / "contracts.json").write_text(
        json.dumps(contracts))
    return _run_refreeze_install(repo)


def test_refreeze_smoke_check_must_be_red_on_unchanged_tree(freezable_repo):
    """M35 correction: a staged smoke check that PASSES on the
    pre-implementation tree gates nothing — a task could be accepted with
    zero evidence (the app.js webToggle/pollStatus/queueRender check). The
    freeze must fail. The staged delta test is genuinely red (assert False)
    so the D-75 already-implemented exemption cannot mask the defect."""
    incoming = freezable_repo / "scripts" / ".approved" / "incoming" / "tests"
    (incoming / "test_delta.py").write_text(
        "def test_red_probe():\n    assert False\n")
    (freezable_repo / "scripts" / ".approved" / "incoming"
     / "ERD-DELTA.md").write_text(VALID_ERD_DELTA + _PIN_ROW("test_red_probe"))
    r = _stage_contracts_smoke(
        freezable_repo,
        "grep -q 'def preexisting' src/app.py")
    assert r.returncode != 0, r.stdout
    assert "gates nothing" in r.stderr, r.stderr
    assert "NOT RED" in r.stdout, r.stdout


def test_refreeze_post_apply_failure_rolls_back_lane(freezable_repo):
    """D-151 extension: the M35 smoke red-check runs AFTER the apply has
    copied contracts/tests into the frozen lane — a die there used to leave
    the lane half-applied (the Vortex first-freeze incident). Every
    post-apply failure must restore tests/ and scripts/.approved/ to HEAD:
    VERSION unchanged, no DELTA-v2.json, no new test installed, tracked lane
    clean. The staging dir survives for retry."""
    incoming = freezable_repo / "scripts" / ".approved" / "incoming"
    (incoming / "tests" / "test_delta.py").write_text(
        "def test_red_probe():\n    assert False\n")
    (incoming / "ERD-DELTA.md").write_text(
        VALID_ERD_DELTA + _PIN_ROW("test_red_probe"))
    approved = freezable_repo / "scripts" / ".approved"
    before_version = (approved / "VERSION").read_text()
    r = _stage_contracts_smoke(
        freezable_repo,
        "grep -q 'def preexisting' src/app.py")   # passes -> post-apply die
    assert r.returncode != 0, r.stdout
    assert "rolling back the applied freeze" in r.stderr, r.stderr
    # Lane restored to HEAD:
    assert (approved / "VERSION").read_text() == before_version
    assert not (approved / "DELTA-v2.json").exists()
    assert not (freezable_repo / "tests" / "test_delta.py").exists()
    contracts = json.loads((approved / "contracts.json").read_text())
    assert "smoke_checks" not in contracts
    assert "test_red_probe" not in (approved / "test-nodeids").read_text()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no",
         "--", "tests/", "scripts/.approved/",
         ":(exclude)scripts/.approved/incoming"],
        cwd=freezable_repo, capture_output=True, text=True)
    assert dirty.stdout.strip() == "", dirty.stdout
    # Staging preserved for retry:
    assert (incoming / "contracts.json").is_file()


def test_refreeze_untracked_lane_file_blocks_before_apply(freezable_repo):
    """Rollback may git-clean files created by the failed apply, so the
    pre-apply clean-lane guard must reject an operator's pre-existing
    untracked file outside incoming/ rather than deleting it as collateral.
    """
    note = freezable_repo / "scripts" / ".approved" / "operator-note.txt"
    note.write_text("preserve me\n")
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode != 0, r.stdout
    assert "frozen lane is dirty before apply" in r.stderr, r.stderr
    assert note.read_text() == "preserve me\n"
    assert not (freezable_repo / "tests" / "test_delta.py").exists()


def test_refreeze_smoke_check_red_on_unchanged_tree_passes(freezable_repo):
    """A smoke check that fails on the pre-implementation tree (the file it
    probes does not exist yet) is a real gate — the freeze proceeds."""
    r = _stage_contracts_smoke(
        freezable_repo,
        "grep -q 'def not_implemented_yet' src/app.py")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "red as expected" in r.stdout, r.stdout


# --- first freeze, v0 -> v1 (end-to-end) --------------------------------------
# A brand-new child has no scripts/.approved/VERSION, contracts.json, or
# test-nodeids. The M35 smoke red-check consumed the pre-apply old-contracts
# snapshot unconditionally — but at v0 that snapshot is never created (there
# is nothing to snapshot), so the FIRST freeze of any project crashed with
# FileNotFoundError after the apply had already mutated the frozen lane.

def _install_refreeze_scripts(repo):
    """Copy the scripts a full refreeze apply path needs into a fixture repo,
    plus the passthrough sandbox adapter (no containers in selftests)."""
    for name in (
        "git-provenance.sh",
        "refreeze.sh", "test-verdict.py",
        "refreeze_delta.py",
        "contracts-merge.py",
        "check-prd-additive.py",
        "check-test-surface.py", "check-ui-tests.py",
        "spec_artifacts.py",
        "check-spec-delta.py",
        "check-ac-postconditions.py",
        "check-test-direction.py",
        "validate-plan.py", "source_paths.py", "instruction_checks.py", "finished_code.py", "guidance_audit.py", "role_exceptions.py", "repair_history.py", "lint-changed.py",
    ):
        target = repo / "scripts" / name
        target.write_bytes((SCRIPTS / name).read_bytes())
        if name.endswith(".sh"):
            target.chmod(0o755)
    schemas = repo / "scripts" / "schemas"
    schemas.mkdir(exist_ok=True)
    (schemas / "contracts.schema.json").write_bytes(
        (SCRIPTS / "schemas" / "contracts.schema.json").read_bytes())
    sandbox = repo / "scripts" / "sandbox-run.sh"
    sandbox.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"export PYTHONPATH='{SCRIPTS / 'pytest_plugins'}'\n"   # as the real sandbox does
        "while [ \"$#\" -gt 0 ]; do\n"
        "  case \"$1\" in --rw) shift 2 ;; --) shift; break ;; *) break ;; esac\n"
        "done\n"
        "exec \"$@\"\n"
    )
    sandbox.chmod(0o755)


@pytest.fixture()
def greenfield_repo(tmp_path):
    """A brand-new child at v0: complete first-freeze staging (PRD, ERD,
    contracts with one smoke check, one genuinely-red test), NO standing
    frozen state whatsoever."""
    approved = tmp_path / "scripts" / ".approved"
    (approved / "incoming" / "tests").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    _install_refreeze_scripts(tmp_path)
    (approved / "incoming" / "PRD.md").write_text(
        "# PRD\nAC-1: the app exists and its symbol appears.\n")
    (approved / "incoming" / "ERD.md").write_text(
        "# ERD\nsrc/app.py holds the application.\n")
    (approved / "incoming" / "contracts.json").write_text(json.dumps({
        "files": ["src/app.py"],
        "changed_files": ["src/app.py"],
        "entry_points": ["src.app:app"],
        "routes": [], "schemas": [], "errors": [],
        "erd_version": 1,
        # Red by construction: the probed symbol does not exist yet.
        "smoke_checks": {"src/app.py":
                         "grep -q 'def not_implemented_yet' src/app.py"},
        "test_mapping": {"tests/test_delta.py::test_first": "src/app.py"},
    }))
    (approved / "incoming" / "tests" / "test_delta.py").write_text(
        "def test_first():\n    assert False\n")
    (tmp_path / ".gitignore").write_text("scripts/.approved/incoming/\n")
    _init_git(tmp_path)
    return tmp_path


def test_refreeze_rejects_unignored_staging_dir(greenfield_repo):
    """The staging dir must be gitignored before any freeze work happens:
    the lane checks and freeze commits exclude it by name, so an unignored
    staging dir leaks staged artifacts into the [refreeze] commit (vortex's
    v1 incident) and dirties every downstream clean-tree preflight. The
    guard fires on the dir itself, before any staged content is read, and
    nothing is applied. Once ignored, the same invocation gets past it."""
    (greenfield_repo / ".gitignore").unlink()
    r = _run_refreeze_install(greenfield_repo)
    assert r.returncode != 0, r.stdout
    assert "not gitignored" in r.stderr, r.stderr
    assert not (greenfield_repo / "scripts" / ".approved" / "VERSION").exists()
    # Positive control: ignoring it lets the run proceed past this gate.
    # Recreating the tracked file with its original bytes leaves the tree
    # clean — check-ignore reads the worktree, no commit is needed.
    (greenfield_repo / ".gitignore").write_text(
        "scripts/.approved/incoming/\n")
    r2 = _run_refreeze_install(greenfield_repo)
    assert "not gitignored" not in r2.stderr, r2.stderr
    assert r2.returncode == 0, (r2.stdout, r2.stderr)


def test_first_freeze_v0_to_v1_succeeds(greenfield_repo):
    """The very first freeze of a project must go through end to end: there
    are no standing contracts to diff against, and the M35 smoke red-check
    must treat missing prior contracts as {} (every staged check is new),
    never crash on the absent pre-apply snapshot. Its whole-project ERD must
    also become the immutable v1 instruction snapshot, so the active-range
    planner can consume a clean v1 freeze without requiring duplicate TPM
    staging. Pre-fix the freeze died on missing old contracts; after that was
    repaired, planning died on the missing ERD-DELTA-v1.md snapshot."""
    r = _run_refreeze_install(greenfield_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "smoke red-check" in r.stdout, r.stdout
    assert "red as expected" in r.stdout, r.stdout
    assert "FileNotFoundError" not in r.stderr, r.stderr
    approved = greenfield_repo / "scripts" / ".approved"
    assert (approved / "VERSION").read_text().strip() == "1"
    delta = json.loads((approved / "DELTA-v1.json").read_text())
    assert any("test_first" in n for n in delta["changed_tests"]), delta
    assert not (approved / "ERD-DELTA.md").exists(), (
        "v1 still must not require or invent a mutable milestone delta")
    assert (approved / "ERD-DELTA-v1.md").read_text() == \
        (approved / "ERD.md").read_text()
    manifest = (approved / "frozen-manifest").read_text()
    assert "scripts/.approved/ERD-DELTA-v1.md" in manifest, manifest
    active = subprocess.run(
        [sys.executable, "scripts/validate-plan.py", "--active-erd-context",
         "scripts/.approved/DELTA-v1.json"],
        cwd=greenfield_repo, capture_output=True, text=True,
    )
    assert active.returncode == 0, (active.stdout, active.stderr)
    assert active.stdout.startswith("## Active freeze instructions — v1\n")
    # The ERD body stays byte-for-byte present; the machine-computed
    # changed-contracts section (D-173) now closes the packet, so the body
    # is no longer the final bytes.
    assert (approved / "ERD.md").read_text() in active.stdout
    assert "## Changed contracts (machine-computed from the active DELTA range)" \
        in active.stdout
    assert "`src.app:app`" in active.stdout
    assert "Claim rule:" in active.stdout


def test_refreeze_identical_staged_test_does_not_widen_delta(freezable_repo):
    """A byte-identical carried test in a whole-suite return is not changed."""
    incoming = freezable_repo / "scripts" / ".approved" / "incoming" / "tests"
    (incoming / "test_carried.py").write_bytes(
        (freezable_repo / "tests" / "test_carried.py").read_bytes())
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    delta = json.loads((freezable_repo / "scripts" / ".approved"
                        / "DELTA-v2.json").read_text())
    assert not any("test_carried" in node for node in delta["changed_tests"])


def test_refreeze_ui_change_reaches_delta(freezable_repo):
    """A changed `ui` contract entry lands its id in changed_contract_ids.
    Pre-fix the delta walk visited only entry_points/routes/schemas/errors
    (testchat M31 break-log finding #5; noted orthogonal in D-86 alt (b)),
    so a ui-only freeze carried an empty contract delta — silently pre-D-86,
    then as a false D-86 halt — and cmd_affected could not invalidate tasks
    referencing the changed ui id."""
    # first freezable_repo test to stage contracts.json — that path also
    # runs the D-78 spec preflight, so the fixture needs its gate script
    vp = freezable_repo / "scripts" / "validate-plan.py"
    vp.write_bytes((SCRIPTS / "validate-plan.py").read_bytes())
    incoming = freezable_repo / "scripts" / ".approved" / "incoming"
    (incoming / "contracts.json").write_text(json.dumps({
        "files": ["src/app.py"], "entry_points": [], "routes": [],
        "schemas": [], "errors": [], "erd_version": 2,
        "ui": [{"id": "ui:new-badge", "testid": "new-badge",
                "description": "status badge"}],
    }))
    (freezable_repo / "src").mkdir(exist_ok=True)     # an app that already had a page (D-315)
    (freezable_repo / "src" / "ui.py").write_text('PAGE = "<html></html>"\n')
    subprocess.run(["git", "add", "src"], cwd=freezable_repo, check=True)
    subprocess.run(["git", "commit", "-qm", "page"], cwd=freezable_repo, check=True)
    # D-300, end to end: the control has no browser test, so nothing is applied.
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 1 and "control `new-badge`: no browser test uses it" in r.stderr, r.stderr
    assert not (freezable_repo / "scripts/.approved/DELTA-v2.json").exists()
    delta_doc = incoming / "ERD-DELTA.md"
    delta_doc.write_text((delta_doc.read_text() if delta_doc.exists() else "")
                         + "\nmanual-only: `new-badge` - the colour of the badge\n")
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "new-badge is left to a person, not to a test: the colour of the badge" in r.stdout
    delta = json.loads((freezable_repo / "scripts" / ".approved"
                        / "DELTA-v2.json").read_text())
    assert "ui:new-badge" in delta["changed_contract_ids"], delta
    assert delta["inventory_files"] == ["src/app.py"], delta


# --- D-136: staged contracts merge + PRD additive guard ----------------------
# contracts.json enters refreeze as a staged merge artifact (only changed/new
# id-array entries), reconstructed onto the standing file by contracts-merge.py
# and proved to touch nothing it did not name. D-137 adds explicit removals
# while omission remains carry. Unit pins cover the producer contract; the
# end-to-end pins arm it inside the real refreeze path (Rule 6: a fixture-green
# producer and a suite-armed gate are separate claims).

_MERGE_STANDING = {
    "erd_version": 1, "files": ["src/app.py"],
    "entry_points": ["src.app:app"],
    "routes": [
        {"id": "route:GET /a", "method": "GET", "path": "/a",
         "file": "src/app.py"},
        {"id": "route:GET /b", "method": "GET", "path": "/b",
         "file": "src/app.py"}],
    "ui": [
        {"id": "ui:x", "testid": "x", "description": "X"},
        {"id": "ui:y", "testid": "y", "description": "Y"}],
}


def _run_merge(tmp_path, standing, staged):
    (tmp_path / "standing.json").write_text(json.dumps(standing))
    (tmp_path / "staged.json").write_text(json.dumps(staged))
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "contracts-merge.py"),
         str(tmp_path / "standing.json"), str(tmp_path / "staged.json")],
        capture_output=True, text=True,
    )


def test_contracts_merge_clean_preserves_carried(tmp_path):
    """A delta naming two ids (one changed, one new) merges; every entry it
    does NOT name stays byte-identical to standing — the untouched-remainder
    checksum (D-136), the 15-routes/46-UI-carried-intact property in miniature."""
    staged = {
        "erd_version": 2, "files": ["src/app.py"], "entry_points": [],
        "routes": [
            {"id": "route:GET /a", "method": "GET", "path": "/a",
             "file": "src/api/v2.py"},                       # changed
            {"id": "route:GET /c", "method": "GET", "path": "/c",
             "file": "src/app.py"}],                         # new
    }
    r = _run_merge(tmp_path, _MERGE_STANDING, staged)
    assert r.returncode == 0, (r.stdout, r.stderr)
    merged = json.loads(r.stdout)
    assert [e["id"] for e in merged["routes"]] == [
        "route:GET /a", "route:GET /b", "route:GET /c"], merged
    assert merged["routes"][0]["file"] == "src/api/v2.py"   # /a updated
    assert merged["routes"][1] == _MERGE_STANDING["routes"][1]  # /b carried
    assert merged["ui"] == _MERGE_STANDING["ui"]            # ui omitted -> carried
    assert merged["entry_points"] == ["src.app:app"]        # unioned onto standing


def test_contracts_merge_touched_unchanged_fails_closed(tmp_path):
    """A staged entry byte-identical to standing changed nothing — the delta
    must carry only genuine changes, so it fails closed with the id named."""
    staged = {
        "erd_version": 2, "files": ["src/app.py"], "entry_points": [],
        "routes": [
            {"id": "route:GET /b", "method": "GET", "path": "/b",
             "file": "src/app.py"}],                         # == standing /b
    }
    r = _run_merge(tmp_path, _MERGE_STANDING, staged)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "route:GET /b" in r.stderr, r.stderr
    assert "byte-identical" in r.stderr, r.stderr


def test_contracts_merge_carry_only_zero_churn(tmp_path):
    """An empty changed set (the delta stages no id-array entries) merges to
    zero churn: every carried array is byte-identical to standing."""
    staged = {"erd_version": 2, "files": ["src/app.py"], "entry_points": []}
    r = _run_merge(tmp_path, _MERGE_STANDING, staged)
    assert r.returncode == 0, (r.stdout, r.stderr)
    merged = json.loads(r.stdout)
    assert merged["routes"] == _MERGE_STANDING["routes"], merged
    assert merged["ui"] == _MERGE_STANDING["ui"], merged
    assert merged["entry_points"] == ["src.app:app"], merged


def test_contracts_merge_omitted_scalars_carry(tmp_path):
    """D-136's remainder check extends to the scalar accumulators: an
    artifact that omits no_edit_files/externals/test_mapping/smoke_checks
    carries the standing values intact — a silent omission must not strip
    the frozen spec of coder protections, captures, test pins, or smoke
    checks when a behavioural freeze forgets to restate them."""
    standing = dict(_MERGE_STANDING)
    standing.update({
        "no_edit_files": ["src/app.py"],
        "externals": [{"id": "external:db", "probe": "probe",
                       "capture": "captures/db.json"}],
        "test_mapping": {"tests/test_app.py::test_x": "src/app.py"},
        "smoke_checks": {"src/app.py": "grep health"},
    })
    staged = {"erd_version": 2, "files": ["src/app.py"], "entry_points": []}
    r = _run_merge(tmp_path, standing, staged)
    assert r.returncode == 0, (r.stdout, r.stderr)
    merged = json.loads(r.stdout)
    assert merged["no_edit_files"] == standing["no_edit_files"]
    assert merged["externals"] == standing["externals"]
    assert merged["test_mapping"] == standing["test_mapping"]
    assert merged["smoke_checks"] == standing["smoke_checks"]


def test_contracts_merge_explicit_empty_clears_scalar(tmp_path):
    """The only way to clear a carried accumulator is to stage it EXPLICITLY
    empty — an intentional retirement stays expressible (D-136 shape)."""
    standing = dict(_MERGE_STANDING)
    standing["smoke_checks"] = {"src/app.py": "grep health"}
    staged = {"erd_version": 2, "files": ["src/app.py"], "entry_points": [],
              "smoke_checks": {}}
    r = _run_merge(tmp_path, standing, staged)
    assert r.returncode == 0, (r.stdout, r.stderr)
    merged = json.loads(r.stdout)
    assert merged["smoke_checks"] == {}


def test_contracts_merge_test_mapping_merges_by_key(tmp_path):
    """D-228 (everything v25): staging only the new pins replaced the
    standing test_mapping wholesale and dropped the 8 carried module pins.
    Staged pins now add or re-pin by key; unnamed standing pins carry."""
    standing = dict(_MERGE_STANDING)
    standing["test_mapping"] = {
        "tests/test_hold.py::test_a": "src/static/hold.js",
        "tests/test_rows.py::test_b": "src/static/rows.js",
    }
    staged = {"erd_version": 2, "files": ["src/app.py"], "entry_points": [],
              "test_mapping": {
                  "tests/test_ui_frog.py::test_c": "src/static/sw.js",
                  "tests/test_rows.py::test_b": "src/static/app.js"}}
    r = _run_merge(tmp_path, standing, staged)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert json.loads(r.stdout)["test_mapping"] == {
        "tests/test_hold.py::test_a": "src/static/hold.js",    # carried
        "tests/test_rows.py::test_b": "src/static/app.js",     # re-pinned
        "tests/test_ui_frog.py::test_c": "src/static/sw.js",   # added
    }


def test_contracts_merge_test_mapping_respelled_key_replaces_standing(tmp_path):
    """`name[chromium]` and `name` are one test (D-116): a re-spelled staged
    key replaces the standing spelling, never sits beside it."""
    standing = dict(_MERGE_STANDING)
    standing["test_mapping"] = {"tests/test_ui.py::test_a[chromium]": "src/a.js"}
    staged = {"erd_version": 2, "files": ["src/app.py"], "entry_points": [],
              "test_mapping": {"tests/test_ui.py::test_a": "src/b.js"}}
    r = _run_merge(tmp_path, standing, staged)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert json.loads(r.stdout)["test_mapping"] == {
        "tests/test_ui.py::test_a": "src/b.js"}


def test_contracts_merge_test_mapping_tombstones(tmp_path):
    """remove.test_mapping drops a standing pin (family-matched); an
    unknown or simultaneously staged tombstone fails closed; staged {}
    still clears every pin."""
    standing = dict(_MERGE_STANDING)
    standing["test_mapping"] = {
        "tests/test_a.py::test_a[chromium]": "src/a.js",
        "tests/test_b.py::test_b": "src/b.js",
    }
    base = {"erd_version": 2, "files": ["src/app.py"], "entry_points": []}
    r = _run_merge(tmp_path, standing,
                   {**base, "remove": {"test_mapping": ["tests/test_a.py::test_a"]}})
    assert r.returncode == 0, (r.stdout, r.stderr)
    merged = json.loads(r.stdout)
    assert merged["test_mapping"] == {"tests/test_b.py::test_b": "src/b.js"}
    assert "remove" not in merged
    cases = [
        ({"remove": {"test_mapping": ["tests/test_x.py::test_x"]}}, "not present"),
        ({"test_mapping": {"tests/test_b.py::test_b": "src/c.js"},
          "remove": {"test_mapping": ["tests/test_b.py::test_b"]}},
         "both staged and removed"),
        ({"test_mapping": {},
          "remove": {"test_mapping": ["tests/test_b.py::test_b"]}}, "use one"),
    ]
    for i, (extra, expected) in enumerate(cases):
        case_dir = tmp_path / str(i)
        case_dir.mkdir()
        r = _run_merge(case_dir, standing, {**base, **extra})
        assert r.returncode != 0, (extra, r.stdout)
        assert expected in r.stderr, r.stderr
    r = _run_merge(tmp_path, standing, {**base, "test_mapping": {}})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["test_mapping"] == {}


def test_contracts_merge_smoke_checks_merge_by_file(tmp_path):
    """2026-12-06: staging one changed smoke check replaced the standing
    map and dropped every other file's carried check. smoke_checks now
    merge by exact file key, with a remove.smoke_checks tombstone."""
    standing = dict(_MERGE_STANDING)
    standing["smoke_checks"] = {"src/a.py": "grep a src/a.py",
                                "src/b.py": "grep b src/b.py"}
    base = {"erd_version": 2, "files": ["src/app.py"], "entry_points": []}
    r = _run_merge(tmp_path, standing,
                   {**base, "smoke_checks": {"src/b.py": "grep bb src/b.py"}})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert json.loads(r.stdout)["smoke_checks"] == {
        "src/a.py": "grep a src/a.py", "src/b.py": "grep bb src/b.py"}
    r = _run_merge(tmp_path, standing,
                   {**base, "remove": {"smoke_checks": ["src/a.py"]}})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert json.loads(r.stdout)["smoke_checks"] == {"src/b.py": "grep b src/b.py"}
    r = _run_merge(tmp_path, standing,
                   {**base, "remove": {"smoke_checks": ["src/zzz.py"]}})
    assert r.returncode != 0 and "not present" in r.stderr


def test_contracts_merge_explicit_removals(tmp_path):
    """D-137 removes only exact family-scoped tombstones; omitted siblings
    remain byte-identical, entry points use the same explicit operation, and
    the transient directive never reaches the installed artifact."""
    staged = {
        "erd_version": 2, "files": ["src/app.py"], "entry_points": [],
        "remove": {
            "routes": ["route:GET /a"],
            "ui": ["ui:x"],
            "entry_points": ["src.app:app"],
        },
    }
    r = _run_merge(tmp_path, _MERGE_STANDING, staged)
    assert r.returncode == 0, (r.stdout, r.stderr)
    merged = json.loads(r.stdout)
    assert [e["id"] for e in merged["routes"]] == ["route:GET /b"]
    assert [e["id"] for e in merged["ui"]] == ["ui:y"]
    assert merged["entry_points"] == []
    assert "remove" not in merged


def test_contracts_merge_unknown_removal_fails_closed(tmp_path):
    """A misspelled or wrong-family tombstone is not an idempotent no-op:
    it fails named, otherwise the obsolete standing contract would survive
    while the freeze falsely appeared to retire it."""
    staged = {
        "erd_version": 2, "files": ["src/app.py"], "entry_points": [],
        "remove": {"routes": ["route:GET /missing"]},
    }
    r = _run_merge(tmp_path, _MERGE_STANDING, staged)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "route:GET /missing" in r.stderr, r.stderr
    assert "not present" in r.stderr, r.stderr


def test_contracts_merge_rejects_update_and_remove_conflict(tmp_path):
    """One id cannot be changed and retired in the same staged delta."""
    staged = {
        "erd_version": 2, "files": ["src/app.py"], "entry_points": [],
        "routes": [
            {"id": "route:GET /a", "method": "POST", "path": "/a",
             "file": "src/app.py"}],
        "remove": {"routes": ["route:GET /a"]},
    }
    r = _run_merge(tmp_path, _MERGE_STANDING, staged)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "route:GET /a" in r.stderr, r.stderr
    assert "both staged and removed" in r.stderr, r.stderr


def test_contracts_merge_rejects_malformed_remove_directive(tmp_path):
    """The transient instruction is closed over known families and unique
    string arrays; procedural typos never leak into the merged full schema."""
    cases = [
        ({"route": ["route:GET /a"]}, "unknown family"),
        ({"routes": ["route:GET /a", "route:GET /a"]}, "names route:GET /a twice"),
        ({"routes": "route:GET /a"}, "must be an array"),
    ]
    for i, (directive, expected) in enumerate(cases):
        case_dir = tmp_path / str(i)
        case_dir.mkdir()
        staged = {
            "erd_version": 2, "files": ["src/app.py"], "entry_points": [],
            "remove": directive,
        }
        r = _run_merge(case_dir, _MERGE_STANDING, staged)
        assert r.returncode != 0, (r.stdout, r.stderr)
        assert expected in r.stderr, r.stderr


_PRD_STANDING = (
    "# What\n\nAcme tracks widgets for teams.\n\n"
    "## Acceptance criteria\n\n"
    "- **AC-1:** WHEN a user logs in, THE SYSTEM SHALL open the workspace.\n"
    "  The session remains active after navigation.\n\n"
    "- **AC-2:** WHEN a user logs out, THE SYSTEM SHALL end the session.\n"
)


def _run_prd_guard(tmp_path, standing, staged):
    (tmp_path / "prd_standing.md").write_text(standing)
    (tmp_path / "prd_staged.md").write_text(staged)
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "check-prd-additive.py"),
         str(tmp_path / "prd_standing.md"), str(tmp_path / "prd_staged.md")],
        capture_output=True, text=True,
    )


def test_prd_additive_guard_rejects_silent_removal(tmp_path):
    """An additive PRD (adds AC-3, keeps the capsule + AC-1/AC-2) passes; a PRD
    that silently drops a historical AC id fails closed naming it (supersessions
    go through ERD-DELTA, D-136)."""
    additive = _PRD_STANDING + (
        "\n- **AC-3:** WHEN reset is requested, THE SYSTEM SHALL reset.\n"
    )
    ok = _run_prd_guard(tmp_path, _PRD_STANDING, additive)
    assert ok.returncode == 0, (ok.stdout, ok.stderr)
    dropped = (
        "# What\n\nAcme tracks widgets for teams.\n\n"
        "## Acceptance criteria\n\n"
        "- **AC-1:** WHEN a user logs in, THE SYSTEM SHALL open the workspace.\n"
        "  The session remains active after navigation.\n"
    )
    bad = _run_prd_guard(tmp_path, _PRD_STANDING, dropped)
    assert bad.returncode != 0, (bad.stdout, bad.stderr)
    assert "AC-2" in bad.stderr, bad.stderr


def test_prd_additive_guard_rejects_historical_body_rewrite(tmp_path):
    """D-148: retaining an AC id does not authorize rewriting its behavior."""
    rewritten = _PRD_STANDING.replace(
        "end the session", "leave the session active")
    bad = _run_prd_guard(tmp_path, _PRD_STANDING, rewritten)
    assert bad.returncode != 0, (bad.stdout, bad.stderr)
    assert "altered or split" in bad.stderr, bad.stderr
    assert "AC-2" in bad.stderr, bad.stderr


def test_prd_additive_guard_rejects_interleaved_historical_blocks(tmp_path):
    """D-148: a new AC inserted inside an old body cannot split the old block."""
    interleaved = _PRD_STANDING.replace(
        "  The session remains active after navigation.\n",
        "- **AC-3:** WHEN reset is requested, THE SYSTEM SHALL reset.\n\n"
        "  The session remains active after navigation.\n",
    )
    bad = _run_prd_guard(tmp_path, _PRD_STANDING, interleaved)
    assert bad.returncode != 0, (bad.stdout, bad.stderr)
    assert "altered or split" in bad.stderr, bad.stderr
    assert "AC-1" in bad.stderr, bad.stderr


def test_prd_additive_guard_rejects_duplicate_ac_id(tmp_path):
    """D-148: duplicate AC starts are ambiguous even when one block is intact."""
    duplicated = _PRD_STANDING + (
        "\n- **AC-2:** WHEN duplicated, THE SYSTEM SHALL fail review.\n"
    )
    bad = _run_prd_guard(tmp_path, _PRD_STANDING, duplicated)
    assert bad.returncode != 0, (bad.stdout, bad.stderr)
    assert "duplicated" in bad.stderr, bad.stderr
    assert "AC-2" in bad.stderr, bad.stderr


def test_prd_additive_guard_allows_historical_block_reflow(tmp_path):
    """D-148 compares normalized text, so harmless Markdown wrapping remains valid."""
    reflowed = _PRD_STANDING.replace(
        "THE SYSTEM SHALL open the workspace.\n  The session remains active",
        "THE SYSTEM SHALL open the\n  workspace. The session remains active",
    )
    ok = _run_prd_guard(tmp_path, _PRD_STANDING, reflowed)
    assert ok.returncode == 0, (ok.stdout, ok.stderr)


def _seed_standing_route(approved):
    """Give the freezable fixture a non-empty standing routes array so the
    merge has a carried entry to preserve (its default contracts are empty).
    Committed like a real standing freeze — the D-151 clean-lane guard treats
    uncommitted lane edits as an anomaly, not fixture setup."""
    repo = approved.parents[1]
    standing = json.loads((approved / "contracts.json").read_text())
    standing["routes"] = [
        {"id": "route:GET /a", "method": "GET", "path": "/a",
         "file": "src/app.py"}]
    (approved / "contracts.json").write_text(json.dumps(standing))
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "add", "scripts/.approved/contracts.json"],
                   cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "seed standing route"],
                   cwd=repo, check=True)


def test_refreeze_merges_staged_contracts_delta(freezable_repo):
    """End-to-end: standing carries route /a; a staged PARTIAL adds route /b;
    the freeze applies and the INSTALLED contracts.json carries BOTH — the
    carried entry survived and the delta entry merged in through the real
    refreeze path (arms the wiring, not just the producer)."""
    approved = freezable_repo / "scripts" / ".approved"
    _seed_standing_route(approved)
    (approved / "incoming" / "contracts.json").write_text(json.dumps({
        "files": ["src/app.py"], "entry_points": [], "erd_version": 2,
        "routes": [{"id": "route:GET /b", "method": "GET", "path": "/b",
                    "file": "src/app.py"}],
    }))
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    merged = json.loads((approved / "contracts.json").read_text())
    assert [e["id"] for e in merged["routes"]] == [
        "route:GET /a", "route:GET /b"], merged


def test_refreeze_rejects_touched_unchanged_contract(freezable_repo):
    """End-to-end negative: re-staging a carried entry byte-identical to
    standing fails the freeze with the id named — the merge guard is armed
    inside refreeze, not only in the standalone producer."""
    approved = freezable_repo / "scripts" / ".approved"
    _seed_standing_route(approved)
    (approved / "incoming" / "contracts.json").write_text(json.dumps({
        "files": ["src/app.py"], "entry_points": [], "erd_version": 2,
        "routes": [{"id": "route:GET /a", "method": "GET", "path": "/a",
                    "file": "src/app.py"}],   # identical to standing
    }))
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "D-136" in combined, combined
    assert "route:GET /a" in combined, combined


def test_refreeze_applies_contract_removal_and_records_delta(freezable_repo):
    """End-to-end D-137: refreeze installs the merged artifact without the
    retired route or transient tombstone, and DELTA-v2 records the removed id
    through the existing changed_contract_ids channel."""
    approved = freezable_repo / "scripts" / ".approved"
    _seed_standing_route(approved)
    standing = json.loads((approved / "contracts.json").read_text())
    standing["entry_points"] = ["src.app:app"]
    (approved / "contracts.json").write_text(json.dumps(standing))
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "add", "scripts/.approved/contracts.json"],
                   cwd=freezable_repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "seed entry point"],
                   cwd=freezable_repo, check=True)
    (approved / "incoming" / "contracts.json").write_text(json.dumps({
        "files": ["src/app.py"], "entry_points": [], "erd_version": 2,
        "changed_files": ["src/app.py"],
        "remove": {
            "routes": ["route:GET /a"],
            "entry_points": ["src.app:app"],
        },
    }))
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    merged = json.loads((approved / "contracts.json").read_text())
    assert merged["routes"] == []
    assert merged["entry_points"] == []
    assert "remove" not in merged
    delta = json.loads((approved / "DELTA-v2.json").read_text())
    assert "route:GET /a" in delta["changed_contract_ids"], delta
    assert "src.app:app" in delta["changed_contract_ids"], delta


def test_contract_removal_docs_match_staged_directive():
    """Code, TPM instructions, and decision ledger travel together (D-137)."""
    role = (SCRIPTS.parent / "docs" / "TPM-ROLE.md").read_text()
    decisions = (SCRIPTS.parent / "docs" / "DECISIONS.md").read_text()
    compact_role = " ".join(role.split())
    assert '"remove"' in compact_role
    assert ("`routes`, `schemas`, `errors`, `ui`, `entry_points`, "
            "`test_mapping`, `smoke_checks`, `prototype_refs`, and `modules`") in compact_role
    assert '"remove":{"smoke_checks"' in compact_role
    assert "D-137" in compact_role
    assert "D-137" in decisions
    # D-228: the test_mapping tombstone family travels with its docs.
    assert '"remove":{"test_mapping"' in compact_role
    assert "D-228" in compact_role and "## D-228" in decisions


def test_check_spec_delta_validates_merged_not_partial_contracts(tmp_path):
    """Regression (D-136): check-spec-delta must validate the MERGED contracts,
    not the raw staged partial. A partial changing only an invisible key
    (smoke_checks) omits the id-arrays; compared against the full standing those
    omitted arrays read as 'changed' and falsely satisfy D-122's visibility
    test, so the invisible-only change slips through. Given the MERGED file
    (id-arrays carried), D-122 correctly fires — which is why refreeze feeds the
    merge result here, not the partial."""
    approved = tmp_path / "approved"
    approved.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    standing = {
        "erd_version": 1, "files": ["src/app.py"], "entry_points": [],
        "no_edit_files": ["src/app.py"],
        "routes": [{"id": "route:GET /a", "method": "GET", "path": "/a",
                    "file": "src/app.py"}],
    }
    (approved / "contracts.json").write_text(json.dumps(standing))
    (approved / "test-nodeids").write_text("")
    (staging / "ERD-DELTA.md").write_text(VALID_ERD_DELTA)

    def run(contracts):
        p = tmp_path / "c.json"
        p.write_text(json.dumps(contracts))
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "check-spec-delta.py"),
             "--staging", str(staging), "--approved", str(approved),
             "--repo", str(tmp_path), "--current-version", "1",
             "--contracts", str(p)],
            capture_output=True, text=True)

    # MERGED: standing + an invisible-only change (smoke_checks), id-arrays
    # carried identical -> D-122 must fire.
    merged = dict(standing)
    merged["erd_version"] = 2
    merged["smoke_checks"] = {"src/app.py": "true"}
    r = run(merged)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "D-122" in r.stderr, r.stderr
    assert "smoke_checks" in r.stderr, r.stderr

    # The raw PARTIAL (id-arrays omitted) slips past D-122 — the exact defect
    # the merged path closes.
    partial = {"erd_version": 2, "files": ["src/app.py"], "entry_points": [],
               "no_edit_files": ["src/app.py"],
               "smoke_checks": {"src/app.py": "true"}}
    r2 = run(partial)
    assert r2.returncode == 0, (r2.stdout, r2.stderr)


def test_refreeze_feeds_merged_contracts_to_check_spec_delta(tmp_path):
    """D-136 wiring pin: the staged merge must run BEFORE check-spec-delta and
    the merged file must be what check-spec-delta validates (--contracts). If
    refreeze reverts to handing check-spec-delta the raw partial, D-122's
    invisible-change guard is defeated (see the unit test above)."""
    src = REFREEZE.read_text()
    merge_at = src.index("scripts/contracts-merge.py")
    spec_at = src.index("scripts/check-spec-delta.py")
    assert merge_at < spec_at, \
        "contracts-merge.py must run before check-spec-delta.py"
    spec_call = src[spec_at:spec_at + 400]
    assert '--contracts "$MERGED_CONTRACTS"' in spec_call, spec_call


# --- refreeze.sh D-95 auto mode (retires the ceremonial y/N) -----------------
# The pre-D-95 default prompted the CEO for y/N after every mechanical
# preflight had already passed — the material verdict was the gates
# green, and the extra keystroke rubber-stamped 5 straight testchat
# refreezes (v60–v64). D-95 makes auto the default: on preflight-green
# the freeze applies, printing an audit line with the DIFF-SHA; on ANY
# preflight failure the script still `die`s with the specific finding.
# D-121 (2026-08-06) removes the remaining human paths (--approve,
# --interactive) entirely — the CEO ruling: the human verdict adds no
# value on a machine-authored diff whose gates already ran. --diff stays
# as a read-only preview that applies nothing.


def test_refreeze_auto_proceeds_without_terminal(freezable_repo):
    """No flags, no tty (subprocess pipes stdin) — auto mode applies the
    freeze and prints the D-95 audit line. Pre-D-95 this would have died
    at the `[ -t 0 ]` check demanding a terminal for the y/N prompt."""
    r = subprocess.run(
        ["bash", "scripts/refreeze.sh", "scripts/.approved/incoming"],
        cwd=freezable_repo, capture_output=True, text=True,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "auto-approved (D-121)" in r.stdout, r.stdout
    assert "DIFF-SHA" in r.stdout, r.stdout
    # No y/N prompt reached the user (the string the old interactive path printed).
    assert "Approve this delta" not in r.stdout, r.stdout
    # The freeze commit landed — this is a real apply, not a dry-run.
    log = subprocess.run(
        ["git", "log", "-1", "--format=%s"],
        cwd=freezable_repo, capture_output=True, text=True, check=True,
    )
    assert log.stdout.strip() == "[refreeze v2]", log.stdout


def test_refreeze_auto_halts_on_preflight_fail(stageable_repo):
    """A v51-shaped delta (route without an implementing file) MUST die at
    D-78 in auto mode — auto is not "proceed regardless," it's "proceed
    when every gate is green." The audit line must NOT print."""
    repo = stageable_repo
    refreeze_scripts(repo)
    (repo / "src" / "api").mkdir(parents=True)
    (repo / "src" / "api" / "models.py").write_text(V51_SRC)
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(V51_OLD))
    (repo / "scripts" / ".approved" / "incoming" / "contracts.json").write_text(
        json.dumps(v51_incoming_partial(["src/api/chat.py"])))
    r = subprocess.run(
        ["bash", "scripts/refreeze.sh", "scripts/.approved/incoming"],
        cwd=repo, capture_output=True, text=True,
    )
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "D-78" in combined, combined
    assert "auto-approved" not in combined, combined


def test_refreeze_approval_flags_removed(freezable_repo):
    """D-121: the CEO approval step is gone from the refreeze lane — both
    --approve (D-42 hash-bound) and --interactive (y/N eyeball) die on use
    with a pointer to the auto install, so the human gate can never be
    reintroduced silently; the auto path itself is covered by
    test_refreeze_auto_proceeds_without_terminal."""
    for args in (["--approve", "x" * 64], ["--interactive"]):
        r = subprocess.run(
            ["bash", "scripts/refreeze.sh", *args, "scripts/.approved/incoming"],
            cwd=freezable_repo, capture_output=True, text=True,
        )
        assert r.returncode != 0, r.stdout
        combined = r.stdout + r.stderr
        assert "--approve" in combined or "--interactive" in combined, combined
        assert "D-121" in combined, combined


# --- subtree re-plan: --subtree-scope / --merge-subtree (Fix A) --------------
# On a re-freeze the EM used to re-emit the ENTIRE plan — O(inventory) cost
# for an O(delta) change (testchat M31: 282s = 68% of the run, re-emitting
# 19,572 chars for a 3-task delta). Fix A: the shell computes the delta's
# scope against the prior validated plan, the EM emits only that subtree,
# the shell merges, and the full validate() gate judges the merged artifact
# unchanged — the D-64 bijection is a property of the artifact, not of who
# authored which part. Id discipline is rejected, never repaired: silent
# renumbering would make depends_on references ambiguous.

SUB_CONTRACTS = {
    "files": ["src/a.py", "src/b.py", "src/c.py"],   # c is NEW at v2
    "entry_points": [],
    "routes": [],
    "erd_version": 2,
}
SUB_NODEIDS = [
    "tests/test_a.py::test_one",
    "tests/test_b.py::test_two",
    "tests/test_b.py::test_three",                    # new at v2
    "tests/test_c.py::test_four",                     # new at v2
]
SUB_PRIOR = {
    "version": 3,
    "erd_version": 1,
    "tasks": [
        {"id": "T1", "file": "src/a.py", "depends_on": [],
         "brief": "build a", "contracts": [],
         "tests": ["tests/test_a.py::test_one"]},
        {"id": "T2", "file": "src/b.py", "depends_on": ["T1"],
         "brief": "build b", "contracts": [],
         "tests": ["tests/test_b.py::test_two"]},
    ],
}
SUB_DELTA = {
    "changed_contract_ids": [],
    "changed_tests": ["tests/test_b.py::test_two",
                      "tests/test_b.py::test_three",
                      "tests/test_c.py::test_four"],
    "changed_files": ["src/b.py"],
}
SUB_GOOD_REPLY = {
    "version": 1,
    "erd_version": 2,
    "tasks": [
        {"id": "T2", "file": "src/b.py", "depends_on": ["T1"],
         "brief": "rebuild b", "contracts": [],
         "tests": ["tests/test_b.py::test_two",
                   "tests/test_b.py::test_three"]},
        {"id": "T3", "file": "src/c.py", "depends_on": ["T2"],
         "brief": "build c", "contracts": [],
         "tests": ["tests/test_c.py::test_four"]},
    ],
}

# The FULL-plan counterpart for the P2-1 abandon drive: every inventory
# file, carried T1 included (revision two is a full emission, not a merge).
SUB_FULL_PLAN = {
    "version": 2,
    "erd_version": 2,
    "tasks": [
        {"id": "T1", "file": "src/a.py", "depends_on": [],
         "brief": "build a", "contracts": [],
         "tests": ["tests/test_a.py::test_one"]},
        {"id": "T2", "file": "src/b.py", "depends_on": ["T1"],
         "brief": "rebuild b", "contracts": [],
         "tests": ["tests/test_b.py::test_two",
                   "tests/test_b.py::test_three"]},
        {"id": "T3", "file": "src/c.py", "depends_on": ["T2"],
         "brief": "build c", "contracts": [],
         "tests": ["tests/test_c.py::test_four"]},
    ],
}


def bad_keep_id_reply():
    """Copy of SUB_GOOD_REPLY with the re-planned file under a WRONG id —
    the exact shape --merge-subtree rejects loud (D-91 id discipline:
    rejected, never repaired)."""
    bad = json.loads(json.dumps(SUB_GOOD_REPLY))
    bad["tasks"][0]["id"] = "T9"
    return bad


@pytest.fixture()
def subtree_repo(tmp_path):
    """Spec frozen at v2 with a still-on-disk plan validated against v1 —
    the exact state ensure_plan sees right after a re-freeze."""
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps(SUB_CONTRACTS))
    (approved / "test-nodeids").write_text("\n".join(SUB_NODEIDS) + "\n")
    (approved / "VERSION").write_text("2\n")
    (approved / "DELTA-v2.json").write_text(json.dumps(SUB_DELTA))
    (tmp_path / "tasks").mkdir()
    (tmp_path / ".pipeline-state").mkdir()
    (tmp_path / ".pipeline-state" / "plan-prior.json").write_text(
        json.dumps(SUB_PRIOR))
    return tmp_path


def run_scope(repo, *deltas):
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--subtree-scope",
         ".pipeline-state/plan-prior.json", *deltas],
        cwd=repo, capture_output=True, text=True,
    )


def run_affected(repo, *deltas):
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--affected", *deltas],
        cwd=repo, capture_output=True, text=True,
    )


def _scoped(repo, *deltas):
    """Run --subtree-scope and stage its output where the merge reads it,
    exactly as orchestrate.sh does."""
    r = run_scope(repo, *(deltas or ("scripts/.approved/DELTA-v2.json",)))
    assert r.returncode == 0, (r.stdout, r.stderr)
    (repo / ".pipeline-state" / "subtree-scope.json").write_text(r.stdout)
    return json.loads(r.stdout)


def run_merge(repo, subtree):
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--merge-subtree",
         ".pipeline-state/plan-prior.json", subtree,
         ".pipeline-state/subtree-scope.json"],
        cwd=repo, capture_output=True, text=True,
    )


def test_subtree_scope_computes_delta(subtree_repo):
    """Direct hit via changed_files, a new inventory file, and the map list
    = still-current changed tests ∪ everything the re-emitted task had."""
    s = _scoped(subtree_repo)
    assert s["reemit"] == [{"file": "src/b.py", "keep_id": "T2"}]
    assert s["new_files"] == ["src/c.py"]
    assert set(s["map_nodeids"]) == {
        "tests/test_b.py::test_two", "tests/test_b.py::test_three",
        "tests/test_c.py::test_four"}
    assert s["carried"] == [{"id": "T1", "file": "src/a.py", "depends_on": []}]
    assert s["em_needed"] is True


def test_subtree_scope_transitive_dependents(subtree_repo):
    """A delta hitting T1 drags its dependent T2 into the re-emit set —
    same closure rule cmd_affected applies to task-state resets."""
    (subtree_repo / "d.json").write_text(json.dumps(
        {"changed_contract_ids": [], "changed_tests": [],
         "changed_files": ["src/a.py"]}))
    s = json.loads(run_scope(subtree_repo, "d.json").stdout)
    assert {e["keep_id"] for e in s["reemit"]} == {"T1", "T2"}
    assert s["carried"] == []


def test_affected_unions_every_delta_since_last_success(subtree_repo, monkeypatch):
    """A run can skip more than one freeze. Reset/edit scope must include a
    task hit only by an intermediate delta as well as the newest delta."""
    current_plan = {
        "version": 4,
        "erd_version": 2,
        "tasks": [
            *SUB_PRIOR["tasks"],
            {"id": "T3", "file": "src/c.py", "depends_on": [],
             "brief": "build c", "contracts": [],
             "tests": ["tests/test_c.py::test_four"]},
        ],
    }
    (subtree_repo / "tasks" / "plan.json").write_text(
        json.dumps(current_plan)
    )
    (subtree_repo / "v2.json").write_text(json.dumps({
        "changed_contract_ids": [], "changed_tests": [],
        "changed_files": ["src/a.py"],
    }))
    (subtree_repo / "v3.json").write_text(json.dumps({
        "changed_contract_ids": [], "changed_tests": [],
        "changed_files": ["src/c.py"],
    }))
    # The production caller exports the same active range to plan validation.
    monkeypatch.setenv("SWBP_ACTIVE_DELTA_FILES", "v2.json\nv3.json")
    affected = run_affected(subtree_repo, "v2.json", "v3.json")
    assert affected.returncode == 0, (affected.stdout, affected.stderr)
    assert set(affected.stdout.split()) == {"T1", "T2", "T3"}


def test_subtree_scope_refuses_inventory_removal(subtree_repo):
    """A file leaving the inventory can invalidate carried briefs and
    dependencies in ways no subtree can express — full emission."""
    c = dict(SUB_CONTRACTS, files=["src/b.py", "src/c.py"])
    (subtree_repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(c))
    r = run_scope(subtree_repo, "scripts/.approved/DELTA-v2.json")
    assert r.returncode == 1
    assert "left the inventory" in r.stderr, r.stderr


def test_subtree_scope_refuses_unhomeable_mappings(subtree_repo):
    """A changed current test with NO file re-planned would need its
    mapping to land on a carried task — a subtree reply cannot express
    that; refuse so the caller re-plans in full."""
    c = dict(SUB_CONTRACTS, files=["src/a.py", "src/b.py"])
    (subtree_repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(c))
    (subtree_repo / "d.json").write_text(json.dumps(
        {"changed_contract_ids": [],
         "changed_tests": ["tests/test_b.py::test_three"],
         "changed_files": []}))
    r = run_scope(subtree_repo, "d.json")
    assert r.returncode == 1
    assert "re-plans no file" in r.stderr, r.stderr


def test_subtree_scope_docs_only_em_not_needed(subtree_repo):
    """A delta that invalidates nothing (docs-only re-freeze) yields an
    empty scope with em_needed=False — the D-86 empty-delta class gets a
    zero-EM-call path instead of a full re-emission."""
    c = dict(SUB_CONTRACTS, files=["src/a.py", "src/b.py"])
    (subtree_repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(c))
    (subtree_repo / "d.json").write_text(json.dumps(
        {"changed_contract_ids": [], "changed_tests": [],
         "changed_files": []}))
    s = json.loads(run_scope(subtree_repo, "d.json").stdout)
    assert s["reemit"] == [] and s["new_files"] == []
    assert s["map_nodeids"] == []
    assert s["em_needed"] is False


def _vp_module():
    """The validate-plan.py module under test (guarded __main__: safe)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "validate_plan_under_test", VALIDATE_PLAN)
    vp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vp)
    return vp


# The orchestrate-testchat v87 leak, distilled: M35's real milestone is 6
# pinned tests; its DELTA-v87.json carried 58 changed_tests — the 6 real
# node-ids plus 52 relabeled leftovers from old ids of the same test file
# (D-116 class: parametrized shape vs bare name, both families present).
MILESTONE_MAPPING = {
    "tests/test_ui.py::test_more": "src/static/app.js",
    "tests/test_ui.py::test_vspeed": "src/static/app.js",
    "tests/test_ui.py::test_layout[chromium]": "src/static/app.js",
    "tests/test_ui.py::test_save": "src/static/app.js",
    "tests/test_ui.py::test_load": "src/static/app.js",
    "tests/test_ui.py::test_del": "src/static/app.js",
}
MILESTONE_RAW = [  # the 6 real (two spellings of the pinned families) ...
    "tests/test_ui.py::test_more", "tests/test_ui.py::test_vspeed",
    "tests/test_ui.py::test_layout", "tests/test_ui.py::test_save",
    "tests/test_ui.py::test_load", "tests/test_ui.py::test_del",
] + [
    # ... plus 52 relabeled leftovers whose families are pinned NOWHERE
    f"tests/test_ui.py::test_unpinned_{i}[chromium]" for i in range(52)
]
MILESTONE_FAMILIES = {  # pinned families, in bare-name form
    "tests/test_ui.py::test_more", "tests/test_ui.py::test_vspeed",
    "tests/test_ui.py::test_layout", "tests/test_ui.py::test_save",
    "tests/test_ui.py::test_load", "tests/test_ui.py::test_del",
}


def test_milestone_scope_slices_relabel_to_pins():
    """D-130: 58 raw changed_tests -> the 6 pinned milestone tests; a
    family match, not an exact-id match, so either id shape rides."""
    vp = _vp_module()
    got = vp.milestone_scope_ids(MILESTONE_MAPPING, [], MILESTONE_RAW)
    assert len(got) == 6
    assert {vp._id_family(n) for n in got} == MILESTONE_FAMILIES


def test_milestone_scope_inert_without_pins():
    """A freeze with no test_mapping yet slices nothing — raw rides until a
    pin table exists; the trim must not bite before the TPM authored pins."""
    vp = _vp_module()
    got = vp.milestone_scope_ids({}, [], ["tests/test_ui.py::test_a"])
    assert got == ["tests/test_ui.py::test_a"]


def test_milestone_scope_keeps_pinned_of_staged_file():
    """D-124 completeness repair preserved inside the producer: a pinned
    id whose owner FILE the delta staged rides the scope even when the
    relabel-class producer dropped it from changed_tests entirely."""
    vp = _vp_module()
    mapping = {"tests/test_ui.py::test_more": "src/static/app.js"}
    got = vp.milestone_scope_ids(mapping, ["src/static/app.js"], [])
    assert got == ["tests/test_ui.py::test_more"]


def test_milestone_scope_never_discards_unpinned_new_test():
    """Finding-1 (v99): for a FUNCTION-granular delta the slice is the raw
    changed set plus the D-124 repair — the mapping NEVER trims. The AC-161
    oracle rode no test_mapping pin; file-granular trimming emptied its
    task's tests list and the default verdict could pass without running
    it. The mapping's only remaining role is placement."""
    vp = _vp_module()
    mapping = {"tests/test_ui.py::test_more": "src/static/app.js"}
    changed = [
        "tests/test_storage.py::test_quarantine_rename_failure_is_unavailable",
        "tests/test_storage.py::test_roundtrip",
    ]
    got = vp.milestone_scope_ids(mapping, [], changed, "function")
    assert got == changed


def test_milestone_scope_legacy_delta_still_trims():
    """Legacy file-granular deltas (no changed_tests_granularity key) keep
    the D-130 pinned-family trim — the relabel-noise defense must not
    silently vanish for already-written deltas."""
    vp = _vp_module()
    got = vp.milestone_scope_ids(MILESTONE_MAPPING, [], MILESTONE_RAW)
    assert len(got) == 6
    assert {vp._id_family(n) for n in got} == MILESTONE_FAMILIES
    got_explicit = vp.milestone_scope_ids(
        MILESTONE_MAPPING, [], MILESTONE_RAW, "file")
    assert got == got_explicit


def run_milestone_scope(repo, *deltas):
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--milestone-scope", *deltas],
        cwd=repo, capture_output=True, text=True,
    )


def test_subtree_scope_uses_milestone_slice(subtree_repo):
    """The re-plan scope sees the slice, not the raw file-granular delta:
    v87's 58-stage -> 6 pinned; an unpinned relabel id mapped to a prior
    task neither re-plans it nor joins map_nodeids."""
    c = dict(SUB_CONTRACTS, files=["src/a.py", "src/b.py", "src/c.py"])
    c["test_mapping"] = {
        "tests/test_b.py::test_two": "src/b.py",
        "tests/test_b.py::test_three": "src/b.py",
    }
    (subtree_repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(c))
    dirty = ["tests/test_b.py::test_two",
             "tests/test_b.py::test_three"] + \
        [f"tests/test_b.py::test_stale_{i}[chromium]" for i in range(40)]
    (subtree_repo / "d.json").write_text(json.dumps(
        {"changed_contract_ids": [], "changed_tests": dirty,
         "changed_files": []}))
    s = json.loads(run_scope(subtree_repo, "d.json").stdout)
    assert {e["keep_id"] for e in s["reemit"]} == {"T2"}
    assert set(s["map_nodeids"]) == {
        "tests/test_b.py::test_two", "tests/test_b.py::test_three"}
    ms = run_milestone_scope(subtree_repo, "d.json")
    assert ms.returncode == 0, ms.stderr
    assert ms.stdout.split() == s["map_nodeids"]


def test_milestone_scope_matches_tree_end_to_end(subtree_repo):
    """--milestone-scope and --subtree-scope's map_nodeids share the same
    producer — parity is the review's structural requirement (D-132)."""
    c = dict(SUB_CONTRACTS, test_mapping={
        "tests/test_b.py::test_two": "src/b.py",
        "tests/test_b.py::test_three": "src/b.py",
    })
    (subtree_repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(c))
    (subtree_repo / "d.json").write_text(json.dumps(
        {"changed_contract_ids": [], "changed_tests": [
            "tests/test_b.py::test_two", "tests/test_b.py::test_three"],
         "changed_files": []}))
    r = run_scope(subtree_repo, "d.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    tree = json.loads(r.stdout)
    ms = run_milestone_scope(subtree_repo, "d.json")
    assert ms.returncode == 0, ms.stderr
    assert ms.stdout.split() == tree["map_nodeids"]


def test_affected_uses_milestone_slice(subtree_repo):
    """--affected (the task-state reset scope) must NOT reset a task the
    milestone did not touch: a relabel-only hit stays carried, the pinned
    ones re-plan exactly. Fixture written to tasks/plan.json because
    --affected validates the CURRENT plan first."""
    c = dict(SUB_CONTRACTS, files=["src/a.py", "src/b.py", "src/c.py"],
             test_mapping={
                 "tests/test_b.py::test_two": "src/b.py",
                 "tests/test_b.py::test_three": "src/b.py",
             })
    (subtree_repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(c))
    (subtree_repo / "tasks" / "plan.json").write_text(json.dumps({
        "version": 4,
        "erd_version": 2,
        "tasks": [
            {"id": "T1", "file": "src/a.py", "depends_on": [],
             "brief": "build a", "contracts": [],
             "tests": ["tests/test_a.py::test_one"]},
            {"id": "T2", "file": "src/b.py", "depends_on": ["T1"],
             "brief": "build b", "contracts": [],
             "tests": ["tests/test_b.py::test_two",
                       "tests/test_b.py::test_three"]},
            {"id": "T3", "file": "src/c.py", "depends_on": ["T2"],
             "brief": "build c", "contracts": [],
             "tests": ["tests/test_c.py::test_four"]},
        ],
    }))
    (subtree_repo / "d.json").write_text(json.dumps(
        {"changed_contract_ids": [], "changed_tests": [
            "tests/test_b.py::test_two"] + [
            f"tests/test_b.py::test_stale_{i}[chromium]" for i in range(40)],
         "changed_files": []}))
    r = run_affected(subtree_repo, "d.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert set(r.stdout.split()) == {"T2", "T3"}
    assert "T1" not in r.stdout.split()


def test_merge_subtree_produces_fully_valid_plan(subtree_repo):
    """THE Fix A property: carried tasks verbatim + EM subtree, and the
    merged artifact passes the FULL validate() gate unchanged — bijection,
    mapping, DAG — proving the gate never weakened."""
    _scoped(subtree_repo)
    (subtree_repo / "tasks" / "plan-subtree.json").write_text(
        json.dumps(SUB_GOOD_REPLY))
    r = run_merge(subtree_repo, "tasks/plan-subtree.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "1 carried + 2 subtree" in r.stdout, r.stdout
    v = subprocess.run([sys.executable, str(VALIDATE_PLAN)],
                       cwd=subtree_repo, capture_output=True, text=True)
    assert v.returncode == 0, (v.stdout, v.stderr)
    merged = json.loads((subtree_repo / "tasks" / "plan.json").read_text())
    assert merged["erd_version"] == 2
    assert merged["version"] == 4                     # prior 3, shell-bumped
    by_id = {t["id"]: t for t in merged["tasks"]}
    assert by_id["T1"]["brief"] == "build a"          # carried byte-identical
    assert by_id["T2"]["brief"] == "rebuild b"
    assert set(by_id) == {"T1", "T2", "T3"}


def test_merge_rejects_wrong_keep_id(subtree_repo):
    """A re-planned file under a different id would dangle every carried
    depends_on reference — rejected with the id named, never renumbered."""
    _scoped(subtree_repo)
    bad = json.loads(json.dumps(SUB_GOOD_REPLY))
    bad["tasks"][0]["id"] = "T9"
    (subtree_repo / "tasks" / "plan-subtree.json").write_text(json.dumps(bad))
    r = run_merge(subtree_repo, "tasks/plan-subtree.json")
    assert r.returncode == 1
    assert "must keep the carried plan's id T2" in r.stderr, r.stderr


def test_merge_rejects_new_file_id_collision(subtree_repo):
    """A new-file task reusing a carried id would make its references
    ambiguous (carried T1 or this task?) — rejected, never repaired."""
    _scoped(subtree_repo)
    bad = json.loads(json.dumps(SUB_GOOD_REPLY))
    bad["tasks"][1]["id"] = "T1"
    bad["tasks"][1]["depends_on"] = ["T2"]
    (subtree_repo / "tasks" / "plan-subtree.json").write_text(json.dumps(bad))
    r = run_merge(subtree_repo, "tasks/plan-subtree.json")
    assert r.returncode == 1
    assert "collides with a carried task id" in r.stderr, r.stderr


def test_merge_rejects_overreach_and_omission(subtree_repo):
    """The subtree must cover the scope exactly: a task outside it is
    overreach (the D-65 no-edit philosophy applied to planning), a scope
    file without a task is an incomplete reply. Both are named."""
    _scoped(subtree_repo)
    over = json.loads(json.dumps(SUB_GOOD_REPLY))
    over["tasks"].append({"id": "T4", "file": "src/z.py", "depends_on": [],
                          "brief": "sneak", "contracts": [], "tests": []})
    (subtree_repo / "tasks" / "plan-subtree.json").write_text(json.dumps(over))
    r = run_merge(subtree_repo, "tasks/plan-subtree.json")
    assert r.returncode == 1
    assert "outside the delta scope" in r.stderr and "src/z.py" in r.stderr

    short = json.loads(json.dumps(SUB_GOOD_REPLY))
    del short["tasks"][1]                             # no task for new src/c.py
    (subtree_repo / "tasks" / "plan-subtree.json").write_text(json.dumps(short))
    r = run_merge(subtree_repo, "tasks/plan-subtree.json")
    assert r.returncode == 1
    assert "missing task(s)" in r.stderr and "src/c.py" in r.stderr


def test_merge_empty_subtree_docs_only(subtree_repo):
    """'-' merge: carried tasks only, versions stamped, defensively
    stripped stale mappings — and the result passes the full gate."""
    c = dict(SUB_CONTRACTS, files=["src/a.py", "src/b.py"])
    (subtree_repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(c))
    prior = json.loads(json.dumps(SUB_PRIOR))
    prior["tasks"][0]["tests"].append("tests/test_gone.py::test_gone")
    (subtree_repo / ".pipeline-state" / "plan-prior.json").write_text(
        json.dumps(prior))
    (subtree_repo / "scripts/.approved/DELTA-v2.json").write_text(json.dumps(
        {"changed_contract_ids": [], "changed_tests": [],
         "changed_files": []}))
    _scoped(subtree_repo)
    r = run_merge(subtree_repo, "-")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "2 carried + 0 subtree" in r.stdout, r.stdout
    merged = json.loads((subtree_repo / "tasks" / "plan.json").read_text())
    assert merged["erd_version"] == 2 and merged["version"] == 4
    by_id = {t["id"]: t for t in merged["tasks"]}
    assert by_id["T1"]["tests"] == ["tests/test_a.py::test_one"]  # stale gone
    v = subprocess.run([sys.executable, str(VALIDATE_PLAN)],
                       cwd=subtree_repo, capture_output=True, text=True)
    assert v.returncode == 0, (v.stdout, v.stderr)


# --- ensure_plan drives the subtree path end-to-end (bash, drive-plan.sh) ----

def test_plan_subtree_replan_one_em_call(tmp_path):
    """Fix A through the REAL ensure_plan: a re-freeze with a valid prior
    plan takes ONE subtree EM call whose prompt is the delta instruction
    (carried briefs deliberately absent), the merge lands, the full gate
    passes, carried briefs survive byte-identical, temps are cleaned."""
    work = plan_workdir(tmp_path, dict(SUB_CONTRACTS),
                        [json.dumps(SUB_GOOD_REPLY)])
    (work / "scripts" / ".approved" / "test-nodeids").write_text(
        "\n".join(SUB_NODEIDS) + "\n")
    (work / "scripts" / ".approved" / "DELTA-v2.json").write_text(
        json.dumps(SUB_DELTA))
    (work / "tasks").mkdir()
    (work / "tasks" / "plan.json").write_text(json.dumps(SUB_PRIOR))
    r = run_drive_plan(work)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "subtree re-plan armed" in r.stdout, r.stdout
    assert (work / ".calls").read_text().strip() == "1", r.stdout
    prompt = (work / "prompts" / "1").read_text()
    assert "Delta re-plan" in prompt
    assert "src/b.py (keep id T2)" in prompt
    assert "src/c.py (new file)" in prompt
    assert "build a" not in prompt        # carried briefs stay out of the call
    assert "pinned by contracts.json's test_mapping is auto-placed" in prompt
    assert "add NO depends_on edges for this" in prompt
    assert "empty contracts array" in prompt
    assert "command not found" not in r.stderr
    merged = json.loads((work / "tasks" / "plan.json").read_text())
    assert merged["erd_version"] == 2 and merged["version"] == 4
    by_id = {t["id"]: t for t in merged["tasks"]}
    assert by_id["T1"]["brief"] == "build a"
    assert by_id["T2"]["brief"] == "rebuild b"
    assert not (work / ".pipeline-state" / "plan-prior.json").exists()
    assert not (work / "tasks" / "plan-subtree.json").exists()


@pytest.mark.parametrize("reordered", [False, True])
@pytest.mark.parametrize("carried_brief", ["build a", "changes to carried work"])
def test_repair_synthesis_preserves_carried_work(tmp_path, carried_brief, reordered):
    """D-275: a carried brief that differs from the frozen one takes the frozen
    wording. Refusing sent the whole plan to the EM (Everything v93)."""
    pins = {node: task["file"] for task in SUB_FULL_PLAN["tasks"] for node in task["tests"]}
    work = plan_workdir(tmp_path, dict(SUB_CONTRACTS, test_mapping=pins), [json.dumps(SUB_GOOD_REPLY)])
    approved = work / "scripts/.approved"
    (approved / "test-nodeids").write_text("\n".join(SUB_NODEIDS))
    (approved / "DELTA-v2.json").write_text(json.dumps(SUB_DELTA))
    briefs = [dict(SUB_FULL_PLAN["tasks"][0], brief=carried_brief), *SUB_GOOD_REPLY["tasks"]]
    if reordered:
        briefs = [dict(t, id=label) for t, label in zip(briefs, ("T2", "T3", "T1"))]
    (approved / "ERD-DELTA-v2.md").write_text(
        "## Coder briefs (verbatim)\n" +
        "\n".join(f"### {t['id']} — {t['file']}\n{t['brief']}" for t in briefs)
        + "\n## Dependencies\n`src/b.py` depends on `src/a.py`\n"
        "`src/c.py` depends on `src/b.py`\n")
    (work / "tasks").mkdir()
    (work / "tasks/plan.json").write_text(json.dumps(SUB_PRIOR))
    result = run_drive_plan(work)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "CALLS=0" in result.stdout
    plan = json.loads((work / "tasks/plan.json").read_text())
    assert plan["version"] == SUB_PRIOR["version"] + 1
    assert plan["tasks"][0] == dict(SUB_PRIOR["tasks"][0], brief=carried_brief)
    expected = [dict(t, tests=sorted(t["tests"])) for t in SUB_GOOD_REPLY["tasks"]]
    actual = [dict(t, tests=sorted(t["tests"])) for t in plan["tasks"][1:]]
    assert actual == expected


def test_plan_subtree_first_rejected_merge_abandons_to_full(tmp_path):
    """P2-1 (amends D-91): the FIRST rejected subtree merge abandons subtree
    mode — revision two is a FULL-plan call, within the default
    MAX_PLAN_REVISIONS=2 budget. The old promise of two rejected merges was
    unreachable: `revs` and SUBTREE_ATTEMPTS increment in lockstep before the
    second attempt, so at the cap the budget die ran before the abandon
    branch ever could. Here reply 1 is a subtree reply the merge rejects
    (wrong keep-id — emitted verbatim as T9, D-97 id discipline), reply 2 is
    a valid FULL plan: the second call must be the full emission prompt, and
    both revisions must fit the budget."""
    work = plan_workdir(tmp_path, dict(SUB_CONTRACTS),
                        [json.dumps(bad_keep_id_reply()),
                         json.dumps(SUB_FULL_PLAN)])
    (work / "scripts" / ".approved" / "test-nodeids").write_text(
        "\n".join(SUB_NODEIDS) + "\n")
    (work / "scripts" / ".approved" / "DELTA-v2.json").write_text(
        json.dumps(SUB_DELTA))
    (work / "tasks").mkdir()
    (work / "tasks" / "plan.json").write_text(json.dumps(SUB_PRIOR))
    r = run_drive_plan(work)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "subtree re-plan armed" in r.stdout, r.stdout
    assert "abandoned after 1 rejected merge" in r.stdout, r.stdout
    assert (work / ".calls").read_text().strip() == "2", r.stdout
    subtree_prompt = (work / "prompts" / "1").read_text()
    full_prompt = (work / "prompts" / "2").read_text()
    assert "Delta re-plan" in subtree_prompt
    assert "Decompose the frozen ERD" in full_prompt, \
        "revision two must be the FULL emission prompt, not another subtree"
    assert "Delta re-plan" not in full_prompt
    assert "must keep the carried plan's id T2" in full_prompt, \
        "the merge rejection must be the feedback the EM's NEXT call carries"
    plan = json.loads((work / "tasks" / "plan.json").read_text())
    assert plan["erd_version"] == 2
    assert {t["file"] for t in plan["tasks"]} == \
        {"src/a.py", "src/b.py", "src/c.py"}


def test_plan_docs_only_delta_zero_em_calls(tmp_path):
    """A delta invalidating nothing merges the carried plan mechanically:
    ZERO EM calls, no plan-revision budget consumed, gate green."""
    contracts = dict(SUB_CONTRACTS, files=["src/a.py", "src/b.py"])
    work = plan_workdir(tmp_path, contracts, ["SHOULD-NEVER-BE-CALLED"])
    (work / "scripts" / ".approved" / "DELTA-v2.json").write_text(json.dumps(
        {"changed_contract_ids": [], "changed_tests": [],
         "changed_files": []}))
    (work / "tasks").mkdir()
    (work / "tasks" / "plan.json").write_text(json.dumps(SUB_PRIOR))
    r = run_drive_plan(work)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "no EM call" in r.stdout, r.stdout
    assert not (work / ".calls").exists(), r.stdout
    message = subprocess.check_output(["git", "log", "-1", "--format=%B"], cwd=work, text=True)
    assert "Swbp-Role: pipeline" in message and "Swbp-Role: em" not in message
    assert not (work / ".swbp-evidence").exists()
    merged = json.loads((work / "tasks" / "plan.json").read_text())
    assert merged["erd_version"] == 2 and merged["version"] == 4
    # budget untouched: the mechanical path never writes the counter
    assert not (work / ".pipeline-state" / "plan_revisions").exists()


# --- Cut 2: trivial one-file re-plan constructed mechanically (no EM) --------
# When the delta re-plans exactly ONE existing file with no contract changes
# and no new inventory files, no judgment survives for the EM to add: the
# carried task's brief and contracts still describe what the file does, the
# D-59 coder receives the file's current content anyway, and only the mapped
# node-ids change. --subtree-scope's trivial_construct flag drives this;
# --construct-one-file is the mechanical builder; ensure_plan wires them so
# a real trivial re-freeze consumes ZERO EM calls and no plan-revision
# budget. If the constructed plan fails validation, the escalation ladder
# (D-70) summons the EM at its consult rung — exactly where its judgment is
# real, not on the happy path where it isn't.

TRIVIAL_CONTRACTS = dict(SUB_CONTRACTS, files=["src/a.py", "src/b.py"])
TRIVIAL_DELTA = {                                    # only tests change
    "changed_contract_ids": [],
    "changed_tests": ["tests/test_b.py::test_two",
                      "tests/test_b.py::test_three"],
    "changed_files": ["src/b.py"],
}


def _trivial_scope_repo(tmp_path):
    """Same shape as subtree_repo but tuned to the trivial precondition:
    no new inventory files, no contract changes across the delta range."""
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps(TRIVIAL_CONTRACTS))
    (approved / "test-nodeids").write_text("\n".join(SUB_NODEIDS[:3]) + "\n")
    (approved / "VERSION").write_text("2\n")
    (approved / "DELTA-v2.json").write_text(json.dumps(TRIVIAL_DELTA))
    (tmp_path / "tasks").mkdir()
    (tmp_path / ".pipeline-state").mkdir()
    (tmp_path / ".pipeline-state" / "plan-prior.json").write_text(
        json.dumps(SUB_PRIOR))
    return tmp_path


def test_subtree_scope_flags_trivial_construct(tmp_path):
    """One re-emit, no new files, no contract changes across any delta —
    trivial_construct fires."""
    repo = _trivial_scope_repo(tmp_path)
    s = json.loads(run_scope(repo, "scripts/.approved/DELTA-v2.json").stdout)
    assert s["trivial_construct"] is True
    assert s["reemit"] == [{"file": "src/b.py", "keep_id": "T2"}]
    assert s["new_files"] == []
    assert s["em_needed"] is True                    # still an EM path in principle


def test_subtree_scope_trivial_off_when_contracts_change(tmp_path):
    """Contract changes are the exact case a carried brief may not still
    describe — trivial_construct must NOT fire even for a one-file re-plan.
    Checked across MULTIPLE deltas (skip-behind restart)."""
    repo = _trivial_scope_repo(tmp_path)
    # A second delta in the range carrying a contract change — nothing to
    # hit in the tasks (no ids overlap), so scope still has one reemit,
    # but trivial_construct must recognize the contract shift.
    (repo / "d2.json").write_text(json.dumps(
        {"changed_contract_ids": ["route-nonexistent"],
         "changed_tests": [], "changed_files": []}))
    s = json.loads(run_scope(
        repo, "scripts/.approved/DELTA-v2.json", "d2.json").stdout)
    assert s["reemit"] == [{"file": "src/b.py", "keep_id": "T2"}]
    assert s["trivial_construct"] is False


def test_subtree_scope_trivial_off_with_new_files(subtree_repo):
    """A new inventory file needs contract selection judgment (which
    contract ids does it implement?) — the shell cannot make that call, so
    trivial_construct stays False when new_files is non-empty."""
    s = _scoped(subtree_repo)
    assert s["new_files"] == ["src/c.py"]
    assert s["trivial_construct"] is False


def run_construct(repo, *delta_paths):
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--construct-one-file",
         ".pipeline-state/plan-prior.json",
         ".pipeline-state/subtree-scope.json", *delta_paths],
        cwd=repo, capture_output=True, text=True,
    )


def test_construct_one_file_carries_prior_brief_and_contracts(tmp_path):
    """The mechanical builder reuses the prior task's brief, contracts,
    and depends_on verbatim; only tests are refreshed. The output is
    subtree-shaped so --merge-subtree consumes it exactly as an EM reply."""
    repo = _trivial_scope_repo(tmp_path)
    _scoped(repo, "scripts/.approved/DELTA-v2.json")
    r = run_construct(repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    reply = json.loads(r.stdout)
    assert len(reply["tasks"]) == 1
    t = reply["tasks"][0]
    assert t["id"] == "T2" and t["file"] == "src/b.py"
    assert t["brief"] == "build b"                   # prior brief carried
    assert t["depends_on"] == ["T1"]
    assert set(t["tests"]) == {                      # scope's map_nodeids
        "tests/test_b.py::test_two",
        "tests/test_b.py::test_three"}


def test_construct_one_file_prefers_latest_tpm_verbatim_brief(tmp_path):
    """A behavioral delta's verbatim brief is authoritative over a prior
    task brief; carrying the old brief sends the coder to implement yesterday's
    change and burns the ladder against tests for today's change."""
    repo = _trivial_scope_repo(tmp_path)
    (repo / "scripts" / ".approved" / "ERD-DELTA-v2.md").write_text(
        "# ERD-DELTA v2\n\n"
        "## Coder briefs (verbatim)\n\n"
        "### T2 — src/b.py (edit existing file)\n\n"
        "Read the 409 detail fields and render a readable conflict.\n\n"
        "## Task DAG\n\nTask order: T2 (`src/b.py`).\n"
    )
    _scoped(repo, "scripts/.approved/DELTA-v2.json")
    r = run_construct(repo, "scripts/.approved/DELTA-v2.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    task = json.loads(r.stdout)["tasks"][0]
    assert task["brief"] == \
        "Read the 409 detail fields and render a readable conflict."


def test_construct_one_file_refuses_non_trivial_scope(subtree_repo):
    """A scope with a new file (or contract changes) is not trivial —
    the mode refuses so callers cannot hand-fabricate over EM judgment."""
    _scoped(subtree_repo)                            # SUB scope has new_files
    r = run_construct(subtree_repo)
    assert r.returncode == 1
    assert "not trivial_construct" in r.stderr, r.stderr


def test_construct_one_file_merges_to_valid_plan(tmp_path):
    """End-to-end mechanical path: construct + merge = a plan that passes
    the FULL validate() gate unchanged, same guarantee as the EM path."""
    repo = _trivial_scope_repo(tmp_path)
    _scoped(repo, "scripts/.approved/DELTA-v2.json")
    r = run_construct(repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    (repo / "tasks" / "plan-subtree.json").write_text(r.stdout)
    m = run_merge(repo, "tasks/plan-subtree.json")
    assert m.returncode == 0, (m.stdout, m.stderr)
    v = subprocess.run([sys.executable, str(VALIDATE_PLAN)],
                       cwd=repo, capture_output=True, text=True)
    assert v.returncode == 0, (v.stdout, v.stderr)
    merged = json.loads((repo / "tasks" / "plan.json").read_text())
    by_id = {t["id"]: t for t in merged["tasks"]}
    assert by_id["T1"]["brief"] == "build a"         # carried byte-identical
    assert by_id["T2"]["brief"] == "build b"         # prior brief reused
    assert set(by_id["T2"]["tests"]) == {
        "tests/test_b.py::test_two",
        "tests/test_b.py::test_three"}


# --- D-107: ERD-DELTA.md is the checked current-milestone artifact ----------
# The standing ERD grew big enough that per-milestone freeze diffs were no
# longer reviewable — testchat let five straight refreezes (v60-v64) through
# a rubber-stamped y/N. Split: ERD.md carries the standing architecture,
# ERD-DELTA.md carries the per-delta ACs/mapping/inventory changes; both
# pinned in one freeze. Machinery is minimal (accept, whitelist, diff-show,
# manifest-pin, D-89 union) plus a required behavioral-delta contract. These
# tests pin acceptance, rejection, coverage, and stale-delta retirement.


def test_refreeze_accepts_and_pins_erd_delta(freezable_repo):
    """Stage an ERD-DELTA.md alongside the existing artifacts. The whole
    apply path must complete and the manifest must pin the new file, so
    any post-freeze mutation of ERD-DELTA.md would trip the same
    tamper-detection gate that guards every other frozen artifact."""
    (freezable_repo / "scripts" / ".approved" / "incoming"
     / "ERD-DELTA.md").write_text(
        VALID_ERD_DELTA.replace("None.\n\n## Superseded", "AC-1\n\n## Superseded"))
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    approved = freezable_repo / "scripts" / ".approved"
    assert (approved / "ERD-DELTA.md").read_text().startswith("# Current milestone"), \
        "ERD-DELTA.md must install to scripts/.approved/"
    assert (approved / "ERD-DELTA-v2.md").read_text() == \
        (approved / "ERD-DELTA.md").read_text(), \
        "each freeze must preserve its immutable active-range instruction slice"
    manifest = (approved / "frozen-manifest").read_text()
    assert "scripts/.approved/ERD-DELTA.md" in manifest, manifest
    assert "scripts/.approved/ERD-DELTA-v2.md" in manifest, manifest
    delta = json.loads((approved / "DELTA-v2.json").read_text())
    assert delta["inventory_files"] == [], (
        "a freeze without a contracts scope declaration must not inherit "
        "the prior freeze's standing inventory"
    )
    assert delta["retired_tests"] == []


def test_refreeze_rejects_unexpected_staging_path(freezable_repo):
    """The whitelist keeps every other filename out — staging a stray
    file must still fail-closed, not slip through because we widened the
    whitelist for ERD-DELTA.md."""
    (freezable_repo / "scripts" / ".approved" / "incoming"
     / "ERD-OTHER.md").write_text("stray\n")
    d = subprocess.run(
        ["bash", "scripts/refreeze.sh", "--diff", "scripts/.approved/incoming"],
        cwd=freezable_repo, capture_output=True, text=True,
    )
    assert d.returncode != 0, (d.stdout, d.stderr)
    combined = d.stdout + d.stderr
    assert "unexpected files" in combined and "ERD-OTHER.md" in combined


def test_refreeze_behavior_delta_requires_fresh_erd_delta(freezable_repo):
    """The M32 failure shape: changed tests plus a carried old delta may not
    reach approval without a freshly staged current-change artifact."""
    (freezable_repo / "scripts" / ".approved" / "incoming"
     / "ERD-DELTA.md").unlink()
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "behavioral re-freeze must stage ERD-DELTA.md" in combined


def test_refreeze_delta_requires_sections_ac_ids_and_files(freezable_repo):
    """A token delta file is not enough: new AC ids and the TPM's editable
    file declaration must be traceable in the current-milestone design."""
    approved = freezable_repo / "scripts" / ".approved"
    (approved / "incoming" / "tests" / "test_delta.py").write_text(
        "# AC-133\n"
        "def test_selector_unlocked():\n"
        "    assert True\n"
    )
    contracts = json.loads((approved / "contracts.json").read_text())
    contracts["erd_version"] = 2
    contracts["changed_files"] = ["src/static/catalog.js"]
    (approved / "incoming" / "contracts.json").write_text(json.dumps(contracts))
    (approved / "incoming" / "ERD-DELTA.md").write_text(
        "# Incomplete delta\n\n## Changed acceptance criteria\n")
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "missing required section" in combined
    assert "AC-133" in combined
    assert "src/static/catalog.js" in combined


def test_refreeze_docs_only_retires_previous_erd_delta(freezable_repo):
    """A non-behavioral freeze must not leave the previous milestone's delta
    in the next EM context."""
    approved = freezable_repo / "scripts" / ".approved"
    (approved / "incoming" / "tests" / "test_delta.py").unlink()
    (approved / "incoming" / "ERD-DELTA.md").unlink()
    (approved / "incoming" / "ERD.md").write_text("# Standing ERD wording\n")
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not (approved / "ERD-DELTA.md").exists()
    assert "ERD-DELTA.md" not in (approved / "frozen-manifest").read_text()


def test_refreeze_byte_identical_test_excluded_from_delta(freezable_repo):
    """S4: a whole-suite TPM return re-stages a byte-identical test file.
    The byte-identical filter must exclude it from the delta — M33's subtree
    invalidation re-executed completed tasks because restaged identical tests
    widened changed_tests."""
    approved = freezable_repo / "scripts" / ".approved"
    existing = (freezable_repo / "tests" / "test_carried.py").read_text()
    (approved / "incoming" / "tests" / "test_carried.py").write_text(existing)
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "test_carried" not in r.stdout, (
        "byte-identical restaged test appeared in the diff — "
        "the M33 subtree-invalidation class is not guarded"
    )


def test_refreeze_rejects_ac_without_postcondition(freezable_repo):
    """S5: a staged PRD carrying a state-changing AC without a 'such that'
    post-condition clause must halt the freeze."""
    approved = freezable_repo / "scripts" / ".approved"
    (approved / "incoming" / "PRD.md").write_text(
        "# Product Requirements\n\n"
        "## Features\n\n"
        "- AC-50: WHEN the admin clicks unload, the system SHALL terminate "
        "the process and return {status: unloaded}\n"
    )
    (approved / "incoming" / "ERD-DELTA.md").write_text(
        "# Current milestone\n\n"
        "## Changed acceptance criteria\n\nAC-50\n\n"
        "## Superseded acceptance criteria\n\nNone.\n\n"
        "## Changed files\n\n- src/app.py\n\n"
        "## Test-to-file mapping\n\nNo new mapping.\n"
    )
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "S5" in combined
    assert "AC-50" in combined


def test_refreeze_accepts_ac_with_postcondition(freezable_repo):
    """S5: a state-changing AC with a 'such that' clause passes the lint."""
    approved = freezable_repo / "scripts" / ".approved"
    (approved / "incoming" / "PRD.md").write_text(
        "# Product Requirements\n\n"
        "## Features\n\n"
        "- AC-50: WHEN the admin clicks unload, the system SHALL terminate "
        "the process such that the health endpoint returns 503\n"
    )
    (approved / "incoming" / "ERD-DELTA.md").write_text(
        "# Current milestone\n\n"
        "## Changed acceptance criteria\n\nAC-50\n\n"
        "## Superseded acceptance criteria\n\nNone.\n\n"
        "## Changed files\n\n- src/app.py\n\n"
        "## Test-to-file mapping\n\n" + _PIN_ROW("test_param")
    )
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_refreeze_rejects_whole_world_mock(freezable_repo):
    """S6 check 1: a STAGED test mocking every URL (the v58 class) must
    halt the freeze."""
    (freezable_repo / "scripts" / ".approved" / "incoming" / "tests"
     / "test_delta.py").write_text(
        "from unittest.mock import MagicMock\n"
        "\n"
        "import httpx\n"
        "\n"
        "\n"
        "def test_delta():\n"
        "    httpx.get = MagicMock(return_value=MagicMock(status_code=200))\n"
        "    assert True\n"
    )
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "S6" in combined
    assert "answers every URL" in combined


def test_refreeze_allows_carried_whole_world_mock(freezable_repo):
    """S6 check 1 grandfathering: an untouched carried-forward test with a
    legacy whole-world mock must NOT halt a freeze the delta does not
    touch (9 such patterns exist in the live frozen suite — the gate is
    scoped to delta-touched tests, D-128 amend, and a hard halt on old
    content would freeze the pipeline)."""
    (freezable_repo / "tests" / "test_carried.py").write_text(
        "from unittest.mock import MagicMock\n"
        "\n"
        "import httpx\n"
        "\n"
        "\n"
        "def test_carried():\n"
        "    httpx.get = MagicMock(return_value=MagicMock(status_code=200))\n"
        "    assert True\n"
    )
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "S6" not in r.stdout + r.stderr


def test_refreeze_rejects_carried_citing_new_ac(freezable_repo):
    """S6 check 2: a carried test citing an AC this delta adds must halt."""
    approved = freezable_repo / "scripts" / ".approved"
    (freezable_repo / "tests" / "test_carried.py").write_text(
        '"""AC-100: the carried assumption this test pins predates the AC."""\n'
        "\n"
        "def test_carried():\n"
        "    assert True\n"
    )
    (approved / "incoming" / "PRD.md").write_text(
        "# Product Requirements\n\n"
        "## Features\n\n"
        "- AC-100: spawn a second model only when the slot is free such that "
        "a readiness probe on its port answers 200\n"
    )
    (approved / "incoming" / "ERD-DELTA.md").write_text(
        "# Current milestone\n\n"
        "## Changed acceptance criteria\n\nAC-100\n\n"
        "## Superseded acceptance criteria\n\nNone.\n\n"
        "## Changed files\n\n- src/app.py\n\n"
        "## Test-to-file mapping\n\nNo new mapping.\n"
    )
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    combined = r.stdout + r.stderr
    assert "S6" in combined
    assert "AC-100" in combined
    assert "carried-forward" in combined


def test_refreeze_accepts_url_aware_httpx_mock(freezable_repo):
    """S6 check 1 acceptance: a URL-scoped httpx.get fake inside a STAGED
    test passes the lint (the post-v59 shape — the fake discriminates on
    the requested URL)."""
    (freezable_repo / "scripts" / ".approved" / "incoming" / "tests"
     / "test_delta.py").write_text(
        "from unittest.mock import MagicMock\n"
        "\n"
        "import httpx\n"
        "\n"
        "\n"
        "def fake_get(url, *args, **kwargs):\n"
        "    if url.endswith('/ready'):\n"
        "        response = MagicMock()\n"
        "        response.status_code = 200\n"
        "        return response\n"
        "    return httpx.get(url, *args, **kwargs)\n"
        "\n"
        "def test_delta(monkeypatch):\n"
        "    monkeypatch.setattr(httpx, 'get', fake_get)\n"
        "    assert True\n"
    )
    (freezable_repo / "scripts" / ".approved" / "incoming"
     / "ERD-DELTA.md").write_text(VALID_ERD_DELTA + _PIN_ROW("test_delta"))
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "S6" not in r.stdout + r.stderr


def test_refreeze_no_longer_warns_oversized_erd_section(freezable_repo):
    """S7 was retired per D-85 (dead-weight advisory: it predicted exactly the
    plan gate's harder MAX_BRIEF_CHARS rejection, never blocked a freeze, and
    produced no behavioral change). An oversized ERD section now freezes with
    NO S7 warning — the absence assertion is the detection (Rule 6)."""
    approved = freezable_repo / "scripts" / ".approved"
    big_section = "x " * 700  # 1400 chars
    (approved / "incoming" / "ERD.md").write_text(
        "# ERD\n\n"
        "## Small section\n\nShort content.\n\n"
        f"## Oversized section\n\n{big_section}\n"
    )
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "WARNING (S7)" not in r.stdout + r.stderr


def test_tpm_shuttle_carries_erd_delta_end_to_end(tmp_path):
    """The chat-side TPM must receive the frozen delta doc and be able to
    return its replacement through the same sentinel shuttle."""
    (tmp_path / "scripts" / "schemas").mkdir(parents=True)
    (tmp_path / "scripts" / ".approved").mkdir()
    (tmp_path / "docs").mkdir()
    for name in ("tpm-pack.sh", "tpm-unpack.sh", "context-budget.py"):
        target = tmp_path / "scripts" / name
        target.write_bytes((SCRIPTS / name).read_bytes())
    policy = SCRIPTS / "spec_artifacts.py"
    if policy.exists():
        (tmp_path / "scripts" / policy.name).write_bytes(policy.read_bytes())
    (tmp_path / "docs" / "TPM-ROLE.md").write_text("TPM role\n")
    (tmp_path / "scripts" / "schemas" / "contracts.schema.json").write_text("{}\n")
    approved = tmp_path / "scripts" / ".approved"
    (approved / "VERSION").write_text("4\n")
    (approved / "PRD.md").write_text("# PRD\n")
    (approved / "ERD.md").write_text("# Standing ERD\n")
    (approved / "ERD-DELTA.md").write_text("# Frozen delta marker\n")
    (approved / "contracts.json").write_text("{}\n")

    packed = subprocess.run(
        ["bash", "scripts/tpm-pack.sh"], cwd=tmp_path,
        capture_output=True, text=True,
    )
    assert packed.returncode == 0, (packed.stdout, packed.stderr)
    assert "CONTEXT FILE: scripts/.approved/ERD-DELTA.md" in packed.stdout
    assert "# Frozen delta marker" in packed.stdout
    assert "ERD-DELTA.md" in packed.stdout.split("Allowed paths ONLY:", 1)[1]

    reply = (
        "=== FILE: ERD-DELTA.md ===\n"
        "# Replacement delta\n"
        "=== END FILE ===\n"
    )
    unpacked = subprocess.run(
        ["bash", "scripts/tpm-unpack.sh"], cwd=tmp_path, input=reply,
        capture_output=True, text=True,
    )
    assert unpacked.returncode == 0, (unpacked.stdout, unpacked.stderr)
    assert (approved / "incoming" / "ERD-DELTA.md").read_text() == \
        "# Replacement delta\n"


def _unpack_repo(tmp_path):
    (tmp_path / "scripts" / ".approved").mkdir(parents=True)
    for name in ("tpm-unpack.sh", "spec_artifacts.py"):
        (tmp_path / "scripts" / name).write_bytes((SCRIPTS / name).read_bytes())
    return tmp_path / "scripts" / ".approved" / "incoming"


def _unpack(repo, reply, *args):
    return subprocess.run(
        ["bash", "scripts/tpm-unpack.sh", *args], cwd=repo, input=reply,
        capture_output=True, text=True,
        env={k: v for k, v in os.environ.items()
             if k not in ("SWBP_APP_ROOT", "SWBP_PLANE_SNAPSHOT")},
    )


def test_tpm_unpack_force_keeps_staging_when_the_replacement_is_invalid(tmp_path):
    """Review 2026-12-06 (P1): --force deleted the staged spec BEFORE
    validating the replacement, so a malformed reply erased a valid PRD."""
    incoming = _unpack_repo(tmp_path)
    good = "=== FILE: PRD.md ===\n# Valid PRD\n=== END FILE ===\n"
    r = _unpack(tmp_path, good)
    assert r.returncode == 0, r.stderr
    for bad in ("no blocks at all\n",
                "=== FILE: src/app.py ===\nx = 1\n=== END FILE ===\n",
                "=== FILE: ERD.md ===\n\n=== END FILE ===\n"):
        r = _unpack(tmp_path, bad, "--force")
        assert r.returncode != 0, bad
        assert (incoming / "PRD.md").read_text() == "# Valid PRD\n", bad
        assert sorted(p.name for p in incoming.iterdir()) == ["PRD.md"], bad


def test_tpm_unpack_force_replaces_staging_with_a_valid_reply(tmp_path):
    incoming = _unpack_repo(tmp_path)
    r = _unpack(tmp_path, "=== FILE: PRD.md ===\n# Old\n=== END FILE ===\n")
    assert r.returncode == 0, r.stderr
    r = _unpack(tmp_path, "=== FILE: ERD.md ===\n# New\n=== END FILE ===\n",
                "--force")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in incoming.iterdir()) == ["ERD.md"]
    assert (incoming / "ERD.md").read_text() == "# New\n"
    assert "staged: scripts/.approved/incoming/ERD.md" in r.stdout


def test_tpm_unpack_without_force_refuses_and_keeps_staging(tmp_path):
    incoming = _unpack_repo(tmp_path)
    _unpack(tmp_path, "=== FILE: PRD.md ===\n# Old\n=== END FILE ===\n")
    r = _unpack(tmp_path, "=== FILE: ERD.md ===\n# New\n=== END FILE ===\n")
    assert r.returncode != 0 and "--force" in r.stderr
    assert sorted(p.name for p in incoming.iterdir()) == ["PRD.md"]


def test_tpm_unpack_rejects_a_truncated_reply(tmp_path):
    """Review 2026-12-06 (P2): a complete PRD followed by an ERD with no
    END marker exited 0 and staged only the PRD — the ERD change was lost
    silently. An opener outside every complete block rejects the reply."""
    incoming = _unpack_repo(tmp_path)
    reply = ("=== FILE: PRD.md ===\n# PRD\n=== END FILE ===\n"
             "=== FILE: ERD.md ===\n# ERD, cut off here\n")
    r = _unpack(tmp_path, reply)
    assert r.returncode != 0
    assert "ERD.md" in r.stderr and "incomplete" in r.stderr
    assert not incoming.exists() or not any(incoming.iterdir())


def test_tpm_unpack_allows_an_opener_line_inside_file_content(tmp_path):
    """A file may quote the reply format; an opener INSIDE a complete
    block is content, not an unclosed block."""
    incoming = _unpack_repo(tmp_path)
    reply = ("=== FILE: ERD.md ===\n# ERD\n=== FILE: example.md ===\n"
             "=== END FILE ===\n")
    r = _unpack(tmp_path, reply)
    assert r.returncode == 0, r.stderr
    assert "=== FILE: example.md ===" in (incoming / "ERD.md").read_text()


def test_spec_artifact_policy_is_shared_by_all_shuttle_boundaries():
    """The refreeze, pack, and unpack allowlists previously drifted twice.
    All three runtime boundaries must consume one policy module."""
    policy = SCRIPTS / "spec_artifacts.py"
    assert policy.exists(), "missing shared spec-artifact policy"
    for name in ("refreeze.sh", "tpm-pack.sh", "tpm-unpack.sh",
                 "tpm-agent.sh"):
        source = (SCRIPTS / name).read_text()
        assert "spec_artifacts" in source, f"{name} bypasses shared policy"
    allowed = subprocess.run(
        [sys.executable, str(policy), "check",
         "ERD-DELTA.md", "tests/fixtures/provider.json"],
        capture_output=True, text=True,
    )
    assert allowed.returncode == 0, allowed.stderr
    traversal = subprocess.run(
        [sys.executable, str(policy), "check", "tests/../src/secret.py"],
        capture_output=True, text=True,
    )
    assert traversal.returncode != 0


def test_onboarding_prints_the_model_override_names_llm_call_reads():
    """Onboarding must teach SWBP_<ROLE>_MODEL, not the transposed names
    that llm-call ignores."""
    for name in ("new-project.sh",):
        source = (SCRIPTS / name).read_text()
        assert "SWBP_EM_MODEL" in source
        assert "SWBP_CODER_MODEL" in source
        assert "SWBP_MODEL_EM" not in source
        assert "SWBP_MODEL_CODER" not in source




# --- Group 2 oracle gaps (2b-ext survivors): drive the unexercised branches ---
# Unlike Group 1 (pin the mutated source text), each fixture here actually
# DRIVES the code into the branch and asserts the behavior, so the surviving
# mutant (which inverts/removes the branch) now fails the suite.

def test_group2_tpm_agent_default_mode_uses_repo_settings_file(tmp_path):
    """tpm-agent.sh default (repo) mode must launch claude with the repo
    settings file. The 2b-ext survivor swapped
    `scripts/tpm-agent-settings.json` for `...-missing.json`, which would point
    the TPM agent at a settings file that does not exist. A fake `claude` on
    PATH records its argv so the exact --settings value is observable."""
    repo = tmp_path / "proj"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "tpm-agent.sh", repo / "scripts" / "tpm-agent.sh")
    shutil.copy(SCRIPTS / "spec_artifacts.py", repo / "scripts" / "spec_artifacts.py")
    (repo / "docs").mkdir()
    (repo / "docs" / "TPM-ROLE.md").write_text("# TPM role\n")
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    claude = fakebin / "claude"
    claude.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$CLAUDE_ARGS_OUT"\n')
    claude.chmod(0o755)
    args_out = tmp_path / "claude-args.txt"
    env = dict(os.environ)
    env["PATH"] = f"{fakebin}:{env['PATH']}"
    env["CLAUDE_ARGS_OUT"] = str(args_out)
    r = subprocess.run(
        ["bash", str(repo / "scripts" / "tpm-agent.sh")],
        cwd=repo, env=env, capture_output=True, text=True,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    recorded = args_out.read_text()
    assert "scripts/tpm-agent-settings.json" in recorded, recorded
    assert "tpm-agent-settings-missing.json" not in recorded, recorded


def test_group2_tpm_agent_view_mode_uses_view_settings_file(tmp_path):
    """tpm-agent.sh --view must launch claude with the VIEW settings file.
    The 2b-ext survivor inverted `= view` to `!= view`, so --view fell through
    to the DEFAULT settings file silently. A fake `claude` on PATH records its
    argv so the exact --settings value is observable; scripts/tpm-view.sh is
    stubbed because only the .tpm/view directory must exist for the cd."""
    repo = tmp_path / "proj"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "tpm-agent.sh", repo / "scripts" / "tpm-agent.sh")
    shutil.copy(SCRIPTS / "spec_artifacts.py", repo / "scripts" / "spec_artifacts.py")
    (repo / "docs").mkdir()
    (repo / "docs" / "TPM-ROLE.md").write_text("# TPM role\n")
    view_sh = repo / "scripts" / "tpm-view.sh"
    view_sh.write_text("#!/usr/bin/env bash\nmkdir -p .tpm/view\n")
    view_sh.chmod(0o755)
    (repo / "scripts" / "tpm-view-settings.json").write_text("{}\n")
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    claude = fakebin / "claude"
    claude.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$CLAUDE_ARGS_OUT"\n')
    claude.chmod(0o755)
    args_out = tmp_path / "claude-args.txt"
    env = dict(os.environ)
    env["PATH"] = f"{fakebin}:{env['PATH']}"
    env["CLAUDE_ARGS_OUT"] = str(args_out)
    r = subprocess.run(
        ["bash", str(repo / "scripts" / "tpm-agent.sh"), "--view"],
        cwd=repo, env=env, capture_output=True, text=True,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    recorded = args_out.read_text()
    # D-186 stage A: resolved from the plane root (absolute), not cwd-relative
    assert "/scripts/tpm-view-settings.json" in recorded, recorded
    assert "scripts/tpm-agent-settings.json" not in recorded, recorded


def _split_plane_and_app(tmp_path, scripts):
    """A builder-targeted layout (D-186): the plane holds scripts/ and
    docs/TPM-ROLE.md; the app holds neither."""
    plane, app = tmp_path / "plane", tmp_path / "app"
    (plane / "scripts").mkdir(parents=True)
    (plane / "docs").mkdir()
    (plane / "docs" / "TPM-ROLE.md").write_text("# plane role\n")
    for name in scripts:
        shutil.copy(SCRIPTS / name, plane / "scripts" / name)
    (app / "tests").mkdir(parents=True)
    (app / "tests" / "test_a.py").write_text("def test_a(): assert 1\n")
    env = {k: v for k, v in os.environ.items() if k != "SWBP_PLANE_SNAPSHOT"}
    env["SWBP_APP_ROOT"] = str(app)
    return plane, app, env


def test_tpm_view_takes_the_role_from_the_plane(tmp_path):
    """Review 2026-12-06: tpm-view read docs/TPM-ROLE.md from the APP, so a
    builder-targeted app got a view without the role doc, and exit 0."""
    plane, app, env = _split_plane_and_app(
        tmp_path, ("tpm-view.sh", "spec_artifacts.py"))
    r = subprocess.run(["bash", str(plane / "scripts" / "tpm-view.sh")],
                       cwd=app, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (app / ".tpm" / "view" / "TPM-ROLE.md").read_text() == "# plane role\n"
    (plane / "docs" / "TPM-ROLE.md").unlink()
    r = subprocess.run(["bash", str(plane / "scripts" / "tpm-view.sh")],
                       cwd=app, env=env, capture_output=True, text=True)
    assert r.returncode != 0
    assert "TPM-ROLE.md" in r.stderr


def test_tpm_agent_repo_mode_reads_the_role_from_the_plane(tmp_path):
    """Review 2026-12-06: repo mode told the agent to read docs/TPM-ROLE.md,
    which a builder-targeted app does not have. The role is copied from the
    plane into the app's .tpm/ and the prompt names that copy."""
    plane, app, env = _split_plane_and_app(
        tmp_path, ("tpm-agent.sh", "spec_artifacts.py"))
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    claude = fakebin / "claude"
    claude.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$CLAUDE_ARGS_OUT"\n')
    claude.chmod(0o755)
    args_out = tmp_path / "claude-args.txt"
    env["PATH"] = f"{fakebin}:{env['PATH']}"
    env["CLAUDE_ARGS_OUT"] = str(args_out)
    r = subprocess.run(["bash", str(plane / "scripts" / "tpm-agent.sh")],
                       cwd=app, env=env, capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (app / ".tpm" / "TPM-ROLE.md").read_text() == "# plane role\n"
    recorded = args_out.read_text()
    assert "read .tpm/TPM-ROLE.md" in recorded
    assert "docs/TPM-ROLE.md" not in recorded


def _preflight_run(tmp_path, seat_check_rc=None, mapped=()):
    """Run new-project.sh's real preflight against a throwaway builder
    (D-218: the app is created as a SIBLING of the builder, inside
    tmp_path). A PATH-stubbed curl lists one loaded model and answers any
    chat call with a reasoning-only reply. HOME is isolated so the real
    models.env is never read. With `seat_check_rc`, the builder carries a
    stub seat-check.sh that records its role and exits with that code."""
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    curl = fakebin / "curl"
    curl.write_text(
        "#!/usr/bin/env bash\n"
        "case \"$*\" in\n"
        "  */v1/models*) echo '{\"data\":[{\"id\":\"thinking-local\"}]}' ;;\n"
        "  *) echo '{\"choices\":[{\"message\":{\"content\":\"\","
        "\"reasoning_content\":\"let me think\"}}]}' ;;\n"
        "esac\n",
    )
    curl.chmod(0o755)
    builder = tmp_path / "builder"
    (builder / "scripts").mkdir(parents=True)
    (builder / "app-template" / ".github" / "workflows").mkdir(parents=True)
    (builder / "app-template" / ".github" / "workflows" / "ci.yml").write_text(
        "name: ci\n")
    (builder / "CLAUDE.md").write_text("# CLAUDE\n")
    shutil.copy2(SCRIPTS / "milestone_plane.py", builder / "scripts")
    swbp = builder / "scripts" / "swbp"
    swbp.write_text("#!/usr/bin/env bash\nexit 0\n")
    swbp.chmod(0o755)
    calls = tmp_path / "seat-calls.txt"
    if seat_check_rc is not None:
        sc = builder / "scripts" / "seat-check.sh"
        sc.write_text(f'#!/usr/bin/env bash\necho "$1" >> "{calls}"\n'
                      f"exit {seat_check_rc}\n")
        sc.chmod(0o755)
    ident = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=builder, check=True)
    subprocess.run(["git", "add", "-A"], cwd=builder, check=True)
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "b"],
                   cwd=builder, check=True, env={**os.environ, **ident})
    env = {k: v for k, v in os.environ.items()
           if k not in ("SWBP_CODER_MODEL", "SWBP_EM_MODEL")}
    env.update(ident)
    env["HOME"] = str(tmp_path / "home")
    env["PATH"] = f"{fakebin}:{env['PATH']}"
    for role in mapped:
        env[f"SWBP_{role.upper()}_MODEL"] = f"{role}-model"
    r = subprocess.run(
        ["bash", str(SCRIPTS / "new-project.sh"), "proj", "--from", str(builder)],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    seen = calls.read_text().split() if calls.exists() else []
    return r, seen


def test_new_project_preflight_does_not_refuse_a_reasoning_reply(tmp_path):
    """Review 2026-12-06: the old 5-token probe refused any reply with text
    in reasoning_content, which Rule 1 allows when the artifact arrives in
    content. With no seat mapped the preflight only checks that a model is
    loaded, and says the seat checks are still to run."""
    r, seen = _preflight_run(tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "THINKING" not in r.stdout + r.stderr
    assert "coder seat not mapped yet" in r.stdout
    assert "em seat not mapped yet" in r.stdout
    assert seen == []


def test_new_project_preflight_runs_the_seat_check_for_mapped_seats(tmp_path):
    r, seen = _preflight_run(tmp_path, seat_check_rc=0, mapped=("coder", "em"))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert seen == ["coder", "em"]


def test_new_project_preflight_refuses_a_seat_the_seat_check_refuses(tmp_path):
    r, seen = _preflight_run(tmp_path, seat_check_rc=1, mapped=("coder",))
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert seen == ["coder"]
    assert "Rule 1 admission test" in r.stderr
    assert not (tmp_path / "proj").exists(), "a refused preflight must create nothing"


def _extract_shell_function(path, name):
    """Pull a single bash function out of a control-plane script at runtime
    (anti-drift: always the live source), failing loudly if its shape changes."""
    lines = Path(path).read_text().splitlines()
    start = next((i for i, ln in enumerate(lines)
                  if ln.startswith(f"{name}()")), None)
    assert start is not None, f"{name} not found in {path}"
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1])


@pytest.mark.parametrize("override_host,override_port,expected", [
    (None, None, "seat-host.invalid\n5678\n"),
    ("operator-host.invalid", None, "operator-host.invalid\n5678\n"),
    (None, "6789", "seat-host.invalid\n6789\n"),
    ("operator-host.invalid", "6789", "operator-host.invalid\n6789\n"),
])
def test_orchestrate_preflight_resolves_models_env_endpoint(
        tmp_path, override_host, override_port, expected):
    """D-180: the early /v1/models probe must target the configured seat
    endpoint, with explicit per-run host/port overrides winning separately."""
    config = tmp_path / ".config" / "sw-dev-blueprint"
    config.mkdir(parents=True)
    (config / "models.env").write_text(
        "SANDBOX_LLM_HOST=seat-host.invalid\nSANDBOX_LLM_PORT=5678\n"
    )
    function = _extract_shell_function(ORCHESTRATE, "resolve_llm_endpoint")
    env = dict(os.environ)
    env["HOME"] = str(tmp_path)
    for key, value in (
        ("SANDBOX_LLM_HOST", override_host),
        ("SANDBOX_LLM_PORT", override_port),
    ):
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    r = subprocess.run(
        ["bash", "-c", function + "\nresolve_llm_endpoint\n"
         "printf '%s\\n%s\\n' \"$SANDBOX_LLM_HOST\" \"$SANDBOX_LLM_PORT\""],
        env=env, capture_output=True, text=True,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.stdout == expected

    source = ORCHESTRATE.read_text()
    start = source.index("# Fail fast on an unreachable local LLM")
    preflight = source[start:source.index("check_ci_health", start)]
    assert preflight.index("resolve_llm_endpoint") < preflight.index("curl -sf")


def test_orchestrate_preflight_endpoint_defaults_without_models_env(tmp_path):
    """The documented localhost:1234 fallback remains intact."""
    function = _extract_shell_function(ORCHESTRATE, "resolve_llm_endpoint")
    env = dict(os.environ)
    env["HOME"] = str(tmp_path)
    env.pop("SANDBOX_LLM_HOST", None)
    env.pop("SANDBOX_LLM_PORT", None)
    r = subprocess.run(
        ["bash", "-c", function + "\nresolve_llm_endpoint\n"
         "printf '%s\\n%s\\n' \"$SANDBOX_LLM_HOST\" \"$SANDBOX_LLM_PORT\""],
        env=env, capture_output=True, text=True,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.stdout == "localhost\n1234\n"




# --- D-263: one model-endpoint resolution for every seat --------------------
# Everything M3.5: em_smoke_probe sourced models.env into the orchestrator,
# replacing the run's exported port (:8302, live) with the file's stale :8301.

def _smoke_harness(tmp_path, llm_call_body):
    config = tmp_path / ".config" / "sw-dev-blueprint"
    config.mkdir(parents=True)
    (config / "models.env").write_text(
        "SANDBOX_LLM_PORT=8301\nSWBP_EM_MODEL=qwen4-em\n")
    plane = tmp_path / "plane" / "scripts"
    plane.mkdir(parents=True)
    stub = plane / "llm-call.sh"
    stub.write_text("#!/usr/bin/env bash\n"
                    "echo \"$SANDBOX_LLM_PORT $*\" >> \"$HOME/calls\"\n"
                    + llm_call_body)
    stub.chmod(0o755)
    functions = "\n".join(
        _extract_shell_function(ORCHESTRATE, name)
        for name in ("resolve_llm_endpoint", "seat_model", "em_smoke_probe"))
    env = dict(os.environ, HOME=str(tmp_path), SANDBOX_LLM_PORT="8302",
               PLANE_DIR=str(tmp_path / "plane"))
    env.pop("SANDBOX_LLM_HOST", None)
    env.pop("SWBP_EM_MODEL", None)
    script = ('die() { echo "FAIL: $*" >&2; exit 1; }\n' + functions
              + "\nresolve_llm_endpoint\nem_smoke_probe\n"
              "echo \"after=$SANDBOX_LLM_PORT\"\n")
    r = subprocess.run(["bash", "-c", script], env=env,
                       capture_output=True, text=True)
    calls = (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""
    return r, calls


def test_em_smoke_probe_keeps_the_runs_exported_port(tmp_path):
    r, calls = _smoke_harness(tmp_path, "echo SMOKE_OK\n")
    assert r.returncode == 0, r.stderr
    assert calls.startswith("8302 em "), calls
    assert "--expect-model qwen4-em" in calls
    assert "after=8302" in r.stdout


def test_em_smoke_probe_failure_names_the_url_and_port_source(tmp_path):
    r, calls = _smoke_harness(
        tmp_path, "echo 'llm-call FAIL: cannot reach http://x' >&2; exit 1\n")
    assert r.returncode == 1
    assert calls.startswith("8302 em "), calls
    assert "http://localhost:8302/v1/chat/completions" in r.stderr
    assert "exported SANDBOX_LLM_PORT" in r.stderr
    assert "llm-call FAIL: cannot reach" in r.stderr


def test_seat_model_reads_models_env_without_touching_the_endpoint(tmp_path):
    config = tmp_path / ".config" / "sw-dev-blueprint"
    config.mkdir(parents=True)
    (config / "models.env").write_text(
        "SANDBOX_LLM_HOST=stale\nSANDBOX_LLM_PORT=8301\n"
        "SWBP_CODER_MODEL=file-coder\n")
    function = _extract_shell_function(ORCHESTRATE, "seat_model")
    env = dict(os.environ, HOME=str(tmp_path), SANDBOX_LLM_HOST="live",
               SANDBOX_LLM_PORT="8302", SWBP_EM_MODEL="env-em")
    env.pop("SWBP_CODER_MODEL", None)
    r = subprocess.run(
        ["bash", "-c", function + "\nseat_model coder; seat_model em\n"
         "echo \"$SANDBOX_LLM_HOST:$SANDBOX_LLM_PORT\""],
        env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "file-coder\nenv-em\nlive:8302\n"


def test_orchestrate_never_sources_models_env_into_its_own_shell():
    """Only resolve_llm_endpoint and seat_model read the file, both in
    subshells; llm-call.sh keeps a caller's exported host and port."""
    sourced = [ln.strip() for ln in ORCHESTRATE.read_text().splitlines()
               if re.match(r"\s*(\.|source)\s+.*(models\.env|\$cfg)", ln)]
    assert sourced == ['. "$cfg"', '. "$cfg" >/dev/null 2>&1'], sourced


class _LlmCallServer:
    """Tiny local HTTP server serving canned completion replies in order."""

    def __init__(self, responses):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        replies = iter(responses)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                body = json.dumps(next(replies)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.port = self.server.server_address[1]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        return False

    def env(self):
        e = dict(os.environ)
        e["SANDBOX_LLM_HOST"] = "127.0.0.1"
        e["SANDBOX_LLM_PORT"] = str(self.port)
        e["SWBP_EM_MODEL"] = "test-model"
        return e


def _run_llm_call(tmp_path, env, *extra_args):
    sys_file = tmp_path / "sys.txt"
    sys_file.write_text("system prompt\n")
    return subprocess.run(
        ["bash", str(SCRIPTS / "llm-call.sh"), "em", str(sys_file),
         *extra_args],
        input="user prompt\n", env=env, capture_output=True, text=True,
    )


def test_group2_llm_call_reasoning_only_reply_halts_hard_rule_1(tmp_path):
    """llm-call.sh must fail closed when a model returns reasoning_content with
    empty content (a thinking model — Hard Rule 1) and must still ACCEPT a reply
    that carries content alongside reasoning. Drives both directions of the
    detection against a real local HTTP endpoint."""
    with _LlmCallServer([
        {"model": "m", "choices": [{"message": {
            "content": "", "reasoning_content": "let me think"},
            "finish_reason": "stop"}]},
        {"model": "m", "choices": [{"message": {
            "content": "OK", "reasoning_content": "brief preamble"},
            "finish_reason": "stop"}]},
    ]) as server:
        refused = _run_llm_call(tmp_path, server.env())
        accepted = _run_llm_call(tmp_path, server.env())
    assert refused.returncode != 0, (refused.stdout, refused.stderr)
    assert "reasoning but no content" in refused.stderr, refused.stderr
    assert "Hard Rule 1" in refused.stderr, refused.stderr
    assert accepted.returncode == 0, (accepted.stdout, accepted.stderr)
    assert accepted.stdout.strip() == "OK", accepted.stdout


def test_group2_llm_call_seat_mismatch_fails_closed(tmp_path):
    """With --expect-model, llm-call.sh must fail closed when the server's own
    reported model differs from the expected seat model, and must accept the
    call when it matches. Drives both directions of the comparison."""
    with _LlmCallServer([
        {"model": "wrong-model", "choices": [{"message": {
            "content": "OK"}, "finish_reason": "stop"}]},
        {"model": "expected-model", "choices": [{"message": {
            "content": "OK"}, "finish_reason": "stop"}]},
    ]) as server:
        mismatch = _run_llm_call(tmp_path, server.env(),
                                 "--expect-model", "expected-model")
        match = _run_llm_call(tmp_path, server.env(),
                              "--expect-model", "expected-model")
    assert mismatch.returncode != 0, (mismatch.stdout, mismatch.stderr)
    assert "seat mismatch" in mismatch.stderr, mismatch.stderr
    assert match.returncode == 0, (match.stdout, match.stderr)
    assert match.stdout.strip() == "OK", match.stdout






def test_group2_sandbox_run_refuses_dotgit_rw(tmp_path):
    """sandbox-run.sh must refuse `--rw .git` via the control-plane blocklist
    BEFORE podman is consulted. The 2b-ext survivor dropped .git/.githooks from
    the blocklist, which would let an agent mount the git dir read-write."""
    repo = tmp_path / "proj"
    (repo / "scripts").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    # sandbox-run computes STACK_HASH from these; with pipefail+set -e a missing
    # file would kill the script before the --rw parsing under test.
    (repo / "Containerfile").write_text("FROM scratch\n")
    (repo / "requirements.txt").write_text("# none\n")
    r = subprocess.run(
        ["bash", str(SCRIPTS / "sandbox-run.sh"), "--rw", ".git", "--", "true"],
        cwd=repo, capture_output=True, text=True,
    )
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "control plane is never agent-writable" in r.stderr, (r.stdout, r.stderr)


def test_group2_sandbox_run_allows_valid_subdir_rw(tmp_path):
    """sandbox-run.sh must ALLOW a valid in-repo subdir `--rw src` (it matches
    $repo_canon/*). The 2b-ext survivor narrowed the pattern to an exact
    $repo_canon match, which would refuse every subdir as 'escapes repo root'.
    The original lets src through to the podman guard; the mutant refuses it."""
    repo = tmp_path / "proj"
    (repo / "scripts").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "Containerfile").write_text("FROM scratch\n")
    (repo / "requirements.txt").write_text("# none\n")
    r = subprocess.run(
        ["bash", str(SCRIPTS / "sandbox-run.sh"), "--rw", "src", "--", "true"],
        cwd=repo, capture_output=True, text=True,
    )
    assert "escapes repo root" not in (r.stdout + r.stderr), (r.stdout, r.stderr)


def _sandbox_repo(tmp_path):
    """A minimal git repo plus a recording podman stub on PATH."""
    repo = tmp_path / "proj"
    (repo / "scripts").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "Containerfile").write_text("FROM scratch\n")
    (repo / "requirements.txt").write_text("# none\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "podman-calls.log"
    stub = bindir / "podman"
    stub.write_text(
        "#!/bin/sh\n"
        'case "$1" in run) printf \'%s\\n\' "$*" >> "$PODMAN_LOG" ;; esac\n'
        "exit 0\n"
    )
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}",
           "PODMAN_LOG": str(calls)}
    return repo, env, calls


def _sandbox_rw(repo, env, rel):
    return subprocess.run(
        ["bash", str(SCRIPTS / "sandbox-run.sh"), "--rw", rel, "--", "true"],
        cwd=repo, capture_output=True, text=True, env=env,
    )


def test_sandbox_run_rw_refusal_creates_nothing_outside_the_repo(tmp_path):
    """The --rw escape check must run BEFORE any mkdir: a refused lane may not
    leave a directory behind, whether it climbs out with `..` or through a
    symlink that already lives in the repo."""
    repo, env, _ = _sandbox_repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / "link").symlink_to(outside)
    r = _sandbox_rw(repo, env, "../made-by-rw")
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert not (tmp_path / "made-by-rw").exists()
    r = _sandbox_rw(repo, env, "link/made-by-rw")
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert not (outside / "made-by-rw").exists()


def test_sandbox_run_rw_refuses_control_lanes_without_creating_them(tmp_path):
    """tests/ (the frozen oracle) and .pipeline-state/ (run counters) join the
    control-plane blocklist, and a refused lane is never created on disk."""
    repo, env, calls = _sandbox_repo(tmp_path)
    for rel in ("tests", "tests/sub", "tests/./sub", ".pipeline-state",
                "scripts/newdir"):
        r = _sandbox_rw(repo, env, rel)
        assert r.returncode == 2, (rel, r.stdout, r.stderr)
        assert "never agent-writable" in r.stderr, (rel, r.stderr)
        assert not (repo / rel).exists(), rel
    assert not calls.exists()


def test_sandbox_run_caps_container_pids(tmp_path):
    """A fork bomb in generated code must hit a pids ceiling, not the VM."""
    repo, env, calls = _sandbox_repo(tmp_path)
    r = _sandbox_rw(repo, env, ".cache")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (repo / ".cache").is_dir()
    assert "--pids-limit=1024" in calls.read_text(), calls.read_text()


def test_app_ci_is_the_fixed_core_check():
    """D-316: a new app's GitHub check is the same small one for every commit.
    The suite, a browser or coverage must not creep back into it."""
    workflow = (SCRIPTS.parent / "app-template" / ".github" / "workflows" / "ci.yml").read_text()
    code = "\n".join(line for line in workflow.splitlines()
                     if not line.lstrip().startswith("#"))
    assert re.findall(r"(?m)^\s*pytest .*$", code) == [
        "          pytest --collect-only -q tests/"], code
    assert "ruff check src/" in code and "mypy --explicit-package-bases src/" in code
    for heavy in ("playwright", "--cov", "codecov", "paths:", "paths-ignore"):
        assert heavy not in code, heavy


def test_ci_lints_template_owned_python_scripts():
    """The unconditional control-plane job must lint scripts/, where the
    gate code and its selftests live, even for an unbootstrapped skeleton.
    The rule set is explicit and isolated so local config or ruff releases
    cannot silently widen or narrow the contract."""
    workflow = (SCRIPTS.parent / ".github" / "workflows" / "ci.yml").read_text()
    assert re.search(
        r"(?m)^\s*run:\s*ruff check --isolated "
        r"--select E4,E7,E9,F scripts/?\s*$",
        workflow,
    )


def test_ci_shellchecks_template_owned_shell_scripts():
    """D-203: the unconditional control-plane job runs shellcheck at error
    severity over the shell half of the plane (orchestrate, refreeze, the
    hooks, the selftest drivers). Error severity is clean today, so the step
    gates new script errors without a backlog of style warnings."""
    workflow = (SCRIPTS.parent / ".github" / "workflows" / "ci.yml").read_text()
    assert re.search(
        r"(?m)^\s*(?:run:\s*)?shellcheck -S error -e SC1090,SC1091 "
        r"scripts/\*\.sh scripts/selftest/\*\.sh \.githooks/\*\s*$",
        workflow,
    ), "CI selftest job must shellcheck the control-plane shell scripts"


def test_control_plane_shell_scripts_pass_shellcheck_errors():
    """The same check, locally, whenever shellcheck is installed — so a
    script error fails here before it reaches CI."""
    import shutil as _sh
    if _sh.which("shellcheck") is None:
        pytest.skip("shellcheck not installed (CI runs it unconditionally)")
    root = SCRIPTS.parent
    files = sorted(str(p) for pat in ("scripts/*.sh", "scripts/selftest/*.sh",
                                      ".githooks/*") for p in root.glob(pat))
    r = subprocess.run(["shellcheck", "-S", "error", "-e", "SC1090,SC1091", *files],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:]


def test_containerfile_pins_every_directly_installed_tool():
    """D-204: the sandbox image's tools decide gate behavior (pytest and the
    json-report plugin shape the verdict; ruff/mypy shape lint and type
    gates). Every package the Containerfile pip-installs directly carries an
    exact ==version, so a rebuild cannot silently change a gate. The base
    image stays on its minor tag (OS patches) and `-r requirements.txt`
    is the project's own pin file."""
    text = (SCRIPTS.parent / "Containerfile").read_text()
    joined = re.sub(r"\\\n\s*", " ", text)
    unpinned = []
    for m in re.finditer(r"pip install([^&\n]*)", joined):
        for tok in m.group(1).split():
            if tok.startswith("-") or tok.startswith("/") or tok == "&&":
                continue
            if "==" not in tok:
                unpinned.append(tok)
    assert not unpinned, f"unpinned sandbox tools: {unpinned}"


def test_plan_trivial_one_file_zero_em_calls(tmp_path):
    """Cut 2 through the REAL ensure_plan: a trivial one-file re-freeze
    takes ZERO EM calls, no plan-revision budget spent, gate green,
    carried and re-planned tasks both intact — the escalation ladder is
    what catches the case where the carried brief no longer fits, not a
    speculative EM re-emission."""
    work = plan_workdir(tmp_path, dict(TRIVIAL_CONTRACTS),
                        ["SHOULD-NEVER-BE-CALLED"])
    (work / "scripts" / ".approved" / "test-nodeids").write_text(
        "\n".join(SUB_NODEIDS[:3]) + "\n")
    (work / "scripts" / ".approved" / "DELTA-v2.json").write_text(
        json.dumps(TRIVIAL_DELTA))
    (work / "tasks").mkdir()
    (work / "tasks" / "plan.json").write_text(json.dumps(SUB_PRIOR))
    r = run_drive_plan(work)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "constructed mechanically (no EM call)" in r.stdout, r.stdout
    assert not (work / ".calls").exists(), r.stdout
    assert not (work / ".pipeline-state" / "plan_revisions").exists()
    message = subprocess.check_output(["git", "log", "-1", "--format=%B"], cwd=work, text=True)
    assert "Swbp-Role: pipeline" in message and "Swbp-Role: em" not in message
    assert not (work / ".swbp-evidence").exists()
    merged = json.loads((work / "tasks" / "plan.json").read_text())
    assert merged["erd_version"] == 2 and merged["version"] == 4
    by_id = {t["id"]: t for t in merged["tasks"]}
    assert by_id["T1"]["brief"] == "build a"
    assert by_id["T2"]["brief"] == "build b"         # prior brief carried
    assert set(by_id["T2"]["tests"]) == {
        "tests/test_b.py::test_two",
        "tests/test_b.py::test_three"}


# --- sandbox image build context --------------------------------------------


def test_containerfile_never_copies_the_project_tree_into_an_image_layer():
    """The sandbox image needs the dependency manifest, not source, runtime
    state, captures, or local secrets. COPY . permanently retains all of them
    in an earlier image layer even when a later RUN deletes the directory."""
    containerfile = (SCRIPTS.parent / "Containerfile").read_text()
    assert not re.search(r"(?m)^COPY\s+\.\s", containerfile), containerfile
    assert re.search(
        r"(?m)^COPY\s+requirements\.txt\s+/tmp/requirements\.txt$",
        containerfile,
    ), containerfile


def test_no_workflow_is_scheduled_or_builds_the_sandbox():
    """D-222 (CEO 2026-12-01): nothing in the blueprint or the workflows it
    seeds into apps runs on a schedule, and no CI job builds the sandbox
    image — the clean build is verified at first use, when sandbox-run.sh
    builds it at the start of the next pipeline run."""
    dirs = (SCRIPTS.parent / ".github" / "workflows",
            SCRIPTS.parent / "app-template" / ".github" / "workflows")
    workflows = [p for d in dirs if d.is_dir() for p in sorted(d.glob("*.y*ml"))]
    assert workflows, "no workflows found — the scan proves nothing"
    for wf in workflows:
        text = wf.read_text()
        assert not re.search(r"(?m)^\s*schedule\s*:", text), wf
        assert not re.search(r"\b(docker|podman)\s+build\b", text), wf
    assert not (SCRIPTS.parent / ".github" / "workflows"
                / "container-build.yml").exists()


def _recipe_repo(tmp_path, *, override: bool, requirements: str | None):
    """A git repo, a fake plane holding sandbox-run.sh + a canonical
    Containerfile, and a podman stub that records each build's -f recipe and
    the files present in its context at build time."""
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True)
    shutil.copy2(SCRIPTS / "sandbox-run.sh", plane / "scripts" / "sandbox-run.sh")
    (plane / "Containerfile").write_text("FROM canonical\n")
    repo = tmp_path / "app"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "src").mkdir()
    (repo / "src" / "secret.py").write_text("TOKEN = 'x'\n")
    if override:
        (repo / "Containerfile").write_text("FROM override\n")
    if requirements is not None:
        (repo / "requirements.txt").write_text(requirements)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "podman.log"
    stub = bindir / "podman"
    stub.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  info) exit 0 ;;\n"
        "  image) exit 1 ;;\n"
        '  build) shift; tag=""; rec=""\n'
        '    while [ $# -gt 1 ]; do case "$1" in -t) tag="$2"; shift 2;; '
        '-f) rec="$2"; shift 2;; *) shift;; esac; done\n'
        '    ctx="$1"\n'
        '    { echo "tag=$tag"; echo "recipe=$rec"; echo "ctx=$ctx"; '
        'echo "files=$(cd "$ctx" && find . -type f | sort | tr \'\\n\' \' \')"; '
        '[ -f "$ctx/requirements.txt" ] && echo "req=$(cat "$ctx/requirements.txt")"; '
        '} >> "$PODMAN_LOG"; exit 0 ;;\n'
        "  run) exit 0 ;;\n"
        "esac\n"
    )
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "SWBP_PLANE_SNAPSHOT"}
    env.update(PATH=f"{bindir}:{os.environ['PATH']}", PODMAN_LOG=str(log))
    return plane, repo, env, log


def _run_recipe(plane, repo, env, *args):
    return subprocess.run(
        ["bash", str(plane / "scripts" / "sandbox-run.sh"), *args],
        cwd=repo, capture_output=True, text=True, env=env,
    )


def test_sandbox_builds_canonical_recipe_from_requirements_only_context(tmp_path):
    """D-222: an app with no Containerfile builds the plane's canonical
    recipe, and the build context holds nothing but its requirements.txt —
    no source tree reaches the image builder."""
    plane, repo, env, log = _recipe_repo(
        tmp_path, override=False, requirements="httpx==0.28.1\n")
    r = _run_recipe(plane, repo, env, "--", "true")
    assert r.returncode == 0, (r.stdout, r.stderr)
    out = log.read_text()
    assert f"recipe={plane}/Containerfile" in out, out
    assert "files=./requirements.txt \n" in out, out
    assert "req=httpx==0.28.1" in out, out
    ctx = next(ln for ln in out.splitlines() if ln.startswith("ctx="))[4:]
    assert not Path(ctx).exists(), "temporary build context left behind"


def test_sandbox_canonical_build_without_requirements_gets_empty_file(tmp_path):
    plane, repo, env, log = _recipe_repo(tmp_path, override=False,
                                         requirements=None)
    r = _run_recipe(plane, repo, env, "--", "true")
    assert r.returncode == 0, (r.stdout, r.stderr)
    out = log.read_text()
    assert "files=./requirements.txt \n" in out, out
    assert "req=\n" in out, out


def test_sandbox_app_containerfile_is_a_real_override(tmp_path):
    """An app that commits its own Containerfile builds THAT recipe, with the
    app as context (its own .dockerignore applies) — the pre-D-222 path."""
    plane, repo, env, log = _recipe_repo(tmp_path, override=True,
                                         requirements="# none\n")
    r = _run_recipe(plane, repo, env, "--", "true")
    assert r.returncode == 0, (r.stdout, r.stderr)
    out = log.read_text()
    assert f"recipe={repo}/Containerfile" in out, out
    assert f"ctx={repo}\n" in out, out


def test_sandbox_image_tag_tracks_recipe_mode_and_requirements(tmp_path):
    """D-50 under D-222: the tag covers the recipe actually used, the mode,
    and requirements.txt, so any of them changing forces a rebuild."""
    plane, repo, env, _ = _recipe_repo(tmp_path, override=False,
                                       requirements="a==1\n")

    def tag():
        r = _run_recipe(plane, repo, env, "--image")
        assert r.returncode == 0, (r.stdout, r.stderr)
        assert r.stdout.startswith("swbp-sandbox:"), r.stdout
        return r.stdout.strip()

    base = tag()
    assert tag() == base
    (repo / "requirements.txt").write_text("a==2\n")
    after_req = tag()
    assert after_req != base
    (plane / "Containerfile").write_text("FROM canonical-v2\n")
    after_recipe = tag()
    assert after_recipe != after_req
    # Same bytes as an override must still be a different image: the build
    # context differs between the two modes.
    (repo / "Containerfile").write_text("FROM canonical-v2\n")
    assert tag() != after_recipe


# --- status.sh / teardown.sh (D-97 housekeeping) -----------------------------
# The pipeline had no answer for "what's resident right now?" and no protocol
# for "wrap up now." status.sh is the read-only reporter (never writes,
# tolerates missing limactl/nc/lms/podman); teardown.sh is the operator-
# invoked reclaimer (default-safe, --dry-run available, --lima and
# --em-archive opt-in outside --all — the two flags whose consequences the
# operator should say by name).


@pytest.fixture()
def housekeeping_repo(tmp_path):
    """Sandboxed repo for the two housekeeping scripts.

    Layout: tmp_path/repo (the tree the scripts act on), tmp_path/stubbin
    (argv-logging no-op stubs for lms/limactl/pkill/nc), tmp_path/stub.log
    (what the stubs were invoked with — kept OUTSIDE repo/ so status.sh's
    read-only invariant holds while the stubs still log).

    The stubs exist because teardown's --lm-studio/--containers/--lima
    actions act on HOST processes and the VM, not the repo tree: a real
    `--all` under the inherited host PATH executed `lms server stop`
    against the host's live LM Studio server (2026-07-27). tmp_path
    confines file scope only — the process/VM boundary must be stubbed
    explicitly. File-scoped behavior stays real. The limactl stub reports
    dev-vm as Stopped so both scripts take their skip branches
    deterministically; the nc stub exits 1 ("not reachable") so no host
    port state leaks into assertions."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    for name in ("status.sh", "teardown.sh"):
        target = repo / "scripts" / name
        target.write_bytes((SCRIPTS / name).read_bytes())
        target.chmod(0o755)
    stubbin = tmp_path / "stubbin"
    stubbin.mkdir()
    stub = (
        "#!/bin/sh\n"
        '# argv-logging no-op stub — housekeeping selftests never touch host state\n'
        'echo "$(basename "$0") $*" >> "${STUB_LOG:?}"\n'
        'case "$(basename "$0")" in\n'
        '  limactl) [ "$1" = list ] && echo "Stopped" ;;\n'
        "  nc) exit 1 ;;\n"
        "esac\n"
        "exit 0\n"
    )
    for name in ("lms", "limactl", "pkill", "nc"):
        s = stubbin / name
        s.write_text(stub)
        s.chmod(0o755)
    return repo


def _run_hk(cmd, repo):
    """Housekeeping runner: PATH-shadows the host-global tools with the
    fixture's stubs. Everything else (rm, find, du, df, awk...) resolves
    normally, so the file-scoped behavior under test is the real thing."""
    env = dict(os.environ)
    env["PATH"] = f"{repo.parent / 'stubbin'}:{env['PATH']}"
    env["STUB_LOG"] = str(repo.parent / "stub.log")
    return subprocess.run(cmd, cwd=repo, capture_output=True, text=True, env=env)


def test_status_writes_nothing_and_reports_every_section(housekeeping_repo):
    """Read-only invariant: after running, the directory tree must be
    byte-identical to what it was before. And every declared section must
    appear so a partial-report regression is loud."""
    before = sorted((p.relative_to(housekeeping_repo), p.stat().st_mtime_ns)
                    for p in housekeeping_repo.rglob("*") if p.is_file())
    r = _run_hk(["bash", "scripts/status.sh"], housekeeping_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    for section in ("Lima dev-vm", "LLM servers", "podman containers",
                    "pipeline state", "repo disk"):
        assert section in r.stdout, (section, r.stdout)
    after = sorted((p.relative_to(housekeeping_repo), p.stat().st_mtime_ns)
                   for p in housekeeping_repo.rglob("*") if p.is_file())
    assert before == after, "status.sh mutated the tree — read-only invariant broken"


def test_teardown_bare_invocation_prints_help(housekeeping_repo):
    """Nothing defaults to destructive: `teardown.sh` with no flags must
    print help and exit 0 — never wipe state on a mis-typed command."""
    r = _run_hk(["bash", "scripts/teardown.sh"], housekeeping_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Flags:" in r.stdout, r.stdout
    assert "--dry-run" in r.stdout, r.stdout


def test_teardown_dry_run_does_not_touch_the_tree(housekeeping_repo):
    """--dry-run must run the full plan but leave the filesystem alone."""
    (housekeeping_repo / ".pipeline-state").mkdir()
    (housekeeping_repo / ".pipeline-state" / "victim").write_text("x")
    r = _run_hk(
        ["bash", "scripts/teardown.sh", "--state", "--dry-run"],
        housekeeping_repo,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "DRY RUN" in r.stdout, r.stdout
    assert (housekeeping_repo / ".pipeline-state" / "victim").exists()


def test_teardown_state_flag_removes_pipeline_state(housekeeping_repo):
    """--state removes .pipeline-state/ end-to-end — and a REAL run must not
    carry the dry-run banner. The banner shipped printing on every run
    (${DRY:+} fires on DRY=0 — "0" is a non-empty string); the dry-run test
    asserting the banner PRESENT was vacuously green the whole time. For any
    mode banner, the absence assertion on the opposite mode is the one that
    detects."""
    (housekeeping_repo / ".pipeline-state").mkdir()
    (housekeeping_repo / ".pipeline-state" / "victim").write_text("x")
    r = _run_hk(["bash", "scripts/teardown.sh", "--state"], housekeeping_repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not (housekeeping_repo / ".pipeline-state").exists(), r.stdout
    assert "DRY RUN" not in r.stdout, r.stdout


def test_teardown_all_does_not_touch_em_archive_or_lima(housekeeping_repo):
    """--all is safe to type without regret: it must NOT prune .em-archive/
    (feeds the M28 diagnosis-brief A/B) and must NOT stop Lima (biggest
    cost to reverse). Those two need explicit --em-archive / --lima."""
    (housekeeping_repo / ".em-archive").mkdir()
    (housekeeping_repo / ".em-archive" / "keep").write_text("x")
    r = _run_hk(
        ["bash", "scripts/teardown.sh", "--all", "--dry-run"],
        housekeeping_repo,
    )
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "--em-archive" not in r.stdout, r.stdout   # section header absent
    assert "--lima" not in r.stdout, r.stdout
    # The corpus survives even a real (non-dry-run) --all.
    r2 = _run_hk(["bash", "scripts/teardown.sh", "--all"], housekeeping_repo)
    assert r2.returncode == 0, (r2.stdout, r2.stderr)
    assert (housekeeping_repo / ".em-archive" / "keep").exists()
    # Process-level proof via the stub log: the real --all DID invoke the
    # lm-studio stop (wiring exercised — against the stub, never the host)
    # and never told Lima to stop.
    log = (housekeeping_repo.parent / "stub.log").read_text()
    assert "lms server stop" in log, log
    assert "limactl stop" not in log, log


def test_teardown_rejects_unknown_flag(housekeeping_repo):
    """Unknown flag → non-zero and a pointer to --help. No silent no-op."""
    r = _run_hk(
        ["bash", "scripts/teardown.sh", "--wipe-everything"],
        housekeeping_repo,
    )
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "--help" in r.stdout + r.stderr


# --- Group 3 fixture no-ops (2b-ext survivors): make the stub observable -----
# The housekeeping tests above stub limactl as "Stopped" so both scripts take
# their skip branches — which is exactly why the sweep's survivors there lived:
# the Running branches were never observable. These fixtures drive them.

def _hk_repo_with_status(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "status.sh", repo / "scripts" / "status.sh")
    return repo


_HK_LIMACTL_STUB = (
    "#!/bin/sh\n"
    'echo "$(basename "$0") $*" >> "${STUB_LOG:?}"\n'
    'case "$1" in\n'
    '  list) echo "${LIMA_STATUS:-Stopped}" ;;\n'
    '  shell)\n'
    '    case "$*" in\n'
    '      *uptime*) echo "up 2 hours" ;;\n'
    '      *"podman ps -q"*) echo "abc123def" ;;\n'
    '      *"--filter status=exited"*) ;;\n'
    "    esac ;;\n"
    "esac\n"
    "exit 0\n"
)


def _run_hk_status(repo, lima_status, tool):
    stubbin = repo.parent / "stubbin"
    stubbin.mkdir(exist_ok=True)
    for name in ("limactl", "nc"):
        s = stubbin / name
        s.write_text(_HK_LIMACTL_STUB if name == "limactl" else "exit 1\n")
        s.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{stubbin}:{env['PATH']}"
    env["STUB_LOG"] = str(repo.parent / "stub.log")
    env["LIMA_STATUS"] = lima_status
    return subprocess.run(["bash", "scripts/status.sh"], cwd=repo,
                          capture_output=True, text=True, env=env)


def test_group3_status_podman_section_tracks_vm_state(tmp_path):
    """The podman section must key on the VM's reported state: with dev-vm
    Running it reports container counts ("stopped (reclaimable)") and never
    the skip note; with dev-vm Stopped it prints the skip note and no counts.
    Drives both directions of the STATUS comparison (the 2b-ext survivor
    inverted `= Running` to `!= Running`)."""
    repo = _hk_repo_with_status(tmp_path)
    up = _run_hk_status(repo, "Running", "limactl")
    down = _run_hk_status(repo, "Stopped", "limactl")
    assert up.returncode == 0 and down.returncode == 0, (up.stderr, down.stderr)
    assert "stopped (reclaimable)" in up.stdout, up.stdout
    assert "VM not running" not in up.stdout, up.stdout
    assert "VM not running" in down.stdout, down.stdout
    assert "stopped (reclaimable)" not in down.stdout, down.stdout


def test_group3_teardown_lima_stops_running_vm(tmp_path):
    """A real (non-dry-run) `teardown.sh --lima` against a RUNNING dev-vm must
    invoke exactly `limactl stop dev-vm` — never `start`. The stop-vs-start
    2b-ext survivor is only observable when the stub records the action, so
    the process-level proof reads the argv log (never the host)."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "teardown.sh", repo / "scripts" / "teardown.sh")
    stubbin = repo.parent / "stubbin"
    stubbin.mkdir()
    limactl = stubbin / "limactl"
    limactl.write_text(_HK_LIMACTL_STUB)
    limactl.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{stubbin}:{env['PATH']}"
    env["STUB_LOG"] = str(repo.parent / "stub.log")
    env["LIMA_STATUS"] = "Running"
    r = subprocess.run(["bash", "scripts/teardown.sh", "--lima"], cwd=repo,
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, (r.stdout, r.stderr)
    log_lines = (repo.parent / "stub.log").read_text().splitlines()
    assert "limactl list --format {{.Status}} dev-vm" in log_lines, log_lines
    assert "limactl stop dev-vm" in log_lines, log_lines
    assert not any("start" in ln for ln in log_lines), log_lines


# --- closure auto-repair (validate-plan.py --repair-closures, f757bb4) ------
# The synthetic gate for the plan-gate pre-pass: detection reads test-file ASTs
# via cwd-relative paths and route ownership off contracts.json, so the repo
# fixture needs on-disk test files and method-carrying routes. Safety is
# architectural (validate() runs unchanged after), so these tests prove the
# repair adds exactly the edge the gate computes — and never more.

REPAIR_ROUTES = [{"id": "route-items", "method": "get", "path": "/items"}]
REPAIR_CONTRACTS = {
    "files": ["src/a.py", "src/b.py"],
    "entry_points": ["src.a", "src.b:handler"],
    "routes": REPAIR_ROUTES,
}


def _repair_repo(repo):
    """repo fixture + a contracts.json whose routes carry methods (the closure
    checks need id+method+path, the default fixture has path-only routes)."""
    (repo / "scripts" / ".approved" / "contracts.json").write_text(
        json.dumps(REPAIR_CONTRACTS))
    return repo


def _write_test_files(repo, files):
    d = repo / "tests"
    d.mkdir()
    for name, content in files.items():
        (d / name).write_text(content)


def run_repair(repo, plan):
    plan_path = repo / "tasks" / "plan.json"
    plan_path.write_text(json.dumps(plan))
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--repair-closures", "tasks/plan.json"],
        cwd=repo, capture_output=True, text=True,
    )


def _route_plan():
    """T1 owns route-items (and src.a); T2 maps the browser-less test that
    exercises /items but does not depend on T1 — the exact M-34-shaped gap."""
    return {
        "version": 1,
        "erd_version": 1,
        "tasks": [
            {
                "id": "T1",
                "file": "src/a.py",
                "depends_on": [],
                "brief": "implement a",
                "contracts": ["route-items", "src.a"],
                "tests": ["tests/test_a.py::test_one"],
            },
            {
                "id": "T2",
                "file": "src/b.py",
                "depends_on": [],
                "brief": "implement b",
                "contracts": ["src.b:handler"],
                "tests": ["tests/test_b.py::test_two"],
            },
        ],
    }


def _route_test_files():
    return {
        "test_a.py": "def test_one():\n    pass\n",
        "test_b.py": "def test_two():\n    client.get(\"/items\")\n",
    }


def test_repair_route_adds_exact_edge_and_gate_passes(repo):
    """Case 1: the route closure violation the gate would reject becomes a
    repair — T2 gains exactly T1 — and the repaired plan passes validate()."""
    _repair_repo(repo)
    _write_test_files(repo, _route_test_files())
    plan = _route_plan()

    r0 = run_validate(repo, plan)
    assert r0.returncode == 1
    assert "exercises route-items" in r0.stderr

    r = run_repair(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "closure-repair: T2 depends_on += ['T1']" in r.stdout

    repaired = json.loads((repo / "tasks" / "plan.json").read_text())
    assert repaired["tasks"][1]["depends_on"] == ["T1"]

    r1 = run_validate(repo, repaired)
    assert r1.returncode == 0, r1.stderr
    assert "plan ok" in r1.stdout


def test_repair_import_adds_exact_edge(repo):
    """Case 2: a module-level import of a CREATED-only file (absent on disk)
    forces the importing task to depend on its owner."""
    _repair_repo(repo)
    _write_test_files(repo, {
        "test_a.py": "def test_one():\n    pass\n",
        "test_b.py": "import src.a\n\ndef test_two():\n    pass\n",
    })
    r = run_repair(repo, _route_plan())
    assert r.returncode == 0, r.stderr
    assert "closure-repair: T2 depends_on += ['T1']" in r.stdout
    repaired = json.loads((repo / "tasks" / "plan.json").read_text())
    assert repaired["tasks"][1]["depends_on"] == ["T1"]


def test_repair_browser_gains_all_tasks(repo):
    """Case 3: D-64 — a Playwright test can observe any inventory file, so its
    task's closure must equal the whole DAG; repair adds the missing tasks."""
    _repair_repo(repo)
    _write_test_files(repo, {
        "test_a.py": "def test_one():\n    pass\n",
        "test_b.py": "import playwright.sync_api\n\ndef test_two():\n    pass\n",
    })
    r = run_repair(repo, _route_plan())
    assert r.returncode == 0, r.stderr
    assert "closure-repair: T2 depends_on += ['T1']" in r.stdout
    repaired = json.loads((repo / "tasks" / "plan.json").read_text())
    assert repaired["tasks"][1]["depends_on"] == ["T1"]


def test_repair_reverts_cycle_and_validate_still_rejects(repo):
    """Case 4: adding the computed edge would close a cycle (T1→T2 plus the
    needed T2→T1) — the repair reverts it (byte-unchanged) and validate()
    still rejects the plan with the closure error, exactly as without repair."""
    _repair_repo(repo)
    _write_test_files(repo, _route_test_files())
    plan = _route_plan()
    plan["tasks"][0]["depends_on"] = ["T2"]          # T1 → T2 …
    original = json.dumps(plan)                       # … would cycle on add-back

    r = run_repair(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "closure-repair" not in r.stdout
    assert (repo / "tasks" / "plan.json").read_text() == original

    r0 = run_validate(repo, plan)
    assert r0.returncode == 1
    assert "exercises route-items" in r0.stderr       # the unrepairable rejection


def test_repair_clean_plan_is_byte_unchanged_noop(repo):
    """Case 5: a plan whose closures are already satisfied is left exactly
    as-is — no stdout, no file write."""
    _repair_repo(repo)
    _write_test_files(repo, {
        "test_a.py": "def test_one():\n    pass\n",
        "test_b.py": "def test_two():\n    pass\n",
    })
    plan = good_plan()
    original = json.dumps(plan)
    r = run_repair(repo, plan)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (repo / "tasks" / "plan.json").read_text() == original


def test_repair_never_self_deps():
    """Case 6: the self-dependency guard in _repair_apply — a need whose only
    owner IS the task (defense-in-depth; can't arise from _closure_needs, where
    a task is always in its own closure) adds nothing."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "validate_plan_under_test", VALIDATE_PLAN)
    vp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vp)
    tasks = [{
        "id": "T1", "file": "src/a.py", "depends_on": [],
        "brief": "a", "contracts": [], "tests": [],
    }]
    repairs = vp._repair_apply(tasks, lambda ts: [("T1", frozenset({"T1"}))])
    assert repairs == []
    assert tasks[0]["depends_on"] == []


def test_repair_satisfied_closure_adds_no_edge(repo):
    """Case 7: when the computed owner is already in the closure, nothing is
    added — the satisfied case must stay byte-identical, not re-add."""
    _repair_repo(repo)
    _write_test_files(repo, _route_test_files())
    plan = _route_plan()
    plan["tasks"][1]["depends_on"] = ["T1"]
    original = json.dumps(plan)
    r = run_repair(repo, plan)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (repo / "tasks" / "plan.json").read_text() == original


def run_repair_contracts(repo, plan):
    plan_path = repo / "tasks" / "plan.json"
    plan_path.write_text(json.dumps(plan))
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--repair-contracts",
         "tasks/plan.json"],
        cwd=repo, capture_output=True, text=True,
    )


def test_contract_repair_drops_unknown_and_gate_passes(repo):
    """Case 1: an invented dotted id ('src.api.models' — the archived corpus
    class) is dropped, known ids stay byte-identical in order, the repaired
    plan passes validate()."""
    _write_test_files(repo, _route_test_files())
    plan = good_plan()
    plan["tasks"][0]["contracts"] = ["src.a", "src.api.models"]

    r0 = run_validate(repo, plan)
    assert r0.returncode == 1
    assert "unknown contract id" in r0.stderr

    r = run_repair_contracts(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "contract-repair: T1 dropped ['src.api.models']" in r.stdout

    repaired = json.loads((repo / "tasks" / "plan.json").read_text())
    assert repaired["tasks"][0]["contracts"] == ["src.a"]

    r1 = run_validate(repo, repaired)
    assert r1.returncode == 0, r1.stderr
    assert "plan ok" in r1.stdout


def test_contract_repair_drops_entry_point_prefix(repo):
    """Case 2: the invented 'entry_point:' prefix form (archived corpus 235145
    class) is dropped; the registered ids around it survive."""
    _write_test_files(repo, _route_test_files())
    plan = good_plan()
    plan["tasks"][1]["contracts"] = [
        "src.b:handler", "route-items", "entry_point:src.b"]

    r = run_repair_contracts(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "contract-repair: T2 dropped ['entry_point:src.b']" in r.stdout

    repaired = json.loads((repo / "tasks" / "plan.json").read_text())
    assert repaired["tasks"][1]["contracts"] == ["src.b:handler", "route-items"]


def test_contract_repair_clean_plan_is_byte_unchanged_noop(repo):
    """Case 3: a plan whose contracts are all registered is left exactly as-is
    — no stdout, no file write."""
    _write_test_files(repo, _route_test_files())
    plan = good_plan()
    original = json.dumps(plan)
    r = run_repair_contracts(repo, plan)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (repo / "tasks" / "plan.json").read_text() == original


def test_contract_repair_is_idempotent(repo):
    """Case 4: repairing the repaired plan is a no-op — one clean run per
    plan, and a second run leaves it byte-identical."""
    _write_test_files(repo, _route_test_files())
    plan = good_plan()
    plan["tasks"][0]["contracts"] = ["src.api.models", "src.a"]

    r = run_repair_contracts(repo, plan)
    assert r.returncode == 0, r.stderr
    once = (repo / "tasks" / "plan.json").read_text()

    r2 = subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--repair-contracts",
         "tasks/plan.json"],
        cwd=repo, capture_output=True, text=True,
    )
    assert r2.returncode == 0, r2.stderr
    assert r2.stdout.strip() == ""
    assert (repo / "tasks" / "plan.json").read_text() == once


def test_contract_repair_empty_after_drop_stays_valid(repo):
    """Case 5: a task whose ONLY entries were invented ends with an empty
    contracts array — explicitly valid per the EM prompt — and validate()
    still passes."""
    _write_test_files(repo, _route_test_files())
    plan = good_plan()
    plan["tasks"][0]["contracts"] = ["src.api.models"]

    r = run_repair_contracts(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "contract-repair: T1 dropped ['src.api.models']" in r.stdout

    repaired = json.loads((repo / "tasks" / "plan.json").read_text())
    assert repaired["tasks"][0]["contracts"] == []

    r1 = run_validate(repo, repaired)
    assert r1.returncode == 0, r1.stderr
    assert "plan ok" in r1.stdout


def test_contract_repair_reports_each_task_separately(repo):
    """Case 6: multiple tasks with inventions each get their own
    contract-repair line; each task keeps only its registered ids."""
    _write_test_files(repo, _route_test_files())
    plan = good_plan()
    plan["tasks"][0]["contracts"] = ["src.a", "src.bogus"]
    plan["tasks"][1]["contracts"] = ["src.b:handler", "src.static.app.js"]

    r = run_repair_contracts(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "contract-repair: T1 dropped ['src.bogus']" in r.stdout
    assert "contract-repair: T2 dropped ['src.static.app.js']" in r.stdout

    repaired = json.loads((repo / "tasks" / "plan.json").read_text())
    assert repaired["tasks"][0]["contracts"] == ["src.a"]
    assert repaired["tasks"][1]["contracts"] == ["src.b:handler"]


def test_contract_repair_malformed_plan_noop(repo):
    """Case 7: a plan without a usable tasks array is left alone — exit 0, no
    file write, no crash (the call site is '|| true'; validate() judges)."""
    plan_path = repo / "tasks" / "plan.json"
    plan_path.write_text('{"version": 1, "not_tasks": []}')
    original = plan_path.read_text()
    r = subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--repair-contracts",
         "tasks/plan.json"],
        cwd=repo, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert plan_path.read_text() == original


def test_doc_consistency_warns_on_stale_token(tmp_path):
    """doc-consistency.sh warns (exit 0) on a stale retired-decision token."""
    (tmp_path / "BLUEPRINT.md").write_text(
        "feature is done when the FULL frozen suite is green\n"
    )
    r = subprocess.run(
        ["bash", str(SCRIPTS / "doc-consistency.sh"), "--root", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0
    assert "DOC-CONSISTENCY WARNING" in r.stdout
    assert "BLUEPRINT.md" in r.stdout


def test_doc_consistency_silent_when_clean(tmp_path):
    """doc-consistency.sh stays silent (and exits 0) on current doctrine."""
    (tmp_path / "CLAUDE.md").write_text(
        "delta-mapped verdict green = done (D-112; the full frozen suite is\n"
        "an on-demand `--full-suite` regression check). No human approval\n"
        "step (D-121).\n"
    )
    (tmp_path / "README.md").write_text(
        "TPM runs the refreeze — auto-applies when preflights are green.\n"
    )
    r = subprocess.run(
        ["bash", str(SCRIPTS / "doc-consistency.sh"), "--root", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0
    assert r.stdout.strip() == ""


def test_doc_consistency_skips_historical_correction_rows(tmp_path):
    """CLAUDE.md correction-log rows (verbatim records) never warn."""
    (tmp_path / "CLAUDE.md").write_text(
        "| 2026-08-07 | sweep for removed tokens (`--approve`, `CEO approval`, "
        "`through your y/N`) | stayed verbatim |\n"
    )
    r = subprocess.run(
        ["bash", str(SCRIPTS / "doc-consistency.sh"), "--root", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0
    assert r.stdout.strip() == ""

# --- C9: the hook scans only commits that touch the scanned docs ------------
# `--staged` reads the commit's staged paths. A commit of code alone cannot
# change the verdict, so it prints nothing; a commit that stages one of the
# scanned docs, or the script with its token list, gets the full scan.

def _staged_repo(tmp_path):
    (tmp_path / "BLUEPRINT.md").write_text("feature is done when the FULL frozen suite is green\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("A = 1\n")
    _init_git(tmp_path)
    return tmp_path


def _staged_scan(repo):
    return subprocess.run(["bash", str(SCRIPTS / "doc-consistency.sh"), "--staged"],
                          cwd=repo, capture_output=True, text=True)


def test_doc_consistency_staged_is_silent_for_a_code_only_commit(tmp_path):
    repo = _staged_repo(tmp_path)
    (repo / "src/a.py").write_text("A = 2\n")
    subprocess.run(["git", "add", "src/a.py"], cwd=repo, check=True)
    r = _staged_scan(repo)
    assert r.returncode == 0 and r.stdout.strip() == ""


@pytest.mark.parametrize("staged", ["BLUEPRINT.md", "tasks/CURRENT.md", "scripts/doc-consistency.sh"])
def test_doc_consistency_staged_scans_when_a_scanned_doc_or_the_script_changes(tmp_path, staged):
    repo = _staged_repo(tmp_path)
    (repo / staged).parent.mkdir(parents=True, exist_ok=True)
    (repo / staged).write_text((repo / staged).read_text() + "x\n" if (repo / staged).exists() else "x\n")
    subprocess.run(["git", "add", staged], cwd=repo, check=True)
    r = _staged_scan(repo)
    assert r.returncode == 0
    assert "DOC-CONSISTENCY WARNING" in r.stdout and "BLUEPRINT.md" in r.stdout


def test_doc_consistency_staged_scans_when_staging_is_unknown(tmp_path):
    (tmp_path / "BLUEPRINT.md").write_text("feature is done when the FULL frozen suite is green\n")
    r = _staged_scan(tmp_path)  # not a repository: git cannot say what is staged
    assert r.returncode == 0 and "DOC-CONSISTENCY WARNING" in r.stdout


def test_pre_commit_hook_scans_staged_docs_only():
    hook = (SCRIPTS.parent / ".githooks/pre-commit").read_text()
    assert 'scripts/doc-consistency.sh" --staged || true' in hook










METRICS_REPORT = SCRIPTS / "metrics-report.py"


def _metrics_root(tmp_path, with_git=False):
    """Build a tmp project root with ONLY post-teardown-durable sources.

    Deliberately no .pipeline-state/ at all: the success teardown wipes it
    (orchestrate.sh), so the metrics row must be recomputable from what
    outlives the milestone — .measurement/, .em-archive/, the committed
    flake ledger, and git history (D-108's lesson, applied).
    """
    meas = tmp_path / ".measurement"
    meas.mkdir(parents=True)
    (meas / "counters").write_text(
        "2026-08-06T10:00:05Z\texit rc=9 phase=plan task=<none> "
        "spec=7 revisions=2 elapsed=101s\n"
        "2026-08-06T10:01:30Z\texit rc=0 phase=<none> task=<none> "
        "spec=7 revisions=1 elapsed=160s\n"
        "2026-08-06T10:02:00Z\texit rc=1 phase=<none> task=src/x.py "
        "spec=8 revisions=1 elapsed=30s\n"
    )
    (meas / "timings-2026-08-06T10:01:30Z.tsv").write_text(
        "10:00:00\t0s\trun start (budget 1200s)\n"
        "10:00:05\t5s\tpre-flight done (spec v7)\n"
        "10:01:00\t60s\tpytest tests\n"
        "10:01:30\t90s\tem-call plan\n"
        "10:02:30\t150s\tpytest selftest\n"
    )
    for name, meta in (
        ("2026-08-06_100100_plan", "spec_version=7\nverdict=accepted\n"),
        ("2026-08-06_100130_diagnosis",
         "spec_version=7\noutcome=schema_invalid\n"),
        ("2026-08-06_100200_plan", "spec_version=8\nverdict=accepted\n"),
    ):
        d = tmp_path / ".em-archive" / name
        d.mkdir(parents=True)
        (d / "meta.txt").write_text(meta)
    (tmp_path / ".pipeline-flakes.json").write_text(
        json.dumps({
            "schema_version": 1,
            "nodes": {
                "T1": [{"spec_version": 6, "isolation_passes": 1}],
                "T2": [{"spec_version": 7, "isolation_passes": 2}],
            },
        })
    )
    assert not (tmp_path / ".pipeline-state").exists()
    if with_git:
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t",
             "commit", "-q",              "--allow-empty", "-m", "[success] spec v7"],
            cwd=tmp_path, check=True,
        )
    return tmp_path


def test_metrics_report_evidence_on_empty_substrate(tmp_path):
    """--evidence on an empty substrate prints zeros and writes nothing."""
    r = subprocess.run(
        [sys.executable, str(METRICS_REPORT), "--root", str(tmp_path),
         "--evidence"],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    assert "gate_hours=0.00" in r.stdout
    assert "em_calls=0" in r.stdout
    assert not (tmp_path / ".measurement" / "metrics.tsv").exists()


def test_metrics_report_records_row_and_is_idempotent(tmp_path):
    """Append mode records one row per milestone+feature, never duplicates."""
    root = _metrics_root(tmp_path, with_git=True)
    for _ in range(2):
        r = subprocess.run(
            [sys.executable, str(METRICS_REPORT), "--root", str(root)],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr
    out = root / ".measurement" / "metrics.tsv"
    lines = out.read_text().splitlines()
    assert lines[0] == "\t".join([
        "milestone", "date", "feature", "gate_hours", "selftest_count",
        "selftest_s", "em_calls", "em_waste", "flakes", "success_runs",
        "retry_runs", "human_edits", "post_success_fixes", "legacy_regressions",
        "coded_independent", "coded_guided", "coded_supplied",
    ])
    assert len(lines) == 2
    row = lines[1].split("\t")
    assert row[2] == "v7"                       # feature from [success] subject
    assert row[3] == "0.07"                     # (101s + 160s) of spec-7 runs
    assert row[4] == "2" and row[5] == "115"    # two test phases, 55s + 60s
    assert row[6] == "2" and row[7] == "1"      # spec-7 calls, invalid waste
    assert row[8] == "1"                        # flake at spec v7
    assert row[9] == "1" and row[10] == "1"     # rc=0 vs rc=9, spec 7 only
    assert "already recorded" in r.stdout


def test_metrics_report_self_ignores_sink(tmp_path):
    """The .measurement sink must never surface in the tree.

    The Blueprint's own tree shipped an untracked .measurement/ (created by
    a direct metrics-report run, which — unlike orchestrate.sh's writers —
    never self-ignored the dir). append_row now writes the same '*'
    self-ignore the .em-archive/.coder-archive/.measurement orchestrate
    writers use, so the dir stays clean in the Blueprint and in children
    whose .gitignore predates the .measurement/ entry."""
    root = _metrics_root(tmp_path, with_git=True)
    assert not (root / ".measurement" / ".gitignore").exists()
    r = subprocess.run(
        [sys.executable, str(METRICS_REPORT), "--root", str(root)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    gi = root / ".measurement" / ".gitignore"
    assert gi.exists() and gi.read_text().strip() == "*"


def test_metrics_report_spec_scoping_ignores_other_specs(tmp_path):
    """Rows for other spec versions (counters/em/flakes) are excluded."""
    root = _metrics_root(tmp_path, with_git=True)
    r = subprocess.run(
        [sys.executable, str(METRICS_REPORT), "--root", str(root),
         "--evidence"],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    assert "em_calls=2" in r.stdout            # the spec-8 entry is excluded
    assert "success_runs=1  retry_runs=1" in r.stdout
    assert "feature v7" in r.stdout


def test_metrics_report_v_prefixed_feature_override_records_row(tmp_path):
    """The orchestrator success path passes `--feature v$FROZEN_V` (e.g. v99).
    That shape must record a metrics.tsv row, not crash on int('v99') — which
    the caller's `|| true` swallowed silently, so the loop never produced a
    row (the defect this pins)."""
    root = _metrics_root(tmp_path, with_git=True)
    r = subprocess.run(
        [sys.executable, str(METRICS_REPORT), "--root", str(root),
         "--feature", "v99"],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    out = root / ".measurement" / "metrics.tsv"
    assert out.is_file(), "v-prefixed feature override must write a row"
    row = out.read_text().splitlines()[1].split("\t")
    assert row[2] == "v99"         # stored back with the v prefix
    assert row[3] == "0.00"        # no spec-99 counters -> 0 gate hours
    assert "recorded" in r.stdout


def test_metrics_report_evidence_matches_recorded_row(tmp_path):
    """--evidence prints the same numbers the recorded row carries."""
    root = _metrics_root(tmp_path, with_git=True)
    r = subprocess.run(
        [sys.executable, str(METRICS_REPORT), "--root", str(root),
         "--evidence"],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    assert "feature v7" in r.stdout
    assert "success_runs=1  retry_runs=1" in r.stdout
    assert not (root / ".measurement" / "metrics.tsv").exists()


def test_metrics_report_timings_scoped_to_requested_spec(tmp_path):
    """selftest timing columns come from the requested spec's OWN timings copy,
    never the newest file: a milestone whose run left no timings reports zero
    test phases, not another milestone's (the v105-showed-v101's-152s defect).
    Copies are matched on the `(spec vN)` pre-flight marker."""
    root = _metrics_root(tmp_path, with_git=True)
    # A newer copy for a DIFFERENT spec (v8), with one test phase of its own.
    (root / ".measurement" / "timings-2026-08-06T10:05:00Z.tsv").write_text(
        "10:00:00\t0s\trun start (budget 1200s)\n"
        "10:00:05\t5s\tpre-flight done (spec v8)\n"
        "10:01:00\t60s\tpytest tests\n"
    )
    out = root / ".measurement" / "metrics.tsv"
    # v8 -> its own copy (1 phase); v7 -> its copy (2 phases); a spec with no
    # copy -> 0, NOT the newest file's phases.
    for feat, exp_count in (("v8", "1"), ("v7", "2"), ("v404", "0")):
        if out.exists():
            out.unlink()
        r = subprocess.run(
            [sys.executable, str(METRICS_REPORT), "--root", str(root),
             "--feature", feat],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr
        row = out.read_text().splitlines()[1].split("\t")
        assert row[4] == exp_count, (feat, row)


# --- validate-plan.py --synthesize-plan (B3 mechanical plan synthesis) -------
# When the TPM's ERD-DELTA carries the complete decomposition — a verbatim
# coder brief for EVERY inventory file, a DAG statement, and a test-to-file pin
# for every milestone node-id — the plan is fully determined and no EM call is
# needed: cmd_synthesize_plan prints that plan JSON (exit 0). On any missing
# piece it refuses (exit 1, `PLAN GATE FAIL:` on stderr) and the orchestrator
# falls back to the EM full emission. These tests pin the success placement and
# each refusal against minimal synthetic ERD-DELTA/contract/delta fixtures.

SYNTH_CONTRACTS = {
    "files": ["src/a.py", "src/b.py"],
    # entry_points self-pin through their module path (src.a -> src/a.py);
    # the route carries a D-120 file pin so its id lands on src/b.py's task.
    "entry_points": ["src.a", "src.b:handler"],
    "routes": [{"id": "route-items", "path": "/items", "file": "src/b.py"}],
    "test_mapping": {"tests/test_a.py::test_one": "src/a.py"},
}

SYNTH_BRIEF_A = "Implement module a.\nLine two of the a brief."
SYNTH_BRIEF_B = "Implement module b."


def _synth_erd(brief_a=SYNTH_BRIEF_A, brief_b=SYNTH_BRIEF_B,
               dag="`src/b.py` depends on `src/a.py`",
               pins=("`tests/test_a.py::test_one` -> `src/a.py`",
                     "`tests/test_b.py::test_two` -> `src/b.py`")):
    """A minimal ERD-DELTA.md for --synthesize-plan. Any piece can be dropped
    (brief_x=None) or replaced (dag="") to exercise a refusal. The DAG section
    heading is deliberately NOT "Task order" so only the `dag` body can supply
    a chain; `pins` becomes the "## Test-to-file mapping" table."""
    parts = ["# ERD-DELTA", "", "## Coder briefs (verbatim)", ""]
    if brief_a is not None:
        parts += ["### T1 — src/a.py (module a)", brief_a, ""]
    if brief_b is not None:
        parts += ["### T2 — src/b.py (handler b)", brief_b, ""]
    parts += ["## Dependencies", "", dag, "", "## Test-to-file mapping", ""]
    parts += list(pins)
    return "\n".join(parts) + "\n"


@pytest.fixture
def synth_repo(tmp_path):
    """Repo layout --synthesize-plan reads: frozen contracts + VERSION and an
    ERD-DELTA carrying the TPM briefs/DAG/pins. The delta file(s) are written
    per test by _write_delta and passed as CLI args."""
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps(SYNTH_CONTRACTS))
    (approved / "VERSION").write_text("7\n")
    (approved / "ERD-DELTA.md").write_text(_synth_erd())
    return tmp_path


def _write_delta(repo, name="delta.json", *,
                 changed_files=("src/a.py", "src/b.py"),
                 changed_tests=("tests/test_a.py::test_one",
                                "tests/test_b.py::test_two"),
                 granularity="function",
                 changed_contract_ids=("route-items", "src.a")):
    (repo / name).write_text(json.dumps({
        "changed_files": list(changed_files),
        "changed_tests": list(changed_tests),
        "changed_tests_granularity": granularity,
        "changed_contract_ids": list(changed_contract_ids),
    }))
    return name


def run_synthesize(repo, *delta_names):
    return subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--synthesize-plan", *delta_names],
        cwd=repo, capture_output=True, text=True,
    )


def test_synthesize_plan_full_success(synth_repo):
    """Complete ERD-DELTA (briefs + DAG + pins) → the plan is fully determined:
    one task per contracts.files entry in files order, ids from the brief
    headings, verbatim briefs, resolved depends_on, and version/erd_version."""
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr
    plan = json.loads(r.stdout)
    assert plan["version"] == 1
    assert plan["erd_version"] == 7          # int from scripts/.approved/VERSION
    assert [t["id"] for t in plan["tasks"]] == ["T1", "T2"]
    t1, t2 = plan["tasks"]
    assert t1["file"] == "src/a.py" and t2["file"] == "src/b.py"
    # keys are EXACTLY the six the contract names — no extras, none dropped
    exact = {"id", "file", "depends_on", "brief", "contracts", "tests"}
    assert set(t1) == exact and set(t2) == exact
    # depends_on are task ids (never paths), resolved from the DAG prose
    assert t1["depends_on"] == [] and t2["depends_on"] == ["T1"]
    # briefs are the TPM's verbatim blocks, multi-line preserved
    assert t1["brief"] == SYNTH_BRIEF_A
    assert t2["brief"] == SYNTH_BRIEF_B
    # tests come from the pins owned by each file
    assert t1["tests"] == ["tests/test_a.py::test_one"]
    assert t2["tests"] == ["tests/test_b.py::test_two"]


def test_synthesize_plan_contract_placement_by_file_pins(synth_repo):
    """Changed contract ids are pinned to the task that owns their file: the
    entry-point self-pin (src.a → src/a.py) lands on T1, the route's D-120
    file pin (route-items → src/b.py) lands on T2 — never the other way."""
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr
    t1, t2 = json.loads(r.stdout)["tasks"]
    assert t1["contracts"] == ["src.a"]
    assert t2["contracts"] == ["route-items"]


def test_synthesize_plan_planning_only_brief_supersedes_restated_copy(
    synth_repo,
):
    """A planning-only repair may restate every complete coder brief so B3
    works after task-state loss. Its self-contained brief replaces the older
    copy; concatenation duplicates the task and can exceed the plan gate's
    brief limit (Vortex v20). Test/contract scope still comes from the earlier
    behavioral delta independently of brief selection."""
    approved = synth_repo / "scripts" / ".approved"
    older = _synth_erd(brief_a="Older complete module-a brief.")
    newer = _synth_erd(brief_a="Newest complete module-a brief.")
    (approved / "ERD-DELTA-v6.md").write_text(older)
    (approved / "ERD-DELTA-v7.md").write_text(newer)
    _write_delta(
        synth_repo, "DELTA-v6.json",
        changed_files=["src/a.py", "src/b.py"],
        changed_tests=[
            "tests/test_a.py::test_one", "tests/test_b.py::test_two",
        ],
        changed_contract_ids=["src.a", "route-items"],
    )
    _write_delta(
        synth_repo, "DELTA-v7.json",
        changed_files=[], changed_tests=[], changed_contract_ids=[],
    )

    r = run_synthesize(synth_repo, "DELTA-v6.json", "DELTA-v7.json")
    assert r.returncode == 0, r.stderr
    t1, t2 = json.loads(r.stdout)["tasks"]
    assert t1["brief"] == "Newest complete module-a brief."
    assert "Older complete" not in t1["brief"]
    assert t1["tests"] == ["tests/test_a.py::test_one"]
    assert t2["tests"] == ["tests/test_b.py::test_two"]
    assert t1["contracts"] == ["src.a"]
    assert t2["contracts"] == ["route-items"]


def test_synthesize_plan_missing_brief_refused(synth_repo):
    """No verbatim coder brief for an inventory file → refuse; the EM must
    emit the full plan. The refusal names the unbriefed file."""
    (synth_repo / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
        _synth_erd(brief_b=None))
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "PLAN GATE FAIL:" in r.stderr
    assert "no verbatim coder brief" in r.stderr
    assert "src/b.py" in r.stderr


def test_synthesize_plan_missing_dag_refused(synth_repo):
    """Two files but no DAG statement → refuse: dependencies are semantic,
    never assumed empty."""
    (synth_repo / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
        _synth_erd(dag=""))
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "PLAN GATE FAIL:" in r.stderr
    assert "no DAG statement" in r.stderr


def test_synthesize_plan_unpinned_scope_id_refused(synth_repo):
    """A function-granularity delta records a changed test with no ownership
    pin anywhere (frozen test_mapping ∪ ERD-DELTA mapping) → refuse: the EM
    must place it. Function granularity never trims, so the id survives to the
    unpinned check (a file-granular delta would trim it — see the companion
    test below)."""
    _write_delta(synth_repo, changed_files=["src/a.py"],
                 changed_tests=["tests/test_a.py::test_ghost"],
                 granularity="function")
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "PLAN GATE FAIL:" in r.stderr
    assert "no ownership pin" in r.stderr
    assert "tests/test_a.py::test_ghost" in r.stderr


def test_synthesize_plan_file_granular_unpinned_id_trimmed(synth_repo):
    """The negative-space companion (Rule 6): the SAME unpinned id under FILE
    granularity is trimmed out of the milestone slice, so the plan synthesizes
    cleanly (exit 0). This proves the function-granularity refusal above is the
    granularity check firing, not the id being intrinsically rejected."""
    _write_delta(synth_repo, changed_files=["src/a.py"],
                 changed_tests=["tests/test_a.py::test_ghost"],
                 granularity="file")
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr


def test_synthesize_plan_self_dependency_refused(synth_repo):
    """A task that depends on its own file is a self-loop and must be refused
    at synthesis. Pinned as a hard gate on the host lane's fix of the dead
    guard (task-id vs file-path comparison) that let the loop through."""
    (synth_repo / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
        _synth_erd(dag="`src/a.py` depends on `src/a.py`"))
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "self-dependency" in r.stderr


def test_synthesize_plan_chain_dag_and_edge_dedupe(synth_repo):
    """The "Task order: T1 -> T2" chain form resolves the same T2→T1 edge as a
    `depends on` line, and a duplicated edge (chain AND explicit line) dedupes
    to a single entry via the id set."""
    dag = ("Task order: T1 (module a) -> T2 (handler b)\n\n"
           "`src/b.py` depends on `src/a.py`")
    (synth_repo / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
        _synth_erd(dag=dag))
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr
    t1, t2 = json.loads(r.stdout)["tasks"]
    assert t1["depends_on"] == []
    assert t2["depends_on"] == ["T1"]


# --- C2a: mechanical acceptance-only synthesis for explicit no_edit_files ----

def _setup_c2a_no_edit(repo, *, include_smoke=True, create_file=True,
                       no_edit_files=("src/a.py",),
                       delta_changed_files=("src/b.py",),
                       contract_changed_files=None,
                       changed_tests=("tests/test_b.py::test_two",),
                       changed_contract_ids=("route-items",),
                       dag="- `src/a.py` depends on nothing\n- `src/b.py` depends on `src/a.py`",
                       brief_a=None, brief_b=SYNTH_BRIEF_B):
    approved = repo / "scripts" / ".approved"
    contracts = dict(SYNTH_CONTRACTS, no_edit_files=list(no_edit_files))
    if include_smoke:
        contracts["smoke_checks"] = {"src/a.py": "true"}
    if contract_changed_files is not None:
        contracts["changed_files"] = list(contract_changed_files)
    (approved / "contracts.json").write_text(json.dumps(contracts))
    (approved / "ERD-DELTA.md").write_text(
        _synth_erd(brief_a=brief_a, brief_b=brief_b, dag=dag))
    if create_file:
        (repo / "src").mkdir(exist_ok=True)
        (repo / "src" / "a.py").write_text("VALUE = 1\n")
    _write_delta(
        repo,
        changed_files=delta_changed_files,
        changed_tests=changed_tests,
        changed_contract_ids=changed_contract_ids,
    )


def test_c2a_synthesizes_acceptance_only_task_for_explicit_no_edit_file(synth_repo):
    """Everything v231 shape: existing frozen no_edit file with no verbatim
    brief gets a deterministic minimal acceptance-only task and passes validate()."""
    _setup_c2a_no_edit(synth_repo)
    r1 = run_synthesize(synth_repo, "delta.json")
    r2 = run_synthesize(synth_repo, "delta.json")
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == r2.stdout
    plan = json.loads(r1.stdout)
    assert [t["id"] for t in plan["tasks"]] == ["T1", "T2"]
    t1, t2 = plan["tasks"]
    assert t1["file"] == "src/a.py" and t2["file"] == "src/b.py"
    assert t1["depends_on"] == [] and t2["depends_on"] == ["T1"]
    assert t1["contracts"] == [] and t2["contracts"] == ["route-items"]
    assert t1["tests"] == [] and t2["tests"] == ["tests/test_b.py::test_two"]
    assert t1["brief"] == (
        "No edits permitted for src/a.py (explicitly frozen as unchanged); "
        "run acceptance checks only."
    )
    assert "`" not in t1["brief"] and "src/b.py" not in t1["brief"]
    assert t2["brief"] == SYNTH_BRIEF_B
    # Full validate-plan.py gate accepts the synthesized plan.
    approved = synth_repo / "scripts" / ".approved"
    (approved / "test-nodeids").write_text("tests/test_b.py::test_two\n")
    (approved / "DELTA-v7.json").write_text((synth_repo / "delta.json").read_text())
    (synth_repo / "tests").mkdir(exist_ok=True)
    (synth_repo / "tests" / "test_b.py").write_text("def test_two():\n    pass\n")
    (synth_repo / "tasks").mkdir(exist_ok=True)
    (synth_repo / "tasks" / "plan.json").write_text(r1.stdout)
    v = subprocess.run([sys.executable, str(VALIDATE_PLAN)],
                       cwd=synth_repo, capture_output=True, text=True)
    assert v.returncode == 0, v.stderr


def test_c2a_preserves_supplied_ids_and_allocates_missing_without_collision(synth_repo):
    """Supplied task IDs stay verbatim; missing IDs allocate lowest unused T<n>."""
    approved = synth_repo / "scripts" / ".approved"
    contracts = dict(
        SYNTH_CONTRACTS,
        files=["src/a.py", "src/b.py", "src/c.py"],
        no_edit_files=["src/b.py"],
        smoke_checks={"src/b.py": "true"},
    )
    (approved / "contracts.json").write_text(json.dumps(contracts))
    (synth_repo / "src").mkdir(exist_ok=True)
    (synth_repo / "src" / "b.py").write_text("VALUE = 1\n")
    erd = "\n".join([
        "# ERD-DELTA", "",
        "## Coder briefs (verbatim)", "",
        "### T1 — src/a.py (module a)", SYNTH_BRIEF_A, "",
        "### T2 — src/c.py (module c)", "Implement module c.", "",
        "## Dependencies", "",
        "- `src/a.py` depends on nothing",
        "- `src/b.py` depends on `src/a.py`",
        "- `src/c.py` depends on `src/b.py`", "",
        "## Test-to-file mapping", "",
        "`tests/test_a.py::test_one` -> `src/a.py`",
        "`tests/test_c.py::test_three` -> `src/c.py`", "",
    ])
    (approved / "ERD-DELTA.md").write_text(erd)
    _write_delta(
        synth_repo,
        changed_files=("src/a.py", "src/c.py"),
        changed_tests=("tests/test_a.py::test_one", "tests/test_c.py::test_three"),
        changed_contract_ids=("src.a",),
    )
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr
    by_file = {t["file"]: t for t in json.loads(r.stdout)["tasks"]}
    assert by_file["src/a.py"]["id"] == "T1"
    assert by_file["src/b.py"]["id"] == "T3"
    assert by_file["src/c.py"]["id"] == "T2"
    assert by_file["src/b.py"]["depends_on"] == ["T1"]
    assert by_file["src/c.py"]["depends_on"] == ["T3"]


def test_c2a_existing_complete_plan_remains_unchanged(synth_repo):
    """When a no_edit file already carries a verbatim brief, keep it verbatim."""
    _setup_c2a_no_edit(synth_repo, brief_a=SYNTH_BRIEF_A)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr
    t1, t2 = json.loads(r.stdout)["tasks"]
    assert t1["brief"] == SYNTH_BRIEF_A
    assert t2["brief"] == SYNTH_BRIEF_B


def test_c2a_refuses_multi_delta_range(synth_repo):
    """C2a applies to a single active delta only."""
    _setup_c2a_no_edit(synth_repo)
    approved = synth_repo / "scripts" / ".approved"
    erd = (approved / "ERD-DELTA.md").read_text()
    (approved / "ERD-DELTA-v6.md").write_text(erd)
    (approved / "ERD-DELTA-v7.md").write_text(erd)
    _write_delta(synth_repo, "DELTA-v6.json", changed_files=("src/b.py",),
                 changed_tests=("tests/test_b.py::test_two",),
                 changed_contract_ids=("route-items",))
    _write_delta(synth_repo, "DELTA-v7.json", changed_files=(),
                 changed_tests=(), changed_contract_ids=())
    r = run_synthesize(synth_repo, "DELTA-v6.json", "DELTA-v7.json")
    assert r.returncode == 1
    assert "no verbatim coder brief" in r.stderr


def test_c2a_refuses_repair_synthesis(synth_repo):
    """Repair synthesis (--repair) is excluded from C2a."""
    _setup_c2a_no_edit(synth_repo)
    prior = {
        "version": 1, "erd_version": 6,
        "tasks": [
            {"id": "T1", "file": "src/a.py", "depends_on": [],
             "brief": "old", "contracts": [], "tests": []},
            {"id": "T2", "file": "src/b.py", "depends_on": ["T1"],
             "brief": "old", "contracts": [], "tests": ["tests/test_b.py::test_two"]},
        ],
    }
    scope = {"carried": [prior["tasks"][0]], "map_nodeids": ["tests/test_b.py::test_two"]}
    (synth_repo / "prior.json").write_text(json.dumps(prior))
    (synth_repo / "scope.json").write_text(json.dumps(scope))
    r = subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--synthesize-plan",
         "--repair", "prior.json", "scope.json", "delta.json"],
        cwd=synth_repo, capture_output=True, text=True,
    )
    assert r.returncode == 1
    assert "no verbatim coder brief" in r.stderr


@pytest.mark.parametrize("overrides", [
    {"delta_changed_files": ("src/a.py", "src/b.py")},
    {"contract_changed_files": ("src/a.py", "src/b.py")},
    {"no_edit_files": ()},
    {"create_file": False},
])
def test_c2a_refuses_ineligible_file_conditions(synth_repo, overrides):
    """Refuse if file is in changed_files, not in no_edit_files, or absent on disk."""
    _setup_c2a_no_edit(synth_repo, **overrides)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "no verbatim coder brief" in r.stderr and "src/a.py" in r.stderr


def test_c2a_refuses_unchanged_file_owning_changed_contract(synth_repo):
    """A changed contract pinned to the unbriefed no_edit file is contradictory."""
    _setup_c2a_no_edit(synth_repo, changed_contract_ids=("src.a", "route-items"))
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "own changed contract" in r.stderr and "src/a.py" in r.stderr


@pytest.mark.parametrize("dag,expected", [
    ("- `src/a.py` depends on nothing\n- `src/a.py` depends on `src/b.py`", "conflicting DAG"),
    ("Task order: T1 -> T2\n- `src/b.py` depends on `src/a.py`", "ambiguous Task order"),
    ("- `src/a.py` depends on src/b.py\n- `src/b.py` depends on `src/a.py`", "ambiguous dependency"),
])
def test_c2a_refuses_ambiguous_or_conflicting_dag(synth_repo, dag, expected):
    """Conflicting, unplaced, or unparsed DAG statements must be refused."""
    _setup_c2a_no_edit(synth_repo, dag=dag)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert expected in r.stderr


@pytest.mark.parametrize("dag", [
    "Task order: T9 (src/a.py) -> T2",
    "Task order: T1 (src/a.py) -> T2 -> missing",
    "Task order: T2 (src/a.py) -> T1 (src/a.py)",
    "`src/b.py` depends on `src/a.py`, src/c.py",
    "`src/a.py` depends on `src/b.py` and src/c.py",
    "`src/a.py` depends on nothing; except src/c.py\n`src/b.py` depends on `src/a.py`",
])
def test_c2a_refuses_ambiguous_order_or_partial_list(synth_repo, dag):
    _setup_c2a_no_edit(synth_repo, dag=dag)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1 and "ambiguous" in r.stderr and not r.stdout


def test_c2a_accepts_consistent_explicit_task_order(synth_repo):
    _setup_c2a_no_edit(synth_repo, dag="Task order: T1 (src/a.py) -> T2")
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["tasks"][1]["depends_on"] == ["T1"]


def test_c2a_does_not_reassign_empty_heading(synth_repo):
    _setup_c2a_no_edit(synth_repo, brief_a="")
    path = synth_repo / "scripts/.approved/ERD-DELTA.md"
    path.write_text(path.read_text().replace("### T1 ", "### T9 "))
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1 and "ambiguous task id" in r.stderr and not r.stdout


def test_c2a_dependency_example_in_brief_is_not_placement(synth_repo):
    _setup_c2a_no_edit(synth_repo, dag="", brief_b="Example: `src/b.py` depends on `src/a.py`")
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1 and "ambiguous dependency" in r.stderr and not r.stdout


@pytest.mark.parametrize("path,field,bad", [
    ("scripts/.approved/contracts.json", "changed_files", None),
    ("delta.json", "changed_contract_ids", "src.a"),
])
def test_c2a_requires_valid_change_lists(synth_repo, path, field, bad):
    _setup_c2a_no_edit(synth_repo)
    data = json.loads((synth_repo / path).read_text())
    data[field] = bad
    (synth_repo / path).write_text(json.dumps(data))
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1 and "no verbatim coder brief" in r.stderr and not r.stdout


def test_c2a_refuses_omitted_unchanged_file_in_multi_file_dag(synth_repo):
    """An unbriefed no_edit file omitted from a multi-file DAG is refused."""
    approved = synth_repo / "scripts" / ".approved"
    contracts = dict(
        SYNTH_CONTRACTS,
        files=["src/a.py", "src/b.py", "src/c.py"],
        no_edit_files=["src/c.py"],
        smoke_checks={"src/c.py": "true"},
    )
    (approved / "contracts.json").write_text(json.dumps(contracts))
    (synth_repo / "src").mkdir(exist_ok=True)
    (synth_repo / "src" / "c.py").write_text("VALUE = 1\n")
    (approved / "ERD-DELTA.md").write_text(
        _synth_erd(dag="`src/b.py` depends on `src/a.py`"))
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "no unambiguous DAG placement" in r.stderr and "src/c.py" in r.stderr


def test_c2a_acceptance_signal_required_and_owned_test_sufficient(synth_repo):
    """Refuse when neither smoke_check nor owned milestone test exists; allow
    when an existing pinned test provides acceptance without a smoke_check."""
    _setup_c2a_no_edit(synth_repo, include_smoke=False)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "no existing acceptance signal" in r.stderr and "src/a.py" in r.stderr
    _setup_c2a_no_edit(
        synth_repo,
        include_smoke=False,
        changed_tests=("tests/test_a.py::test_one", "tests/test_b.py::test_two"),
    )
    r_ok = run_synthesize(synth_repo, "delta.json")
    assert r_ok.returncode == 0, r_ok.stderr
    t1 = json.loads(r_ok.stdout)["tasks"][0]
    assert t1["file"] == "src/a.py" and t1["tests"] == ["tests/test_a.py::test_one"]


# --- D-261: an over-long verbatim brief halts, never falls back to the EM ---
# Everything v92: a 2591-char TPM brief passed the freeze; the synthesized plan
# failed the plan gate and the EM fallback paraphrased every brief.

def test_synthesize_plan_oversized_brief_exits_3_naming_the_brief(synth_repo):
    (synth_repo / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
        _synth_erd(brief_a="a" * (MAX_BRIEF + 1)))
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 3, (r.returncode, r.stderr)
    assert r.stdout == ""
    assert f"T1 — src/a.py is {MAX_BRIEF + 1} chars" in r.stderr
    assert "src/b.py" not in r.stderr


def test_synthesize_plan_brief_at_limit_still_synthesizes(synth_repo):
    """Negative space: exactly MAX_BRIEF_CHARS is accepted."""
    (synth_repo / "scripts" / ".approved" / "ERD-DELTA.md").write_text(
        _synth_erd(brief_a="a" * MAX_BRIEF))
    _write_delta(synth_repo)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr


def test_synthesize_plan_accumulated_briefs_over_limit_exit_3(synth_repo):
    """Two behavioral freezes each under the limit accumulate (D-230) past it:
    the run halts for the TPM instead of asking the EM to shorten them."""
    approved = synth_repo / "scripts" / ".approved"
    half = MAX_BRIEF // 2 + 10
    (approved / "ERD-DELTA-v6.md").write_text(_synth_erd(brief_a="x" * half))
    (approved / "ERD-DELTA-v7.md").write_text(_synth_erd(brief_a="y" * half))
    _write_delta(synth_repo, "DELTA-v6.json")
    _write_delta(synth_repo, "DELTA-v7.json")
    r = run_synthesize(synth_repo, "DELTA-v6.json", "DELTA-v7.json")
    assert r.returncode == 3, (r.returncode, r.stderr)
    assert "T1 — src/a.py" in r.stderr


def test_check_brief_lengths_names_each_oversized_brief(tmp_path):
    erd = tmp_path / "ERD-DELTA.md"
    erd.write_text(_synth_erd(brief_a="a" * (MAX_BRIEF + 91),
                              brief_b="b" * MAX_BRIEF))
    r = subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--check-brief-lengths", str(erd)],
        capture_output=True, text=True)
    assert r.returncode == 1
    assert f"T1 — src/a.py is {MAX_BRIEF + 91} chars (max {MAX_BRIEF})" in r.stderr
    refused = [line for line in r.stderr.splitlines() if not line.startswith("WARNING")]
    assert "src/b.py" not in "".join(refused), "a full brief is a warning (D-324)"
    erd.write_text(_synth_erd(brief_a="a" * MAX_BRIEF))
    r = subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--check-brief-lengths", str(erd)],
        capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_refreeze_rejects_oversized_verbatim_brief(freezable_repo):
    """The freeze itself refuses the brief (in --diff mode, before approval)."""
    (freezable_repo / "scripts" / ".approved" / "incoming"
     / "ERD-DELTA.md").write_text(
        VALID_ERD_DELTA + "\n## Coder briefs (verbatim)\n\n"
        "### T1 — src/app.py (long)\n" + "z" * (MAX_BRIEF + 1) + "\n")
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    out = r.stdout + r.stderr
    assert f"T1 — src/app.py is {MAX_BRIEF + 1} chars" in out
    assert "D-261" in out


# --- D-262: a `depends on` line may list several dependencies ---------------

def _three_file_synth_repo(repo, dag):
    approved = repo / "scripts" / ".approved"
    contracts = dict(SYNTH_CONTRACTS, files=["src/a.py", "src/b.py", "src/c.py"])
    (approved / "contracts.json").write_text(json.dumps(contracts))
    erd = _synth_erd(dag=dag).replace(
        "## Dependencies",
        "### T3 — src/c.py (module c)\nImplement module c.\n\n## Dependencies")
    (approved / "ERD-DELTA.md").write_text(erd)
    _write_delta(repo, changed_files=("src/a.py", "src/b.py", "src/c.py"))


@pytest.mark.parametrize("dag", [
    "`src/c.py` depends on `src/a.py`, `src/b.py`",
    "`src/c.py` depends on `src/a.py` and `src/b.py`.",
    "- `src/c.py` depends on `src/b.py`, and `src/a.py`",
])
def test_synthesize_plan_keeps_every_edge_of_a_list_line(synth_repo, dag):
    """Everything M3.5: only the first file of a list became an edge."""
    _three_file_synth_repo(synth_repo, dag)
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr
    by_file = {t["file"]: t for t in json.loads(r.stdout)["tasks"]}
    assert by_file["src/c.py"]["depends_on"] == ["T1", "T2"]


def test_synthesize_plan_list_line_with_unknown_file_is_refused(synth_repo):
    """Every listed file is an edge, so an unknown one is a loud refusal."""
    _three_file_synth_repo(
        synth_repo, "`src/c.py` depends on `src/a.py`, `src/ghost.py`")
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 1
    assert "src/ghost.py" in r.stderr


def test_active_erd_context_lists_every_edge_of_a_list_line(synth_repo):
    """The EM's compacted packet strips raw DAG lines and re-emits parsed
    edges, so a dropped edge vanished from its view as well."""
    _three_file_synth_repo(
        synth_repo, "`src/c.py` depends on `src/a.py`, `src/b.py`")
    approved = synth_repo / "scripts" / ".approved"
    erd = (approved / "ERD-DELTA.md").read_text()
    (approved / "ERD-DELTA-v6.md").write_text(erd)
    (approved / "ERD-DELTA-v7.md").write_text(erd.replace("module c.", "module c!"))
    names = ("src/a.py", "src/b.py", "src/c.py")
    _write_delta(synth_repo, "DELTA-v6.json", changed_files=names)
    _write_delta(synth_repo, "DELTA-v7.json", changed_files=names)
    r = subprocess.run(
        [sys.executable, str(VALIDATE_PLAN), "--active-erd-context",
         "DELTA-v6.json", "DELTA-v7.json"],
        cwd=synth_repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "## Task DAG (active, deduplicated)" in r.stdout
    assert "`src/c.py` depends on `src/a.py`" in r.stdout
    assert "`src/c.py` depends on `src/b.py`" in r.stdout


def test_orchestrate_halts_on_oversized_brief_before_em_fallback():
    """ensure_plan dies on synthesis exit 3; only other refusals reach the
    'falling back to EM planning' line."""
    body = _extract_shell_function(ORCHESTRATE, "ensure_plan")
    halt = body.index('if [ "$synth_rc" -eq 3 ]; then')
    assert "die " in body[halt:body.index("fi", halt)]
    assert halt < body.index("falling back to EM planning")


# --- 2a teeth: violating-fixture tests for the three PARTIAL gates
# (gate audit pass 2, 2026-08-24; report: tasks/AUDIT-gates-2026-08-24.md in
# the vortex child) ---
# Audit pass 2 classified check-ac-postconditions, check-test-direction, and
# flake-ledger as wired and running but lacking a dedicated violating-fixture
# test: nothing in the suite builds an input that breaks the gate's contract
# and asserts the gate catches it. Each test below does exactly that, plus a
# clean companion so the fixture itself is pinned.

CHECK_AC_POST = SCRIPTS / "check-ac-postconditions.py"
CHECK_TEST_DIRECTION = SCRIPTS / "check-test-direction.py"


def _run_ac_post(tmp_path, name, text):
    f = tmp_path / name
    f.write_text(text)
    return subprocess.run(
        [sys.executable, str(CHECK_AC_POST), str(f)],
        capture_output=True, text=True,
    )


def test_ac_post_state_verb_without_postcondition_fails(tmp_path):
    r = _run_ac_post(tmp_path, "PRD.md",
                     "## AC-1\nThe system shall terminate the process.\n")
    assert r.returncode == 1
    assert "AC-1: state-changing verb (terminate) " \
           "without 'such that' post-condition clause" in r.stderr


def test_ac_post_state_verb_with_postcondition_passes(tmp_path):
    r = _run_ac_post(
        tmp_path, "PRD.md",
        "## AC-1\nThe system shall terminate the process, such that the "
        "health endpoint returns 503.\n")
    assert r.returncode == 0, r.stderr


def test_ac_post_no_state_verb_passes(tmp_path):
    r = _run_ac_post(tmp_path, "PRD.md",
                     "## AC-1\nThe status page shows the model name.\n")
    assert r.returncode == 0, r.stderr


def _direction_fixture(tmp_path, carried_source):
    approved = tmp_path / "approved"
    staging = tmp_path / "staging"
    repo_tests = tmp_path / "repo-tests"
    for d in (approved, staging, repo_tests):
        d.mkdir(parents=True)
    (approved / "PRD.md").write_text("## AC-1\nThe daemon starts.\n")
    (staging / "ERD-DELTA.md").write_text("## AC-2\nNew behavior.\n")
    (repo_tests / "test_carried.py").write_text(carried_source)
    return staging, approved, repo_tests


def _run_test_direction(staging, approved, repo_tests):
    return subprocess.run(
        [sys.executable, str(CHECK_TEST_DIRECTION),
         "--tests-dir", str(repo_tests),
         "--staging", str(staging),
         "--approved", str(approved),
         "--repo-tests", str(repo_tests)],
        capture_output=True, text=True,
    )


def test_test_direction_carried_cites_new_ac_fails(tmp_path):
    staging, approved, repo_tests = _direction_fixture(
        tmp_path, "def test_a():\n    assert 'AC-2' in SPEC\n")
    r = _run_test_direction(staging, approved, repo_tests)
    assert r.returncode == 1
    assert "carried-forward test cites AC id(s) AC-2" in r.stderr


def test_test_direction_carried_cites_only_known_ac_passes(tmp_path):
    staging, approved, repo_tests = _direction_fixture(
        tmp_path, "def test_a():\n    assert 'AC-1' in SPEC\n")
    r = _run_test_direction(staging, approved, repo_tests)
    assert r.returncode == 0, r.stderr


# --- C2b: advisory discovery of tests referencing superseded ACs -------------

_V234_STORE_FROG_BASE = (
    "# AC-70\n"
    "def test_frog_quota_error_keeps_previous_state():\n"
    "    assert ['kept'] == ['kept']\n"
    "\n\n"
    "# AC-71\n"
    "def test_the_box_has_a_dotted_edge_and_shows_its_frog():\n"
    "    out = ['dashed', 'rgb(93, 111, 147)', 'visible']\n"
    "    assert out == ['dashed', 'rgb(93, 111, 147)', 'visible']\n"
)


def _c2b_fixture(tmp_path, *, superseded_section, repo_files, staged_files=None,
                 removed_lines=(), changed_section="- AC-462: New pond pen box.\n",
                 prd_acs=("AC-70", "AC-71", "AC-72", "AC-73")):
    approved = tmp_path / "approved"
    staging = tmp_path / "staging"
    repo_tests = tmp_path / "repo-tests"
    for d in (approved, staging, repo_tests):
        d.mkdir(parents=True)
    (approved / "PRD.md").write_text(
        "\n".join(f"- {ac}: Existing requirement." for ac in prd_acs) + "\n")
    (staging / "ERD-DELTA.md").write_text(
        "# ERD-DELTA\n\n"
        "## Changed acceptance criteria\n\n"
        f"{changed_section}\n"
        "## Superseded acceptance criteria\n\n"
        f"{superseded_section}\n\n"
        "## Changed files\n\n- `src/static/base.css`\n"
    )
    for rel, content in repo_files.items():
        p = repo_tests / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    if staged_files:
        for rel, content in staged_files.items():
            p = staging / "tests" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
    if removed_lines:
        (staging / "REMOVED").write_text("\n".join(removed_lines) + "\n")
    return staging, approved, repo_tests


def test_c2b_v234_superseded_ac71_unchanged_function_in_partial_file(tmp_path):
    """Everything v234 regression: test_store_frog.py is partially modified,
    leaving # AC-71 test_the_box_has_a_dotted_edge_and_shows_its_frog unchanged.
    C2b surfaces an advisory naming AC-71, file, and function without blocking."""
    staged_frog = _V234_STORE_FROG_BASE.replace(
        "assert ['kept'] == ['kept']", "assert ['kept', 'safe'] == ['kept', 'safe']"
    )
    staging, approved, repo_tests = _c2b_fixture(
        tmp_path,
        superseded_section="- AC-71: dotted box edge is superseded by AC-462.",
        repo_files={"test_store_frog.py": _V234_STORE_FROG_BASE},
        staged_files={"test_store_frog.py": staged_frog},
    )
    r = _run_test_direction(staging, approved, repo_tests)
    assert r.returncode == 0, r.stderr
    assert (
        "WARNING (S6 advisory): AC-71 is superseded in ERD-DELTA.md — review "
        "existing test tests/test_store_frog.py::"
        "test_the_box_has_a_dotted_edge_and_shows_its_frog"
    ) in r.stderr
    assert "test_frog_quota_error_keeps_previous_state" not in r.stderr
    assert "AC-462" not in r.stderr
    # Advisory only: files remain untouched.
    assert (repo_tests / "test_store_frog.py").read_text() == _V234_STORE_FROG_BASE
    assert (staging / "tests" / "test_store_frog.py").read_text() == staged_frog


def test_c2b_excludes_rewritten_removed_function_and_removed_file(tmp_path):
    """Tests rewritten in staged copy, removed from staged copy, or listed in
    staging/REMOVED are excluded from superseded-AC advisories."""
    # 1. Rewritten executable body (even if # AC-71 comment remains)
    rewritten_frog = _V234_STORE_FROG_BASE.replace(
        "'dashed'", "'solid'"
    )
    staging, approved, repo_tests = _c2b_fixture(
        tmp_path / "rewritten",
        superseded_section="- AC-71: superseded by AC-462.",
        repo_files={"test_store_frog.py": _V234_STORE_FROG_BASE},
        staged_files={"test_store_frog.py": rewritten_frog},
    )
    r1 = _run_test_direction(staging, approved, repo_tests)
    assert r1.returncode == 0 and "WARNING (S6 advisory):" not in r1.stderr

    # 2. Function removed from staged copy
    removed_fn_frog = (
        "# AC-70\n"
        "def test_frog_quota_error_keeps_previous_state():\n"
        "    assert ['kept'] == ['kept']\n"
    )
    staging, approved, repo_tests = _c2b_fixture(
        tmp_path / "removed_fn",
        superseded_section="- AC-71: superseded by AC-462.",
        repo_files={"test_store_frog.py": _V234_STORE_FROG_BASE},
        staged_files={"test_store_frog.py": removed_fn_frog},
    )
    r2 = _run_test_direction(staging, approved, repo_tests)
    assert r2.returncode == 0 and "WARNING (S6 advisory):" not in r2.stderr

    # 3. Entire test file listed in staging/REMOVED
    staging, approved, repo_tests = _c2b_fixture(
        tmp_path / "removed_file",
        superseded_section="- AC-71: superseded by AC-462.",
        repo_files={"test_store_frog.py": _V234_STORE_FROG_BASE},
        removed_lines=("tests/test_store_frog.py",),
    )
    r3 = _run_test_direction(staging, approved, repo_tests)
    assert r3.returncode == 0 and "WARNING (S6 advisory):" not in r3.stderr


def test_c2b_multiple_superseded_acs_on_one_line_and_test_forms(tmp_path):
    """Multiple superseded AC IDs on one line are all discovered across
    decorated functions, docstrings, and Test* class methods."""
    multi_src = (
        "# AC-71\n"
        "@mark\n"
        "def test_decorated():\n"
        "    assert True\n\n"
        "def test_docstring():\n"
        '    """Covers AC-72."""\n'
        "    assert True\n\n"
        "# AC-73\n"
        "class TestPondBox:\n"
        "    def test_method(self):\n"
        "        assert True\n"
    )
    staging, approved, repo_tests = _c2b_fixture(
        tmp_path,
        superseded_section="- AC-71, AC-72 and AC-73 are superseded by AC-462.",
        repo_files={"test_multi.py": multi_src},
    )
    r = _run_test_direction(staging, approved, repo_tests)
    assert r.returncode == 0, r.stderr
    assert "AC-71 is superseded in ERD-DELTA.md — review existing test tests/test_multi.py::test_decorated" in r.stderr
    assert "AC-72 is superseded in ERD-DELTA.md — review existing test tests/test_multi.py::test_docstring" in r.stderr
    assert "AC-73 is superseded in ERD-DELTA.md — review existing test tests/test_multi.py::TestPondBox::test_method" in r.stderr
    assert "AC-462" not in r.stderr


def test_c2b_none_section_silent_and_blocking_exit_preserved(tmp_path):
    """'None.' in Superseded section emits nothing; blocking S6 violations
    still exit 1 even when an advisory is also emitted."""
    staging, approved, repo_tests = _c2b_fixture(
        tmp_path / "none_case",
        superseded_section="None. (AC-71 is unchanged here.)",
        repo_files={"test_store_frog.py": _V234_STORE_FROG_BASE},
    )
    r_none = _run_test_direction(staging, approved, repo_tests)
    assert r_none.returncode == 0 and "WARNING (S6 advisory):" not in r_none.stderr

    # Blocking violation (carried test cites new AC-462) + advisory (AC-71)
    carried_and_superseded = (
        _V234_STORE_FROG_BASE
        + "\ndef test_cites_new():\n    assert 'AC-462' in SPEC\n"
    )
    staging, approved, repo_tests = _c2b_fixture(
        tmp_path / "blocking_case",
        superseded_section="- AC-71 is superseded by AC-462.",
        repo_files={"test_store_frog.py": carried_and_superseded},
    )
    r_block = _run_test_direction(staging, approved, repo_tests)
    assert r_block.returncode == 1
    assert "S6 " in r_block.stderr and "AC-462" in r_block.stderr
    assert "WARNING (S6 advisory): AC-71" in r_block.stderr


@pytest.mark.parametrize("entry", [
    "- AC-71 is replaced by AC-462.",
    "- AC-462 replaces AC-71.",
    "- AC-71 is replaced by AC-462..AC-463.",
    "- AC-71 is superseded by\nAC-462 and AC-463.",
])
def test_c2b_old_ac_mentioned_in_change_is_still_superseded(tmp_path, entry):
    # Prior deltas can contain ACs absent from the standing PRD and ERD.
    files = {"test_pond.py": "# AC-71\ndef test_old(): pass\n"
             "# AC-462, AC-463\ndef test_new(): pass\n"}
    args = _c2b_fixture(tmp_path, superseded_section=entry, repo_files=files,
                        staged_files={"test_pond.py": files["test_pond.py"] + "\n"},
                        changed_section="- AC-462: see AC-71 for the old layout.",
                        prd_acs=("AC-70",))
    r = _run_test_direction(*args)
    assert r.returncode == 0, r.stderr
    assert "AC-71 " in r.stderr and "::test_old" in r.stderr
    assert "::test_new" not in r.stderr


def test_c2b_two_unbulleted_replacements(tmp_path):
    old = "# AC-71, AC-72\ndef test_old(): pass\n"
    args = _c2b_fixture(tmp_path, superseded_section=(
        "AC-71 is superseded by AC-462\nAC-72 is replaced by AC-463"),
        repo_files={"test_pond.py": old})
    r = _run_test_direction(*args)
    assert r.returncode == 0
    assert r.stderr.count("::test_old") == 2
    assert "AC-71 " in r.stderr and "AC-72 " in r.stderr


def test_c2b_comment_relabel_does_not_rewrite_the_assertion(tmp_path):
    old = "# AC-71\ndef test_edge():\n    assert border == 'dashed'\n"
    args = _c2b_fixture(tmp_path, superseded_section="AC-71 replaced by AC-462",
                        repo_files={"test_box.py": old},
                        staged_files={"test_box.py": old.replace("AC-71", "AC-462")})
    r = _run_test_direction(*args)
    assert r.returncode == 0 and "AC-71 " in r.stderr and "::test_edge" in r.stderr


@pytest.mark.parametrize("blocking", [False, True])
def test_c2b_unreadable_nested_file_cannot_change_s6_verdict(tmp_path, blocking):
    files = {"test_old.py": "# AC-462\ndef test_old(): pass\n"} if blocking else {}
    args = _c2b_fixture(tmp_path, superseded_section="AC-71 replaced by AC-462",
                        repo_files=files)
    broken = args[2] / "nested" / "test_missing.py"
    broken.parent.mkdir()
    broken.symlink_to("missing")
    r = _run_test_direction(*args)
    assert r.returncode == int(blocking)
    assert "Traceback" not in r.stderr and "WARNING" in r.stderr
    assert ("carried-forward test cites" in r.stderr) == blocking


def test_flake_ledger_rejects_nonpositive_spec_version(tmp_path):
    r = _run_flake_ledger(tmp_path, "record", "--spec-version", "0",
                          "--nodeid", "tests/test_x.py::test_y",
                          "--isolation-passes", "1")
    assert r.returncode == 2
    assert "--spec-version must be positive" in r.stderr


# --- Catch ledger (D-170): in-the-wild gate-catch record -------------------
# The ledger is the witness that tiering + cost accounting reads: a gate
# that rejects a real delta is evidence of utility. Fixture failures never
# reach it (they do not run through refreeze.sh), so teeth-proving and
# in-the-wild utility stay separate measurements.

CATCH_LEDGER = SCRIPTS / "catch-ledger.py"


def _run_catch_ledger(tmp_path, *args):
    return subprocess.run(
        [sys.executable, str(CATCH_LEDGER), *args],
        capture_output=True, text=True, cwd=tmp_path,
    )


def test_catch_ledger_records_counts_and_dedupes(tmp_path):
    ledger = tmp_path / ".catch-ledger.json"
    r = _run_catch_ledger(tmp_path, "record", "--ledger", str(ledger),
                          "--gate", "check-ac-postconditions",
                          "--spec-version", "2")
    assert r.returncode == 0, r.stderr
    # the same (gate, spec-version) twice is one catch, not two
    r = _run_catch_ledger(tmp_path, "record", "--ledger", str(ledger),
                          "--gate", "check-ac-postconditions",
                          "--spec-version", "2")
    assert r.returncode == 0, r.stderr
    counted = _run_catch_ledger(tmp_path, "count", "--ledger", str(ledger),
                                "--gate", "check-ac-postconditions")
    assert counted.stdout.strip() == "1", counted.stdout
    r = _run_catch_ledger(tmp_path, "record", "--ledger", str(ledger),
                          "--gate", "check-ac-postconditions",
                          "--spec-version", "3")
    assert r.returncode == 0, r.stderr
    counted = _run_catch_ledger(tmp_path, "count", "--ledger", str(ledger),
                                "--gate", "check-ac-postconditions")
    assert counted.stdout.strip() == "2", counted.stdout


def test_catch_ledger_report_lists_gates_with_counts(tmp_path):
    ledger = tmp_path / ".catch-ledger.json"
    for gate, version in (("check-ac-postconditions", "2"),
                          ("check-test-direction", "5")):
        r = _run_catch_ledger(tmp_path, "record", "--ledger", str(ledger),
                              "--gate", gate, "--spec-version", version)
        assert r.returncode == 0, r.stderr
    reported = _run_catch_ledger(tmp_path, "report", "--ledger", str(ledger))
    assert reported.returncode == 0, reported.stderr
    assert ("check-ac-postconditions\tcatches=1\tlatest_spec_v2"
            in reported.stdout), reported.stdout
    assert ("check-test-direction\tcatches=1\tlatest_spec_v5"
            in reported.stdout), reported.stdout


def test_catch_ledger_fails_closed_when_malformed(tmp_path):
    ledger = tmp_path / ".catch-ledger.json"
    ledger.write_text('{"schema_version": 1, "gates": {"x": "not a list"}}')
    r = _run_catch_ledger(tmp_path, "count", "--ledger", str(ledger),
                          "--gate", "x")
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "catch-ledger:" in r.stderr


def test_catch_ledger_rejects_bad_gate_name(tmp_path):
    ledger = tmp_path / ".catch-ledger.json"
    r = _run_catch_ledger(tmp_path, "record", "--ledger", str(ledger),
                          "--gate", "bad\ngate", "--spec-version", "1")
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "control character" in r.stderr


def test_refreeze_records_catch_when_gate_rejects(freezable_repo):
    """Wiring: a gate that rejects a real staged delta leaves a catch in the
    ledger before refreeze dies — the record is the witness, the die is the
    gate, and the record never masks the die."""
    incoming = freezable_repo / "scripts" / ".approved" / "incoming"
    (incoming / "ERD-DELTA.md").write_text(
        "# Current milestone\n\n"
        "## Changed acceptance criteria\n\n"
        "## AC-1\nThe system shall terminate the process.\n\n"
        "## Superseded acceptance criteria\n\n"
        "None.\n\n"
        "## Changed files\n\n"
        "- src/app.py\n\n"
        "## Test-to-file mapping\n\n"
        + _PIN_ROW("test_param")
    )
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode != 0, (r.stdout, r.stderr)
    ledger = freezable_repo / ".catch-ledger.json"
    assert ledger.is_file(), (r.stdout, r.stderr)
    data = json.loads(ledger.read_text())
    assert "check-ac-postconditions" in data["gates"], data
    assert {"spec_version": 2} in data["gates"]["check-ac-postconditions"], data


# --- Gate tiering + cost accounting (D-170): the retirement instrument -----
# Tiering combines teeth-proving (mutation status), the catch ledger, and
# per-gate cost. It is review evidence, never a build gate, and fails closed
# when an input cannot be trusted.

GATE_COST = SCRIPTS / "gate-cost.py"
GATE_TIERING = SCRIPTS / "gate-tiering.py"


def _run_tool(path, *args, cwd):
    return subprocess.run(
        [sys.executable, str(path), *args],
        capture_output=True, text=True, cwd=cwd,
    )


def _write_inventory(tmp_path, rows):
    inv = tmp_path / "gate-inventory.tsv"
    lines = ["gate\tscript\tkind\tmutation_status\tprobe_cmd"]
    for r in rows:
        lines.append("\t".join(r))
    inv.write_text("\n".join(lines) + "\n")
    return inv


def test_gate_cost_probes_and_reports_not_probed(tmp_path):
    inv = _write_inventory(tmp_path, [
        ("fast", "scripts/true.sh", "hard", "proven", "true"),
        ("slow", "scripts/nope.sh", "hard", "pending", ""),
    ])
    r = _run_tool(GATE_COST, "--inventory", str(inv), "--runs", "1", cwd=tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    lines = r.stdout.splitlines()
    assert lines[0] == "gate\tscript\tprobe_ms\truns\tprobe_ok"
    by_gate = {line.split("\t")[0]: line.split("\t") for line in lines[1:]}
    assert by_gate["fast"][4] == "ok"
    assert int(by_gate["fast"][2]) >= 0
    assert by_gate["slow"][4] == "not-probed"
    assert by_gate["slow"][2] == ""


def test_gate_cost_marks_failing_probe(tmp_path):
    inv = _write_inventory(tmp_path, [
        ("bad", "scripts/false.sh", "hard", "proven", "false"),
    ])
    r = _run_tool(GATE_COST, "--inventory", str(inv), "--runs", "1", cwd=tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    row = [line for line in r.stdout.splitlines()[1:] if line.startswith("bad\t")][0]
    assert row.split("\t")[4] == "fail"


def test_gate_tiering_assigns_t1_to_proven_hard_gate(tmp_path):
    inv = _write_inventory(tmp_path, [
        ("g1", "scripts/a.py", "hard", "proven", ""),
        ("g2", "scripts/b.py", "hard", "pending", ""),
        ("g3", "scripts/c.py", "soft", "pending", ""),
        ("t1", "scripts/d.py", "tool", "n/a", ""),
    ])
    r = _run_tool(GATE_TIERING, "--inventory", str(inv),
                  "--ledger", str(tmp_path / "absent.json"), cwd=tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    table = {line.split("|")[1].strip(): line.split("|") for line in r.stdout.splitlines()
             if line.startswith("| g") or line.startswith("| t")}
    def tier(g):
        return table[g][6].strip()
    assert tier("g1") == "T1"
    assert tier("g2") == "T2"
    assert tier("g3") == "T3"
    assert tier("t1") == "n/a"


def test_gate_tiering_catch_promotes_soft_gate_to_t1(tmp_path):
    inv = _write_inventory(tmp_path, [
        ("soft", "scripts/c.py", "soft", "pending", ""),
    ])
    ledger = tmp_path / ".catch-ledger.json"
    ledger.write_text(json.dumps(
        {"schema_version": 1,
         "gates": {"soft": [{"spec_version": 3}]}}))
    r = _run_tool(GATE_TIERING, "--inventory", str(inv),
                  "--ledger", str(ledger), cwd=tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    row = [line for line in r.stdout.splitlines() if line.startswith("| soft")][0]
    assert row.split("|")[6].strip() == "T1"
    assert row.split("|")[4].strip() == "1"


def test_gate_tiering_fails_closed_on_malformed_ledger(tmp_path):
    inv = _write_inventory(tmp_path, [
        ("g1", "scripts/a.py", "hard", "proven", ""),
    ])
    ledger = tmp_path / "bad.json"
    ledger.write_text("garbage")
    r = _run_tool(GATE_TIERING, "--inventory", str(inv),
                  "--ledger", str(ledger), cwd=tmp_path)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "cannot read ledger" in r.stderr


def test_gate_tiering_partial_treated_as_proven_teeth(tmp_path):
    # A gate that killed 1 of 2 mutants has demonstrated real teeth; the
    # survivor is an oracle gap, not proof the gate is dead. So "partial"
    # tiers the same as "proven" (T1 for a hard gate).
    inv = _write_inventory(tmp_path, [
        ("hardp", "scripts/a.py", "hard", "partial", ""),
        ("softp", "scripts/b.py", "soft", "partial", ""),
        ("hardu", "scripts/c.py", "hard", "unproven", ""),
    ])
    r = _run_tool(GATE_TIERING, "--inventory", str(inv),
                  "--ledger", str(tmp_path / "absent.json"), cwd=tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    table = {line.split("|")[1].strip(): line.split("|")[6].strip()
             for line in r.stdout.splitlines()
             if line.startswith("| hardp") or line.startswith("| softp") or line.startswith("| hardu")}
    assert table["hardp"] == "T1"   # partial hard gate: demonstrated teeth
    assert table["softp"] == "T2"   # partial soft gate: proven but soft
    assert table["hardu"] == "T2"   # unproven hard gate: dormant, not dead


def test_oracle_gap_group1_pins_mutated_values():
    """Group 1 oracle-gap fixes (2b-ext mutation sweep, 2026-08-25).

    The 2b-ext sweep surfaced 10 "unasserted output/exit" survivors — real
    mutations the suite failed to catch because the specific value was never
    asserted. Each assertion below pins the exact value a surviving mutant
    changed, so re-running the sweep now kills it: a mutant that alters any
    of these lines breaks its assertion. These are source-text teeth (the
    cheap group-1 fixes); the behavioral groups (2 and 3) are tracked
    separately in tasks/TODO.md §3b.
    Source: docs/research/2026-08-25-d161-gates-ext-mutation-report.md.
    """
    # extract-test-functions.py — leading-comment inclusion (mutant inserted `not`)
    src = (SCRIPTS / "extract-test-functions.py").read_text()
    assert 'and lines[comment_line].lstrip().startswith("#")' in src


    # mutation-pass.sh — baseline keeps PYTHONDONTWRITEBYTECODE=1 (mutant dropped it)
    src = (SCRIPTS / "mutation-pass.sh").read_text()
    assert 'PYTHONDONTWRITEBYTECODE=1 bash -c "$SUITE") > "$PASS_TMP/baseline.log"' in src

    # status.sh — LLM port probe on the documented default (mutant 1234 -> 1235)
    src = (SCRIPTS / "status.sh").read_text()
    assert 'probe "LM Studio (default)" 1234' in src

    # feature-summary.py — archive time window (mutant < -> >) + outcome parse (== -> !=)
    src = (SCRIPTS / "feature-summary.py").read_text()
    assert "d.stat().st_mtime < since_epoch" in src
    assert 'line.startswith("outcome=") and outcome == "ok"' in src

    # metrics-report.py — waste counting (mutant dropped `not`)
    src = (SCRIPTS / "metrics-report.py").read_text()
    assert 'if outcome not in ("ok", "accepted", "valid"):' in src

    # refreeze_delta.py — D-140 notice condition (mutant dropped `not`)
    src = (SCRIPTS / "refreeze_delta.py").read_text()
    assert 'if not (delta["changed_contract_ids"] or changed_tests or siblings or inventory_files):' in src


def test_engineering_constitution_projections_are_delivered():
    """D-172 stage 2: each role projection must reach its seat's real channel so
    a dangling reference cannot recur (the CONVENTIONS.md gap that started this).
    Pins the coder/EM projections in their pipeline prompts, the TPM projection
    in TPM-ROLE.md (the one source reaching chat+agent+view), and that the
    canonical source exists. Content is prose (checked here by presence), not a
    gate — the constitution is projection-only by design."""
    root = SCRIPTS.parent
    constitution = root / "docs" / "ENGINEERING-CONSTITUTION.md"
    assert constitution.is_file(), "canonical ENGINEERING-CONSTITUTION.md missing"

    coder = (root / ".opencode" / "prompts" / "coder.md").read_text()
    assert "coder projection of `docs/ENGINEERING-CONSTITUTION.md`" in coder, \
        "coder projection/cite missing from coder.md"

    emplan = (root / ".opencode" / "prompts" / "em-plan.md").read_text()
    assert "Constrained-compiler discipline (engineering-constitution EM projection)" in emplan, \
        "EM projection missing from em-plan.md"

    tpm = (root / "docs" / "TPM-ROLE.md").read_text()
    assert "engineering-constitution TPM projection" in tpm, \
        "TPM projection missing from TPM-ROLE.md"


# --- D-226: the first milestone's delta baseline is v0 ----------------------
# Before an app's first [success] there is no completion ledger entry. The
# delta baseline used to fall back to the current freeze, so the first run
# recorded v1 as its own baseline; after a mid-milestone re-freeze the active
# range was v2 only and v1's inventory, briefs and test scope fell out of
# planning ("empty active inventory conflicts with runnable tests" —
# masterlist, 2026-12-05). These tests run the REAL resolver, baseline and
# active-range blocks extracted from orchestrate.sh, then the real synthesis.

def _orchestrate_block(begin, end):
    source = (SCRIPTS / "orchestrate.sh").read_text()
    return source.split(begin, 1)[1].split(end, 1)[0]


def _run_first_milestone_range(repo, frozen_v, *, rebuild=False):
    """Resolve LAST_V, the delta baseline and the active range exactly as
    orchestrate.sh does, persisting delta_baseline_spec like the real run."""
    resolver = _orchestrate_block(
        "# BEGIN D-113 prior-spec resolution (selftest extracts this function)\n",
        "# END D-113 prior-spec resolution")
    baseline = _orchestrate_block(
        "# BEGIN D-226 delta baseline resolution (selftest extracts this function)\n",
        "# END D-226 delta baseline resolution")
    active_range = _orchestrate_block(
        "# BEGIN D-113 active-delta range (selftest extracts this block)\n",
        "# END D-113 active-delta range")
    env = {
        **os.environ,
        "STATE_DIR": str(repo / ".pipeline-state"),
        "TASK_STATE": str(repo / ".pipeline-state" / "tasks"),
        "COMPLETION_LEDGER": str(repo / ".pipeline-completions.json"),
        "COMPLETION_LEDGER_TOOL": str(COMPLETION_LEDGER),
        "APPROVED": str(repo / "scripts" / ".approved"),
        "FROZEN_V": str(frozen_v),
        "SWBP_REBUILD_FROM_SCRATCH": "1" if rebuild else "0",
    }
    script = f"""set -euo pipefail
mkdir -p "$TASK_STATE"
read_state() {{ [ -f "$STATE_DIR/$1" ] && cat "$STATE_DIR/$1" || true; }}
write_state() {{ printf '%s\\n' "$2" > "$STATE_DIR/$1"; }}
die() {{ echo "FAIL: $*" >&2; exit 1; }}
{resolver}
{baseline}
LAST_V=$(resolve_last_spec_version)
DELTA_BASELINE_V=$(resolve_delta_baseline)
write_state delta_baseline_spec "$DELTA_BASELINE_V"
{active_range}
echo "LAST_V=$LAST_V"
echo "BASELINE=$DELTA_BASELINE_V"
printf 'DELTA=%s\\n' "${{ACTIVE_DELTA_FILES[@]##*/}}"
"""
    return subprocess.run(["bash", "-c", script], cwd=repo,
                          capture_output=True, text=True, env=env)


def _first_milestone_repo(tmp_path):
    """v1 builds src/a.py + src/b.py with verbatim briefs; v2 is a test-only
    repair (one changed test, empty inventory) — the masterlist v2 shape."""
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps(SYNTH_CONTRACTS))
    (approved / "VERSION").write_text("1\n")
    (approved / "ERD-DELTA-v1.md").write_text(_synth_erd())
    (approved / "DELTA-v1.json").write_text(json.dumps({
        "changed_files": ["src/a.py", "src/b.py"],
        "inventory_files": ["src/a.py", "src/b.py"],
        "changed_tests": ["tests/test_a.py::test_one",
                          "tests/test_b.py::test_two"],
        "changed_tests_granularity": "function",
        "changed_contract_ids": ["route-items", "src.a"],
        "retired_tests": [],
    }))
    return tmp_path


def _refreeze_test_only_v2(repo):
    approved = repo / "scripts" / ".approved"
    (approved / "VERSION").write_text("2\n")
    (approved / "ERD-DELTA-v2.md").write_text(
        "# ERD-DELTA\n\nTest repair only: test_two's fixture data changed.\n")
    (approved / "DELTA-v2.json").write_text(json.dumps({
        "changed_files": [],
        "inventory_files": [],
        "changed_tests": ["tests/test_b.py::test_two"],
        "changed_tests_granularity": "function",
        "changed_contract_ids": [],
        "retired_tests": [],
    }))


def _parse_range(stdout):
    out = dict(line.split("=", 1) for line in stdout.splitlines()
               if line.startswith(("LAST_V=", "BASELINE=")))
    out["DELTA"] = [line.split("=", 1)[1] for line in stdout.splitlines()
                    if line.startswith("DELTA=")]
    return out


def test_first_milestone_refreeze_keeps_v1_scope_in_planning(tmp_path):
    """v1 run (no success yet) → halt → v2 re-freeze → the active range is
    v1..v2 and the real synthesis plans v1's inventory with v1's briefs."""
    repo = _first_milestone_repo(tmp_path)

    first = _run_first_milestone_range(repo, 1)
    assert first.returncode == 0, first.stderr
    got = _parse_range(first.stdout)
    assert got["BASELINE"] == "0"
    assert got["DELTA"] == ["DELTA-v1.json"]   # unchanged for a v1-only run
    # The v1 run did work, then halted: a live checkpoint at spec v1.
    state = repo / ".pipeline-state"
    (state / "spec_version").write_text("1\n")
    (state / "tasks" / "T1.status").write_text("done\n")

    _refreeze_test_only_v2(repo)
    second = _run_first_milestone_range(repo, 2)
    assert second.returncode == 0, second.stderr
    got = _parse_range(second.stdout)
    assert got["LAST_V"] == "1"                # spec advanced: reset is armed
    assert got["BASELINE"] == "0"
    assert got["DELTA"] == ["DELTA-v1.json", "DELTA-v2.json"]

    approved = "scripts/.approved"
    synth = run_synthesize(repo, f"{approved}/DELTA-v1.json",
                           f"{approved}/DELTA-v2.json")
    assert synth.returncode == 0, synth.stderr
    plan = json.loads(synth.stdout)
    assert plan["erd_version"] == 2
    assert [t["file"] for t in plan["tasks"]] == ["src/a.py", "src/b.py"]
    assert plan["tasks"][0]["brief"] == SYNTH_BRIEF_A
    assert plan["tasks"][1]["tests"] == ["tests/test_b.py::test_two"]

    # The pre-D-226 range (v2 only) is the masterlist failure — pin it so the
    # test above provably guards the defect, not a lucky fixture.
    old = run_synthesize(repo, f"{approved}/DELTA-v2.json")
    assert old.returncode != 0
    assert "empty active inventory conflicts with runnable tests" in old.stderr


def test_freezes_before_first_run_are_all_in_scope(tmp_path):
    """Several freezes before the very first run (no state, no ledger) all
    belong to the first milestone, not only the newest."""
    repo = _first_milestone_repo(tmp_path)
    _refreeze_test_only_v2(repo)
    r = _run_first_milestone_range(repo, 2)
    assert r.returncode == 0, r.stderr
    got = _parse_range(r.stdout)
    assert got["BASELINE"] == "0"
    assert got["DELTA"] == ["DELTA-v1.json", "DELTA-v2.json"]


def test_first_milestone_rebuild_from_scratch_starts_at_v1(tmp_path):
    """A from-scratch rebuild ignores the runtime checkpoint; with no success
    on record its range still starts at v1."""
    repo = _first_milestone_repo(tmp_path)
    _refreeze_test_only_v2(repo)
    state = repo / ".pipeline-state"
    state.mkdir()
    (state / "delta_baseline_spec").write_text("2\n")
    r = _run_first_milestone_range(repo, 2, rebuild=True)
    assert r.returncode == 0, r.stderr
    assert _parse_range(r.stdout)["DELTA"] == ["DELTA-v1.json", "DELTA-v2.json"]


def test_after_a_success_the_baseline_is_the_ledger_version(tmp_path):
    """Once a success is recorded the baseline is that spec, never v0."""
    _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")        # success at v1
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    shutil.rmtree(tmp_path / ".pipeline-state")            # success cleanup
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "DELTA-v2.json").write_text("{}\n")
    r = _run_first_milestone_range(tmp_path, 2)
    assert r.returncode == 0, r.stderr
    got = _parse_range(r.stdout)
    assert got["BASELINE"] == "1"
    assert got["DELTA"] == ["DELTA-v2.json"]


def test_v0_baseline_with_a_recorded_success_fails_closed(tmp_path):
    """A v0 baseline is valid only while no success exists; a stale v0 next
    to a recorded success would re-plan every historical freeze — halt."""
    _completion_fixture(tmp_path)
    recorded = _run_completion(tmp_path, "record")
    assert recorded.returncode == 0, (recorded.stdout, recorded.stderr)
    (tmp_path / ".pipeline-state" / "delta_baseline_spec").write_text("0\n")
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "DELTA-v2.json").write_text("{}\n")
    r = _run_first_milestone_range(tmp_path, 2)
    assert r.returncode != 0
    assert "contradicts the recorded success at v1" in r.stderr


def test_first_milestone_missing_v1_delta_fails_closed(tmp_path):
    """The v1..vN range is never guessed through: a missing delta halts."""
    repo = _first_milestone_repo(tmp_path)
    _refreeze_test_only_v2(repo)
    (repo / "scripts" / ".approved" / "DELTA-v1.json").unlink()
    r = _run_first_milestone_range(repo, 2)
    assert r.returncode != 0
    assert "missing" in r.stderr and "DELTA-v1.json" in r.stderr


# --- D-227: a plan-budget halt leaves a clean tree ---------------------------
# masterlist (2026-12-05): the halted run left the EM's rejected plan in
# tasks/plan.json, uncommitted, and the next pre-flight refused with "working
# tree not clean". The REAL helper is extracted from orchestrate.sh.

def _run_set_aside(repo):
    helper = _orchestrate_block(
        "# BEGIN D-227 rejected-plan set-aside (selftest extracts this function)\n",
        "# END D-227 rejected-plan set-aside")
    env = {**os.environ, "LOG_DIR": str(repo / ".pipeline-state" / "logs")}
    script = f"""set -euo pipefail
die() {{ echo "FAIL: $*" >&2; exit 1; }}
{helper}
set_aside_rejected_plan
"""
    return subprocess.run(["bash", "-c", script], cwd=repo,
                          capture_output=True, text=True, env=env)


def _git_repo(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True,
                       capture_output=True)
    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    (tmp_path / ".gitignore").write_text(".pipeline-state/\n")
    (tmp_path / "tasks").mkdir()
    return git


def _porcelain(repo):
    return subprocess.run(["git", "status", "--porcelain"], cwd=repo,
                          capture_output=True, text=True, check=True).stdout


def test_rejected_plan_is_kept_and_committed_plan_restored(tmp_path):
    git = _git_repo(tmp_path)
    plan = tmp_path / "tasks" / "plan.json"
    plan.write_text('{"version": 1, "tasks": ["committed"]}\n')
    git("add", "-A")
    git("commit", "-q", "-m", "[plan] validated")
    plan.write_text('{"version": 2, "tasks": []}\n')       # EM's rejected emit

    r = _run_set_aside(tmp_path)
    assert r.returncode == 0, r.stderr
    assert _porcelain(tmp_path) == ""
    assert plan.read_text() == '{"version": 1, "tasks": ["committed"]}\n'
    kept = list((tmp_path / ".pipeline-state" / "logs").glob("plan-rejected-*.json"))
    assert len(kept) == 1
    assert kept[0].read_text() == '{"version": 2, "tasks": []}\n'


def test_rejected_first_plan_is_removed_when_none_was_committed(tmp_path):
    git = _git_repo(tmp_path)
    (tmp_path / "tasks" / "CURRENT.md").write_text("notes\n")
    git("add", "-A")
    git("commit", "-q", "-m", "seed")
    (tmp_path / "tasks" / "plan.json").write_text('{"tasks": []}\n')

    r = _run_set_aside(tmp_path)
    assert r.returncode == 0, r.stderr
    assert _porcelain(tmp_path) == ""
    assert not (tmp_path / "tasks" / "plan.json").exists()
    assert list((tmp_path / ".pipeline-state" / "logs").glob("plan-rejected-*.json"))


def test_clean_plan_is_left_alone(tmp_path):
    git = _git_repo(tmp_path)
    plan = tmp_path / "tasks" / "plan.json"
    plan.write_text('{"version": 1}\n')
    git("add", "-A")
    git("commit", "-q", "-m", "[plan] validated")

    r = _run_set_aside(tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert not (tmp_path / ".pipeline-state").exists()


def test_plan_budget_halt_sets_the_plan_aside_before_either_exit():
    """Both plan-budget exits leave a clean tree. The SPEC-DEFECT branch
    halts inside finalize_batch, so the set-aside must run BEFORE the D-79
    audit — wiring it next to the actor-path die skipped it (2026-12-06)."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    call = source.index("      set_aside_rejected_plan\n")
    audit = source.index('--spec-preflight /dev/null "$APPROVED/contracts.json"')
    finalize = source.index("        finalize_batch\n", audit)
    halt = source.index('die "plan invalid after $revs EM revisions')
    assert call < audit < finalize < halt


def test_rejected_subtree_is_kept_and_removed(tmp_path):
    """A subtree re-plan halt leaves tasks/plan-subtree.json (never
    committed); the set-aside keeps it in the log and removes it."""
    git = _git_repo(tmp_path)
    plan = tmp_path / "tasks" / "plan.json"
    plan.write_text('{"version": 1}\n')
    git("add", "-A")
    git("commit", "-q", "-m", "[plan] validated")
    (tmp_path / "tasks" / "plan-subtree.json").write_text('{"tasks": ["bad"]}\n')

    r = _run_set_aside(tmp_path)
    assert r.returncode == 0, r.stderr
    assert _porcelain(tmp_path) == ""
    assert not (tmp_path / "tasks" / "plan-subtree.json").exists()
    kept = list((tmp_path / ".pipeline-state" / "logs")
                .glob("plan-subtree-rejected-*.json"))
    assert len(kept) == 1
    assert kept[0].read_text() == '{"tasks": ["bad"]}\n'
    assert plan.read_text() == '{"version": 1}\n'


def test_spec_defect_bundle_does_not_need_the_plan():
    """The set-aside may remove an uncommitted first plan before the
    SPEC-DEFECT bundle is written; the bundle must not read it then."""
    source = (SCRIPTS / "orchestrate.sh").read_text()
    block = source[source.index("package_escalation() {"):]
    block = block[:block.index("\n}\n")]
    guard = block.index('if tid not in ("DRIFT", "SPEC-DEFECT"):')
    load = block.index('plan = json.load(open("tasks/plan.json"))')
    assert guard < load


# --- stale dependent failures (2026-12-06, everything v27) ------------------
# T12 was handed a .lastfail recorded before T11's fix and replied SPEC
# PROBLEM. A passing task now clears its unfinished dependents' failure
# state; resets clear .lastfail too. The REAL helper is extracted.

def test_a_passing_task_clears_its_dependents_stale_failures(tmp_path):
    helper = _orchestrate_block(
        "# BEGIN stale-dependent-failure clear (selftest extracts this function)\n",
        "# END stale-dependent-failure clear")
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps({"tasks": [
        {"id": "T1", "depends_on": []},
        {"id": "T2", "depends_on": ["T1"]},
        {"id": "T3", "depends_on": ["T2"]},
        {"id": "T4", "depends_on": []},
        {"id": "T5", "depends_on": ["T2"]},
    ]}))
    state = tmp_path / "state"
    state.mkdir()
    for tid in ("T2", "T3", "T4", "T5"):
        for ext in ("lastfail", "lastsig", "lasthash", "strikes"):
            (state / f"{tid}.{ext}").write_text("x\n")
    (state / "T5.status").write_text("done\n")
    script = f"""set -euo pipefail
TASK_STATE=state
tstat() {{ [ -f "$TASK_STATE/$1.status" ] && cat "$TASK_STATE/$1.status" || echo pending; }}
{helper}
clear_dependent_failures T1
"""
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    left = {p.name for p in state.iterdir()}
    for tid in ("T2", "T3"):              # transitive, unfinished: cleared
        assert not {f"{tid}.lastfail", f"{tid}.lastsig", f"{tid}.lasthash"} & left
        assert f"{tid}.strikes" in left    # the retry budget is not reset
    assert "T4.lastfail" in left           # not a dependent
    assert "T5.lastfail" in left           # done: nothing to hand a coder
    assert "T2: cleared a failure recorded before T1 changed" in r.stdout


def test_pass_and_resets_drop_stale_failures():
    source = (SCRIPTS / "orchestrate.sh").read_text()
    i = source.index('echo "task $id: PASS"')
    assert 'clear_dependent_failures "$id"' in source[i:source.index("continue", i)]
    resets = [line for line in source.splitlines()
              if 'rm -f "$TASK_STATE/$id."{accepted,strikes,revisions,fp' in line]
    assert len(resets) == 2 and all("lastfail" in line for line in resets)


# --- advisory: editable JS with no pinned test (2026-12-06) -----------------

def _test_gaps(tmp_path, contracts, erd="", history=None, tests=None):
    """Run the advisory; `history` is an earlier freeze's mapping rows."""
    (tmp_path / "c.json").write_text(json.dumps(contracts))
    (tmp_path / "e.md").write_text(erd)
    args = [str(tmp_path / "c.json"), str(tmp_path / "e.md")]
    if history is not None:
        approved = tmp_path / "approved"
        approved.mkdir()
        (approved / "ERD-DELTA-v1.md").write_text("## Test-to-file mapping\n\n" + history)
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests/test_old.py").write_text(tests or "")
        args += [str(approved), str(tmp_path)]
    return subprocess.run([sys.executable, str(SCRIPTS / "refreeze_delta.py"), "test-gaps", *args],
                          capture_output=True, text=True)


def test_gap_advisory_names_files_no_test_was_ever_pinned_to(tmp_path):
    """everything v24/v26: app.js was gated by a grep smoke check alone.
    The freeze warns, and never fails, for a code file nothing watches (D-293:
    Python too)."""
    r = _test_gaps(tmp_path, {
        "changed_files": ["src/static/app.js", "src/static/sw.js", "src/static/hold.js",
                          "src/main.py", "src/__init__.py", "src/static/ui.css"],
        "no_edit_files": ["src/static/hold.js"],
        "test_mapping": {"tests/test_sw.py::test_a": "src/static/sw.js"},
    })
    assert r.returncode == 0, r.stderr
    assert "no test has ever been pinned to 2 file(s)" in r.stdout
    assert "src/main.py, src/static/app.js" in r.stdout
    for quiet in ("sw.js", "hold.js", "__init__", "ui.css"):
        assert quiet not in r.stdout


def test_gap_advisory_counts_erd_delta_and_integration_pins(tmp_path):
    r = _test_gaps(
        tmp_path, {"changed_files": ["src/static/app.js", "src/join.py"],
                   "integration_tests": {"src/join.py": {"both": ["tests/test_j.py::test_both"]}}},
        "## Test-to-file mapping\n\n"
        "* `tests/test_ui.py::test_load` -> `src/static/app.js`\n")
    assert r.returncode == 0 and r.stdout == "", (r.stdout, r.stderr)


def test_gap_advisory_knows_the_owners_of_earlier_freezes(tmp_path):
    """Vortex v63 to v66 said "unchanged from v62". Only a living test counts."""
    rows = ("* `tests/test_old.py::test_kept` -> `src/kept.py`\n"
            "* `tests/test_old.py::test_page` -> `src/page.js`\n"
            "* `tests/test_old.py::test_retired` -> `src/orphan.py`\n")
    r = _test_gaps(tmp_path, {"changed_files": ["src/kept.py", "src/orphan.py", "src/page.js"]},
                   history=rows, tests="def test_kept():\n    pass\n\ndef test_page():\n    pass\n")
    first, second = r.stdout.splitlines()
    assert "ever been pinned to 1 file(s) this freeze builds: src/orphan.py." in first
    assert "pins no test to src/page.js." in second and "kept" not in r.stdout


def test_gap_advisory_reports_one_file_holding_most_tests(tmp_path):
    """everything v142: 53 of 58 tests on sync-sheet.js, none on sync-pairing.js."""
    mapping = {f"tests/test_s.py::test_{i}[chromium]": "src/sheet.js" for i in range(8)}
    built = {"changed_files": ["src/sheet.js", "src/pairing.js"], "test_mapping": mapping}
    assert "src/sheet.js owns 8 of 8 pinned tests" in _test_gaps(tmp_path, built).stdout
    # Not when every file has a test of its own, or when the tests are spread out.
    owned = {**mapping, "tests/test_p.py::test_p": "src/pairing.js"}
    assert _test_gaps(tmp_path, {**built, "test_mapping": owned}).stdout == ""
    spread = {**mapping, **{f"tests/test_t.py::test_{i}": f"src/other{i}.js" for i in range(8)}}
    assert "pinned tests while" not in _test_gaps(tmp_path, {**built, "test_mapping": spread}).stdout
    few = dict(list(mapping.items())[:6])
    assert "pinned tests while" not in _test_gaps(tmp_path, {**built, "test_mapping": few}).stdout


def test_gap_advisory_survives_an_unreadable_history(tmp_path):
    r = _test_gaps(tmp_path, {"changed_files": ["src/a.py"]},
                   history="* `tests/test_old.py::test_a` -> `src/a.py`\n", tests="def broken(:\n")
    assert r.returncode == 0 and "src/a.py" in r.stdout and "not read" in r.stderr


def test_refreeze_runs_the_gap_advisory_without_blocking_and_repeats_it_last():
    source = (SCRIPTS / "refreeze.sh").read_text()
    i = source.index("refreeze_delta.py\" test-gaps")
    assert '|| echo "WARNING: could not finish the test-gap advisory"' in source[i:source.index("\n\n", i)]
    assert source.index("Before building:") > source.index("  Frozen as v$NEW")


# --- D-233: re-plan prompts name the required milestone tests ---------------

def test_required_milestone_ids_lists_the_runnable_scope(tmp_path):
    body = (SCRIPTS / "orchestrate.sh").read_text()
    start = body.index("required_milestone_ids() {")
    helper = body[start:body.index("\n}\n", start) + 2]
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps({"files": ["src/a.py"]}))
    (approved / "test-nodeids").write_text(
        "tests/test_a.py::test_one[x]\ntests/test_a.py::test_one[y]\n"
        "tests/test_b.py::test_other\n")
    (approved / "DELTA-v2.json").write_text(json.dumps({
        "changed_tests": ["tests/test_a.py::test_one"],
        "changed_tests_granularity": "function"}))

    def run(active):
        script = (f"set -euo pipefail\nPLANE_DIR={SCRIPTS.parent}\n{active}\n{helper}\n"
                  "required_milestone_ids\n")
        env = {k: v for k, v in os.environ.items() if k != "SWBP_ACTIVE_DELTA_FILES"}
        return subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env,
                              capture_output=True, text=True)

    r = run("ACTIVE_DELTA_FILES=(scripts/.approved/DELTA-v2.json)")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "tests/test_a.py::test_one[x], tests/test_a.py::test_one[y]"
    r = run("ACTIVE_DELTA_FILES=()")
    assert r.stdout.strip() == "(none)"


@pytest.mark.parametrize("owner", ["src/app.py", "src/api/chat.py"])
def test_refreeze_passing_test_only_exempts_its_smoke_owner(freezable_repo, owner):
    incoming = freezable_repo / "scripts/.approved/incoming"
    (incoming / "ERD-DELTA.md").write_text(
        VALID_ERD_DELTA.replace("-> `src/app.py`", f"-> `{owner}`"))
    r = _stage_contracts_smoke(freezable_repo, "grep -q 'def preexisting' src/app.py")
    assert "ALREADY PASS" in r.stdout, (r.stdout, r.stderr)
    if owner == "src/app.py":
        assert r.returncode == 0, (r.stdout, r.stderr)
    else:
        assert r.returncode != 0 and "gates nothing" in r.stderr, (r.stdout, r.stderr)


@pytest.mark.parametrize("mode", ["changed", "unstamped"])
def test_record_requires_output_accepted_at_task_pass(tmp_path, mode):
    _completion_fixture(tmp_path)
    if mode == "changed":
        (tmp_path / "src/a.py").write_text("A = 99\n")
    else:
        (tmp_path / ".pipeline-state/tasks/T1.sha256").unlink(missing_ok=True)
    r = _run_completion(tmp_path, "record")
    assert r.returncode != 0 and "T1" in r.stderr, (r.stdout, r.stderr)
    assert not (tmp_path / ".pipeline-completions.json").exists()


REPORT_PASSED = r'''
# What pytest leaves behind: a report naming each test that ran (D-325).
report_passed() {
  mkdir -p .cache
  python3 -c '
import json, sys
tests = [{"nodeid": i, "outcome": "passed", **{k: {"outcome": "passed"} for k in ("setup", "call", "teardown")}} for i in sys.argv[1:]]
json.dump({"exitcode": 0, "tests": tests, "summary": {"total": len(tests), "passed": len(tests)}}, open(".cache/test-report.json", "w"))' "$@"
}
'''


@pytest.mark.parametrize("mode", ["valid", "smoke", "during", "missing_stamp", "refreeze", "ceiling"])
def test_done_file_rechecked_without_coding(repo, mode):
    """Drive the actual DAG loop through acceptance. Fail if a coder, commit
    or prefetch is requested. Only a smoke check detects the bad repair."""
    plan = good_plan()
    plan["tasks"] = plan["tasks"][:1]
    spec = repo / "scripts/.approved"
    (spec / "test-nodeids").write_text(NODEIDS[0] + "\n")
    (spec / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"], "entry_points": ["src.a"],
        "smoke_checks": {"src/a.py": "test -s src/a.py"}}))
    (repo / "src").mkdir()
    (repo / "src/a.py").write_text("A = 2\n")
    r = run_validate(repo, plan, "--task", "T1", "--field", "fingerprint")
    assert r.returncode == 0, r.stderr
    state = repo / ".pipeline-state/tasks"
    state.mkdir(parents=True)
    (state / "T1.fp").write_text(r.stdout)
    (state / "T1.status").write_text("done\n")
    if mode != "missing_stamp":
        (state / "T1.sha256").write_text(hashlib.sha256(b"A = 1\n").hexdigest())
    if mode == "ceiling":
        (state / "T1.status").write_text("pending")
        receipt = dict(version=7, brief="a"*64, diagnosis="b"*64, strategy="c"*64, evidence="d"*64)
        (state.parent / "repair-budget.json").write_text(json.dumps({"src/a.py": [receipt]*6}))
    if mode == "refreeze":
        (state / "T1.recheck").write_text(r.stdout)
        (state / "T1.status").write_text("pending")
        (state / "T1.sha256").write_text(hashlib.sha256(b"A = 2\n").hexdigest())
    _init_git(repo)
    source = (SCRIPTS / "orchestrate.sh").read_text()
    shared = source[source.index("# BEGIN D-280 shared"):source.index("# END D-280 shared")]
    loop = shared + source[source.index("while :; do\n  TOPO="):source.index('  echo "task $id: FAIL')]
    script = r'''
set -eu
STATE_DIR=.pipeline-state APPROVED=scripts/.approved
FROZEN_V=8
TASK_STATE="$STATE_DIR/tasks"
COMPLETION_LEDGER_TOOL="$PLANE_DIR/scripts/completion-ledger.py"
tstat() { cat "$TASK_STATE/$1.status"; }
set_tstat() { echo "$2" > "$TASK_STATE/$1.status"; }
task_no_edit() { echo 0; }
counter() { echo 0; }
die() { echo "$*" >&2; exit 5; }
check_budget() { :; }
mark() { :; }
clear_dependent_failures() { :; }
module_gate() { echo module; }
''' + REPORT_PASSED + r'''
run_tests() {
  echo mapped
  TESTS_RC=0
  report_passed "$@"
  if [ "$MODE" = during ]; then echo 'A = 3' > src/a.py; fi
}
smoke_gate() {
  echo "smoke $1"
  if [ "$MODE" = smoke ]; then pass=0; evidence="weak repair"; fi
}
''' + loop + '''
  echo "failed: $evidence"; exit 4
done
'''
    r = subprocess.run(["bash", "-c", script], cwd=repo, capture_output=True,
                       text=True, timeout=10,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent), "MODE": mode})
    assert r.stdout.count("smoke test -s src/a.py") == 1, (r.stdout, r.stderr)
    assert "mapped" in r.stdout and "module" in r.stdout
    if mode in ("valid", "missing_stamp", "refreeze", "ceiling"):
        assert r.returncode == 0, r.stderr
        assert _run_completion(repo, "record").returncode == 0
    elif mode == "smoke":
        assert r.returncode == 4 and "weak repair" in r.stdout
    else:
        assert r.returncode == 5 and "changed" in r.stderr


# --- D-264: passing files stay locked when a repair re-plans ----------------

def _lock_fixture(repo, t1_bytes="A = 1\n"):
    plan = good_plan()
    (repo / "tasks" / "plan.json").write_text(json.dumps(plan))
    state = repo / ".pipeline-state" / "tasks"
    state.mkdir(parents=True)
    (repo / ".pipeline-state" / "plan-validated.json").write_text(json.dumps(plan))
    (repo / "src").mkdir()
    for task, accepted in zip(plan["tasks"], ("A = 1\n", "B = 1\n")):
        (repo / task["file"]).write_text(accepted)
        (state / f"{task['id']}.status").write_text("done\n")
        # The re-plan reworded both entries: no stamp matches the new plan.
        (state / f"{task['id']}.fp").write_text("entry-before-the-replan\n")
        (state / f"{task['id']}.sha256").write_text(
            hashlib.sha256(accepted.encode()).hexdigest())
    (repo / "src/a.py").write_text(t1_bytes)
    approved = repo / "scripts" / ".approved"
    (approved / "DELTA-v2.json").write_text(json.dumps({
        "changed_files": ["src/b.py"], "changed_tests": [],
        "changed_contract_ids": []}))
    helper = "\n".join(_extract_shell_function(ORCHESTRATE, name)
                       for name in ("unrevised_tasks", "lock_candidates"))
    env = {k: v for k, v in os.environ.items() if k != "SWBP_ACTIVE_DELTA_FILES"}
    return subprocess.run(
        ["bash", "-c", f"set -eu\nPLANE_DIR={SCRIPTS.parent}\n"
         "APPROVED=scripts/.approved STATE_DIR=.pipeline-state\n"
         "TASK_STATE=.pipeline-state/tasks LAST_V=1 FROZEN_V=2\n"
         f"COMPLETION_LEDGER_TOOL={COMPLETION_LEDGER}\n"
         + helper + "\nlock_candidates\n"],
        cwd=repo, env=env, capture_output=True, text=True)


def test_lock_candidates_keep_accepted_files_the_new_freeze_does_not_name(repo):
    """T1 passed earlier and v2 does not name it; T2's file is in v2."""
    r = _lock_fixture(repo)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["T1"]


def test_lock_candidates_skip_files_changed_since_acceptance(repo):
    r = _lock_fixture(repo, t1_bytes="A = 2\n")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == []


BRIEF_V1 = "## Coder briefs (verbatim)\n\n### T1 — src/a.py\nSet A to 1.\n"


def _revision_run(repo, new_text, *, status="done", marker=None, function="lock_candidates"):
    """v1 built both files; v2 names only src/b.py in its declared scope."""
    plan = good_plan()
    for task in plan["tasks"]:
        task["contracts"] = []
    approved = repo / "scripts" / ".approved"
    state = repo / ".pipeline-state" / "tasks"
    state.mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "tasks" / "plan.json").write_text(json.dumps(plan))
    (repo / ".pipeline-state" / "plan-validated.json").write_text(json.dumps(plan))
    for task in plan["tasks"]:
        (repo / task["file"]).write_text("accepted\n")
        (state / f"{task['id']}.status").write_text(status + "\n")
        (state / f"{task['id']}.fp").write_text(hashlib.sha256(
            json.dumps(task, sort_keys=True).encode()).hexdigest())
        (state / f"{task['id']}.sha256").write_text(
            hashlib.sha256(b"accepted\n").hexdigest())
        if marker:
            (state / f"{task['id']}.recheck").write_text(marker + "\n")
    deltas = []
    for v, files, text in ((1, ["src/a.py", "src/b.py"], BRIEF_V1), (2, ["src/b.py"], new_text)):
        delta = approved / f"DELTA-v{v}.json"
        delta.write_text(json.dumps({"changed_files": files, "changed_tests": [],
                                     "changed_contract_ids": [], "inventory_files": files}))
        (approved / f"ERD-DELTA-v{v}.md").write_text(text)
        deltas.append(delta.relative_to(repo).as_posix())
    (approved / "ERD-DELTA.md").write_text(new_text)
    helpers = "\n".join(_extract_shell_function(ORCHESTRATE, name)
                        for name in ("unrevised_tasks", "revised_instruction_files",
                                     "lock_candidates", "recheck_candidates",
                                     "warn_undelivered_instructions"))
    return subprocess.run(
        ["bash", "-c", f"set -eu\nPLANE_DIR={SCRIPTS.parent}\n"
         "APPROVED=scripts/.approved STATE_DIR=.pipeline-state\n"
         "TASK_STATE=.pipeline-state/tasks LAST_V=1 FROZEN_V=2\n"
         f"COMPLETION_LEDGER_TOOL={COMPLETION_LEDGER}\n" + helpers + f"\n{function}\n"],
        cwd=repo, env={**os.environ, "SWBP_ACTIVE_DELTA_FILES": "\n".join(deltas)},
        capture_output=True, text=True)


@pytest.mark.parametrize("text", [
    "## Coder briefs (verbatim)\n\n### T1 — src/a.py\nSet A to 2 (corrected).\n",
    "## Coder briefs (verbatim)\n\n### T1 — src/a.py (replaces)\nSet A to 2.\n",
    "Repair strategy for `src/a.py`: A must be 2\n",
    "Repair diagnosis for `src/a.py`: A is 1 | read by b | print A\n",
])
@pytest.mark.parametrize("function", ["lock_candidates", "recheck_candidates"])
def test_revised_instructions_reach_the_coder_even_when_undeclared(repo, text, function):
    """D-266: a passing file whose brief or repair note was corrected is not
    accepted on a recheck; its old bytes pass the very tests that missed it."""
    r = _revision_run(repo, text, function=function)
    assert r.returncode == 0, r.stderr
    assert "T1" not in r.stdout.split()


@pytest.mark.parametrize("text", ["", BRIEF_V1, BRIEF_V1.replace("src/a.py", "src/a.py (replaces)")])
def test_restated_instructions_keep_the_accepted_file(repo, text):
    r = _revision_run(repo, text)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["T1"]


@pytest.mark.parametrize("marker,expected", [("lock", ["T1"]), (None, [])])
def test_file_awaiting_its_recheck_stays_locked_through_another_freeze(repo, marker, expected):
    """The run halted before rechecking T1; the repair freeze must not turn
    an accepted file into coder work. A task that failed has no marker."""
    r = _revision_run(repo, "", status="pending", marker=marker)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == expected


@pytest.mark.parametrize("no_edit,warned", [([], True), (["src/zz.py"], False)])
def test_instructions_that_cannot_be_delivered_are_named(repo, no_edit, warned):
    """Scope is never widened: the file stays no-edit, but not silently."""
    (repo / "zz.py").write_text("old\n")
    contracts = repo / "scripts/.approved/contracts.json"
    contracts.write_text(json.dumps({**json.loads(contracts.read_text()), "no_edit_files": no_edit}))
    r = _revision_run(repo, "Repair strategy for `src/zz.py`: new idea\n",
                      function="mkdir -p src; mv zz.py src/; AFFECTED_IDS=' T1 T2 ' "
                               "warn_undelivered_instructions")
    assert r.returncode == 0, r.stderr
    assert ("src/zz.py will NOT reach the coder" in r.stdout) == warned
    assert "src/a.py" not in r.stdout


# --- D-267: a rebuild after cancellation rechecks accepted files ------------

def _rebuild_run(repo, *, where="archive", spec=2, status="done", frozen_text="", declared=("src/b.py",),
                 current="accepted\n", success=None, frozen=3):
    """Specs 1..3 are one unfinished milestone unless `success` says otherwise.
    Drives the live restore/reset block of orchestrate.sh, not a copy."""
    plan = good_plan()
    for task in plan["tasks"]:
        task["contracts"] = []
    approved = repo / "scripts" / ".approved"
    (repo / "src").mkdir()
    (repo / "tasks" / "plan.json").write_text(json.dumps(plan))
    subprocess.run(["git", "init", "-q", "."], cwd=repo, check=True)
    sha = hashlib.sha256(b"accepted\n").hexdigest()
    for task in plan["tasks"]:
        (repo / task["file"]).write_text(current)
    if where != "none":
        old = (repo / ".git/swbp-cancelled-x/.pipeline-state" if where == "archive"
               else repo / ".pipeline-state")
        (old / "tasks").mkdir(parents=True)
        (old / "spec_version").write_text(f"{spec}\n")
        (old / "plan-validated.json").write_text(json.dumps(plan))
        for task in plan["tasks"]:
            (old / "tasks" / f"{task['id']}.status").write_text(status + "\n")
            (old / "tasks" / f"{task['id']}.sha256").write_text(sha + "\n")
    if success:
        (repo / ".pipeline-completions.json").write_text(json.dumps({
            "schema_version": 1, "specs": {str(success): {"tasks": {
                t["id"]: {"file": t["file"], "file_sha256": sha, "fingerprint": "f"}
                for t in plan["tasks"]}}}}))
    deltas = []
    for v in range(1, frozen + 1):
        delta = approved / f"DELTA-v{v}.json"
        both = ["src/a.py", "src/b.py"]
        delta.write_text(json.dumps({"changed_files": list(declared) if v == frozen else both,
                                     "changed_tests": [], "changed_contract_ids": [],
                                     "inventory_files": both}))
        (approved / f"ERD-DELTA-v{v}.md").write_text(
            frozen_text if v == frozen else BRIEF_V1 if v == 1 else "")
        if v > (success or 0):
            deltas.append(delta.relative_to(repo).as_posix())
    source = ORCHESTRATE.read_text()
    helpers = source[source.index("# BEGIN D-113 affected helpers"):source.index("# END D-113 affected helpers")]
    start = source.index('REBUILD_KEEP=""\nif [ "${SWBP_REBUILD_FROM_SCRATCH:-0}" = "1" ]; then')
    block = source[start:source.index('write_state spec_version "$FROZEN_V"', start)]
    # DELTA_BASELINE_V/LAST_V as resolve_* compute them for a rebuild.
    last = success or frozen
    script = f"""set -euo pipefail
PLANE_DIR={SCRIPTS.parent} APPROVED=scripts/.approved STATE_DIR=.pipeline-state
TASK_STATE=.pipeline-state/tasks BRIEF_DIR=.pipeline-state/briefs
COMPLETION_LEDGER=.pipeline-completions.json COMPLETION_LEDGER_TOOL={COMPLETION_LEDGER}
FROZEN_V={frozen} LAST_V={last} DELTA_BASELINE_V={success or 0} SPEC_ADVANCED={int(last != frozen)}
ACTIVE_DELTA_FILES=({' '.join(deltas)})
mkdir -p "$TASK_STATE" "$BRIEF_DIR"
tstat() {{ [ -f "$TASK_STATE/$1.status" ] && cat "$TASK_STATE/$1.status" || echo pending; }}
set_tstat() {{ printf '%s\\n' "$2" > "$TASK_STATE/$1.status"; }}
die() {{ echo "DIE: $*" >&2; exit 5; }}
{helpers}
compute_active_delta_scope
{block}
for id in T1 T2; do echo "RESULT $id $(tstat $id) $(cat "$TASK_STATE/$id.recheck" 2>/dev/null || echo coder) $(cat "$TASK_STATE/$id.sha256" 2>/dev/null || echo -)"; done
"""
    r = subprocess.run(["bash", "-c", script], cwd=repo, capture_output=True, text=True,
                       env={**os.environ, "SWBP_REBUILD_FROM_SCRATCH": "1",
                            "SWBP_ACTIVE_DELTA_FILES": "\n".join(deltas)})
    assert r.returncode == 0, (r.stdout, r.stderr)
    rows = [line.split() for line in r.stdout.splitlines() if line.startswith("RESULT")]
    assert {row[2] for row in rows} == {"pending"}, r.stdout   # every file is checked again
    return {row[1]: row[3] for row in rows}, r.stdout


@pytest.mark.parametrize("where", ["archive", "live"])
def test_rebuild_after_cancel_rechecks_accepted_files(repo, where):
    """Everything v92: cancel, then the rebuild the guard demands, sent every
    file accepted since v63 back to the coder and regressed four of them."""
    result, out = _rebuild_run(repo, where=where)
    assert result == {"T1": "lock", "T2": "coder"}, out   # v3 names src/b.py


def test_rebuild_rechecks_files_unchanged_since_the_last_success(repo):
    result, out = _rebuild_run(repo, where="none", success=2)
    assert result == {"T1": "lock", "T2": "coder"}, out


@pytest.mark.parametrize("case", [
    {"current": "changed since\n"},                      # not the accepted bytes
    {"status": "escalated"},                             # never accepted
    {"frozen_text": BRIEF_V1.replace("A to 1", "A to 2")},  # corrected brief
    {"declared": ("src/a.py", "src/b.py")},              # named by the new freeze
    {"where": "none"},                                   # no evidence at all
    {"spec": 9},                                         # evidence from another line
])
def test_rebuild_still_recodes_without_current_acceptance(repo, case):
    result, out = _rebuild_run(repo, **case)
    assert result == {"T1": "coder", "T2": "coder"}, out


def test_rebuild_of_a_finished_spec_stays_a_full_rebuild(repo):
    result, out = _rebuild_run(repo, where="none", success=3)
    assert set(result.values()) == {"coder"}, out


def test_reusable_any_entry_ignores_only_the_plan_entry(tmp_path):
    _completion_fixture(tmp_path)
    state = tmp_path / ".pipeline-state/tasks"
    (state / "T1.fp").write_text("reworded")
    (tmp_path / "src/b.py").write_text("changed")
    run = lambda *extra: subprocess.run(  # noqa: E731
        [sys.executable, str(COMPLETION_LEDGER), "reusable", *extra],
        cwd=tmp_path, capture_output=True, text=True)
    assert run().stdout.split() == []
    assert run("--any-entry").stdout.split() == ["T1"]


@pytest.mark.parametrize("marker", ["lock", "stale-entry"])
def test_locked_task_rechecks_without_coding_after_a_replan(repo, marker):
    """A lock rechecks despite a changed plan entry; an ordinary recheck
    marker with a stale entry still goes to the coder (D-249 unchanged)."""
    plan = good_plan()
    plan["tasks"] = plan["tasks"][:1]
    spec = repo / "scripts/.approved"
    (spec / "test-nodeids").write_text(NODEIDS[0] + "\n")
    (spec / "contracts.json").write_text(json.dumps({
        "files": ["src/a.py"], "entry_points": ["src.a"],
        "smoke_checks": {"src/a.py": "test -s src/a.py"}}))
    (repo / "src").mkdir()
    (repo / "src/a.py").write_text("A = 2\n")
    r = run_validate(repo, plan, "--validated")
    assert r.returncode == 0, r.stderr
    state = repo / ".pipeline-state/tasks"
    state.mkdir(parents=True)
    (state / "T1.status").write_text("pending\n")
    (state / "T1.recheck").write_text(marker + "\n")
    (state / "T1.sha256").write_text(hashlib.sha256(b"A = 2\n").hexdigest())
    _init_git(repo)
    source = ORCHESTRATE.read_text()
    shared = source[source.index("# BEGIN D-280 shared"):source.index("# END D-280 shared")]
    loop = shared + source[source.index("while :; do\n  TOPO="):source.index('  echo "task $id: FAIL')]
    script = r'''
set -eu
STATE_DIR=.pipeline-state APPROVED=scripts/.approved FROZEN_V=2
TASK_STATE="$STATE_DIR/tasks"
COMPLETION_LEDGER_TOOL="$PLANE_DIR/scripts/completion-ledger.py"
tstat() { cat "$TASK_STATE/$1.status"; }
set_tstat() { echo "$2" > "$TASK_STATE/$1.status"; }
task_no_edit() { echo 0; }
task_attempt_brief() { echo brief; }
counter() { echo 0; }
set_counter() { :; }
die() { echo "$*" >&2; exit 5; }
check_budget() { :; }
mark() { :; }
clear_dependent_failures() { :; }
module_gate() { :; }
run_coder() { echo CODER; exit 6; }
MAX_TASK_STRIKES=3
prefetch_launch() { exit 6; }
''' + REPORT_PASSED + r'''
run_tests() { echo mapped; TESTS_RC=0; report_passed "$@"; }
smoke_gate() { :; }
''' + loop + '''
  echo "failed: $evidence"; exit 4
done
'''
    r = subprocess.run(["bash", "-c", script], cwd=repo, capture_output=True,
                       text=True, timeout=10,
                       env={**os.environ, "PLANE_DIR": str(SCRIPTS.parent)})
    if marker == "lock":
        assert r.returncode == 0, (r.stdout, r.stderr)
        assert "Rechecking T1" in r.stdout and "CODER" not in r.stdout
        assert (state / "T1.status").read_text().strip() == "done"
    else:
        # The coding path starts (attempt 1); the harness stubs stop there.
        assert "--- Task T1 -> src/a.py (attempt 1" in r.stdout, (r.stdout, r.stderr)
        assert "Rechecking" not in r.stdout


def test_reset_marks_lock_candidates_after_the_d249_recheck_copy():
    body = _extract_shell_function(ORCHESTRATE, "reset_active_delta_tasks")
    assert body.index('cp "$TASK_STATE/$id.fp"') < body.index("printf 'lock\\n'")
    source = ORCHESTRATE.read_text()
    block = source[source.index('if [ "$SPEC_ADVANCED" = "1" ]; then\n  RECHECK_TASKS=""'):]
    block = block[:block.index("\nfi\n")]
    assert "RECHECK_TASKS=$(recheck_candidates)" in block
    assert "warn_undelivered_instructions ||" in block
    assert block.index("LOCK_TASKS=$(lock_candidates)") < block.index("reset_active_delta_tasks")
    assert block.rstrip().endswith('LOCK_TASKS=""')


def test_reuse_only_matching_accepted_task(tmp_path):
    _completion_fixture(tmp_path)
    assert _run_completion(tmp_path, "reusable").stdout.split() == ["T1", "T2"]
    (tmp_path/"src/a.py").write_text("changed")
    (tmp_path/".pipeline-state/tasks/T2.fp").write_text("stale")
    assert _run_completion(tmp_path, "reusable").stdout == ""


def test_rejected_output_requires_provenance_and_clean_tree(tmp_path):
    _completion_fixture(tmp_path)
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()
    git("init", "-q")
    git("config", "user.name", "test")
    git("config", "user.email", "test@example.invalid")
    git("add", "src", "tasks")
    git("commit", "--no-gpg-sign", "-qm", "initial")
    state = tmp_path/".pipeline-state/tasks"
    (state/"T2.lintbase").write_text(git("rev-parse", "HEAD"))
    path = tmp_path/"src/b.py"
    path.write_text("bad")
    git("commit", "--no-gpg-sign", "-qam", "[task T2] attempt 1", "-m",
        "Swbp-Role: coder\nSwbp-Task: T2")
    (state/"T2.lasthash").write_text(hashlib.sha256(b"bad").hexdigest())
    def restore():
        return subprocess.run([sys.executable, str(COMPLETION_LEDGER), "restore-rejected",
                               "--output", "T2"], cwd=tmp_path, capture_output=True)
    assert restore().returncode
    (state/"T2.status").write_text("escalated")
    path.write_text("human")
    assert restore().returncode and path.read_text()=="human"
    path.write_text("bad")
    stamp = state/"T2.sha256"
    digest = stamp.read_text()
    stamp.write_text("different accepted revision")
    assert restore().returncode and path.read_text() == "bad"
    stamp.write_text(digest)
    assert restore().returncode == 0
    assert path.read_text()=="B = 2\n"


@pytest.mark.parametrize("gate,message,expected", [
    ("test-verdict", "AssertionError: 422", "escalated"),
    ("test-verdict", "timeout", "review"),
    ("lint-changed", "F821", "escalated"),
    ("mypy", "invalid type", "escalated"),
])
def test_repeated_diagnosis_route(gate, message, expected):
    source = (SCRIPTS / "orchestrate.sh").read_text()
    start = source.index("  # Repeated deterministic failures")
    section = source[start:source.index('  case "$DIAG_VERDICT" in', start)]
    code = """
set -eu
id=T1 DIAG_FILE=diagnosis.json DIAG_VERDICT=transient_or_environmental
fail_sig=x previous_sig=x previous_evidence="$evidence"
package_escalation() { test "$1" = repeated-failure; }
set_tstat() { echo "$2"; }
for i in 1; do
""" + section + """
echo review
done
"""
    r = subprocess.run(["bash", "-c", code], env={**os.environ, "task_catch":gate,
                       "evidence":message}, text=True, capture_output=True, check=True)
    assert r.stdout.strip() == expected


def test_repair_new_predecessor_keeps_locked_tasks_and_runnable_tests(tmp_path):
    contracts = dict(SUB_CONTRACTS, no_edit_files=["src/a.py", "src/b.py"],
                     changed_files=["src/c.py"], test_mapping={SUB_NODEIDS[3]: "src/c.py"})
    work = plan_workdir(tmp_path, contracts, [json.dumps(SUB_GOOD_REPLY)])
    approved = work / "scripts/.approved"
    nodes = [SUB_NODEIDS[i] for i in (0, 1, 3)]
    (approved / "test-nodeids").write_text("\n".join(nodes))
    (approved / "DELTA-v2.json").write_text(json.dumps(dict(
        SUB_DELTA, changed_tests=nodes[-1:], changed_files=["src/c.py"],
        changed_tests_granularity="function", inventory_files=contracts["files"])))
    (approved / "ERD-DELTA-v2.md").write_text(
        "## Coder briefs (verbatim)\n### T1 — src/c.py\nbuild c\n"
        "### T2 — src/a.py\ncheck a\n### T3 — src/b.py\ncheck b\n"
        "## Dependencies\n`src/a.py` depends on `src/c.py`\n"
        "`src/b.py` depends on `src/a.py`\n")
    (work / "tasks").mkdir()
    (work / "tasks/plan.json").write_text(json.dumps(SUB_PRIOR))
    result = run_drive_plan(work)
    assert result.returncode == 0 and "CALLS=0" in result.stdout, (result.stdout, result.stderr)
    tasks = json.loads((work / "tasks/plan.json").read_text())["tasks"]
    assert {t["id"]: (t["file"], t["depends_on"], t["tests"]) for t in tasks} == {
        "T1": ("src/a.py", ["T3"], nodes[:1]), "T2": ("src/b.py", ["T1"], nodes[1:2]),
        "T3": ("src/c.py", [], nodes[2:])}


def test_refreeze_updates_builder_lock_in_freeze_commit(freezable_repo, monkeypatch):
    repo = freezable_repo
    pin = repo / ".swbp"
    pin.write_text("repo=example/builder\nref=" + "a"*40 + "\n")
    subprocess.run(["git", "add", ".swbp"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "legacy"], cwd=repo, check=True)
    monkeypatch.setenv("SWBP_MIGRATE_PIN", "1")
    monkeypatch.setenv("SWBP_PLANE_SHA", "b"*40)
    r = _run_refreeze_install(repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert subprocess.check_output(["git", "show", "HEAD:.swbp"], cwd=repo, text=True) == (
        "repo=example/builder\nref=" + "b"*40 + "\ntrack=main\n")
    assert "Swbp-Plane: " + "b"*40 in subprocess.check_output(
        ["git", "log", "-1", "--format=%B"], cwd=repo, text=True)


def test_launcher_publishes_new_hooks_only_after_freeze(freezable_repo, monkeypatch):
    app = freezable_repo
    builder = app / "fixture-builder"
    shutil.copytree(app / "scripts", builder / "scripts")
    for name in ("swbp", "milestone_plane.py"):
        shutil.copy2(SCRIPTS / name, builder / "scripts")
    hooks = builder / ".githooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    _init_git(builder)
    monkeypatch.setenv("XDG_CACHE_HOME", str(app / "cache"))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")

    def git(repo, *args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    git(builder, "branch", "-M", "main")
    old = git(builder, "rev-parse", "HEAD")
    git(builder, "commit", "--allow-empty", "-qm", "merged")
    new = git(builder, "rev-parse", "HEAD")
    pin = app / ".swbp"
    pin.write_text(f"ref={old}\n")
    git(app, "add", ".swbp")
    git(app, "commit", "-qm", "legacy")
    git(app, "config", "core.hooksPath", "/dev/null")
    command = [str(builder / "scripts/swbp"), "refreeze", "--app", str(app), "--"]
    for args in (["--diff", "scripts/.approved/incoming"], ["missing-directory"]):
        r = subprocess.run(command + args, capture_output=True, text=True)
        assert (r.returncode == 0) == (args[0] == "--diff"), (r.stdout, r.stderr)
        assert git(app, "config", "core.hooksPath") == "/dev/null"
        assert pin.read_text() == f"ref={old}\n"
    r = subprocess.run(command + ["scripts/.approved/incoming"], capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert pin.read_text() == f"ref={new}\ntrack=main\n"
    assert new in (app / ".git/swbp-hooks/pre-commit").read_text()
