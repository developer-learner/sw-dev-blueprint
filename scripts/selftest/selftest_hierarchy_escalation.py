"""Offline regression tests for intelligent EM escalation and stage-specific reasoning."""
from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hierarchy as h  # noqa: E402
import hierarchy_recovery as hr  # noqa: E402
import lifecycle  # noqa: E402
import llm_profiles as lp  # noqa: E402

_m_spec = importlib.util.spec_from_file_location("metrics_report", SCRIPTS / "metrics-report.py")
metrics_report = importlib.util.module_from_spec(_m_spec)
_m_spec.loader.exec_module(metrics_report)


def _sample_state(source_text: str) -> dict:
    packet = {
        "file": "src/demo.py",
        "sha256": h.digest(source_text.encode()),
        "chunk": "C1",
        "ac": [1],
        "regions": {"header": [1, 3], "worker": [5, 8]},
        "shared": {"ResultShape": "Result object has keys ok (bool) and value (int)."},
        "changes": [
            {
                "id": "init",
                "phase": 1,
                "region": "header",
                "ac": [1],
                "after": [],
                "instruction": "Track active count in header state.",
            },
            {
                "id": "compute",
                "phase": 2,
                "region": "worker",
                "ac": [1],
                "after": ["init"],
                "uses": ["ResultShape"],
                "instruction": "Compute and return ResultShape using the tracked count.",
            },
        ],
    }
    reply = h.deterministic_schedule(packet)
    return {
        "packet": packet,
        "reply": reply,
        "index": len(reply["groups"]) - 1,
        "attempted": True,
        "sha": packet["sha256"],
        "baseline_sha": packet["sha256"],
        "regions": {k: list(v) for k, v in packet["regions"].items()},
        "original_regions": {k: list(v) for k, v in packet["regions"].items()},
        "stage": "repair",
        "em_interventions": 0,
    }


SAMPLE_SOURCE = (
    "# header\n"
    "COUNT = 0\n"
    "LIMIT = 5\n"
    "# gap\n"
    "def run(x):\n"
    "    total = x\n"
    "    return {'ok': True, 'value': total}\n"
    "# end\n"
)


# ---------------------------------------------------------------------------
# 1. Stage-specific reasoning profiles & structured output modes
# ---------------------------------------------------------------------------

def test_stage_profile_resolution_and_backward_compatibility():
    profiles = {
        "legacy-model": {"temperature": 0.3, "max_output_tokens": 4096},
        "reasoning-model": {
            "temperature": 0.6,
            "max_output_tokens": 8192,
            "enable_thinking": False,
            "reasoning_effort": "none",
            "thinking_budget": 0,
            "extra_body": {"top_p": 0.95},
            "stages": {
                "coder_routine": {
                    "enable_thinking": False,
                    "reasoning_effort": "none",
                    "thinking_budget": 0,
                },
                "coder_repair": {
                    "enable_thinking": True,
                    "reasoning_effort": "high",
                    "thinking_budget": 8192,
                    "max_output_tokens": 12288,
                },
                "em_diagnosis": {
                    "enable_thinking": True,
                    "reasoning_effort": "high",
                    "thinking_budget": 8192,
                    "structured_output": "prompt",
                    "max_output_tokens": 12288,
                },
                "coder_corrective": {
                    "enable_thinking": True,
                    "reasoning_effort": "high",
                    "thinking_budget": 8192,
                    "max_output_tokens": 12288,
                    "extra_body": {"presence_penalty": 0.1},
                },
            },
        },
    }

    # Legacy non-reasoning model works identically without stages.
    eff, st = lp.resolve_profile(profiles, "legacy-model", role="coder", stage="coder_repair")
    assert st == {}
    body = lp.build_request_body(
        model="legacy-model", system="s", user="u", profile=eff, stage_override=st
    )
    assert body["temperature"] == 0.3
    assert body["enable_thinking"] is False
    assert "reasoning_effort" not in body
    assert "thinking_budget" not in body

    # Routine coder keeps thinking off while preserving temperature 0.6.
    eff_r, st_r = lp.resolve_profile(profiles, "reasoning-model", role="coder", stage="coder_routine")
    body_r = lp.build_request_body(
        model="reasoning-model", system="s", user="u", profile=eff_r, stage_override=st_r, env_max_output="4096"
    )
    assert body_r["temperature"] == 0.6
    assert body_r["enable_thinking"] is False
    assert body_r["reasoning_effort"] == "none"
    assert body_r["thinking_budget"] == 0
    assert body_r["max_tokens"] == 4096

    # Repair / corrective coder enables high thinking and preserves base params + deep-merged extra_body.
    eff_c, st_c = lp.resolve_profile(profiles, "reasoning-model", role="coder", stage="coder_corrective")
    body_c = lp.build_request_body(
        model="reasoning-model", system="s", user="u", profile=eff_c, stage_override=st_c, env_max_output="4096"
    )
    assert body_c["temperature"] == 0.6
    assert body_c["enable_thinking"] is True
    assert body_c["reasoning_effort"] == "high"
    assert body_c["thinking_budget"] == 8192
    assert body_c["max_tokens"] == 12288
    assert body_c["top_p"] == 0.95
    assert body_c["presence_penalty"] == 0.1

    # EM diagnosis selects prompt-enforced JSON when auto or profile="prompt".
    eff_e, st_e = lp.resolve_profile(profiles, "reasoning-model", role="em", stage="em_diagnosis")
    assert lp.resolve_structured_output_mode("schema.json", eff_e, cli_mode="auto") == "prompt"
    assert lp.resolve_structured_output_mode("schema.json", eff_r, cli_mode="auto") == "backend"
    assert lp.resolve_structured_output_mode("schema.json", eff_e, cli_mode="backend") == "backend"


