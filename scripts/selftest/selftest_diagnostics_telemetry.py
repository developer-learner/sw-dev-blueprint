"""Selftests for Phase 1 diagnostics and telemetry (#14, #25, #26)."""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


failure_class = _load("failure_class", SCRIPTS / "failure_class.py")
metrics_report = _load("metrics_report", SCRIPTS / "metrics-report.py")


# --- #14: Standardized failure classification ---

def test_classify_coding_edit_block():
    res = failure_class.classify(evidence="apply-edit-blocks: anchor not found in src/app.py")
    assert res["category"] == "coding"


def test_classify_model_endpoint_and_truncation():
    assert failure_class.classify(
        evidence="llm-call FAIL: cannot reach http://localhost:1234/v1/chat/completions"
    )["category"] == "model"
    assert failure_class.classify(finish_reason="length")["category"] == "model"
    assert failure_class.classify(kind="invalid-diagnosis")["category"] == "model"


def test_classify_specification_and_infrastructure_and_test():
    assert failure_class.classify(kind="spec-defect")["category"] == "specification"
    assert failure_class.classify(verdict="contract_or_test_wrong")["category"] == "specification"
    assert failure_class.classify(kind="transient_or_environmental")["category"] == "infrastructure"
    assert failure_class.classify(evidence="podman container exited with timeout")["category"] == "infrastructure"
    assert failure_class.classify(evidence="FAILED tests/test_api.py::test_login - AssertionError")["category"] == "test"


def test_classify_inconclusive_returns_unknown():
    res = failure_class.classify(evidence="something unexpected happened")
    assert res["category"] == "unknown"


# --- #25: Model usage and latency telemetry ---

def _start_mock_server(handler_fn):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            code, payload = handler_fn()
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_llm_call_records_tokens_latency_without_prompt(tmp_path: Path):
    def ok_response():
        return 200, {
            "id": "chatcmpl-test-123",
            "model": "mock-coder-v1",
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": "OK_REPLY"},
            }],
            "usage": {
                "prompt_tokens": 42,
                "completion_tokens": 11,
                "total_tokens": 53,
            },
            "timings": {"prompt_ms": 18.5},
        }

    server, port = _start_mock_server(ok_response)
    try:
        sys_prompt = tmp_path / "sys.md"
        sys_prompt.write_text("SECRET_SYSTEM_PROMPT")
        meta = tmp_path / "call.meta"
        telemetry = tmp_path / "telemetry.jsonl"
        env = os.environ.copy()
        env.update({
            "HOME": str(tmp_path),
            "SWBP_CODER_MODEL": "mock-coder-v1",
            "SANDBOX_LLM_HOST": "127.0.0.1",
            "SANDBOX_LLM_PORT": str(port),
            "SWBP_LLM_META_OUT": str(meta),
            "SWBP_LLM_TELEMETRY_OUT": str(telemetry),
        })
        proc = subprocess.run(
            [str(SCRIPTS / "llm-call.sh"), "coder", str(sys_prompt)],
            input="SECRET_USER_PROMPT",
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == "OK_REPLY"

        meta_text = meta.read_text()
        assert "model=mock-coder-v1" in meta_text
        assert "call_id=chatcmpl-test-123" in meta_text
        assert "outcome=ok" in meta_text
        assert "prompt_tokens=42" in meta_text
        assert "completion_tokens=11" in meta_text
        assert "total_tokens=53" in meta_text
        assert "prompt_ms=18.5" in meta_text
        assert "ttft_ms=\n" in meta_text
        assert "latency_ms=" in meta_text

        rec = json.loads(telemetry.read_text().strip())
        assert rec["prompt_tokens"] == 42
        assert rec["completion_tokens"] == 11
        assert rec["total_tokens"] == 53
        assert rec["prompt_ms"] == 18.5
        assert rec["ttft_ms"] is None
        assert rec["outcome"] == "ok"
        assert rec["model"] == "mock-coder-v1"
        raw = telemetry.read_text()
        assert "SECRET_SYSTEM_PROMPT" not in raw
        assert "SECRET_USER_PROMPT" not in raw
        assert "OK_REPLY" not in raw
    finally:
        server.shutdown()
        server.server_close()


def test_llm_call_records_explicit_ttft_when_provided(tmp_path: Path):
    def ok_response():
        return 200, {
            "id": "chatcmpl-ttft",
            "model": "mock-coder-v1",
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": "OK"},
            }],
            "timings": {"prompt_ms": 12.0, "ttft_ms": 25.5},
        }

    server, port = _start_mock_server(ok_response)
    try:
        sys_prompt = tmp_path / "sys.md"
        sys_prompt.write_text("sys")
        meta = tmp_path / "ttft.meta"
        telemetry = tmp_path / "ttft.jsonl"
        env = os.environ.copy()
        env.update({
            "HOME": str(tmp_path),
            "SWBP_CODER_MODEL": "mock-coder-v1",
            "SANDBOX_LLM_HOST": "127.0.0.1",
            "SANDBOX_LLM_PORT": str(port),
            "SWBP_LLM_META_OUT": str(meta),
            "SWBP_LLM_TELEMETRY_OUT": str(telemetry),
        })
        proc = subprocess.run(
            [str(SCRIPTS / "llm-call.sh"), "coder", str(sys_prompt)],
            input="hello",
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        meta_text = meta.read_text()
        assert "prompt_ms=12.0\n" in meta_text
        assert "ttft_ms=25.5\n" in meta_text
        rec = json.loads(telemetry.read_text().strip())
        assert rec["prompt_ms"] == 12.0
        assert rec["ttft_ms"] == 25.5
    finally:
        server.shutdown()
        server.server_close()


def test_llm_call_records_failure_telemetry(tmp_path: Path):
    def err_response():
        return 500, {"error": "boom"}

    server, port = _start_mock_server(err_response)
    try:
        sys_prompt = tmp_path / "sys.md"
        sys_prompt.write_text("sys")
        meta = tmp_path / "err.meta"
        telemetry = tmp_path / "err.jsonl"
        env = os.environ.copy()
        env.update({
            "HOME": str(tmp_path),
            "SWBP_CODER_MODEL": "mock-coder-v1",
            "SANDBOX_LLM_HOST": "127.0.0.1",
            "SANDBOX_LLM_PORT": str(port),
            "SWBP_LLM_META_OUT": str(meta),
            "SWBP_LLM_TELEMETRY_OUT": str(telemetry),
        })
        proc = subprocess.run(
            [str(SCRIPTS / "llm-call.sh"), "coder", str(sys_prompt)],
            input="hello",
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        assert proc.returncode != 0
        assert "outcome=http_error" in meta.read_text()
        rec = json.loads(telemetry.read_text().strip())
        assert rec["outcome"] == "http_error"
        assert rec["prompt_tokens"] is None
    finally:
        server.shutdown()
        server.server_close()


# --- #26: Refreeze change classification ---

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def test_refreeze_classification_separates_productive_from_corrective(tmp_path: Path):
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")

    f = tmp_path / "spec.txt"
    f.write_text("v1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "[refreeze v1]")

    f.write_text("v2")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "[refreeze v2]\n\nSwbp-Refreeze-Kind: scope_change")

    f.write_text("v3")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "[refreeze v3]\n\nSwbp-Refreeze-Kind: clarification")

    f.write_text("v4")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "[refreeze v4]\n\nSwbp-Refreeze-Kind: correction")

    f.write_text("v5")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "[refreeze v5]")

    stats = metrics_report.tpm_corrective_stats(tmp_path, "HEAD", "")
    assert stats["refreezes_in_milestone"] == 5
    assert stats["by_kind"] == {
        "planned_progression": 1,
        "correction": 1,
        "scope_change": 1,
        "clarification": 1,
        "unknown": 1,
    }
    assert stats["correction_count"] == 1
    assert stats["unknown_count"] == 1
    # Productive kinds (scope_change, clarification, planned_progression) are excluded
    assert stats["count"] == 2


