#!/usr/bin/env python3
"""
metrics-report — the metrics layer (D-126): per-milestone aggregate over the
data the pipeline already writes — read ONLY from artifacts that survive the
success teardown's `rm -rf .pipeline-state` (orchestrate.sh; D-126 ordering in
its success path, P3-5's SHA-verified `[success]` commit guard — the row is
bound to the commit THIS run made, never a stale HEAD). D-108's lesson,
applied: the row must be recomputable after the milestone, from what outlives
it.

Durable sources (all survive teardown):
  - .measurement/counters            one start row and one exit row per run:
                                     rc, phase, task, spec, elapsed, and for a
                                     stop its class and reason (D-288)
  - .measurement/timings-<TS>.tsv    per-run timings copies
  - .em-archive/*/meta.txt           EM call outcome + gate result (spec-tagged)
  - .pipeline-flakes.json            committed per-spec flake history (D-111)
  - git history                      milestone ref, date, feature version,
                                     and who changed the build lane (D-211)
  - .measurement/legacy-v<N>.json    existing-suite regression record (D-212)

A milestone owns every run and every EM call since the previous success, not
only those of its last freeze (D-288).

D-211 columns, from the D-174 `Swbp-Role` commit trailers: `human_edits` =
commits during this milestone (first refreeze since the previous [success]
up to this [success]) that change build-lane files (`.gate-paths` build=)
and were NOT made by the pipeline (role human, or no trailer: a hand
commit). `post_success_fixes` = the same kind of commit between the PREVIOUS
[success] and this milestone's first refreeze — hand repairs to work the
pipeline had already declared done ("" when there is no previous success).
`legacy_regressions` = existing-suite tests failing at success that the
project's legacy pin does not list as known failures ("" when the project
has no legacy pin, D-212).

D-289 columns, from the committed prompts (authorship.py): files accepted on the
first attempt / files written, apart for code the coder wrote on its own, code
its brief partly gave, and code its brief supplied. Supplied code is no evidence
of what the coder can write, so the three are never added up.

Appends one TSV row per milestone to .measurement/metrics.tsv (idempotent: a
milestone+feature already recorded is skipped). With --evidence it prints the
same numbers WITHOUT writing anything — the measured-evidence block a D-115
retirement entry must cite. A report, never a gate: nothing in the completion
path reads the output, and a write can never fail a run (wired with `|| true`
in orchestrate.sh). Invoke from the project root (or pass --root).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import authorship
import role_exceptions
import role_failure_log

COLS = [
    "milestone", "date", "feature", "gate_hours", "selftest_count",
    "selftest_s", "em_calls", "em_waste", "flakes", "success_runs",
    "retry_runs", "human_edits", "post_success_fixes", "legacy_regressions",
    "coded_independent", "coded_guided", "coded_supplied",
]
PIPELINE_ROLES = role_exceptions.CODE_ROLES   # any other role changing the code did it by hand
METRICS_REL = Path(".measurement") / "metrics.tsv"
RE_FEATURE = re.compile(r"\[(?:success\] spec|refreeze) v(\d+)")
RE_RUN_ROW = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\t(?:start run=\S+ spec=\S+[ -~]{0,200}"
                        r"|exit rc=\d+ [ -~]{0,200}elapsed=\d+s[ -~]{0,600})$")


def sh(root: Path, *a: str) -> str:
    if a and a[0] == "git":
        return authorship.run_git(root, *a[1:], text=True).stdout.strip()
    return subprocess.run(
        a, cwd=root, capture_output=True, text=True
    ).stdout.strip()


def resolve_milestone(
    root: Path, milestone: str, feature_override: str
) -> tuple[str, str, str]:
    """Return (short-ref, commit-date-iso, feature-version)."""
    short = sh(root, "git", "rev-parse", "--short", milestone)
    date = sh(root, "git", "log", "-1", "--format=%ad", "--date=short", milestone)
    subject = sh(root, "git", "log", "-1", "--format=%s", milestone)
    m = RE_FEATURE.search(subject)
    feature = feature_override or (m.group(1) if m else "")
    return short, date or "", feature


def run_rows(text: str) -> list[str]:
    """The lines of a counters file that record a run's start or its end."""
    return [line for line in text.splitlines() if RE_RUN_ROW.match(line)]


def counter_runs(path: Path, spec: int | None, after: int | None = None) -> list[dict[str, str]]:
    """Every recorded run (D-288), oldest first: of one spec, or of all specs
    above `after` up to `spec`, or of all. A started run without an end row was
    killed outright, or is still going; its `rc` is empty."""
    if not path.is_file():
        return []
    runs: list[dict[str, str]] = []
    started: dict[str, dict[str, str]] = {}
    for line in run_rows(path.read_text()):
        when, body = line.split("\t", 1)
        fields, _, reason = body.partition(" reason=")
        row = dict(part.split("=", 1) for part in fields.split() if "=" in part)
        version = row.get("spec", "")
        if spec is not None and not (version.isdigit() and (
                int(version) == spec if after is None else after < int(version) <= spec)):
            continue
        run = started.pop(row.get("run", ""), None)
        if run is None:
            run = {"when": when}
            runs.append(run)
        if body.startswith("start "):
            started[row.get("run", "")] = run
            run.update({"rc": "", "elapsed": "0", "spec": version, "class": "unknown",
                        "reason": "no end recorded: killed, or still running"})
        else:
            run.update({"rc": row["rc"], "elapsed": row.get("elapsed", "0").rstrip("s"), "spec": version,
                        "class": row.get("class", "none" if row["rc"] == "0" else "unknown"),
                        "reason": reason.strip() or ("" if row["rc"] == "0" else "not recorded")})
    return runs


def merge_runs(path: Path, incoming: Path) -> int:
    """Add another copy's run rows to this app's record, once each."""
    old = path.read_text().splitlines() if path.is_file() else []
    new = [row for row in run_rows(incoming.read_text()) if row not in set(old)]
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(sorted(old + new, key=lambda row: row.split("\t")[0])) + "\n")
    return len(new)


CALL_TEXT = (
    "ts", "role", "stage", "structured_output_mode", "requested_model", "model",
    "call_id", "outcome", "finish_reason", "requested_reasoning_effort",
)
CALL_NUMBERS = (
    "latency_ms", "prompt_ms", "ttft_ms", "prompt_tokens", "completion_tokens",
    "total_tokens", "reasoning_tokens", "requested_thinking_budget",
)
CALL_BOOLS = ("requested_enable_thinking", "reasoning_verified")


def call_rows(text: str) -> list[str]:
    """The model calls in one llm-telemetry.jsonl (D-282), known fields only."""
    rows = []
    for line in text.splitlines():
        try:
            call = json.loads(line)
            datetime.fromisoformat(call["ts"].replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        kept = {k: call[k] for k in CALL_TEXT if isinstance(call.get(k), str) and len(call[k]) <= 200}
        kept |= {k: call[k] for k in CALL_NUMBERS if type(call.get(k)) in (int, float) and call[k] >= 0}
        kept |= {k: call[k] for k in CALL_BOOLS if type(call.get(k)) is bool}
        if "role" in kept and "outcome" in kept:
            rows.append(json.dumps(kept, sort_keys=True))
    return rows


def merge_calls(path: Path, incoming: Path) -> int:
    """Add another copy's model calls to this app's record, once each."""
    old = call_rows(path.read_text()) if path.is_file() else []
    new = [row for row in dict.fromkeys(call_rows(incoming.read_text())) if row not in set(old)]
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(sorted(old + new, key=lambda row: json.loads(row)["ts"])) + "\n")
    return len(new)


def runs_block(runs: list[dict[str, str]]) -> str:
    """Every run and why it stopped, one line each."""
    lines = []
    for run in runs:
        end = "finished" if run["rc"] == "0" else f"STOPPED [{run['class']}] {run['reason']}"
        lines.append(f"v{run['spec'] or '?'}  {run['when']}  {int(run['elapsed'])}s  {end}")
    stopped = sum(run["rc"] != "0" for run in runs)
    return "\n".join([*lines, f"{len(runs)} run(s), {stopped} stopped"]) + "\n"


def previous_spec(root: Path, milestone: str) -> int | None:
    """The spec version of the last success before `milestone`: a milestone
    owns the runs of every freeze after it, not only of its last freeze."""
    earlier = earlier_successes(root, milestone)
    return earlier[0][1] if earlier else None


def newest_timings_copy(meas_dir: Path) -> Path | None:
    """The most recent .measurement/timings-<TS>.tsv, by timestamp sort."""
    if not meas_dir.is_dir():
        return None
    copies = sorted(meas_dir.glob("timings-*.tsv"))
    return copies[-1] if copies else None


def timings_for_spec(meas_dir: Path, spec: int | None) -> Path | None:
    """The timings copy for THIS milestone's spec, matched on the `(spec vN)`
    marker the run writes into its pre-flight line. A spec with no tagged copy
    ran no timed phases of its own (e.g. a zero-work consolidation) — return
    None rather than inherit the newest file's phases, which would report
    another milestone's timings (a zero-work v105 showing v101's 152s). The
    trailing ")" in the marker prevents v8 matching v80. With no spec (ad-hoc
    --evidence), fall back to the newest copy (unchanged behavior)."""
    if spec is None:
        return newest_timings_copy(meas_dir)
    if not meas_dir.is_dir():
        return None
    marker = f"(spec v{spec})"
    tagged = sorted(
        c for c in meas_dir.glob("timings-*.tsv")
        if marker in c.read_text(errors="ignore")
    )
    return tagged[-1] if tagged else None


