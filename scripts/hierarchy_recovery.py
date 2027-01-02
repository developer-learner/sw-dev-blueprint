#!/usr/bin/env python3
"""Intelligent EM escalation and bounded corrective recovery for Hierarchical Blueprint.

Manages:
- EM escalation prompt assembly from frozen inventory, shared contracts, current
  accumulated source, approved current region bounds, and validation evidence.
- Mechanical pre-execution validation of EM diagnosis and corrective briefs
  (schema, code_quote, file/region permissions, contract references, brief size
  budget, and finished_code authorship compliance).
- Sequential fresh-context corrective brief rendering, region-bounded edit
  verification (including legitimate === NO CHANGES ===), immutable region-state
  updates, checkpoint/resume state persistence, and TPM escalation summaries.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

import finished_code
import hierarchy

VERDICTS = {
    "coder_error",
    "brief_wrong",
    "decomposition_wrong",
    "contract_or_test_wrong",
    "transient_or_environmental",
    "insufficient_evidence",
}
NON_ACTIONABLE_VERDICTS = {
    "contract_or_test_wrong",
    "transient_or_environmental",
    "insufficient_evidence",
}
ACTIONABLE_VERDICTS = {"coder_error", "brief_wrong", "decomposition_wrong"}
ALLOWED_TOP_KEYS = {
    "verdict",
    "reason",
    "code_quote",
    "incomplete_obligations",
    "escalate_to_tpm",
    "corrective_briefs",
}
ALLOWED_BRIEF_KEYS = {"id", "file", "region", "brief", "completion_condition", "contracts"}
DEFAULT_MAX_EM_INTERVENTIONS = 1
DEFAULT_MAX_CORRECTIVE_BRIEFS = 12
MAX_BRIEF_TEXT_CHARS = 1400
MAX_COMPLETION_CHARS = 500
MAX_SOURCE_LINES_IN_PROMPT = 900
MAX_DIFF_CHARS_IN_PROMPT = 4000
MAX_EVIDENCE_CHARS_IN_PROMPT = 3500

_FORBIDDEN_SCOPE_MUTATION = re.compile(
    r"\b(?:modify|edit|change|update|rewrite|alter|weaken|skip|remove)\s+"
    r"(?:the\s+)?(?:frozen\s+)?(?:acceptance\s+)?(?:tests?|contracts?\.json|erd-delta|spec\s+requirements?)\b",
    re.I,
)
_BRIEF_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")


def max_em_interventions() -> int:
    raw = (os.environ.get("SWBP_HIERARCHY_MAX_EM_INTERVENTIONS") or "").strip()
    if raw.isdigit():
        return int(raw)
    return DEFAULT_MAX_EM_INTERVENTIONS


def max_corrective_briefs() -> int:
    raw = (os.environ.get("SWBP_HIERARCHY_MAX_CORRECTIVE_BRIEFS") or "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return DEFAULT_MAX_CORRECTIVE_BRIEFS


def load_state(path: Path) -> dict[str, Any]:
    state = hierarchy.parse(path.read_text())
    if not isinstance(state, dict):
        raise ValueError("hierarchy state must be a JSON object")
    state.setdefault("stage", "repair" if state.get("attempted") else "coding")
    state.setdefault("em_interventions", 0)
    state.setdefault("corrective_touched_regions", [])
    state.setdefault("baseline_sha", state.get("packet", {}).get("sha256", ""))
    if "original_regions" not in state and isinstance(state.get("packet", {}).get("regions"), dict):
        state["original_regions"] = {
            k: [int(v[0]), int(v[1])] for k, v in state["packet"]["regions"].items()
        }
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    hierarchy.save(path, state)


def stage_of(state: dict[str, Any]) -> str:
    return str(state.get("stage") or ("repair" if state.get("attempted") else "coding"))


def can_intervene(state: dict[str, Any], limit: int | None = None) -> bool:
    cap = max_em_interventions() if limit is None else limit
    used = int(state.get("em_interventions") or 0)
    return used < cap


def _numbered_source(text: str, max_lines: int = MAX_SOURCE_LINES_IN_PROMPT) -> str:
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return "\n".join(f"{i:4d}: {ln}" for i, ln in enumerate(lines, 1))
    head = max_lines // 2
    tail = max_lines - head
    parts = [f"{i:4d}: {ln}" for i, ln in enumerate(lines[:head], 1)]
    parts.append(f"... ({len(lines) - max_lines} lines omitted) ...")
    parts.extend(
        f"{i:4d}: {ln}"
        for i, ln in enumerate(lines[len(lines) - tail :], len(lines) - tail + 1)
    )
    return "\n".join(parts)


def build_em_prompt(
    state: dict[str, Any],
    source_text: str,
    evidence: str,
    *,
    last_diff: str = "",
    test_excerpts: str = "",
    prompt_json: bool = True,
    validator_errors: str = "",
) -> str:
    """Build fresh EM escalation prompt from frozen obligations and failure evidence."""
    packet = state["packet"]
    file_path = packet["file"]
    groups = hierarchy.compile_groups(packet, state["reply"])
    current_regions = state.get("regions") or packet["regions"]

    sections: list[str] = [
        f"Hierarchical EM escalation for `{file_path}`.",
        "",
        "## Instructions",
        "1. Diagnose the root cause of the validation failure AND any related incomplete behavioural obligations in the current accumulated source. Check your own previous assignment, brief, or decomposition first before blaming downstream roles.",
        "2. Choose the most accurate verdict:",
        "   - `coder_error`: the coder's implementation is incomplete or incorrect within the existing approved scope and obligations.",
        "   - `brief_wrong`: the original behavioural instructions were ambiguous or underspecified within the approved scope.",
        "   - `decomposition_wrong`: the original grouping or dependency split was inadequate (provide corrective briefs if recoverable within approved regions, or set `escalate_to_tpm: true` if not).",
        "   - `contract_or_test_wrong`: a frozen shared contract, requirement, or acceptance test conflicts with the architecture (escalates to TPM; do NOT emit corrective_briefs).",
        "   - `transient_or_environmental`: positive evidence of an external/infrastructure/timing failure (halts for operator review; do NOT emit corrective_briefs).",
        "   - `insufficient_evidence`: the supplied evidence does not show the cause (escalates to TPM; do NOT emit corrective_briefs).",
        "   Do NOT force `brief_wrong` when the failure is a plain coder implementation error.",
        "3. Authorship rule: NEVER supply implementation statements, executable expressions, code patches, diff blocks, or line-by-line pseudocode in `reason`, `brief`, or `completion_condition`. Describe WHAT behaviour is required, not HOW to code it. You may quote one existing source line in `code_quote` for diagnosis only.",
        "4. Preserve existing architecture, shared contracts, and approved file/region boundaries. Never ask to edit files outside the target file, regions outside the approved regions, or frozen contracts/tests.",
        "5. For actionable verdicts (`coder_error`, `brief_wrong`, or recoverable `decomposition_wrong`), decompose the fix into small, ordered, independently executable `corrective_briefs`. Each brief must target ONE approved region and state a clear behavioural correction and an observable `completion_condition`. Do not delegate unresolved architectural decisions.",
        "",
        f"## Target file & approved current regions (`{file_path}`)",
    ]
    for name, bounds in current_regions.items():
        sections.append(f"- `{name}`: lines {bounds[0]}..{bounds[1]}")

    sections.extend(["", "## Frozen behavioural obligations"])
    for change in packet["changes"]:
        after = f" (after: {', '.join(change['after'])})" if change.get("after") else ""
        uses = f" (uses: {', '.join(change['uses'])})" if change.get("uses") else ""
        sections.append(
            f"- `{change['id']}` [phase {change['phase']}, region `{change['region']}`{after}{uses}]: "
            f"{change.get('instruction') or change.get('description') or ''}"
        )

    shared = packet.get("shared") or {}
    if shared:
        sections.extend(["", "## Frozen shared contracts"])
        for cname, ctext in shared.items():
            sections.append(f"- `{cname}`: {ctext}")

    sections.extend(["", "## Original coder group assignments"])
    for idx, (reg, _) in enumerate(groups, 1):
        cids = state["reply"]["groups"][idx - 1]
        sections.append(f"- Group {idx} (region `{reg}`): {', '.join(cids)}")

    sections.extend(["", "## Validation failure & repair evidence", (evidence or "(none)")[:MAX_EVIDENCE_CHARS_IN_PROMPT]])

    if last_diff.strip():
        sections.extend(["", "## Previous attempted change (diff)", last_diff.strip()[:MAX_DIFF_CHARS_IN_PROMPT]])

    if test_excerpts.strip():
        sections.extend(["", "## Failing test excerpts", test_excerpts.strip()[:MAX_EVIDENCE_CHARS_IN_PROMPT]])

    sections.extend(["", f"## Current accumulated source (`{file_path}`)", _numbered_source(source_text)])

    if prompt_json:
        sections.extend([
            "",
            "## Required output format (JSON ONLY)",
            "Reply with ONLY a single valid JSON object (no surrounding prose) matching:",
            "{",
            '  "verdict": "coder_error | brief_wrong | decomposition_wrong | contract_or_test_wrong | transient_or_environmental | insufficient_evidence",',
            '  "reason": "<concise root-cause diagnosis in behavioural terms; no supplied code>",',
            '  "code_quote": "<optional exact existing line from current source for diagnosis only>",',
            '  "incomplete_obligations": ["<optional change id from frozen obligations>"],',
            '  "escalate_to_tpm": false,',
            '  "corrective_briefs": [',
            "    {",
            '      "id": "CB1",',
            f'      "file": "{file_path}",',
            '      "region": "<approved region name>",',
            '      "brief": "<behavioural correction within this region; no supplied code>",',
            '      "completion_condition": "<observable behavioural completion condition; no supplied code>",',
            '      "contracts": ["<optional existing shared contract name>"]',
            "    }",
            "  ]",
            "}",
            "Omit `corrective_briefs` (or set it to `[]`) for non-actionable verdicts or when `escalate_to_tpm` is true.",
        ])

    if validator_errors.strip():
        sections.extend([
            "",
            "## Previous reply rejected — fix these exact errors and reply again with ONLY the corrected JSON",
            validator_errors.strip(),
        ])

    return "\n".join(sections) + "\n"


def _quote_in_source(quote: str, source_text: str) -> bool:
    if quote in source_text:
        return True
    norm_q = " ".join(quote.split())
    if not norm_q:
        return True
    return any(norm_q in " ".join(line.split()) for line in source_text.splitlines())


def _check_text_authorship(label: str, text: str, known: str) -> list[str]:
    errors: list[str] = []
    why = finished_code.finding(text, known)
    if why:
        errors.append(f"{label}: supplied implementation code ({why})")
    if _FORBIDDEN_SCOPE_MUTATION.search(text):
        errors.append(f"{label}: attempts to modify frozen contracts, requirements, or tests")
    return errors


def validate_corrective_plan(
    diagnosis: Any,
    state: dict[str, Any],
    source_text: str,
    *,
    frozen_contracts: dict[str, str] | None = None,
    max_briefs: int | None = None,
) -> list[str]:
    """Mechanically validate an EM diagnosis and all corrective briefs before execution."""
    errors: list[str] = []
    if not isinstance(diagnosis, dict):
        return ["diagnosis must be a JSON object"]

    unknown = sorted(set(diagnosis) - ALLOWED_TOP_KEYS)
    if unknown:
        errors.append(f"diagnosis has unknown keys: {', '.join(unknown)}")

    verdict = diagnosis.get("verdict")
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        errors.append(f"diagnosis.verdict must be one of {sorted(VERDICTS)}")

    reason = diagnosis.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        errors.append("diagnosis.reason must be a non-empty string")
    else:
        errors.extend(_check_text_authorship("diagnosis.reason", reason, source_text))

    code_quote = diagnosis.get("code_quote")
    if code_quote is not None:
        if not isinstance(code_quote, str):
            errors.append("diagnosis.code_quote must be a string")
        elif code_quote.strip() and not _quote_in_source(code_quote.strip(), source_text):
            errors.append("diagnosis.code_quote does not match any line in the current source")

    packet = state["packet"]
    valid_change_ids = {c["id"] for c in packet.get("changes", [])}
    incomplete = diagnosis.get("incomplete_obligations")
    if incomplete is not None:
        if not isinstance(incomplete, list) or not all(isinstance(x, str) and x.strip() for x in incomplete):
            errors.append("diagnosis.incomplete_obligations must be a list of non-empty strings")
        else:
            bad_ids = [x for x in incomplete if x not in valid_change_ids]
            if bad_ids:
                errors.append(f"diagnosis.incomplete_obligations names unknown obligation(s): {', '.join(bad_ids)}")

    escalate = diagnosis.get("escalate_to_tpm", False)
    if not isinstance(escalate, bool):
        errors.append("diagnosis.escalate_to_tpm must be a boolean")

    briefs = diagnosis.get("corrective_briefs")
    if briefs is not None and not isinstance(briefs, list):
        errors.append("diagnosis.corrective_briefs must be a list")
        return errors

    brief_list = briefs or []
    if verdict in NON_ACTIONABLE_VERDICTS:
        if brief_list:
            errors.append(f"verdict {verdict!r} must not include corrective_briefs")
        return errors

    if verdict in ("coder_error", "brief_wrong") and escalate:
        errors.append(f"verdict {verdict!r} cannot set escalate_to_tpm=true")
        return errors

    if escalate:
        if brief_list:
            errors.append("escalate_to_tpm=true must not include corrective_briefs")
        return errors

    if verdict in ACTIONABLE_VERDICTS and not brief_list:
        errors.append(
            f"verdict {verdict!r} requires at least one corrective brief "
            "(or escalate_to_tpm=true for decomposition_wrong)"
        )
        return errors

    cap = max_corrective_briefs() if max_briefs is None else max_briefs
    if len(brief_list) > cap:
        errors.append(f"corrective_briefs count ({len(brief_list)}) exceeds limit ({cap})")

    approved_file = packet["file"]
    approved_regions = set((state.get("original_regions") or packet["regions"]).keys())
    known_contracts = set((packet.get("shared") or {}).keys())
    if frozen_contracts:
        known_contracts.update(frozen_contracts.keys())

    seen_ids: set[str] = set()
    hier_entries: list[tuple[str, str]] = []
    if isinstance(reason, str) and reason.strip():
        hier_entries.append(("diagnosis.reason", reason))
    for idx, item in enumerate(brief_list, 1):
        prefix = f"corrective_briefs[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be an object")
            continue
        extra = sorted(set(item) - ALLOWED_BRIEF_KEYS)
        if extra:
            errors.append(f"{prefix} has unknown keys: {', '.join(extra)}")

        bid = item.get("id")
        if not isinstance(bid, str) or not _BRIEF_ID_RE.fullmatch(bid):
            errors.append(
                f"{prefix}.id must be a simple identifier matching ^[A-Za-z][A-Za-z0-9_-]{{0,31}}$"
            )
        elif bid in seen_ids:
            errors.append(f"{prefix}.id {bid!r} is duplicated")
        else:
            seen_ids.add(bid)

        bfile = item.get("file")
        if bfile != approved_file:
            errors.append(
                f"{prefix}.file {bfile!r} is outside approved target file {approved_file!r}"
            )

        breg = item.get("region")
        if not isinstance(breg, str) or breg not in approved_regions:
            errors.append(
                f"{prefix}.region {breg!r} is not an approved region ({sorted(approved_regions)})"
            )

        btext = item.get("brief")
        if not isinstance(btext, str) or not btext.strip():
            errors.append(f"{prefix}.brief must be a non-empty string")
        else:
            if len(btext) > MAX_BRIEF_TEXT_CHARS:
                errors.append(
                    f"{prefix}.brief is {len(btext)} chars (max {MAX_BRIEF_TEXT_CHARS})"
                )
            errors.extend(_check_text_authorship(f"{prefix}.brief", btext, source_text))
            hier_entries.append((f"change {bid or idx}", btext))

        bcond = item.get("completion_condition")
        if not isinstance(bcond, str) or not bcond.strip():
            errors.append(f"{prefix}.completion_condition must be a non-empty string")
        else:
            if len(bcond) > MAX_COMPLETION_CHARS:
                errors.append(
                    f"{prefix}.completion_condition is {len(bcond)} chars (max {MAX_COMPLETION_CHARS})"
                )
            errors.extend(
                _check_text_authorship(f"{prefix}.completion_condition", bcond, source_text)
            )
            hier_entries.append((f"completion {bid or idx}", bcond))

        bcontracts = item.get("contracts")
        if bcontracts is not None:
            if not isinstance(bcontracts, list) or not all(
                isinstance(c, str) and c.strip() for c in bcontracts
            ):
                errors.append(f"{prefix}.contracts must be a list of non-empty strings")
            else:
                unknown_c = [c for c in bcontracts if c not in known_contracts]
                if unknown_c:
                    errors.append(
                        f"{prefix}.contracts references unknown contract(s): {', '.join(unknown_c)}"
                    )

        # Ensure rendered corrective brief fits Blueprint's existing BODY_LIMIT.
        if (
            isinstance(bid, str)
            and isinstance(breg, str)
            and breg in approved_regions
            and isinstance(btext, str)
            and isinstance(bcond, str)
        ):
            rendered = format_corrective_brief_text(
                state, item, frozen_contracts=frozen_contracts
            )
            if len(rendered) > hierarchy.BODY_LIMIT:
                errors.append(
                    f"{prefix} rendered brief is {len(rendered)} chars (max {hierarchy.BODY_LIMIT})"
                )

    if hier_entries:
        for severity, _category, msg in finished_code.hierarchical_findings(
            hier_entries, known=source_text
        ):
            if severity == "reject" and msg not in errors:
                errors.append(f"authorship rejected ({msg})")

    return errors


def format_corrective_brief_text(
    state: dict[str, Any],
    item: dict[str, Any],
    *,
    frozen_contracts: dict[str, str] | None = None,
) -> str:
    """Render one bounded corrective brief with deterministic shared/frozen contracts and current region span."""
    packet = state["packet"]
    file_path = packet["file"]
    region = item["region"]
    start, end = state["regions"][region]
    span_text = (
        hierarchy.format_span(start, end)
        if end < start
        else f"lines {start} through {end}"
    )
    parts = [
        f"EM corrective brief {item['id']} for {file_path}:",
        f"Target region: {region} ({span_text}).",
        f"Behavioural correction: {item['brief'].strip()}",
        f"Completion condition: {item['completion_condition'].strip()}",
    ]
    shared = packet.get("shared") or {}
    refs = item.get("contracts") or []
    if refs:
        available = dict(frozen_contracts or {})
        if frozen_contracts is None and any(c not in shared for c in refs):
            available.update(hierarchy.load_frozen_contracts())
        available.update(shared)
        resolved_lines = [f"- {cname}: {available[cname]}" for cname in refs if cname in available]
        if resolved_lines:
            parts.append("Shared contracts:")
            parts.extend(resolved_lines)
    parts.append(
        "Edit ONLY inside the assigned region. Preserve existing architecture and contracts. "
        "If this behavioural requirement is already satisfied in the current source, reply with === NO CHANGES ===."
    )
    return "\n".join(parts)


def start_corrective_plan(state_path: Path, diagnosis: dict[str, Any]) -> dict[str, Any]:
    """Transition state into EM-directed corrective coding and increment EM intervention counter."""
    state = load_state(state_path)
    state["em_interventions"] = int(state.get("em_interventions") or 0) + 1
    state["stage"] = "corrective"
    state["corrective_plan"] = copy.deepcopy(diagnosis)
    state["corrective_index"] = 0
    state["corrective_results"] = []
    history = list(state.get("recovery_history") or [])
    history.append(
        {
            "intervention": state["em_interventions"],
            "verdict": diagnosis.get("verdict", ""),
            "reason": diagnosis.get("reason", "")[:400],
            "briefs_issued": len(diagnosis.get("corrective_briefs") or []),
            "outcome": "in_progress",
        }
    )
    state["recovery_history"] = history
    save_state(state_path, state)
    return state


def mark_tpm_escalated(
    state_path: Path,
    outcome: str,
    *,
    diagnosis: dict[str, Any] | None = None,
    count_intervention: bool = False,
) -> dict[str, Any]:
    """Record terminal TPM escalation in hierarchy state without losing recovery evidence."""
    state = load_state(state_path)
    if count_intervention:
        state["em_interventions"] = int(state.get("em_interventions") or 0) + 1
    state["stage"] = "tpm_escalated"
    if diagnosis is not None:
        state["corrective_plan"] = copy.deepcopy(diagnosis)
    history = list(state.get("recovery_history") or [])
    if history and history[-1].get("outcome") == "in_progress":
        history[-1]["outcome"] = outcome
    else:
        history.append(
            {
                "intervention": int(state.get("em_interventions") or 0),
                "verdict": (diagnosis or {}).get("verdict", ""),
                "reason": (diagnosis or {}).get("reason", "")[:400],
                "briefs_issued": len((diagnosis or {}).get("corrective_briefs") or []),
                "outcome": outcome,
            }
        )
    state["recovery_history"] = history
    save_state(state_path, state)
    return state


def record_environment_verdict(state_path: Path) -> int:
    """Count an EM transient_or_environmental verdict for this task and return the count.

    The verdict halts for the operator and spends no EM intervention, so an
    operator re-run can recover after a real environment repair. Counting it
    stops a second such verdict on the same task from halting again with a
    fresh EM consult each time (D2 audit): the caller escalates to the TPM."""
    state = load_state(state_path)
    state["environment_verdicts"] = int(state.get("environment_verdicts") or 0) + 1
    save_state(state_path, state)
    return int(state["environment_verdicts"])


def mark_recovery_succeeded(state_path: Path) -> None:
    """Mark an in-progress EM recovery as succeeded once whole-file acceptance passes."""
    if not state_path.is_file():
        return
    state = load_state(state_path)
    history = list(state.get("recovery_history") or [])
    if history and history[-1].get("outcome") == "in_progress":
        history[-1]["outcome"] = "succeeded"
        state["recovery_history"] = history
        save_state(state_path, state)


def record_corrective_failure(state_path: Path, reason: str, attempt: int = 0) -> None:
    """Record a failed corrective brief attempt in state for telemetry and escalation bundles."""
    if not state_path.is_file():
        return
    state = load_state(state_path)
    plan = state.get("corrective_plan") or {}
    briefs = plan.get("corrective_briefs") or []
    idx = int(state.get("corrective_index") or 0)
    if 0 <= idx < len(briefs):
        item = briefs[idx]
        results = list(state.get("corrective_results") or [])
        results.append(
            {
                "id": item["id"],
                "region": item["region"],
                "status": "failed",
                "attempt": attempt,
                "error": reason[:300],
            }
        )
        state["corrective_results"] = results
        save_state(state_path, state)


def check_corrective_edit(
    state_path: Path,
    file: str,
    *,
    before_bytes: bytes | None = None,
    attempt: int = 0,
) -> str:
    """Validate a corrective coder edit against its assigned region and checkpoint .next.

    Returns 'more' when additional corrective briefs remain, or 'final' when
    the last corrective brief finished and whole-file acceptance should run.
    Legitimate === NO CHANGES === (current == before) is allowed and recorded
    as 'no_changes' without bypassing final whole-file acceptance.
    """
    state = load_state(state_path)
    hierarchy.require(stage_of(state) == "corrective", "task is not in corrective stage")
    packet = state["packet"]
    hierarchy.require(packet["file"] == file, "task file mismatch")
    briefs = (state.get("corrective_plan") or {}).get("corrective_briefs") or []
    idx = int(state.get("corrective_index") or 0)
    hierarchy.require(0 <= idx < len(briefs), "corrective brief index out of range")
    item = briefs[idx]
    region = item["region"]

    hierarchy.read_source(file)
    current = Path(file).read_bytes()
    if before_bytes is None:
        before_bytes = subprocess.check_output(["git", "show", f"HEAD:{file}"])
    hierarchy.require(
        hierarchy.digest(before_bytes) == state["sha"],
        "committed source changed since last checkpoint",
    )

    results = list(state.get("corrective_results") or [])
    if current == before_bytes:
        results.append(
            {
                "id": item["id"],
                "region": region,
                "status": "no_changes",
                "attempt": attempt,
            }
        )
    else:
        lines = before_bytes.splitlines(keepends=True)
        # Validate edit strictly inside this corrective brief's assigned region.
        target_only = {region: list(state["regions"][region])}
        updated_target = hierarchy.apply_region_bounds(
            lines, current.splitlines(keepends=True), target_only
        )
        old_start, old_end = state["regions"][region]
        new_start, new_end = updated_target[region]
        shift = len(current.splitlines(keepends=True)) - len(lines)
        new_regions = {k: [int(v[0]), int(v[1])] for k, v in state["regions"].items()}
        new_regions[region] = [new_start, new_end]
        for rname, bounds in new_regions.items():
            if rname == region:
                continue
            if bounds[0] > old_end:
                bounds[0] += shift
            if bounds[1] >= old_end:
                bounds[1] += shift
        state["regions"] = new_regions
        state["sha"] = hierarchy.digest(current)
        touched = set(state.get("corrective_touched_regions") or [])
        touched.add(region)
        state["corrective_touched_regions"] = sorted(touched)
        results.append(
            {
                "id": item["id"],
                "region": region,
                "status": "applied",
                "attempt": attempt,
            }
        )

    state["corrective_results"] = results
    next_idx = idx + 1
    state["corrective_index"] = next_idx
    final = next_idx >= len(briefs)
    if final:
        groups = hierarchy.compile_groups(packet, state["reply"])
        all_groups_done = bool(state.get("attempted")) and int(state.get("index") or 0) == len(groups) - 1
        if all_groups_done:
            state["stage"] = "acceptance"
            state["attempted"] = True
        else:
            state["stage"] = "coding"
        save_state(state_path.with_suffix(".next"), state)
        return "final" if all_groups_done else "more"
    save_state(state_path.with_suffix(".next"), state)
    return "more"


def format_recovery_summary(state_path: Path) -> str:
    """Format a concise markdown summary of EM recovery activity for TPM escalation."""
    if not state_path.is_file():
        return ""
    state = load_state(state_path)
    interventions = int(state.get("em_interventions") or 0)
    history = state.get("recovery_history") or []
    results = state.get("corrective_results") or []
    plan = state.get("corrective_plan") or {}
    if not interventions and not history and not results:
        return ""
    lines = [
        "### Hierarchical EM recovery summary",
        f"- Stage: `{stage_of(state)}`",
        f"- EM interventions used: {interventions}/{max_em_interventions()}",
    ]
    if plan.get("verdict"):
        lines.append(f"- Last EM verdict: `{plan['verdict']}` — {plan.get('reason', '')}")
    if results:
        applied = sum(1 for r in results if r.get("status") == "applied")
        no_ch = sum(1 for r in results if r.get("status") == "no_changes")
        failed = sum(1 for r in results if r.get("status") == "failed")
        lines.append(
            f"- Corrective briefs: {len(plan.get('corrective_briefs') or [])} issued, "
            f"{applied} applied, {no_ch} no_changes, {failed} failed"
        )
        for r in results:
            err = f" ({r['error']})" if r.get("error") else ""
            lines.append(f"  - `{r['id']}` [{r['region']}]: {r['status']}{err}")
    return "\n".join(lines) + "\n"


def _cli(argv: list[str]) -> int:
    if not argv:
        raise ValueError(
            "usage: hierarchy_recovery.py <stage|can-intervene|build-prompt|validate|start|brief|check|record-failure|mark-escalated|record-environment|mark-succeeded|summary> ..."
        )
    cmd, *args = argv
    if cmd == "stage":
        print(stage_of(load_state(Path(args[0]))))
        return 0
    if cmd == "can-intervene":
        state = load_state(Path(args[0]))
        return 0 if can_intervene(state) else 1
    if cmd == "build-prompt":
        state = load_state(Path(args[0]))
        source_file = Path(args[1])
        evidence_file = Path(args[2])
        diff_file = Path(args[3]) if len(args) > 3 and args[3] != "-" else None
        excerpts_file = Path(args[4]) if len(args) > 4 and args[4] != "-" else None
        verrs_file = Path(args[5]) if len(args) > 5 and args[5] != "-" else None
        prompt_json = os.environ.get("SWBP_EM_PROMPT_JSON", "1") != "0"
        text = build_em_prompt(
            state,
            source_file.read_text(errors="replace"),
            evidence_file.read_text(errors="replace") if evidence_file.is_file() else "",
            last_diff=diff_file.read_text(errors="replace") if diff_file and diff_file.is_file() else "",
            test_excerpts=excerpts_file.read_text(errors="replace") if excerpts_file and excerpts_file.is_file() else "",
            prompt_json=prompt_json,
            validator_errors=verrs_file.read_text(errors="replace") if verrs_file and verrs_file.is_file() else "",
        )
        sys.stdout.write(text)
        return 0
    if cmd == "validate":
        diag_path, state_path, source_path = Path(args[0]), Path(args[1]), Path(args[2])
        try:
            diag = json.loads(diag_path.read_text())
        except (OSError, ValueError) as exc:
            print(f"invalid JSON: {exc}", file=sys.stderr)
            return 1
        state = load_state(state_path)
        frozen = hierarchy.load_frozen_contracts()
        errs = validate_corrective_plan(
            diag, state, source_path.read_text(errors="replace"), frozen_contracts=frozen
        )
        if errs:
            for e in errs:
                print(e, file=sys.stderr)
            return 1
        print(diag["verdict"])
        return 0
    if cmd == "start":
        state_path, diag_path = Path(args[0]), Path(args[1])
        diag = json.loads(diag_path.read_text())
        start_corrective_plan(state_path, diag)
        return 0
    if cmd == "brief":
        state_path, file_path = Path(args[0]), args[1]
        state = load_state(state_path)
        hierarchy.require(stage_of(state) == "corrective", "not in corrective stage")
        hierarchy.require(state["packet"]["file"] == file_path, "task file mismatch")
        hierarchy.read_source(file_path)
        current = Path(file_path).read_bytes()
        hierarchy.require(
            hierarchy.digest(current) == state["sha"], "source changed since last checkpoint"
        )
        briefs = state["corrective_plan"]["corrective_briefs"]
        idx = int(state["corrective_index"])
        frozen = hierarchy.load_frozen_contracts()
        print(format_corrective_brief_text(state, briefs[idx], frozen_contracts=frozen))
        return 0
    if cmd == "check":
        state_path, file_path = Path(args[0]), args[1]
        attempt = int(args[2]) if len(args) > 2 and args[2].isdigit() else 0
        print(check_corrective_edit(state_path, file_path, attempt=attempt))
        return 0
    if cmd == "record-failure":
        state_path, reason = Path(args[0]), args[1]
        attempt = int(args[2]) if len(args) > 2 and args[2].isdigit() else 0
        record_corrective_failure(state_path, reason, attempt=attempt)
        return 0
    if cmd == "mark-escalated":
        state_path, outcome = Path(args[0]), args[1]
        diag = json.loads(Path(args[2]).read_text()) if len(args) > 2 and args[2] != "-" and Path(args[2]).is_file() else None
        count = len(args) > 3 and args[3] == "1"
        mark_tpm_escalated(state_path, outcome, diagnosis=diag, count_intervention=count)
        return 0
    if cmd == "record-environment":
        print(record_environment_verdict(Path(args[0])))
        return 0
    if cmd == "mark-succeeded":
        mark_recovery_succeeded(Path(args[0]))
        return 0
    if cmd == "summary":
        sys.stdout.write(format_recovery_summary(Path(args[0])))
        return 0
    raise ValueError(f"unknown subcommand: {cmd}")


if __name__ == "__main__":
    try:
        raise SystemExit(_cli(sys.argv[1:]))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"hierarchy-recovery rejected: {exc}")