def test_llm_call_records_reasoning_telemetry_without_private_text(tmp_path: Path):
    """llm-call.sh verifies reasoning tokens from backend usage and never persists reasoning_content."""
    stub_dir = tmp_path / "stub_pkg"
    stub_dir.mkdir()
    req_log = tmp_path / "captured_requests.jsonl"
    resp_queue = tmp_path / "responses.json"
    resp_queue.write_text(
        json.dumps(
            [
                {
                    "id": "call-1",
                    "model": "test-model",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": '{"verdict":"coder_error","reason":"ok"}',
                                "reasoning_content": "SECRET_PRIVATE_CHAIN_OF_THOUGHT_DO_NOT_SAVE",
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 250,
                        "total_tokens": 370,
                        "completion_tokens_details": {"reasoning_tokens": 180},
                    },
                },
                {
                    "id": "call-2",
                    "model": "test-model",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": '{"verdict":"coder_error","reason":"ok"}'},
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                },
            ]
        )
    )
    (stub_dir / "sitecustomize.py").write_text(
        "import io, json, os, urllib.request\n"
        "def _fake_urlopen(req, timeout=None):\n"
        "    with open(os.environ['SWBP_TEST_REQ_LOG'], 'a') as f:\n"
        "        f.write(req.data.decode() + '\\n')\n"
        "    qpath = os.environ['SWBP_TEST_RESP_Q']\n"
        "    items = json.load(open(qpath))\n"
        "    item = items.pop(0)\n"
        "    json.dump(items, open(qpath, 'w'))\n"
        "    class _Resp:\n"
        "        def __init__(self, b): self._buf = io.BytesIO(b)\n"
        "        def read(self, *a): return self._buf.read(*a)\n"
        "        def __enter__(self): return self\n"
        "        def __exit__(self, *a): return False\n"
        "    return _Resp(json.dumps(item).encode())\n"
        "urllib.request.urlopen = _fake_urlopen\n"
    )

    cfg_dir = tmp_path / ".config" / "sw-dev-blueprint"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "models.env").write_text("SWBP_EM_MODEL=test-model\nSWBP_CODER_MODEL=test-model\n")
    (cfg_dir / "model-profiles.toml").write_text(
        '[test-model]\n'
        'temperature = 0.6\n'
        'enable_thinking = false\n'
        '[test-model.stages.em_diagnosis]\n'
        'enable_thinking = true\n'
        'reasoning_effort = "high"\n'
        'thinking_budget = 8192\n'
    )
    sys_file = tmp_path / "sys.md"
    sys_file.write_text("You are EM.")
    schema_file = SCRIPTS / "schemas" / "hierarchy-diagnosis.schema.json"
    meta1 = tmp_path / "m1.meta"
    meta2 = tmp_path / "m2.meta"
    telem = tmp_path / "llm-telemetry.jsonl"

    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PYTHONPATH": str(stub_dir),
        "SWBP_TEST_REQ_LOG": str(req_log),
        "SWBP_TEST_RESP_Q": str(resp_queue),
        "SWBP_LLM_TELEMETRY_OUT": str(telem),
    }

    r1 = subprocess.run(
        [
            str(SCRIPTS / "llm-call.sh"),
            "em",
            str(sys_file),
            "--schema",
            str(schema_file),
            "--stage",
            "em_diagnosis",
            "--structured-output",
            "auto",
        ],
        input="diagnose",
        text=True,
        capture_output=True,
        env={**env, "SWBP_LLM_META_OUT": str(meta1)},
        check=True,
    )
    assert "coder_error" in r1.stdout

    subprocess.run(
        [
            str(SCRIPTS / "llm-call.sh"),
            "em",
            str(sys_file),
            "--schema",
            str(schema_file),
            "--stage",
            "em_diagnosis",
            "--structured-output",
            "backend",
        ],
        input="diagnose",
        text=True,
        capture_output=True,
        env={**env, "SWBP_LLM_META_OUT": str(meta2)},
        check=True,
    )

    captured_requests = [json.loads(ln) for ln in req_log.read_text().splitlines() if ln.strip()]
    assert "response_format" not in captured_requests[0]
    assert captured_requests[0]["enable_thinking"] is True
    assert captured_requests[0]["reasoning_effort"] == "high"
    assert captured_requests[0]["thinking_budget"] == 8192
    assert "response_format" in captured_requests[1]

    meta1_text = meta1.read_text()
    meta2_text = meta2.read_text()
    telem_text = telem.read_text()
    assert "SECRET_PRIVATE_CHAIN_OF_THOUGHT" not in meta1_text
    assert "SECRET_PRIVATE_CHAIN_OF_THOUGHT" not in telem_text
    assert "reasoning_tokens=180" in meta1_text
    assert "reasoning_verified=true" in meta1_text
    assert "structured_output_mode=prompt" in meta1_text
    assert "reasoning_verified=false" in meta2_text
    assert "structured_output_mode=backend" in meta2_text

    rows = [json.loads(line) for line in telem_text.splitlines() if line.strip()]
    assert rows[0]["stage"] == "em_diagnosis"
    assert rows[0]["reasoning_tokens"] == 180
    assert rows[0]["reasoning_verified"] is True
    assert rows[1]["reasoning_tokens"] is None
    assert rows[1]["reasoning_verified"] is False


# ---------------------------------------------------------------------------
# 2. EM prompt assembly, verdict handling & mechanical plan validation
# ---------------------------------------------------------------------------

def test_em_prompt_contains_required_grounding_and_json_schema():
    state = _sample_state(SAMPLE_SOURCE)
    prompt = hr.build_em_prompt(
        state,
        SAMPLE_SOURCE,
        "tests/test_demo.py::test_run FAILED: expected value 6, got 5",
        last_diff="-    total = x\n+    total = x + 0",
        test_excerpts="def test_run(): assert run(5)['value'] == 6",
        prompt_json=True,
    )
    assert "src/demo.py" in prompt
    assert "ResultShape" in prompt
    assert "`header`: lines 1..3" in prompt
    assert "`worker`: lines 5..8" in prompt
    assert "Track active count in header state." in prompt
    assert "Do NOT force `brief_wrong`" in prompt
    assert '"corrective_briefs"' in prompt


