"""C7: the task loop's scheduling pass validates the plan once.

Each pass used to run `validate-plan.py --topo`, then one `--task ID --field
fingerprint` per done task and one `--field depends_on` per candidate, every
call re-running the whole plan gate on the same inputs. `--schedule` answers
the pass from one validation. These tests hold the two properties that make
that safe:

  1. `--schedule` prints exactly what the per-task queries print, and fails
     exactly as `--topo` fails (same exit, same message, no rows).
  2. The real pass, extracted from orchestrate.sh at run time, makes one
     validate-plan call and still resets a task whose plan entry changed,
     blocks the dependents of an escalated task, and dies on a broken plan.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
VALIDATE_PLAN = SCRIPTS / "validate-plan.py"
ORCHESTRATE = SCRIPTS / "orchestrate.sh"
VIEW_CALL = "--schedule --details .pipeline-state/schedule-view"

CONTRACTS = {
    "files": ["src/a.py", "src/b.py", "src/c.py"],
    "entry_points": ["src.a", "src.b", "src.c"],
}
NODEIDS = ["tests/test_a.py::test_a", "tests/test_b.py::test_b", "tests/test_c.py::test_c"]


def plan(**changes):
    tasks = [
        {"id": "T1", "file": "src/a.py", "depends_on": [], "brief": "implement a",
         "contracts": ["src.a"], "tests": [NODEIDS[0]]},
        {"id": "T2", "file": "src/b.py", "depends_on": ["T1"], "brief": "implement b",
         "contracts": ["src.b"], "tests": [NODEIDS[1]]},
        {"id": "T3", "file": "src/c.py", "depends_on": ["T1", "T2"], "brief": "implement c",
         "contracts": ["src.c"], "tests": [NODEIDS[2]]},
    ]
    for tid, fields in changes.items():
        next(t for t in tasks if t["id"] == tid).update(fields)
    return {"version": 1, "erd_version": 1, "tasks": tasks}


@pytest.fixture
def app(tmp_path):
    approved = tmp_path / "scripts" / ".approved"
    approved.mkdir(parents=True)
    (approved / "contracts.json").write_text(json.dumps(CONTRACTS))
    (approved / "test-nodeids").write_text("\n".join(NODEIDS) + "\n")
    (approved / "VERSION").write_text("1\n")
    (tmp_path / "tasks").mkdir()
    return tmp_path


def vp(app, *args):
    env = os.environ.copy()
    env.pop("SWBP_ACTIVE_DELTA_FILES", None)
    return subprocess.run([sys.executable, str(VALIDATE_PLAN), *args], cwd=app,
                          capture_output=True, text=True, env=env)


def write_plan(app, p):
    (app / "tasks" / "plan.json").write_text(p if isinstance(p, str) else json.dumps(p))


def per_task_view(app):
    topo = vp(app, "--topo")
    assert topo.returncode == 0, topo.stderr
    rows = []
    for tid in topo.stdout.split():
        fp = vp(app, "--task", tid, "--field", "fingerprint").stdout.strip()
        deps = " ".join(vp(app, "--task", tid, "--field", "depends_on").stdout.split())
        rows.append(f"{tid}\t{fp}\t{deps}")
    return rows


@pytest.mark.parametrize("changes", [
    {},
    {"T2": {"brief": "implement b, keeping its public names"}},
    {"T3": {"depends_on": ["T2", "T1"]}},
    "reversed",
])
def test_schedule_prints_what_the_task_queries_print(app, changes):
    p = plan() if changes == "reversed" else plan(**changes)
    if changes == "reversed":  # file order is not topological order
        p["tasks"].reverse()
    write_plan(app, p)
    out = vp(app, "--schedule")
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines() == per_task_view(app)


def test_a_changed_entry_changes_only_its_fingerprint(app):
    write_plan(app, plan())
    before = dict(r.split("\t")[:2] for r in vp(app, "--schedule").stdout.splitlines())
    write_plan(app, plan(T2={"brief": "implement b differently"}))
    after = dict(r.split("\t")[:2] for r in vp(app, "--schedule").stdout.splitlines())
    assert [t for t in before if before[t] != after[t]] == ["T2"]


@pytest.mark.parametrize("bad", [
    plan(T1={"depends_on": ["T3"]}),          # cycle
    plan(T1={"depends_on": ["T9"]}),          # unknown dependency
    plan(T1={"id": "X1"}),                    # id outside ^T[0-9]+$
    dict(plan(), erd_version=2),              # stale against the frozen spec
    "{not json",
])
def test_schedule_fails_exactly_as_topo_fails(app, bad):
    write_plan(app, bad)
    topo, sched = vp(app, "--topo"), vp(app, "--schedule")
    assert topo.returncode != 0
    assert (sched.returncode, sched.stdout, sched.stderr) == (topo.returncode, "", topo.stderr)


# --- the real scheduling pass ------------------------------------------------
def scheduling_pass():
    src = ORCHESTRATE.read_text()
    start = src.index('RED_VERDICT_HEAD=""\nwhile :; do')
    start = src.index("while :; do\n", src.index("\n", start) + 1) + len("while :; do\n")
    end = src.index('  [ -n "$NEXT" ] || break\n', start) + len('  [ -n "$NEXT" ] || break\n')
    return src[start:end]


HARNESS = r'''
set -euo pipefail
PLANE_DIR="$1"; TASK_STATE="$2"; BRIEF_DIR="$2/briefs"; COMPLETION_LEDGER_TOOL="$3"
die() { echo "DIE: $*"; exit 3; }
tstat() { cat "$TASK_STATE/$1.status" 2>/dev/null || echo pending; }
set_tstat() { echo "$2" > "$TASK_STATE/$1.status"; }
while :; do
%s
  break
done
echo "NEXT=$NEXT"
'''


def run_pass(app, tmp_path, done=(), fps=None, status=None):
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True)
    calls = tmp_path / "calls"
    shim = plane / "scripts" / "validate-plan.py"
    shim.write_text(
        "import os, subprocess, sys\n"
        f"open({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        f"sys.exit(subprocess.run([sys.executable, {str(VALIDATE_PLAN)!r}, *sys.argv[1:]]).returncode)\n")
    state = tmp_path / "state"
    (state / "briefs").mkdir(parents=True)
    for tid in done:
        (state / f"{tid}.status").write_text("done\n")
        (state / f"{tid}.fp").write_text((fps or {})[tid] + "\n")
    for tid, st in (status or {}).items():
        (state / f"{tid}.status").write_text(st + "\n")
    ledger = tmp_path / "ledger.py"
    ledger.write_text("")
    harness = tmp_path / "pass.sh"
    harness.write_text(HARNESS % scheduling_pass())
    env = os.environ.copy()
    env.pop("SWBP_ACTIVE_DELTA_FILES", None)
    r = subprocess.run(["bash", str(harness), str(plane), str(state), str(ledger)],
                       cwd=app, capture_output=True, text=True, env=env)
    states = {p.stem: p.read_text().strip() for p in state.glob("*.status")}
    return r, calls.read_text().splitlines() if calls.exists() else [], states


def fingerprints(app):
    return dict(r.split("\t")[:2] for r in vp(app, "--schedule").stdout.splitlines())


def test_pass_validates_once_and_moves_to_the_next_ready_task(app, tmp_path):
    write_plan(app, plan())
    r, calls, states = run_pass(app, tmp_path, done=["T1"], fps=fingerprints(app))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "NEXT=T2" in r.stdout
    assert calls == [VIEW_CALL]
    assert states == {"T1": "done"}


def test_pass_resets_a_done_task_whose_plan_entry_changed(app, tmp_path):
    write_plan(app, plan())
    fps = fingerprints(app)
    write_plan(app, plan(T1={"brief": "implement a, now also validating input"}))
    r, calls, states = run_pass(app, tmp_path, done=["T1", "T2"], fps=fps)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "task T1 changed in plan — resetting" in r.stdout
    assert "task T2 changed in plan" not in r.stdout
    assert "NEXT=T1" in r.stdout
    assert states["T1"] == "pending" and states["T2"] == "done"
    assert calls == [VIEW_CALL]


def test_pass_blocks_the_dependents_of_an_escalated_task(app, tmp_path):
    write_plan(app, plan())
    r, _, states = run_pass(app, tmp_path, status={"T1": "escalated"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "NEXT=\n" in r.stdout
    assert states == {"T1": "escalated", "T2": "blocked", "T3": "blocked"}


TWO_PASSES = r'''
set -euo pipefail
PLANE_DIR="$1"; TASK_STATE="$2"; BRIEF_DIR="$2/briefs"; COMPLETION_LEDGER_TOOL="$3"; BETWEEN="$4"
die() { echo "DIE: $*"; exit 3; }
tstat() { cat "$TASK_STATE/$1.status" 2>/dev/null || echo pending; }
set_tstat() { echo "$2" > "$TASK_STATE/$1.status"; }
n=0
while :; do
%s
  n=$((n + 1)); echo "PASS $n NEXT=$NEXT"
  [ "$n" -lt 2 ] || break
  echo done > "$TASK_STATE/$NEXT.status"
  python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$NEXT" --field fingerprint > "$TASK_STATE/$NEXT.fp"
  python3 "$BETWEEN"
done
'''


def test_each_pass_sees_a_plan_changed_after_the_previous_pass(app, tmp_path):
    """A view kept across passes would miss a re-plan between them."""
    write_plan(app, plan())
    run_pass(app, tmp_path)  # builds the plane shim and state dirs
    between = tmp_path / "replan.py"
    changed = json.dumps(plan(T1={"brief": "implement a, re-planned"}))
    between.write_text(f"open('tasks/plan.json', 'w').write({changed!r})\n")
    harness = tmp_path / "two.sh"
    harness.write_text(TWO_PASSES % scheduling_pass())
    r = subprocess.run(["bash", str(harness), str(tmp_path / "plane"), str(tmp_path / "state"),
                        str(tmp_path / "ledger.py"), str(between)],
                       cwd=app, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS 1 NEXT=T1" in r.stdout
    assert "task T1 changed in plan — resetting" in r.stdout
    assert "PASS 2 NEXT=T1" in r.stdout


def test_pass_dies_on_a_plan_that_fails_the_gate(app, tmp_path):
    write_plan(app, plan(T1={"depends_on": ["T3"]}))
    r, calls, _ = run_pass(app, tmp_path)
    assert r.returncode == 3
    assert "DIE: plan invalidated mid-run" in r.stdout
    assert calls == [VIEW_CALL]

# --- C9: the task details come from the same validation --------------------
# `--schedule --details DIR` writes the bytes `--task ID --field F` prints for
# file, tests, smoke_check and brief. The loop reads them through plan_field
# only while tasks/plan.json is byte-identical to the plan the view was built
# from; anything else is asked live.

ODD_TESTS = ["tests/test_a.py::test_a[a b]", "tests/test_a.py::test_a[x-[1]]", "tests/test_a.py::test_ü"]


def odd_app(app):
    nodeids = ODD_TESTS + NODEIDS[1:]
    (app / "scripts/.approved/test-nodeids").write_text("\n".join(nodeids) + "\n")
    contracts = dict(CONTRACTS, smoke_checks={"src/b.py": "grep -q 'def b' src/b.py"})
    (app / "scripts/.approved/contracts.json").write_text(json.dumps(contracts))
    return plan(T1={"tests": ODD_TESTS, "brief": "implement a\n\n  keep `x`  \nend\n\n"},
                T2={"brief": "b — ünïcode, tabs\there"})


@pytest.mark.parametrize("odd", [False, True])
def test_view_holds_exactly_what_the_task_queries_print(app, tmp_path, odd):
    write_plan(app, odd_app(app) if odd else plan())
    view = tmp_path / "schedule-view"
    r = vp(app, "--schedule", "--details", str(view))
    assert r.returncode == 0, r.stderr
    assert r.stdout == vp(app, "--schedule").stdout
    assert (view / "plan.json").read_bytes() == (app / "tasks/plan.json").read_bytes()
    for tid in ("T1", "T2", "T3"):
        for field in ("file", "tests", "smoke_check", "brief"):
            live = subprocess.run([sys.executable, str(VALIDATE_PLAN), "--task", tid, "--field", field],
                                  cwd=app, capture_output=True)
            assert (view / f"{tid}.{field}").read_bytes() == live.stdout, (tid, field)


def test_a_plan_that_fails_the_gate_leaves_no_view(app, tmp_path):
    view = tmp_path / "schedule-view"
    write_plan(app, plan())
    assert vp(app, "--schedule", "--details", str(view)).returncode == 0
    write_plan(app, plan(T1={"depends_on": ["T3"]}))
    r = vp(app, "--schedule", "--details", str(view))
    assert r.returncode != 0 and not view.exists()


def plan_field_fn():
    src = ORCHESTRATE.read_text()
    start = src.index("plan_field() {")
    return src[start:src.index("\n}\n", start) + 3]


FIELD = r'''
set -euo pipefail
PLANE_DIR="$1"
%s
for f in file tests smoke_check brief; do printf '<%%s>' "$(plan_field "$2" "$f")"; echo; done
'''


def read_fields(app, tmp_path, tid):
    calls = tmp_path / "calls"
    calls.unlink(missing_ok=True)
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True, exist_ok=True)
    (plane / "scripts" / "validate-plan.py").write_text(
        "import subprocess, sys\n"
        f"open({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        f"sys.exit(subprocess.run([sys.executable, {str(VALIDATE_PLAN)!r}, *sys.argv[1:]]).returncode)\n")
    r = subprocess.run(["bash", "-c", FIELD % plan_field_fn(), "x", str(plane), tid],
                       cwd=app, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout, calls.read_text().splitlines() if calls.exists() else []


def test_plan_field_reads_the_view_and_asks_live_after_a_replan(app, tmp_path):
    write_plan(app, odd_app(app))
    live, calls = read_fields(app, tmp_path, "T1")
    assert len(calls) == 4  # no view yet: every field asked live
    assert vp(app, "--schedule", "--details", ".pipeline-state/schedule-view").returncode == 0
    viewed, calls = read_fields(app, tmp_path, "T1")
    assert viewed == live and calls == []
    write_plan(app, odd_app(app) | {"version": 1})  # same content, new bytes
    (app / "tasks/plan.json").write_text((app / "tasks/plan.json").read_text() + " ")
    after, calls = read_fields(app, tmp_path, "T1")
    assert after == live and len(calls) == 4  # bytes moved: asked live
    replanned = odd_app(app)
    replanned["tasks"][0]["brief"] = "implement a, re-planned"
    write_plan(app, replanned)
    after, calls = read_fields(app, tmp_path, "T1")
    assert "re-planned" in after and len(calls) == 4


# --- the view folder is owned, never borrowed (review of #58) ----------------
# --details deletes and rewrites a folder. It may only ever touch the folder it
# made itself: named schedule-view, holding the marker and nothing but view
# files. Anything else at that path is refused and left exactly as it was.

def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() and not p.is_symlink() else
                                       ("link", os.readlink(p)) if p.is_symlink() else "dir")
            for p in sorted(root.rglob("*"))}


def _refused(app, target, keep_root):
    write_plan(app, plan())
    before = snapshot(keep_root)
    r = vp(app, "--schedule", "--details", str(target))
    assert r.returncode != 0 and "refusing to clear the schedule view" in r.stderr, r.stderr
    assert r.stdout == ""
    assert snapshot(keep_root) == before
    return r


def test_details_refuses_a_folder_with_another_name(app, tmp_path):
    mine = tmp_path / "my-notes"
    (mine / "sub").mkdir(parents=True)
    (mine / "keep.txt").write_text("mine\n")
    (mine / "sub" / "deep.txt").write_text("also mine\n")
    r = _refused(app, mine, tmp_path)
    assert "must name a folder called schedule-view" in r.stderr


def test_details_refuses_a_schedule_view_folder_it_did_not_write(app, tmp_path):
    other = tmp_path / "schedule-view"
    other.mkdir()
    (other / "T1.brief").write_text("someone else's\n")
    _refused(app, other, tmp_path)


@pytest.mark.parametrize("extra", ["notes.txt", "sub/", "T1.secret"])
def test_details_refuses_a_view_holding_anything_it_never_writes(app, tmp_path, extra):
    view = tmp_path / "schedule-view"
    write_plan(app, plan())
    assert vp(app, "--schedule", "--details", str(view)).returncode == 0
    if extra.endswith("/"):
        (view / extra.rstrip("/")).mkdir()
        (view / extra.rstrip("/") / "inner.txt").write_text("keep\n")
    else:
        (view / extra).write_text("keep\n")
    _refused(app, view, tmp_path)


def test_details_refuses_a_link_and_leaves_its_target_alone(app, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep.txt").write_text("keep\n")
    (tmp_path / "state").mkdir()
    link = tmp_path / "state" / "schedule-view"
    link.symlink_to(target, target_is_directory=True)
    _refused(app, link, tmp_path)
    assert link.is_symlink()


def test_details_refuses_a_file_in_the_views_place(app, tmp_path):
    blocker = tmp_path / "schedule-view"
    blocker.write_text("not a folder\n")
    _refused(app, blocker, tmp_path)


def test_an_owned_view_is_replaced_and_its_neighbours_kept(app, tmp_path):
    state = tmp_path / "state"
    view = state / "schedule-view"
    (state / "other").mkdir(parents=True)
    (state / "other" / "keep.txt").write_text("keep\n")
    (state / "phase").write_text("task\n")
    write_plan(app, plan())
    assert vp(app, "--schedule", "--details", str(view)).returncode == 0
    write_plan(app, plan(T1={"brief": "changed"}))
    assert vp(app, "--schedule", "--details", str(view)).returncode == 0
    assert (view / "T1.brief").read_text() == "changed\n"
    assert (state / "other" / "keep.txt").read_text() == "keep\n"
    assert (state / "phase").read_text() == "task\n"
    assert sorted(p.name for p in state.iterdir()) == ["other", "phase", "schedule-view"]


def test_details_refuses_a_link_to_a_real_view(app, tmp_path):
    """Even a link to a folder this tool wrote is refused: the link is not the
    folder it owns, and clearing through it would empty the target."""
    real = tmp_path / "real" / "schedule-view"
    write_plan(app, plan())
    assert vp(app, "--schedule", "--details", str(real)).returncode == 0
    (tmp_path / "state").mkdir()
    link = tmp_path / "state" / "schedule-view"
    link.symlink_to(real, target_is_directory=True)
    _refused(app, link, tmp_path)
    assert link.is_symlink() and (real / "T1.brief").is_file()
