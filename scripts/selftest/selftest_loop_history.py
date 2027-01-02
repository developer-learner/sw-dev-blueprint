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
        "+API_KEY=dummy-diff-secret-value-987654\n"
        'API_KEY="dummy-quoted-secret-value-112233"\n'
        '{"api_key": "dummy-json-secret-value-445566", "total_tokens": 165}\n'
        "error: failed with API_KEY=dummy-inline-secret-778899 and total_tokens=165\n"
        "ghp_1234567890abcdefghijklmnopqrstuv\n"
        + cred_url + "\n"
        "-----BEGIN PRIVATE KEY-----\nMIIBVQIBADANBgkqhkiG9w0BAQ==\n-----END PRIVATE KEY-----\n"
    )
    scrubbed = loop_history.sanitize_text(raw, limit=0)
    assert "super_secret_token_123456" not in scrubbed
    assert "sk-proj-abcdefghijklmnopqrstuvwxyz1234" not in scrubbed
    assert "dummy-diff-secret-value-987654" not in scrubbed
    assert "dummy-quoted-secret-value-112233" not in scrubbed
    assert "dummy-json-secret-value-445566" not in scrubbed
    assert "dummy-inline-secret-778899" not in scrubbed
    assert "ghp_1234567890abcdefghijklmnopqrstuv" not in scrubbed
    assert "s3cr3tpass" not in scrubbed
    assert "MIIBVQIBADANBgkqhkiG9w0BAQ==" not in scrubbed
    assert '"total_tokens": 165' in scrubbed
    assert "total_tokens=165" in scrubbed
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

    # T1: 2 sequential hierarchical groups with positive hierarchical evidence, zero failures -> first_attempt PASS
    for att in (1, 2):
        (tmp_path / "src" / "app.js").write_text(f"// T1 {att}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(tmp_path), "add", "src/app.js"], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", f"[task T1] attempt {att}"], check=True)
        loop_history.record_event(
            tmp_path,
            event_type="coder_attempt_finished",
            dedupe_key=f"v239:r7:T1:a{att}:finished",
            context={"spec_version": 239, "run_id": "r7", "task_id": "T1", "attempt": att, "hier_stage": "coding"},
            actor={"role": "coder", "stage": "coder_routine"},
            observed={
                "execution_status": "succeeded",
                "verification": {"status": "not_yet_verified"},
                "task_progress": {"task_completed": False, "more_groups_remaining": att == 1},
            },
        )

    # T2: 2 commits WITHOUT hierarchical evidence (legacy non-hierarchical repair) -> NOT first_attempt
    for att in (1, 2):
        (tmp_path / "src" / "app.js").write_text(f"// T2 {att}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(tmp_path), "add", "src/app.js"], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", f"[task T2] attempt {att}"], check=True)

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
    res = mr.first_attempt_stats(tmp_path, "HEAD", start_sha, 239, {"T1", "T2", "T4"})
    assert res["tasks_total"] == 3
    assert res["first_attempt_passed"] == 1
    assert res["rate"] == round(1 / 3, 4)


def test_orchestrate_wires_deferred_recovery_and_snapshot() -> None:
    text = (SCRIPTS_DIR / "orchestrate.sh").read_text(encoding="utf-8")
    assert "record_task_verified_pass()" in text
    assert text.count('record_task_verified_pass "$id" "$file"') >= 3
    assert "--snapshot-hierarchy" in text
    assert "_lh_append_raw" in text
    assert "_lh_finalize" in text
    assert "SWBP_EXEC_SEQ" in text
    assert "SWBP_EXEC_ID" in text
    assert r'\"event_type\":\"run_started\"' in text
    assert r'\"event_type\":\"run_finished\"' in text
    assert r'\"event_type\":\"coder_attempt_started\"' in text
    assert r'\"event_type\":\"coder_attempt_finished\"' in text
    assert r'\"event_type\":\"task_verification_finished\"' in text
    assert 'rejected-${id}-a${attempt}.diff' in text
    # Zero per-event Python record subprocesses during execution.
    assert 'loop_history.py" record' not in text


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


# ---------------------------------------------------------------------------
# Real orchestrate.sh E2E integration tests (socket-free offline harness)
# ---------------------------------------------------------------------------