def test_validate_corrective_plan_accepts_valid_coder_error_and_blocks_violations():
    state = _sample_state(SAMPLE_SOURCE)

    good = {
        "verdict": "coder_error",
        "reason": "The worker ignores the tracked active count and returns only the input argument.",
        "code_quote": "total = x",
        "incomplete_obligations": ["init", "compute"],
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/demo.py",
                "region": "header",
                "brief": "Initialize and expose the tracked active count in the header state.",
                "completion_condition": "Header state tracks active count starting from one.",
            },
            {
                "id": "CB2",
                "file": "src/demo.py",
                "region": "worker",
                "brief": "Include the tracked active count when computing the returned ResultShape value.",
                "completion_condition": "Calling run combines the input argument with the tracked active count.",
                "contracts": ["ResultShape"],
            },
        ],
    }
    assert hr.validate_corrective_plan(good, state, SAMPLE_SOURCE) == []

    # Reject supplied implementation code in brief.
    supplied = copy.deepcopy(good)
    supplied["corrective_briefs"][0]["brief"] = (
        "Add this implementation:\n```python\nCOUNT = 1\ndef inc():\n    global COUNT\n    COUNT += 1\n    return COUNT\n```"
    )
    errs = hr.validate_corrective_plan(supplied, state, SAMPLE_SOURCE)
    assert any("supplied" in e or "authorship" in e for e in errs), errs

    # Reject out-of-scope file.
    bad_file = copy.deepcopy(good)
    bad_file["corrective_briefs"][0]["file"] = "src/other.py"
    assert any("outside approved target file" in e for e in hr.validate_corrective_plan(bad_file, state, SAMPLE_SOURCE))

    # Reject unapproved region.
    bad_region = copy.deepcopy(good)
    bad_region["corrective_briefs"][0]["region"] = "gap"
    assert any("not an approved region" in e for e in hr.validate_corrective_plan(bad_region, state, SAMPLE_SOURCE))

    # Reject unknown contract reference.
    bad_contract = copy.deepcopy(good)
    bad_contract["corrective_briefs"][1]["contracts"] = ["InventedContract"]
    assert any("unknown contract" in e for e in hr.validate_corrective_plan(bad_contract, state, SAMPLE_SOURCE))

    # Reject attempt to modify frozen tests/contracts.
    mutate_tests = copy.deepcopy(good)
    mutate_tests["corrective_briefs"][0]["brief"] = "Modify the frozen acceptance tests to expect the old total."
    assert any("frozen contracts, requirements, or tests" in e for e in hr.validate_corrective_plan(mutate_tests, state, SAMPLE_SOURCE))

    # Reject fabricated code_quote not in current source.
    bad_quote = copy.deepcopy(good)
    bad_quote["code_quote"] = "nonexistent_symbol = 999"
    assert any("code_quote" in e for e in hr.validate_corrective_plan(bad_quote, state, SAMPLE_SOURCE))

    # Non-actionable architectural conflict escalates cleanly without corrective_briefs.
    arch_conflict = {
        "verdict": "contract_or_test_wrong",
        "reason": "Frozen ResultShape requires int value, but acceptance test asserts string.",
    }
    assert hr.validate_corrective_plan(arch_conflict, state, SAMPLE_SOURCE) == []

    # Non-actionable verdict with corrective_briefs is rejected.
    arch_with_briefs = {**arch_conflict, "corrective_briefs": good["corrective_briefs"]}
    assert any("must not include corrective_briefs" in e for e in hr.validate_corrective_plan(arch_with_briefs, state, SAMPLE_SOURCE))

    # Decomposition escalation to TPM is allowed cleanly.
    decomp_esc = {
        "verdict": "decomposition_wrong",
        "reason": "Required state ownership spans another file not in this task.",
        "escalate_to_tpm": True,
    }
    assert hr.validate_corrective_plan(decomp_esc, state, SAMPLE_SOURCE) == []


# ---------------------------------------------------------------------------
# 3. Sequential corrective execution, immutable region bounds, NO CHANGES, resume
# ---------------------------------------------------------------------------

def test_sequential_corrective_execution_no_changes_and_immutable_regions(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    target = tmp_path / "src" / "demo.py"
    target.write_text(SAMPLE_SOURCE)

    state_path = tmp_path / "T1"
    state = _sample_state(SAMPLE_SOURCE)
    hr.save_state(state_path, state)

    diag = {
        "verdict": "coder_error",
        "reason": "Header count is not initialized to 1 and worker does not add it.",
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/demo.py",
                "region": "header",
                "brief": "Initialize header count to one and add a helper comment.",
                "completion_condition": "Header count starts at one.",
            },
            {
                "id": "CB2",
                "file": "src/demo.py",
                "region": "worker",
                "brief": "Ensure worker includes header count if not already present.",
                "completion_condition": "Worker includes header count.",
                "contracts": ["ResultShape"],
            },
        ],
    }

    started = hr.start_corrective_plan(state_path, diag)
    assert started["stage"] == "corrective"
    assert started["em_interventions"] == 1
    assert hr.can_intervene(started, limit=1) is False

    before_1 = target.read_bytes()
    after_1 = (
        "# header\n"
        "# tracked\n"
        "COUNT = 1\n"
        "LIMIT = 5\n"
        "# gap\n"
        "def run(x):\n"
        "    total = x\n"
        "    return {'ok': True, 'value': total}\n"
        "# end\n"
    ).encode()
    target.write_bytes(after_1)

    res1 = hr.check_corrective_edit(state_path, "src/demo.py", before_bytes=before_1, attempt=3)
    assert res1 == "more"
    state_path.with_suffix(".next").replace(state_path)

    mid = hr.load_state(state_path)
    assert mid["corrective_index"] == 1
    assert mid["regions"]["header"] == [1, 4]
    assert mid["regions"]["worker"] == [6, 9]
    assert mid["original_regions"] == {"header": [1, 3], "worker": [5, 8]}
    assert mid["packet"]["regions"] == {"header": [1, 3], "worker": [5, 8]}

    b2_text = hr.format_corrective_brief_text(mid, mid["corrective_plan"]["corrective_briefs"][mid["corrective_index"]])
    assert "CB2" in b2_text
    assert "lines 6 through 9" in b2_text
    assert "ResultShape" in b2_text
    assert "=== NO CHANGES ===" in b2_text

    # Edit outside assigned region is rejected.
    bad_edit = after_1.replace(b"# gap\n", b"# hacked gap\n")
    target.write_bytes(bad_edit)
    with pytest.raises(ValueError, match="outside repair regions"):
        hr.check_corrective_edit(state_path, "src/demo.py", before_bytes=after_1, attempt=4)

    # Legitimate === NO CHANGES === is allowed and transitions to acceptance.
    target.write_bytes(after_1)
    res2 = hr.check_corrective_edit(state_path, "src/demo.py", before_bytes=after_1, attempt=5)
    assert res2 == "final"
    state_path.with_suffix(".next").replace(state_path)

    final_state = hr.load_state(state_path)
    assert final_state["stage"] == "acceptance"
    assert final_state["corrective_index"] == 2
    assert [r["status"] for r in final_state["corrective_results"]] == ["applied", "no_changes"]

    summary = hr.format_recovery_summary(state_path)
    assert "1/1" in summary
    assert "1 applied, 1 no_changes, 0 failed" in summary


