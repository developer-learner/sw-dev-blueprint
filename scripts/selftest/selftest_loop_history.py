#!/usr/bin/env python3
"""Self-tests for P1 (evidence correctness) and P2 (mechanical loop logging)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import loop_history  # noqa: E402
import role_failure_log  # noqa: E402


def _load_metrics_report():
    spec = importlib.util.spec_from_file_location("metrics_report", SCRIPTS_DIR / "metrics-report.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Selftest"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "selftest@example.invalid"], check=True)
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "app.js").write_text("// init\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "[refreeze v239] init"], check=True)


def test_secret_redaction_scrubs_credentials() -> None:
    cred_url = "https" + "://" + "user" + ":" + "s3cr3tpass" + "@example.invalid/repo.git"
    raw = (
        "Authorization: Bearer super_secret_token_123456\n"
        "OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz1234\n"
        "ghp_1234567890abcdefghijklmnopqrstuv\n"
        + cred_url + "\n"
        "-----BEGIN PRIVATE KEY-----\nMIIBVQIBADANBgkqhkiG9w0BAQ==\n-----END PRIVATE KEY-----\n"
    )
    scrubbed = loop_history.sanitize_text(raw, limit=0)
    assert "super_secret_token_123456" not in scrubbed
    assert "sk-proj-abcdefghijklmnopqrstuvwxyz1234" not in scrubbed
    assert "ghp_1234567890abcdefghijklmnopqrstuv" not in scrubbed
    assert "s3cr3tpass" not in scrubbed
    assert "MIIBVQIBADANBgkqhkiG9w0BAQ==" not in scrubbed
    assert "[REDACTED:auth_header]" in scrubbed
    assert "[REDACTED:env_secret]" in scrubbed
    assert "[REDACTED:api_key]" in scrubbed
    assert "[REDACTED:url_cred]" in scrubbed
    assert "[REDACTED:private_key]" in scrubbed


def test_dedupe_and_interrupted_detection(tmp_path: Path) -> None:
    s1 = loop_history.record_event(
        tmp_path,
        event_type="coder_attempt_started",
        dedupe_key="run1:T4:a1:started",
        context={"spec_version": 239, "run_id": "run1", "task_id": "T4", "attempt": 1},
        actor={"role": "coder", "stage": "coder_routine"},
        observed={"execution_status": "started"},
        source_kind="synthetic",
    )
    assert s1 is not None
    # Replay duplicate must return the original row without duplicating JSONL lines.
    s1_dup = loop_history.record_event(
        tmp_path,
        event_type="coder_attempt_started",
        dedupe_key="run1:T4:a1:started",
        context={"spec_version": 239, "run_id": "run1", "task_id": "T4", "attempt": 1},
        actor={"role": "coder", "stage": "coder_routine"},
        observed={"execution_status": "started"},
        source_kind="synthetic",
    )
    assert s1_dup is not None and s1_dup["event_id"] == s1["event_id"]
    assert len(loop_history.load_events(tmp_path, dedupe=False)) == 1

    # Unfinished started event is detected as interrupted.
    interrupted = loop_history.find_interrupted(tmp_path, run_id="run1")
    assert len(interrupted) == 1
    assert interrupted[0]["event_id"] == s1["event_id"]

    # Recording matching finished event clears interrupted status.
    loop_history.record_event(
        tmp_path,
        event_type="coder_attempt_finished",
        dedupe_key="run1:T4:a1:finished",
        parent_event_id=s1["event_id"],
        context={"spec_version": 239, "run_id": "run1", "task_id": "T4", "attempt": 1},
        actor={"role": "coder", "stage": "coder_routine"},
        observed={"execution_status": "no_changes", "verification": {"status": "not_yet_verified"}},
        source_kind="synthetic",
    )
    assert loop_history.find_interrupted(tmp_path, run_id="run1") == []


def test_planted_faults_misleading_recovery_and_malformed_jsonl(tmp_path: Path, capsys) -> None:
    # Misleading verified_recovered=true without verified_pass must be downgraded.
    row = loop_history.record_event(
        tmp_path,
        event_type="em_intervention_finished",
        dedupe_key="run1:T4:em1:finished",
        context={"spec_version": 239, "run_id": "run1", "task_id": "T4"},
        observed={"execution_status": "succeeded", "verification": {"status": "not_yet_verified"}},
        diagnosis={"source": "model_em", "verdict": "coder_error", "escalate_to_tpm": False},
        recovery={"recovery_layer": "L2_em_corrective", "attempted": True, "verified_recovered": True},
        source_kind="synthetic",
    )
    assert row is not None
    assert row["recovery"]["verified_recovered"] is False
    assert row["recovery"]["attempted"] is True
    err = capsys.readouterr().err
    assert "evidence-gap" in err

    # Malformed line is skipped with warning instead of crashing load_events.
    log_path = tmp_path / loop_history.LOG_REL
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write("{not valid json\n")
    loaded = loop_history.load_events(tmp_path)
    assert len(loaded) == 1
    assert "evidence-gap" in capsys.readouterr().err


def test_preserve_artifact_and_symlink_rejection(tmp_path: Path) -> None:
    src = tmp_path / ".pipeline-state" / "diagnosis-T4.json"
    src.parent.mkdir(parents=True)
    src.write_text(json.dumps({"verdict": "coder_error", "token": "sk-proj-secretsecretsecretsecret"}), encoding="utf-8")

    rel = loop_history.preserve_artifact(tmp_path, src, run_id="run-v239", label="diagnosis-T4-em1.json")
    assert rel == ".measurement/artifacts/run-v239/diagnosis-T4-em1.json"
    saved = (tmp_path / rel).read_text(encoding="utf-8")
    assert "sk-proj-secretsecretsecretsecret" not in saved
    assert "coder_error" in saved

    # Symlink artifact is rejected cleanly.
    sym = tmp_path / "sym.json"
    os.symlink(src, sym)
    assert loop_history.preserve_artifact(tmp_path, sym, run_id="run-v239", label="bad.json") == ""


def test_logging_failure_warns_without_raising(tmp_path: Path, capsys) -> None:
    # Symlink target forces record_event to fail closed on write, warning visibly.
    meas = tmp_path / ".measurement"
    meas.mkdir(parents=True)
    os.symlink(tmp_path / "nowhere.jsonl", meas / "loop-events.jsonl")
    res = loop_history.record_event(
        tmp_path,
        event_type="coder_attempt_started",
        dedupe_key="fail:1",
        context={"run_id": "r1"},
        observed={"execution_status": "started"},
        source_kind="synthetic",
    )
    assert res is None
    assert "WARNING [evidence-gap]" in capsys.readouterr().err


def test_p1_snapshot_survives_pipeline_state_cleanup(tmp_path: Path) -> None:
    mr = _load_metrics_report()
    hdir = tmp_path / ".pipeline-state" / "hierarchy-239"
    hdir.mkdir(parents=True)
    (hdir / "T4").write_text(
        json.dumps(
            {
                "stage": "acceptance",
                "em_interventions": 1,
                "recovery_history": [
                    {"intervention": 1, "verdict": "coder_error", "briefs_issued": 6, "outcome": "succeeded"}
                ],
                "corrective_results": [
                    {"id": f"CB{i}", "region": "gesture_handlers", "status": "applied", "attempt": i + 2}
                    for i in range(1, 7)
                ],
            }
        ),
        encoding="utf-8",
    )
    snap = loop_history.snapshot_hierarchy_recovery(tmp_path, 239, run_id="20270101T122354Z-eb89b4")
    assert snap["interventions"] == 1
    assert snap["briefs_issued"] == 6
    assert snap["briefs_applied"] == 6
    assert snap["recoveries_succeeded"] == 1

    # Simulate finalize_success teardown deleting .pipeline-state.
    for p in sorted(hdir.rglob("*"), reverse=True):
        p.unlink() if p.is_file() else p.rmdir()
    hdir.rmdir()
    (tmp_path / ".pipeline-state").rmdir()

    stats = mr.hierarchy_recovery_stats(tmp_path, 239)
    assert stats["interventions"] == 1
    assert stats["briefs_issued"] == 6
    assert stats["briefs_applied"] == 6
    assert stats["recoveries_succeeded"] == 1
    assert stats["recoveries_failed"] == 0


def test_p1_first_attempt_stats_handles_multigroup_hierarchical_tasks(tmp_path: Path) -> None:
    mr = _load_metrics_report()
    _init_git_repo(tmp_path)
    start_sha = subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()

    # T1: 2 sequential hierarchical groups, zero failures -> first_attempt PASS
    for att in (1, 2):
        (tmp_path / "src" / "app.js").write_text(f"// T1 {att}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(tmp_path), "add", "src/app.js"], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", f"[task T1] attempt {att}"], check=True)

    # T4: failed attempt + EM recovery -> NOT first_attempt
    (tmp_path / "src" / "app.js").write_text("// T4 fix\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "src/app.js"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "[task T4] attempt 3"], check=True)
    role_failure_log.record_event(
        tmp_path,
        spec_version=239,
        run_id="r7",
        task_id="T4",
        file="src/app.js",
        diagnosing_role="em",
        failure_origin="CODER_LIMITATION",
        explanation="EM corrective recovery started",
        assistance_level="L2",
        resolution_status="in_progress",
        em_intervention={"attempted": True, "outcome": "in_progress", "verdict": "coder_error"},
    )

    arch = tmp_path / ".coder-archive"
    arch.mkdir()
    for name in ("239.T1.0.1.meta", "239.T1.0.2.meta", "239.T4.0.1.meta", "239.T4.0.2.meta", "239.T4.0.3.meta"):
        (arch / name).write_text("outcome=ok\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(tmp_path), "commit", "--allow-empty", "-q", "-m", "[success] spec v239"], check=True)
    res = mr.first_attempt_stats(tmp_path, "HEAD", start_sha, 239, {"T1", "T4"})
    assert res["tasks_total"] == 2
    assert res["first_attempt_passed"] == 1
    assert res["rate"] == 0.5


def test_orchestrate_wires_deferred_recovery_and_snapshot() -> None:
    text = (SCRIPTS_DIR / "orchestrate.sh").read_text(encoding="utf-8")
    assert "record_task_verified_pass()" in text
    assert text.count('record_task_verified_pass "$id" "$file"') >= 3
    assert "snapshot-hierarchy" in text
    assert "--event-type run_started" in text
    assert "--event-type run_finished" in text
    assert "--event-type coder_attempt_started" in text
    assert "--event-type coder_attempt_finished" in text
    assert "--event-type task_verification_finished" in text
    assert 'rejected-${id}-a${attempt}.diff' in text


def test_coder_attempt_lifecycle_noop_and_em_recovery_chain(tmp_path: Path) -> None:
    # AC2 + AC3: every attempt accounted for (failed + rejected diff, EM correction,
    # successful intermediate commits with task_completed=False, no-op pass, verified pass).
    run_ev = loop_history.record_event(
        tmp_path,
        event_type="run_started",
        dedupe_key="v239:r1:run:started",
        context={"spec_version": 239, "run_id": "r1"},
        actor={"role": "pipeline", "stage": "start"},
        observed={"execution_status": "started"},
        source_kind="synthetic",
    )
    assert run_ev is not None

    rej = tmp_path / ".pipeline-state" / "rej.diff"
    rej.parent.mkdir(parents=True)
    rej.write_text("--- a/src/static/touch.js\n+++ b/src/static/touch.js\n+const token = 'sk-proj-secret1234567890abcd';\n", encoding="utf-8")
    rej_ref = loop_history.preserve_artifact(tmp_path, rej, run_id="r1", label="rejected-T4-a1.diff")
    assert rej_ref.startswith(".measurement/artifacts/r1/")
    assert "secret1234567890abcd" not in (tmp_path / rej_ref).read_text(encoding="utf-8")

    a1s = loop_history.record_event(
        tmp_path, event_type="coder_attempt_started", dedupe_key="v239:r1:T4:a1:started",
        parent_event_id=run_ev["event_id"],
        context={"spec_version": 239, "run_id": "r1", "task_id": "T4", "attempt": 1},
        actor={"role": "coder", "stage": "coder_routine"},
        observed={"execution_status": "started"}, source_kind="synthetic",
    )
    assert a1s is not None
    loop_history.record_event(
        tmp_path, event_type="coder_attempt_finished", dedupe_key="v239:r1:T4:a1:finished",
        parent_event_id=a1s["event_id"],
        context={"spec_version": 239, "run_id": "r1", "task_id": "T4", "attempt": 1},
        actor={"role": "coder", "stage": "coder_routine"},
        observed={"execution_status": "failed", "catch_gate": "apply-edit-blocks", "verification": {"status": "not_run"}},
        artifacts={"rejected_diff_ref": rej_ref}, source_kind="synthetic",
    )
    em_ev = loop_history.record_event(
        tmp_path, event_type="em_intervention_finished", dedupe_key="v239:r1:T4:em1:finished",
        parent_event_id=a1s["event_id"],
        context={"spec_version": 239, "run_id": "r1", "task_id": "T4"},
        actor={"role": "em", "stage": "em_diagnosis"},
        observed={"execution_status": "succeeded", "verification": {"status": "not_yet_verified"}},
        diagnosis={"source": "model_em", "verdict": "coder_error", "escalate_to_tpm": False},
        recovery={"recovery_layer": "L2_em_corrective", "attempted": True, "verified_recovered": False},
        source_kind="synthetic",
    )
    assert em_ev is not None and em_ev["recovery"]["verified_recovered"] is False
    # Intermediate successful attempt where task is not yet complete.
    loop_history.record_event(
        tmp_path, event_type="coder_attempt_finished", dedupe_key="v239:r1:T4:a2:finished",
        parent_event_id=em_ev["event_id"],
        context={"spec_version": 239, "run_id": "r1", "task_id": "T4", "attempt": 2},
        actor={"role": "coder", "stage": "coder_corrective"},
        observed={
            "execution_status": "succeeded", "file_changed": True,
            "verification": {"status": "not_yet_verified"},
            "task_progress": {"task_completed": False, "more_groups_remaining": True},
        },
        source_kind="synthetic",
    )
    # Final no-op pass followed by verified pass.
    loop_history.record_event(
        tmp_path, event_type="coder_attempt_finished", dedupe_key="v239:r1:T4:a3:finished",
        parent_event_id=em_ev["event_id"],
        context={"spec_version": 239, "run_id": "r1", "task_id": "T4", "attempt": 3},
        actor={"role": "coder", "stage": "coder_corrective"},
        observed={
            "execution_status": "no_changes", "file_changed": False,
            "verification": {"status": "not_yet_verified"},
            "task_progress": {"task_completed": False, "more_groups_remaining": False},
        },
        source_kind="synthetic",
    )
    ver_ev = loop_history.record_event(
        tmp_path, event_type="task_verification_finished", dedupe_key="v239:r1:T4:verified_pass",
        parent_event_id=em_ev["event_id"],
        context={"spec_version": 239, "run_id": "r1", "task_id": "T4"},
        actor={"role": "pipeline", "stage": "acceptance"},
        observed={"execution_status": "succeeded", "verification": {"status": "verified_pass"}, "task_progress": {"task_completed": True}},
        recovery={"recovery_layer": "L2_em_corrective", "attempted": True, "verified_recovered": True},
        source_kind="synthetic",
    )
    assert ver_ev is not None and ver_ev["recovery"]["verified_recovered"] is True
    loop_history.record_event(
        tmp_path, event_type="run_finished", dedupe_key="v239:r1:run:finished",
        parent_event_id=run_ev["event_id"],
        context={"spec_version": 239, "run_id": "r1"},
        actor={"role": "pipeline", "stage": "exit"},
        observed={"execution_status": "succeeded", "exit_code": 0},
        source_kind="synthetic",
    )
    summary = loop_history.summarize_events(tmp_path, spec=239, run_id="r1")
    assert summary["events_count"] == 8
    assert summary["interrupted_count"] == 0


def test_planted_fault_dangling_artifact_ref_warns(tmp_path: Path, capsys) -> None:
    missing = tmp_path / ".pipeline-state" / "diagnosis-T4.json"
    ref = loop_history.preserve_artifact(tmp_path, missing, run_id="r1", label="diagnosis-T4.json")
    assert ref == ""
    assert "WARNING [evidence-gap]" in capsys.readouterr().err


def test_archived_v239_run7_reconstructible_and_gaps_explicit() -> None:
    # AC1: validate directly against archived Everything v239 Run 7 when present locally.
    run7_dir = Path("/Users/arc.elixir/dev/.scratch/out-everything_v239_hbp_exp/20270101T122301Z-59824")
    if not run7_dir.is_dir():
        return
    telem_path = run7_dir / "vm_evidence" / ".measurement_llm-telemetry.jsonl"
    rf_path = run7_dir / "vm_evidence" / ".measurement_role-failures.jsonl"
    assess_path = run7_dir / "host_copy_evidence" / "assessment-v239.json"
    assert telem_path.is_file() and rf_path.is_file() and assess_path.is_file()

    # Historical gap: host copy lacked role-failures.jsonl because vm-sync did not pull it before this change.
    assert not (run7_dir / "host_copy_evidence" / ".measurement_role-failures.jsonl").exists()

    telem = [json.loads(ln) for ln in telem_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(telem) == 18
    assert sum(int(r.get("total_tokens") or 0) for r in telem) == 189_586

    rf = [json.loads(ln) for ln in rf_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    # Historical gap: T4 role failure stayed stuck at in_progress with dangling .pipeline-state/diagnosis-T4.json.
    assert any(r.get("task_id") == "T4" and r.get("resolution_status") == "in_progress" for r in rf)
    assert any(str(r.get("evidence_ref") or "").startswith(".pipeline-state/") for r in rf)

    assess = json.loads(assess_path.read_text(encoding="utf-8"))
    # Historical gap: pre-fix assessment lost hierarchy brief counts after .pipeline-state cleanup.
    assert assess["hierarchy_recovery"]["briefs_issued"] == 0
    assert assess["em_interventions"]["resolved"] == 1


def test_overhead_measurement_is_bounded(tmp_path: Path) -> None:
    t0 = time.perf_counter()
    for i in range(50):
        loop_history.record_event(
            tmp_path,
            event_type="coder_attempt_finished",
            dedupe_key=f"bench:T1:a{i}:finished",
            context={"spec_version": 1, "run_id": "bench", "task_id": "T1", "attempt": i},
            actor={"role": "coder", "stage": "coder_routine", "model": "test-model"},
            metrics={"duration_ms": 1000, "total_tokens": 500},
            observed={"execution_status": "succeeded", "verification": {"status": "not_yet_verified"}},
            source_kind="synthetic",
        )
    elapsed_ms = (time.perf_counter() - t0) * 1000
    size_bytes = (tmp_path / loop_history.LOG_REL).stat().st_size
    assert size_bytes < 100_000
    assert elapsed_ms < 5_000
