#!/usr/bin/env python3
"""Offline regression tests for H-BP progressive intervention, recovery NO CHANGES safety,
role accountability, closed-loop TPM escalation, and durable role-failure metrics."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import hierarchy  # noqa: E402
import hierarchy_recovery  # noqa: E402
import role_failure_log  # noqa: E402
import importlib.util  # noqa: E402

_MR_SPEC = importlib.util.spec_from_file_location("metrics_report", SCRIPTS / "metrics-report.py")
assert _MR_SPEC is not None and _MR_SPEC.loader is not None
metrics_report = importlib.util.module_from_spec(_MR_SPEC)
_MR_SPEC.loader.exec_module(metrics_report)


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", *args], cwd=repo, text=True, stderr=subprocess.PIPE
    ).strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "app"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    src = repo / "src"
    src.mkdir()
    (src / "app.js").write_text(
        "function alpha() {\n"
        "  return 1;\n"
        "}\n"
        "\n"
        "function beta() {\n"
        "  return 2;\n"
        "}\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def _two_group_packet(repo: Path) -> dict:
    raw = (repo / "src/app.js").read_bytes()
    return {
        "file": "src/app.js",
        "chunk": "core",
        "sha256": hierarchy.digest(raw),
        "regions": {"alpha": [1, 3], "beta": [5, 7]},
        "ac": [1, 2],
        "changes": [
            {
                "id": "c1",
                "region": "alpha",
                "phase": 1,
                "after": [],
                "ac": [1],
                "instruction": "Update alpha to return a positive status code.",
            },
            {
                "id": "c2",
                "region": "beta",
                "phase": 1,
                "after": [],
                "ac": [2],
                "instruction": "Update beta to return the paired secondary status code.",
            },
        ],
    }


def _write_state(repo: Path, packet: dict, *, index: int = 0) -> Path:
    state_dir = repo / ".pipeline-state" / "hierarchy-1"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "T1"
    reply = hierarchy.deterministic_schedule(packet)
    state = {
        "packet": packet,
        "reply": reply,
        "index": index,
        "sha": packet["sha256"],
        "baseline_sha": packet["sha256"],
        "regions": {k: list(v) for k, v in packet["regions"].items()},
        "original_regions": {k: list(v) for k, v in packet["regions"].items()},
        "stage": "coding",
        "em_interventions": 0,
        "corrective_touched_regions": [],
    }
    hierarchy.save(state_path, state)
    return state_path


def _apply_next(state_path: Path) -> dict:
    nxt = state_path.with_suffix(".next")
    nxt.replace(state_path)
    return hierarchy_recovery.load_state(state_path)


# ---------------------------------------------------------------------------
# 1. Recovery NO CHANGES safety (5 cases)
# ---------------------------------------------------------------------------


def test_recovery_no_changes_allowed_only_for_applied_corrective_region(tmp_path, monkeypatch):
    """Case (a): Original obligation satisfied by an applied EM corrective edit on region `alpha`."""
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    packet = _two_group_packet(repo)
    state_path = _write_state(repo, packet, index=0)

    diag = {
        "verdict": "coder_error",
        "reason": "Alpha returned an outdated status code.",
        "escalate_to_tpm": False,
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/app.js",
                "region": "alpha",
                "brief": "Ensure alpha returns the updated positive status value.",
                "completion_condition": "alpha returns the updated status.",
            }
        ],
    }
    hierarchy_recovery.start_corrective_plan(state_path, diag)

    # Corrective edit modifies alpha and commits.
    (repo / "src/app.js").write_text(
        "function alpha() {\n"
        "  return 10;\n"
        "}\n"
        "\n"
        "function beta() {\n"
        "  return 2;\n"
        "}\n"
    )
    out = hierarchy_recovery.check_corrective_edit(state_path, "src/app.js", attempt=1)
    assert out == "more"  # Group 1 (beta) is still unfinished!
    st = _apply_next(state_path)
    assert st["stage"] == "coding"
    assert st["index"] == 0
    assert st["corrective_touched_regions"] == ["alpha"]
    _git(repo, "add", "src/app.js")
    _git(repo, "commit", "-m", "corrective CB1")

    # Cannot jump straight to acceptance while beta is unfinished.
    with pytest.raises(ValueError, match="incomplete file cannot enter acceptance"):
        hierarchy.step("accepted", state_path, "src/app.js")

    # Returning to group 0 (alpha) with NO CHANGES is now legitimately allowed.
    hierarchy.step("check", state_path, "src/app.js")
    st2 = _apply_next(state_path)
    assert st2["index"] == 1
    assert st2["stage"] == "coding"
    assert st2["corrective_touched_regions"] == []  # cleared once alpha has no remaining groups

    # Group 1 (beta) was NOT touched by corrective recovery — NO CHANGES must fail closed!
    with pytest.raises(ValueError, match="missing edit"):
        hierarchy.step("check", state_path, "src/app.js")

    # Editing beta completes the file and allows acceptance.
    (repo / "src/app.js").write_text(
        "function alpha() {\n"
        "  return 10;\n"
        "}\n"
        "\n"
        "function beta() {\n"
        "  return 20;\n"
        "}\n"
    )
    hierarchy.step("check", state_path, "src/app.js")
    st3 = _apply_next(state_path)
    assert st3["stage"] == "acceptance"
    assert st3["attempted"] is True
    hierarchy.step("accepted", state_path, "src/app.js")


def test_recovery_partial_satisfaction_and_normal_edit_clears_marker(tmp_path, monkeypatch):
    """Case (b): Original obligation partially satisfied; coder still edits region alpha normally."""
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    packet = _two_group_packet(repo)
    state_path = _write_state(repo, packet, index=0)

    diag = {
        "verdict": "coder_error",
        "reason": "Alpha needs adjustment.",
        "escalate_to_tpm": False,
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/app.js",
                "region": "alpha",
                "brief": "Adjust alpha intermediate behavior.",
                "completion_condition": "alpha behaves consistently.",
            }
        ],
    }
    hierarchy_recovery.start_corrective_plan(state_path, diag)
    (repo / "src/app.js").write_text(
        "function alpha() {\n"
        "  return 5;\n"
        "}\n"
        "\n"
        "function beta() {\n"
        "  return 2;\n"
        "}\n"
    )
    hierarchy_recovery.check_corrective_edit(state_path, "src/app.js", attempt=1)
    _apply_next(state_path)
    _git(repo, "add", "src/app.js")
    _git(repo, "commit", "-m", "corrective CB1")

    # Coder makes an additional real edit in alpha.
    (repo / "src/app.js").write_text(
        "function alpha() {\n"
        "  return 15;\n"
        "}\n"
        "\n"
        "function beta() {\n"
        "  return 2;\n"
        "}\n"
    )
    hierarchy.step("check", state_path, "src/app.js")
    st = _apply_next(state_path)
    assert st["index"] == 1
    assert st["corrective_touched_regions"] == []


def test_unrelated_corrective_work_does_not_allow_no_changes_on_other_region(tmp_path, monkeypatch):
    """Case (c): Corrective edit touched `beta`, NOT `alpha`; group 0 (`alpha`) still rejects NO CHANGES."""
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    packet = _two_group_packet(repo)
    state_path = _write_state(repo, packet, index=0)

    diag = {
        "verdict": "coder_error",
        "reason": "Beta had a conflict.",
        "escalate_to_tpm": False,
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/app.js",
                "region": "beta",
                "brief": "Update beta behavior cleanly.",
                "completion_condition": "beta returns updated value.",
            }
        ],
    }
    hierarchy_recovery.start_corrective_plan(state_path, diag)
    (repo / "src/app.js").write_text(
        "function alpha() {\n"
        "  return 1;\n"
        "}\n"
        "\n"
        "function beta() {\n"
        "  return 22;\n"
        "}\n"
    )
    hierarchy_recovery.check_corrective_edit(state_path, "src/app.js", attempt=1)
    st = _apply_next(state_path)
    assert st["corrective_touched_regions"] == ["beta"]
    _git(repo, "add", "src/app.js")
    _git(repo, "commit", "-m", "corrective CB1 on beta")

    # Group 0 targets `alpha`, which was NOT touched — must still reject NO CHANGES.
    with pytest.raises(ValueError, match="missing edit"):
        hierarchy.step("check", state_path, "src/app.js")


def test_ordinary_no_changes_and_no_changes_corrective_do_not_unlock_skip(tmp_path, monkeypatch):
    """Case (d): Ordinary NO CHANGES and corrective `no_changes` (unapplied) both reject missing edit."""
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    packet = _two_group_packet(repo)
    state_path = _write_state(repo, packet, index=0)

    # Ordinary run without EM recovery rejects NO CHANGES.
    with pytest.raises(ValueError, match="missing edit"):
        hierarchy.step("check", state_path, "src/app.js")

    # Corrective brief that itself returned NO CHANGES does NOT add region to corrective_touched_regions.
    diag = {
        "verdict": "coder_error",
        "reason": "Check alpha.",
        "escalate_to_tpm": False,
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/app.js",
                "region": "alpha",
                "brief": "Verify alpha behavior.",
                "completion_condition": "alpha behaves as specified.",
            }
        ],
    }
    hierarchy_recovery.start_corrective_plan(state_path, diag)
    hierarchy_recovery.check_corrective_edit(state_path, "src/app.js", attempt=1)
    st = _apply_next(state_path)
    assert st["corrective_touched_regions"] == []
    with pytest.raises(ValueError, match="missing edit"):
        hierarchy.step("check", state_path, "src/app.js")


def test_resume_preserves_corrective_touched_regions(tmp_path, monkeypatch):
    """Case (e): Reloading state across resume preserves `corrective_touched_regions`."""
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    packet = _two_group_packet(repo)
    state_path = _write_state(repo, packet, index=0)

    diag = {
        "verdict": "coder_error",
        "reason": "Fix alpha.",
        "escalate_to_tpm": False,
        "corrective_briefs": [
            {
                "id": "CB1",
                "file": "src/app.js",
                "region": "alpha",
                "brief": "Adjust alpha return behavior.",
                "completion_condition": "alpha returns updated status.",
            }
        ],
    }
    hierarchy_recovery.start_corrective_plan(state_path, diag)
    (repo / "src/app.js").write_text(
        "function alpha() {\n"
        "  return 9;\n"
        "}\n"
        "\n"
        "function beta() {\n"
        "  return 2;\n"
        "}\n"
    )
    hierarchy_recovery.check_corrective_edit(state_path, "src/app.js", attempt=1)
    _apply_next(state_path)

    reloaded = hierarchy_recovery.load_state(state_path)
    assert reloaded["corrective_touched_regions"] == ["alpha"]
    assert reloaded["em_interventions"] == 1


# ---------------------------------------------------------------------------
# 2. Progressive intervention, TPM escalation mode, D-319, reclassification
# ---------------------------------------------------------------------------


def _seed_d319_approval(repo: Path, file_path: str, approved_words: str) -> None:
    record = {
        "date": "2026-12-31",
        "spec": 1,
        "after": 0,
        "kind": "supplied-code",
        "files": [file_path],
        "why": "Failed repeatedly after enhanced guidance",
        "by": "TPM, frontier",
        "approved": approved_words,
        "found_late": False,
    }
    exc_path = repo / ".pipeline-exceptions.jsonl"
    exc_path.write_text(json.dumps(record) + "\n")


def test_progressive_intervention_levels_and_closed_loop_tpm_validation(tmp_path):
    repo = _init_repo(tmp_path)

    # L0: clean run with zero events.
    s0 = role_failure_log.summarize_role_failures(repo, spec=1)
    assert s0["highest_intervention_level"] == "L0"
    assert s0["completed_without_escalation"] is True

    # L1: coder self-recovery.
    role_failure_log.record_event(
        repo,
        spec_version=1,
        task_id="T1",
        file="src/app.js",
        diagnosing_role="coder",
        failure_origin="CODER_LIMITATION",
        explanation="Coder fixed missing branch on retry.",
        coder_recovery={"attempted": True, "strikes": 1, "outcome": "recovered"},
        assistance_level="L1",
        resolution_status="recovered",
    )
    s1 = role_failure_log.summarize_role_failures(repo, spec=1)
    assert s1["highest_intervention_level"] == "L1"
    assert s1["completed_without_escalation"] is True
    assert s1["coder_self_recovery"] == {"attempts": 1, "recovered": 1, "rate": 1.0}

    # L2: EM recovery attempted and escalated.
    ev_em = role_failure_log.record_event(
        repo,
        spec_version=1,
        task_id="T2",
        file="src/app.js",
        diagnosing_role="em",
        failure_origin="EM_LIMITATION",
        explanation="EM corrective brief did not resolve remaining failure.",
        em_intervention={"attempted": True, "outcome": "escalated_to_tpm"},
        assistance_level="L2",
        resolution_status="escalated_to_tpm",
    )
    esc_dir = repo / ".pipeline-state" / "escalations" / "T2"
    esc_meta = role_failure_log.write_escalation_metadata(
        repo,
        esc_dir,
        kind="caps-exhausted",
        task_id="T2",
        spec_version=1,
        file="src/app.js",
        assignment_fingerprint="fp-abc123",
        evidence_ref=".pipeline-state/escalations/T2/bundle.md",
        em_verdict="coder_error",
        em_recovery_attempted=True,
        em_interventions_used=1,
    )
    assert (esc_dir / "escalation.json").is_file()
    assert esc_meta["highest_intervention_level"] == "L2"

    # Stale / mismatched TPM response is rejected.
    stale_resp = {
        "escalation_id": "esc-wrong",
        "spec_version": 99,
        "task_id": "T9",
        "file": "src/other.js",
        "assignment_fingerprint": "fp-wrong",
        "failure_origin": "TPM_DEFECT",
        "explanation": "Wrong target",
        "assistance_level": "L3",
        "resolution_action": "Fix spec",
    }
    errs = role_failure_log.validate_tpm_response(repo, stale_resp, esc_meta)
    assert len(errs) >= 5
    assert any("escalation_id" in e for e in errs)
    assert any("spec_version" in e for e in errs)
    assert any("assignment_fingerprint" in e for e in errs)

    # L4 enhanced guidance WITH supplied code is mechanically rejected.
    bad_l4 = {
        "escalation_id": esc_meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T2",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-abc123",
        "failure_origin": "CODER_LIMITATION",
        "explanation": "Coder missed state cleanup.",
        "assistance_level": "L4",
        "affected_scope": "alpha region",
        "why_ordinary_guidance_insufficient": "Ordinary brief left reset ordering implicit.",
        "resolution_action": "Clarify state reset ordering.",
        "guidance": (
            "```javascript\n"
            "function alpha(x) {\n"
            "  const next = x + 1;\n"
            "  if (next > 10) { return 0; }\n"
            "  return next;\n"
            "}\n"
            "```"
        ),
    }
    l4_errs = role_failure_log.validate_tpm_response(repo, bad_l4, esc_meta)
    assert any("L4 enhanced guidance" in e for e in l4_errs)

    # Clean L4 enhanced guidance passes and records L4.
    good_l4 = {
        **bad_l4,
        "guidance": (
            "Clarify the state transition invariant: when the counter reaches the upper bound, "
            "reset pending state before emitting the completion event so subsequent calls start clean."
        ),
        "revision_candidate": "Add explicit state-reset invariant to alpha contract.",
    }
    resp_path = tmp_path / "tpm_l4.json"
    resp_path.write_text(json.dumps(good_l4))
    applied_l4 = role_failure_log.apply_tpm_response(repo, resp_path, esc_dir / "escalation.json")
    assert applied_l4["assistance_level"] == "L4"
    updated_meta = json.loads((esc_dir / "escalation.json").read_text())
    assert updated_meta["tpm_response_recorded"] is True

    # L5 without prior D-319 CEO approval is rejected; self_approved is rejected.
    l5_base = {
        "escalation_id": esc_meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T2",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-abc123",
        "failure_origin": "CODER_LIMITATION",
        "explanation": "Coder failed after L4 guidance.",
        "assistance_level": "L5",
        "affected_scope": "alpha region",
        "why_ordinary_guidance_insufficient": "Repeated failure after L4.",
        "resolution_action": "Supply approved code under D-319.",
        "approval_ref": "CEO approved supplied code for app.js",
    }
    assert any("D-319" in e for e in role_failure_log.validate_tpm_response(repo, l5_base, esc_meta))
    assert any(
        "self-approved" in e
        for e in role_failure_log.validate_tpm_response(
            repo, {**l5_base, "self_approved": True}, esc_meta
        )
    )

    # Seed prior CEO D-319 approval -> L5 passes!
    _seed_d319_approval(repo, "src/app.js", "CEO approved supplied code for app.js")
    assert role_failure_log.validate_tpm_response(repo, l5_base, esc_meta) == []

    # Append-only reclassification preserves original history without mutating it.
    before_lines = (repo / role_failure_log.LOG_REL).read_text().splitlines()
    recl = role_failure_log.reclassify_event(
        repo,
        ev_em["event_id"],
        new_origin="TPM_DEFECT",
        explanation="Post-mortem showed the frozen contract omitted the reset rule.",
        evidence_ref="docs/postmortem-v1.md",
        diagnosing_role="tpm",
        contributing_factors=["EM_LIMITATION"],
        revision_candidate="Strengthen TPM contract checklist for state resets.",
    )
    after_lines = (repo / role_failure_log.LOG_REL).read_text().splitlines()
    assert len(after_lines) == len(before_lines) + 1
    assert after_lines[: len(before_lines)] == before_lines  # original lines untouched
    assert recl["supersedes_event_id"] == ev_em["event_id"]

    summary = role_failure_log.summarize_role_failures(repo, spec=1)
    assert summary["highest_intervention_level"] == "L4"
    assert summary["completed_without_escalation"] is False
    assert summary["reclassifications_count"] == 1
    assert summary["failures_by_origin"]["EM_LIMITATION"] == 0  # superseded
    assert summary["failures_by_origin"]["TPM_DEFECT"] == 1
    assert summary["tpm_interventions"]["l4_enhanced_guidance"] == 1
    assert summary["tpm_interventions"]["compensating_total"] == 1
    assert len(summary["revision_candidates"]) >= 1


# ---------------------------------------------------------------------------
# 3. Metrics durability & backward compatibility after .pipeline-state teardown
# ---------------------------------------------------------------------------


def test_metrics_report_preserves_highest_intervention_after_teardown_and_flat_compat(tmp_path):
    repo = _init_repo(tmp_path)

    # Record L2 EM recovery and L3 TPM correction, then delete .pipeline-state (simulating success teardown).
    role_failure_log.record_event(
        repo,
        spec_version=1,
        task_id="T1",
        file="src/app.js",
        diagnosing_role="em",
        failure_origin="EM_LIMITATION",
        explanation="EM attempted recovery.",
        em_intervention={"attempted": True, "outcome": "escalated_to_tpm"},
        assistance_level="L2",
        resolution_status="escalated_to_tpm",
    )
    role_failure_log.record_event(
        repo,
        spec_version=1,
        task_id="T1",
        file="src/app.js",
        diagnosing_role="tpm",
        failure_origin="TPM_DEFECT",
        explanation="Fixed missing contract field in v1.",
        tpm_intervention={"resolution_action": "Updated contract."},
        assistance_level="L3",
        resolution_status="tpm_responded",
        revision_candidate="Check contract completeness before freeze.",
    )
    # Even if the milestone subsequently passes, highest intervention level remains L3.
    role_failure_log.record_event(
        repo,
        spec_version=1,
        task_id="T1",
        file="src/app.js",
        diagnosing_role="pipeline",
        failure_origin="UNRESOLVED",
        explanation="Task passed after TPM correction.",
        assistance_level="L0",
        resolution_status="verified_pass",
    )

    assert not (repo / ".pipeline-state").exists()
    hstats = metrics_report.hierarchy_recovery_stats(repo, spec=1)
    assert hstats["interventions"] == 1
    assert hstats["recoveries_failed"] == 1
    assert hstats["tpm_escalations"] == 1

    assessment = metrics_report.compute_assessment(repo, "HEAD", "v1")
    rf = assessment["role_failures"]
    assert rf["highest_intervention_level"] == "L3"
    assert rf["completed_without_escalation"] is False
    assert rf["tpm_interventions"]["l3_corrections"] == 1
    assert rf["tpm_interventions"]["compensating_total"] == 0

    report = metrics_report.closing_report(assessment, [], None)
    assert "Intervention and role accountability" in report
    assert "highest intervention level: L3" in report
    assert "TPM interventions: 1 total (L3 corrections=1, L4 enhanced_guidance=0, L5 supplied_code=0)" in report

    # Existing TSV columns remain completely intact for flat Blueprint / Night Manager compatibility.
    assert metrics_report.COLS == [
        "milestone", "date", "feature", "gate_hours", "selftest_count",
        "selftest_s", "em_calls", "em_waste", "flakes", "success_runs",
        "retry_runs", "human_edits", "post_success_fixes", "legacy_regressions",
        "coded_independent", "coded_guided", "coded_supplied",
    ]