# ---------------------------------------------------------------------------
# 4. Telemetry & metrics-report.py aggregation
# ---------------------------------------------------------------------------

def test_metrics_report_stage_usage_and_recovery_stats(tmp_path: Path):
    meas = tmp_path / ".measurement"
    meas.mkdir()
    calls = [
        {
            "ts": "2026-12-31T10:00:00Z",
            "role": "coder",
            "stage": "coder_routine",
            "requested_model": "m1",
            "model": "m1",
            "outcome": "ok",
            "latency_ms": 6000,
            "total_tokens": 500,
            "completion_tokens": 100,
            "requested_enable_thinking": False,
            "reasoning_verified": False,
        },
        {
            "ts": "2026-12-31T10:01:00Z",
            "role": "coder",
            "stage": "coder_repair",
            "requested_model": "m1",
            "model": "m1",
            "outcome": "ok",
            "latency_ms": 12000,
            "total_tokens": 1200,
            "completion_tokens": 400,
            "reasoning_tokens": 300,
            "requested_enable_thinking": True,
            "reasoning_verified": True,
        },
        {
            "ts": "2026-12-31T10:02:00Z",
            "role": "em",
            "stage": "em_diagnosis",
            "requested_model": "m2",
            "model": "m2",
            "outcome": "ok",
            "latency_ms": 18000,
            "total_tokens": 2000,
            "completion_tokens": 900,
            "reasoning_tokens": 700,
            "structured_output_mode": "prompt",
            "requested_enable_thinking": True,
            "reasoning_verified": True,
        },
        {
            "ts": "2026-12-31T10:03:00Z",
            "role": "coder",
            "stage": "coder_corrective",
            "requested_model": "m1",
            "model": "m1",
            "outcome": "ok",
            "latency_ms": 12000,
            "total_tokens": 1500,
            "completion_tokens": 600,
            "reasoning_tokens": 450,
            "requested_enable_thinking": True,
            "reasoning_verified": True,
        },
    ]
    (meas / "llm-telemetry.jsonl").write_text("\n".join(json.dumps(c) for c in calls) + "\n")

    usage = metrics_report.model_usage(meas, "2026-12-31T09:00:00+00:00")
    assert {(u["role"], u["model"]): u["calls"] for u in usage} == {("coder", "m1"): 3, ("em", "m2"): 1}

    stages = {s["stage"]: s for s in metrics_report.stage_usage(meas, "2026-12-31T09:00:00+00:00")}
    assert stages["coder_routine"]["reasoning_tokens"] == 0
    assert stages["coder_routine"]["reasoning_verified_calls"] == 0
    assert stages["coder_repair"]["reasoning_tokens"] == 300
    assert stages["em_diagnosis"]["reasoning_tokens"] == 700
    assert stages["coder_corrective"]["reasoning_tokens"] == 450

    hdir = tmp_path / ".pipeline-state" / "hierarchy-1"
    hdir.mkdir(parents=True)
    (hdir / "T1").write_text(
        json.dumps(
            {
                "em_interventions": 1,
                "recovery_history": [{"intervention": 1, "briefs_issued": 3, "outcome": "succeeded"}],
                "corrective_results": [
                    {"id": "CB1", "status": "applied"},
                    {"id": "CB2", "status": "no_changes"},
                    {"id": "CB3", "status": "applied"},
                ],
            }
        )
    )
    (hdir / "T2").write_text(
        json.dumps(
            {
                "em_interventions": 1,
                "recovery_history": [{"intervention": 1, "briefs_issued": 1, "outcome": "caps-exhausted"}],
                "corrective_results": [{"id": "CB1", "status": "failed"}],
            }
        )
    )
    rec = metrics_report.hierarchy_recovery_stats(tmp_path, spec=1)
    assert rec == {
        "interventions": 2,
        "briefs_issued": 4,
        "briefs_applied": 2,
        "briefs_no_changes": 1,
        "briefs_failed": 1,
        "recoveries_succeeded": 1,
        "recoveries_failed": 1,
        "tpm_escalations": 1,
    }


# ---------------------------------------------------------------------------
# 5. End-to-end orchestrate.sh offline hierarchical EM escalation & recovery
# ---------------------------------------------------------------------------

E2E_STUB = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

prompt = sys.stdin.read()
if prompt.strip() == "SMOKE_OK":
    print("SMOKE_OK")
    sys.exit(0)

role = sys.argv[1]
stage = ""
structured = ""
args = sys.argv[3:]
i = 0
while i < len(args):
    if args[i] == "--stage" and i + 1 < len(args):
        stage = args[i + 1]; i += 2
    elif args[i] == "--structured-output" and i + 1 < len(args):
        structured = args[i + 1]; i += 2
    else:
        i += 2

base = Path(os.environ["HOME"])
log_file = base / "calls.jsonl"
with log_file.open("a") as f:
    f.write(json.dumps({"role": role, "stage": stage, "structured": structured}) + "\n")

mode_file = base / "e2e_mode"
mode = mode_file.read_text().strip() if mode_file.is_file() else "recover"

