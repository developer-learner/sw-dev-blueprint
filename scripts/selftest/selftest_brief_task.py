"""D-234: the EM can revise an EARLIER task's brief, and the shell reopens it.

everything v24/v27: T12's browser tests failed because of T11's app.js. The
consult could only revise T12's brief, so each case escalated to the TPM and
cost a refreeze. A brief_wrong diagnosis may now name `brief_task`: the
consulted task or one it depends on (any task in a DRIFT consult).
"""

import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ORCHESTRATE = SCRIPTS / "orchestrate.sh"


def _diagnose(tmp_path, diag):
    (tmp_path / "tasks").mkdir(exist_ok=True)
    (tmp_path / "tasks" / "plan.json").write_text(json.dumps({"tasks": [
        {"id": "T1", "file": "src/a.js", "depends_on": []},
        {"id": "T2", "file": "src/b.js", "depends_on": ["T1"]},
        {"id": "T3", "file": "src/c.js", "depends_on": ["T2"]},
        {"id": "T4", "file": "src/d.js", "depends_on": []},
    ]}))
    path = tmp_path / "diag.json"
    path.write_text(json.dumps(diag))
    return subprocess.run([sys.executable, str(SCRIPTS / "validate-plan.py"),
                           "--diagnosis", str(path)],
                          cwd=tmp_path, capture_output=True, text=True)


def _brief_wrong(task_id, brief_task):
    return {"task_id": task_id, "verdict": "brief_wrong", "reason": "r",
            "revised_brief": "Do it right.", "brief_task": brief_task}


def test_brief_task_may_name_the_task_or_an_earlier_one(tmp_path):
    for target in ("T3", "T2", "T1"):
        r = _diagnose(tmp_path, _brief_wrong("T3", target))
        assert r.returncode == 0, (target, r.stderr)
        assert r.stdout.strip() == "brief_wrong"


def test_brief_task_must_be_in_the_dependency_chain(tmp_path):
    r = _diagnose(tmp_path, _brief_wrong("T3", "T4"))
    assert r.returncode != 0 and "is not a task T3 depends on" in r.stderr
    r = _diagnose(tmp_path, _brief_wrong("T3", "T9"))
    assert r.returncode != 0 and "not a task in the plan" in r.stderr


def test_brief_task_only_with_brief_wrong(tmp_path):
    diag = {"task_id": "T3", "verdict": "decomposition_wrong", "reason": "r",
            "brief_task": "T1"}
    r = _diagnose(tmp_path, diag)
    assert r.returncode != 0 and "only valid with verdict brief_wrong" in r.stderr


def test_a_drift_consult_may_name_any_task(tmp_path):
    r = _diagnose(tmp_path, _brief_wrong("DRIFT", "T4"))
    assert r.returncode == 0, r.stderr


def test_revising_an_earlier_brief_reopens_that_task(tmp_path):
    body = ORCHESTRATE.read_text()
    start = body.index("# BEGIN brief-revision helpers")
    helpers = body[start:body.index("# END brief-revision helpers")]
    state = tmp_path / "state"
    state.mkdir()
    for ext, value in (("status", "done"), ("fp", "abc"), ("strikes", "1"),
                       ("lastfail", "x"), ("revisions", "0")):
        (state / f"T1.{ext}").write_text(value + "\n")
    (tmp_path / "diag.json").write_text(json.dumps(_brief_wrong("T3", "T1")))
    script = f"""set -euo pipefail
TASK_STATE=state BRIEF_DIR=briefs STATE_DIR=. FROZEN_V=7 DIAG_FILE=diag.json
mkdir -p briefs
set_tstat()   {{ printf '%s\\n' "$2" > "$TASK_STATE/$1.status"; }}
set_counter() {{ printf '%s\\n' "$3" > "$TASK_STATE/$1.$2"; }}
write_state() {{ mkdir -p "$(dirname "$STATE_DIR/$1")"; printf '%s\\n' "$2" > "$STATE_DIR/$1"; }}
{helpers}
revise_task_brief T1 0
reopen_task T1
"""
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "briefs" / "T1").read_text() == "Do it right."
    assert (tmp_path / "briefs" / "T1.spec_version").read_text().strip() == "7"
    assert (state / "T1.status").read_text().strip() == "pending"
    assert (state / "T1.revisions").read_text().strip() == "1"
    for gone in ("fp", "strikes", "lastfail"):
        assert not (state / f"T1.{gone}").exists(), gone


def test_consults_and_drift_route_brief_task():
    body = ORCHESTRATE.read_text()
    assert 'ctx+=("upstream-tasks:$upstream")' in body
    i = body.index("    brief_wrong)\n      # D-234")
    branch = body[i:body.index(";;", i)]
    assert 'revise_task_brief "$target"' in branch and 'reopen_task "$target"' in branch
    assert "MAX_BRIEF_REVISIONS" in branch
    d = body.index("drift traced to $drift_target's brief")
    assert body.index('consult_em "DRIFT"') < d < body.index(
        'package_escalation "spec-drift" "DRIFT"')
    em = (SCRIPTS.parent / ".opencode" / "prompts" / "em-diagnose.md").read_text()
    assert '"brief_task"' in em