_LLM_STUB_SH = r'''#!/usr/bin/env bash
set -euo pipefail
ROLE="${1:-coder}"
# Consume stdin so caller pipes never SIGPIPE.
PROMPT_TXT=$(cat)
if [ "$PROMPT_TXT" = "SMOKE_OK" ]; then
  printf 'SMOKE_OK\n'
  exit 0
fi
python3 - "$ROLE" "$SWBP_SIM_LLM_QUEUE" "$SWBP_SIM_LLM_COUNT" "${SWBP_LLM_META_OUT:-}" "${SWBP_LLM_TELEMETRY_OUT:-}" <<'PYSTUB'
import json, pathlib, sys
role, qpath, cpath, meta_out, telem_out = sys.argv[1:6]
qp = pathlib.Path(qpath)
cp = pathlib.Path(cpath)
queue = json.loads(qp.read_text(encoding="utf-8"))
if not queue:
    sys.stderr.write(f"llm-call stub: queue exhausted for role={role}\n")
    sys.exit(65)
reply = queue.pop(0)
qp.write_text(json.dumps(queue), encoding="utf-8")
cnt = int(cp.read_text(encoding="utf-8").strip()) if cp.exists() else 0
cnt += 1
cp.write_text(str(cnt), encoding="utf-8")
model = "sim-coder" if role == "coder" else "sim-em"
if meta_out:
    mp = pathlib.Path(meta_out)
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(
        f"call_id=sim-{cnt}\nmodel={model}\nprompt_tokens=120\ncompletion_tokens=45\ntotal_tokens=165\noutcome=ok\n",
        encoding="utf-8",
    )
if telem_out:
    tp = pathlib.Path(telem_out)
    tp.parent.mkdir(parents=True, exist_ok=True)
    with tp.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "call_id": f"sim-{cnt}", "role": role, "model": model,
            "prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165,
        }) + "\n")
sys.stdout.write(reply)
PYSTUB
'''

_CURL_STUB_SH = r'''#!/usr/bin/env bash
printf '{"data":[{"id":"sim-coder"},{"id":"sim-em"}]}\n'
'''


def _setup_offline_orchestrate_env(tmp_path: Path, replies: list[str]) -> tuple[Path, Path, dict[str, str], Path]:
    import os

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import lifecycle  # noqa: E402

    builder = lifecycle.make_builder(tmp_path, source=SCRIPTS_DIR.parent)
    llm_stub = builder / "scripts" / "llm-call.sh"
    llm_stub.write_text(_LLM_STUB_SH, encoding="utf-8")
    llm_stub.chmod(0o755)
    subprocess.run(["git", "-C", str(builder), "add", "scripts/llm-call.sh"], check=True)
    subprocess.run(["git", "-C", str(builder), "commit", "-q", "-m", "stub llm-call"], check=True)

    shim = tmp_path / "bin"
    shim.mkdir(parents=True, exist_ok=True)
    for name, body in (("uname", "#!/bin/sh\necho Linux\n"), ("curl", _CURL_STUB_SH)):
        p = shim / name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)

    queue_file = tmp_path / "llm-queue.json"
    count_file = tmp_path / "llm-count.txt"
    queue_file.write_text(json.dumps(replies), encoding="utf-8")
    count_file.write_text("0", encoding="utf-8")

    repo = tmp_path / "app"
    repo.mkdir()
    lifecycle.git(repo, "init", "-q", "-b", "main")
    lifecycle.identity(repo)
    (repo / ".swbp").write_text(
        f"repo=developer-learner/sw-dev-blueprint\nref={lifecycle.git(builder, 'rev-parse', 'HEAD')}\ntrack=main\n",
        encoding="utf-8",
    )
    (repo / ".gate-paths").write_text("build=src/\ntest=tests/\n", encoding="utf-8")
    (repo / ".gitignore").write_text(
        ".pipeline-state/\n.measurement/\n.catch-ledger.json\n.cache/\n.em-archive/\n"
        ".coder-archive/\n__pycache__/\nscripts/.approved/incoming/\n",
        encoding="utf-8",
    )
    (repo / "requirements.txt").write_text("", encoding="utf-8")
    (repo / "tasks").mkdir()
    (repo / "tasks" / "CURRENT.md").write_text("# Status\n", encoding="utf-8")
    lifecycle.commit_all(repo, "app")

    extra_path = "/opt/homebrew/bin:" if Path("/opt/homebrew/bin").is_dir() else ""
    env = {
        **os.environ,
        "PATH": f"{shim}:{Path(sys.executable).parent}:{extra_path}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "SIM_PYTHON": sys.executable,
        "SIM_PODMAN_DOWN": str(tmp_path / "podman-down"),
        "SANDBOX_LLM_HOST": "127.0.0.1",
        "SANDBOX_LLM_PORT": "18080",
        "SWBP_EM_MODEL": "sim-em",
        "SWBP_CODER_MODEL": "sim-coder",
        "SWBP_DASHBOARD": "0",
        "SWBP_SIM_LLM_QUEUE": str(queue_file),
        "SWBP_SIM_LLM_COUNT": str(count_file),
    }
    for k in [k for k in env if k.startswith("GIT_")]:
        del env[k]
    return builder, repo, env, count_file