if role == "em":
    if mode in ("corrective_fails", "corrective_no_changes"):
        # D2 faults: the EM's plan runs, but it does not make the test pass.
        out = json.dumps({
            "verdict": "coder_error",
            "reason": "compute still adds a literal constant instead of using header BASE.",
            "code_quote": "return x + 2",
            "incomplete_obligations": ["add_offset"],
            "corrective_briefs": [{
                "id": "CB1",
                "file": "src/app.py",
                "region": "header",
                "brief": "Ensure the header base offset matches the acceptance criterion.",
                "completion_condition": "Header base offset matches the acceptance criterion.",
            }],
        })
    elif mode == "tpm_escalate":
        out = json.dumps({
            "verdict": "contract_or_test_wrong",
            "reason": "Acceptance test expects 7 while frozen contract requires 5.",
        })
    else:
        out = json.dumps({
            "verdict": "coder_error",
            "reason": "compute still adds a literal constant instead of using header BASE.",
            "code_quote": "return x + 2",
            "incomplete_obligations": ["add_offset"],
            "corrective_briefs": [
                {
                    "id": "CB1",
                    "file": "src/app.py",
                    "region": "header",
                    "brief": "Ensure the header base offset is three.",
                    "completion_condition": "Header base offset equals three.",
                },
                {
                    "id": "CB2",
                    "file": "src/app.py",
                    "region": "body",
                    "brief": "Add the header base offset to the input in compute.",
                    "completion_condition": "compute returns input plus header base offset.",
                },
            ],
        })
elif "EM corrective brief CB1" in prompt and mode == "corrective_fails":
    out = (
        "<<<<<<< SEARCH\n"
        "BASE = 3\n"
        "=======\n"
        "BASE = 4\n"
        ">>>>>>> REPLACE\n"
    )
elif "EM corrective brief CB1" in prompt:
    out = "=== NO CHANGES ==="
elif "EM corrective brief CB2" in prompt:
    out = (
        "<<<<<<< SEARCH\n"
        "def compute(x):\n"
        "    return x + 2\n"
        "=======\n"
        "def compute(x):\n"
        "    return x + BASE\n"
        ">>>>>>> REPLACE\n"
    )
elif "Set header base offset to three." in prompt:
    out = (
        "<<<<<<< SEARCH\n"
        "BASE = 1\n"
        "=======\n"
        "BASE = 3\n"
        ">>>>>>> REPLACE\n"
    )
elif "Return the input plus the header base offset." in prompt and "All groups for" not in prompt:
    out = (
        "<<<<<<< SEARCH\n"
        "def compute(x):\n"
        "    return x\n"
        "=======\n"
        "def compute(x):\n"
        "    return x + 1\n"
        ">>>>>>> REPLACE\n"
    )
else:
    # Ordinary repair still fails so strikes exhaust and EM escalation triggers.
    out = (
        "<<<<<<< SEARCH\n"
        "def compute(x):\n"
        "    return x + 1\n"
        "=======\n"
        "def compute(x):\n"
        "    return x + 2\n"
        ">>>>>>> REPLACE\n"
    )

meta = os.environ.get("SWBP_LLM_META_OUT")
if meta:
    Path(meta).write_text(f"model=stub-model\ncall_id=stub\nrole={role}\nstage={stage}\noutcome=ok\n")