# --- The exit row carries the reason the run stopped -------------------------

@pytest.mark.parametrize("phase,fault,call_log,message,expected", [
    ("em", "", "llm-call FAIL: cannot reach http://x (refused)", "EM call failed (see x)", "model"),
    # The message alone says nothing here: only the call's own log names the cause.
    ("em", "", "llm-call FAIL: cannot reach http://x (refused)", "no plan to go on with", "model"),
    ("em", "", "", "no plan to go on with", "unknown"),
    ("", "", "", "podman is not running", "infrastructure"),
    ("", "environment", "", "task T1 needs operator review", "infrastructure"),
    ("", "", "llm-call FAIL: cannot reach http://x (refused)", "working tree is dirty", "unknown"),
])
def test_the_exit_row_is_classified_from_the_reason(tmp_path, phase, fault, call_log, message, expected):
    """It read a file nothing wrote, so every row said unknown."""
    src = (SCRIPTS / "orchestrate.sh").read_text()
    parts = [re.search(p, src, re.M | re.S).group(0) for p in (r"^die\(\) \{.*?\}$", r"^record_exit\(\) \{.*?^\}")]
    state = tmp_path / "state"
    (state / "logs").mkdir(parents=True)
    (state / "phase").write_text(phase)
    (state / "logs/em-last.err").write_text(call_log)
    script = "\n".join([
        "set -euo pipefail", f"PLANE_DIR={ROOT} STATE_DIR={state} LOG_DIR={state}/logs FAULT_ROLE={fault}",
        "run_elapsed() { echo 1; }", "record_measurement() { :; }", "dashboard_refresh() { :; }", *parts,
        "trap record_exit EXIT", f"die '{message}'"])
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 1 and f"FAIL: {message}" in r.stderr
    assert f"\tfailure_class={expected}\t" in (state / "logs/run-exit.log").read_text()
