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


def test_budget_survives_refreezes_new_ids_and_changed_failures():
    delta = rh.APPROVED / "ERD-DELTA.md"

    def try_call(version, message, feedback=""):
        brief = message + "\n\nWrite EXACTLY one file: " + OWNER
        if feedback:
            brief += "\n\nThe previous attempt failed with: " + feedback
        return rh.ticket(OWNER, version, brief)

    def fail(receipt):
        assert not rh.admission(OWNER, receipt)
        return rh.record_failure(OWNER, receipt)

    assert not fail(try_call(80, "fix exchange"))
    assert rh.admission(OWNER, try_call(81, "fix   exchange", "new error"))
    assert not fail(try_call(80, "fix exchange", "bad key"))
    assert rh.admission(OWNER, try_call(80, "fix exchange", "another error"))
    assert rh.admission(OWNER, try_call(81, "fix exchange"))
    delta.write_text(f"Repair strategy for `{OWNER}`: retain requester session")
    assert not fail(try_call(81, "fix exchange"))
    assert not fail(try_call(81, "fix exchange", "mismatch"))
    delta.write_text(f"Repair strategy for `{OWNER}`: align both peers")
    assert "diagnosis" in rh.admission(OWNER, try_call(82, "revised"))
    delta.write_text(delta.read_text() + f"\nRepair diagnosis for `{OWNER}`: try again")
    assert "diagnosis" in rh.admission(OWNER, try_call(82, "revised"))
    delta.write_text(delta.read_text().replace("try again", "SAS matches | wrong key field | round trip"))
    assert not fail(try_call(82, "revised"))
    assert "limit" in fail(try_call(82, "revised", "approval lost"))
    step(83, passed=[NODE], mapped=[OTHER])
    assert "limit" in rh.admission(OWNER, try_call(99, "entirely new brief"))
    assert not rh.admission("src/different.js", try_call(99, "different"))
    assert "wrong key" not in rh.BUDGET.read_text()


def test_a_progressing_file_gets_its_third_attempt_and_no_more():
    """D-302: D-210 granted this attempt and D-260 refused it, so it never ran."""
    def call(feedback="", version=80, text="write weather"):
        return rh.ticket(OWNER, version, text + "\n\nWrite EXACTLY one file: " + OWNER
                         + (f"\n\nThe previous attempt failed with: {feedback}" if feedback else ""))

    for receipt in (call(), call("three failed")):
        assert not rh.admission(OWNER, receipt)
        rh.record_failure(OWNER, receipt)
    third = call("two others failed")
    assert "Blocked repeated" in rh.admission(OWNER, third)
    assert not rh.admission(OWNER, third, progressed=True)
    assert "Blocked repeated" in rh.admission(OWNER, call("three failed"), progressed=True)
    assert "Blocked repeated" in rh.admission(OWNER, call("two others failed", version=81), progressed=True)
    rh.record_failure(OWNER, third)
    assert not rh.room(OWNER)
    assert "Blocked repeated" in rh.admission(OWNER, call("one failed"), progressed=True)


def test_exhausted_budget_blocks_dispatch_and_prefetch():
    for i in range(rh.LIMIT):
        rh.record_failure(OWNER, rh.ticket(OWNER, 40+i, f"revision {i}"))
    Path("replies").mkdir()
    Path("replies/1").write_text("must not be used")
    result = subprocess.run(["bash", str(SCRIPTS / "selftest/drive-coder.sh"),
                             str(Path.cwd()), "T99", OWNER, "0"], capture_output=True, text=True)
    assert "RC=1" in result.stdout and not Path(".calls").exists(), result
    assert not Path(".pipeline-state/tasks/T99.attempts").exists()
    # D-306: a phase left behind made the next freeze look like the coder's work.
    assert Path(".pipeline-state/phase").read_text().strip() == ""
    assert subprocess.run([sys.executable, str(SCRIPTS / "repair_history.py"),
                           "prefetch", OWNER, "90"]).returncode == 1


