#!/usr/bin/env python3
"""Durable structured role-failure log, progressive intervention tracking, and TPM escalation handoff.

Persists append-only JSONL records to `.measurement/role-failures.jsonl` (which
survives success teardown's `rm -rf .pipeline-state` and is self-ignored by
`.measurement/.gitignore`).

Tracks:
- Intervention levels L0..L5 (highest level reached stays visible even when a
  milestone eventually passes).
- Failure-origin classification (TPM_DEFECT, EM_LIMITATION, CODER_LIMITATION,
  BP_LIMITATION, ENVIRONMENT_FAILURE, UNRESOLVED) plus optional contributing
  factors, with append-only evidence-backed reclassification preserving history.
- Bounded external TPM escalation metadata (`escalation.json`) and mechanical
  validation of external TPM escalation responses (rejecting stale/unrelated
  responses, enforcing L4 no-code rules via finished_code.py, and enforcing L5
  D-319 CEO approval via role_exceptions.py).
- Metrics & revision-backlog aggregation for `scripts/metrics-report.py`.

Never duplicates full prompts/source or persists private reasoning content.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

import finished_code
import role_exceptions

SCHEMA_VERSION = 1
LOG_REL = Path(".measurement") / "role-failures.jsonl"
ACTIVE_TPM_DIR_REL = Path(".pipeline-state") / "tpm-responses"

EM_VERDICT_TO_ORIGIN = {
    "coder_error": "CODER_LIMITATION",
    "brief_wrong": "EM_LIMITATION",
    "decomposition_wrong": "EM_LIMITATION",
    "contract_or_test_wrong": "TPM_DEFECT",
    "transient_or_environmental": "ENVIRONMENT_FAILURE",
}


def origin_for_em_verdict(verdict: str) -> str:
    """Map an EM diagnosis verdict to its failure-origin classification without defaulting to coder blame."""
    return EM_VERDICT_TO_ORIGIN.get((verdict or "").strip(), "UNRESOLVED")

FAILURE_ORIGINS = (
    "TPM_DEFECT",
    "EM_LIMITATION",
    "CODER_LIMITATION",
    "BP_LIMITATION",
    "ENVIRONMENT_FAILURE",
    "UNRESOLVED",
)
INTERVENTION_LEVELS = ("L0", "L1", "L2", "L3", "L4", "L5")
LEVEL_RANK = {lvl: idx for idx, lvl in enumerate(INTERVENTION_LEVELS)}
ASSISTANCE_KINDS = ("none", "tpm_correction", "enhanced_guidance", "supplied_code")
LEVEL_TO_ASSISTANCE = {
    "L0": "none",
    "L1": "none",
    "L2": "none",
    "L3": "tpm_correction",
    "L4": "enhanced_guidance",
    "L5": "supplied_code",
}
RESOLUTION_STATUSES = (
    "open",
    "in_progress",
    "recovered",
    "escalated_to_tpm",
    "tpm_responded",
    "verified_pass",
    "verified_fail",
    "reclassified",
)


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_meas_dir(root: Path) -> Path:
    meas = root / ".measurement"
    meas.mkdir(parents=True, exist_ok=True)
    gi = meas / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n")
    return meas


def _short_id(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def _validate_origin(value: str, label: str = "failure_origin") -> str:
    if value not in FAILURE_ORIGINS:
        raise ValueError(f"{label} must be one of {FAILURE_ORIGINS}, got {value!r}")
    return value


def _validate_level(value: str) -> str:
    if value not in LEVEL_RANK:
        raise ValueError(f"assistance_level must be one of {INTERVENTION_LEVELS}, got {value!r}")
    return value


def _validate_contributing(factors: list[str] | None) -> list[str]:
    if not factors:
        return []
    out: list[str] = []
    for item in factors:
        if not isinstance(item, str) or item not in FAILURE_ORIGINS:
            raise ValueError(f"contributing_factors item must be in {FAILURE_ORIGINS}, got {item!r}")
        if item not in out:
            out.append(item)
    return out


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(fh.name, path)


def load_events(root: Path, *, spec: int | None = None, after: int | None = None) -> list[dict[str, Any]]:
    """Read durable role-failure events, optionally filtered to (after, spec] or == spec."""
    path = root / LOG_REL
    if not path.is_file() or path.is_symlink():
        return []
    events: list[dict[str, Any]] = []
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if spec is not None:
            raw_spec = row.get("spec_version")
            if isinstance(raw_spec, str) and raw_spec.lstrip("vV").isdigit():
                ev_spec = int(raw_spec.lstrip("vV"))
            elif isinstance(raw_spec, int):
                ev_spec = raw_spec
            else:
                continue
            if after is None:
                if ev_spec != spec:
                    continue
            elif not (after < ev_spec <= spec):
                continue
        events.append(row)
    return events


def record_event(
    root: Path,
    *,
    spec_version: int | str,
    run_id: str = "",
    task_id: str = "",
    file: str = "",
    group_index: int | None = None,
    obligation_ids: list[str] | None = None,
    assignment_ref: str = "",
    assignment_fingerprint: str = "",
    evidence_ref: str = "",
    diagnosing_role: str = "pipeline",
    failure_origin: str = "UNRESOLVED",
    contributing_factors: list[str] | None = None,
    explanation: str = "",
    coder_recovery: dict[str, Any] | None = None,
    em_intervention: dict[str, Any] | None = None,
    tpm_intervention: dict[str, Any] | None = None,
    assistance_level: str = "L0",
    approval_ref: str = "",
    verification_result: str = "",
    resolution_status: str = "open",
    revision_candidate: str = "",
    supersedes_event_id: str = "",
    escalation_id: str = "",
    dedupe_key: str = "",
) -> dict[str, Any]:
    """Append one structured role-failure or intervention event to `.measurement/role-failures.jsonl`."""
    _validate_origin(failure_origin)
    _validate_level(assistance_level)
    factors = _validate_contributing(contributing_factors)
    if resolution_status not in RESOLUTION_STATUSES:
        raise ValueError(
            f"resolution_status must be one of {RESOLUTION_STATUSES}, got {resolution_status!r}"
        )
    _ensure_meas_dir(root)
    ts = _utc_now()
    spec_int: int | None = None
    if isinstance(spec_version, int):
        spec_int = spec_version
    elif isinstance(spec_version, str) and spec_version.lstrip("vV").isdigit():
        spec_int = int(spec_version.lstrip("vV"))
    clean_dedupe = dedupe_key.strip()[:240]
    existing_events = load_events(root)
    if clean_dedupe:
        for ev in existing_events:
            if (
                str(ev.get("dedupe_key") or "").strip() == clean_dedupe
                and (spec_int is None or ev.get("spec_version") == spec_int)
            ):
                return ev
    event_id = f"rf-{_short_id(f'{ts}|{spec_int}|{run_id}|{task_id}|{file}|{assistance_level}|{resolution_status}|{os.getpid()}|{len(existing_events)}')}"
    row: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "event_id": event_id,
        "ts": ts,
        "spec_version": spec_int,
        "run_id": run_id,
        "task_id": task_id,
        "file": file,
        "group_index": group_index,
        "obligation_ids": list(obligation_ids or []),
        "assignment_ref": assignment_ref[:240],
        "assignment_fingerprint": assignment_fingerprint[:128],
        "evidence_ref": evidence_ref[:300],
        "diagnosing_role": diagnosing_role[:64],
        "failure_origin": failure_origin,
        "contributing_factors": factors,
        "explanation": explanation.strip()[:600],
        "coder_recovery": coder_recovery or {},
        "em_intervention": em_intervention or {},
        "tpm_intervention": tpm_intervention or {},
        "assistance_level": assistance_level,
        "assistance_kind": LEVEL_TO_ASSISTANCE[assistance_level],
        "approval_ref": approval_ref[:240],
        "verification_result": verification_result[:300],
        "resolution_status": resolution_status,
        "revision_candidate": revision_candidate.strip()[:300],
        "supersedes_event_id": supersedes_event_id,
        "escalation_id": escalation_id,
        "dedupe_key": clean_dedupe,
    }
    log_path = root / LOG_REL
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
    return row


def reclassify_event(
    root: Path,
    event_id: str,
    *,
    new_origin: str,
    explanation: str,
    evidence_ref: str,
    diagnosing_role: str = "tpm",
    contributing_factors: list[str] | None = None,
    revision_candidate: str = "",
) -> dict[str, Any]:
    """Append an evidence-backed reclassification without mutating or erasing prior history."""
    _validate_origin(new_origin, "new_origin")
    if not explanation.strip():
        raise ValueError("reclassification requires a non-empty explanation")
    if not evidence_ref.strip():
        raise ValueError("reclassification requires a non-empty evidence_ref")
    existing = load_events(root)
    target = next((e for e in existing if e.get("event_id") == event_id), None)
    if target is None:
        raise ValueError(f"event_id not found: {event_id}")
    return record_event(
        root,
        spec_version=target.get("spec_version") or 0,
        run_id=str(target.get("run_id") or ""),
        task_id=str(target.get("task_id") or ""),
        file=str(target.get("file") or ""),
        group_index=target.get("group_index"),
        obligation_ids=list(target.get("obligation_ids") or []),
        assignment_ref=str(target.get("assignment_ref") or ""),
        assignment_fingerprint=str(target.get("assignment_fingerprint") or ""),
        evidence_ref=evidence_ref,
        diagnosing_role=diagnosing_role,
        failure_origin=new_origin,
        contributing_factors=contributing_factors,
        explanation=explanation,
        assistance_level=str(target.get("assistance_level") or "L0"),
        approval_ref=str(target.get("approval_ref") or ""),
        verification_result=str(target.get("verification_result") or ""),
        resolution_status="reclassified",
        revision_candidate=revision_candidate or str(target.get("revision_candidate") or ""),
        supersedes_event_id=event_id,
        escalation_id=str(target.get("escalation_id") or ""),
    )


def highest_level(levels: list[str]) -> str:
    best = "L0"
    best_rank = 0
    for lvl in levels:
        rank = LEVEL_RANK.get(lvl, 0)
        if rank > best_rank:
            best = lvl
            best_rank = rank
    return best


def write_escalation_metadata(
    root: Path,
    esc_dir: Path,
    *,
    kind: str,
    task_id: str,
    spec_version: int | str,
    file: str = "",
    run_id: str = "",
    assignment_fingerprint: str = "",
    evidence_ref: str = "",
    em_verdict: str = "",
    em_recovery_attempted: bool = False,
    em_interventions_used: int = 0,
) -> dict[str, Any]:
    """Write machine-readable `escalation.json` alongside `bundle.md` for bounded TPM handoff."""
    spec_int = (
        int(str(spec_version).lstrip("vV"))
        if str(spec_version).lstrip("vV").isdigit()
        else 0
    )
    prior_events = [
        e for e in load_events(root, spec=spec_int or None)
        if not task_id or e.get("task_id") == task_id
    ]
    hi_lvl = highest_level(
        [str(e.get("assistance_level") or "L0") for e in prior_events]
        + (["L2"] if em_recovery_attempted or em_interventions_used > 0 else [])
    )
    try:
        approved_supplied = sorted(role_exceptions.approved_files(root, "supplied-code"))
    except (OSError, ValueError):
        approved_supplied = []
    ts = _utc_now()
    esc_id = f"esc-v{spec_int}-{task_id}-{_short_id(f'{spec_int}|{task_id}|{file}|{assignment_fingerprint}|{kind}|{ts}')}"
    meta: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "escalation_id": esc_id,
        "created_at": ts,
        "kind": kind,
        "spec_version": spec_int,
        "run_id": run_id,
        "task_id": task_id,
        "file": file,
        "assignment_fingerprint": assignment_fingerprint,
        "evidence_ref": evidence_ref,
        "em_verdict": em_verdict,
        "em_recovery_attempted": bool(em_recovery_attempted or em_interventions_used > 0),
        "em_interventions_used": int(em_interventions_used),
        "highest_intervention_level": hi_lvl,
        "d319_approval_required_for_L5": True,
        "d319_approved_supplied_code_files": approved_supplied,
        "required_response_fields": [
            "escalation_id",
            "spec_version",
            "task_id",
            "file",
            "assignment_fingerprint",
            "failure_origin",
            "explanation",
            "assistance_level",
            "resolution_action",
        ],
        "tpm_response_recorded": False,
    }
    _atomic_write_json(esc_dir / "escalation.json", meta)
    return meta


def _matching_d319_approval(root: Path, file: str, approval_ref: str) -> bool:
    """Verify an explicit, pre-approved D-319 supplied-code record exists for `file`."""
    if not file or not approval_ref.strip():
        return False
    try:
        allowed = role_exceptions.approved_files(root, "supplied-code")
        if file not in allowed:
            return False
        since = role_exceptions.finished(root)
        rows = role_exceptions.records(root)
    except (OSError, ValueError):
        return False
    ref_norm = approval_ref.strip().lower()
    for row in rows:
        if (
            row["kind"] == "supplied-code"
            and not row["found_late"]
            and row["after"] == since
            and file in row["files"]
            and row["approved"].strip()
        ):
            approved_words = row["approved"].strip().lower()
            if ref_norm == approved_words or ref_norm in approved_words or approved_words in ref_norm:
                return True
    return False


def _evidence_file_exists(root: Path, evidence_ref: str) -> bool:
    ref = (evidence_ref or "").strip()
    if not ref:
        return False
    path = Path(ref)
    if not path.is_absolute():
        path = root / path
    try:
        return path.is_file() and not path.is_symlink() and path.stat().st_size > 0
    except OSError:
        return False


def _current_frozen_spec_version(root: Path) -> int | None:
    vpath = root / "scripts" / ".approved" / "VERSION"
    if not vpath.is_file():
        return None
    raw = vpath.read_text(errors="replace").strip().lstrip("vV")
    return int(raw) if raw.isdigit() else None


def _active_plan_task(root: Path, task_id: str) -> dict[str, Any] | None:
    plan_path = root / "tasks" / "plan.json"
    if not plan_path.is_file():
        return None
    try:
        plan = json.loads(plan_path.read_text(errors="replace"))
    except ValueError:
        return None
    tasks = plan.get("tasks")
    if not isinstance(tasks, list):
        return None
    for item in tasks:
        if isinstance(item, dict) and str(item.get("id") or "") == task_id:
            return item
    return {}


_TPM_AUTHORED_FIELDS = (
    "resolution_action",
    "affected_scope",
    "guidance",
    "explanation",
    "why_ordinary_guidance_insufficient",
    "em_recovery_bypass_reason",
    "revision_candidate",
)


def render_tpm_assistance_block(payload: dict[str, Any]) -> str:
    """Render the complete TPM assistance block delivered to downstream models."""
    lines = [
        f"### TPM escalation response ({payload.get('assistance_level', '')}, {payload.get('escalation_id', '')})",
        f"- Failure origin: `{payload.get('failure_origin', 'UNRESOLVED')}`",
        f"- Resolution action: {payload.get('resolution_action', '')}",
    ]
    if payload.get("affected_scope"):
        lines.append(f"- Affected scope: {payload['affected_scope']}")
    if payload.get("guidance"):
        lines.append(f"- Guidance: {payload['guidance']}")
    if payload.get("explanation"):
        lines.append(f"- Root cause summary: {payload['explanation']}")
    return "\n".join(lines)


def _collect_tpm_authored_entries(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """Collect every non-empty TPM-authored text field for aggregate evaluation."""
    entries: list[tuple[str, str]] = []
    for name in _TPM_AUTHORED_FIELDS:
        val = payload.get(name)
        if isinstance(val, str) and val.strip():
            entries.append((f"change tpm_{name}", val))
    return entries


def enforce_tpm_assistance_boundary(
    root: Path,
    payload: dict[str, Any],
    *,
    target_file: str,
    source_text: str = "",
    rendered_text: str | None = None,
) -> list[str]:
    """Consolidated authorship & D-319 enforcement boundary for all TPM assistance.

    Evaluates the complete rendered TPM assistance block (plus aggregate
    detection across all TPM-authored fields) via the shared finished_code.py
    evaluator. Used both at submission (`validate_tpm_response`) and
    independently at delivery (`render_active_tpm_response`).
    """
    errors: list[str] = []
    level = str(payload.get("assistance_level") or "")
    if level not in ("L3", "L4", "L5"):
        return [
            f"TPM assistance_level must be one of ('L3', 'L4', 'L5'), got {level!r}"
        ]

    rendered = rendered_text if rendered_text is not None else render_tpm_assistance_block(payload)

    if level in ("L3", "L4"):
        # 1. Evaluate the complete rendered assistance block as a single unit.
        why_rendered = finished_code.finding(rendered, source_text)
        if why_rendered:
            errors.append(
                f"{level} rendered TPM assistance must not supply implementation code ({why_rendered}); "
                "use L5 with prior D-319 CEO approval if supplied code is genuinely required"
            )
        else:
            for sev, _cat, msg in finished_code.hierarchical_findings(
                [("change rendered_tpm_assistance", rendered)], known=source_text
            ):
                if sev == "reject":
                    errors.append(
                        f"{level} rendered TPM assistance contains implementation code ({msg}); "
                        "use L5 with prior D-319 CEO approval if supplied code is genuinely required"
                    )
                    break

        # 2. Evaluate all TPM-authored fields together for per-field and aggregate
        #    (cross-field distributed) implementation code without double-counting.
        if not errors:
            field_entries = _collect_tpm_authored_entries(payload)
            if field_entries:
                for sev, _cat, msg in finished_code.hierarchical_findings(
                    field_entries, known=source_text
                ):
                    if sev == "reject":
                        errors.append(
                            f"{level} TPM assistance contains implementation code ({msg}); "
                            "use L5 with prior D-319 CEO approval if supplied code is genuinely required"
                        )
                        break

    elif level == "L5":
        # L5 supplied implementation code strictly requires a valid, matching,
        # existing D-319 CEO approval in `.pipeline-exceptions.jsonl` (revalidated
        # at both submission and delivery; never self-approved).
        if payload.get("self_approved") is True:
            errors.append(
                "L5 supplied-code assistance cannot be self-approved; CEO D-319 approval is required"
            )
        approval_ref = str(payload.get("approval_ref") or "")
        file_for_d319 = str(target_file or payload.get("file") or "")
        if not _matching_d319_approval(root, file_for_d319, approval_ref):
            errors.append(
                f"L5 supplied-code assistance for {file_for_d319!r} requires a valid, matching "
                "CEO D-319 `supplied-code` approval in .pipeline-exceptions.jsonl matching approval_ref"
            )

    return errors


def validate_tpm_response(
    root: Path,
    response: Any,
    escalation_meta: dict[str, Any],
    *,
    source_text: str = "",
) -> list[str]:
    """Mechanically validate an external TPM escalation response before applying/recording."""
    errors: list[str] = []
    if not isinstance(response, dict):
        return ["TPM escalation response must be a JSON object"]

    esc_id = str(escalation_meta.get("escalation_id") or "")
    task_id = str(escalation_meta.get("task_id") or "")
    target_file = str(escalation_meta.get("file") or "")

    # 0. Reject duplicate responses for an already-answered escalation.
    if escalation_meta.get("tpm_response_recorded") is True:
        errors.append(
            f"duplicate TPM response: escalation {esc_id!r} already has a recorded TPM response"
        )
    elif esc_id:
        prior = load_events(root)
        if any(
            str(e.get("escalation_id") or "") == esc_id
            and str(e.get("resolution_status") or "") == "tpm_responded"
            for e in prior
        ):
            errors.append(
                f"duplicate TPM response: escalation {esc_id!r} is already recorded in {LOG_REL}"
            )

    # 0b. Reject stale escalations superseded by a newer spec or completed/changed task.
    exp_spec = escalation_meta.get("spec_version")
    cur_spec = _current_frozen_spec_version(root)
    if isinstance(exp_spec, int) and exp_spec > 0 and cur_spec is not None and cur_spec > exp_spec:
        errors.append(
            f"stale escalation: escalation targets spec v{exp_spec}, but active frozen spec is v{cur_spec}"
        )
    if task_id and task_id not in ("DRIFT", "SPEC-DEFECT"):
        plan_task = _active_plan_task(root, task_id)
        if plan_task is not None:
            if not plan_task:
                errors.append(
                    f"stale escalation: task {task_id!r} is not present in active tasks/plan.json"
                )
            elif target_file and str(plan_task.get("file") or "") != target_file:
                errors.append(
                    f"stale escalation: task {task_id!r} targets {plan_task.get('file')!r} in active plan, "
                    f"not {target_file!r}"
                )
        status_path = root / ".pipeline-state" / "tasks" / f"{task_id}.status"
        if status_path.is_file() and status_path.read_text(errors="replace").strip() == "done":
            errors.append(
                f"stale escalation: task {task_id!r} is already marked done in .pipeline-state/tasks/"
            )

    # 1. Exact binding to originating escalation (rejects stale or unrelated responses).
    for field in ("escalation_id", "task_id", "file", "assignment_fingerprint"):
        expected = str(escalation_meta.get(field) or "")
        got = str(response.get(field) or "")
        if expected and got != expected:
            errors.append(
                f"stale or mismatched {field}: expected {expected!r}, got {got!r}"
            )
    got_spec = response.get("spec_version")
    if exp_spec and got_spec != exp_spec:
        errors.append(
            f"stale or mismatched spec_version: expected {exp_spec!r}, got {got_spec!r}"
        )

    # 2. Failure-origin classification (mandatory before intervening).
    origin = response.get("failure_origin")
    if not isinstance(origin, str) or origin not in FAILURE_ORIGINS:
        errors.append(f"failure_origin must be one of {FAILURE_ORIGINS}")

    factors = response.get("contributing_factors")
    if factors is not None:
        if not isinstance(factors, list) or not all(
            isinstance(x, str) and x in FAILURE_ORIGINS for x in factors
        ):
            errors.append(f"contributing_factors must be a list of values in {FAILURE_ORIGINS}")

    explanation = response.get("explanation")
    if not isinstance(explanation, str) or not explanation.strip():
        errors.append("explanation must be a non-empty string")

    # 3. Assistance level (L3, L4, or L5 for TPM interventions).
    level = response.get("assistance_level")
    if level not in ("L3", "L4", "L5"):
        errors.append("assistance_level for a TPM escalation response must be one of ('L3', 'L4', 'L5')")
        return errors

    action = response.get("resolution_action")
    if not isinstance(action, str) or not action.strip():
        errors.append("resolution_action must be a non-empty string")

    # 4. Downstream evidence file check and controlled implementation assistance gates.
    evidence_ref = str(escalation_meta.get("evidence_ref") or "").strip()
    if evidence_ref and not _evidence_file_exists(root, evidence_ref):
        errors.append(
            f"escalation evidence_ref does not exist or is empty on disk: {evidence_ref!r}"
        )
    if level in ("L4", "L5"):
        if not evidence_ref:
            errors.append(f"{level} requires recorded downstream failure evidence in escalation metadata")
        em_attempted = bool(escalation_meta.get("em_recovery_attempted"))
        bypass_reason = response.get("em_recovery_bypass_reason")
        if not em_attempted and (not isinstance(bypass_reason, str) or not bypass_reason.strip()):
            errors.append(
                f"{level} requires prior EM recovery attempt or an explicit non-empty em_recovery_bypass_reason"
            )
        why_insuff = response.get("why_ordinary_guidance_insufficient")
        if not isinstance(why_insuff, str) or not why_insuff.strip():
            errors.append(
                f"{level} requires non-empty why_ordinary_guidance_insufficient"
            )
        affected_scope = response.get("affected_scope")
        if not isinstance(affected_scope, str) or not affected_scope.strip():
            errors.append(f"{level} requires non-empty affected_scope")

    # 5. Consolidated authorship & D-319 enforcement boundary over the complete
    #    rendered assistance block (applies uniformly to L3, L4, and L5).
    errors.extend(
        enforce_tpm_assistance_boundary(
            root,
            response,
            target_file=str(escalation_meta.get("file") or response.get("file") or ""),
            source_text=source_text,
        )
    )

    return errors


def _active_handoff_path(root: Path, task_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in task_id.strip())
    return root / ACTIVE_TPM_DIR_REL / f"{safe}.json"


def _parse_spec_int(spec_version: int | str | None) -> int | None:
    if spec_version is None or isinstance(spec_version, bool):
        return None
    if isinstance(spec_version, int):
        return spec_version if spec_version > 0 else None
    raw = str(spec_version).strip().lstrip("vV")
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


def _verify_handoff_origin(root: Path, data: dict[str, Any]) -> list[str]:
    """Verify the handoff's originating escalation_id and metadata match durable records."""
    errors: list[str] = []
    esc_id = str(data.get("escalation_id") or "").strip()
    if not esc_id:
        return ["TPM assistance handoff is missing originating escalation_id"]

    handoff_spec = _parse_spec_int(data.get("spec_version"))
    handoff_task = str(data.get("task_id") or "")
    handoff_file = str(data.get("file") or "")
    handoff_fp = str(data.get("assignment_fingerprint") or "")
    meta_verified = False

    esc_meta_path_str = str(data.get("escalation_meta_path") or "").strip()
    if esc_meta_path_str:
        esc_meta_path = Path(esc_meta_path_str)
        if not esc_meta_path.is_absolute():
            esc_meta_path = root / esc_meta_path
        if esc_meta_path.is_file() and not esc_meta_path.is_symlink():
            try:
                meta = json.loads(esc_meta_path.read_text(errors="replace"))
            except ValueError:
                return [f"originating escalation metadata is unreadable JSON: {esc_meta_path_str!r}"]
            if not isinstance(meta, dict):
                return [f"originating escalation metadata is invalid: {esc_meta_path_str!r}"]
            if str(meta.get("escalation_id") or "") != esc_id:
                errors.append(
                    f"originating escalation_id mismatch: handoff has {esc_id!r}, "
                    f"escalation.json has {meta.get('escalation_id')!r}"
                )
            if _parse_spec_int(meta.get("spec_version")) != handoff_spec:
                errors.append(
                    f"originating escalation spec_version mismatch: handoff has v{handoff_spec}, "
                    f"escalation.json has v{meta.get('spec_version')}"
                )
            for field, expected in (
                ("task_id", handoff_task),
                ("file", handoff_file),
                ("assignment_fingerprint", handoff_fp),
            ):
                if str(meta.get(field) or "") != expected:
                    errors.append(
                        f"originating escalation {field} mismatch: handoff has {expected!r}, "
                        f"escalation.json has {meta.get(field)!r}"
                    )
            meta_verified = not errors

    matching_events = [
        e
        for e in load_events(root)
        if str(e.get("escalation_id") or "") == esc_id
        and str(e.get("resolution_status") or "") == "tpm_responded"
    ]
    if matching_events:
        ev = matching_events[-1]
        if _parse_spec_int(ev.get("spec_version")) != handoff_spec:
            errors.append(
                f"durable escalation spec_version mismatch for {esc_id!r}: "
                f"handoff has v{handoff_spec}, log has v{ev.get('spec_version')}"
            )
        for field, expected in (
            ("task_id", handoff_task),
            ("file", handoff_file),
            ("assignment_fingerprint", handoff_fp),
        ):
            if str(ev.get(field) or "") != expected:
                errors.append(
                    f"durable escalation {field} mismatch for {esc_id!r}: "
                    f"handoff has {expected!r}, log has {ev.get(field)!r}"
                )
    elif not meta_verified:
        errors.append(
            f"originating escalation {esc_id!r} could not be verified against escalation.json or {LOG_REL}"
        )

    return errors


