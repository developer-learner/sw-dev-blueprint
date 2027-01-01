#!/usr/bin/env python3
"""Offline regression tests for H-BP progressive intervention, recovery NO CHANGES safety,
role accountability, closed-loop TPM escalation, and durable role-failure metrics."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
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
    esc_dir.mkdir(parents=True, exist_ok=True)
    (esc_dir / "bundle.md").write_text("# Escalation evidence\nFailing test output.\n")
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
    assert any("L4" in e and "implementation code" in e for e in l4_errs)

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

    # Subsequent escalation after L4 failure: L5 without prior D-319 CEO approval or with self_approved is rejected.
    esc_meta_l5 = role_failure_log.write_escalation_metadata(
        repo,
        esc_dir,
        kind="caps-exhausted-post-l4",
        task_id="T2",
        spec_version=1,
        file="src/app.js",
        assignment_fingerprint="fp-abc123-l5",
        evidence_ref=".pipeline-state/escalations/T2/bundle.md",
        em_verdict="coder_error",
        em_recovery_attempted=True,
        em_interventions_used=2,
    )
    l5_base = {
        "escalation_id": esc_meta_l5["escalation_id"],
        "spec_version": 1,
        "task_id": "T2",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-abc123-l5",
        "failure_origin": "CODER_LIMITATION",
        "explanation": "Coder failed after L4 guidance.",
        "assistance_level": "L5",
        "affected_scope": "alpha region",
        "why_ordinary_guidance_insufficient": "Repeated failure after L4.",
        "resolution_action": "Supply approved code under D-319.",
        "approval_ref": "CEO approved supplied code for app.js",
    }
    assert any("D-319" in e for e in role_failure_log.validate_tpm_response(repo, l5_base, esc_meta_l5))
    assert any(
        "self-approved" in e
        for e in role_failure_log.validate_tpm_response(
            repo, {**l5_base, "self_approved": True}, esc_meta_l5
        )
    )

    # Seed prior CEO D-319 approval -> L5 passes!
    _seed_d319_approval(repo, "src/app.js", "CEO approved supplied code for app.js")
    assert role_failure_log.validate_tpm_response(repo, l5_base, esc_meta_l5) == []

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


def test_l4_rejects_code_in_resolution_action_and_explanation(tmp_path: Path) -> None:
    """Finding 2: L4 authorship check must inspect resolution_action and explanation even when guidance is clean."""
    repo = _init_repo(tmp_path)
    esc_dir = repo / ".pipeline-state" / "escalations" / "T1"
    esc_dir.mkdir(parents=True, exist_ok=True)
    bundle = esc_dir / "bundle.md"
    bundle.write_text("# Escalation bundle\nfailing test details\n")
    meta = role_failure_log.write_escalation_metadata(
        repo,
        esc_dir,
        kind="coder_error",
        task_id="T1",
        spec_version=1,
        file="src/app.js",
        assignment_fingerprint="fp-l4-bypass",
        evidence_ref=str(bundle.relative_to(repo)),
        em_recovery_attempted=True,
    )

    resp_bypass = {
        "escalation_id": meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T1",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-l4-bypass",
        "failure_origin": "CODER_LIMITATION",
        "explanation": "Coder missed active-item filtering before rendering the sidebar list.",
        "assistance_level": "L4",
        "guidance": "Filter out inactive entries before updating the sidebar DOM list.",
        "resolution_action": "Apply const visible = items.filter((item) => item.active === true); before render.",
        "why_ordinary_guidance_insufficient": "Two coder retries and one EM corrective brief failed.",
        "affected_scope": "src/app.js sidebar rendering",
    }
    errs = role_failure_log.validate_tpm_response(repo, resp_bypass, meta)
    assert any("L4" in e and "implementation code" in e for e in errs), errs

    resp_expl_bypass = dict(resp_bypass)
    resp_expl_bypass["resolution_action"] = "Clarify the active-item filter requirement in behavioural terms."
    resp_expl_bypass["explanation"] = "Use const visible = items.filter((item) => item.active === true); in render."
    errs_expl = role_failure_log.validate_tpm_response(repo, resp_expl_bypass, meta)
    assert any("L4" in e and "implementation code" in e for e in errs_expl), errs_expl


def test_rejects_duplicate_stale_and_missing_evidence_tpm_responses(tmp_path: Path) -> None:
    """Finding 3: Reject duplicate submissions, nonexistent evidence_ref, and stale escalations."""
    repo = _init_repo(tmp_path)
    (repo / "scripts" / ".approved").mkdir(parents=True, exist_ok=True)
    (repo / "scripts" / ".approved" / "VERSION").write_text("1\n")
    (repo / "tasks").mkdir(parents=True, exist_ok=True)
    (repo / "tasks" / "plan.json").write_text(
        json.dumps({"tasks": [{"id": "T1", "file": "src/app.js"}]})
    )
    esc_dir = repo / ".pipeline-state" / "escalations" / "T1"
    esc_dir.mkdir(parents=True, exist_ok=True)
    esc_meta_path = esc_dir / "escalation.json"

    # 1. Nonexistent evidence_ref is rejected.
    meta_missing_ev = role_failure_log.write_escalation_metadata(
        repo,
        esc_dir,
        kind="coder_error",
        task_id="T1",
        spec_version=1,
        file="src/app.js",
        assignment_fingerprint="fp-dup",
        evidence_ref=".pipeline-state/escalations/T1/does-not-exist.md",
        em_recovery_attempted=True,
    )
    base_resp = {
        "escalation_id": meta_missing_ev["escalation_id"],
        "spec_version": 1,
        "task_id": "T1",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-dup",
        "failure_origin": "CODER_LIMITATION",
        "explanation": "Coder omitted state synchronization on reset.",
        "assistance_level": "L4",
        "guidance": "Reset both list and selection state together when the reset action runs.",
        "resolution_action": "Deliver enhanced behavioural guidance for reset state handling.",
        "why_ordinary_guidance_insufficient": "Prior EM corrective brief did not resolve the reset bug.",
        "affected_scope": "src/app.js reset handler",
    }
    errs_missing = role_failure_log.validate_tpm_response(repo, base_resp, meta_missing_ev)
    assert any("evidence_ref does not exist" in e for e in errs_missing), errs_missing

    # Create real evidence file and apply once — succeeds.
    bundle = esc_dir / "bundle.md"
    bundle.write_text("# Escalation evidence\nReset test failed.\n")
    meta = role_failure_log.write_escalation_metadata(
        repo,
        esc_dir,
        kind="coder_error",
        task_id="T1",
        spec_version=1,
        file="src/app.js",
        assignment_fingerprint="fp-dup",
        evidence_ref=str(bundle.relative_to(repo)),
        em_recovery_attempted=True,
    )
    base_resp["escalation_id"] = meta["escalation_id"]
    resp_path = tmp_path / "resp.json"
    resp_path.write_text(json.dumps(base_resp))
    first_ev = role_failure_log.apply_tpm_response(repo, resp_path, esc_meta_path)
    assert first_ev["resolution_status"] == "tpm_responded"

    # 2. Duplicate submission against updated escalation.json fails.
    with pytest.raises(ValueError, match="duplicate TPM response"):
        role_failure_log.apply_tpm_response(repo, resp_path, esc_meta_path)

    # 2b. Duplicate submission against a stale copy with tpm_response_recorded=False ALSO fails.
    stale_copy = tmp_path / "stale_escalation.json"
    stale_copy.write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="duplicate TPM response"):
        role_failure_log.apply_tpm_response(repo, resp_path, stale_copy)

    # 3. Stale escalation when spec version advanced or task already marked done.
    meta2 = role_failure_log.write_escalation_metadata(
        repo,
        esc_dir,
        kind="coder_error",
        task_id="T1",
        spec_version=1,
        file="src/app.js",
        assignment_fingerprint="fp-stale",
        evidence_ref=str(bundle.relative_to(repo)),
        em_recovery_attempted=True,
    )
    resp2 = dict(base_resp, escalation_id=meta2["escalation_id"], assignment_fingerprint="fp-stale")
    (repo / "scripts" / ".approved" / "VERSION").write_text("2\n")
    errs_spec = role_failure_log.validate_tpm_response(repo, resp2, meta2)
    assert any("stale escalation" in e and "v2" in e for e in errs_spec), errs_spec

    (repo / "scripts" / ".approved" / "VERSION").write_text("1\n")
    (repo / ".pipeline-state" / "tasks").mkdir(parents=True, exist_ok=True)
    (repo / ".pipeline-state" / "tasks" / "T1.status").write_text("done\n")
    errs_done = role_failure_log.validate_tpm_response(repo, resp2, meta2)
    assert any("already marked done" in e for e in errs_done), errs_done


def test_tpm_response_delivery_and_verification_linkage(tmp_path: Path) -> None:
    """Finding 1: Applied TPM response is delivered to downstream execution and linked to verified_pass/fail."""
    repo = _init_repo(tmp_path)
    esc_dir = repo / ".pipeline-state" / "escalations" / "T1"
    esc_dir.mkdir(parents=True, exist_ok=True)
    bundle = esc_dir / "bundle.md"
    bundle.write_text("# Escalation evidence\nMissing state sync.\n")
    meta = role_failure_log.write_escalation_metadata(
        repo,
        esc_dir,
        kind="coder_error",
        task_id="T1",
        spec_version=1,
        file="src/app.js",
        assignment_fingerprint="fp-loop",
        evidence_ref=str(bundle.relative_to(repo)),
        em_recovery_attempted=True,
    )
    resp = {
        "escalation_id": meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T1",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-loop",
        "failure_origin": "EM_LIMITATION",
        "explanation": "EM corrective brief missed clearing stale selection state.",
        "assistance_level": "L4",
        "guidance": "Ensure selection state is cleared whenever the active list reloads.",
        "resolution_action": "Provide explicit behavioural guidance for reload state cleanup.",
        "why_ordinary_guidance_insufficient": "Two EM corrective attempts did not resolve the reload race.",
        "affected_scope": "src/app.js reload flow",
    }
    resp_path = tmp_path / "resp.json"
    resp_path.write_text(json.dumps(resp))
    applied = role_failure_log.apply_tpm_response(repo, resp_path, esc_dir / "escalation.json")

    # Active handoff is rendered for downstream execution.
    rendered = role_failure_log.render_active_tpm_response(repo, "T1", file="src/app.js", spec_version=1)
    assert meta["escalation_id"] in rendered
    assert "L4" in rendered
    assert "Ensure selection state is cleared" in rendered

    # Before verification, summary shows pending_verification == 1.
    s_pending = role_failure_log.summarize_role_failures(repo, spec=1)
    assert s_pending["tpm_interventions"]["pending_verification"] == 1
    assert s_pending["tpm_interventions"]["verified_pass"] == 0

    # First verification fails -> recorded and linked to escalation_id + tpm_response_event_id.
    v_fail = role_failure_log.record_tpm_verification(
        repo,
        task_id="T1",
        status="verified_fail",
        verification_result="test_reload failed",
        file="src/app.js",
        spec_version=1,
    )
    assert v_fail is not None
    assert v_fail["escalation_id"] == meta["escalation_id"]
    assert v_fail["tpm_intervention"]["tpm_response_event_id"] == applied["event_id"]
    s_fail = role_failure_log.summarize_role_failures(repo, spec=1)
    assert s_fail["tpm_interventions"]["verified_fail"] == 1
    assert s_fail["tpm_interventions"]["verified_pass"] == 0

    # Subsequent retry passes -> linked as verified_pass, clears active handoff, updates escalation.json.
    v_pass = role_failure_log.record_tpm_verification(
        repo,
        task_id="T1",
        status="verified_pass",
        verification_result="acceptance_pass",
        file="src/app.js",
        spec_version=1,
    )
    assert v_pass is not None
    assert v_pass["escalation_id"] == meta["escalation_id"]
    assert v_pass["tpm_intervention"]["tpm_response_event_id"] == applied["event_id"]
    assert role_failure_log.render_active_tpm_response(repo, "T1", file="src/app.js", spec_version=1) == ""
    updated_meta = json.loads((esc_dir / "escalation.json").read_text())
    assert updated_meta["verification_status"] == "verified_pass"
    assert updated_meta["verification_event_id"] == v_pass["event_id"]

    s_pass = role_failure_log.summarize_role_failures(repo, spec=1)
    assert s_pass["tpm_interventions"]["verified_pass"] == 1
    assert s_pass["tpm_interventions"]["verified_fail"] == 0
    assert s_pass["tpm_interventions"]["pending_verification"] == 0
    # Failure origin counted once (not double-counted by verification events).
    assert s_pass["failures_by_origin"]["EM_LIMITATION"] == 1


def test_em_recovery_attribution_follows_verdict_not_coder_default() -> None:
    """Finding 4: EM recovery attribution must reflect the EM diagnosis verdict, not hardcode CODER_LIMITATION."""
    assert role_failure_log.origin_for_em_verdict("coder_error") == "CODER_LIMITATION"
    assert role_failure_log.origin_for_em_verdict("brief_wrong") == "EM_LIMITATION"
    assert role_failure_log.origin_for_em_verdict("decomposition_wrong") == "EM_LIMITATION"
    assert role_failure_log.origin_for_em_verdict("contract_or_test_wrong") == "TPM_DEFECT"
    assert role_failure_log.origin_for_em_verdict("transient_or_environmental") == "ENVIRONMENT_FAILURE"
    assert role_failure_log.origin_for_em_verdict("insufficient_evidence") == "UNRESOLVED"
    assert role_failure_log.origin_for_em_verdict("") == "UNRESOLVED"

    orch_text = (ROOT / "scripts" / "orchestrate.sh").read_text()
    assert "origin-for-verdict" in orch_text
    assert "--role em --origin CODER_LIMITATION" not in orch_text


def test_swbp_cli_matches_documented_tpm_response_and_role_failures_commands(tmp_path: Path) -> None:
    """Finding 5: Documented `swbp tpm-response validate|apply` and `swbp role-failures summary|reclassify` work."""
    builder = tmp_path / "builder"
    builder.mkdir()
    _git(builder, "init", "-b", "main")
    _git(builder, "config", "user.name", "Test")
    _git(builder, "config", "user.email", "test@example.com")
    (builder / "scripts").mkdir()
    (builder / ".githooks").mkdir()
    for name in ("swbp", "milestone_plane.py", "role_failure_log.py", "finished_code.py", "role_exceptions.py"):
        src = ROOT / "scripts" / name
        dst = builder / "scripts" / name
        dst.write_bytes(src.read_bytes())
        dst.chmod(src.stat().st_mode)
    hook = builder / ".githooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    _git(builder, "add", ".")
    _git(builder, "commit", "-m", "init builder")
    sha = _git(builder, "rev-parse", "HEAD")

    app = _init_repo(tmp_path)
    (app / ".swbp").write_text(f"builder={builder}\nref={sha}\n")
    esc_dir = app / ".pipeline-state" / "escalations" / "T1"
    esc_dir.mkdir(parents=True, exist_ok=True)
    bundle = esc_dir / "bundle.md"
    bundle.write_text("# Escalation bundle\nFailure trace.\n")
    meta = role_failure_log.write_escalation_metadata(
        app,
        esc_dir,
        kind="coder_error",
        task_id="T1",
        spec_version=1,
        file="src/app.js",
        assignment_fingerprint="fp-cli",
        evidence_ref=str(bundle.relative_to(app)),
        em_recovery_attempted=True,
    )
    resp_path = tmp_path / "cli_resp.json"
    resp_path.write_text(
        json.dumps(
            {
                "escalation_id": meta["escalation_id"],
                "spec_version": 1,
                "task_id": "T1",
                "file": "src/app.js",
                "assignment_fingerprint": "fp-cli",
                "failure_origin": "EM_LIMITATION",
                "explanation": "EM omitted a behavioural constraint from the brief.",
                "assistance_level": "L3",
                "resolution_action": "Clarify the missing constraint in the next refreeze.",
            }
        )
    )

    env = dict(os.environ)
    env["XDG_CACHE_HOME"] = str(tmp_path / "cache")

    # 1. `swbp tpm-response --app APP -- validate ...` succeeds without mutating state.
    r_val = subprocess.run(
        [
            str(builder / "scripts" / "swbp"),
            "tpm-response",
            "--app",
            str(app),
            "--ref",
            sha,
            "--",
            "validate",
            str(resp_path),
            str(esc_dir / "escalation.json"),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_val.returncode == 0, r_val.stderr
    assert "valid:L3:EM_LIMITATION" in r_val.stdout
    assert json.loads((esc_dir / "escalation.json").read_text())["tpm_response_recorded"] is False

    # 2. `swbp tpm-response --app APP -- apply ...` records the response.
    r_app = subprocess.run(
        [
            str(builder / "scripts" / "swbp"),
            "tpm-response",
            "--app",
            str(app),
            "--ref",
            sha,
            "--",
            "apply",
            str(resp_path),
            str(esc_dir / "escalation.json"),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_app.returncode == 0, r_app.stderr
    applied_info = json.loads(r_app.stdout)
    assert applied_info["assistance_level"] == "L3"
    assert json.loads((esc_dir / "escalation.json").read_text())["tpm_response_recorded"] is True

    # 3. `swbp role-failures --app APP -- summary` returns JSON summary.
    r_sum = subprocess.run(
        [
            str(builder / "scripts" / "swbp"),
            "role-failures",
            "--app",
            str(app),
            "--ref",
            sha,
            "--",
            "summary",
            "--spec",
            "1",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_sum.returncode == 0, r_sum.stderr
    summary = json.loads(r_sum.stdout)
    assert summary["tpm_interventions"]["l3_corrections"] == 1
    assert summary["failures_by_origin"]["EM_LIMITATION"] == 1

    # 4. `swbp role-failures --app APP -- reclassify ...` appends reclassification.
    r_rec = subprocess.run(
        [
            str(builder / "scripts" / "swbp"),
            "role-failures",
            "--app",
            str(app),
            "--ref",
            sha,
            "--",
            "reclassify",
            "--event-id",
            applied_info["event_id"],
            "--origin",
            "TPM_DEFECT",
            "--explanation",
            "Spec contract itself was contradictory.",
            "--evidence-ref",
            str(bundle.relative_to(app)),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_rec.returncode == 0, r_rec.stderr
    r_sum2 = subprocess.run(
        [
            str(builder / "scripts" / "swbp"),
            "role-failures",
            "--app",
            str(app),
            "--ref",
            sha,
            "--",
            "summary",
            "--spec",
            "1",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_sum2.returncode == 0, r_sum2.stderr
    summary2 = json.loads(r_sum2.stdout)
    assert summary2["reclassifications_count"] == 1
    assert summary2["failures_by_origin"]["TPM_DEFECT"] == 1
    assert summary2["failures_by_origin"]["EM_LIMITATION"] == 0


# ---------------------------------------------------------------------------
# 4. Consolidated TPM assistance authorship & delivery-time binding boundary
# ---------------------------------------------------------------------------


def _setup_escalation(repo: Path, *, task_id: str = "T1", spec_version: int = 1, fp: str = "fp-v1") -> tuple[Path, dict]:
    esc_dir = repo / ".pipeline-state" / "escalations" / task_id
    esc_dir.mkdir(parents=True, exist_ok=True)
    bundle = esc_dir / "bundle.md"
    bundle.write_text("# Escalation evidence\nFailing acceptance check.\n")
    meta = role_failure_log.write_escalation_metadata(
        repo,
        esc_dir,
        kind="caps-exhausted",
        task_id=task_id,
        spec_version=spec_version,
        file="src/app.js",
        assignment_fingerprint=fp,
        evidence_ref=str(bundle.relative_to(repo)),
        em_recovery_attempted=True,
        em_interventions_used=1,
    )
    return esc_dir / "escalation.json", meta


def test_consolidated_boundary_blocks_l3_guidance_and_l4_affected_scope_code(tmp_path: Path) -> None:
    """Codex Findings 1 & 2: L3 guidance code and L4 affected_scope code are rejected at submission AND delivery."""
    repo = _init_repo(tmp_path)
    esc_meta_path, meta = _setup_escalation(repo, task_id="T1", spec_version=1, fp="fp-bound")

    # Finding 1: L3 TPM correction supplying executable code through `guidance`.
    bad_l3 = {
        "escalation_id": meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T1",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-bound",
        "failure_origin": "TPM_DEFECT",
        "explanation": "Contract omitted per-chat state guard.",
        "assistance_level": "L3",
        "resolution_action": "Clarify per-chat isolation requirement.",
        "guidance": "const active = state.streams.get(chatId); if (!active) { return null; }",
    }
    l3_errs = role_failure_log.validate_tpm_response(repo, bad_l3, meta)
    assert any("L3" in e and "implementation code" in e for e in l3_errs), l3_errs

    # Finding 2: L4 enhanced guidance supplying executable code through `affected_scope`.
    bad_l4_scope = {
        "escalation_id": meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T1",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-bound",
        "failure_origin": "CODER_LIMITATION",
        "explanation": "Coder missed stream cancellation cleanup.",
        "assistance_level": "L4",
        "resolution_action": "Clarify stream cancellation lifecycle.",
        "guidance": "Ensure aborting one chat leaves other active streams untouched.",
        "why_ordinary_guidance_insufficient": "Two retries and EM recovery left cleanup incomplete.",
        "affected_scope": "if (stream.chatId === activeId) { controller.abort(); }",
    }
    l4_errs = role_failure_log.validate_tpm_response(repo, bad_l4_scope, meta)
    assert any("L4" in e and "implementation code" in e for e in l4_errs), l4_errs

    # Aggregate cross-field code smuggling (distributed property assignments across fields).
    bad_l4_agg = {
        "escalation_id": meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T1",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-bound",
        "failure_origin": "CODER_LIMITATION",
        "explanation": "state.a = 1 and state.b = 2",
        "assistance_level": "L4",
        "resolution_action": "state.c = 3 and state.d = 4",
        "guidance": "state.e = 5 and state.f = 6",
        "why_ordinary_guidance_insufficient": "Previous attempts missed state fields.",
        "affected_scope": "src/app.js state map",
    }
    agg_errs = role_failure_log.validate_tpm_response(repo, bad_l4_agg, meta)
    assert any("implementation code" in e for e in agg_errs), agg_errs

    # Even if a tampered handoff file is written directly on disk bypassing submission,
    # independent delivery-time revalidation MUST fail closed.
    handoff_path = role_failure_log._active_handoff_path(repo, "T1")
    handoff_path.parent.mkdir(parents=True, exist_ok=True)
    handoff_path.write_text(
        json.dumps(
            {
                **bad_l3,
                "escalation_meta_path": str(esc_meta_path.relative_to(repo)),
                "verified": False,
            }
        )
    )
    with pytest.raises(ValueError, match="TPM assistance delivery blocked.*L3.*implementation code"):
        role_failure_log.render_active_tpm_response(
            repo, "T1", file="src/app.js", spec_version=1, assignment_fingerprint="fp-bound"
        )


def test_delivery_fails_closed_on_spec_v1_to_v2_and_fingerprint_mismatch(tmp_path: Path) -> None:
    """Codex Finding 3: Active v1 TPM response must NEVER be delivered under v2 or mismatched fingerprint."""
    repo = _init_repo(tmp_path)
    esc_meta_path, meta = _setup_escalation(repo, task_id="T1", spec_version=1, fp="fp-v1")

    valid_l3 = {
        "escalation_id": meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T1",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-v1",
        "failure_origin": "TPM_DEFECT",
        "explanation": "Spec v1 omitted the empty-state contract rule for alpha.",
        "assistance_level": "L3",
        "resolution_action": "Clarify that alpha returns the baseline status when no items exist.",
        "guidance": "Preserve existing anchor `function alpha() {` and keep beta unchanged.",
        "affected_scope": "src/app.js alpha empty-state handling",
    }
    resp_path = tmp_path / "valid_l3.json"
    resp_path.write_text(json.dumps(valid_l3))
    role_failure_log.apply_tpm_response(repo, resp_path, esc_meta_path)

    # Exact v1 + matching fingerprint delivers cleanly (preserving existing source anchor).
    delivered = role_failure_log.render_active_tpm_response(
        repo, "T1", file="src/app.js", spec_version=1, assignment_fingerprint="fp-v1"
    )
    assert meta["escalation_id"] in delivered
    assert "function alpha() {" in delivered

    # Requesting the same task under spec v2 MUST fail closed (never deliver v1 assistance under v2).
    with pytest.raises(ValueError, match="stale TPM assistance.*spec v1.*active spec is v2"):
        role_failure_log.render_active_tpm_response(
            repo, "T1", file="src/app.js", spec_version=2, assignment_fingerprint="fp-v1"
        )

    # Mismatched assignment_fingerprint MUST fail closed.
    with pytest.raises(ValueError, match="mismatched assignment_fingerprint"):
        role_failure_log.render_active_tpm_response(
            repo, "T1", file="src/app.js", spec_version=1, assignment_fingerprint="fp-v1-revised"
        )

    # CLI `render-active` returns non-zero with actionable stderr (no silent empty output).
    cli_res = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "role_failure_log.py"),
            "--root",
            str(repo),
            "render-active",
            "--task-id",
            "T1",
            "--file",
            "src/app.js",
            "--spec",
            "2",
            "--fingerprint",
            "fp-v1",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_res.returncode != 0
    assert cli_res.stdout == ""
    assert "stale TPM assistance" in cli_res.stderr


def test_l5_revalidates_d319_approval_at_delivery_and_fails_closed_if_invalidated(tmp_path: Path) -> None:
    """L5 assistance passes with valid D-319 approval and fails closed at delivery if approval is revoked."""
    repo = _init_repo(tmp_path)
    esc_meta_path, meta = _setup_escalation(repo, task_id="T1", spec_version=1, fp="fp-l5")
    _seed_d319_approval(repo, "src/app.js", "CEO approved supplied code for app.js")

    l5_resp = {
        "escalation_id": meta["escalation_id"],
        "spec_version": 1,
        "task_id": "T1",
        "file": "src/app.js",
        "assignment_fingerprint": "fp-l5",
        "failure_origin": "CODER_LIMITATION",
        "explanation": "Repeated coder failures after L4 guidance.",
        "assistance_level": "L5",
        "affected_scope": "src/app.js alpha function",
        "why_ordinary_guidance_insufficient": "L4 behavioural guidance did not resolve the bug.",
        "resolution_action": "Apply CEO-approved supplied code snippet.",
        "guidance": "const result = computeSafe(x); return result;",
        "approval_ref": "CEO approved supplied code for app.js",
    }
    resp_path = tmp_path / "l5.json"
    resp_path.write_text(json.dumps(l5_resp))
    role_failure_log.apply_tpm_response(repo, resp_path, esc_meta_path)

    # Delivery succeeds while D-319 approval is valid.
    delivered = role_failure_log.render_active_tpm_response(
        repo, "T1", file="src/app.js", spec_version=1, assignment_fingerprint="fp-l5"
    )
    assert "L5" in delivered
    assert "computeSafe" in delivered

    # Revoke/invalidate D-319 approval before delivery -> delivery MUST fail closed.
    (repo / ".pipeline-exceptions.jsonl").unlink()
    with pytest.raises(ValueError, match="TPM assistance delivery blocked.*D-319"):
        role_failure_log.render_active_tpm_response(
            repo, "T1", file="src/app.js", spec_version=1, assignment_fingerprint="fp-l5"
        )


# ---------------------------------------------------------------------------
# 6. Intermediate-group L0/L1 intervention reporting & strike-reset regressions
# ---------------------------------------------------------------------------


def _extract_intermediate_l1_helper() -> str:
    text = (ROOT / "scripts" / "orchestrate.sh").read_text()
    start = text.index("# BEGIN intermediate-group L1 recovery")
    end = text.index("# END intermediate-group L1 recovery")
    return text[start:end]


def _write_group_state(
    path: Path,
    *,
    index: int,
    file: str = "src/static/app.js",
    groups: list[list[str]] | None = None,
    changes: list[dict[str, str]] | None = None,
) -> None:
    if groups is None:
        groups = [
            ["sync_controls_and_poll_status"],
            ["stop_active_thread_only"],
            ["send_isolated_stream_state"],
            ["fetch_uses_stream_controller"],
            ["finally_cleanup_per_stream"],
            ["edit_guards_per_thread"],
            ["export_sync_and_ask_again_guard"],
        ]
    if changes is None:
        changes = [
            {"id": "sync_controls_and_poll_status", "region": "status_and_sync"},
            {"id": "stop_active_thread_only", "region": "stop_handler"},
            {"id": "send_isolated_stream_state", "region": "send_start"},
            {"id": "fetch_uses_stream_controller", "region": "send_fetch"},
            {"id": "finally_cleanup_per_stream", "region": "send_finally"},
            {"id": "edit_guards_per_thread", "region": "edit_handlers"},
            {"id": "export_sync_and_ask_again_guard", "region": "exports_and_ask_again"},
        ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "index": index,
                "packet": {"file": file, "changes": changes},
                "reply": {"groups": groups},
                "stage": "coding",
                "em_interventions": 0,
            }
        )
    )


def _run_intermediate_l1_helper(
    repo: Path,
    *,
    spec: int,
    task_id: str,
    file: str,
    gstate: Path,
    strikes: int,
    hier_stage: str = "coding",
    run_id: str = "run-1",
) -> None:
    helper = _extract_intermediate_l1_helper()
    script = (
        f"set -euo pipefail\n"
        f"PLANE_DIR={json.dumps(str(ROOT))}\n"
        f"FROZEN_V={spec}\n"
        f"SWBP_RUN_ID={json.dumps(run_id)}\n"
        f"{helper}\n"
        f"record_intermediate_coder_recovery {json.dumps(task_id)} {json.dumps(file)} "
        f"{json.dumps(str(gstate))} {strikes} {json.dumps(hier_stage)}\n"
    )
    res = subprocess.run(["bash", "-c", script], cwd=repo, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_l0_all_groups_succeed_initially(tmp_path: Path) -> None:
    """1. All groups succeed initially (strikes=0) -> L0 with zero recorded events."""
    repo = _init_repo(tmp_path)
    gstate = repo / ".pipeline-state" / "hierarchy-173" / "T3"
    for idx in range(6):
        _write_group_state(gstate, index=idx)
        _run_intermediate_l1_helper(
            repo, spec=173, task_id="T3", file="src/static/app.js", gstate=gstate, strikes=0
        )

    summary = role_failure_log.summarize_role_failures(repo, spec=173)
    assert summary["highest_intervention_level"] == "L0"
    assert summary["events_count"] == 0
    assert summary["completed_without_escalation"] is True
    assert summary["coder_self_recovery"] == {"attempts": 0, "recovered": 0, "rate": None}
    assert summary["by_task"] == {}
    assert summary["by_file"] == {}


def test_l1_single_intermediate_group_failure_and_recovery(tmp_path: Path) -> None:
    """2. One intermediate-group failure and recovery -> L1 even after strike reset."""
    repo = _init_repo(tmp_path)
    gstate = repo / ".pipeline-state" / "hierarchy-173" / "T3"

    # Group 0 fails strike 1 then recovers on strike 2 (strikes=1 before reset).
    _write_group_state(gstate, index=0)
    _run_intermediate_l1_helper(
        repo, spec=173, task_id="T3", file="src/static/app.js", gstate=gstate, strikes=1
    )
    # Subsequent groups succeed on strike 1 (strikes=0).
    for idx in range(1, 6):
        _write_group_state(gstate, index=idx)
        _run_intermediate_l1_helper(
            repo, spec=173, task_id="T3", file="src/static/app.js", gstate=gstate, strikes=0
        )

    summary = role_failure_log.summarize_role_failures(repo, spec=173)
    assert summary["highest_intervention_level"] == "L1"
    assert summary["events_count"] == 1
    assert summary["completed_without_escalation"] is True
    assert summary["coder_self_recovery"] == {"attempts": 1, "recovered": 1, "rate": 1.0}
    assert summary["failures_by_origin"]["CODER_LIMITATION"] == 1
    assert summary["by_task"]["T3"]["highest_intervention_level"] == "L1"
    assert summary["by_task"]["T3"]["coder_self_recovery"] == {"attempts": 1, "recovered": 1, "rate": 1.0}
    assert summary["by_file"]["src/static/app.js"]["highest_intervention_level"] == "L1"
    assert summary["by_file"]["src/static/app.js"]["tasks"] == ["T3"]


def test_l1_two_intermediate_group_recoveries_in_one_file_testchat_v173_shape(tmp_path: Path) -> None:
    """3. Two separate intermediate-group failures and recoveries in one file -> L1, two recoveries."""
    repo = _init_repo(tmp_path)
    gstate = repo / ".pipeline-state" / "hierarchy-173" / "T3"

    # Matches TestChat v173 T3 (src/static/app.js):
    # - Group 0 (status_and_sync): 1 failure then recovery
    # - Groups 1, 2, 3, 5: routine first-try pass (strikes=0)
    # - Group 4 (send_finally): 1 failure then recovery
    for idx, strikes in [(0, 1), (1, 0), (2, 0), (3, 0), (4, 1), (5, 0)]:
        _write_group_state(gstate, index=idx)
        _run_intermediate_l1_helper(
            repo, spec=173, task_id="T3", file="src/static/app.js", gstate=gstate, strikes=strikes
        )

    events = role_failure_log.load_events(repo, spec=173)
    assert len(events) == 2
    assert [e["group_index"] for e in events] == [0, 4]
    assert events[0]["obligation_ids"] == ["sync_controls_and_poll_status"]
    assert events[1]["obligation_ids"] == ["finally_cleanup_per_stream"]
    assert "status_and_sync" in events[0]["assignment_ref"]
    assert "send_finally" in events[1]["assignment_ref"]

    summary = role_failure_log.summarize_role_failures(repo, spec=173)
    assert summary["highest_intervention_level"] == "L1"
    assert summary["events_count"] == 2
    assert summary["completed_without_escalation"] is True
    assert summary["coder_self_recovery"] == {"attempts": 2, "recovered": 2, "rate": 1.0}
    assert summary["em_recovery"] == {"attempts": 0, "recovered": 0, "failed": 0, "rate": None}
    assert summary["by_task"]["T3"]["coder_self_recovery"] == {"attempts": 2, "recovered": 2, "rate": 1.0}
    assert summary["by_file"]["src/static/app.js"]["coder_self_recovery"] == {
        "attempts": 2,
        "recovered": 2,
        "rate": 1.0,
    }


def test_l2_failed_coder_recovery_followed_by_em_recovery(tmp_path: Path) -> None:
    """4. Failed coder recovery followed by EM recovery -> L2 without double-counting EM attempts."""
    repo = _init_repo(tmp_path)
    gstate = repo / ".pipeline-state" / "hierarchy-173" / "T3"

    # EM corrective-stage intermediate group must NOT emit spurious L1 events.
    _write_group_state(gstate, index=2)
    _run_intermediate_l1_helper(
        repo,
        spec=173,
        task_id="T3",
        file="src/static/app.js",
        gstate=gstate,
        strikes=1,
        hier_stage="corrective",
    )
    assert role_failure_log.load_events(repo, spec=173) == []

    # Failed coder recovery triggers EM corrective start (L2 in_progress), then acceptance passes (L2 verified_pass).
    role_failure_log.record_event(
        repo,
        spec_version=173,
        task_id="T3",
        file="src/static/app.js",
        diagnosing_role="em",
        failure_origin="CODER_LIMITATION",
        explanation="EM corrective recovery started (coder_error)",
        coder_recovery={"attempted": True, "outcome": "failed"},
        em_intervention={"attempted": True, "outcome": "in_progress", "verdict": "coder_error"},
        assistance_level="L2",
        resolution_status="in_progress",
        dedupe_key="v173:T3:src/static/app.js:em-start:1:L2:in_progress",
    )
    role_failure_log.record_event(
        repo,
        spec_version=173,
        task_id="T3",
        file="src/static/app.js",
        diagnosing_role="em",
        failure_origin="CODER_LIMITATION",
        explanation="Task passed after bounded EM corrective recovery (coder_error)",
        em_intervention={"attempted": True, "outcome": "recovered", "verdict": "coder_error"},
        assistance_level="L2",
        verification_result="acceptance_pass",
        resolution_status="verified_pass",
        dedupe_key="v173:T3:src/static/app.js:acceptance:L2:verified_pass",
    )

    summary = role_failure_log.summarize_role_failures(repo, spec=173)
    assert summary["highest_intervention_level"] == "L2"
    assert summary["completed_without_escalation"] is False
    assert summary["coder_self_recovery"] == {"attempts": 1, "recovered": 0, "rate": 0.0}
    assert summary["em_recovery"] == {"attempts": 1, "recovered": 1, "failed": 0, "rate": 1.0}
    assert summary["failures_by_origin"]["CODER_LIMITATION"] == 1
    assert summary["by_task"]["T3"]["highest_intervention_level"] == "L2"
    assert summary["by_task"]["T3"]["em_recovery"] == {"attempts": 1, "recovered": 1, "failed": 0, "rate": 1.0}


def test_resume_and_replay_do_not_double_count(tmp_path: Path) -> None:
    """5. Resumed invocations and replayed JSONL lines do not double-count recoveries."""
    repo = _init_repo(tmp_path)
    gstate = repo / ".pipeline-state" / "hierarchy-173" / "T3"
    _write_group_state(gstate, index=0)

    # Simulate resume/replay calling the helper twice for the same group.
    _run_intermediate_l1_helper(
        repo, spec=173, task_id="T3", file="src/static/app.js", gstate=gstate, strikes=1, run_id="run-1"
    )
    _run_intermediate_l1_helper(
        repo, spec=173, task_id="T3", file="src/static/app.js", gstate=gstate, strikes=1, run_id="run-2"
    )
    log_path = repo / role_failure_log.LOG_REL
    lines = log_path.read_text().splitlines()
    assert len(lines) == 1

    # Also simulate raw JSONL replay (duplicate line appended externally).
    log_path.write_text("\n".join(lines + lines) + "\n")
    summary = role_failure_log.summarize_role_failures(repo, spec=173)
    assert summary["events_count"] == 1
    assert summary["highest_intervention_level"] == "L1"
    assert summary["coder_self_recovery"] == {"attempts": 1, "recovered": 1, "rate": 1.0}


def test_l1_intermediate_reporting_survives_pipeline_state_teardown(tmp_path: Path) -> None:
    """6. Assessment and closing report preserve L1 intermediate recoveries after .pipeline-state teardown."""
    repo = _init_repo(tmp_path)
    gstate = repo / ".pipeline-state" / "hierarchy-173" / "T3"
    for idx, strikes in [(0, 1), (4, 1)]:
        _write_group_state(gstate, index=idx)
        _run_intermediate_l1_helper(
            repo, spec=173, task_id="T3", file="src/static/app.js", gstate=gstate, strikes=strikes
        )

    # Simulate finalize_success tearing down .pipeline-state before metrics-report runs.
    shutil.rmtree(repo / ".pipeline-state")
    assert not (repo / ".pipeline-state").exists()

    assessment = metrics_report.compute_assessment(repo, "HEAD", "v173")
    rf = assessment["role_failures"]
    assert rf["highest_intervention_level"] == "L1"
    assert rf["events_count"] == 2
    assert rf["completed_without_escalation"] is True
    assert rf["coder_self_recovery"] == {"attempts": 2, "recovered": 2, "rate": 1.0}
    assert rf["by_task"]["T3"]["coder_self_recovery"] == {"attempts": 2, "recovered": 2, "rate": 1.0}
    assert rf["by_file"]["src/static/app.js"]["coder_self_recovery"] == {
        "attempts": 2,
        "recovered": 2,
        "rate": 1.0,
    }

    report = metrics_report.closing_report(assessment, [], None)
    assert "Intervention and role accountability" in report
    assert "highest intervention level: L1 (completed without escalation: yes)" in report
    assert "coder self-recovery: 2/2 (1.0)" in report