def read_timings(path: Path) -> list[tuple[int, str]]:
    """Return [(elapsed_seconds, label)] for THIS run only (last run start)."""
    if not path.is_file():
        return []
    rows: list[tuple[int, str]] = []
    for line in path.read_text().splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        hms, elapsed, label = parts
        if label.startswith("run start"):
            rows = []
        try:
            rows.append((int(elapsed.rstrip("s")), label))
        except ValueError:
            pass
    return rows


def selftest_stats(path: Path | None) -> tuple[int, int]:
    """(selftest_count, selftest_s) from the newest timings copy."""
    if path is None:
        return 0, 0
    count = 0
    seconds = 0
    prev = 0
    for elapsed, label in read_timings(path):
        dt = max(0, elapsed - prev)
        prev = elapsed
        if "tests" in label or "pytest" in label:
            count += 1
            seconds += dt
    return count, seconds


def em_outcomes(archive: Path, spec: int | None, after: int | None = None) -> tuple[int, int]:
    """(em_calls, em_waste) — EM calls whose meta tags this spec version, or any
    version above `after` up to it."""
    if not archive.is_dir():
        return 0, 0
    calls = waste = 0
    for d in sorted(archive.iterdir()):
        if not d.is_dir():
            continue
        meta = d / "meta.txt"
        if not meta.is_file():
            continue
        entry_spec = None
        outcome = "ok"
        for line in meta.read_text().splitlines():
            if line.startswith("spec_version="):
                entry_spec = line.split("=", 1)[1].strip()
            elif line.startswith("plan_gate="):
                outcome = line.split("=", 1)[1]
            elif line.startswith("verdict="):
                outcome = line.split("=", 1)[1]
            elif line.startswith("outcome=") and outcome == "ok":
                outcome = line.split("=", 1)[1]
        if spec is not None and not (entry_spec == str(spec) or (
                after is not None and (entry_spec or "").isdigit() and after < int(entry_spec or 0) < spec)):
            continue
        calls += 1
        if outcome not in ("ok", "accepted", "valid"):
            waste += 1
    return calls, waste


def flake_count(path: Path, feature: str) -> int:
    """Events with spec_version == feature across all nodes (D-111 ledger)."""
    if not feature or not path.is_file():
        return 0
    try:
        ledger = json.loads(path.read_text())
        nodes = ledger.get("nodes")
        if not isinstance(nodes, dict):
            return 0
        target = int(feature)
    except (ValueError, OSError, json.JSONDecodeError):
        return 0
    count = 0
    for events in nodes.values():
        if not isinstance(events, list):
            continue
        count += sum(
            1 for e in events
            if isinstance(e, dict) and e.get("spec_version") == target
        )
    return count


def build_paths(root: Path, rev: str = "") -> list[str]:
    """The build lane from .gate-paths (`build=`), default src/."""
    for line in (role_exceptions.content(root, Path(".gate-paths"), rev) or "").splitlines():
        if line.startswith("build="):
            paths = line.split("=", 1)[1].split()
            if paths:
                return paths
    return ["src/"]


def first_match(root: Path, revs: list[str], pattern: str, last: bool) -> str:
    """SHA of the newest (last=True) or oldest commit in revs whose
    subject matches the extended regex pattern, or ""."""
    shas = sh(root, "git", "log", "--format=%H", "-E", f"--grep={pattern}",
              *revs).split()
    if not shas:
        return ""
    return shas[0] if last else shas[-1]


def hand_commit_details(root: Path, *revs: str, lanes: list[str] | None = None) -> list[dict[str, str]]:
    """Non-merge commits in revs that change the build lane and were not
    made by a pipeline role (D-211). Returns sha, subject, and role."""
    out = sh(root, "git", "log", "--no-merges",
             "--format=%h%x1f%s%x1f%(trailers:key=Swbp-Role,valueonly,separator=%x2c)",
             *revs, "--", *(lanes or build_paths(root)))
    commits: list[dict[str, str]] = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 2:
            continue
        sha = parts[0].strip()
        subject = parts[1].strip()
        role = parts[2].strip().lower() if len(parts) > 2 else ""
        if role not in PIPELINE_ROLES:
            commits.append({
                "sha": sha,
                "subject": subject,
                "role": role or "untagged",
            })
    return commits


def hand_commits(root: Path, *revs: str) -> int:
    """Non-merge commits in revs that change the build lane and were not
    made by a pipeline role (D-211). Role comes from the D-174 trailer; a
    commit without one was made by hand."""
    return len(hand_commit_details(root, *revs))


def own_revs(root: Path, milestone: str) -> list[str]:
    """What `git log` takes to list the commits of this milestone alone: not
    those of any earlier success, on whichever branch it was built. The newest
    earlier success alone let a merged branch count twice (D-320)."""
    return [milestone, *(f"^{sha}" for sha, _ in earlier_successes(root, milestone))]


def earlier_successes(root: Path, milestone: str, spec: int | None = None) -> list[tuple[str, int]]:
    """(sha, spec) of the successes before this one, newest first. A spec that
    was accepted twice is one milestone: its first success ends nothing, or the
    second would hold no freeze and no code (D-329, Everything v62)."""
    if not sh(root, "git", "rev-parse", "--verify", "--quiet", f"{milestone}^"):
        return []
    subject = re.match(r"\[success\] spec v(\d+)", sh(root, "git", "log", "-1", "--format=%s", milestone))
    mine = spec if spec is not None else int(subject[1]) if subject else None
    out = sh(root, "git", "log", "--format=%H %s", "-E", r"--grep=^\[success\] spec v[0-9]", f"{milestone}^")
    found = [re.match(r"(\w+) \[success\] spec v(\d+)", line) for line in out.splitlines()]
    return [(row[1], int(row[2])) for row in found if row and int(row[2]) != mine]


def build_revs(root: Path, milestone: str, start: str) -> list[str]:
    """own_revs from the first freeze on; the whole range when there was none."""
    return [*own_revs(root, milestone), f"^{start}"] if start else [milestone]


def with_freeze(root: Path, own: list[str], start: str) -> list[str]:
    """`own` from the first freeze on, that freeze included: code committed
    inside it is code of the milestone too (D-333)."""
    return [*own, *(f"^{sha}" for sha in sh(root, "git", "log", "-1", "--format=%P", start).split())]


def milestone_window(root: Path, milestone: str) -> tuple[str, str]:
    """Return (prev_success_sha, first_refreeze_sha) for `milestone`."""
    if not sh(root, "git", "rev-parse", "--verify", "--quiet", milestone):
        return "", ""
    earlier = earlier_successes(root, milestone)
    prev = earlier[0][0] if earlier else ""
    start = first_match(root, own_revs(root, milestone), r"^\[refreeze v", last=False)
    return prev, start


def intervention_counts(root: Path, milestone: str) -> tuple[str, str]:
    """(human_edits, post_success_fixes) for the milestone ending at
    `milestone` (D-211)."""
    if not sh(root, "git", "rev-parse", "--verify", "--quiet", milestone):
        return "0", ""
    prev, start = milestone_window(root, milestone)
    if not start:
        return "0", ("0" if prev else "")
    edits = hand_commits(root, *with_freeze(root, own_revs(root, milestone), start))
    fixes = str(hand_commits(root, f"{start}^", *own_revs(root, milestone)[1:])) if prev else ""
    return str(edits), fixes


def roles_used(root: Path, revs: list[str]) -> dict[str, list[str]]:
    """The models each role's commits name. "human" is what the broker writes
    when nobody told it which model held the seat, so it proves no person."""
    found: dict[str, set[str]] = {}
    out = sh(root, "git", "log", "--no-merges", "--format=%(trailers:key=Swbp-Role,valueonly,separator=%x2c)"
             "%x1f%(trailers:key=Swbp-Model,valueonly,separator=%x2c)", *revs)
    for line in out.splitlines():
        role, _, model = line.partition("\x1f")
        if role.strip() and role.strip() != "pipeline":
            found.setdefault(role.strip(), set()).add("" if model.strip() == "human" else model.strip())
    return {role: sorted(models - {""}) + (["model not recorded"] if "" in models else [])
            for role, models in sorted(found.items())}


def acceptance_checks(root: Path, milestone: str, spec: int | None, ledger: Path | None = None) -> dict[str, object]:
    """What accepted each file, from the ledger the milestone committed (D-321),
    or from the one it is about to commit."""
    text = ledger.read_text() if ledger else sh(root, "git", "show", f"{milestone}:{role_exceptions.LEDGER}")
    try:
        tasks = json.loads(text)["specs"][str(spec)]["tasks"].values()
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"tasks": None, "tests_run": None, "ran": [], "reused": [], "smoke_only": [], "not_recorded": []}
    rows = [(task["file"], task.get("accepted_by") or {}) for task in tasks]
    kinds = {how: sorted(file for file, by in rows if by.get("how") == how) for how in ("ran", "reused")}
    return {"tasks": len(rows), "tests_run": sum(by["tests"] for _, by in rows if by.get("how") == "ran"), **kinds,
            "smoke_only": sorted(file for file, by in rows if by.get("how") and not by["tests"]),
            "not_recorded": sorted({file for file, _ in rows} - {*kinds["ran"], *kinds["reused"]})}


