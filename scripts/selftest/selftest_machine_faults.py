"""A fault of the machine is named, and is never the coder's (D-299).

The model server going away, or the test container not running, used to cost a
coder attempt. Six on one file end automatic work on it.
"""
import json
import os
import shutil
import socket
import subprocess
import threading

import pytest

from lifecycle import PAGE, STORE, edit
from selftest_gates import SCRIPTS
from selftest_lifecycle import (DAG, REPAIRED, SECOND, STUCK, freeze_second, ok, released,  # noqa: F401
                                runs, shared)

# --- One model call ----------------------------------------------------------

def chat(**message):
    return {"model": "m", "choices": [{"finish_reason": "stop", "message": message}]}


def serve(answer):
    """A server that sends these bytes to every request, or never answers."""
    server = socket.create_server(("127.0.0.1", 0))

    def loop():
        while True:
            try:
                conn = server.accept()[0]
            except OSError:
                return
            conn.recv(65536)
            if answer is None:
                held.append(conn)       # stays open, and silent
                continue
            conn.sendall(answer)
            conn.close()
    held = []
    threading.Thread(target=loop, daemon=True).start()
    return server


def http(status, body):
    body = body if isinstance(body, bytes) else json.dumps(body).encode()
    return b"HTTP/1.1 %s\r\nContent-Length: %d\r\n\r\n" % (status.encode(), len(body)) + body


def call(tmp_path, port, **env):
    system = tmp_path / "sys.md"
    system.write_text("sys")
    telemetry = tmp_path / "calls.jsonl"
    done = subprocess.run([str(SCRIPTS / "llm-call.sh"), "coder", str(system), "--max-time", "6"], input="hello",
                          text=True, capture_output=True,
                          env={**os.environ, "HOME": str(tmp_path), "SWBP_CODER_MODEL": "m",
                               "SANDBOX_LLM_HOST": "127.0.0.1", "SANDBOX_LLM_PORT": str(port),
                               "SWBP_LLM_TELEMETRY_OUT": str(telemetry), **env})
    rows = [json.loads(line)["outcome"] for line in telemetry.read_text().splitlines()] if telemetry.exists() else []
    return done, rows


