"""Selftests for Phase 2 instruction quality (#24, #29)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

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