def model_usage(meas_dir: Path, since: str) -> list[dict[str, object]]:
    """Calls, tokens and minutes per role and model since the first freeze."""
    path = meas_dir / "llm-telemetry.jsonl"
    if not path.is_file() or not since:
        return []
    start, found = datetime.fromisoformat(since), {}
    for call in map(json.loads, call_rows(path.read_text())):
        if datetime.fromisoformat(call["ts"].replace("Z", "+00:00")) >= start:
            key = (call["role"], call.get("model") or call.get("requested_model") or "not recorded")
            row = found.setdefault(key, {"role": key[0], "model": key[1], "calls": 0, "tokens": 0,
                                         "calls_without_tokens": 0, "minutes": 0.0})
            row["calls"] += 1
            row["tokens"] += call.get("total_tokens", 0)
            row["calls_without_tokens"] += "total_tokens" not in call
            row["minutes"] += call.get("latency_ms", 0) / 60000
    return [{**row, "minutes": round(row["minutes"], 1)} for _, row in sorted(found.items())]


def stage_usage(meas_dir: Path, since: str) -> list[dict[str, object]]:
    """Calls, tokens, reasoning tokens, and minutes per execution stage since the first freeze."""
    path = meas_dir / "llm-telemetry.jsonl"
    if not path.is_file() or not since:
        return []
    start, found = datetime.fromisoformat(since), {}
    for call in map(json.loads, call_rows(path.read_text())):
        if datetime.fromisoformat(call["ts"].replace("Z", "+00:00")) >= start:
            stage = call.get("stage") or call["role"]
            model = call.get("model") or call.get("requested_model") or "not recorded"
            key = (stage, model)
            row = found.setdefault(
                key,
                {
                    "stage": stage,
                    "role": call["role"],
                    "model": model,
                    "calls": 0,
                    "tokens": 0,
                    "completion_tokens": 0,
                    "reasoning_tokens": 0,
                    "reasoning_verified_calls": 0,
                    "minutes": 0.0,
                },
            )
            row["calls"] += 1
            row["tokens"] += call.get("total_tokens", 0)
            row["completion_tokens"] += call.get("completion_tokens", 0)
            if isinstance(call.get("reasoning_tokens"), int):
                row["reasoning_tokens"] += call["reasoning_tokens"]
            if call.get("reasoning_verified") is True:
                row["reasoning_verified_calls"] += 1
            row["minutes"] += call.get("latency_ms", 0) / 60000
    return [{**row, "minutes": round(row["minutes"], 1)} for _, row in sorted(found.items())]


def hierarchy_recovery_stats(root: Path, spec: int | None = None) -> dict[str, object]:
    """Summarize hierarchical EM recovery interventions, corrective briefs, and outcomes."""
    stats: dict[str, int] = {
        "interventions": 0,
        "briefs_issued": 0,
        "briefs_applied": 0,
        "briefs_no_changes": 0,
        "briefs_failed": 0,
        "recoveries_succeeded": 0,
        "recoveries_failed": 0,
        "tpm_escalations": 0,
    }
    state_root = root / ".pipeline-state"
    if not state_root.is_dir():
        # P1: prefer durable hierarchy-recovery snapshot written before teardown.
        if spec is not None:
            snap_path = root / ".measurement" / f"hierarchy-recovery-v{spec}.json"
            if snap_path.is_file() and not snap_path.is_symlink():
                try:
                    snap = json.loads(snap_path.read_text())
                except (OSError, ValueError):
                    snap = None
                if isinstance(snap, dict):
                    for k in stats:
                        stats[k] = int(snap.get(k) or 0)
                    return stats
        # Fallback after teardown when no snapshot exists.
        rf = role_failure_log.summarize_role_failures(root, spec=spec)
        em = rf.get("em_recovery") or {}
        tpm = rf.get("tpm_interventions") or {}
        stats["interventions"] = int(em.get("attempts") or 0)
        stats["recoveries_succeeded"] = int(em.get("recovered") or 0)
        stats["recoveries_failed"] = int(em.get("failed") or 0)
        stats["tpm_escalations"] = int(tpm.get("total") or 0) or int(em.get("failed") or 0)
        return stats
    pattern = f"hierarchy-{spec}" if spec is not None else "hierarchy-*"
    for hdir in sorted(state_root.glob(pattern)):
        if not hdir.is_dir():
            continue
        for f in sorted(hdir.iterdir()):
            if not f.is_file() or f.suffix in (".tmp", ".next"):
                continue
            try:
                data = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            stats["interventions"] += int(data.get("em_interventions") or 0)
            for rec in data.get("recovery_history") or []:
                if not isinstance(rec, dict):
                    continue
                stats["briefs_issued"] += int(rec.get("briefs_issued") or 0)
                outcome = rec.get("outcome") or ""
                if outcome == "succeeded":
                    stats["recoveries_succeeded"] += 1
                elif outcome and outcome != "in_progress":
                    stats["recoveries_failed"] += 1
                    stats["tpm_escalations"] += 1
            for res in data.get("corrective_results") or []:
                if not isinstance(res, dict):
                    continue
                st = res.get("status")
                if st == "applied":
                    stats["briefs_applied"] += 1
                elif st == "no_changes":
                    stats["briefs_no_changes"] += 1
                elif st == "failed":
                    stats["briefs_failed"] += 1
    return stats


def exceptions_of(root: Path, first: int, spec: int | None, rev: str = "") -> list[dict]:
    """What was approved for the milestone, written after the success before it,
    and the breaches found since that name any of its freezes: a new number
    does not settle an old breach (D-333)."""
    return [row for row in role_exceptions.records(root, rev) if spec is not None and not role_exceptions.is_standalone(row) and (
        first < row["spec"] <= spec if row["found_late"] else first <= row["after"] < spec)]


def legacy_regressions(meas_dir: Path, feature: str) -> str:
    """Count from the D-212 record for this spec version, "" if none or if
    the run produced no usable result (D-219: unknown is not zero)."""
    if not feature:
        return ""
    rec = meas_dir / f"legacy-v{feature}.json"
    try:
        data = json.loads(rec.read_text())
        if data.get("run_problem"):
            return ""
        return str(len(data["regressions"]))
    except (OSError, ValueError, KeyError, TypeError):
        return ""


RE_CODER_ARCHIVE = re.compile(r"^(\d+)\.([^.]+)\.(\d+)\.(\d+)\.(?:raw|meta|log|prompt)$")
RE_TASK_COMMIT = re.compile(r"^\[task ([^\]]+)\] attempt (\d+)")
RE_SUCCESS_SUBJECT = re.compile(r"^\[success\] spec v(\d+)")
RE_RC = re.compile(r"rc=(\d+)")
RE_SPEC = re.compile(r"spec=(\d+)")
RE_PHASE = re.compile(r"phase=([^\s]+)")
RE_TASK_FIELD = re.compile(r"task=([^\s]+)")
RE_FULL_SHA = re.compile(r"^[0-9a-f]{40,64}$")


def _accepted_tasks_for_spec(
    root: Path, milestone: str, start: str, spec: int | None
) -> tuple[set[str], bool]:
    """Return (accepted_task_ids, milestone_succeeded) from durable acceptance evidence."""
    accepted: set[str] = set()
    ledger_path = root / ".pipeline-completions.json"
    if spec is not None and ledger_path.is_file():
        try:
            ledger = json.loads(ledger_path.read_text())
            if isinstance(ledger, dict) and ledger.get("schema_version") == 1:
                specs = ledger.get("specs")
                if isinstance(specs, dict):
                    run = specs.get(str(spec))
                    if isinstance(run, dict) and isinstance(run.get("tasks"), dict):
                        accepted.update(str(k) for k in run["tasks"].keys())
        except (OSError, ValueError, TypeError):
            pass

    milestone_succeeded = False
    if sh(root, "git", "rev-parse", "--verify", "--quiet", milestone):
        subject = sh(root, "git", "log", "-1", "--format=%s", milestone)
        if RE_SUCCESS_SUBJECT.match(subject):
            milestone_succeeded = True
            subjects = sh(root, "git", "log", "--no-merges", "--format=%s", *build_revs(root, milestone, start))
            for subj in subjects.splitlines():
                m = RE_TASK_COMMIT.match(subj.strip())
                if m:
                    accepted.add(m.group(1))

    return accepted, milestone_succeeded


