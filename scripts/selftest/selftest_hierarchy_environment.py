"""D2: a repeated transient_or_environmental EM verdict must not reopen the EM budget.

The verdict halts for the operator and spends no hierarchical EM intervention,
so recovery after a real environment repair stays possible. Without a count,
each operator re-run got a fresh EM consult and another operator halt; a
second such verdict for the same task now goes to the TPM instead.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hierarchy as h  # noqa: E402
import hierarchy_recovery as hr  # noqa: E402
import lifecycle  # noqa: E402


def test_environment_verdicts_are_counted_and_survive_reload(tmp_path: Path):
    state = tmp_path / "T1"
    state.write_text(json.dumps({"packet": {"file": "src/app.py", "regions": {"r": [1, 2]}, "changes": []},
                                 "em_interventions": 0}))
    assert hr.record_environment_verdict(state) == 1
    assert hr.record_environment_verdict(state) == 2
    reloaded = hr.load_state(state)
    assert reloaded["environment_verdicts"] == 2
    # The verdict spends no EM intervention: a real environment repair can still be followed by recovery.
    assert reloaded["em_interventions"] == 0 and hr.can_intervene(reloaded)


STUB = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

prompt = sys.stdin.read()
if prompt.strip() == "SMOKE_OK":
    print("SMOKE_OK")
    sys.exit(0)
role = sys.argv[1]
base = Path(os.environ["HOME"])
with (base / "calls.jsonl").open("a") as f:
    f.write(json.dumps({"role": role}) + "\n")
if role == "em":
    out = json.dumps({
        "verdict": "transient_or_environmental",
        "reason": "The test container reported a read-only temporary directory during collection.",
    })
elif "Set header base offset to three." in prompt:
    out = "<<<<<<< SEARCH\nBASE = 1\n=======\nBASE = 3\n>>>>>>> REPLACE\n"
elif "def compute(x):\n    return x\n" in prompt:
    out = "<<<<<<< SEARCH\ndef compute(x):\n    return x\n=======\ndef compute(x):\n    return x + 1\n>>>>>>> REPLACE\n"
else:
    out = "=== NO CHANGES ==="
meta = os.environ.get("SWBP_LLM_META_OUT")
if meta:
    Path(meta).write_text(f"model=stub-model\ncall_id=stub\nrole={role}\noutcome=ok\n")
print("llm-call: finish_reason=stop", file=sys.stderr)
sys.stdout.write(out)
"""


def test_second_environment_verdict_escalates_to_tpm_instead_of_halting_again(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(lifecycle, "Models", lambda: SimpleNamespace(port=12345))
    builder = lifecycle.make_builder(tmp_path)
    llm_call = builder / "scripts/llm-call.sh"
    llm_call.write_text(STUB)
    llm_call.chmod(0o755)
    lifecycle.commit_all(builder, "scripted environment stub")

    app = lifecycle.App(tmp_path / "run", builder).create()
    curl = app.root / "bin/curl"
    curl.write_text("#!/bin/sh\nexit 0\n")
    curl.chmod(0o755)
    (app.repo / "src").mkdir()
    (app.repo / "src/app.py").write_text("# header\nBASE = 1\n# gap\ndef compute(x):\n    return x\n")
    lifecycle.commit_all(app.repo, "baseline")
    monkeypatch.chdir(app.repo)

    criteria = "- AC-1: WHEN compute(4) is called, the app SHALL return 7."
    packet = {
        "file": "src/app.py",
        "chunk": "C1",
        "ac": [1],
        "regions": {"header": [1, 2], "body": [4, 5]},
        "changes": [
            {"id": "offset", "phase": 1, "region": "header", "ac": [1], "after": [],
             "instruction": "Set header base offset to three."},
            {"id": "add_offset", "phase": 2, "region": "body", "ac": [1], "after": ["offset"],
             "instruction": "Return the input plus the header base offset."},
        ],
    }
    app.stage(
        ["src/app.py"],
        {},
        pins={"tests/test_app.py::test_compute": "src/app.py"},
        tests={"test_app.py": "from src.app import compute\n\n\ndef test_compute():\n    assert compute(4) == 7\n"},
        criteria=criteria,
        prd="# PRD\n\n" + criteria + "\n",
        erd="# ERD\n\nAdds header offset.\n",
        entry_points=["src.app:compute"],
        routes=[],
        schemas=[],
        errors=[],
    )
    delta_file = Path("scripts/.approved/incoming/ERD-DELTA.md")
    delta_file.write_text(delta_file.read_text().split("## Coder briefs")[0] + h.render([packet]))
    assert app.freeze().returncode == 0

    def em_calls():
        log = app.root / "calls.jsonl"
        return sum(1 for ln in log.read_text().splitlines() if json.loads(ln)["role"] == "em") if log.is_file() else 0

    first = app.build()
    out1 = first.stdout + first.stderr
    assert first.returncode == 1, out1[-3000:]
    assert (app.repo / ".pipeline-state/operator-review/T1.md").is_file(), out1[-3000:]
    assert em_calls() == 1
    assert not (app.repo / ".pipeline-state/escalations/T1/bundle.md").exists()

    # The operator re-runs. The EM is consulted once more (real recovery stays
    # possible), but a second environment verdict goes to the TPM.
    second = app.build()
    out2 = second.stdout + second.stderr
    assert em_calls() == 2, out2[-3000:]
    bundle = app.repo / ".pipeline-state/escalations/T1/bundle.md"
    assert bundle.is_file(), out2[-3000:]
    assert "transient or environmental 2 times" in bundle.read_text()
    assert second.returncode == 2, out2[-3000:]
    state = json.loads((app.repo / ".pipeline-state/hierarchy-1/T1").read_text())
    assert state["environment_verdicts"] == 2
    assert state["stage"] == "tpm_escalated"