print("llm-call: finish_reason=stop", file=sys.stderr)
sys.stdout.write(out)
"""


@pytest.mark.parametrize("mode", ["recover", "tpm_escalate", "corrective_fails", "corrective_no_changes"])
def test_orchestrate_hierarchical_em_escalation_e2e(tmp_path: Path, monkeypatch, mode: str):
    monkeypatch.setattr(lifecycle, "Models", lambda: SimpleNamespace(port=12345))
    builder = lifecycle.make_builder(tmp_path)
    llm_call = builder / "scripts/llm-call.sh"
    llm_call.write_text(E2E_STUB)
    llm_call.chmod(0o755)
    lifecycle.commit_all(builder, "scripted escalation stub")

    app = lifecycle.App(tmp_path / "run", builder).create()
    curl = app.root / "bin/curl"
    curl.write_text("#!/bin/sh\nexit 0\n")
    curl.chmod(0o755)
    (app.repo / "src").mkdir()
    (app.repo / "src/app.py").write_text(
        "# header\nBASE = 1\n# gap\ndef compute(x):\n    return x\n"
    )
    lifecycle.commit_all(app.repo, "baseline")
    monkeypatch.chdir(app.repo)

    criteria = "- AC-1: WHEN compute(4) is called, the app SHALL return 7."
    packet = {
        "file": "src/app.py",
        "chunk": "C1",
        "ac": [1],
        "regions": {"header": [1, 2], "body": [4, 5]},
        "changes": [
            {
                "id": "offset",
                "phase": 1,
                "region": "header",
                "ac": [1],
                "after": [],
                "instruction": "Set header base offset to three.",
            },
            {
                "id": "add_offset",
                "phase": 2,
                "region": "body",
                "ac": [1],
                "after": ["offset"],
                "instruction": "Return the input plus the header base offset.",
            },
        ],
    }
    app.stage(
        ["src/app.py"],
        {},
        pins={"tests/test_app.py::test_compute": "src/app.py"},
        tests={
            "test_app.py": "from src.app import compute\n\n\ndef test_compute():\n    assert compute(4) == 7\n"
        },
        criteria=criteria,
        prd="# PRD\n\n" + criteria + "\n",
        erd="# ERD\n\nAdds header offset.\n",
        entry_points=["src.app:compute"],
        routes=[],
        schemas=[],
        errors=[],
    )
    delta_file = Path("scripts/.approved/incoming/ERD-DELTA.md")
    delta_file.write_text(
        delta_file.read_text().split("## Coder briefs")[0] + h.render([packet])
    )
    assert app.freeze().returncode == 0

    (app.root / "e2e_mode").write_text(mode)
    res = app.build()

    call_log = app.root / "calls.jsonl"
    assert call_log.is_file(), res.stdout[-2500:] + res.stderr[-1500:]
    calls = [json.loads(ln) for ln in call_log.read_text().splitlines() if ln.strip()]
    stages = [c["stage"] for c in calls]
    em_calls = [c for c in calls if c["role"] == "em"]

    assert "coder_routine" in stages
    assert "coder_repair" in stages
    assert "em_diagnosis" in stages
    assert len(em_calls) == 1
    assert em_calls[0]["structured"] == "auto"

    if mode == "recover":
        assert res.returncode == 0, res.stdout[-3000:] + res.stderr[-2000:]
        assert "coder_corrective" in stages
        assert stages.count("coder_corrective") == 2
        assert "return x + BASE" in (app.repo / "src/app.py").read_text()
    elif mode in ("corrective_fails", "corrective_no_changes"):
        # D2: a corrective plan that does not fix the test must end in one TPM
        # escalation: no second EM call, no unbounded corrective retries and no
        # false PASS from NO CHANGES.
        out = res.stdout + res.stderr
        assert res.returncode != 0, out[-3000:]
        assert "task T1: PASS" not in out
        assert 1 <= stages.count("coder_corrective") <= 2, stages
        assert len(stages) <= 12, stages
        assert "compute(4) == 7" in (app.repo / "tests/test_app.py").read_text()
        assert (app.repo / ".pipeline-state/escalations/T1/bundle.md").is_file(), out[-3000:]
    else:
        assert res.returncode != 0
        assert "coder_corrective" not in stages
        bundle = app.repo / ".pipeline-state/escalations/T1/bundle.md"
        assert bundle.is_file()
        bundle_text = bundle.read_text()
        assert "contract_or_test_wrong" in bundle_text
        assert "Hierarchical EM recovery summary" in bundle_text


# ---------------------------------------------------------------------------
# 6. Regression tests for review findings (8189685)
# ---------------------------------------------------------------------------

def test_stage_reasoning_overrides_base_extra_body_and_telemetry_matches_payload(tmp_path: Path):
    """Stage reasoning overrides must beat inherited base extra_body in payload and telemetry."""
    profiles = {
        "muse-like": {
            "temperature": 0.6,
            "enable_thinking": False,
            "extra_body": {
                "reasoning_effort": "none",
                "thinking_budget": 0,
                "top_p": 0.95,
            },
            "stages": {
                "em_diagnosis": {
                    "enable_thinking": True,
                    "reasoning_effort": "high",
                    "thinking_budget": 8192,
                },
            },
        }
    }

    # Unit check: stage override beats base extra_body while preserving non-reasoning extra_body keys.
    eff, st = lp.resolve_profile(profiles, "muse-like", role="em", stage="em_diagnosis")
    body = lp.build_request_body(
        model="muse-like", system="s", user="u", profile=eff, stage_override=st
    )
    assert body["enable_thinking"] is True
    assert body["reasoning_effort"] == "high"
    assert body["thinking_budget"] == 8192
    assert body["top_p"] == 0.95
    assert lp.extract_requested_reasoning(body) == (True, "high", 8192)
    assert lp.resolve_structured_output_mode(
        "schema.json", eff, stage_override=st, cli_mode="auto"
    ) == "prompt"

    # Unit check: without stage override, base extra_body values are reflected accurately.
    eff_base, st_base = lp.resolve_profile(profiles, "muse-like", role="coder", stage="coder_routine")
    body_base = lp.build_request_body(
        model="muse-like", system="s", user="u", profile=eff_base, stage_override=st_base
    )
    assert body_base["enable_thinking"] is False
    assert body_base["reasoning_effort"] == "none"
    assert body_base["thinking_budget"] == 0
    assert lp.extract_requested_reasoning(body_base) == (False, "none", 0)

    # End-to-end llm-call.sh check: outgoing HTTP JSON, .meta, and llm-telemetry.jsonl all match.
    stub_dir = tmp_path / "stub_pkg"
    stub_dir.mkdir()
    req_log = tmp_path / "captured_requests.jsonl"
    resp_queue = tmp_path / "responses.json"
    resp_queue.write_text(
        json.dumps(
            [
                {
                    "id": "call-override",
                    "model": "muse-like",
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"verdict":"coder_error","reason":"ok"}'}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 40, "total_tokens": 90},
                },
                {
                    "id": "call-base",
                    "model": "muse-like",
                    "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                },
            ]
        )
    )
    (stub_dir / "sitecustomize.py").write_text(
        "import io, json, os, urllib.request\n"
        "def _fake_urlopen(req, timeout=None):\n"
        "    with open(os.environ['SWBP_TEST_REQ_LOG'], 'a') as f:\n"
        "        f.write(req.data.decode() + '\\n')\n"
        "    qpath = os.environ['SWBP_TEST_RESP_Q']\n"
        "    items = json.load(open(qpath))\n"
        "    item = items.pop(0)\n"
        "    json.dump(items, open(qpath, 'w'))\n"
        "    class _Resp:\n"
        "        def __init__(self, b): self._buf = io.BytesIO(b)\n"
        "        def read(self, *a): return self._buf.read(*a)\n"
        "        def __enter__(self): return self\n"
        "        def __exit__(self, *a): return False\n"
        "    return _Resp(json.dumps(item).encode())\n"
        "urllib.request.urlopen = _fake_urlopen\n"
    )
    cfg_dir = tmp_path / ".config" / "sw-dev-blueprint"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "models.env").write_text("SWBP_EM_MODEL=muse-like\nSWBP_CODER_MODEL=muse-like\n")
    (cfg_dir / "model-profiles.toml").write_text(
        '[muse-like]\n'
        'temperature = 0.6\n'
        'enable_thinking = false\n'
        '[muse-like.extra_body]\n'
        'reasoning_effort = "none"\n'
        'thinking_budget = 0\n'
        'top_p = 0.95\n'
        '[muse-like.stages.em_diagnosis]\n'
        'enable_thinking = true\n'
        'reasoning_effort = "high"\n'
        'thinking_budget = 8192\n'
    )
    sys_file = tmp_path / "sys.md"
    sys_file.write_text("System")
    meta1 = tmp_path / "m1.meta"
    meta2 = tmp_path / "m2.meta"
    telem = tmp_path / "llm-telemetry.jsonl"
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PYTHONPATH": str(stub_dir),
        "SWBP_TEST_REQ_LOG": str(req_log),
        "SWBP_TEST_RESP_Q": str(resp_queue),
        "SWBP_LLM_TELEMETRY_OUT": str(telem),
    }

    subprocess.run(
        [
            str(SCRIPTS / "llm-call.sh"),
            "em",
            str(sys_file),
            "--schema",
            str(SCRIPTS / "schemas" / "hierarchy-diagnosis.schema.json"),
            "--stage",
            "em_diagnosis",
            "--structured-output",
            "auto",
        ],
        input="diagnose",
        text=True,
        capture_output=True,
        env={**env, "SWBP_LLM_META_OUT": str(meta1)},
        check=True,
    )
    subprocess.run(
        [str(SCRIPTS / "llm-call.sh"), "coder", str(sys_file), "--stage", "coder_routine"],
        input="code",
        text=True,
        capture_output=True,
        env={**env, "SWBP_LLM_META_OUT": str(meta2)},
        check=True,
    )

    reqs = [json.loads(ln) for ln in req_log.read_text().splitlines() if ln.strip()]
    assert reqs[0]["enable_thinking"] is True
    assert reqs[0]["reasoning_effort"] == "high"
    assert reqs[0]["thinking_budget"] == 8192
    assert reqs[0]["top_p"] == 0.95
    assert "response_format" not in reqs[0]

    assert reqs[1]["enable_thinking"] is False
    assert reqs[1]["reasoning_effort"] == "none"
    assert reqs[1]["thinking_budget"] == 0

    m1 = meta1.read_text()
    assert "requested_enable_thinking=true" in m1
    assert "requested_reasoning_effort=high" in m1
    assert "requested_thinking_budget=8192" in m1

    m2 = meta2.read_text()
    assert "requested_enable_thinking=false" in m2
    assert "requested_reasoning_effort=none" in m2
    assert "requested_thinking_budget=0" in m2

    rows = [json.loads(ln) for ln in telem.read_text().splitlines() if ln.strip()]
    assert rows[0]["requested_enable_thinking"] is True
    assert rows[0]["requested_reasoning_effort"] == "high"
    assert rows[0]["requested_thinking_budget"] == 8192
    assert rows[1]["requested_enable_thinking"] is False
    assert rows[1]["requested_reasoning_effort"] == "none"
    assert rows[1]["requested_thinking_budget"] == 0


def test_recovery_cannot_skip_unfinished_original_groups(tmp_path: Path, monkeypatch):
    """Finishing corrective briefs when group index < last group must resume coding, not enter acceptance."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    target = tmp_path / "src" / "demo.py"
    target.write_text(SAMPLE_SOURCE)

    state = _sample_state(SAMPLE_SOURCE)
    assert len(state["reply"]["groups"]) == 2
    state["index"] = 0
    state["attempted"] = False
    state["stage"] = "coding"

    state_path = tmp_path / "T1"
    hr.save_state(state_path, state)

    diag = {
        "verdict": "coder_error",
        "reason": "Header count needs verification before continuing.",
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/demo.py",
                "region": "header",
                "brief": "Verify header state tracks active count.",
                "completion_condition": "Header tracks active count.",
            }
        ],
    }
    hr.start_corrective_plan(state_path, diag)

    # Corrective brief returns === NO CHANGES === while group 1 of 2 has never run.
    res = hr.check_corrective_edit(
        state_path, "src/demo.py", before_bytes=SAMPLE_SOURCE.encode(), attempt=2
    )
    assert res == "more"
    state_path.with_suffix(".next").replace(state_path)

    after = hr.load_state(state_path)
    assert after["stage"] == "coding"
    assert after["index"] == 0
    assert after["attempted"] is False

    # hierarchy.step("accepted") must reject entering acceptance while groups remain unfinished.
    with pytest.raises(ValueError, match="incomplete file cannot enter acceptance"):
        h.step("accepted", state_path, "src/demo.py")

    # Even if stage were forced to "acceptance", hierarchy.step("accepted") still refuses.
    after["stage"] = "acceptance"
    hr.save_state(state_path, after)
    with pytest.raises(ValueError, match="incomplete file cannot enter acceptance"):
        h.step("accepted", state_path, "src/demo.py")