def first_attempt_stats(
    root: Path,
    milestone: str,
    start: str,
    spec: int | None,
    accepted_tasks: set[str],
) -> dict[str, object]:
    """Tasks accepted on the first attempt, requiring positive acceptance evidence.
    Not a measure of the coder: see coding_stats (D-289)."""
    attempts_by_task: dict[str, set[tuple[int, int]]] = {}
    failed_or_repaired_tasks: set[str] = set()
    archive = root / ".coder-archive"
    if archive.is_dir() and spec is not None:
        spec_str = str(spec)
        for entry in sorted(archive.iterdir()):
            m = RE_CODER_ARCHIVE.match(entry.name)
            if m and m.group(1) == spec_str:
                task_id = m.group(2)
                rev = int(m.group(3))
                attempt = int(m.group(4))
                attempts_by_task.setdefault(task_id, set()).add((rev, attempt))
                if entry.name.endswith(".meta"):
                    try:
                        meta_txt = entry.read_text(errors="replace")
                    except OSError:
                        meta_txt = ""
                    if any(
                        tok in meta_txt
                        for tok in ("stage=coder_repair", "stage=coder_corrective")
                    ) or ("outcome=" in meta_txt and "outcome=ok" not in meta_txt):
                        failed_or_repaired_tasks.add(task_id)

    for rf_ev in role_failure_log.load_events(root, spec=spec):
        tid = str(rf_ev.get("task_id") or "")
        if not tid:
            continue
        lvl = str(rf_ev.get("assistance_level") or "L0")
        st = str(rf_ev.get("resolution_status") or "")
        if lvl != "L0" or st in ("open", "in_progress", "verified_fail", "escalated_to_tpm"):
            failed_or_repaired_tasks.add(tid)

    hierarchical_multi_group_tasks: set[str] = set()
    hier_coding_attempts: dict[str, set[int]] = {}
    loop_path = root / ".measurement" / "loop-events.jsonl"
    if loop_path.is_file() and not loop_path.is_symlink():
        try:
            for line in loop_path.read_text(errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                ev = json.loads(line)
                if not isinstance(ev, dict):
                    continue
                ctx = ev.get("context") or {}
                if spec is not None and ctx.get("spec_version") != spec:
                    continue
                tid = str(ctx.get("task_id") or "")
                if not tid:
                    continue
                obs = ev.get("observed") or {}
                actor = ev.get("actor") or {}
                stage = str(actor.get("stage") or "")
                if (obs.get("task_progress") or {}).get("more_groups_remaining"):
                    hierarchical_multi_group_tasks.add(tid)
                if ctx.get("hier_stage") == "coding":
                    att = ctx.get("attempt")
                    if isinstance(att, int) and att > 0:
                        hier_coding_attempts.setdefault(tid, set()).add(att)
                if (
                    obs.get("execution_status") in ("failed", "refused", "interrupted")
                    or (obs.get("verification") or {}).get("status") == "verified_fail"
                    or stage in ("coder_repair", "coder_corrective", "em_diagnosis")
                ):
                    failed_or_repaired_tasks.add(tid)
        except (OSError, ValueError):
            pass
    for tid, atts in hier_coding_attempts.items():
        if len(atts) > 1:
            hierarchical_multi_group_tasks.add(tid)

    if spec is not None:
        snap_path = root / ".measurement" / f"hierarchy-recovery-v{spec}.json"
        if snap_path.is_file() and not snap_path.is_symlink():
            try:
                snap = json.loads(snap_path.read_text(errors="replace"))
                if isinstance(snap, dict) and isinstance(snap.get("tasks"), dict):
                    for tid, td in snap["tasks"].items():
                        if isinstance(td, dict) and int(td.get("groups_total") or 0) > 1:
                            hierarchical_multi_group_tasks.add(str(tid))
            except (OSError, ValueError, TypeError):
                pass
        hdir = root / ".pipeline-state" / f"hierarchy-{spec}"
        if hdir.is_dir():
            for entry in sorted(hdir.iterdir()):
                if not entry.is_file() or entry.suffix in (".tmp", ".next", ".prev"):
                    continue
                try:
                    hdata = json.loads(entry.read_text(errors="replace"))
                    if isinstance(hdata, dict) and len(hdata.get("groups") or []) > 1:
                        hierarchical_multi_group_tasks.add(entry.name)
                except (OSError, ValueError, TypeError):
                    pass

    committed_attempts_by_task: dict[str, set[int]] = {}
    if sh(root, "git", "rev-parse", "--verify", "--quiet", milestone):
        subjects = sh(root, "git", "log", "--no-merges", "--format=%s", *build_revs(root, milestone, start))
        for subj in subjects.splitlines():
            m = RE_TASK_COMMIT.match(subj.strip())
            if m:
                task_id = m.group(1)
                attempt = int(m.group(2))
                attempts_by_task.setdefault(task_id, set()).add((0, attempt))
                committed_attempts_by_task.setdefault(task_id, set()).add(attempt)

    def _is_first_attempt_pass(tid: str, pairs: set[tuple[int, int]]) -> bool:
        if tid not in accepted_tasks or tid in failed_or_repaired_tasks:
            return False
        if pairs == {(0, 1)}:
            return True
        if tid not in hierarchical_multi_group_tasks:
            return False
        if not pairs or any(rev != 0 for rev, _ in pairs):
            return False
        nums = sorted(att for _, att in pairs)
        if nums != list(range(1, len(nums) + 1)):
            return False
        committed = committed_attempts_by_task.get(tid, set())
        return bool(committed) and committed.issubset(set(nums))

    tasks_total = len(attempts_by_task)
    accepted_count = sum(1 for tid in attempts_by_task if tid in accepted_tasks)
    unaccepted_count = tasks_total - accepted_count
    first_passed = sum(
        1 for tid, pairs in attempts_by_task.items()
        if _is_first_attempt_pass(tid, pairs)
    )
    rate = round(first_passed / tasks_total, 4) if tasks_total else None
    return {
        "tasks_total": tasks_total,
        "accepted_tasks": accepted_count,
        "unaccepted_tasks": unaccepted_count,
        "first_attempt_passed": first_passed,
        "rate": rate,
    }


def coding_stats(root: Path, milestone: str, accepted: set[str] | None = None) -> dict[str, object]:
    """Where the code of each file of this milestone came from (D-289, D-320)."""
    prev, start = milestone_window(root, milestone)
    if not (prev or start):
        return authorship.summary([], accepted)
    revs = own_revs(root, milestone) if prev else build_revs(root, milestone, start)
    files = authorship.files_written(root, *revs)
    direct = hand_commit_details(root, *with_freeze(root, own_revs(root, milestone), start)) if start else []
    return authorship.summary(files + authorship.direct_files(root, direct, build_paths(root)), accepted)


def em_intervention_stats(
    archive: Path,
    spec: int | None,
    accepted_tasks: set[str],
    milestone_succeeded: bool,
    tpm_corrective_count: int,
) -> dict[str, object]:
    """Distinguish EM response validity from whether the intervention resolved the issue."""
    plan_calls = {
        "total": 0,
        "response_valid": 0,
        "response_invalid": 0,
        "resolved": 0,
        "unresolved": 0,
        "unknown": 0,
    }
    diagnosis_calls = {
        "total": 0,
        "response_valid": 0,
        "response_invalid": 0,
        "resolved": 0,
        "unresolved": 0,
        "escalated": 0,
        "unknown": 0,
    }
    stats: dict[str, object] = {
        "total": 0,
        "response_valid": 0,
        "response_invalid": 0,
        "resolved": 0,
        "unresolved": 0,
        "escalated": 0,
        "unknown": 0,
        "plan_calls": plan_calls,
        "diagnosis_calls": diagnosis_calls,
        "verdicts": {},
        "drift_diagnoses": 0,
    }
    if not archive.is_dir():
        return stats

    entries: list[tuple[bool, dict[str, str]]] = []
    for d in sorted(archive.iterdir()):
        if not d.is_dir():
            continue
        meta = d / "meta.txt"
        if not meta.is_file():
            continue
        fields: dict[str, str] = {}
        for line in meta.read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                fields[k.strip()] = v.strip()
        if spec is not None and fields.get("spec_version") != str(spec):
            continue
        is_diag = ("diagnosis" in fields.get("out", "")) or bool(fields.get("verdict"))
        entries.append((is_diag, fields))

    verdicts: dict[str, int] = {}
    for idx, (is_diag, fields) in enumerate(entries):
        outcome = fields.get("outcome", "ok")
        plan_gate = fields.get("plan_gate", "")
        validation = fields.get("validation", "")
        verdict = fields.get("verdict", "")
        task_id = fields.get("task_id", "")

        stats["total"] = int(stats["total"]) + 1  # type: ignore[arg-type]
        if verdict:
            verdicts[verdict] = verdicts.get(verdict, 0) + 1
        if task_id == "DRIFT":
            stats["drift_diagnoses"] = int(stats["drift_diagnoses"]) + 1  # type: ignore[arg-type]

        if not is_diag:
            plan_calls["total"] += 1
            valid = (
                outcome == "ok"
                and plan_gate != "rejected"
                and validation != "schema_invalid"
            )
            if valid:
                stats["response_valid"] = int(stats["response_valid"]) + 1  # type: ignore[arg-type]
                plan_calls["response_valid"] += 1
                if plan_gate == "ok":
                    stats["resolved"] = int(stats["resolved"]) + 1  # type: ignore[arg-type]
                    plan_calls["resolved"] += 1
                elif plan_gate == "":
                    stats["unknown"] = int(stats["unknown"]) + 1  # type: ignore[arg-type]
                    plan_calls["unknown"] += 1
                else:
                    stats["unresolved"] = int(stats["unresolved"]) + 1  # type: ignore[arg-type]
                    plan_calls["unresolved"] += 1
            else:
                stats["response_invalid"] = int(stats["response_invalid"]) + 1  # type: ignore[arg-type]
                plan_calls["response_invalid"] += 1
                stats["unresolved"] = int(stats["unresolved"]) + 1  # type: ignore[arg-type]
                plan_calls["unresolved"] += 1
            continue

        diagnosis_calls["total"] += 1
        valid = outcome == "ok" and validation != "schema_invalid" and bool(verdict)
        if not valid:
            stats["response_invalid"] = int(stats["response_invalid"]) + 1  # type: ignore[arg-type]
            diagnosis_calls["response_invalid"] += 1
            stats["unresolved"] = int(stats["unresolved"]) + 1  # type: ignore[arg-type]
            diagnosis_calls["unresolved"] += 1
            continue

        stats["response_valid"] = int(stats["response_valid"]) + 1  # type: ignore[arg-type]
        diagnosis_calls["response_valid"] += 1
        later = entries[idx + 1:]
        if verdict in ("contract_or_test_wrong", "transient_or_environmental", "insufficient_evidence"):
            stats["escalated"] = int(stats["escalated"]) + 1  # type: ignore[arg-type]
            diagnosis_calls["escalated"] += 1
        elif verdict in ("brief_wrong", "coder_error"):
            repeated = any(
                l_diag and l_fields.get("task_id", "") == task_id
                for l_diag, l_fields in later
            )
            if repeated or tpm_corrective_count > 0:
                status_key = "unresolved"
            elif task_id and task_id != "DRIFT":
                if task_id in accepted_tasks:
                    status_key = "resolved"
                elif not milestone_succeeded:
                    status_key = "unresolved"
                else:
                    status_key = "unknown"
            else:
                status_key = "resolved" if milestone_succeeded else "unresolved"
            stats[status_key] = int(stats[status_key]) + 1  # type: ignore[arg-type]
            diagnosis_calls[status_key] += 1
        elif verdict == "decomposition_wrong":
            later_plan_ok = any(
                not l_diag and l_fields.get("plan_gate") == "ok"
                for l_diag, l_fields in later
            )
            repeated = any(
                l_diag and l_fields.get("verdict") == "decomposition_wrong"
                for l_diag, l_fields in later
            )
            if later_plan_ok and not repeated and milestone_succeeded and tpm_corrective_count == 0:
                status_key = "resolved"
            elif repeated or tpm_corrective_count > 0 or not milestone_succeeded:
                status_key = "unresolved"
            else:
                status_key = "unknown"
            stats[status_key] = int(stats[status_key]) + 1  # type: ignore[arg-type]
            diagnosis_calls[status_key] += 1
        else:
            stats["unknown"] = int(stats["unknown"]) + 1  # type: ignore[arg-type]
            diagnosis_calls["unknown"] += 1

    stats["verdicts"] = verdicts
    return stats


REFREEZE_KINDS = (
    "planned_progression",
    "correction",
    "scope_change",
    "clarification",
    "unknown",
)

_REFREEZE_TRAILER_MAP: dict[str, str] = {
    "planned_progression": "planned_progression",
    "planned": "planned_progression",
    "initial": "planned_progression",
    "correction": "correction",
    "corrective": "correction",
    "fix": "correction",
    "scope_change": "scope_change",
    "scope": "scope_change",
    "clarification": "clarification",
    "clarify": "clarification",
}

_REFREEZE_HEURISTICS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(fix(?:ed|es)?|repair|correct(?:ion|ive)?|bug|regression|broken|typo|hotfix)\b", re.I), "correction"),
    (re.compile(r"\b(clarif(?:y|ication)|wording|comment|docs?|documentation|rename)\b", re.I), "clarification"),
    (re.compile(r"\b(scope|feature|new\s+requirement|follow[- ]?up|add\s+)\b", re.I), "scope_change"),
    (re.compile(r"\b(planned|progression|next\s+slice|milestone)\b", re.I), "planned_progression"),
]


