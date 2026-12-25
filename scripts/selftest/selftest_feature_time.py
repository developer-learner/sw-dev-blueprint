"""D-296: a feature timed from the request to its acceptance."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import feature_time as ft  # noqa: E402

WHO = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def git(repo: Path, *args: str, at: int | None = None) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
    if at is not None:
        env |= {"GIT_AUTHOR_DATE": f"{at} +0000", "GIT_COMMITTER_DATE": f"{at} +0000"}
    return subprocess.run(["git", "-C", str(repo), *WHO, *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


T = 1_790_000_000


def line(at: int, kind: str, content: object, **more: object) -> str:
    return json.dumps({"timestamp": ft.iso(T + at), "type": kind, "message": {"content": content}, **more})


def call(at: int, ref: str, command: str, **more: object) -> str:
    return line(at, "assistant", [{"type": "tool_use", "id": ref, "name": "Bash", "input": {"command": command, **more}}])


def result(at: int, ref: str) -> str:
    return line(at, "user", [{"type": "tool_result", "tool_use_id": ref, "content": "ok"}])


@pytest.fixture
def feature(tmp_path, monkeypatch):
    """Requested at 0. v1 frozen at 200, accepted 300; v2 corrects it, 700 to 800; accepted by the user at 1000."""
    app = tmp_path / "app"
    app.mkdir()
    git(app, "init", "-qb", "main")
    (app / ".measurement").mkdir()
    (app / ".gitignore").write_text(".measurement/\n")
    (app / "src").mkdir()
    for at, message in ((-500, "[refreeze v0]"), (200, "[refreeze v1]"), (300, "[success] spec v1 (plane x)"),
                        (700, "[refreeze v2]"), (800, "[success] spec v2 (plane x)")):
        (app / "src/a.py").write_text(message)
        git(app, "add", "-A", at=T + at)
        git(app, "commit", "-qm", message, at=T + at)
    row = "{}\texit rc=0 phase=x task=x spec={} plane=x elapsed={}s\n"
    (app / ".measurement/counters").write_text(row.format(ft.iso(T + 300), 1, 90) + row.format(ft.iso(T + 800), 2, 90))
    tested = git(app, "rev-parse", "HEAD~2")
    (app / ".measurement/readiness-history.jsonl").write_text(
        json.dumps({"clean": True, "scope": "full", "tested": tested, "at": (T + 305) * 10**9}) + "\n")
    session = tmp_path / "claude/projects/p/aaaaaaaa-1111.jsonl"
    session.parent.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "aaaaaaaa-1111")
    session.write_text("\n".join([
        line(0, "user", "please build it"),
        call(100, "t1", "ls"), result(110, "t1"),                                # 100 thinking, 10 other
        call(205, "t2", "SANDBOX=1 ./scripts/swbp orchestrate --app x", run_in_background=True), result(206, "t2"),
        line(206, "assistant", [{"type": "text", "text": "building"}]),
        json.dumps({"timestamp": ft.iso(T + 301), "type": "queue-operation", "content": "<tool-use-id>t2</tool-use-id>"}),
        line(302, "user", "<task-notification>done", isMeta=True),
        call(310, "t3", "python -m pytest -q tests/"), result(400, "t3"),        # repeats the pipeline's full run
        line(410, "assistant", [{"type": "text", "text": "ready to try"}]),
        line(600, "user", "it forgets the second one"),                          # 190 waiting for the user
        call(690, "t4", "pytest tests/test_a.py"), result(700, "t4"),            # a named test is no repeat
        line(810, "assistant", [{"type": "text", "text": "fixed"}]),
        line(1000, "user", "accepted"),
    ]) + "\n")
    return app


def cli(app: Path, *args: str, monkeypatch) -> int:
    monkeypatch.setattr(sys, "argv", ["feature_time.py", args[0], "--app", str(app), *args[1:]])
    return ft.main()


def test_a_later_correction_belongs_to_the_original_request(feature, monkeypatch, capsys):
    cli(feature, "start", "--name", "lists", "--at", ft.iso(T), "--large", monkeypatch=monkeypatch)
    assert cli(feature, "accept", "--name", "lists", "--at", ft.iso(T + 1000), monkeypatch=monkeypatch) == 0
    r = ft.events(feature)[-1]["result"]
    assert [s["spec"] for s in r["specs"]] == [1, 2] and r["freezes"] == 2 and r["corrective"] == 1
    assert r["pipeline_from"] == "counters" and r["pipeline_min"] == 3.0          # 90 + 90 s
    assert r["supervisor_tests_min"] == 1.7                                       # 90 + 10 s
    assert r["waiting_user_min"] == ft.minutes(190 + 190)
    assert r["duplicate_test_runs"] == 1 and r["duplicate_tests_min"] == 1.5
    # From the accepted v1 (300) to the accepted v2 (800), less the 190 s the user took.
    assert r["rework_min"] == ft.minutes(500 - 190)
    assert abs(sum(r[f"{k}_min"] for k in ft.KINDS) - r["elapsed_min"]) < 0.4
    out = capsys.readouterr().out
    assert "lists (large)" in out
    cli(feature, "report", monkeypatch=monkeypatch)
    assert "1 accepted, 1 large." in capsys.readouterr().out


def test_a_supervisor_without_a_session_is_unknown_not_zero(feature, monkeypatch):
    r = ft.measure(feature, T, T + 1000, "HEAD", ["bbbbbbbb"], [])
    assert r["supervisor_min"] is None and r["sessions_not_found"] == ["bbbbbbbb"]
    assert r["not_recorded_min"] == ft.minutes(1000 - 180) and r["pipeline_min"] == 3.0


def test_missing_run_records_are_replaced_and_said_so(feature):
    (feature / ".measurement/counters").unlink()
    (feature / ".measurement/readiness-history.jsonl").unlink()
    r = ft.measure(feature, T, T + 1000, "HEAD", ["aaaaaaaa"], [])
    assert r["pipeline_from"] == "commands and commits" and r["pipeline_min"] == ft.minutes(301 - 200 + 100)
    assert r["duplicate_tests_min"] is None


def test_the_end_of_a_background_run_may_arrive_as_a_message(feature, tmp_path):
    (feature / ".measurement/counters").unlink()
    path = next((tmp_path / "claude").rglob("*.jsonl"))
    kept = [row for row in path.read_text().splitlines() if "queue-operation" not in row]
    path.write_text("\n".join(kept).replace("<task-notification>done", "<task-notification><tool-use-id>t2</tool-use-id>"))
    [job] = [j for j in ft.session_spans(path, T, T + 1000)[1] if j["pipeline"]]
    assert job["to"] - job["from"] == 302 - 205


@pytest.mark.parametrize("command, runs", [
    ("SANDBOX=1 ./scripts/swbp orchestrate --app x", True), ("bash -lc 'cd ws && ~/b/scripts/swbp orchestrate --app . 2>&1'", True),
    ("SANDBOX=1 scripts/orchestrate.sh", True), ("cd b && grep -n 'x' scripts/orchestrate.sh | head", False),
    ("sed -n 1,9p scripts/orchestrate.sh", False)])
def test_which_commands_run_the_pipeline(command, runs):
    assert ft.runs_pipeline(command) == runs


def test_a_planned_second_part_is_not_rework(feature):
    git(feature, "checkout", "-q", "HEAD~2")
    git(feature, "commit", "-q", "--allow-empty", "-m", "[refreeze v3]\n\nSwbp-Refreeze-Kind: planned_progression", at=T + 700)
    r = ft.measure(feature, T, T + 1000, "HEAD", [], [])
    assert [s["kind"] for s in r["specs"]] == ["planned_progression"] * 2 and r["rework_min"] == 0 and r["corrective"] == 0


def test_a_full_run_after_a_code_change_is_no_repeat(feature):
    runs = ft.full_runs(feature)
    assert ft.already_proven(feature, T + 310, runs)
    assert not ft.already_proven(feature, T + 750, runs)       # v2's code was committed at 700
    assert not ft.already_proven(feature, T + 100, runs)       # nothing had been proven yet


@pytest.mark.parametrize("command, scope", [
    ("podman run --rm x $(y --image) pytest -p no:cacheprovider -q tests/test_a.py | tail", "some"),
    ("$PY -m pytest -q tests/", "full"), ("pytest -k slow tests/", "some"), ("npx playwright test", "full"),
    ('limactl shell vm bash -lc "cd ws; pytest"', "full"), ('python -c "import pytest" && echo ok', ""),
    ("grep -n pytest docs/x.md", ""), ("cat > f <<'E'\npytest tests/\nE\nls", ""), ("pip install pytest", "")])
def test_which_commands_run_tests(command, scope):
    assert ft.test_command(command) == scope


def test_the_same_feature_is_not_opened_twice_and_needs_a_spec(feature, monkeypatch):
    cli(feature, "start", "--name", "a", "--at", ft.iso(T + 900), monkeypatch=monkeypatch)
    with pytest.raises(SystemExit, match="already open"):
        cli(feature, "start", "--name", "a", monkeypatch=monkeypatch)
    with pytest.raises(SystemExit, match="no spec was frozen"):
        cli(feature, "accept", "--name", "a", "--at", ft.iso(T + 950), monkeypatch=monkeypatch)
    with pytest.raises(SystemExit, match="after the request"):
        cli(feature, "accept", "--name", "a", "--at", ft.iso(T), monkeypatch=monkeypatch)


def test_no_session_text_is_stored(feature, monkeypatch):
    cli(feature, "start", "--name", "a", "--at", ft.iso(T), monkeypatch=monkeypatch)
    cli(feature, "accept", "--name", "a", "--at", ft.iso(T + 1000), monkeypatch=monkeypatch)
    stored = ft.ledger(feature).read_text()
    assert "please build it" not in stored and "orchestrate" not in stored


def model_call(at: int, role: str, **more: object) -> str:
    return json.dumps({"ts": ft.iso(T + at), "role": role, "model": "local/m", "outcome": "ok", "latency_ms": 30_000,
                       "prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110, **more})


def test_model_usage_counts_each_call_and_reply_once(feature, tmp_path):
    calls = [model_call(220, "coder"), model_call(230, "coder", outcome="http_error", prompt_tokens=None, completion_tokens=None, total_tokens=None),
             model_call(240, "em"), model_call(500, "coder"),       # 500: another feature's run
             "not json", json.dumps({"ts": "no", "role": "em", "outcome": "ok"})]
    (feature / ".measurement/llm-telemetry.jsonl").write_text("\n".join(calls) + "\n")
    copy = tmp_path / "copy"
    git(feature, "worktree", "add", "-q", "--detach", str(copy))
    (copy / ".measurement").mkdir(exist_ok=True)
    (copy / ".measurement/llm-telemetry.jsonl").write_text(calls[0] + "\n")       # the same call, seen twice

    def reply(at: int, ref: str, output: int) -> str:
        used = {"input_tokens": 1, "cache_creation_input_tokens": 4, "cache_read_input_tokens": 50, "output_tokens": output}
        return json.dumps({"timestamp": ft.iso(T + at), "type": "assistant", "message": {"id": ref, "model": "big", "usage": used, "content": []}})

    session = next((tmp_path / "claude").rglob("*.jsonl"))
    with session.open("a") as out:
        out.write("\n".join([reply(20, "m1", 3), reply(21, "m1", 7), reply(2000, "m9", 99)]) + "\n")
    helper = session.with_suffix("") / "subagents/agent-1.jsonl"
    helper.parent.mkdir(parents=True)
    helper.write_text(reply(30, "m2", 5) + "\n")
    r = ft.measure(feature, T, T + 1000, "HEAD", ["aaaaaaaa"], [])
    big, coder, em = r["model_usage"]
    assert big == {"role": "supervisor", "model": "big", "calls": 2, "input": 10, "cached": 100, "output": 12}
    assert coder == {"role": "coder", "model": "local/m", "calls": 2, "failed": 1, "calls_without_token_count": 1,
                     "input": 100, "output": 10, "minutes": 1.0}
    assert em["calls"] == 1


def test_missing_model_records_are_not_shown_as_no_usage(feature):
    r = ft.measure(feature, T, T + 1000, "HEAD", [], [])
    shown = ft.table([{"name": "a", "large": False, "result": r}])
    assert r["model_usage"] == [] and "| a | supervisor | not recorded |" in shown and "| a | pipeline | not recorded |" in shown
    del r["model_usage"]                                            # accepted before D-297
    assert "| a | pipeline | not recorded |" in ft.table([{"name": "a", "large": False, "result": r}])
