"""D-237: the CEO dashboard answers six questions in plain language.

Builds a throwaway app with the pipeline's real commit subjects and state
files, renders the page, and checks what a CEO would read in each state:
building, stuck, waiting for the TPM, stopped, spec ready, built.
"""

import html
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]


def _app(tmp_path, subjects):
    app = tmp_path / "pilot"
    (app / "tasks").mkdir(parents=True)
    (app / "scripts/.approved").mkdir(parents=True)
    (app / "scripts/.approved/VERSION").write_text("3\n")
    (app / "tasks/plan.json").write_text(json.dumps({"tasks": [
        {"id": "T1", "file": "src/store.js"}, {"id": "T2", "file": "src/app.js"}]}))
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=app, check=True)
    for i, subject in enumerate(subjects):
        stamp = f"2026-12-06T10:{i:02d}:00+0000"
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "commit", "-q",
                        "--allow-empty", "-m", subject], cwd=app, check=True,
                       env={**env, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
    return app


def _state(app):
    state = app / ".pipeline-state"
    (state / "tasks").mkdir(parents=True, exist_ok=True)
    (state / "logs").mkdir(parents=True, exist_ok=True)
    return state


def _page(app):
    out = app / "page.html"
    subprocess.run([sys.executable, str(SCRIPTS / "dashboard.py"), str(app),
                    "--out", str(out)], check=True, capture_output=True)
    raw = out.read_text()
    text = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<style>.*?</style>", "", raw, flags=re.S)))
    return raw, re.sub(r"\s+", " ", text)


HISTORY = ["[refreeze v1]", "[plan] synthesized", "[task T1] attempt 1",
           "[task T2] attempt 1", "[success] spec v1 (plane x)", "[refreeze v2]",
           "[refreeze v3]", "[plan] validated against spec v3",
           "[task T2] attempt 1", "[task T2] attempt 2", "[task T2] attempt 3"]


def test_a_running_build_says_what_it_is_doing(tmp_path):
    app = _app(tmp_path, HISTORY)
    state = _state(app)
    (state / ".lockdir").mkdir()
    (state / ".lockdir" / "pid").write_text(str(os.getpid()))
    (state / "tasks" / "T1.status").write_text("done\n")
    (state / "tasks" / "T2.lastfail").write_text(
        "mapped tests failing — page errors: ReferenceError: <script>x</script>")
    (state / "logs" / "timings.tsv").write_text(
        "10:00:00\t1s\trun start (budget 3600s)\n10:00:05\t5s\tcoder T2 attempt 4 start (src/app.js)\n")
    raw, text = _page(app)
    assert "Where are we? Building step 2 of 2" in text
    assert "1 of 2 steps done" in text
    assert "What is happening now? Writing app.js (try 4)" in text
    assert "on track" in text
    assert "app.js has taken 3 tries." in text
    assert "This milestone has needed 2 versions" not in text      # 2 is not "repairs"
    assert "ReferenceError" in text and "<script>x</script>" not in raw   # escaped
    assert "No. Nothing needs you right now." in text


def test_no_progress_for_ten_minutes_reads_as_stuck(tmp_path):
    app = _app(tmp_path, HISTORY)
    state = _state(app)
    (state / ".lockdir").mkdir()
    (state / ".lockdir" / "pid").write_text(str(os.getpid()))
    timings = state / "logs" / "timings.tsv"
    timings.write_text("10:00:00\t5s\ttests start (3 node-id(s); 0 = full suite)\n")
    old = time.time() - 15 * 60
    os.utime(timings, (old, old))
    _, text = _page(app)
    assert "stuck" in text and "nothing new for 15 min" in text


def test_an_escalation_asks_for_the_tpm(tmp_path):
    app = _app(tmp_path, HISTORY)
    state = _state(app)
    (state / "escalations").mkdir()
    (state / "escalations" / "BATCH.md").write_text("# batch\n")
    _, text = _page(app)
    assert "Waiting for the TPM" in text
    assert "No decision is needed from you. The TPM answers the batch at .pipeline-state/escalations/BATCH.md" in text
    assert "a person" not in text and " stuck " not in text       # the TPM is a model


def test_a_stopped_run_asks_the_operator(tmp_path):
    app = _app(tmp_path, HISTORY)
    state = _state(app)
    (state / "logs" / "run-exit.log").write_text(
        "2026-12-06T10:20:00Z\trc=1\tphase=task\ttask=src/app.js\telapsed=90s\tlast_mark=x\n")
    _, text = _page(app)
    assert "Stopped the build stopped while working on app.js" in text
    assert "Yes. The operator needs to look" in text and "waiting for a person" in text


def test_a_fresh_freeze_waits_for_the_build(tmp_path):
    app = _app(tmp_path, HISTORY[:6])
    _, text = _page(app)
    assert "Spec ready spec v2 is frozen" in text


def test_a_success_asks_for_acceptance_and_counts_every_step(tmp_path):
    app = _app(tmp_path, HISTORY[:5])
    _, text = _page(app)
    assert "Built spec v1 passed its tests" in text
    assert "2 of 2 steps done" in text
    assert "Check the app yourself against what you approved" in text
    assert "app.js: try 1 written" in text


# --- D-287: old evidence never outranks a newer freeze or success -----------

def _clock(minute, second=0):
    return datetime(2026, 12, 6, 10, minute, second, tzinfo=timezone.utc)


def _escalate(app, version, minute, header="# TPM escalation batch — 1 item(s) — spec v{}\n"):
    batch = _state(app) / "escalations" / "BATCH.md"
    batch.parent.mkdir(exist_ok=True)
    batch.write_text(header.format(version))
    os.utime(batch, (_clock(minute).timestamp(),) * 2)


def _exit(app, minute, rc=1, elapsed=30, stamp=None):
    with (_state(app) / "logs" / "run-exit.log").open("a") as log:
        log.write(f"{stamp or _clock(minute).strftime('%Y-%m-%dT%H:%M:%SZ')}\trc={rc}\tphase=task\t"
                  f"task=src/app.js\telapsed={elapsed}s\tlast_mark=x\n")


V3_FROZEN = HISTORY[:7]                                    # v2 at 10:05, v3 at 10:06
V3_BUILT = [*HISTORY, "[success] spec v3 (plane x)"]       # success at 10:11


def test_a_new_spec_answers_the_old_escalation(tmp_path):
    app = _app(tmp_path, V3_FROZEN)
    _escalate(app, 2, 5)
    _exit(app, 5, rc=2)
    (_state(app) / "tasks/T2.lastfail").write_text("old failure")
    _, text = _page(app)
    assert "Spec ready spec v3 is frozen" in text
    assert "TPM" not in text and "person" not in text


def test_the_spec_version_decides_even_if_the_batch_file_looks_new(tmp_path):
    app = _app(tmp_path, V3_FROZEN)
    _escalate(app, 2, 50)                                  # copied or touched later
    assert "Spec ready" in _page(app)[1]


def test_a_success_outranks_a_leftover_escalation(tmp_path):
    app = _app(tmp_path, V3_BUILT)
    _escalate(app, 3, 9)
    _exit(app, 9, rc=2)
    (_state(app) / "tasks/T2.lastfail").write_text("old failure")
    _, text = _page(app)
    assert "Built spec v3 passed its tests" in text
    assert "TPM" not in text and "person" not in text and "old failure" not in text


def test_a_new_spec_outranks_an_older_failure(tmp_path):
    app = _app(tmp_path, V3_FROZEN)
    _exit(app, 5)
    assert "Spec ready spec v3 is frozen" in _page(app)[1]


@pytest.mark.parametrize("later", [None, 40])
def test_an_unanswered_escalation_stays(tmp_path, later):
    """Also when a rerun of the same spec then failed for another reason."""
    app = _app(tmp_path, HISTORY)
    _escalate(app, 3, 12)
    _exit(app, 12, rc=2)
    if later:
        _exit(app, later)
    assert "Waiting for the TPM" in _page(app)[1]


def test_an_escalation_for_the_frozen_spec_stays_whatever_its_file_time(tmp_path):
    """A copied file or a VM clock can date it before the freeze it answers to."""
    app = _app(tmp_path, V3_FROZEN)
    _escalate(app, 3, 2)
    assert "Waiting for the TPM" in _page(app)[1]


def test_an_escalation_raised_after_a_success_stays(tmp_path):
    app = _app(tmp_path, V3_BUILT)
    _escalate(app, 3, 20)
    assert "Waiting for the TPM" in _page(app)[1]


@pytest.mark.parametrize("minute,expected", [(12, "Waiting for the TPM"), (3, "Spec ready")])
def test_a_batch_without_a_version_is_judged_by_its_time(tmp_path, minute, expected):
    app = _app(tmp_path, V3_FROZEN)
    _escalate(app, 3, minute, header="# batch\n")
    assert expected in _page(app)[1]


def test_a_batch_for_a_newer_spec_than_this_checkout_stays(tmp_path):
    app = _app(tmp_path, V3_FROZEN)
    _escalate(app, 4, 3)
    assert "Waiting for the TPM" in _page(app)[1]


def test_a_failed_run_after_a_success_is_shown(tmp_path):
    app = _app(tmp_path, V3_BUILT)
    _exit(app, 30)
    assert "Stopped the build stopped while working on app.js" in _page(app)[1]


def test_a_run_that_landed_the_success_is_built_whatever_its_exit_code(tmp_path):
    app = _app(tmp_path, V3_BUILT)
    _exit(app, 12, elapsed=300)                            # started 10:07, landed 10:11
    assert "Built spec v3" in _page(app)[1]


def test_a_failure_right_after_a_freeze_is_shown(tmp_path):
    """Rounding may put the start of an immediate run before the freeze."""
    app = _app(tmp_path, V3_FROZEN)
    _exit(app, 6, elapsed=2)
    assert "Stopped" in _page(app)[1]


def test_a_failure_without_a_readable_time_is_shown(tmp_path):
    app = _app(tmp_path, V3_BUILT)
    _exit(app, 0, stamp="unknown")
    assert "Stopped" in _page(app)[1]


@pytest.mark.parametrize("old_failure", [True, False])
def test_a_build_with_no_record_of_its_end_is_unknown(tmp_path, old_failure):
    """Killed outright, or built somewhere else. It used to read 'Not started'."""
    app = _app(tmp_path, HISTORY)
    if old_failure:
        _exit(app, 5)
    _, text = _page(app)
    assert "Status unknown" in text and "no frozen spec yet" not in text
    assert "person" not in text


def test_no_spec_yet_still_reads_not_started(tmp_path):
    app = _app(tmp_path, ["first commit"])
    (app / "scripts/.approved/VERSION").unlink()
    assert "Not started no frozen spec yet" in _page(app)[1]


def test_the_batch_heading_the_dashboard_reads_is_the_one_the_build_writes():
    assert 'echo "# TPM escalation batch — $n item(s) — spec v$FROZEN_V"' in (SCRIPTS / "orchestrate.sh").read_text()


def test_the_page_refreshes_itself_and_is_wired_into_the_pipeline():
    raw_orch = (SCRIPTS / "orchestrate.sh").read_text()
    assert "  dashboard_refresh\n}" in raw_orch                       # in mark()
    assert '  dashboard_refresh 2>/dev/null || true   # the exit trap must never change rc\n  return $code\n}' in raw_orch
    assert 'scripts/dashboard.py" . >/dev/null 2>&1 || true' in (SCRIPTS / "refreeze.sh").read_text()
    assert (SCRIPTS / "dashboard.sh").is_file()
    assert '<meta http-equiv="refresh"' in (SCRIPTS / "dashboard.py").read_text()