def classify_refreeze(
    subject: str, body: str = "", trailer_kind: str = "", index: int = 0
) -> tuple[str, str]:
    """Classify a refreeze commit into a standardized kind and source (#26)."""
    raw_trailer = trailer_kind.strip().lower().replace("-", "_").replace(" ", "_")
    if raw_trailer in _REFREEZE_TRAILER_MAP:
        return _REFREEZE_TRAILER_MAP[raw_trailer], "trailer"
    if index == 0:
        return "planned_progression", "initial"
    text = f"{subject}\n{body}".strip()
    # Strip the boilerplate [refreeze vN] prefix before heuristic matching.
    cleaned = re.sub(r"^\[refreeze v\d+\]\s*", "", text, flags=re.I).strip()
    if cleaned:
        for pattern, kind in _REFREEZE_HEURISTICS:
            if pattern.search(cleaned):
                return kind, "heuristic"
    return "unknown", "unknown"


def tpm_corrective_stats(root: Path, milestone: str, prev: str) -> dict[str, object]:
    """Classify refreezes in the milestone instead of counting all as corrective (#26)."""
    empty_counts = {k: 0 for k in REFREEZE_KINDS}
    if not sh(root, "git", "rev-parse", "--verify", "--quiet", milestone):
        return {
            "count": 0,
            "correction_count": 0,
            "unknown_count": 0,
            "refreezes_in_milestone": 0,
            "by_kind": empty_counts,
            "classified_commits": [],
            "corrective_commits": [],
        }
    out = sh(
        root, "git", "log", "--reverse", "--no-merges",
        "--format=%h%x1f%s%x1f%(trailers:key=Swbp-Refreeze-Kind,valueonly,separator=%x2c)%x1f%b%x1e",
        "-E", r"--grep=^\[refreeze v",
        *(own_revs(root, milestone) if prev else [milestone]),
    )
    classified: list[dict[str, str]] = []
    by_kind = {k: 0 for k in REFREEZE_KINDS}
    # Legacy corrective_commits keeps confirmed corrections plus unknown subsequent
    # refreezes for backward compatibility, while productive kinds are excluded.
    corrective: list[dict[str, str]] = []
    idx = 0
    for record in out.split("\x1e"):
        record = record.strip()
        if not record or "\x1f" not in record:
            continue
        parts = record.split("\x1f", 3)
        sha = parts[0].strip()
        subj = parts[1].strip() if len(parts) > 1 else ""
        trailer = parts[2].strip() if len(parts) > 2 else ""
        body = parts[3].strip() if len(parts) > 3 else ""
        kind, source = classify_refreeze(subj, body, trailer, index=idx)
        by_kind[kind] += 1
        entry = {"sha": sha, "subject": subj, "kind": kind, "source": source}
        classified.append(entry)
        if kind in ("correction", "unknown"):
            corrective.append({"sha": sha, "subject": subj})
        idx += 1
    return {
        "count": len(corrective),
        "correction_count": by_kind["correction"],
        "unknown_count": by_kind["unknown"],
        "refreezes_in_milestone": len(classified),
        "by_kind": by_kind,
        "classified_commits": classified,
        "corrective_commits": corrective,
    }


def verdict_drift_counter_runs(path: Path, spec: int | None) -> int:
    """Count non-zero exit rows at verdict (phase=<none>/verdict, task=<none>).
    A row that says why it stopped counts only when it names drift (D-288): a
    refused start is not a defect that escaped."""
    if not path.is_file():
        return 0
    count = 0
    for line in path.read_text().splitlines():
        if "exit rc=" not in line:
            continue
        rc = RE_RC.search(line)
        m_spec = RE_SPEC.search(line)
        if not rc or rc.group(1) == "0":
            continue
        if spec is not None and (not m_spec or int(m_spec.group(1)) != spec):
            continue
        m_phase = RE_PHASE.search(line)
        m_task = RE_TASK_FIELD.search(line)
        phase = m_phase.group(1) if m_phase else ""
        task = m_task.group(1) if m_task else ""
        _, stated, reason = line.partition(" reason=")
        if phase in ("", "<none>", "verdict") and task in ("", "<none>") \
                and (not stated or "drift" in reason):
            count += 1
    return count


def _load_readiness_records(meas_dir: Path) -> list[dict[str, object]]:
    """Load verified readiness records from readiness.json and readiness-history.jsonl."""
    records: list[dict[str, object]] = []
    seen: set[tuple[str, str, int | None]] = set()

    def _add(rec: dict[str, object]) -> None:
        key = (str(rec.get("tested", "")), str(rec.get("scope", "")), rec.get("at") if isinstance(rec.get("at"), int) else None)
        if key not in seen:
            seen.add(key)
            records.append(rec)

    hist_path = meas_dir / "readiness-history.jsonl"
    if hist_path.is_file() and not hist_path.is_symlink():
        try:
            for line in hist_path.read_text().splitlines():
                line = line.strip()
                if not line:
                    continue
                entry = json.loads(line)
                if isinstance(entry, dict) and entry.get("version") == 1:
                    _add(entry)
        except (OSError, ValueError, TypeError):
            pass

    readiness_path = meas_dir / "readiness.json"
    if readiness_path.is_file() and not readiness_path.is_symlink():
        try:
            envelope = json.loads(readiness_path.read_text())
            if isinstance(envelope, dict) and isinstance(envelope.get("record"), dict):
                rec = envelope["record"]
                expected = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
                if rec.get("version") == 1 and envelope.get("checksum") == expected:
                    norm = dict(rec)
                    ident = rec.get("identity")
                    if isinstance(ident, dict) and "spec" not in norm:
                        norm["spec"] = ident.get("spec")
                    _add(norm)
        except (OSError, ValueError, TypeError):
            pass

    return records