def test_no_repeat_with_no_change_or_alternating_instructions():
    first = rh.ticket(OWNER, 10, "original")
    rh.record_failure(OWNER, first)
    assert rh.admission(OWNER, first)
    other = rh.ticket(OWNER, 10, "EM override")
    assert not rh.admission(OWNER, other)
    rh.record_failure(OWNER, other)
    assert rh.admission(OWNER, rh.ticket(OWNER, 11, "original"))
    rh.BUDGET.write_text("not json")
    with pytest.raises(ValueError):
        rh.admission(OWNER, first)


def test_dispatch_replays_m34_without_clearing_latch_on_stale_prompt():
    """The v81/82 strategy was outside the verbatim brief, which stayed unchanged."""
    Path("tasks").mkdir()
    delta = rh.APPROVED / "ERD-DELTA.md"
    prompt = Path("coder.prompt")
    brief = b"align both devices"
    inst = brief + b"\nReply with ONLY edit blocks"
    cmd = [sys.executable, str(SCRIPTS / "repair_history.py")]

    def invoke(action, v, payload):
        return subprocess.run(cmd + [action, OWNER, str(v), str(prompt)],
                              input=payload, capture_output=True)

    def admit(v):
        return invoke("admit", v, inst + b"\0" + brief)

    for v in [80, 81]:
        assert bool(step(v, failed=[NODE])) == (v == 81)
    Path("tasks/plan.json").write_text(json.dumps({"tasks": [
        {"file": OWNER, "id": "T10", "tests": [NODE]}]}))
    delta.write_text(f"Repair strategy for `{OWNER}`: inspect exchange arguments")
    prompt.write_bytes(rh.instructions(OWNER).encode() + inst + b"\n")
    delta.write_text(f"Repair strategy for `{OWNER}`: trace approvals at both ends")
    blocked = admit(82)
    assert blocked.returncode and b"stale" in blocked.stderr
    assert rh.load()[OWNER][NODE]["versions"] == [80, 81]
    prompt.write_bytes(rh.instructions(OWNER).encode() + inst + b"\n")
    assert invoke("admit", 82, inst + b"\0different brief").returncode
    receipt = admit(82)
    assert receipt.returncode == 0 and json.loads(receipt.stdout)["version"] == 82
    assert invoke("failed", 82, receipt.stdout).returncode == 0
    assert not rh.STATE.exists()
    assert b"Blocked repeated" in admit(83).stdout
    assert len(rh.failures(OWNER)) == 1


def test_hierarchical_group_recovery_does_not_block_next_group_first_retry():
    """After group 1 fails once and recovers, group 2's first retry must be admitted."""
    def call(version, text, feedback=""):
        brief = text + "\n\nWrite EXACTLY one file: " + OWNER
        if feedback:
            brief += "\n\nThe previous attempt failed with: " + feedback
        return rh.ticket(OWNER, version, brief)

    # Group 1 fails once (rows=1) and recovers on retry (no second failure recorded).
    g1 = call(80, "group 1")
    assert not rh.admission(OWNER, g1)
    rh.record_failure(OWNER, g1)

    # Group 2 fails once (rows=2, even). Its first retry with fresh feedback must pass.
    g2 = call(80, "group 2")
    assert not rh.admission(OWNER, g2)
    rh.record_failure(OWNER, g2)
    g2_retry = call(80, "group 2", "edit outside region")
    assert not rh.admission(OWNER, g2_retry)

    # A/B/A alternation back to group 1 remains blocked.
    assert "Blocked repeated" in rh.admission(OWNER, call(80, "group 1", "fresh error"))

    # If group 2's retry also fails (rows=3), a second retry of group 2 is blocked.
    rh.record_failure(OWNER, g2_retry)
    assert "Blocked repeated" in rh.admission(OWNER, call(80, "group 2", "another error"))

