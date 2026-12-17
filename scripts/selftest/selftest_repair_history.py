"""D-254 regression replay: Everything M2.1, same test across refreezes."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import repair_history as rh  # noqa: E402

OWNER = "src/static/sync-merge.js"
NODE = "tests/test_sync_merge.py::test_tombstone_prevents_accidental_resurrection[chromium]"
OTHER = "tests/test_fields.py::test_create[a|b]"


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rh.STATE.parent.mkdir()
    rh.APPROVED.mkdir(parents=True)


def step(v, failed=(), passed=(), mapped=(NODE,), deps=()):
    return rh.check(OWNER, v, mapped, deps, passed=passed, exhausted=failed)


def test_replay():
    for _ in range(4):
        assert not step(42, [NODE])
    assert not step(43)
    msg = step(43, [NODE])
    assert NODE in msg and "v42, v43" in msg and OWNER in msg
    assert step(44) and step(45) and step(46)
    assert not rh.check("src/static/sync-tombstone.js", 46, [NODE], [])
    assert not step(47, deps=["src/static/sync-tombstone.js"])
    assert not step(47, [NODE])
    assert not step(48, passed=[NODE])
    assert not rh.STATE.exists()


def test_missing_capped_test_does_not_mean_pass():
    assert not step(40, [NODE])
    assert not step(41, [OTHER], mapped=[NODE, OTHER])
    assert step(42, [NODE], mapped=[NODE, OTHER])
    assert not step(43, mapped=[NODE, OTHER, "tests/test_sync.py::test_create"])
    assert not step(44, [NODE])


def test_repair_note_must_change_and_be_frozen_for_owner():
    path = rh.APPROVED / "ERD-DELTA.md"
    line = f"Repair strategy for `{OWNER}`: repro with no edit, isolate reducer"
    path.write_text(line)
    assert not step(40, [NODE])
    assert step(41, [NODE])
    assert step(42)
    path.write_text(line.replace(OWNER, "src/other.js"))
    assert step(43)
    path.write_text(line + " and check timestamp")
    assert not step(44)


def test_shell_routes_stalled_repairs_to_tpm():
    Path("tasks").mkdir()
    Path(".cache").mkdir()
    script = (SCRIPTS / "orchestrate.sh").read_text()
    fn = script[script.index("repair_history() {"):script.index("# BEGIN D-113 affected helpers")]
    Path(".cache/test-report.json").write_text(json.dumps({
        "tests": [{"nodeid": OTHER, "outcome": "failed"}]}))
    for v in (40, 41):
        task = {"file": OWNER, "id": f"T{v}", "tests": [OTHER]}
        Path("tasks/plan.json").write_text(json.dumps({"tasks": [task]}))
        result = subprocess.run(["bash", "-eu", "-c", fn + """
PLANE_DIR=$1; file=$2; FROZEN_V=$3; id=T$3
package_escalation() { echo "bundle $1 $2 $3"; }
set_tstat() { echo "status $1 $2"; }
die() { echo "$1"; exit 3; }
repair_history exhausted evidence
""", "test", str(SCRIPTS.parent), OWNER, str(v)], capture_output=True, text=True)
        assert result.returncode == v - 40, result
    assert "bundle repair-strategy T41" in result.stdout
    assert "status T41 escalated" in result.stdout and OTHER in result.stdout
    assert script.index('repair_history exhausted') < script.index('echo "=== Task $id failed $strikes times -> EM consult')


def test_reject_symlink(tmp_path):
    rh.STATE.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError):
        step(41, [NODE])


@pytest.mark.parametrize("version,expected", [("42", "revised-input"), ("43", "original-input")])
def test_diagnosis_gets_the_actual_versioned_brief(version, expected):
    folder = Path(".pipeline-state/briefs")
    folder.mkdir()
    (folder / "T1").write_text("revised-input")
    (folder / "T1.spec_version").write_text("42")
    Path("tasks").mkdir()
    Path("tasks/plan.json").write_text(json.dumps({"tasks": [
        {"id": "T1", "file": OWNER, "brief": "original-input"}]}))
    Path("replies").mkdir()
    Path("replies/1").write_text(json.dumps({"verdict": "decomposition_wrong",
                                            "reason": "missing dependency"}))
    import os
    subprocess.run(["bash", str(SCRIPTS / "selftest/drive-consult.sh"),
                    str(Path.cwd()), "T1", "failed two attempts"],
                   check=True, env=dict(os.environ, FROZEN_V=version))
    prompt = Path("prompts/1").read_text()
    assert expected in prompt
    assert ("already attempted" in prompt) == (version == "42")


def test_verified_delivery_and_stale_prompt_rejection():
    delta = rh.APPROVED / "ERD-DELTA.md"
    delta.write_text(f"Repair strategy for `{OWNER}`: check both key arguments\n"
                     "Repair strategy for `src/other.js`: unrelated fix\n")
    Path("replies").mkdir()
    Path("replies/1").write_text(f"=== FILE: {OWNER} ===\nexport const x = 1;\n=== END FILE ===\n")
    result = subprocess.run(["bash", str(SCRIPTS / "selftest/drive-coder.sh"),
                             str(Path.cwd()), "T1", OWNER, "0"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    prompt = Path("prompts/1")
    body = prompt.read_text()
    assert "check both key arguments" in body and "unrelated fix" not in body
    inst = body[body.index("test brief"):].rstrip("\n").encode()
    rh.verify_prompt(OWNER, prompt, inst)
    delta.write_text(f"Repair strategy for `{OWNER}`: verify lifecycle instead\n")
    with pytest.raises(ValueError, match="stale"):
        rh.verify_prompt(OWNER, prompt, inst)
    delta.write_text(delta.read_text() * 2)
    with pytest.raises(ValueError, match="expected one"):
        rh.instructions(OWNER)