def full_suite_regression_stats(meas_dir: Path, feature: str, spec: int | None) -> dict[str, object]:
    """Regressions detected by the pinned legacy suite or full-scope readiness runs.

    Unavailable measurements are reported as None (unknown), never 0.
    """
    legacy_list: list[str] | None = None
    legacy_problem: str | None = None
    if feature:
        rec = meas_dir / f"legacy-v{feature}.json"
        if rec.is_file():
            try:
                data = json.loads(rec.read_text())
                if data.get("run_problem"):
                    legacy_problem = str(data["run_problem"])
                elif isinstance(data.get("regressions"), list):
                    legacy_list = [str(x) for x in data["regressions"]]
                else:
                    legacy_problem = "invalid legacy record"
            except (OSError, ValueError, TypeError):
                legacy_problem = "unreadable legacy record"

    full_runs = 0
    full_failed = 0
    for r in _load_readiness_records(meas_dir):
        if r.get("scope") not in ("full", "fallback"):
            continue
        if r.get("phase") not in ("observed", "final"):
            continue
        r_spec = r.get("spec")
        if spec is not None and (r_spec is None or str(r_spec) != str(spec)):
            continue
        full_runs += 1
        if r.get("verdict") != 0 or r.get("clean") is False:
            full_failed += 1

    full_failed_val: int | None = full_failed if full_runs > 0 else None
    if legacy_problem is not None:
        total_count: int | None = None
    elif legacy_list is None and full_failed_val is None:
        total_count = None
    else:
        total_count = (len(legacy_list) if legacy_list is not None else 0) + (full_failed_val or 0)

    return {
        "count": total_count,
        "legacy_regressions": legacy_list,
        "legacy_run_problem": legacy_problem,
        "full_scope_runs_observed": full_runs,
        "full_scope_failed_candidates": full_failed_val,
    }


def compute_assessment(
    root: Path, milestone: str, feature_override: str
) -> dict[str, object]:
    """Compute the milestone effectiveness assessment."""
    meas_dir = root / ".measurement"
    archive = root / ".em-archive"
    full_sha = sh(root, "git", "rev-parse", milestone) if sh(root, "git", "rev-parse", "--verify", "--quiet", milestone) else ""
    short, date, feature = resolve_milestone(root, milestone, feature_override)
    feature = re.sub(r"^[vV]", "", feature.strip())
    spec = int(feature) if feature else None
    prev, start = milestone_window(root, milestone)

    accepted_tasks, milestone_succeeded = _accepted_tasks_for_spec(root, milestone, start, spec)
    acceptance = first_attempt_stats(root, milestone, start, spec, accepted_tasks)
    coding = coding_stats(root, milestone, None if milestone_succeeded else accepted_tasks)
    tpm = tpm_corrective_stats(root, milestone, prev)
    tpm_count = int(tpm["count"])  # type: ignore[arg-type]
    em = em_intervention_stats(archive, spec, accepted_tasks, milestone_succeeded, tpm_count)
    flakes = flake_count(root / ".pipeline-flakes.json", feature)
    verdict_drift_runs = verdict_drift_counter_runs(meas_dir / "counters", spec)
    full_suite = full_suite_regression_stats(meas_dir, feature, spec)

    runs = counter_runs(meas_dir / "counters", spec, previous_spec(root, milestone))
    stops = [run for run in runs if run["rc"] != "0"]

    drift_count = max(int(em["drift_diagnoses"]), verdict_drift_runs)  # type: ignore[arg-type]
    legacy_reg_list = full_suite["legacy_regressions"]
    legacy_reg_count: int | None = len(legacy_reg_list) if isinstance(legacy_reg_list, list) else None
    if full_suite["legacy_run_problem"] is not None:
        escaped_total: int | None = None
    else:
        escaped_total = drift_count + (legacy_reg_count or 0) + flakes

    manual_commits = hand_commit_details(root, *build_revs(root, milestone, start)) if start else []
    reopened_commits = (
        hand_commit_details(root, f"{start}^", *own_revs(root, milestone)[1:]) if (prev and start) else None)

    began = sh(root, "git", "show", "-s", "--format=%cI", start) if start else ""
    ended = sh(root, "git", "show", "-s", "--format=%cI", milestone) if full_sha else ""

    return {
        "milestone": short,
        "milestone_sha": full_sha,
        "date": date,
        "feature": f"v{feature}" if feature else "",
        "roles": roles_used(root, own_revs(root, milestone)) if full_sha else {},
        "acceptance_checks": acceptance_checks(root, milestone, spec),
        "verdicts": role_exceptions.verdict(root, spec),
        "exceptions": exceptions_of(root, previous_spec(root, milestone) or 0, spec),
        "model_usage": model_usage(meas_dir, began),
        "stage_usage": stage_usage(meas_dir, began),
        "hierarchy_recovery": hierarchy_recovery_stats(root, spec),
        "role_failures": role_failure_log.summarize_role_failures(root, spec=spec, after=previous_spec(root, milestone)),
        "duration": {
            "minutes_from_first_freeze": round((datetime.fromisoformat(ended) - datetime.fromisoformat(began))
                                               .total_seconds() / 60, 1) if began and ended else None,
            "minutes_building": round(sum(int(run["elapsed"]) for run in runs) / 60, 1) if runs else None},
        # Every accepted task, whoever wrote the code: how well the pipeline runs.
        "first_attempt_acceptance": acceptance,
        # What the coder itself can do is only in "independent" and "guided".
        "coding": coding,
        "em_interventions": {
            "total": em["total"],
            "response_valid": em["response_valid"],
            "response_invalid": em["response_invalid"],
            "resolved": em["resolved"],
            "unresolved": em["unresolved"],
            "escalated": em["escalated"],
            "unknown": em["unknown"],
            "plan_calls": em["plan_calls"],
            "diagnosis_calls": em["diagnosis_calls"],
            "verdicts": em["verdicts"],
        },
        "tpm_corrective_briefs": tpm,
        "escaped_task_defects": {
            "total": escaped_total,
            "drift_diagnoses": em["drift_diagnoses"],
            "verdict_drift_runs": verdict_drift_runs,
            "accepted_verdict_flakes": flakes,
            "legacy_regressions": legacy_reg_count,
        },
        "full_suite_only_regressions": full_suite,
        "runs": {"total": len(runs), "stopped": len(stops),
                 "stops": [{key: run[key] for key in ("when", "spec", "class", "reason")} for run in stops]},
        "manual_interventions": {
            "count": len(manual_commits),
            "commits": manual_commits,
        },
        "reopened_defects": (
            {"count": len(reopened_commits), "commits": reopened_commits}
            if reopened_commits is not None
            else None
        ),
    }


def write_assessment(meas_dir: Path, assessment: dict[str, object]) -> Path:
    meas_dir.mkdir(parents=True, exist_ok=True)
    gi = meas_dir / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n")
    feature = str(assessment.get("feature") or "")
    name = f"assessment-{feature}.json" if feature else "assessment.json"
    out = meas_dir / name
    with tempfile.NamedTemporaryFile(mode="w", dir=meas_dir, delete=False) as handle:
        json.dump(assessment, handle, indent=2)
        handle.write("\n")
    os.replace(handle.name, out)
    return out


def _expected_feature_for_tip(root: Path, tip_sha: str) -> str:
    """Resolve the authoritative milestone feature version (`v<N>` or ``) for `tip_sha`."""
    resolved = sh(root, "git", "rev-parse", "--verify", "--quiet", f"{tip_sha}^{{commit}}")
    if resolved != tip_sha:
        raise ValueError("landed tip SHA not found in repository")
    _, _, subj_feature = resolve_milestone(root, tip_sha, "")
    if subj_feature:
        return f"v{subj_feature}"
    readiness_path = root / ".measurement" / "readiness.json"
    if readiness_path.is_file() and not readiness_path.is_symlink():
        try:
            envelope = json.loads(readiness_path.read_text())
            rec = envelope.get("record") if isinstance(envelope, dict) else None
            if isinstance(rec, dict) and rec.get("version") == 1:
                expected = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
                if envelope.get("checksum") == expected and rec.get("finalized", rec.get("tested")) == tip_sha:
                    spec = (rec.get("identity") or {}).get("spec")
                    if isinstance(spec, str) and spec.isdigit():
                        return f"v{spec}"
        except (OSError, ValueError, TypeError):
            pass
    ver = sh(root, "git", "show", f"{tip_sha}:scripts/.approved/VERSION")
    if ver.isdigit():
        return f"v{ver}"
    return ""


def import_vm_assessment(root: Path, src_path: Path, tip_sha: str) -> Path:
    """Validate and atomically import a VM-generated milestone assessment JSON."""
    if not RE_FULL_SHA.fullmatch(tip_sha):
        raise ValueError("invalid tip SHA")
    if src_path.is_symlink() or not src_path.is_file() or src_path.stat().st_size > 1048576:
        raise ValueError("assessment file missing, symlinked, or over 1 MiB")
    data = json.loads(src_path.read_text())
    if not isinstance(data, dict):
        raise ValueError("assessment root is not an object")
    if data.get("milestone_sha") != tip_sha:
        raise ValueError("assessment milestone_sha does not match landed tip")
    feature = str(data.get("feature") or "")
    if feature and not re.fullmatch(r"v\d+", feature):
        raise ValueError(f"invalid assessment feature: {feature!r}")
    expected_feature = _expected_feature_for_tip(root, tip_sha)
    if feature != expected_feature:
        raise ValueError(
            f"assessment feature {feature!r} does not match milestone spec {expected_feature!r}"
        )
    meas_dir = root / ".measurement"
    if meas_dir.is_symlink():
        raise ValueError("invalid .measurement directory")
    name = f"assessment-{feature}.json" if feature else "assessment.json"
    target = meas_dir / name
    if target.is_symlink():
        raise ValueError("assessment target is a symlink")
    return write_assessment(meas_dir, data)