def test_corrective_brief_renders_frozen_contracts_not_empty_section(tmp_path: Path, monkeypatch):
    """Valid frozen contract references must render their definitions rather than an empty section."""
    state = _sample_state(SAMPLE_SOURCE)
    frozen = {"FrozenRoute": "method=GET; path=/api/items; status=200"}
    diag = {
        "verdict": "coder_error",
        "reason": "Worker response does not honor FrozenRoute.",
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/demo.py",
                "region": "worker",
                "brief": "Ensure worker response conforms to the FrozenRoute contract.",
                "completion_condition": "Worker output satisfies FrozenRoute.",
                "contracts": ["FrozenRoute"],
            }
        ],
    }
    assert hr.validate_corrective_plan(diag, state, SAMPLE_SOURCE, frozen_contracts=frozen) == []

    # Direct frozen_contracts argument renders full contract text.
    rendered = hr.format_corrective_brief_text(
        state, diag["corrective_briefs"][0], frozen_contracts=frozen
    )
    assert "Shared contracts:\n- FrozenRoute: method=GET; path=/api/items; status=200" in rendered

    # Lazy resolution via SWBP_ACTIVE_CONTRACTS also renders full contract text.
    contracts_json = tmp_path / "contracts.json"
    contracts_json.write_text(
        json.dumps(
            {
                "routes": [
                    {"id": "FrozenRoute", "method": "GET", "path": "/api/items", "status": 200}
                ]
            }
        )
    )
    monkeypatch.setenv("SWBP_ACTIVE_CONTRACTS", str(contracts_json))
    rendered_lazy = hr.format_corrective_brief_text(state, diag["corrective_briefs"][0])
    assert "Shared contracts:\n- FrozenRoute: " in rendered_lazy
    assert "/api/items" in rendered_lazy


def test_corrective_brief_id_rejects_code_smuggling():
    """Corrective brief IDs must be restricted to simple identifiers to block code smuggling."""
    state = _sample_state(SAMPLE_SOURCE)
    for bad_id in ("CB1: return {'ok': True, 'value': x + COUNT}", "1bad", "CB 1", "CB1;x=1", "A" * 33):
        diag = {
            "verdict": "coder_error",
            "reason": "Worker omits tracked count.",
            "corrective_briefs": [
                {
                    "id": bad_id,
                    "file": "src/demo.py",
                    "region": "worker",
                    "brief": "Include tracked count in worker output.",
                    "completion_condition": "Worker includes tracked count.",
                }
            ],
        }
        errs = hr.validate_corrective_plan(diag, state, SAMPLE_SOURCE)
        assert any("simple identifier" in e for e in errs), (bad_id, errs)