@pytest.mark.parametrize("answer,outcome", [
    (None, "timeout"),
    (b"", "dropped"),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 900\r\n\r\n{", "dropped"),
    (http("503 Busy", b"loading"), "http_error"),
    (http("200 OK", b"<html>proxy</html>"), "bad_response"),
    (http("200 OK", [1]), "bad_response"),
    (http("200 OK", {"error": "model unloaded"}), "bad_response"),
    (http("200 OK", {"choices": []}), "bad_response"),
    (http("200 OK", {"choices": [{"message": None}]}), "bad_response"),
])
def test_a_call_without_a_reply_is_recorded_and_named(tmp_path, answer, outcome):
    """Most of these were a Python traceback and left no usage record."""
    with serve(answer) as server:
        done, rows = call(tmp_path, server.getsockname()[1])
    assert done.returncode not in (0, 65) and rows == [outcome], done.stderr
    assert "llm-call FAIL: " in done.stderr and "Traceback" not in done.stderr


def test_a_server_that_is_down_or_a_seat_without_a_model_is_no_reply(tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    done, rows = call(tmp_path, port)
    assert done.returncode not in (0, 65) and rows == ["unreachable"], done.stderr
    done, _ = call(tmp_path, port, SWBP_CODER_MODEL="")
    assert done.returncode not in (0, 65) and "no model mapped" in done.stderr


@pytest.mark.parametrize("message,outcome", [
    ({"content": ""}, "empty_content"),
    ({"content": "", "reasoning_content": "hm"}, "reasoning_only"),
    ({"content": "<think>hm</think>"}, "think_only"),
])
def test_an_unusable_reply_is_the_models_own_failure(tmp_path, message, outcome):
    with serve(http("200 OK", chat(**message))) as server:
        done, rows = call(tmp_path, server.getsockname()[1])
    assert (done.returncode, rows) == (65, [outcome]), done.stderr


# --- One container -----------------------------------------------------------

@pytest.mark.parametrize("info,build,ran,expected", [
    (1, 0, 0, 125),      # Podman is down
    (0, 1, 0, 125),      # the image cannot be built
    (0, 0, 0, 0), (0, 0, 1, 1), (0, 0, 2, 2), (0, 0, 127, 127)])
def test_only_a_container_that_never_ran_says_125(tmp_path, info, build, ran, expected):
    plane, app, shim = tmp_path / "plane", tmp_path / "app", tmp_path / "bin"
    for folder in (plane / "scripts", app, shim):
        folder.mkdir(parents=True)
    shutil.copy2(SCRIPTS / "sandbox-run.sh", plane / "scripts")
    (plane / "Containerfile").write_text("FROM x\n")
    subprocess.run(["git", "init", "-q"], cwd=app, check=True)
    (shim / "podman").write_text(f"#!/bin/sh\ncase \"$1\" in info) exit {info} ;; image) exit 1 ;; "
                                 f"build) exit {build} ;; run) exit {ran} ;; esac\n")
    (shim / "podman").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "SWBP_PLANE_SNAPSHOT"}
    done = subprocess.run(["bash", str(plane / "scripts/sandbox-run.sh"), "--", "true"], cwd=app, text=True,
                          capture_output=True, env={**env, "PATH": f"{shim}:{env['PATH']}"})
    assert done.returncode == expected, done.stderr


# --- A whole build -----------------------------------------------------------

GOOD = {**REPAIRED, STORE: [edit(*SECOND[STORE])]}


def state(app, name):
    path = app.repo / ".pipeline-state" / name
    return path.read_text().strip() if path.exists() else ""


def stopped_on_store(app, message):
    """The build stopped at store.js, named the fault and charged nobody."""
    stopped = app.build()
    assert stopped.returncode == 1 and message in stopped.stderr, stopped.stdout[-3000:] + stopped.stderr
    assert "not counted as a coder attempt" in stopped.stderr
    assert state(app, "repair-budget.json") == "" and state(app, "tasks/T2.strikes") in ("", "0")
    assert state(app, "tasks/T1.status") == "done" and state(app, "tasks/T2.status") in ("", "pending")
    assert "em" not in app.models.calls()


@pytest.mark.parametrize("fault,message", [(503, "HTTP 503"), (None, "dropped the connection")])
def test_a_model_server_fault_stops_the_build_and_the_next_one_goes_on(released, fault, message):  # noqa: F811
    app = released
    freeze_second(app)
    app.models.coder = {f: list(r) for f, r in {**GOOD, STORE: [fault]}.items()}
    stopped_on_store(app, message)
    assert "STOPPED [model] coder call failed" in runs(app, "--runs", "--feature", "v2")
    app.models.coder[STORE] = list(GOOD[STORE])
    ok(app.build())
    assert app.models.calls().count(PAGE) == 1 and app.models.calls().count(STORE) == 2


def test_a_container_fault_keeps_the_written_file_for_the_next_build(released):  # noqa: F811
    """The file was written and committed but never tested: test it, do not
    write it again. Two faults in a row change nothing."""
    app = released
    freeze_second(app)

    def podman_dies():
        app.podman_down.touch()
        return GOOD[STORE][0]
    app.models.coder = {f: list(r) for f, r in {**GOOD, STORE: [podman_dies]}.items()}
    for _ in range(2):
        stopped_on_store(app, "the test container could not run")
    assert "STOPPED [infrastructure] the test container" in runs(app, "--runs", "--feature", "v2")
    app.podman_down.unlink()
    built = ok(app.build())
    assert "was written before the test container failed — testing it now" in built.stdout
    assert app.models.calls().count(STORE) == 1 and app.subjects()[0].startswith("[success] spec v2")


def test_a_file_tested_after_a_container_fault_can_still_fail_its_coder(released):  # noqa: F811
    """The attempt is judged late, not forgiven."""
    app = released
    freeze_second(app)

    def podman_dies():
        app.podman_down.touch()
        return edit("return task;", "return [task];")
    app.models.coder = {f: list(r) for f, r in {**GOOD, STORE: [podman_dies]}.items()}
    stopped_on_store(app, "the test container could not run")
    app.podman_down.unlink()
    budgets = []

    def second_attempt():
        budgets.append(json.loads(state(app, "repair-budget.json")))
        return edit("return [task];", "return { task };")
    app.models.coder[STORE] = [second_attempt]
    ok(app.build())
    assert [len(b[STORE]) for b in budgets] == [1]


def test_a_new_specification_is_coded_not_just_tested(released):  # noqa: F811
    """The file waiting for its test was written to the older instructions. A
    repair note is not part of the plan entry, so the entry looks the same."""
    app = released
    freeze_second(app)

    def podman_dies():
        app.podman_down.touch()
        return GOOD[STORE][0]
    app.models.coder = {f: list(r) for f, r in {**GOOD, STORE: [podman_dies]}.items()}
    stopped_on_store(app, "the test container could not run")
    app.podman_down.unlink()
    entry = store_entry(app)
    app.stage(SECOND, {f: f"Change {f}." for f in SECOND}, DAG)
    delta = app.repo / "scripts/.approved/incoming/ERD-DELTA.md"
    delta.write_text(delta.read_text() + f"\nRepair strategy for `{STORE}`: Keep the returned object small.\n")
    ok(app.freeze())
    app.models.coder[STORE] = [edit("return { task };", "return { task }; // small")]
    built = ok(app.build())
    assert store_entry(app) == entry, "the case needs an unchanged plan entry"
    assert "testing it now" not in built.stdout and app.models.calls().count(STORE) == 2


def store_entry(app):
    tasks = json.loads((app.repo / "tasks/plan.json").read_text())["tasks"]
    return next(t for t in tasks if t["file"] == STORE)


def test_an_empty_reply_still_counts(released):  # noqa: F811
    app = released
    freeze_second(app)
    app.models.coder = {f: list(r) for f, r in {**GOOD, STORE: [""]}.items()}
    app.models.em = [STUCK] * 4
    assert app.build().returncode == 2
    assert len(json.loads(state(app, "repair-budget.json"))[STORE]) == 1