def _stage_and_refreeze(builder: Path, repo: Path, env: dict[str, str]) -> None:
    incoming = repo / "scripts" / ".approved" / "incoming"
    (incoming / "tests").mkdir(parents=True, exist_ok=True)
    (incoming / "PRD.md").write_text("# PRD\n\n## Acceptance criteria\n\n- AC-1: add(a, b) returns a + b.\n", encoding="utf-8")
    (incoming / "ERD.md").write_text("# ERD\n\n## Architecture\n\n`src/calc.py` exports `add(a, b)`.\n", encoding="utf-8")
    (incoming / "ERD-DELTA.md").write_text(
        "# ERD-DELTA v1\n\n"
        "## Changed acceptance criteria\n\nAC-1: add(a, b) returns a + b.\n\n"
        "## Superseded acceptance criteria\n\nNone.\n\n"
        "## Changed files\n\n- `src/calc.py`\n\n"
        "## Test-to-file mapping\n\n* `tests/test_calc.py::test_add` -> `src/calc.py`\n\n"
        "## Task DAG\n\nT1\n\n"
        "## Coder briefs (verbatim)\n\n"
        "### T1 — src/calc.py (replaces)\nImplement add(a, b) returning a + b.\n",
        encoding="utf-8",
    )
    (incoming / "contracts.json").write_text(
        json.dumps({
            "erd_version": 1,
            "files": ["src/calc.py"],
            "changed_files": ["src/calc.py"],
            "entry_points": ["src.calc:add"],
            "test_mapping": {"tests/test_calc.py::test_add": "src/calc.py"},
        }, indent=2),
        encoding="utf-8",
    )
    (incoming / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    res = subprocess.run(
        [str(builder / "scripts" / "swbp"), "refreeze", "--app", str(repo), "--", "scripts/.approved/incoming"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert res.returncode == 0, res.stdout + res.stderr


def test_e2e_real_orchestrate_sh_produces_complete_loop_history_and_survives_cleanup(tmp_path: Path) -> None:
    """Execute real orchestrate.sh end-to-end: buggy commit -> verified_fail -> repair -> verified_pass -> cleanup."""
    replies = [
        "=== FILE: src/calc.py ===\ndef add(a, b):\n    return a - b\n=== END FILE ===\n",
        "=== FILE: src/calc.py ===\ndef add(a, b):\n    return a + b\n=== END FILE ===\n",
    ]
    builder, repo, env, count_file = _setup_offline_orchestrate_env(tmp_path, replies)
    _stage_and_refreeze(builder, repo, env)

    res = subprocess.run(
        [str(builder / "scripts" / "swbp"), "orchestrate", "--app", str(repo)],
        capture_output=True, text=True, env={**env, "MAX_TASK_STRIKES": "4"}, timeout=180,
    )
    assert res.returncode == 0, res.stdout + res.stderr

    # Zero extra LLM calls: exactly the 2 scripted coder attempts ran.
    assert int(count_file.read_text(encoding="utf-8").strip()) == 2

    # Teardown deleted .pipeline-state runtime subtrees, while durable .measurement/ artifacts survived.
    assert not (repo / ".pipeline-state" / "tasks").exists()
    assert not (repo / ".pipeline-state" / "phase").exists()
    assert (repo / ".measurement" / "hierarchy-recovery-v1.json").is_file()
    events = loop_history.load_events(repo)
    types = [e["event_type"] for e in events]
    assert types[0] == "run_started"
    assert types[-1] == "run_finished"
    assert events[-1]["observed"]["execution_status"] == "succeeded"

    # Every coder attempt (1=buggy, 2=fixed repair) is accounted for with model & token metrics.
    starts = [e for e in events if e["event_type"] == "coder_attempt_started"]
    finishes = [e for e in events if e["event_type"] == "coder_attempt_finished"]
    verifs = [e for e in events if e["event_type"] == "task_verification_finished"]
    assert len(starts) == 2
    assert len(finishes) == 2
    assert [f["observed"]["execution_status"] for f in finishes] == ["succeeded", "succeeded"]
    assert all(f["actor"]["model"] == "sim-coder" for f in finishes)
    assert all(f["metrics"]["total_tokens"] == 165 for f in finishes)
    assert all(f["observed"]["commit_sha"] for f in finishes)
    assert finishes[0]["actor"]["stage"] == "coder_routine"
    assert finishes[1]["actor"]["stage"] == "coder_repair"

    # Verification sequence: verified_fail followed by verified_pass with verified_recovered=True.
    assert [v["observed"]["verification"]["status"] for v in verifs] == [
        "verified_fail", "verified_pass",
    ]
    assert verifs[-1]["observed"]["task_progress"]["task_completed"] is True
    assert verifs[-1]["recovery"]["verified_recovered"] is True
    assert verifs[-1]["recovery"]["recovery_layer"] == "L1_coder_repair"

    # Parent-child integrity: every non-root parent_event_id resolves to a recorded event_id.
    all_ids = {e["event_id"] for e in events}
    for e in events:
        pid = e.get("parent_event_id")
        if pid:
            assert pid in all_ids, f"dangling parent_event_id {pid} on {e['event_type']}"


def test_e2e_real_orchestrate_sh_records_failed_and_refused_attempts(tmp_path: Path) -> None:
    """Execute real orchestrate.sh through malformed/failed coder reply -> buggy commit -> CODER_BLOCK refused."""
    replies = [
        "not a valid file block\n",
        "=== FILE: src/calc.py ===\ndef add(a, b):\n    return a - b\n=== END FILE ===\n",
    ]
    builder, repo, env, _count_file = _setup_offline_orchestrate_env(tmp_path, replies)
    _stage_and_refreeze(builder, repo, env)

    res = subprocess.run(
        [str(builder / "scripts" / "swbp"), "orchestrate", "--app", str(repo)],
        capture_output=True, text=True, env={**env, "MAX_TASK_STRIKES": "4"}, timeout=180,
    )
    assert res.returncode != 0
    events = loop_history.load_events(repo)
    finishes = [e for e in events if e["event_type"] == "coder_attempt_finished"]
    assert [f["observed"]["execution_status"] for f in finishes] == ["failed", "succeeded", "refused"]
    assert finishes[0]["actor"]["model"] == "sim-coder"
    assert finishes[0]["metrics"]["total_tokens"] == 165
    assert "Blocked repeated instructions" in finishes[2]["observed"]["failure_evidence"]
    starts = [e for e in events if e["event_type"] == "coder_attempt_started"]
    assert len(starts) == len(finishes)
    assert events[-1]["event_type"] == "run_finished"


def test_e2e_real_orchestrate_sh_records_noop_attempt(tmp_path: Path) -> None:
    """Execute real orchestrate.sh through buggy commit + identical no_changes retry."""
    replies = [
        "=== FILE: src/calc.py ===\ndef add(a, b):\n    return a - b\n=== END FILE ===\n",
        "=== FILE: src/calc.py ===\ndef add(a, b):\n    return a - b\n=== END FILE ===\n",
    ]
    builder, repo, env, _count_file = _setup_offline_orchestrate_env(tmp_path, replies)
    _stage_and_refreeze(builder, repo, env)

    res = subprocess.run(
        [str(builder / "scripts" / "swbp"), "orchestrate", "--app", str(repo)],
        capture_output=True, text=True, env={**env, "MAX_TASK_STRIKES": "4"}, timeout=180,
    )
    assert res.returncode != 0
    events = loop_history.load_events(repo)
    starts = [e for e in events if e["event_type"] == "coder_attempt_started"]
    finishes = [e for e in events if e["event_type"] == "coder_attempt_finished"]
    assert len(starts) == len(finishes)
    assert [f["observed"]["execution_status"] for f in finishes[:2]] == ["succeeded", "no_changes"]
    assert finishes[1]["observed"]["file_changed"] is False
    assert events[-1]["event_type"] == "run_finished"


def test_e2e_real_orchestrate_sh_survives_logging_failure_without_altering_behavior(tmp_path: Path) -> None:
    """A broken loop_history.py emits visible evidence-gap warnings without disrupting healthy execution."""
    replies = [
        "=== FILE: src/calc.py ===\ndef add(a, b):\n    return a - b\n=== END FILE ===\n",
        "=== FILE: src/calc.py ===\ndef add(a, b):\n    return a + b\n=== END FILE ===\n",
    ]
    builder, repo, env, count_file = _setup_offline_orchestrate_env(tmp_path, replies)
    (builder / "scripts" / "loop_history.py").write_text("import sys; sys.exit(1)\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(builder), "add", "scripts/loop_history.py"], check=True)
    subprocess.run(["git", "-C", str(builder), "commit", "-q", "-m", "break loop_history"], check=True)
    new_ref = subprocess.check_output(["git", "-C", str(builder), "rev-parse", "HEAD"], text=True).strip()
    (repo / ".swbp").write_text(
        f"repo=developer-learner/sw-dev-blueprint\nref={new_ref}\ntrack=main\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", ".swbp"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "pin broken logger"], check=True)
    _stage_and_refreeze(builder, repo, env)

    res = subprocess.run(
        [str(builder / "scripts" / "swbp"), "orchestrate", "--app", str(repo)],
        capture_output=True, text=True, env={**env, "MAX_TASK_STRIKES": "4"}, timeout=180,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert int(count_file.read_text(encoding="utf-8").strip()) == 2
    assert "WARNING [evidence-gap]" in res.stderr
    subj = subprocess.check_output(["git", "-C", str(repo), "log", "-1", "--format=%s"], text=True).strip()
    assert subj.startswith("[success] spec v1")


def test_raw_auto_consolidation_on_load_events_simulates_sigkill(tmp_path: Path) -> None:
    """Leftover loop-raw.jsonl (e.g. after SIGKILL before finalize) auto-consolidates on load_events."""
    meas = tmp_path / ".measurement"
    art = meas / "artifacts" / "run-kill"
    art.mkdir(parents=True)
    art_file = art / "rejected-T1-a1.diff"
    art_file.write_text("+token = 'sk-proj-secretkill1234567890'\n", encoding="utf-8")
    meta_file = tmp_path / ".pipeline-state" / "logs" / "T1-a1.meta"
    meta_file.parent.mkdir(parents=True)
    meta_file.write_text("model=sim-coder\nprompt_tokens=100\ncompletion_tokens=20\ntotal_tokens=120\n", encoding="utf-8")
    raw_rows = [
        {
            "event_id": "evt-kill-1",
            "ts": "2027-01-01T12:00:00Z",
            "event_type": "run_started",
            "dedupe_key": "v1:run-kill:exec:1:run:started",
            "parent_event_id": "",
            "context": {"spec_version": 1, "run_id": "run-kill", "exec_id": "run-kill-e1", "exec_seq": 1},
            "actor": {"role": "pipeline", "stage": "start"},
            "observed": {"execution_status": "started"},
        },
        {
            "event_id": "evt-kill-2",
            "ts": "2027-01-01T12:00:05Z",
            "event_type": "coder_attempt_finished",
            "dedupe_key": "v1:run-kill:T1:a1:finished",
            "parent_event_id": "evt-kill-1",
            "context": {"spec_version": 1, "run_id": "run-kill", "exec_id": "run-kill-e1", "exec_seq": 1, "task_id": "T1"},
            "actor": {"role": "coder", "stage": "coder_routine"},
            "observed": {"execution_status": "failed", "failure_evidence": "Bearer secretkilltoken1234567890"},
            "artifacts": {"rejected_diff_ref": ".measurement/artifacts/run-kill/rejected-T1-a1.diff"},
            "meta_path": ".pipeline-state/logs/T1-a1.meta",
        },
    ]
    (meas / "loop-raw.jsonl").write_text("\n".join(json.dumps(r) for r in raw_rows) + "\n", encoding="utf-8")

    events = loop_history.load_events(tmp_path)
    assert len(events) == 2
    assert not (meas / "loop-raw.jsonl").exists()
    assert (meas / "loop-events.jsonl").is_file()
    fin = events[1]
    assert fin["actor"]["model"] == "sim-coder"
    assert fin["metrics"]["total_tokens"] == 120
    assert "secretkilltoken1234567890" not in fin["observed"]["failure_evidence"]
    assert "secretkill1234567890" not in art_file.read_text(encoding="utf-8")


def test_e2e_real_orchestrate_sh_failure_to_success_resume_preserves_both_executions(tmp_path: Path) -> None:
    """Defect 1 regression: budget-halted run resumed to success preserves both executions & outcomes."""
    replies = [
        "=== FILE: src/calc.py ===\ndef add(a, b):\n    return a + b\n=== END FILE ===\n",
    ]
    builder, repo, env, count_file = _setup_offline_orchestrate_env(tmp_path, replies)
    _stage_and_refreeze(builder, repo, env)

    # Execution 1: 1-second budget halts during orchestration.
    res1 = subprocess.run(
        [str(builder / "scripts" / "swbp"), "orchestrate", "--app", str(repo)],
        capture_output=True, text=True, env={**env, "SWBP_RUN_BUDGET": "1", "MAX_TASK_STRIKES": "4"}, timeout=180,
    )
    assert res1.returncode != 0, "expected execution 1 to halt on 1s budget"

    # Execution 2: resume with ample budget succeeds.
    res2 = subprocess.run(
        [str(builder / "scripts" / "swbp"), "orchestrate", "--app", str(repo)],
        capture_output=True, text=True, env={**env, "SWBP_RUN_BUDGET": "600", "MAX_TASK_STRIKES": "4"}, timeout=180,
    )
    assert res2.returncode == 0, res2.stdout + res2.stderr
    assert int(count_file.read_text(encoding="utf-8").strip()) == 1

    events = loop_history.load_events(repo)
    run_starts = [e for e in events if e["event_type"] == "run_started"]
    run_finishes = [e for e in events if e["event_type"] == "run_finished"]
    assert len(run_starts) == 2
    assert len(run_finishes) == 2
    assert [e["observed"]["execution_status"] for e in run_finishes] == ["failed", "succeeded"]
    # Same logical run_id, distinct exec_seq and exec_id, linked via parent_event_id.
    assert run_starts[0]["context"]["run_id"] == run_starts[1]["context"]["run_id"]
    assert run_starts[0]["context"]["exec_seq"] == 1
    assert run_starts[1]["context"]["exec_seq"] == 2
    assert run_starts[0]["context"]["exec_id"] != run_starts[1]["context"]["exec_id"]
    assert run_starts[1]["observed"].get("resumed") is True
    assert run_starts[1]["parent_event_id"] == run_finishes[0]["event_id"]
    assert run_finishes[0]["parent_event_id"] == run_starts[0]["event_id"]
    assert run_finishes[1]["parent_event_id"] == run_starts[1]["event_id"]


def test_sanitize_file_cli_and_consolidate_fail_closed_on_forced_failure(tmp_path: Path, capsys) -> None:
    """Forced temp-file write failure must exit non-zero, warn visibly, and never mark the failed
    artifact ok while still sanitizing and reporting healthy siblings."""
    ro_dir = tmp_path / "ro"
    rw_dir = tmp_path / "rw"
    ro_dir.mkdir()
    rw_dir.mkdir()
    bad_secret = "DUMMY_FORCED_FAIL_SECRET_112233"
    good_secret = "DUMMY_SIBLING_SECRET_445566"
    bad_art = ro_dir / "rejected-bad.diff"
    good_art = rw_dir / "rejected-good.diff"
    bad_art.write_text(f"+API_KEY={bad_secret}\n", encoding="utf-8")
    good_art.write_text(f"+API_KEY={good_secret}\n+return 1\n", encoding="utf-8")

    os.chmod(ro_dir, 0o555)
    try:
        res = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "loop_history.py"),
                "--root",
                str(tmp_path),
                "sanitize-file",
                "--print-ok",
                str(bad_art),
                str(good_art),
            ],
            capture_output=True,
            text=True,
        )
    finally:
        os.chmod(ro_dir, 0o755)

    assert res.returncode == 1
    assert "WARNING [evidence-gap]" in res.stderr
    ok_lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    assert ok_lines == [str(good_art)]
    good_text = good_art.read_text(encoding="utf-8")
    assert good_secret not in good_text
    assert "+return 1" in good_text

    # In consolidate_raw, an unsanitizable artifact (binary NUL) is removed and stripped from
    # event refs without interrupting consolidation of healthy sibling artifacts.
    meas = tmp_path / ".measurement"
    art_dir = meas / "artifacts" / "r-fail"
    art_dir.mkdir(parents=True)
    bin_art = art_dir / "bad-bin.diff"
    sib_art = art_dir / "good-sib.diff"
    bin_art.write_bytes(b"\x00API_KEY=DUMMY_BIN_SECRET_999\n")
    sib_art.write_text(f"+API_KEY={good_secret}\n+return 2\n", encoding="utf-8")
    (meas / "loop-raw.jsonl").write_text(
        json.dumps(
            {
                "event_id": "evt-fc-1",
                "ts": "2027-01-01T12:00:00Z",
                "event_type": "coder_attempt_finished",
                "dedupe_key": "v1:r-fail:T1:a1:finished",
                "context": {"spec_version": 1, "run_id": "r-fail", "task_id": "T1"},
                "actor": {"role": "coder", "stage": "coder_routine"},
                "observed": {"execution_status": "failed"},
                "artifacts": {
                    "bad_ref": ".measurement/artifacts/r-fail/bad-bin.diff",
                    "good_ref": ".measurement/artifacts/r-fail/good-sib.diff",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    added = loop_history.consolidate_raw(tmp_path)
    assert added == 1
    assert "WARNING [evidence-gap]" in capsys.readouterr().err
    assert not bin_art.exists()
    assert sib_art.is_file()
    assert good_secret not in sib_art.read_text(encoding="utf-8")
    events = loop_history.load_events(tmp_path)
    assert len(events) == 1
    assert "bad_ref" not in events[0]["artifacts"]
    assert events[0]["artifacts"]["good_ref"] == ".measurement/artifacts/r-fail/good-sib.diff"


def test_parse_meta_file_extracts_optional_cost_without_fabricating_zero(tmp_path: Path) -> None:
    meta_with_cost = tmp_path / "with_cost.meta"
    meta_with_cost.write_text(
        "call_id=c-1\nmodel=claude-sonnet\nprompt_tokens=200\ncompletion_tokens=50\ntotal_tokens=250\nduration_ms=1450\ncost_usd=0.0125\n",
        encoding="utf-8",
    )
    model, metrics = loop_history._parse_meta_file(meta_with_cost)
    assert model == "claude-sonnet"
    assert metrics["total_tokens"] == 250
    assert metrics["duration_ms"] == 1450
    assert metrics["cost_usd"] == 0.0125

    meta_no_cost = tmp_path / "no_cost.meta"
    meta_no_cost.write_text(
        "call_id=c-2\nmodel=local-qwen\nprompt_tokens=100\ncompletion_tokens=20\ntotal_tokens=120\n",
        encoding="utf-8",
    )
    model2, metrics2 = loop_history._parse_meta_file(meta_no_cost)
    assert model2 == "local-qwen"
    assert metrics2["total_tokens"] == 120
    assert "cost_usd" not in metrics2


