"""D-295: the comparison of parallel test workers with a finished milestone."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import parallel_compare as pc  # noqa: E402

WHO = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
    return subprocess.run(["git", "-C", str(repo), *WHO, *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


STUB = '''#!/usr/bin/env bash
while [ $# -gt 0 ]; do case "$1" in --rw) shift 2 ;; --) shift; break ;; *) break ;; esac; done
[ "$1" != true ] || exit 0
export PYTHONPATH="$PWD:{plugins}"
exec {python} -m "$@"
'''


@pytest.fixture
def milestone(tmp_path, monkeypatch):
    """An app whose milestone was accepted with a full run, a builder, and a local 'VM'."""
    builder, app, vm = tmp_path / "builder", tmp_path / "app", tmp_path / "vm"
    for folder in (builder / "scripts", app / "tests", app / "scripts/.approved", app / ".measurement", vm):
        folder.mkdir(parents=True)
    for name in ("test-verdict.py", "parallel_compare.py"):
        shutil.copy(SCRIPTS / name, builder / "scripts")
    (builder / "scripts/sandbox-run.sh").write_text(STUB.format(plugins=SCRIPTS / "pytest_plugins", python=sys.executable))
    (builder / "scripts/sandbox-run.sh").chmod(0o755)
    ids = []
    for name in "abc":
        (app / f"tests/test_{name}.py").write_text(
            f"import pytest\n\n\n@pytest.mark.parametrize('n', ['x y', 'z'])\ndef test_{name}(n):\n    assert n\n")
        ids += [f"tests/test_{name}.py::test_{name}[{n}]" for n in ("x y", "z")]
    (app / "scripts/.approved/test-nodeids").write_text("\n".join(ids) + "\n")
    (app / ".gitignore").write_text(".cache/\n__pycache__/\n.measurement/\n")
    for repo in (builder, app):
        git(repo, "init", "-qb", "main")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "x")
    record = {"phase": "final", "scope": "full", "tested": git(app, "rev-parse", "HEAD"), "clean": True,
              "cases": pc.digest(sorted(ids)), "identity": {"builder": git(builder, "rev-parse", "HEAD"), "spec": "7"}}
    save_record(app, record)
    monkeypatch.setenv("SWBP_VM_FAKE_HOME", str(vm))
    # The "VM" is this machine: other self-tests' builds must not count as its builds.
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "pgrep").write_text("#!/bin/sh\nexit 1\n")
    (tools / "pgrep").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.setattr(pc, "HERE", builder / "scripts")
    return app, vm, record


def save_record(app: Path, record: dict) -> None:
    (app / ".measurement/readiness.json").write_text(json.dumps({"checksum": pc.digest(record), "record": record}))


def compare(app: Path, *extra: str, monkeypatch) -> int:
    monkeypatch.setattr(sys, "argv", ["parallel_compare.py", "run", "--app", str(app), "--workers", "2", *extra])
    return pc.main()


def rows(app: Path) -> list[dict]:
    path = app / ".git/swbp-speed/parallel-compare.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


def test_an_equal_run_agrees_and_leaves_the_app_and_the_vm_as_they_were(milestone, monkeypatch, capsys):
    app, vm, _ = milestone
    before = (git(app, "status", "--porcelain"), git(app, "rev-parse", "HEAD"), (app / ".measurement/readiness.json").read_bytes())
    assert compare(app, monkeypatch=monkeypatch) == 0
    [row] = rows(app)
    assert row["agrees"] and row["tests"] == 6 and row["many"]["workers"] == 2 and not row["differences"]
    assert "own result is unchanged" in capsys.readouterr().out
    assert before == (git(app, "status", "--porcelain"), git(app, "rev-parse", "HEAD"), (app / ".measurement/readiness.json").read_bytes())
    assert list((vm / "swbp-compare").iterdir()) == []


def test_a_test_that_fails_only_beside_others_is_a_disagreement(milestone, monkeypatch, capsys):
    """The parallel run has its own clone per worker: test_c sees test_a's file only with one worker."""
    app, _, record = milestone
    (app / "tests/test_a.py").write_text((app / "tests/test_a.py").read_text() + "    open('.cache/seen', 'w').close()\n")
    # test_c is the slowest, so it goes to the first worker: that one must not hold the one-worker run's files.
    (app / "tests/test_c.py").write_text("import os\nimport time\n" + (app / "tests/test_c.py").read_text()
                                         + "    time.sleep(0.5)\n    assert os.path.exists('.cache/seen')\n")
    git(app, "commit", "-qam", "order dependent")
    save_record(app, {**record, "tested": git(app, "rev-parse", "HEAD")})
    monkeypatch.setattr(pc, "partition", lambda *a: pytest.fail("runs in the VM's own process"))
    assert compare(app, "--workers", "3", monkeypatch=monkeypatch) == 0
    [row] = rows(app)
    assert not row["agrees"] and any("not_passed" in d for d in row["differences"])
    assert "DISAGREES" in capsys.readouterr().out


