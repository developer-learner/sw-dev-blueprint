#!/usr/bin/env python3
"""Append-only mechanical execution-loop history for Blueprint runs.

Persists structured `loop-event.v1` JSONL records to `.measurement/loop-events.jsonl`
(self-ignored by `.measurement/.gitignore`, pulled home by `vm-sync`).

Design invariants:
- Zero LLM calls, no database, no background service.
- Observed facts are strictly separated from model/TPM diagnoses.
- Attempted recovery is strictly separated from verified recovery.
- Replay/resume duplicates are dropped deterministically via `dedupe_key`.
- Secrets/credentials are scrubbed before writing.
- Logging failures emit a visible `[evidence-gap]` warning and never disrupt
  healthy pipeline execution.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

SCHEMA_VERSION = "loop-event.v1"
LOG_REL = Path(".measurement") / "loop-events.jsonl"
RAW_REL = Path(".measurement") / "loop-raw.jsonl"
ARTIFACTS_REL = Path(".measurement") / "artifacts"
HIERARCHY_SNAP_FMT = "hierarchy-recovery-v{spec}.json"
MAX_ARTIFACT_BYTES = 262_144  # 256 KiB cap for preserved diagnosis/escalation JSONs
MAX_TEXT_FIELD = 1200

EXECUTION_STATUSES = (
    "started",
    "succeeded",
    "failed",
    "no_changes",
    "refused",
    "interrupted",
    "cancelled",
    "abandoned",
)
VERIFICATION_STATUSES = (
    "not_run",
    "not_yet_verified",
    "deferred_pending_final_suite",
    "verified_pass",
    "verified_fail",
)
RECOVERY_LAYERS = (
    "none",
    "L1_coder_repair",
    "L2_em_corrective",
    "L3_tpm_correction",
    "L4_tpm_guidance",
    "L5_tpm_supplied_code",
)

_SECRET_KEY_IDENT = r"[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY)(?:_[A-Z0-9_]+)?"

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S), "[REDACTED:private_key]"),
    (re.compile(r"(?i)(authorization\s*:\s*(?:bearer|basic|token)\s+)[^\s\"']{8,}"), r"\1[REDACTED:auth_header]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{16,}"), r"\1[REDACTED:bearer]"),
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b"), "[REDACTED:api_key]"),
    (re.compile(r"(https?://[^/\s:@]+:)[^@\s/]+(@)"), r"\1[REDACTED:url_cred]\2"),
    (re.compile(rf"(?i)(\b{_SECRET_KEY_IDENT}\b[\"']?\s*[:=]\s*)([\"'])(?:\\.|(?!\2).)+\2"), r"\1\2[REDACTED:env_secret]\2"),
    (re.compile(rf"(?i)(\b{_SECRET_KEY_IDENT}\b[\"']?\s*[:=]\s*)(?![\"'\s])([^\s,;}})'\"]+)"), r"\1[REDACTED:env_secret]"),
]


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def warn_gap(msg: str) -> None:
    print(f"loop-history: WARNING [evidence-gap]: {msg}", file=sys.stderr)


def sanitize_text(text: Any, limit: int = MAX_TEXT_FIELD) -> str:
    if text is None:
        return ""
    out = str(text)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    out = out.strip()
    if limit > 0 and len(out) > limit:
        out = out[:limit] + "...[truncated]"
    return out


def sanitize_value(val: Any) -> Any:
    if isinstance(val, str):
        return sanitize_text(val)
    if isinstance(val, list):
        return [sanitize_value(v) for v in val]
    if isinstance(val, dict):
        return {str(k): sanitize_value(v) for k, v in val.items()}
    return val


def _ensure_meas_dir(root: Path) -> Path:
    meas = root / ".measurement"
    meas.mkdir(parents=True, exist_ok=True)
    gi = meas / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n")
    return meas


def _short_id(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    os.replace(fh.name, path)


def _safe_slug(raw: str, fallback: str = "run") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-.")
    return cleaned[:64] or fallback


def load_events(
    root: Path,
    *,
    dedupe: bool = True,
    spec: int | None = None,
    run_id: str | None = None,
    task_id: str | None = None,
    consolidate: bool = True,
) -> list[dict[str, Any]]:
    if consolidate and (root / RAW_REL).is_file() and not (root / RAW_REL).is_symlink():
        consolidate_raw(root)
    path = root / LOG_REL
    if not path.is_file() or path.is_symlink():
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        warn_gap(f"could not read {LOG_REL}: {exc}")
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            warn_gap(f"skipping malformed JSONL line in {LOG_REL}")
            continue
        if not isinstance(row, dict):
            continue
        if dedupe:
            eid = str(row.get("event_id") or "")
            dkey = str(row.get("dedupe_key") or "").strip()
            if (eid and eid in seen_ids) or (dkey and dkey in seen_keys):
                continue
            if eid:
                seen_ids.add(eid)
            if dkey:
                seen_keys.add(dkey)
        ctx = row.get("context") if isinstance(row.get("context"), dict) else {}
        if spec is not None and ctx.get("spec_version") != spec:
            continue
        if run_id and str(ctx.get("run_id") or "") != run_id:
            continue
        if task_id and str(ctx.get("task_id") or "") != task_id:
            continue
        out.append(row)
    return out


def record_event(
    root: Path,
    *,
    event_type: str,
    dedupe_key: str = "",
    parent_event_id: str = "",
    context: dict[str, Any] | None = None,
    actor: dict[str, Any] | None = None,
    metrics: dict[str, Any] | None = None,
    observed: dict[str, Any] | None = None,
    diagnosis: dict[str, Any] | None = None,
    recovery: dict[str, Any] | None = None,
    artifacts: dict[str, Any] | None = None,
    source_kind: str = "live",
    ts: str = "",
    strict: bool = False,
) -> dict[str, Any] | None:
    """Append one `loop-event.v1` record. Never raises unless `strict=True`."""
    try:
        _ensure_meas_dir(root)
        log_path = root / LOG_REL
        if log_path.is_symlink():
            raise OSError(f"{LOG_REL} is a symlink")

        clean_dedupe = sanitize_text(dedupe_key, limit=240)
        if clean_dedupe:
            for existing in load_events(root, dedupe=False):
                if str(existing.get("dedupe_key") or "").strip() == clean_dedupe:
                    return existing

        event_ts = ts or utc_now()
        ctx = sanitize_value(dict(context or {}))
        obs = sanitize_value(dict(observed or {}))
        rec = dict(recovery or {})
        verif = obs.get("verification") if isinstance(obs.get("verification"), dict) else {}
        # Verified recovery is ONLY permitted when actual verification passed.
        if rec.get("verified_recovered") is True and verif.get("status") != "verified_pass":
            rec["verified_recovered"] = False
            warn_gap(f"downgraded verified_recovered=true without verified_pass on {event_type}")

        seed = f"{event_ts}|{event_type}|{clean_dedupe}|{parent_event_id}|{ctx.get('run_id','')}|{ctx.get('task_id','')}|{ctx.get('attempt','')}|{os.getpid()}"
        event_id = f"evt-{_short_id(seed)}"

        row: dict[str, Any] = {
            "schema": SCHEMA_VERSION,
            "event_id": event_id,
            "dedupe_key": clean_dedupe,
            "parent_event_id": str(parent_event_id or ""),
            "ts": event_ts,
            "event_type": str(event_type),
            "source_kind": str(source_kind or "live"),
            "context": ctx,
            "actor": sanitize_value(dict(actor or {})),
            "metrics": dict(metrics or {}),
            "observed": obs,
            "diagnosis": sanitize_value(dict(diagnosis)) if diagnosis else None,
            "recovery": {
                "recovery_layer": str(rec.get("recovery_layer") or "none"),
                "attempted": bool(rec.get("attempted", False)),
                "verified_recovered": bool(rec.get("verified_recovered", False)),
            },
            "artifacts": sanitize_value(dict(artifacts or {})),
        }
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
        return row
    except (OSError, ValueError, TypeError) as exc:
        warn_gap(f"failed to append {event_type}: {exc}")
        if strict:
            raise
        return None


def preserve_artifact(
    root: Path,
    src_path: Path,
    *,
    run_id: str,
    label: str = "",
) -> str:
    """Copy a compact evidence file into `.measurement/artifacts/<run_id>/` (secret-scrubbed).

    Returns a durable workspace-relative POSIX path, or "" if unavailable.
    """
    try:
        if not src_path.is_file() or src_path.is_symlink():
            warn_gap(f"artifact unavailable or symlinked: {src_path}")
            return ""
        size = src_path.stat().st_size
        if size > MAX_ARTIFACT_BYTES:
            warn_gap(f"artifact exceeds {MAX_ARTIFACT_BYTES} bytes, skipping copy: {src_path.name}")
            return ""
        _ensure_meas_dir(root)
        rslug = _safe_slug(run_id, "unknown-run")
        dest_dir = root / ARTIFACTS_REL / rslug
        dest_dir.mkdir(parents=True, exist_ok=True)
        fname = _safe_slug(label or src_path.name, src_path.name)
        dest = dest_dir / fname
        raw = src_path.read_text(encoding="utf-8", errors="replace")
        cleaned = sanitize_text(raw, limit=0)
        dest.write_text(cleaned + ("\n" if cleaned and not cleaned.endswith("\n") else ""), encoding="utf-8")
        return dest.relative_to(root).as_posix()
    except (OSError, ValueError) as exc:
        warn_gap(f"could not preserve artifact {src_path}: {exc}")
        return ""


def snapshot_hierarchy_recovery(
    root: Path,
    spec: int,
    *,
    run_id: str = "",
) -> dict[str, Any]:
    """Snapshot `.pipeline-state/hierarchy-<spec>/` into durable `.measurement/hierarchy-recovery-v<spec>.json`."""
    stats: dict[str, Any] = {
        "schema": "hierarchy-recovery-snapshot.v1",
        "spec_version": spec,
        "run_id": run_id,
        "captured_at": utc_now(),
        "interventions": 0,
        "briefs_issued": 0,
        "briefs_applied": 0,
        "briefs_no_changes": 0,
        "briefs_failed": 0,
        "recoveries_succeeded": 0,
        "recoveries_failed": 0,
        "tpm_escalations": 0,
        "tasks": {},
    }
    hdir = root / ".pipeline-state" / f"hierarchy-{spec}"
    if hdir.is_dir():
        for f in sorted(hdir.iterdir()):
            if not f.is_file() or f.suffix in (".tmp", ".next"):
                continue
            try:
                data = json.loads(f.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            tid = f.name
            interventions = int(data.get("em_interventions") or 0)
            stats["interventions"] += interventions
            t_issued = t_applied = t_noch = t_fail = t_ok = t_bad = t_esc = 0
            for rec in data.get("recovery_history") or []:
                if not isinstance(rec, dict):
                    continue
                t_issued += int(rec.get("briefs_issued") or 0)
                outcome = rec.get("outcome") or ""
                if outcome == "succeeded":
                    t_ok += 1
                elif outcome and outcome != "in_progress":
                    t_bad += 1
                    t_esc += 1
            for res in data.get("corrective_results") or []:
                if not isinstance(res, dict):
                    continue
                st = res.get("status")
                if st == "applied":
                    t_applied += 1
                elif st == "no_changes":
                    t_noch += 1
                elif st == "failed":
                    t_fail += 1
            stats["briefs_issued"] += t_issued
            stats["briefs_applied"] += t_applied
            stats["briefs_no_changes"] += t_noch
            stats["briefs_failed"] += t_fail
            stats["recoveries_succeeded"] += t_ok
            stats["recoveries_failed"] += t_bad
            stats["tpm_escalations"] += t_esc
            stats["tasks"][tid] = {
                "stage": data.get("stage", ""),
                "groups_total": len(data.get("groups") or []),
                "interventions": interventions,
                "briefs_issued": t_issued,
                "briefs_applied": t_applied,
                "briefs_no_changes": t_noch,
                "briefs_failed": t_fail,
                "recoveries_succeeded": t_ok,
                "recoveries_failed": t_bad,
                "tpm_escalations": t_esc,
            }
    try:
        _ensure_meas_dir(root)
        out = root / ".measurement" / HIERARCHY_SNAP_FMT.format(spec=spec)
        if not out.is_symlink():
            _atomic_write_json(out, stats)
    except OSError as exc:
        warn_gap(f"could not write hierarchy recovery snapshot for v{spec}: {exc}")
    return stats


def find_interrupted(root: Path, *, run_id: str | None = None) -> list[dict[str, Any]]:
    """Return `*_started` events that have no matching `*_finished` event."""
    events = load_events(root, dedupe=True, run_id=run_id)
    finished_parents = {
        str(e.get("parent_event_id") or "")
        for e in events
        if str(e.get("event_type") or "").endswith("_finished") and e.get("parent_event_id")
    }
    finished_keys = {
        str(e.get("dedupe_key") or "").replace(":finished", ":started")
        for e in events
        if str(e.get("event_type") or "").endswith("_finished") and str(e.get("dedupe_key") or "").endswith(":finished")
    }
    return [
        e for e in events
        if str(e.get("event_type") or "").endswith("_started")
        and str(e.get("event_id") or "") not in finished_parents
        and str(e.get("dedupe_key") or "") not in finished_keys
    ]


def summarize_events(root: Path, *, spec: int | None = None, run_id: str | None = None) -> dict[str, Any]:
    events = load_events(root, dedupe=True, spec=spec, run_id=run_id)
    by_type: dict[str, int] = {}
    by_task: dict[str, int] = {}
    for ev in events:
        et = str(ev.get("event_type") or "unknown")
        by_type[et] = by_type.get(et, 0) + 1
        tid = str((ev.get("context") or {}).get("task_id") or "")
        if tid:
            by_task[tid] = by_task.get(tid, 0) + 1
    return {
        "events_count": len(events),
        "by_type": dict(sorted(by_type.items())),
        "by_task": dict(sorted(by_task.items())),
        "interrupted_count": len(find_interrupted(root, run_id=run_id)),
    }


def _parse_meta_file(path: Path) -> tuple[str, dict[str, Any]]:
    """Parse a Blueprint `.meta` key=value file into `(model, metrics)`."""
    meta: dict[str, str] = {}
    try:
        if not path.is_file() or path.is_symlink():
            return "", {}
        for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in ln:
                k, v = ln.strip().split("=", 1)
                meta[k] = v
    except OSError:
        return "", {}
    metrics: dict[str, Any] = {}
    if meta.get("call_id"):
        metrics["call_id"] = sanitize_text(meta["call_id"], limit=120)
    for k in ("prompt_tokens", "completion_tokens", "total_tokens", "duration_ms"):
        if meta.get(k, "").isdigit():
            metrics[k] = int(meta[k])
    raw_cost = meta.get("cost_usd", "").strip()
    if raw_cost:
        try:
            cost_val = float(raw_cost)
            if cost_val >= 0.0:
                metrics["cost_usd"] = cost_val
        except ValueError:
            pass
    return sanitize_text(meta.get("model", ""), limit=160), metrics


def _sanitize_artifact_file_in_place(path: Path) -> bool:
    """Redact secrets and enforce MAX_ARTIFACT_BYTES on a raw-copied artifact.

    Returns True only when the file is verified sanitized on disk; returns False
    (with an evidence-gap warning) on any missing/symlink/binary/write failure.
    """
    tmp_name: str | None = None
    try:
        if not path.is_file() or path.is_symlink():
            warn_gap(f"cannot sanitize missing or symlinked artifact {path}")
            return False
        raw = path.read_bytes()
        if b"\x00" in raw:
            warn_gap(f"cannot sanitize binary artifact {path}")
            return False
        truncated = len(raw) > MAX_ARTIFACT_BYTES
        text = raw[:MAX_ARTIFACT_BYTES].decode("utf-8", errors="replace")
        clean = sanitize_text(text, limit=MAX_ARTIFACT_BYTES)
        if truncated:
            clean += "\n...[truncated]"
        if clean.encode("utf-8") != raw:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
                delete=False, encoding="utf-8",
            ) as fh:
                tmp_name = fh.name
                fh.write(clean)
            os.replace(tmp_name, path)
            tmp_name = None
        return True
    except OSError as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        warn_gap(f"could not sanitize artifact {path}: {exc}")
        return False


def consolidate_raw(
    root: Path,
    *,
    run_id: str = "",
    raw_path: Path | None = None,
    unlink_raw: bool = True,
    raise_on_error: bool = False,
) -> int:
    """Fold a raw JSONL log (default `.measurement/loop-raw.jsonl`) into `.measurement/loop-events.jsonl`."""
    src_raw = raw_path if raw_path is not None else (root / RAW_REL)
    if not src_raw.is_file() or src_raw.is_symlink():
        return 0
    try:
        _ensure_meas_dir(root)
        log_path = root / LOG_REL
        if log_path.is_symlink():
            raise OSError(f"{LOG_REL} is a symlink")

        existing = load_events(root, dedupe=False, consolidate=False)
        seen_ids: set[str] = {str(r.get("event_id") or "") for r in existing if r.get("event_id")}
        seen_keys: set[str] = {
            str(r.get("dedupe_key") or "").strip()
            for r in existing
            if str(r.get("dedupe_key") or "").strip()
        }

        raw_lines = src_raw.read_text(encoding="utf-8", errors="replace").splitlines()
        new_rows: list[dict[str, Any]] = []
        artifacts_to_sanitize: set[Path] = set()
        for line in raw_lines:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
            except ValueError:
                warn_gap(f"skipping malformed raw JSONL line in {RAW_REL}")
                continue
            if not isinstance(raw, dict):
                continue
            event_type = str(raw.get("event_type") or "").strip()
            if not event_type:
                continue
            clean_dedupe = sanitize_text(raw.get("dedupe_key") or "", limit=240)
            if clean_dedupe and clean_dedupe in seen_keys:
                continue

            event_ts = str(raw.get("ts") or "") or utc_now()
            ctx = sanitize_value(dict(raw.get("context") or {}))
            actor = sanitize_value(dict(raw.get("actor") or {}))
            metrics = dict(raw.get("metrics") or {})
            obs = sanitize_value(dict(raw.get("observed") or {}))
            diag_raw = raw.get("diagnosis")
            diag = sanitize_value(dict(diag_raw)) if isinstance(diag_raw, dict) and diag_raw else None
            rec = dict(raw.get("recovery") or {})
            arts = sanitize_value(dict(raw.get("artifacts") or {}))

            meta_path_str = str(raw.get("meta_path") or "").strip()
            if meta_path_str:
                mp = Path(meta_path_str)
                if not mp.is_absolute():
                    mp = root / mp
                m_model, m_metrics = _parse_meta_file(mp)
                if m_model and not actor.get("model"):
                    actor["model"] = m_model
                for mk, mv in m_metrics.items():
                    metrics.setdefault(mk, mv)

            for art_val in arts.values():
                if isinstance(art_val, str) and art_val.startswith(".measurement/artifacts/"):
                    artifacts_to_sanitize.add(root / art_val)

            verif = obs.get("verification") if isinstance(obs.get("verification"), dict) else {}
            if rec.get("verified_recovered") is True and verif.get("status") != "verified_pass":
                rec["verified_recovered"] = False
                warn_gap(f"downgraded verified_recovered=true without verified_pass on {event_type}")

            supplied_eid = sanitize_text(raw.get("event_id") or "", limit=120)
            if supplied_eid:
                event_id = supplied_eid
            else:
                seed = f"{event_ts}|{event_type}|{clean_dedupe}|{raw.get('parent_event_id','')}|{ctx.get('run_id','')}|{ctx.get('task_id','')}|{ctx.get('attempt','')}"
                event_id = f"evt-{_short_id(seed)}"
            if event_id in seen_ids:
                continue

            row: dict[str, Any] = {
                "schema": SCHEMA_VERSION,
                "event_id": event_id,
                "dedupe_key": clean_dedupe,
                "parent_event_id": sanitize_text(raw.get("parent_event_id") or "", limit=120),
                "ts": event_ts,
                "event_type": event_type,
                "source_kind": str(raw.get("source_kind") or "live"),
                "context": ctx,
                "actor": actor,
                "metrics": metrics,
                "observed": obs,
                "diagnosis": diag,
                "recovery": {
                    "recovery_layer": str(rec.get("recovery_layer") or "none"),
                    "attempted": bool(rec.get("attempted", False)),
                    "verified_recovered": bool(rec.get("verified_recovered", False)),
                },
                "artifacts": arts,
            }
            seen_ids.add(event_id)
            if clean_dedupe:
                seen_keys.add(clean_dedupe)
            new_rows.append(row)

        failed_arts: set[str] = set()
        for ap in sorted(artifacts_to_sanitize):
            if not _sanitize_artifact_file_in_place(ap):
                try:
                    failed_arts.add(ap.relative_to(root).as_posix())
                except ValueError:
                    failed_arts.add(str(ap))
                if ap.is_file() and not ap.is_symlink():
                    try:
                        ap.unlink()
                    except OSError as uexc:
                        warn_gap(f"could not remove unsanitized artifact {ap}: {uexc}")

        if failed_arts:
            for row in new_rows:
                arts = row.get("artifacts")
                if isinstance(arts, dict):
                    for k in [k for k, v in arts.items() if isinstance(v, str) and v in failed_arts]:
                        arts.pop(k, None)

        if new_rows:
            with log_path.open("a", encoding="utf-8") as fh:
                for row in new_rows:
                    fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")

        if unlink_raw:
            try:
                src_raw.unlink()
            except OSError:
                pass
        return len(new_rows)
    except (OSError, ValueError, TypeError) as exc:
        warn_gap(f"failed to consolidate {RAW_REL}: {exc}")
        if raise_on_error:
            raise
        return 0


def finalize_run(
    root: Path,
    *,
    spec: int = 0,
    run_id: str = "",
    snapshot_hierarchy: bool = False,
) -> dict[str, Any]:
    """Post-run consolidation: fold raw events, sanitize artifacts, and optionally snapshot hierarchy state."""
    added = consolidate_raw(root, run_id=run_id)
    snap = None
    if snapshot_hierarchy and spec > 0:
        snap = snapshot_hierarchy_recovery(root, spec, run_id=run_id)
    return {"consolidated": added, "snapshot_written": snap is not None}


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest="cmd", required=True)

    rec = sub.add_parser("record")
    rec.add_argument("--event-type", required=True)
    rec.add_argument("--dedupe-key", default="")
    rec.add_argument("--parent-event-id", default="")
    rec.add_argument("--context-json", default="{}")
    rec.add_argument("--actor-json", default="{}")
    rec.add_argument("--metrics-json", default="{}")
    rec.add_argument("--observed-json", default="{}")
    rec.add_argument("--diagnosis-json", default="")
    rec.add_argument("--recovery-json", default="{}")
    rec.add_argument("--artifacts-json", default="{}")
    rec.add_argument("--source-kind", default="live")

    pa = sub.add_parser("preserve-artifact")
    pa.add_argument("src", type=Path)
    pa.add_argument("--run-id", required=True)
    pa.add_argument("--label", default="")

    sn = sub.add_parser("snapshot-hierarchy")
    sn.add_argument("--spec", type=int, required=True)
    sn.add_argument("--run-id", default="")

    fn = sub.add_parser("finalize")
    fn.add_argument("--spec", type=int, default=0)
    fn.add_argument("--run-id", default="")
    fn.add_argument("--snapshot-hierarchy", action="store_true")

    cf = sub.add_parser("consolidate-file")
    cf.add_argument("src", type=Path)

    sf = sub.add_parser("sanitize-file")
    sf.add_argument("--print-ok", action="store_true")
    sf.add_argument("paths", nargs="+")

    it = sub.add_parser("interrupted")
    it.add_argument("--run-id", default=None)

    sm = sub.add_parser("summary")
    sm.add_argument("--spec", type=int, default=None)
    sm.add_argument("--run-id", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "record":
        row = record_event(
            args.root,
            event_type=args.event_type,
            dedupe_key=args.dedupe_key,
            parent_event_id=args.parent_event_id,
            context=json.loads(args.context_json) if args.context_json else {},
            actor=json.loads(args.actor_json) if args.actor_json else {},
            metrics=json.loads(args.metrics_json) if args.metrics_json else {},
            observed=json.loads(args.observed_json) if args.observed_json else {},
            diagnosis=json.loads(args.diagnosis_json) if args.diagnosis_json else None,
            recovery=json.loads(args.recovery_json) if args.recovery_json else {},
            artifacts=json.loads(args.artifacts_json) if args.artifacts_json else {},
            source_kind=args.source_kind,
        )
        if row:
            print(row["event_id"])
        return 0
    if args.cmd == "preserve-artifact":
        print(preserve_artifact(args.root, args.src, run_id=args.run_id, label=args.label))
        return 0
    if args.cmd == "snapshot-hierarchy":
        snap = snapshot_hierarchy_recovery(args.root, args.spec, run_id=args.run_id)
        print(json.dumps(snap, indent=2))
        return 0
    if args.cmd == "finalize":
        out = finalize_run(
            args.root,
            spec=args.spec,
            run_id=args.run_id,
            snapshot_hierarchy=args.snapshot_hierarchy,
        )
        print(json.dumps(out))
        return 0
    if args.cmd == "consolidate-file":
        try:
            added = consolidate_raw(args.root, raw_path=args.src, unlink_raw=False, raise_on_error=True)
        except (OSError, ValueError, TypeError):
            return 1
        print(f"loop-events.jsonl: consolidated {added} raw row(s)")
        return 0
    if args.cmd == "sanitize-file":
        all_ok = True
        for raw_p in args.paths:
            if _sanitize_artifact_file_in_place(Path(raw_p)):
                if args.print_ok:
                    print(raw_p)
            else:
                all_ok = False
        return 0 if all_ok else 1
    if args.cmd == "interrupted":
        print(json.dumps(find_interrupted(args.root, run_id=args.run_id), indent=2))
        return 0
    if args.cmd == "summary":
        print(json.dumps(summarize_events(args.root, spec=args.spec, run_id=args.run_id), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
