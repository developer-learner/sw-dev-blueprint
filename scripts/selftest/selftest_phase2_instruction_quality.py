"""Selftests for Phase 2 instruction quality (#24, #29)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
BUDGET_TOOL = SCRIPTS / "context-budget.py"
MERGE_TOOL = SCRIPTS / "contracts-merge.py"


def test_context_budget_enforce_blocks_and_reports_breakdown(tmp_path: Path):
    big = tmp_path / "big.md"
    small = tmp_path / "small.md"
    dup_block = "A" * 160
    big.write_text(f"{dup_block}\n\n{dup_block}\n\n" + ("B" * 8200))
    small.write_text("C" * 100)

    proc = subprocess.run(
        [sys.executable, str(BUDGET_TOOL), "enforce", "standing-summary", "--dedupe", str(big), str(small)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "ERROR standing-summary" in proc.stderr
    assert "blocking request" in proc.stderr
    assert "per-file breakdown:" in proc.stderr
    assert str(big) in proc.stderr
    assert "duplicate block(s)" in proc.stderr
    assert "Approved requirements and acceptance criteria" in proc.stderr


def test_context_budget_enforce_passes_within_limit(tmp_path: Path):
    f = tmp_path / "ok.md"
    f.write_text("short approved instructions")
    proc = subprocess.run(
        [sys.executable, str(BUDGET_TOOL), "enforce", "standing-summary", str(f)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stderr == ""


def test_minimal_contracts_delta_example_merges_cleanly(tmp_path: Path):
    example = ROOT / "examples" / "minimal-contracts-delta.json"
    assert example.is_file()
    standing = tmp_path / "standing.json"
    standing.write_text(json.dumps({
        "erd_version": 1,
        "files": ["src/app.py"],
        "entry_points": ["src.app:main"],
        "routes": [{"id": "R1", "method": "GET", "path": "/health"}],
    }))
    proc = subprocess.run(
        [sys.executable, str(MERGE_TOOL), str(standing), str(example)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    merged = json.loads(proc.stdout)
    assert merged["erd_version"] == 2
    assert "src.services.example:run" in merged["entry_points"]
    assert merged["routes"] == [{"id": "R1", "method": "GET", "path": "/health"}]


def test_contracts_merge_names_missing_erd_version_and_noop(tmp_path: Path):
    standing = tmp_path / "standing.json"
    staged = tmp_path / "staged.json"
    route = {"id": "R1", "method": "GET", "path": "/health"}
    standing.write_text(json.dumps({
        "erd_version": 1,
        "files": ["src/app.py"],
        "entry_points": [],
        "routes": [route],
    }))
    staged.write_text(json.dumps({
        "files": ["src/app.py"],
        "routes": [route],
    }))
    proc = subprocess.run(
        [sys.executable, str(MERGE_TOOL), str(standing), str(staged)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "erd_version" in proc.stderr
    assert "minimal-contracts-delta.json" in proc.stderr
    assert "byte-identical to standing" in proc.stderr


@pytest.mark.parametrize("strict,size,calls,warns", [
    (None, 70_000, 1, True), ("0", 70_000, 1, True), ("1", 70_000, 0, True), ("1", 100, 1, False)])
def test_an_oversized_em_request_warns_and_stops_only_when_asked(tmp_path, strict, size, calls, warns):
    """D-284: builds that succeeded were over the budget, so the default must not stop them."""
    body = re.search(r"^em_call\(\) \{.*?^\}", (SCRIPTS / "orchestrate.sh").read_text(), re.M | re.S).group(0)
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True)
    (plane / ".opencode/prompts").mkdir(parents=True)
    (plane / ".opencode/prompts/em.md").write_text("role")
    (plane / ".opencode/prompts/em-diagnose.md").write_text("diagnose")
    (plane / "scripts/llm-call.sh").write_text("#!/bin/sh\necho x >> calls\necho '{}'\n")
    (plane / "scripts/llm-call.sh").chmod(0o755)
    (plane / "scripts/phase-gate.sh").write_text("#!/bin/sh\nexit 0\n")
    (plane / "scripts/phase-gate.sh").chmod(0o755)
    (tmp_path / "schema.json").write_text("{}")
    (tmp_path / "logs").mkdir()
    (tmp_path / "tasks").mkdir()
    (tmp_path / "big.md").write_text("A" * size)
    subprocess.run("git init -q . && git -c user.name=t -c user.email=t@t commit -q --allow-empty -m x",
                   shell=True, cwd=tmp_path, check=True)
    script = "\n".join([
        "set -euo pipefail", f"PLANE_DIR={plane} LOG_DIR=logs AGENT_TIMEOUT=20 CONTEXT_BUDGET_TOOL={BUDGET_TOOL}",
        "timeout() { shift; \"$@\"; }", "write_state() { :; }", "mark() { :; }", "build_context() { cat \"$@\"; }",
        'die() { echo "FAIL: $*" >&2; exit 1; }', body, "em_call tasks/out.json schema.json instr big.md"])
    env = {k: v for k, v in os.environ.items() if k != "SWBP_STRICT_CONTEXT_BUDGET"}
    if strict is not None:
        env["SWBP_STRICT_CONTEXT_BUDGET"] = strict
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, env=env)
    log = tmp_path / "calls"
    assert (len(log.read_text().split()) if log.exists() else 0) == calls, r.stderr
    assert (r.returncode == 0) == bool(calls), r.stderr
    assert ("em-context is" in r.stderr) == warns, r.stderr


@pytest.mark.parametrize("schema,block,other", [
    ("diagnosis.schema.json", "em-diagnose.md", "em-plan.md"),
    ("plan.schema.json", "em-plan.md", "em-diagnose.md")])
def test_each_em_call_sends_the_core_plus_only_its_own_block(tmp_path, schema, block, other):
    """D-338: the diagnosis text rides only on diagnosis calls, the plan text
    only on plan calls, and both start with the shared em.md core."""
    body = re.search(r"^em_call\(\) \{.*?^\}", (SCRIPTS / "orchestrate.sh").read_text(), re.M | re.S).group(0)
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True)
    (plane / ".opencode/prompts").mkdir(parents=True)
    for name, text in (("em.md", "CORE\n\n"), ("em-diagnose.md", "DIAGNOSE\n"), ("em-plan.md", "PLAN\n")):
        (plane / ".opencode/prompts" / name).write_text(text)
    (plane / "scripts/llm-call.sh").write_text("#!/bin/sh\ncat \"$2\" > sent.sys\necho '{}'\n")
    (plane / "scripts/llm-call.sh").chmod(0o755)
    (plane / "scripts/phase-gate.sh").write_text("#!/bin/sh\nexit 0\n")
    (plane / "scripts/phase-gate.sh").chmod(0o755)
    (tmp_path / schema).write_text("{}")
    (tmp_path / "logs").mkdir()
    (tmp_path / "tasks").mkdir()
    subprocess.run("git init -q . && git -c user.name=t -c user.email=t@t commit -q --allow-empty -m x",
                   shell=True, cwd=tmp_path, check=True)
    script = "\n".join([
        "set -euo pipefail", f"PLANE_DIR={plane} LOG_DIR=logs AGENT_TIMEOUT=20 CONTEXT_BUDGET_TOOL={BUDGET_TOOL}",
        "timeout() { shift; \"$@\"; }", "write_state() { :; }", "mark() { :; }", "build_context() { :; }",
        "validate_plan_reply() { :; }", 'die() { echo "FAIL: $*" >&2; exit 1; }', body,
        f"em_call tasks/out.json {schema} instr"])
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    sent = (tmp_path / "sent.sys").read_text()
    want = "CORE\n\n" + (plane / ".opencode/prompts" / block).read_text()
    assert sent == want, r.stderr
    assert (plane / ".opencode/prompts" / other).read_text() not in sent


def test_em_diagnose_block_carries_the_whole_diagnosis_section():
    """D-338: the real core stops where the diagnosis section starts, so the
    diagnosis call still gets every diagnosis rule and the plan call none."""
    prompts = SCRIPTS.parent / ".opencode" / "prompts"
    core = (prompts / "em.md").read_text()
    diagnose = (prompts / "em-diagnose.md").read_text()
    assert diagnose.startswith("**Diagnosis** (schema `scripts/schemas/diagnosis.schema.json`)")
    assert core.endswith("\n\n") and "**Diagnosis**" not in core
    assert '"brief_task"' in diagnose and "code_quote" in diagnose
    assert "never code, tests, docs, or architecture" in diagnose
    assert "never code, tests, docs, or architecture" in (prompts / "em-plan.md").read_text()


def test_em_bench_replays_with_the_live_diagnosis_prompt_by_default(tmp_path):
    """D-338: with no --brief, em-bench replays archived consults with the
    prompt diagnosis calls use: the em.md core followed by em-diagnose.md."""
    plane = tmp_path / "plane"
    (plane / "scripts").mkdir(parents=True)
    (plane / ".opencode/prompts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "em-bench.sh", plane / "scripts" / "em-bench.sh")
    (plane / ".opencode/prompts/em.md").write_text("CORE\n\n")
    (plane / ".opencode/prompts/em-diagnose.md").write_text("DIAGNOSE\n")
    (plane / ".opencode/prompts/em-plan.md").write_text("PLAN\n")
    (plane / "scripts/llm-call.sh").write_text("#!/bin/sh\nexit 1\n")
    (plane / "scripts/llm-call.sh").chmod(0o755)
    entry = tmp_path / "app" / ".em-archive" / "e1"
    entry.mkdir(parents=True)
    (entry / "prompt.txt").write_text("task failed\n")
    (entry / "meta.txt").write_text("out=tasks/diagnosis.json\nverdict=coder_error\n")
    env = {**os.environ, "SWBP_PLANE_SNAPSHOT": str(plane), "SWBP_APP_ROOT": str(tmp_path / "app")}
    r = subprocess.run(["bash", str(plane / "scripts" / "em-bench.sh"), ".em-archive/e1"],
                       cwd=tmp_path / "app", capture_output=True, text=True, env=env)
    used = list(entry.glob("replays/*_em/brief-used.md"))
    assert len(used) == 1, r.stdout + r.stderr
    assert used[0].read_text() == "CORE\n\nDIAGNOSE\n"