@pytest.mark.parametrize("change, why", [
    ({"scope": "scoped"}, "no finished full test run"), ({"phase": "observed"}, "no finished full test run")])
def test_only_a_finished_full_milestone_is_compared(milestone, monkeypatch, capsys, change, why):
    app, _, record = milestone
    save_record(app, {**record, **change})
    assert compare(app, monkeypatch=monkeypatch) == 1 and why in capsys.readouterr().err and rows(app) == []


def test_a_damaged_record_is_refused(milestone, monkeypatch, capsys):
    app, _, record = milestone
    (app / ".measurement/readiness.json").write_text(json.dumps({"checksum": "0", "record": record}))
    assert compare(app, monkeypatch=monkeypatch) == 1 and "damaged" in capsys.readouterr().err


def run_of(**change) -> dict:
    base = {"workers": 9, "seconds": 1, "missing": [], "unexpected": [], "duplicated": [], "not_passed": {}, "stopped": [],
            "bad_exit": [], "ids": ["a", "b"]}
    return {**base, **change}


@pytest.mark.parametrize("many", [
    {"missing": ["b"], "ids": ["a"]}, {"duplicated": ["a"]}, {"unexpected": ["c"], "ids": ["a", "b", "c"]},
    {"not_passed": {"a": "failed"}}, {"stopped": ["HUNG_TEST a"]}, {"bad_exit": [137]}])
def test_no_difference_is_ever_called_agreement(many):
    official = {"cases": pc.digest(["a", "b"]), "clean": True}
    assert pc.judge(official, {"one": run_of(), "many": run_of()}) == (True, [])
    agrees, why = pc.judge(official, {"one": run_of(), "many": run_of(**many)})
    assert not agrees and why
    # The same fault in both runs still contradicts a clean milestone.
    assert not pc.judge(official, {"one": run_of(**many), "many": run_of(**many)})[0]


def test_a_failure_on_record_must_be_found_by_both():
    official = {"cases": pc.digest(["a", "b"]), "clean": False}
    red = {"not_passed": {"a": "failed"}}
    assert pc.judge(official, {"one": run_of(**red), "many": run_of(**red)})[0]
    assert not pc.judge(official, {"one": run_of(**red), "many": run_of()})[0]


def test_files_stay_whole_and_no_worker_is_empty():
    assert pc.partition({"a": 5, "b": 3, "c": 3}, 2) == [["a"], ["b", "c"]]
    assert pc.partition({"a": 5}, 9) == [["a"]]


def test_nine_workers_are_refused_on_a_small_vm(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pc.os, "cpu_count", lambda: 4)
    monkeypatch.setattr(sys, "argv", ["x", "worker", "--work", str(tmp_path), "--rev", "x", "--workers", "9"])
    assert pc.main() == 0 and "need 16 processors" in json.loads(capsys.readouterr().out)["refused"]


def test_it_yields_to_a_real_build(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pc, "pipeline_active", lambda: True)
    monkeypatch.setattr(sys, "argv", ["x", "worker", "--work", str(tmp_path), "--rev", "x", "--workers", "2"])
    assert pc.main() == 0 and "goes first" in json.loads(capsys.readouterr().out)["refused"]


@pytest.mark.parametrize("name", ["orchestrate.sh", "refreeze.sh"])
def test_a_running_build_is_recognised(tmp_path, name):
    script = tmp_path / "scripts" / name
    script.parent.mkdir()
    script.write_text("echo up\nread -r wait\n")
    with subprocess.Popen(["bash", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as build:
        assert build.stdout and build.stdout.readline() == "up\n"
        try:
            assert pc.pipeline_active()
        finally:
            build.communicate("\n")


def test_the_trial_counts_milestones_once_and_only_in_the_trial_setup(milestone, monkeypatch, capsys):
    app = milestone[0]
    folder = app / ".git/swbp-speed"
    folder.mkdir()
    row = {"at": "t", "asked_workers": 9, "cpus": 16, "agrees": True, "one": {"seconds": 9}, "many": {"seconds": 1, "workers": 9}}
    many = [{**row, "spec": "1"}, {**row, "spec": "1"}, {**row, "spec": "2", "agrees": False}, {**row, "spec": "3", "cpus": 4}]
    (folder / "parallel-compare.jsonl").write_text("".join(json.dumps(r) + "\n" for r in many))
    monkeypatch.setattr(sys, "argv", ["x", "summary", "--app", str(app)])
    assert pc.main() == 0
    out = capsys.readouterr().out
    assert "2 of 5 milestones compared" in out and "disagreements: v2" in out and "stay on one worker" in out


def test_nothing_in_the_pipeline_uses_the_comparison():
    users = subprocess.run(["grep", "-rl", "parallel_compare", str(SCRIPTS), str(SCRIPTS.parent / ".githooks"),
                            "--include=*", "--exclude-dir=__pycache__"], capture_output=True, text=True).stdout.split()
    assert {Path(u).name for u in users} <= {"parallel_compare.py", Path(__file__).name, ".manifest-template"}
