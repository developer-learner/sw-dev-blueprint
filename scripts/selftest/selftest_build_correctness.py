"""D-273..D-277: the plan that is built is the plan the TPM froze.

Each test drives the real commands on a small copy of the app shape that
failed (a page, two sync modules and the service worker that precaches them).
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from selftest_gates import (  # noqa: F401  (freezable_repo is a fixture)
    SCRIPTS, VALIDATE_PLAN, _run_refreeze_diff, freezable_repo)

DRIVE_PLAN = SCRIPTS / "selftest" / "drive-plan.sh"
PAGE, STORE, CLIENT, SW = (f"src/static/{n}" for n in (
    "app.js", "sync-keystore.js", "sync-client.js", "sw.js"))
FILES = [PAGE, STORE, CLIENT, SW]
TESTS = {f: f"tests/test_{n}.py::test_{n}" for f, n in zip(FILES, ("app", "store", "client", "sw"))}
BRIEFS = {PAGE: "Build the page.", STORE: "Store the keys.",
          CLIENT: "Send the changes.", SW: "Precache every module."}
# As in M2.2, nothing says the service worker needs the key store.
DAG = {STORE: [PAGE], CLIENT: [PAGE], SW: [CLIENT]}


def erd(briefs=BRIEFS, dag=DAG, pins=TESTS, labels=()):
    ids = {f: f"T{i}" for i, f in enumerate(FILES, 1)}
    out = ["# ERD delta", "", "## Test-to-file mapping", ""]
    out += [f"* `{node}` -> `{file}`" for file, node in pins.items()]
    out += ["", "## Coder briefs (verbatim)", ""]
    for file, body in briefs.items():
        label = "replaces" if file in labels else "edit"
        out += [f"### {ids.get(file, 'T9')} — {file} ({label})", "", body, ""]
    out += ["## DAG", ""]
    out += [f"`{f}` depends on " + ", ".join(f"`{d}`" for d in deps) for f, deps in dag.items()]
    return "\n".join(out) + "\n"


@pytest.fixture
def app(tmp_path):
    """The app at spec v2, an open milestone, owners stated only in the ERD delta."""
    approved = tmp_path / "scripts/.approved"
    approved.mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / ".pipeline-state").mkdir()
    (tmp_path / "tasks").mkdir()
    for node in TESTS.values():
        file, name = node.split("::")
        (tmp_path / file).write_text(
            f"from playwright.sync_api import Page\n\n\ndef {name}(page: Page):\n    pass\n")
    (approved / "test-nodeids").write_text("\n".join(sorted(TESTS.values())) + "\n")
    contracts(tmp_path)
    freeze(tmp_path, 2, erd(), FILES)
    return tmp_path


def contracts(repo, **extra):
    base = {"files": FILES, "entry_points": [], "routes": [], "schemas": [], "errors": []}
    (repo / "scripts/.approved/contracts.json").write_text(json.dumps({**base, **extra}))


def freeze(repo, version, text, changed=(), tests=None):
    approved = repo / "scripts/.approved"
    (approved / "VERSION").write_text(f"{version}\n")
    (approved / "ERD-DELTA.md").write_text(text)
    (approved / f"ERD-DELTA-v{version}.md").write_text(text)
    (approved / f"DELTA-v{version}.json").write_text(json.dumps({
        "changed_files": list(changed), "changed_contract_ids": [], "retired_tests": [],
        "changed_tests": [TESTS[f] for f in changed] if tests is None else tests,
        "changed_tests_granularity": "function", "inventory_files": FILES}))


def deltas(*versions):
    return [f"scripts/.approved/DELTA-v{v}.json" for v in versions]


def vp(repo, *args, versions=(2,), ok=True):
    env = {"PATH": "/usr/bin:/bin", "SWBP_ACTIVE_DELTA_FILES": "\n".join(deltas(*versions))}
    r = subprocess.run([sys.executable, str(VALIDATE_PLAN), *args], cwd=repo,
                       capture_output=True, text=True, env=env)
    assert not ok or r.returncode == 0, r.stdout + r.stderr
    return r


def plan_of(repo):
    return {t["file"]: t for t in json.loads((repo / "tasks/plan.json").read_text())["tasks"]}


def synthesize(repo, versions=(2,), repair=False):
    extra = ["--repair", ".pipeline-state/prior.json", ".pipeline-state/scope.json"] if repair else []
    r = vp(repo, "--synthesize-plan", *extra, *deltas(*versions), versions=versions)
    (repo / "tasks/plan.json").write_text(r.stdout)
    vp(repo, "--repair-closures", "tasks/plan.json", versions=versions)
    return plan_of(repo)


def validated(repo, versions=(2,)):
    return {t["file"]: t for t in
            json.loads(vp(repo, "--validated", versions=versions).stdout)["tasks"]}


def set_plan(repo, version=2, path="tasks/plan.json", **changes):
    """An EM-written plan: {file: {field: value}} over the frozen decomposition."""
    tasks = [{"id": f"T{i}", "file": f, "brief": BRIEFS[f], "contracts": [],
              "depends_on": sorted(f"T{FILES.index(d) + 1}" for d in DAG.get(f, [])),
              "tests": [TESTS[f]], **changes.get(Path(f).stem.replace("-", "_"), {})}
             for i, f in enumerate(FILES, 1)]
    (repo / path).write_text(json.dumps({"version": 1, "erd_version": version, "tasks": tasks}))
    if path == "tasks/plan.json":           # the pass ensure_plan runs before the gate
        vp(repo, "--repair-closures", path, versions=(version,))


def scope(repo, *versions):
    r = vp(repo, "--subtree-scope", ".pipeline-state/prior.json", *deltas(*versions),
           versions=versions)
    (repo / ".pipeline-state/scope.json").write_text(r.stdout)
    return json.loads(r.stdout)


# --- Item 31: order ---------------------------------------------------------

def test_a_pinned_browser_test_does_not_move_its_file_last(app):
    """Everything M2.2 and v93: closure repair made sync-keystore.js wait for
    sync-client.js and sw.js, the service worker that precaches it."""
    plan = synthesize(app)
    assert plan[STORE]["depends_on"] == ["T1"]
    order = vp(app, "--topo").stdout.split()
    assert order.index("T2") < order.index("T4") and order[-1] == "T4"


def test_the_added_order_never_reverses_the_stated_one(app):
    """The plan needs one end (D-64). The task that already ran last gets it,
    whichever file the tests sit on and however the ids are numbered."""
    contracts(app, files=[SW, PAGE, STORE, CLIENT])
    freeze(app, 2, erd().replace("### T4", "### T0"), FILES)
    plan = synthesize(app)
    order = vp(app, "--topo").stdout.split()
    assert plan[SW]["id"] == "T0" and order == ["T1", "T2", "T3", "T0"]


def test_a_file_named_in_a_brief_is_built_first(app):
    """The gate rejects this plan; the missing edge is the one it asks for."""
    freeze(app, 2, erd({**BRIEFS, CLIENT: f"Read the keys through `{STORE}`."}), FILES)
    assert synthesize(app)[CLIENT]["depends_on"] == ["T1", "T2"]
    assert "plan ok" in vp(app).stdout


def test_an_unpinned_browser_test_still_waits_for_every_file(app):
    """D-64 is unchanged where no owner was ever stated."""
    freeze(app, 2, erd(pins={f: TESTS[f] for f in (PAGE, CLIENT, SW)}), FILES)
    set_plan(app)
    assert TESTS[STORE] in validated(app)[SW]["tests"]


# --- Items 7 and 30: ownership ----------------------------------------------

def test_owners_stated_in_the_delta_hold_against_the_model(app):
    """Everything private sync proof: every new test landed on the cache task."""
    contracts(app, smoke_checks={f: "true" for f in FILES})
    set_plan(app, app={"tests": []}, sync_keystore={"tests": []}, sync_client={"tests": []},
             sw={"tests": sorted(TESTS.values())})
    assert {f: t["tests"] for f, t in validated(app).items()} == {
        f: [TESTS[f]] for f in FILES}


def test_an_owner_from_an_earlier_freeze_of_the_milestone_holds(app):
    contracts(app, smoke_checks={f: "true" for f in FILES})
    freeze(app, 3, erd(pins={}), FILES)
    set_plan(app, 3, sync_keystore={"tests": []}, sw={"tests": [TESTS[SW], TESTS[STORE]]})
    assert validated(app, (2, 3))[STORE]["tests"] == [TESTS[STORE]]


def test_an_owner_from_a_finished_milestone_is_shown_not_applied(app):
    """contracts.test_mapping holds the current files only: 8 of Everything's
    356 tests had an owner there, while the frozen deltas name all of them.
    A changed file may have changed what the old test covers, so D-64's final
    task still accepts it until the TPM states the owner again."""
    contracts(app, smoke_checks={f: "true" for f in FILES})
    freeze(app, 3, erd(pins={}), FILES)
    set_plan(app, 3)
    assert TESTS[STORE] in validated(app, (3,))[SW]["tests"]
    assert f"`{TESTS[STORE]}` -> `{STORE}`" in vp(app, "--test-owners", versions=(3,)).stdout


def test_a_task_keeps_its_only_acceptance_signal(app):
    """sw.js has no test of its own and no smoke check: moving the borrowed one
    would leave a task the next validation rejects."""
    freeze(app, 2, erd(pins={f: TESTS[f] for f in (PAGE, STORE, CLIENT)}), FILES)
    ids = app / "scripts/.approved/test-nodeids"
    ids.write_text("\n".join(TESTS[f] for f in (PAGE, STORE, CLIENT)) + "\n")
    contracts(app, smoke_checks={STORE: "true"})
    set_plan(app, sync_keystore={"tests": []}, sw={"tests": [TESTS[STORE]]})
    assert "plan ok" in vp(app).stdout
    assert "plan ok" in vp(app).stdout


def test_the_newest_stated_owner_wins(app):
    freeze(app, 3, erd(pins={**TESTS, CLIENT: TESTS[STORE]}), FILES)
    assert f"`{TESTS[STORE]}` -> `{CLIENT}`" in vp(app, "--test-owners").stdout
    contracts(app, test_mapping={TESTS[STORE]: PAGE})
    assert f"`{TESTS[STORE]}` -> `{PAGE}`" in vp(app, "--test-owners").stdout


def test_an_old_owner_outside_the_plan_is_not_an_error(app):
    contracts(app, smoke_checks={f: "true" for f in FILES})
    freeze(app, 2, erd(pins={**TESTS, "src/static/gone.js": TESTS[STORE]}), FILES)
    set_plan(app)
    assert "plan ok" in vp(app).stdout


def test_a_contract_pin_beats_a_delta_row_and_a_split_row_owns_nothing(app):
    contracts(app, smoke_checks={f: "true" for f in FILES}, test_mapping={TESTS[STORE]: PAGE})
    case = TESTS[CLIENT]
    ids = app / "scripts/.approved/test-nodeids"
    ids.write_text(ids.read_text().replace(case, f"{case}[a]\n{case}[b]"))
    rows = erd(pins={PAGE: TESTS[PAGE], STORE: TESTS[STORE], CLIENT: f"{case}[a]", SW: f"{case}[b]"})
    freeze(app, 2, rows, FILES)
    set_plan(app, sync_client={"tests": [f"{case}[a]"]}, sw={"tests": [TESTS[SW], f"{case}[b]"]})
    plan = validated(app)
    assert plan[PAGE]["tests"] == sorted([TESTS[PAGE], TESTS[STORE]])
    # Two owners for one test function: D-64's final task decides, not a guess.
    assert {f"{case}[a]", f"{case}[b]"} <= set(plan[SW]["tests"])


def test_the_pin_gate_offers_the_last_owner_and_still_rejects(freezable_repo):  # noqa: F811
    approved = freezable_repo / "scripts/.approved"
    old = freezable_repo / "tests/test_old.py"
    old.write_text("def test_old():\n    assert True\n")
    (approved / "ERD-DELTA-v1.md").write_text(
        "## Test-to-file mapping\n\n* `tests/test_old.py::test_old` -> `src/app.py`\n")
    (approved / "incoming/tests/test_old.py").write_text("def test_old():\n    assert 1 == 1\n")
    subprocess.run(["git", "add", "-A"], cwd=freezable_repo, check=True)
    subprocess.run(["git", "commit", "-qm", "old test"], cwd=freezable_repo, check=True)
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0 and "owning-file pin gate rejected" in r.stderr
    assert "`tests/test_old.py::test_old` -> `src/app.py`" in r.stderr


# --- Item 3: approved wording -----------------------------------------------

def repair(repo, **changes):
    """v3 corrects sync-client.js after a run whose committed plan was `changes`."""
    set_plan(repo, path=".pipeline-state/prior.json", **changes)
    freeze(repo, 3, erd({CLIENT: "Retry a failed send."}, dag={}, pins={}, labels=(CLIENT,)),
           [CLIENT])
    scope(repo, 3)                          # the freezes since the prior plan
    return synthesize(repo, (2, 3), repair=True)


def test_repair_restores_approved_wording_on_carried_tasks(app):
    """Everything v93: one reworded carried task sent the repair to the EM,
    which then reworded the corrected instruction too."""
    plan = repair(app, app={"brief": "Construct a page of some sort."})
    assert plan[PAGE]["brief"] == BRIEFS[PAGE]
    assert plan[CLIENT]["brief"] == "Retry a failed send."
    assert [plan[f]["id"] for f in FILES] == ["T1", "T2", "T3", "T4"]


def test_repair_accepts_order_an_earlier_repair_added(app):
    """Everything M2.2 v47: the closure edges on T2 were the whole conflict."""
    plan = repair(app, sync_keystore={"depends_on": ["T1", "T3"]})
    assert plan[STORE]["depends_on"] == ["T1"]


def test_repair_keeps_a_carried_task_unchanged_when_it_already_matches(app):
    plan = repair(app)
    assert plan[STORE] == {"id": "T2", "file": STORE, "depends_on": ["T1"], "contracts": [],
                           "brief": BRIEFS[STORE], "tests": [TESTS[STORE]]}


def test_repair_drops_no_carried_test(app):
    extra = "tests/test_store.py::test_extra"
    ids = app / "scripts/.approved/test-nodeids"
    ids.write_text(ids.read_text() + extra + "\n")
    plan = repair(app, sync_keystore={"brief": "Reworded.", "tests": [TESTS[STORE], extra]})
    assert plan[STORE]["tests"] == sorted([TESTS[STORE], extra])


def test_the_model_cannot_reword_an_approved_brief(app):
    """When planning does need the EM, frozen briefs still arrive word for word."""
    contracts(app, smoke_checks={f: "true" for f in FILES})
    freeze(app, 2, erd({f: b for f, b in BRIEFS.items() if f != PAGE}), FILES)
    set_plan(app, path="reply.json", app={"brief": "Page brief by the EM."},
             sync_keystore={"brief": "Reworded."}, sw={"brief": "Reworded too."})
    (app / "replies").mkdir()
    (app / "replies/1").write_text((app / "reply.json").read_text())
    r = subprocess.run(["bash", str(DRIVE_PLAN), str(app)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert {f: t["brief"] for f, t in plan_of(app).items()} == {
        **BRIEFS, PAGE: "Page brief by the EM."}


# --- Item 2: stacked instructions -------------------------------------------

def test_brief_repair_leaves_stale_and_committed_plans_alone(app):
    contracts(app, smoke_checks={f: "true" for f in FILES})
    set_plan(app, 1, sw={"brief": "Reworded."})
    before = (app / "tasks/plan.json").read_text()
    vp(app, "--repair-briefs", "tasks/plan.json")
    assert (app / "tasks/plan.json").read_text() == before
    # drive-plan.sh commits this plan first, as an accepted one is.
    set_plan(app, sw={"brief": "Reworded."})
    (app / "replies").mkdir()
    (app / "replies/1").write_text("never called")
    r = subprocess.run(["bash", str(DRIVE_PLAN), str(app)], capture_output=True, text=True)
    assert r.returncode == 0 and "CALLS=0" in r.stdout, r.stdout + r.stderr
    assert plan_of(app)[SW]["brief"] == "Reworded."


def check(app, text, staged=None, tests="tests"):
    (app / "erd.md").write_text(text)
    frozen = json.loads((app / "scripts/.approved/contracts.json").read_text())
    (app / "contracts.json").write_text(json.dumps({**frozen, **(staged or {})}))
    return vp(app, "--check-instructions", "erd.md", "contracts.json", tests, ok=False)


BEHAVIOR = {"erd_version": 3, "changed_files": [CLIENT]}


def test_stacked_briefs_are_named_before_the_freeze(app):
    r = check(app, erd({CLIENT: "Retry a failed send."}, dag={}, pins={}), BEHAVIOR)
    assert r.returncode == 0
    assert "WARNING" in r.stderr and "added to the brief from v2" in r.stderr
    assert CLIENT in r.stderr and "(replaces)" in r.stderr


def test_a_stack_too_long_to_build_is_rejected_before_the_freeze(app):
    """Everything v93: 3252 and 3546 characters after stacking, found by a halt."""
    freeze(app, 2, erd({**BRIEFS, CLIENT: "Send. " * 300}), FILES)
    long = {CLIENT: "Retry. " * 200}
    r = check(app, erd(long, dag={}, pins={}), BEHAVIOR)
    assert r.returncode == 1 and "v2" in r.stderr and "2500" in r.stderr, r.stderr
    assert check(app, erd(long, dag={}, pins={}, labels=(CLIENT,)), BEHAVIOR).returncode == 0
    # A freeze that only restates briefs already replaces them (D-230), even
    # while the frozen contracts still name the last freeze's changed files.
    contracts(app, changed_files=[CLIENT])
    assert check(app, erd(long, dag={}, pins={})).returncode == 0
    # Changing only a test makes it a behavior freeze again.
    shutil.copytree(app / "tests", app / "staged")
    (app / "staged/test_client.py").write_text("def test_client():\n    assert False\n")
    r = check(app, erd(long, dag={}, pins={}), tests="staged")
    assert r.returncode == 1 and "together (max 2500)" in r.stderr


def test_a_one_file_repair_keeps_earlier_unbuilt_instructions(app):
    """The one-file shortcut used the newest brief alone, so an addition erased
    the brief it was added to. Synthesis and the EM already stacked them."""
    set_plan(app, path=".pipeline-state/prior.json")
    contracts(app, no_edit_files=[SW])
    freeze(app, 3, erd({CLIENT: "Retry a failed send."}, dag={}, pins={}), [CLIENT])
    assert scope(app, 3)["trivial_construct"] is True
    r = vp(app, "--construct-one-file", ".pipeline-state/prior.json",
           ".pipeline-state/scope.json", *deltas(2, 3), versions=(2, 3))
    assert json.loads(r.stdout)["tasks"][0]["brief"] == \
        BRIEFS[CLIENT] + "\n\nRetry a failed send."


# --- Item 16: locked dependents ---------------------------------------------

def test_a_locked_dependent_does_not_widen_a_one_file_repair(app):
    """Everything v94: sw.js was locked, yet it was re-planned with the fix."""
    set_plan(app, path=".pipeline-state/prior.json")
    freeze(app, 3, erd({CLIENT: "Retry."}, dag={}, pins={}, labels=(CLIENT,)), [CLIENT])
    assert [t["file"] for t in scope(app, 3)["reemit"]] == [CLIENT, SW]
    contracts(app, no_edit_files=[SW])
    found = scope(app, 3)
    assert [t["file"] for t in found["reemit"]] == [CLIENT]
    assert found["trivial_construct"] is True
    assert TESTS[SW] not in found["map_nodeids"]
    # It is still reset and rechecked against the new dependency.
    set_plan(app, 3)
    assert vp(app, "--affected", *deltas(3), versions=(3,)).stdout.split() == ["T3", "T4"]


@pytest.mark.parametrize("path", ["synthesis", "one file"])
def test_a_task_carried_into_a_new_milestone_drops_finished_claims(app, path):
    """The plan being carried is the previous milestone's. A locked file kept
    its claim on the route that milestone added, and the gate refused the plan."""
    routes = [{"id": f"route-{n}", "method": "GET", "path": f"/{n}", "file": f}
              for n, f in (("sw", SW), ("client", CLIENT))]
    contracts(app, routes=routes, no_edit_files=[SW], smoke_checks={f: "true" for f in FILES})
    set_plan(app, path=".pipeline-state/prior.json", sw={"contracts": ["route-client", "route-sw"]},
             sync_client={"contracts": ["route-client"]})
    freeze(app, 3, erd(), [CLIENT])
    scope(app, 3)
    if path == "synthesis":
        plan = synthesize(app, (3,), repair=True)
    else:
        r = vp(app, "--construct-one-file", ".pipeline-state/prior.json",
               ".pipeline-state/scope.json", *deltas(3), versions=(3,))
        (app / "subtree.json").write_text(r.stdout)
        vp(app, "--merge-subtree", ".pipeline-state/prior.json", "subtree.json",
           ".pipeline-state/scope.json", versions=(3,))
        vp(app, "--repair-closures", "tasks/plan.json", versions=(3,))
        plan = plan_of(app)
    assert plan[CLIENT]["contracts"] == []
    assert plan[SW]["contracts"] == ["route-client"]     # another file's route: still used
    assert "plan ok" in vp(app, versions=(3,)).stdout


def test_a_locked_file_the_freeze_retests_is_still_planned(app):
    set_plan(app, path=".pipeline-state/prior.json")
    contracts(app, no_edit_files=[SW])
    freeze(app, 3, erd({CLIENT: "Retry."}, dag={}, pins={}), [CLIENT],
           tests=[TESTS[CLIENT], TESTS[SW]])
    assert [t["file"] for t in scope(app, 3)["reemit"]] == [CLIENT, SW]


def test_a_one_file_repair_follows_a_new_dependency(app):
    set_plan(app, path=".pipeline-state/prior.json")
    contracts(app, no_edit_files=[SW])
    freeze(app, 3, erd({CLIENT: "Read the stored keys."}, dag={CLIENT: [STORE]}, pins={}),
           [CLIENT])
    scope(app, 3)
    r = vp(app, "--construct-one-file", ".pipeline-state/prior.json",
           ".pipeline-state/scope.json", *deltas(2, 3), versions=(2, 3))
    assert json.loads(r.stdout)["tasks"][0]["depends_on"] == ["T1", "T2"]


# --- D-288: files an earlier freeze of the milestone left unfinished ---------

RULES = {"smoke_checks": {PAGE: "grep -q old src/static/app.js", STORE: "grep -q keys src/static/sync-keystore.js"},
         "no_edit_files": [SW], "prototype_refs": {STORE: "keys.html"},
         "modules": {STORE: {"exports": ["readKeys"]}}}


def correction(app):
    """v2 leaves four files unfinished; v3 corrects PAGE only."""
    delta = app / deltas(2)[0]
    delta.write_text(json.dumps({**json.loads(delta.read_text()), "file_rules": RULES}))
    contracts(app, files=[PAGE], smoke_checks={PAGE: "grep -q new src/static/app.js"})
    freeze(app, 3, erd({PAGE: "Correct it."}, dag={}, pins={}), [PAGE], tests=[TESTS[PAGE]])
    delta = app / deltas(3)[0]
    delta.write_text(json.dumps({**json.loads(delta.read_text()), "inventory_files": [PAGE], "file_rules": {}}))


def test_unfinished_files_keep_the_rules_they_were_frozen_with(app):
    correction(app)
    active = json.loads(vp(app, "--active-contracts", versions=(2, 3)).stdout)
    assert active["smoke_checks"] == {PAGE: "grep -q new src/static/app.js", STORE: RULES["smoke_checks"][STORE]}
    assert (active["no_edit_files"], active["prototype_refs"], active["modules"]) == (
        [SW], RULES["prototype_refs"], RULES["modules"])
    # Once v2 is finished, only the newest contracts count.
    assert json.loads(vp(app, "--active-contracts", versions=(3,)).stdout)["smoke_checks"] == {
        PAGE: "grep -q new src/static/app.js"}


def test_the_task_and_the_lock_follow_the_active_rules(app):
    correction(app)
    set_plan(app, 3)
    show = lambda task: vp(app, "--task", task, "--field", "smoke_check", versions=(2, 3)).stdout.strip()
    assert (show("T1"), show("T2")) == ("grep -q new src/static/app.js", RULES["smoke_checks"][STORE])
    # The lock on sw.js was frozen with v2 and still keeps it out of the rework.
    set_plan(app, path=".pipeline-state/prior.json")
    freeze(app, 3, erd({CLIENT: "Retry."}, dag={}, pins={}, labels=(CLIENT,)), [CLIENT])
    delta = app / deltas(3)[0]
    delta.write_text(json.dumps({**json.loads(delta.read_text()), "changed_tests": [],
                                 "inventory_files": [CLIENT]}))
    contracts(app, files=[CLIENT])
    old = json.loads((app / deltas(2)[0]).read_text())
    (app / deltas(2)[0]).write_text(json.dumps({**old, "changed_files": [], "changed_tests": []}))
    assert SW not in [t["file"] for t in scope(app, 2, 3)["reemit"]]


@pytest.mark.parametrize("checked", [True, False])
def test_an_accepted_plan_is_accepted_again(app, checked):
    """The gate moves browser tests to the final task. The plan it calls ok is
    the moved one; a plan the move leaves without a check is refused at once."""
    freeze(app, 2, erd(pins={}), FILES)
    contracts(app, smoke_checks={f: "true" for f in FILES[:3]} if checked else {})
    set_plan(app)
    plan = app / "tasks/plan.json"
    before = plan.read_text()
    first = vp(app, ok=False)
    if checked:
        assert first.returncode == 0 and "node-ids moved" in first.stderr
        assert plan_of(app)[SW]["tests"] == sorted(TESTS.values()) and plan_of(app)[PAGE]["tests"] == []
        settled = plan.read_text()
        assert vp(app).stdout == "plan ok\n" and plan.read_text() == settled
    else:
        assert first.returncode == 1 and "plan ok" not in first.stdout
        assert "no mapped tests and no smoke_check" in first.stderr and "after the gate placed" in first.stderr
        assert plan.read_text() == before


def test_the_freeze_names_unfinished_files_without_a_check(app):
    correction(app)
    (app / ".pipeline-completions.json").write_text('{"specs": {"1": {}}}')
    warned = vp(app, "--preview-collected-pins", "3", versions=(2, 3)).stderr
    assert f"{CLIENT} is unfinished from an earlier freeze and has no check" not in warned     # pinned in v2
    freeze(app, 2, erd(pins={PAGE: TESTS[PAGE]}), FILES)
    old = json.loads((app / deltas(2)[0]).read_text())
    (app / deltas(2)[0]).write_text(json.dumps({**old, "file_rules": RULES}))
    warned = vp(app, "--preview-collected-pins", "3", versions=(2, 3)).stderr
    assert f"{CLIENT} is unfinished from an earlier freeze and has no check" in warned
    assert STORE + " is unf" not in warned and PAGE + " is unf" not in warned
