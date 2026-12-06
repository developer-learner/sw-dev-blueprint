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
from pathlib import Path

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
        stamp = f"2026-12-06T10:{i:02d}:00"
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
    assert "Yes. The TPM needs to answer the escalation batch" in text


def test_a_stopped_run_asks_the_operator(tmp_path):
    app = _app(tmp_path, HISTORY)
    state = _state(app)
    (state / "logs" / "run-exit.log").write_text(
        "2026-12-06T10:20:00Z\trc=1\tphase=task\ttask=src/app.js\telapsed=90s\tlast_mark=x\n")
    _, text = _page(app)
    assert "Stopped the build stopped while working on app.js" in text
    assert "Yes. The operator needs to look" in text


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


def test_the_page_refreshes_itself_and_is_wired_into_the_pipeline():
    raw_orch = (SCRIPTS / "orchestrate.sh").read_text()
    assert "  dashboard_refresh\n}" in raw_orch                       # in mark()
    assert '  dashboard_refresh 2>/dev/null || true   # the exit trap must never change rc\n  return $rc\n}' in raw_orch
    assert 'scripts/dashboard.py" . >/dev/null 2>&1 || true' in (SCRIPTS / "refreeze.sh").read_text()
    assert (SCRIPTS / "dashboard.sh").is_file()
    assert '<meta http-equiv="refresh"' in (SCRIPTS / "dashboard.py").read_text()