def compute(root: Path, milestone: str, feature_override: str) -> dict[str, str]:
    meas_dir = root / ".measurement"
    archive = root / ".em-archive"
    short, date, feature = resolve_milestone(root, milestone, feature_override)
    # The orchestrator's success path passes `--feature v$FROZEN_V` (with the
    # "v" prefix, e.g. v99) and RE_FEATURE captures the bare digits from the
    # subject — normalize to the integer form once so the spec filter, flake
    # count, and the v-prefixed row all agree. Before this, int("v99") raised
    # and the caller's `|| true` swallowed it: no .measurement/metrics.tsv row.
    feature = re.sub(r"^[vV]", "", feature.strip())
    spec = int(feature) if feature else None

    prev_spec = previous_spec(root, milestone)
    runs = counter_runs(meas_dir / "counters", spec, prev_spec)
    gate_hours = sum(int(r["elapsed"]) for r in runs) / 3600.0
    success = sum(1 for r in runs if r["rc"] == "0")
    retries = len(runs) - success

    selftest_count, selftest_s = selftest_stats(timings_for_spec(meas_dir, spec))
    em_calls, em_waste = em_outcomes(archive, spec, prev_spec)
    human_edits, post_success_fixes = intervention_counts(root, milestone)
    coding = coding_stats(root, milestone)

    return {
        "milestone": short,
        "date": date,
        "feature": f"v{feature}" if feature else "",
        "gate_hours": f"{gate_hours:.2f}",
        "selftest_count": str(selftest_count),
        "selftest_s": str(selftest_s),
        "em_calls": str(em_calls),
        "em_waste": str(em_waste),
        "flakes": str(flake_count(root / ".pipeline-flakes.json", feature)),
        "success_runs": str(success),
        "retry_runs": str(retries),
        "human_edits": human_edits,
        "post_success_fixes": post_success_fixes,
        "legacy_regressions": legacy_regressions(meas_dir, feature),
        **{f"coded_{kind}": f"{coding[kind]['first_attempt_accepted']}/{coding[kind]['files']}"
           for kind in ("independent", "guided", "supplied")},
    }


def evidence_block(row: dict[str, str]) -> str:
    return (
        f"metrics evidence — milestone {row['milestone']}, feature "
        f"{row['feature'] or '(none)'}, {row['date'] or '(no date)'}\n"
        f"  gate_hours={row['gate_hours']}  "
        f"selftest_count={row['selftest_count']}  "
        f"selftest_s={row['selftest_s']}\n"
        f"  em_calls={row['em_calls']}  em_waste={row['em_waste']}  "
        f"flakes={row['flakes']}\n"
        f"  success_runs={row['success_runs']}  "
        f"retry_runs={row['retry_runs']}\n"
        f"  human_edits={row['human_edits']}  "
        f"post_success_fixes={row['post_success_fixes'] or 'n/a'}  "
        f"legacy_regressions={row['legacy_regressions'] or 'n/a'}\n"
        f"  accepted on the first attempt / files written: "
        f"independent {row['coded_independent']}, guided {row['coded_guided']}, "
        f"supplied by the brief {row['coded_supplied']} (not coder evidence)\n"
    )


def departure(row: dict) -> str:
    return (f"  {'FOUND AFTERWARDS' if row['found_late'] else 'approved'}: {row['kind']}, "
            f"{', '.join(row['files']) or 'the whole milestone'}, by {row['by']}. {row['why']}"
            + (f" Your words: \"{row['approved']}\"" if row["approved"] else ""))


REPAIRS_HEADING = "Commits to the build lane between milestones (D-337)"


def closing_report(a: dict, late: list[dict], repairs: list[dict] | None = None) -> str:
    """The milestone for the CEO, from its assessment (D-322). `late` holds the
    exceptions as recorded now, since a breach may be found afterwards.
    `repairs` holds the hand commits to the build lane between the previous
    success and this milestone's first freeze (D-211, shown here by D-337);
    None when there is no previous success; empty when there is one but no freeze.
    Files, attempts and tasks are named as such; what is unknown says so."""
    def many(n: int, one: str) -> str:
        return f"{n} {one}{'' if n == 1 else 's'}"

    coding, tests, runs = a["coding"], a["acceptance_checks"], a["runs"]
    files, tasks = coding["files"], a["first_attempt_acceptance"]
    kinds = {kind: [f["file"] for f in files if f["class"] == kind] for kind in authorship.CLASSES}
    direct, supplied = kinds["direct"], kinds["supplied"]
    allowed = {(row["kind"], file) for row in late if row["approved"].strip() and not row["found_late"]
               for file in row["files"]}
    out = [f"MILESTONE {a['feature'] or a['milestone']}", "", *role_exceptions.two_verdicts(a.get("verdicts")),
           "", "Who did the work"]
    out += [f"  {role}: {', '.join(models)}" for role, models in a["roles"].items()] or ["  not recorded"]
    out += ["", f"Where the code came from ({many(len(files), 'file')}; matched by text, an indication and not proof)"]
    for kind, means in (("independent", "the coder's own"), ("guided", "part of it was in the instructions"),
                        ("supplied", "most of it was in the instructions, so not the coder's work"),
                        ("prototype", "copied from a design you approved"), ("direct", "written outside the coder"),
                        ("unmeasured", "too little evidence to say")):
        if kinds[kind]:
            out.append(f"  {len(kinds[kind])} {kind}: {means}")
    for model, rates in coding["by_model"].items():
        out.append(f"  {model}, right the first time: " + ", ".join(
            f"{r['first_attempt_accepted']} of {many(r['files'], kind + ' file')}"
            for kind, r in rates.items() if r["files"]))
    out += ["", "Attempts",
            f"  {tasks['first_attempt_passed']} of {many(tasks['tasks_total'], 'task')} accepted on the first attempt",
            f"  milestone finished in {many(runs['total'], 'build run')}, {runs['stopped']} stopped"
            if runs["total"] else "  build runs: not recorded"]
    out += [f"    stopped, {stop['class']}: {stop['reason'] or 'no reason recorded'}" for stop in runs["stops"]]
    out += ["", "Tests"]
    if tests["tasks"] is None:
        out.append("  not recorded")
    else:
        if tests["ran"]:
            out.append(f"  {many(tests['tests_run'], 'mapped test')} ran and passed in this milestone, "
                       f"for {many(len(tests['ran']), 'task')}")
        if tests["reused"]:
            out.append(f"  {many(len(tests['reused']), 'unchanged file')} kept on checks recorded in an earlier milestone")
        if tests["smoke_only"]:
            out.append(f"  accepted by a smoke check alone: {', '.join(tests['smoke_only'])}")
        if tests["not_recorded"]:
            out.append(f"  what accepted {many(len(tests['not_recorded']), 'task')} is not recorded")
    escaped, full = a["escaped_task_defects"], a["full_suite_only_regressions"]
    if escaped["accepted_verdict_flakes"]:
        out.append(f"  {escaped['accepted_verdict_flakes']} accepted although it failed once and then passed")
    out.append("  older tests: " + (f"not run properly: {full['legacy_run_problem']}" if full["legacy_run_problem"]
                                    else "not run in this build" if full["legacy_regressions"] is None
                                    else f"{len(full['legacy_regressions'])} newly failing"))
    # Worded to match none of the adherence audit's TOLD patterns; the audit also leaves
    # this section out of what it reads, since commit titles are free text (D-337).
    out += ["", REPAIRS_HEADING]
    if repairs is None:
        out.append("  not known: no earlier finished milestone to count from")
    elif not repairs:
        out.append("  none")
    else:
        out.append(f"  {many(len(repairs), 'commit')} changed the build lane between milestones, outside the pipeline. "
                   "Repairs among them are faults the earlier milestone shipped green; "
                   "new features made the same way are listed too")
        out += [f"    {row['sha']} {row['subject'][:100]}" for row in repairs[:10]]
        if len(repairs) > 10:
            out.append(f"    and {len(repairs) - 10} more")
    out += ["", "Departures from the method"]
    departures = []
    for kind, names, what in (("direct-change", direct, "code written outside the coder"),
                              ("supplied-code", supplied, "the instructions held the code")):
        for yes, note in ((True, "you approved it"), (False, "NO APPROVAL RECORDED")):
            mine = sorted(name for name in names if ((kind, name) in allowed) is yes)
            if mine:
                departures.append(f"  {what}, {note}: {', '.join(mine)}")
    departures += [departure(row) for row in late]
    out += departures or ["  none recorded"]
    out += ["", "Time and model use"]
    spent = a["duration"]
    for key, words in (("minutes_from_first_freeze", "from first freeze to finish"),
                       ("minutes_building", "of build runs")):
        out.append(f"  {spent[key]:g} minutes {words}" if spent[key] is not None else f"  minutes {words}: not recorded")
    for row in a["model_usage"]:
        missing = f" ({row['calls_without_tokens']} without a token count)" if row["calls_without_tokens"] else ""
        out.append(f"  {row['role']}, {row['model']}: {many(row['calls'], 'call')}, {row['tokens']:,} tokens, "
                   f"{row['minutes']:g} minutes{missing}")
    if not a["model_usage"]:
        out.append("  model calls: not recorded")
    out.append("  the supervisor's own time and tokens are not measured here")
    rf = a.get("role_failures")
    if isinstance(rf, dict) and (rf.get("events_count") or rf.get("highest_intervention_level", "L0") != "L0"):
        out += ["", "Intervention and role accountability"]
        hi = rf.get("highest_intervention_level", "L0")
        clean = "yes" if rf.get("completed_without_escalation") else "no"
        out.append(f"  highest intervention level: {hi} (completed without escalation: {clean})")
        cr = rf.get("coder_self_recovery") or {}
        if cr.get("attempts"):
            out.append(f"  coder self-recovery: {cr.get('recovered', 0)}/{cr.get('attempts', 0)} ({cr.get('rate')})")
        em = rf.get("em_recovery") or {}
        if em.get("attempts"):
            out.append(f"  EM recovery: {em.get('recovered', 0)}/{em.get('attempts', 0)} ({em.get('rate')})")
        tpm = rf.get("tpm_interventions") or {}
        if tpm.get("total"):
            out.append(
                f"  TPM interventions: {tpm.get('total', 0)} total "
                f"(L3 corrections={tpm.get('l3_corrections', 0)}, "
                f"L4 enhanced_guidance={tpm.get('l4_enhanced_guidance', 0)}, "
                f"L5 supplied_code={tpm.get('l5_supplied_code', 0)})"
            )
        origins = {k: v for k, v in (rf.get("failures_by_origin") or {}).items() if v}
        if origins:
            parts = ", ".join(f"{k}={v}" for k, v in sorted(origins.items()))
            out.append(f"  failure origins: {parts}")
        cands = rf.get("revision_candidates") or []
        if cands:
            out.append(f"  revision candidates ({len(cands)}):")
            for c in cands[:5]:
                out.append(f"    [{c.get('failure_origin')}/{c.get('assistance_level')}] {c.get('task_id')}: {c.get('candidate')}")
    return "\n".join(out) + "\n"