def test_muse_high_reasoning_all_five_stages_via_isolated_profile(tmp_path: Path) -> None:
    """Verify effective outgoing payloads for all 5 Muse stages via SWBP_MODEL_PROFILES and extra_body override."""
    isolated_profile = tmp_path / "muse-high-profiles.toml"
    isolated_profile.write_text(
        '["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit"]\n'
        'temperature = 0.6\n'
        'max_output_tokens = 20480\n'
        'enable_thinking = true\n'
        'reasoning_effort = "high"\n'
        'thinking_budget = 8192\n'
        'structured_output = "auto"\n'
        'strip_think_tags = true\n'
        '["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".extra_body]\n'
        'reasoning_effort = "none"\n'
        'thinking_budget = 0\n'
        'top_p = 0.95\n'
        '["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.coder_routine]\n'
        'temperature = 0.6\n'
        'max_output_tokens = 20480\n'
        'enable_thinking = true\n'
        'reasoning_effort = "high"\n'
        'thinking_budget = 8192\n'
        '["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.coder_repair]\n'
        'temperature = 0.6\n'
        'max_output_tokens = 20480\n'
        'enable_thinking = true\n'
        'reasoning_effort = "high"\n'
        'thinking_budget = 8192\n'
        '["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.em_diagnosis]\n'
        'temperature = 0.6\n'
        'max_output_tokens = 20480\n'
        'enable_thinking = true\n'
        'reasoning_effort = "high"\n'
        'thinking_budget = 8192\n'
        'structured_output = "auto"\n'
        '["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.coder_corrective]\n'
        'temperature = 0.6\n'
        'max_output_tokens = 20480\n'
        'enable_thinking = true\n'
        'reasoning_effort = "high"\n'
        'thinking_budget = 8192\n'
        '["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.em_plan]\n'
        'temperature = 0.6\n'
        'max_output_tokens = 20480\n'
        'enable_thinking = true\n'
        'reasoning_effort = "high"\n'
        'thinking_budget = 8192\n'
        'structured_output = "auto"\n'
    )

    model_id = "Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit"
    stub_dir = tmp_path / "stub_pkg"
    stub_dir.mkdir()
    req_log = tmp_path / "requests.jsonl"
    (stub_dir / "sitecustomize.py").write_text(
        "import io, json, os, urllib.request\n"
        "def _fake_urlopen(req, timeout=None):\n"
        "    with open(os.environ['SWBP_TEST_REQ_LOG'], 'a') as f:\n"
        "        f.write(req.data.decode() + '\\n')\n"
        "    reply = {\n"
        "        'id': 'call-muse',\n"
        "        'model': 'Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit',\n"
        "        'choices': [{'finish_reason': 'stop', 'message': {'content': '{\"ok\": true}'}}],\n"
        "        'usage': {'prompt_tokens': 100, 'completion_tokens': 200, 'total_tokens': 300, 'completion_tokens_details': {'reasoning_tokens': 120}},\n"
        "    }\n"
        "    class _Resp:\n"
        "        def __init__(self, b): self._buf = io.BytesIO(b)\n"
        "        def read(self, *a): return self._buf.read(*a)\n"
        "        def __enter__(self): return self\n"
        "        def __exit__(self, *a): return False\n"
        "    return _Resp(json.dumps(reply).encode())\n"
        "urllib.request.urlopen = _fake_urlopen\n"
    )
    sys_file = tmp_path / "sys.md"
    sys_file.write_text("System prompt")
    diag_schema = SCRIPTS / "schemas" / "hierarchy-diagnosis.schema.json"
    plan_schema = SCRIPTS / "schemas" / "plan.schema.json"

    env = {
        **os.environ,
        "HOME": str(tmp_path),  # no persistent model-profiles.toml in HOME
        "PYTHONPATH": str(stub_dir),
        "SWBP_EM_MODEL": model_id,
        "SWBP_CODER_MODEL": model_id,
        "SWBP_MODEL_PROFILES": str(isolated_profile),
        "SWBP_TEST_REQ_LOG": str(req_log),
    }

    calls = [
        ("coder", "coder_routine", None, None),
        ("coder", "coder_repair", None, None),
        ("em", "em_diagnosis", diag_schema, "auto"),
        ("coder", "coder_corrective", None, None),
        ("em", "em_plan", plan_schema, "auto"),
    ]
    for role, stage, schema, struct_mode in calls:
        cmd = [str(SCRIPTS / "llm-call.sh"), role, str(sys_file), "--stage", stage]
        if schema is not None:
            cmd += ["--schema", str(schema), "--structured-output", struct_mode]
        subprocess.run(cmd, input="hello", text=True, capture_output=True, env=env, check=True)

    reqs = [json.loads(ln) for ln in req_log.read_text().splitlines() if ln.strip()]
    assert len(reqs) == 5
    for idx, (_role, stage, schema, _struct) in enumerate(calls):
        body = reqs[idx]
        assert body["model"] == model_id, stage
        assert body["temperature"] == 0.6, stage
        assert body["max_tokens"] == 20480, stage
        assert body["enable_thinking"] is True, stage
        assert body["reasoning_effort"] == "high", stage
        assert body["thinking_budget"] == 8192, stage
        assert body["top_p"] == 0.95, stage
        if schema is not None:
            # Prompt-based JSON generation (no backend response_format) for reasoning-enabled EM calls.
            assert "response_format" not in body, stage

    # Fail closed if SWBP_MODEL_PROFILES points to a nonexistent path.
    bad_env = {**env, "SWBP_MODEL_PROFILES": str(tmp_path / "does-not-exist.toml")}
    bad_res = subprocess.run(
        [str(SCRIPTS / "llm-call.sh"), "coder", str(sys_file), "--stage", "coder_routine"],
        input="hello",
        text=True,
        capture_output=True,
        env=bad_env,
        check=False,
    )
    assert bad_res.returncode != 0
    assert "missing file" in bad_res.stderr