def active_tpm_response(
    root: Path,
    task_id: str,
    *,
    file: str = "",
    spec_version: int | str | None = None,
    assignment_fingerprint: str = "",
) -> dict[str, Any] | None:
    """Return the active unverified TPM response handoff for `task_id` only on exact binding match."""
    if not task_id:
        return None
    path = _active_handoff_path(root, task_id)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(errors="replace"))
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("verified") is True:
        return None
    if str(data.get("task_id") or "") != task_id:
        return None
    if file and str(data.get("file") or "") != file:
        return None
    cur_spec = _parse_spec_int(spec_version)
    if cur_spec is None:
        cur_spec = _current_frozen_spec_version(root)
    handoff_spec = _parse_spec_int(data.get("spec_version"))
    if cur_spec is not None and handoff_spec != cur_spec:
        return None
    if assignment_fingerprint and str(data.get("assignment_fingerprint") or "") != assignment_fingerprint:
        return None
    return data


def render_active_tpm_response(
    root: Path,
    task_id: str,
    *,
    file: str = "",
    spec_version: int | str | None = None,
    assignment_fingerprint: str = "",
    source_text: str | None = None,
) -> str:
    """Render and independently revalidate an active TPM response before downstream delivery.

    Returns "" only when no unverified TPM handoff exists for `task_id`.
    If an unverified handoff exists and fails ANY binding, authorship, or
    live D-319 check, raises ValueError (fail closed with actionable evidence).
    """
    if not task_id:
        return ""
    path = _active_handoff_path(root, task_id)
    if not path.exists() and not path.is_symlink():
        return ""
    if path.is_symlink() or not path.is_file():
        raise ValueError(
            f"TPM assistance handoff for task {task_id!r} is not a regular file: {path}"
        )
    try:
        data = json.loads(path.read_text(errors="replace"))
    except ValueError as exc:
        raise ValueError(
            f"TPM assistance handoff for task {task_id!r} is unreadable JSON: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"TPM assistance handoff for task {task_id!r} must be a JSON object")
    if data.get("verified") is True:
        return ""

    errors: list[str] = []

    # 1. Exact active assignment binding checks.
    if str(data.get("task_id") or "") != task_id:
        errors.append(
            f"mismatched task_id: active task is {task_id!r}, handoff targets {data.get('task_id')!r}"
        )
    handoff_file = str(data.get("file") or "")
    target_file = file or handoff_file
    if file and handoff_file != file:
        errors.append(
            f"mismatched file: active task targets {file!r}, handoff targets {handoff_file!r}"
        )
    elif not handoff_file:
        errors.append("TPM assistance handoff is missing target file")

    cur_spec = _parse_spec_int(spec_version)
    if cur_spec is None:
        cur_spec = _current_frozen_spec_version(root)
    handoff_spec = _parse_spec_int(data.get("spec_version"))
    if handoff_spec is None:
        errors.append(
            f"TPM assistance handoff for task {task_id!r} is missing a valid positive spec_version"
        )
    elif cur_spec is not None and handoff_spec != cur_spec:
        errors.append(
            f"stale TPM assistance for task {task_id!r}: handoff is bound to spec v{handoff_spec}, "
            f"but active spec is v{cur_spec}; rebind and revalidate assistance for v{cur_spec} after refreeze"
        )

    handoff_fp = str(data.get("assignment_fingerprint") or "").strip()
    if assignment_fingerprint:
        if handoff_fp != assignment_fingerprint:
            errors.append(
                f"stale or mismatched assignment_fingerprint for task {task_id!r}: "
                f"active assignment is {assignment_fingerprint!r}, handoff is bound to {handoff_fp!r}"
            )
    elif not handoff_fp:
        errors.append(f"TPM assistance handoff for task {task_id!r} is missing assignment_fingerprint")

    # 2. Verify originating escalation identity and metadata.
    errors.extend(_verify_handoff_origin(root, data))

    # 3. Consolidated authorship & live D-319 revalidation over the complete rendered block.
    rendered = render_tpm_assistance_block(data)
    if source_text is None:
        if target_file and (root / target_file).is_file():
            src = (root / target_file).read_text(errors="replace")
        else:
            src = ""
    else:
        src = source_text
    errors.extend(
        enforce_tpm_assistance_boundary(
            root,
            data,
            target_file=target_file,
            source_text=src,
            rendered_text=rendered,
        )
    )

    if errors:
        raise ValueError(
            f"TPM assistance delivery blocked (fail-closed) for task {task_id!r}: "
            + "; ".join(errors)
        )
    return rendered


def record_tpm_verification(
    root: Path,
    *,
    task_id: str,
    status: str,
    verification_result: str = "",
    file: str = "",
    spec_version: int | str = 0,
    run_id: str = "",
    assignment_fingerprint: str = "",
) -> dict[str, Any] | None:
    """Link subsequent task verification (`verified_pass`/`verified_fail`) to the active TPM response."""
    if status not in ("verified_pass", "verified_fail"):
        raise ValueError("status must be 'verified_pass' or 'verified_fail'")
    handoff = active_tpm_response(
        root,
        task_id,
        file=file,
        spec_version=spec_version or None,
        assignment_fingerprint=assignment_fingerprint,
    )
    if not handoff:
        return None
    esc_id = str(handoff.get("escalation_id") or "")
    resp_event_id = str(handoff.get("tpm_response_event_id") or "")
    spec_val = spec_version or handoff.get("spec_version") or 0
    ev = record_event(
        root,
        spec_version=spec_val,
        run_id=run_id or str(handoff.get("run_id") or ""),
        task_id=task_id,
        file=file or str(handoff.get("file") or ""),
        assignment_ref=esc_id,
        assignment_fingerprint=str(handoff.get("assignment_fingerprint") or ""),
        evidence_ref=str(handoff.get("evidence_ref") or ""),
        diagnosing_role="pipeline",
        failure_origin=str(handoff.get("failure_origin") or "UNRESOLVED"),
        explanation=f"Verification after TPM {handoff.get('assistance_level', '')} response ({esc_id}): {status}",
        tpm_intervention={
            "escalation_id": esc_id,
            "tpm_response_event_id": resp_event_id,
            "verification_status": status,
        },
        assistance_level=str(handoff.get("assistance_level") or "L3"),
        approval_ref=str(handoff.get("approval_ref") or ""),
        verification_result=verification_result or status,
        resolution_status=status,
        escalation_id=esc_id,
    )
    updated = dict(handoff)
    updated["last_verification_status"] = status
    updated["last_verification_event_id"] = ev["event_id"]
    if status == "verified_pass":
        updated["verified"] = True
    _atomic_write_json(_active_handoff_path(root, task_id), updated)

    esc_meta_path_str = str(handoff.get("escalation_meta_path") or "")
    if esc_meta_path_str:
        esc_meta_path = Path(esc_meta_path_str)
        if not esc_meta_path.is_absolute():
            esc_meta_path = root / esc_meta_path
        if esc_meta_path.is_file():
            try:
                meta = json.loads(esc_meta_path.read_text(errors="replace"))
                if isinstance(meta, dict) and str(meta.get("escalation_id") or "") == esc_id:
                    meta["verification_status"] = status
                    meta["verification_event_id"] = ev["event_id"]
                    _atomic_write_json(esc_meta_path, meta)
            except (OSError, ValueError):
                pass
    return ev


def apply_tpm_response(
    root: Path,
    response_path: Path,
    escalation_meta_path: Path,
) -> dict[str, Any]:
    """Validate and record an external TPM escalation response against its originating escalation."""
    escalation_meta = json.loads(escalation_meta_path.read_text())
    response = json.loads(response_path.read_text())
    target_file = str(escalation_meta.get("file") or "")
    source_text = ""
    if target_file and (root / target_file).is_file():
        source_text = (root / target_file).read_text(errors="replace")
    errs = validate_tpm_response(root, response, escalation_meta, source_text=source_text)
    if errs:
        raise ValueError("; ".join(errs))

    event = record_event(
        root,
        spec_version=escalation_meta.get("spec_version") or 0,
        run_id=str(escalation_meta.get("run_id") or ""),
        task_id=str(escalation_meta.get("task_id") or ""),
        file=target_file,
        obligation_ids=list(response.get("obligation_ids") or []),
        assignment_ref=str(escalation_meta.get("escalation_id") or ""),
        assignment_fingerprint=str(escalation_meta.get("assignment_fingerprint") or ""),
        evidence_ref=str(escalation_meta.get("evidence_ref") or ""),
        diagnosing_role="tpm",
        failure_origin=str(response["failure_origin"]),
        contributing_factors=list(response.get("contributing_factors") or []),
        explanation=str(response["explanation"]),
        tpm_intervention={
            "escalation_id": escalation_meta.get("escalation_id", ""),
            "resolution_action": str(response.get("resolution_action") or "")[:400],
            "affected_scope": str(response.get("affected_scope") or "")[:200],
            "why_ordinary_guidance_insufficient": str(
                response.get("why_ordinary_guidance_insufficient") or ""
            )[:300],
            "em_recovery_bypass_reason": str(
                response.get("em_recovery_bypass_reason") or ""
            )[:300],
        },
        assistance_level=str(response["assistance_level"]),
        approval_ref=str(response.get("approval_ref") or ""),
        resolution_status="tpm_responded",
        revision_candidate=str(response.get("revision_candidate") or ""),
        escalation_id=str(escalation_meta.get("escalation_id") or ""),
    )

    updated_meta = dict(escalation_meta)
    updated_meta["tpm_response_recorded"] = True
    updated_meta["tpm_response_event_id"] = event["event_id"]
    updated_meta["tpm_assistance_level"] = event["assistance_level"]
    updated_meta["tpm_failure_origin"] = event["failure_origin"]
    _atomic_write_json(escalation_meta_path, updated_meta)

    task_id = str(escalation_meta.get("task_id") or "")
    if task_id:
        try:
            rel_meta = str(escalation_meta_path.resolve().relative_to(root.resolve()))
        except ValueError:
            rel_meta = str(escalation_meta_path)
        handoff = {
            "schema_version": SCHEMA_VERSION,
            "escalation_id": str(escalation_meta.get("escalation_id") or ""),
            "tpm_response_event_id": event["event_id"],
            "escalation_meta_path": rel_meta,
            "spec_version": escalation_meta.get("spec_version") or 0,
            "run_id": str(escalation_meta.get("run_id") or ""),
            "task_id": task_id,
            "file": target_file,
            "assignment_fingerprint": str(escalation_meta.get("assignment_fingerprint") or ""),
            "evidence_ref": str(escalation_meta.get("evidence_ref") or ""),
            "assistance_level": event["assistance_level"],
            "failure_origin": event["failure_origin"],
            "resolution_action": str(response.get("resolution_action") or "")[:600],
            "guidance": str(response.get("guidance") or "")[:1500],
            "affected_scope": str(response.get("affected_scope") or "")[:300],
            "explanation": str(response.get("explanation") or "")[:600],
            "approval_ref": str(response.get("approval_ref") or "")[:240],
            "applied_at": _utc_now(),
            "verified": False,
        }
        _atomic_write_json(_active_handoff_path(root, task_id), handoff)

    return event


def summarize_role_failures(
    root: Path,
    *,
    spec: int | None = None,
    after: int | None = None,
) -> dict[str, Any]:
    """Compute progressive-intervention metrics and revision backlog from durable JSONL."""
    raw_events = load_events(root, spec=spec, after=after)
    if not raw_events:
        return {
            "events_count": 0,
            "highest_intervention_level": "L0",
            "completed_without_escalation": True,
            "coder_self_recovery": {"attempts": 0, "recovered": 0, "rate": None},
            "em_recovery": {"attempts": 0, "recovered": 0, "failed": 0, "rate": None},
            "tpm_interventions": {
                "total": 0,
                "l3_corrections": 0,
                "l4_enhanced_guidance": 0,
                "l5_supplied_code": 0,
                "compensating_total": 0,
                "verified_pass": 0,
                "verified_fail": 0,
                "pending_verification": 0,
            },
            "failures_by_origin": {k: 0 for k in FAILURE_ORIGINS},
            "reclassifications_count": 0,
            "revision_candidates": [],
            "by_task": {},
            "by_file": {},
        }

    # Deduplicate resumed/replayed events by event_id and non-empty dedupe_key.
    events: list[dict[str, Any]] = []
    seen_eids: set[str] = set()
    seen_dkeys: set[str] = set()
    for ev in raw_events:
        eid = str(ev.get("event_id") or "")
        if eid:
            if eid in seen_eids:
                continue
            seen_eids.add(eid)
        dkey = str(ev.get("dedupe_key") or "").strip()
        if dkey:
            if dkey in seen_dkeys:
                continue
            seen_dkeys.add(dkey)
        events.append(ev)

    # Resolve append-only reclassifications without mutating history.
    superseded_ids = {
        str(e.get("supersedes_event_id") or "")
        for e in events
        if e.get("supersedes_event_id")
    }
    reclassifications = sum(1 for e in events if e.get("supersedes_event_id"))

    # Avoid double-counting an EM `in_progress` start row when a terminal EM outcome
    # (`recovered`, `failed`, `escalated_to_tpm`, `invalid_diagnosis`) is recorded
    # for the same (spec_version, task_id, file).
    em_terminal_keys: set[tuple[Any, str, str]] = set()
    for ev in events:
        em = ev.get("em_intervention") or {}
        if isinstance(em, dict) and em.get("outcome") in (
            "recovered",
            "failed",
            "escalated_to_tpm",
            "invalid_diagnosis",
        ):
            em_terminal_keys.add(
                (ev.get("spec_version"), str(ev.get("task_id") or ""), str(ev.get("file") or ""))
            )

    hi_level = highest_level([str(e.get("assistance_level") or "L0") for e in events])

    coder_attempts = 0
    coder_recovered = 0
    em_attempts = 0
    em_recovered = 0
    em_failed = 0
    l3 = l4 = l5 = 0
    tpm_verif_by_esc: dict[str, str] = {}
    by_origin = {k: 0 for k in FAILURE_ORIGINS}
    candidates: list[dict[str, Any]] = []
    seen_candidates: set[tuple[str, str, str]] = set()
    task_acc: dict[str, dict[str, Any]] = {}
    file_acc: dict[str, dict[str, Any]] = {}

    def _bucket(store: dict[str, dict[str, Any]], key: str, extra: dict[str, Any]) -> dict[str, Any]:
        b = store.get(key)
        if b is None:
            b = {
                **extra,
                "events_count": 0,
                "highest_intervention_level": "L0",
                "coder_attempts": 0,
                "coder_recovered": 0,
                "em_attempts": 0,
                "em_recovered": 0,
                "em_failed": 0,
                "tpm_interventions_total": 0,
            }
            store[key] = b
        return b

    for ev in events:
        eid = str(ev.get("event_id") or "")
        lvl = str(ev.get("assistance_level") or "L0")
        status = str(ev.get("resolution_status") or "")
        origin = str(ev.get("failure_origin") or "UNRESOLVED")
        task_id = str(ev.get("task_id") or "")
        file_path = str(ev.get("file") or "")
        em = ev.get("em_intervention") or {}
        em_in_progress_superseded = (
            isinstance(em, dict)
            and em.get("outcome") == "in_progress"
            and (ev.get("spec_version"), task_id, file_path) in em_terminal_keys
        )
        tpm = ev.get("tpm_intervention") or {}
        is_linked_tpm_verif = (
            isinstance(tpm, dict)
            and bool(tpm.get("tpm_response_event_id"))
            and status in ("verified_pass", "verified_fail")
        )

        # Count origin only for non-superseded failure/diagnosis events (skip pure L0 pass
        # rows, linked TPM verification rows, and EM in_progress rows superseded by a
        # terminal EM outcome row).
        is_failure_record = (
            not is_linked_tpm_verif
            and not em_in_progress_superseded
            and (
                lvl != "L0"
                or status in ("open", "escalated_to_tpm", "verified_fail", "reclassified")
                or origin != "UNRESOLVED"
            )
        )
        if is_failure_record and eid not in superseded_ids and origin in by_origin:
            if not (status == "verified_pass" and origin == "UNRESOLVED"):
                by_origin[origin] += 1

        ev_coder_att = 0
        ev_coder_rec = 0
        cr = ev.get("coder_recovery") or {}
        if isinstance(cr, dict) and cr:
            if cr.get("attempted"):
                coder_attempts += 1
                ev_coder_att = 1
            if cr.get("outcome") == "recovered":
                coder_recovered += 1
                ev_coder_rec = 1

        ev_em_att = 0
        ev_em_rec = 0
        ev_em_fail = 0
        if isinstance(em, dict) and em:
            if em.get("attempted") and not em_in_progress_superseded:
                em_attempts += 1
                ev_em_att = 1
            if em.get("outcome") == "recovered":
                em_recovered += 1
                ev_em_rec = 1
            elif em.get("outcome") in ("failed", "escalated_to_tpm", "invalid_diagnosis"):
                em_failed += 1
                ev_em_fail = 1

        ev_tpm = 0
        esc_id = str(ev.get("escalation_id") or (tpm.get("escalation_id") if isinstance(tpm, dict) else "") or "")
        if ev.get("diagnosing_role") == "tpm" and status == "tpm_responded":
            if lvl == "L3":
                l3 += 1
                ev_tpm = 1
            elif lvl == "L4":
                l4 += 1
                ev_tpm = 1
            elif lvl == "L5":
                l5 += 1
                ev_tpm = 1
            if esc_id:
                tpm_verif_by_esc.setdefault(esc_id, "pending")
        elif is_linked_tpm_verif and esc_id:
            tpm_verif_by_esc[esc_id] = status

        if task_id:
            tb = _bucket(task_acc, task_id, {"file": file_path})
            if not tb["file"] and file_path:
                tb["file"] = file_path
            tb["events_count"] += 1
            tb["highest_intervention_level"] = highest_level([tb["highest_intervention_level"], lvl])
            tb["coder_attempts"] += ev_coder_att
            tb["coder_recovered"] += ev_coder_rec
            tb["em_attempts"] += ev_em_att
            tb["em_recovered"] += ev_em_rec
            tb["em_failed"] += ev_em_fail
            tb["tpm_interventions_total"] += ev_tpm

        if file_path:
            fb = _bucket(file_acc, file_path, {"tasks": set()})
            if task_id:
                fb["tasks"].add(task_id)
            fb["events_count"] += 1
            fb["highest_intervention_level"] = highest_level([fb["highest_intervention_level"], lvl])
            fb["coder_attempts"] += ev_coder_att
            fb["coder_recovered"] += ev_coder_rec
            fb["em_attempts"] += ev_em_att
            fb["em_recovered"] += ev_em_rec
            fb["em_failed"] += ev_em_fail
            fb["tpm_interventions_total"] += ev_tpm

        cand_text = str(ev.get("revision_candidate") or "").strip()
        if cand_text and eid not in superseded_ids:
            key = (task_id, file_path, cand_text)
            if key not in seen_candidates:
                seen_candidates.add(key)
                candidates.append(
                    {
                        "event_id": eid,
                        "task_id": task_id,
                        "file": file_path,
                        "failure_origin": origin,
                        "assistance_level": lvl,
                        "candidate": cand_text,
                    }
                )

    def _finalize_bucket(b: dict[str, Any], *, is_file: bool) -> dict[str, Any]:
        ca, cr_n = b["coder_attempts"], b["coder_recovered"]
        ea, er_n, ef_n = b["em_attempts"], b["em_recovered"], b["em_failed"]
        out: dict[str, Any] = {
            "events_count": b["events_count"],
            "highest_intervention_level": b["highest_intervention_level"],
            "coder_self_recovery": {
                "attempts": ca,
                "recovered": cr_n,
                "rate": round(cr_n / ca, 4) if ca else None,
            },
            "em_recovery": {
                "attempts": ea,
                "recovered": er_n,
                "failed": ef_n,
                "rate": round(er_n / ea, 4) if ea else None,
            },
            "tpm_interventions_total": b["tpm_interventions_total"],
        }
        if is_file:
            out["tasks"] = sorted(b["tasks"])
        else:
            out["file"] = b["file"]
        return out

    by_task = {k: _finalize_bucket(v, is_file=False) for k, v in sorted(task_acc.items())}
    by_file = {k: _finalize_bucket(v, is_file=True) for k, v in sorted(file_acc.items())}

    tpm_total = l3 + l4 + l5
    tpm_v_pass = sum(1 for v in tpm_verif_by_esc.values() if v == "verified_pass")
    tpm_v_fail = sum(1 for v in tpm_verif_by_esc.values() if v == "verified_fail")
    tpm_v_pending = max(0, tpm_total - tpm_v_pass - tpm_v_fail)
    return {
        "events_count": len(events),
        "highest_intervention_level": hi_level,
        "completed_without_escalation": LEVEL_RANK[hi_level] <= LEVEL_RANK["L1"],
        "coder_self_recovery": {
            "attempts": coder_attempts,
            "recovered": coder_recovered,
            "rate": round(coder_recovered / coder_attempts, 4) if coder_attempts else None,
        },
        "em_recovery": {
            "attempts": em_attempts,
            "recovered": em_recovered,
            "failed": em_failed,
            "rate": round(em_recovered / em_attempts, 4) if em_attempts else None,
        },
        "tpm_interventions": {
            "total": tpm_total,
            "l3_corrections": l3,
            "l4_enhanced_guidance": l4,
            "l5_supplied_code": l5,
            "compensating_total": l4 + l5,
            "verified_pass": tpm_v_pass,
            "verified_fail": tpm_v_fail,
            "pending_verification": tpm_v_pending,
        },
        "failures_by_origin": by_origin,
        "reclassifications_count": reclassifications,
        "revision_candidates": candidates,
        "by_task": by_task,
        "by_file": by_file,
    }


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest="cmd", required=True)

    rec = sub.add_parser("record")
    rec.add_argument("--spec", default="0")
    rec.add_argument("--run-id", default="")
    rec.add_argument("--task-id", default="")
    rec.add_argument("--file", default="")
    rec.add_argument("--group-index", type=int, default=None)
    rec.add_argument("--obligations", nargs="*", default=[])
    rec.add_argument("--assignment-ref", default="")
    rec.add_argument("--fingerprint", default="")
    rec.add_argument("--evidence-ref", default="")
    rec.add_argument("--role", default="pipeline")
    rec.add_argument("--origin", default="UNRESOLVED", choices=FAILURE_ORIGINS)
    rec.add_argument("--contributing", nargs="*", default=[])
    rec.add_argument("--explanation", default="")
    rec.add_argument("--level", default="L0", choices=INTERVENTION_LEVELS)
    rec.add_argument("--approval-ref", default="")
    rec.add_argument("--verification", default="")
    rec.add_argument("--status", default="open", choices=RESOLUTION_STATUSES)
    rec.add_argument("--candidate", default="")
    rec.add_argument("--escalation-id", default="")
    rec.add_argument("--dedupe-key", default="")
    rec.add_argument("--coder-recovery-json", default="")
    rec.add_argument("--em-intervention-json", default="")

    recl = sub.add_parser("reclassify")
    recl.add_argument("--event-id", required=True)
    recl.add_argument("--origin", required=True, choices=FAILURE_ORIGINS)
    recl.add_argument("--explanation", required=True)
    recl.add_argument("--evidence-ref", required=True)
    recl.add_argument("--role", default="tpm")
    recl.add_argument("--contributing", nargs="*", default=[])
    recl.add_argument("--candidate", default="")

    wesc = sub.add_parser("write-escalation")
    wesc.add_argument("--esc-dir", type=Path, required=True)
    wesc.add_argument("--kind", required=True)
    wesc.add_argument("--task-id", required=True)
    wesc.add_argument("--spec", default="0")
    wesc.add_argument("--file", default="")
    wesc.add_argument("--run-id", default="")
    wesc.add_argument("--fingerprint", default="")
    wesc.add_argument("--evidence-ref", default="")
    wesc.add_argument("--em-verdict", default="")
    wesc.add_argument("--em-attempted", action="store_true")
    wesc.add_argument("--em-interventions", type=int, default=0)

    vresp = sub.add_parser("validate-tpm-response")
    vresp.add_argument("response", type=Path)
    vresp.add_argument("escalation_meta", type=Path)

    aresp = sub.add_parser("apply-tpm-response")
    aresp.add_argument("response", type=Path)
    aresp.add_argument("escalation_meta", type=Path)

    ract = sub.add_parser("render-active")
    ract.add_argument("--task-id", required=True)
    ract.add_argument("--file", default="")
    ract.add_argument("--spec", default=None)
    ract.add_argument("--fingerprint", default="")

    rver = sub.add_parser("record-verification")
    rver.add_argument("--task-id", required=True)
    rver.add_argument("--status", required=True, choices=("verified_pass", "verified_fail"))
    rver.add_argument("--file", default="")
    rver.add_argument("--spec", default="0")
    rver.add_argument("--run-id", default="")
    rver.add_argument("--fingerprint", default="")
    rver.add_argument("--verification", default="")

    over = sub.add_parser("origin-for-verdict")
    over.add_argument("verdict")

    summ = sub.add_parser("summary")
    summ.add_argument("--spec", type=int, default=None)
    summ.add_argument("--after", type=int, default=None)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "record":
            cr = json.loads(args.coder_recovery_json) if args.coder_recovery_json else None
            em = json.loads(args.em_intervention_json) if args.em_intervention_json else None
            row = record_event(
                args.root,
                spec_version=args.spec,
                run_id=args.run_id,
                task_id=args.task_id,
                file=args.file,
                group_index=args.group_index,
                obligation_ids=args.obligations,
                assignment_ref=args.assignment_ref,
                assignment_fingerprint=args.fingerprint,
                evidence_ref=args.evidence_ref,
                diagnosing_role=args.role,
                failure_origin=args.origin,
                contributing_factors=args.contributing,
                explanation=args.explanation,
                coder_recovery=cr,
                em_intervention=em,
                assistance_level=args.level,
                approval_ref=args.approval_ref,
                verification_result=args.verification,
                resolution_status=args.status,
                revision_candidate=args.candidate,
                escalation_id=args.escalation_id,
                dedupe_key=args.dedupe_key,
            )
            print(row["event_id"])
            return 0
        if args.cmd == "reclassify":
            row = reclassify_event(
                args.root,
                args.event_id,
                new_origin=args.origin,
                explanation=args.explanation,
                evidence_ref=args.evidence_ref,
                diagnosing_role=args.role,
                contributing_factors=args.contributing,
                revision_candidate=args.candidate,
            )
            print(row["event_id"])
            return 0
        if args.cmd == "write-escalation":
            meta = write_escalation_metadata(
                args.root,
                args.esc_dir,
                kind=args.kind,
                task_id=args.task_id,
                spec_version=args.spec,
                file=args.file,
                run_id=args.run_id,
                assignment_fingerprint=args.fingerprint,
                evidence_ref=args.evidence_ref,
                em_verdict=args.em_verdict,
                em_recovery_attempted=args.em_attempted,
                em_interventions_used=args.em_interventions,
            )
            print(meta["escalation_id"])
            return 0
        if args.cmd == "validate-tpm-response":
            meta = json.loads(args.escalation_meta.read_text())
            resp = json.loads(args.response.read_text())
            target_file = str(meta.get("file") or "")
            src = (args.root / target_file).read_text(errors="replace") if target_file and (args.root / target_file).is_file() else ""
            errs = validate_tpm_response(args.root, resp, meta, source_text=src)
            if errs:
                for e in errs:
                    print(e, file=sys.stderr)
                return 1
            print(f"valid:{resp['assistance_level']}:{resp['failure_origin']}")
            return 0
        if args.cmd == "apply-tpm-response":
            ev = apply_tpm_response(args.root, args.response, args.escalation_meta)
            print(json.dumps({"event_id": ev["event_id"], "assistance_level": ev["assistance_level"], "failure_origin": ev["failure_origin"]}))
            return 0
        if args.cmd == "render-active":
            text = render_active_tpm_response(
                args.root,
                args.task_id,
                file=args.file,
                spec_version=args.spec,
                assignment_fingerprint=args.fingerprint,
            )
            if text:
                print(text)
            return 0
        if args.cmd == "record-verification":
            ev = record_tpm_verification(
                args.root,
                task_id=args.task_id,
                status=args.status,
                verification_result=args.verification,
                file=args.file,
                spec_version=args.spec,
                run_id=args.run_id,
                assignment_fingerprint=args.fingerprint,
            )
            if ev:
                print(ev["event_id"])
            return 0
        if args.cmd == "origin-for-verdict":
            print(origin_for_em_verdict(args.verdict))
            return 0
        if args.cmd == "summary":
            print(json.dumps(summarize_role_failures(args.root, spec=args.spec, after=args.after), indent=2))
            return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"role-failure-log: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