def closing_text(root: Path, assessment: dict) -> tuple[str, list[dict]]:
    """The report from the record as it stands, and the breaches told since the assessment."""
    spec = str(assessment.get("feature") or "").lstrip("v")
    saved = assessment["exceptions"]
    first = previous_spec(root, str(assessment.get("milestone_sha") or "")) or 0
    since = [row for row in exceptions_of(root, first, int(spec) if spec.isdigit() else None)
             if row["found_late"] and row not in saved]
    return closing_report(assessment, saved + since, post_success_repairs(root, str(assessment.get("milestone_sha") or ""))), since


def post_success_repairs(root: Path, milestone: str) -> list[dict] | None:
    """The commits `post_success_fixes` counts (D-211), with their subjects (D-337)."""
    if not milestone:
        return None
    prev, start = milestone_window(root, milestone)
    if not prev:
        return None
    if not start:    # as intervention_counts: an earlier success but no freeze counts zero
        return []
    return hand_commit_details(root, f"{start}^", *own_revs(root, milestone)[1:])


def recorded_text(root: Path, spec: str, sha: str) -> str:
    """The report recorded for exactly this milestone, or "" (D-333)."""
    candidate = sh(root, "git", "rev-parse", "--verify", "--quiet", f"{sha}^") if sha else ""
    for rev in ("HEAD", sha) if candidate and spec.isdigit() else ():
        try:
            kept = role_exceptions.report_of(root, int(spec), rev)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"closing report: the recorded one cannot be read ({exc})", file=sys.stderr)
            continue
        if kept and kept["candidate"] == candidate:
            return kept["text"]
    return ""


def print_closing(root: Path, assessment: dict) -> None:
    """Report only: a fault here never fails a build that passed. What was recorded is what is shown."""
    try:
        spec = str(assessment.get("feature") or "").lstrip("v")
        text, since = closing_text(root, assessment)
        kept = recorded_text(root, spec, str(assessment.get("milestone_sha") or ""))
        if kept:
            new = [line for line in map(departure, since) if line not in kept]
            text = kept.rstrip("\n") + "\n" + "".join(f"{line}\n" for line in (["", "Told since this report", *new] if new else []))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"closing report: cannot be written from this record ({type(exc).__name__}: {exc})", file=sys.stderr)
        return
    print("\n" + text, end="")
    out = root / ".measurement" / (f"closing-v{spec}.txt" if spec else "closing.txt")
    if not out.is_symlink():
        out.write_text(text)


def upgrade_header(path: Path) -> None:
    """A metrics.tsv written before columns were appended (D-211) gets the
    current header, its old rows padded with empty fields — never reordered,
    never dropped. A header that is not a prefix of COLS is left alone."""
    lines = path.read_text().splitlines()
    if not lines:
        return
    old = lines[0].split("\t")
    if old == COLS or old != COLS[:len(old)]:
        return
    pad = "\t" * (len(COLS) - len(old))
    rows = [r + pad if r else r for r in lines[1:]]
    path.write_text("\n".join(["\t".join(COLS)] + rows) + "\n")


def append_row(path: Path, row: dict[str, str]) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Self-ignore the sink (same pattern as orchestrate.sh's .em-archive /
    # .measurement writers): the dir is runtime state in the Blueprint's own
    # tree too, and a bare `git add -A` must never sweep it in. Existing
    # children whose .gitignore predates the .measurement/ entry rely on this.
    gi = path.parent / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n")
    if path.is_file():
        upgrade_header(path)
        for line in path.read_text().splitlines():
            fields = line.split("\t")
            if len(fields) == len(COLS) and fields[0] == row["milestone"] \
                    and fields[2] == row["feature"]:
                return False
        lines = path.read_text().splitlines()
    else:
        lines = []
    if not lines:
        lines = ["\t".join(COLS)]
    lines.append("\t".join(row[c] for c in COLS))
    path.write_text("\n".join(lines) + "\n")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--milestone", default="HEAD",
        help="git ref of the milestone to measure (default HEAD)",
    )
    parser.add_argument(
        "--feature", default="",
        help="explicit spec version (e.g. v84); overrides subject parsing",
    )
    parser.add_argument(
        "--evidence", action="store_true",
        help="print the measured-evidence block without writing metrics.tsv",
    )
    parser.add_argument(
        "--assessment", action="store_true",
        help="print the milestone effectiveness assessment as JSON without writing files",
    )
    parser.add_argument("--closing", action="store_true",
                        help="print the saved closing report of --feature, with what was disclosed since")
    parser.add_argument("--runs", action="store_true",
                        help="list every recorded run and why it stopped, and write nothing")
    parser.add_argument("--merge-runs", type=Path, metavar="COUNTERS",
                        help="add another copy's recorded runs to this app's record")
    parser.add_argument("--merge-calls", type=Path, metavar="TELEMETRY",
                        help="add another copy's recorded model calls to this app's record")
    parser.add_argument(
        "--import-vm", nargs=2, metavar=("FILE", "TIP"),
        help="validate and import a VM-generated assessment JSON bound to TIP",
    )
    args = parser.parse_args(argv)
    # A name such as HEAD is read once, so the reads below name a fixed commit and can be reused.
    args.milestone = sh(args.root, "git", "rev-parse", "--verify", "--quiet", args.milestone + "^{commit}") or args.milestone

    if args.import_vm:
        try:
            imported = import_vm_assessment(args.root, Path(args.import_vm[0]), args.import_vm[1])
        except (OSError, ValueError, TypeError) as exc:
            print(f"assessment: {exc}", file=sys.stderr)
            return 1
        print(f"assessment: imported {imported.relative_to(args.root)}")
        print_closing(args.root, json.loads(imported.read_text()))
        return 0

    if args.closing:
        feature = args.feature.lstrip("vV") or str(role_exceptions.finished(args.root) or "")
        saved = args.root / ".measurement" / f"assessment-v{feature}.json"
        print_closing(args.root, json.loads(saved.read_text()) if saved.is_file()
                      else compute_assessment(args.root, args.milestone, args.feature))
        return 0

    counters = args.root / ".measurement" / "counters"
    if args.merge_runs:
        print(f"runs: merged {merge_runs(counters, args.merge_runs)} new row(s)")
        return 0
    if args.merge_calls:
        path = args.root / ".measurement" / "llm-telemetry.jsonl"
        print(f"model calls: merged {merge_calls(path, args.merge_calls)} new row(s)")
        return 0
    if args.runs:
        feature = args.feature.lstrip("vV")
        print(runs_block(counter_runs(counters, int(feature) if feature else None)), end="")
        return 0

    if args.assessment:
        assessment = compute_assessment(args.root, args.milestone, args.feature)
        print(json.dumps(assessment, indent=2))
        return 0

    row = compute(args.root, args.milestone, args.feature)
    if args.evidence:
        print(evidence_block(row))
        return 0

    out = args.root / METRICS_REL
    if append_row(out, row):
        print(f"metrics.tsv: recorded {row['milestone']} "
              f"(feature {row['feature'] or '(none)'})")
    else:
        print(f"metrics.tsv: milestone {row['milestone']} feature "
              f"{row['feature'] or '(none)'} already recorded — skipped")
    assessment = compute_assessment(args.root, args.milestone, args.feature)
    assess_path = write_assessment(args.root / ".measurement", assessment)
    print(f"assessment: wrote {assess_path.relative_to(args.root)}")
    print_closing(args.root, assessment)
    return 0


if __name__ == "__main__":
    sys.exit(main())
