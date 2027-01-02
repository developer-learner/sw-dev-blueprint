#!/usr/bin/env python3
"""Standardized failure classification shared by summaries and escalations (#14).

Categories:
  - coding:         edit-block mismatch, reply-format error, lint/type/swallowed-error
  - specification:  spec defect, plan-gate rejection, brief/contract/test wrong, drift
  - infrastructure: sandbox/container, timeout, disk/permission/git, transient/load-only
  - model:          endpoint unreachable, HTTP error, empty/reasoning-only/truncated reply
  - test:           pytest failure, assertion failure, collection error, regression
  - role:           one role did another's work without the CEO's recorded yes
  - unknown:        insufficient evidence (never auto-blame)
"""
from __future__ import annotations

import argparse
import json
import re
import sys

VALID_CATEGORIES = (
    "coding",
    "specification",
    "infrastructure",
    "model",
    "test",
    "role",
    "unknown",
)

# Exact escalation/gate tokens -> (category, short reason)
_KIND_MAP: dict[str, tuple[str, str]] = {
    # coding
    "edit-block": ("coding", "edit-block mismatch or applier rejection"),
    "applier": ("coding", "edit-block applier rejected patch"),
    "reply-format": ("coding", "coder reply missing required format/sentinels"),
    "lint": ("coding", "generated code failed lint check"),
    "mypy": ("coding", "generated code failed type check"),
    "swallowed-error": ("coding", "swallowed exception detected in generated code"),
    "syntax": ("coding", "syntax error in generated code"),
    "coder_error": ("coding", "EM found the fault in the generated code, not in the brief"),
    # specification
    "spec-defect": ("specification", "plan gate repeatedly rejected specification"),
    "spec-wrong": ("specification", "EM diagnosed contract or test defect"),
    "spec-drift": ("specification", "frozen suite drifted from specification"),
    "repeated-failure": ("specification", "the same failure returned after a revised brief"),
    "repair-strategy": ("specification", "repeated failure requires TPM repair strategy"),
    "plan-validator": ("specification", "plan rejected by validation gate"),
    "brief_wrong": ("specification", "EM diagnosed defect in task brief"),
    "contract_or_test_wrong": ("specification", "EM diagnosed contract or test defect"),
    "decomposition_wrong": ("specification", "EM diagnosed task decomposition defect"),
    # nobody is blamed without evidence (D-332)
    "insufficient_evidence": ("unknown", "the evidence does not show the cause"),
    "insufficient-evidence": ("unknown", "the evidence does not show the cause"),
    # infrastructure
    "transient_or_environmental": ("infrastructure", "transient or environmental failure"),
    "recurring-flake": ("infrastructure", "recurring flaky test across runs"),
    "load-only-flake": ("infrastructure", "test failed only under full-suite load"),
    "sandbox": ("infrastructure", "sandbox or container runtime failure"),
    "timeout": ("infrastructure", "execution exceeded timeout"),
    # model
    "invalid-diagnosis": ("model", "EM diagnosis failed schema validation"),
    "llm-unreachable": ("model", "model endpoint unreachable"),
    "llm-http-error": ("model", "model endpoint returned HTTP error"),
    "empty-content": ("model", "model returned empty content"),
    "reasoning-only": ("model", "model returned reasoning without content"),
    "seat-mismatch": ("model", "served model did not match configured seat"),
    "truncated": ("model", "model reply truncated at output token budget"),
    # test
    "test-verdict": ("test", "frozen test suite verdict failed"),
    "pytest-failure": ("test", "pytest reported failing test(s)"),
    "regression": ("test", "regression detected in test suite"),
}

_EVIDENCE_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    # Model / endpoint errors (check before generic timeout/error patterns)
    (re.compile(r"llm-call FAIL: (?:cannot reach|no answer from|the model server dropped|the server at \S+ did not answer)|connection refused|model server running|no LLM reachable", re.I),
     "model", "model endpoint unreachable"),
    (re.compile(r"llm-call FAIL: HTTP \d+|unconstrained retry also rejected", re.I),
     "model", "model endpoint returned HTTP error"),
    (re.compile(r"llm-call FAIL: seat mismatch", re.I),
     "model", "served model did not match configured seat"),
    (re.compile(r"llm-call FAIL:.*reasoning but no content", re.I),
     "model", "model returned reasoning without content"),
    (re.compile(r"llm-call FAIL: empty content|only a <think> block", re.I),
     "model", "model returned empty content"),
    (re.compile(r"finish_reason=length", re.I),
     "model", "model reply truncated at output token budget"),
    (re.compile(r"schema[_ -]invalid|invalid diagnosis|failed json", re.I),
     "model", "model output failed schema validation"),
    (re.compile(r"module contract \(D-238\)", re.I),
     "coding", "generated code does not export what the architecture promises"),
    (re.compile(r"JavaScript check \(D-290\)|module contract \(D-238\)", re.I),
     "coding", "a generated file does not parse, link or export what it must"),
    (re.compile(r"prototype fidelity \(D-342\)|differ from their CEO-approved prototype", re.I),
     "coding", "a generated file differs from the CEO-approved prototype it must keep"),
    # Coding / applier / static checks
    (re.compile(r"apply-edit-blocks|SEARCH/REPLACE|anchor (?:not found|matched \d+|mismatch)|edit[- ]block", re.I),
     "coding", "edit-block mismatch or applier rejection"),
    (re.compile(r"reply[- ]format|missing sentinel|no sentinel", re.I),
     "coding", "coder reply missing required format/sentinels"),
    (re.compile(r"swallowed[- ]error|bare except|silent swallow", re.I),
     "coding", "swallowed exception detected in generated code"),
    (re.compile(r"\bmypy\b|type error|incompatible type", re.I),
     "coding", "generated code failed type check"),
    (re.compile(r"\bruff\b|\bflake8\b|lint failed", re.I),
     "coding", "generated code failed lint check"),
    # Specification
    (re.compile(r"=== SPEC PROBLEM:|contract_or_test_wrong|spec[- ]defect|spec[- ]drift", re.I),
     "specification", "specification or contract defect signaled"),
    (re.compile(r"plan gate rejected|validate-plan|brief_wrong|decomposition_wrong", re.I),
     "specification", "plan or brief failed specification gate"),
    # Infrastructure
    (re.compile(r"\bpodman\b|\bsandbox\b|container (?:failed|exited|timeout)|no space left on device|permission denied", re.I),
     "infrastructure", "sandbox, container, or host environment failure"),
    (re.compile(r"timed? ?out|SANDBOX_TIMEOUT|AGENT_TIMEOUT|deadline exceeded", re.I),
     "infrastructure", "execution exceeded timeout"),
    (re.compile(r"transient_or_environmental|transient/environmental|only in the full run|load[- ]only|TargetClosedError|recurring[- ]flake", re.I),
     "infrastructure", "transient, load-only, or environmental failure"),
    # Test
    (re.compile(r"mapped tests failing|smoke_check failed|\bpytest\b|AssertionError|FAILED tests/|test[- ]verdict|\d+ failed", re.I),
     "test", "frozen test suite failure"),
]

# What the run itself says when it stops (D-288). Only for a stop message: the
# same words inside a test's output or a coder's reply mean something else.
_STOP_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"needs the CEO's approval \(D-319\b", re.I),
     "role", "one role did another's work without a recorded approval"),
    (re.compile(r"adherence audit did not finish", re.I),
     "infrastructure", "the audit could not judge the milestone"),
    (re.compile(r"coder call failed:.*a machine fault, not counted", re.I | re.S),
     "model", "the model server gave no reply"),
    (re.compile(r"a machine fault, not counted", re.I),
     "infrastructure", "the test container could not run"),
    (re.compile(r"LLM smoke test failed|LM Studio drift|EM call failed|EM returned invalid JSON"
                r"|EM diagnosis for \S+ still invalid|EM context exceeded", re.I),
     "model", "model call failed or returned an unusable reply"),
    (re.compile(r"needs? (?:the )?TPM review|requires TPM review|no frozen TPM spec|incoming is populated"
                r"|spec version|frozen spec v|delta baseline|preserve delta scope|affected tasks across"
                r"|verbatim brief exceeds|plan invalid after|plan invalidated|rejected (?:plan|subtree)|mypy target|must be a relative directory"
                r"|hierarchical (?:edits conflict|parent without current inventory)"
                r"|hierarchy (?:needs a complete mechanical plan|planning failed)", re.I),
     "specification", "the frozen spec or plan stopped the run"),
    (re.compile(r"lane/integrity gate failed|unsafe coder destination", re.I),
     "coding", "a model wrote outside its lane"),
    (re.compile(r"must run inside the Linux dev VM|runs only through the builder|^unknown argument"
                r"|already running|is starting|state lock|must be a (?:non-negative|positive) integer"
                r"|python3 (?:required|json)|git required|(?:missing|not found)(?: or not executable)?$"
                r"|git identity missing|core\.hooksPath|working tree not clean|VERSION missing"
                r"|ruff not found|SANDBOX must be 1|unsafe pytest cache|fingerprint"
                r"|cannot (?:assemble|build|checkpoint|compare|compute|inspect|read|recheck|record|undo|verify)"
                r"|could not (?:snapshot|assemble|be (?:read|recorded|restored|snapshotted))|ledger returned invalid"
                r"|budget measurement failed|unverified|missing repair receipt|setting rejected|tooling error"
                r"|CI is RED|output changed during acceptance|unexpected blocked green check|uncommitted repair", re.I | re.M),
     "infrastructure", "the machine, checkout or builder state stopped the run"),
    (re.compile(r"over budget at|killed|exit (?:130|137|143) ", re.I),
     "infrastructure", "the run was cut short"),
]


def classify(
    kind: str = "",
    evidence: str = "",
    gate: str = "",
    finish_reason: str = "",
    verdict: str = "",
    stop: bool = False,
) -> dict[str, str]:
    """Return a standardized classification without guessing when inconclusive."""
    for token in (verdict, gate, kind):
        key = token.strip().lower()
        if key in _KIND_MAP:
            category, reason = _KIND_MAP[key]
            return {
                "category": category,
                "reason": reason,
                "signal": f"token:{key}",
            }

    if finish_reason.strip().lower() == "length":
        return {
            "category": "model",
            "reason": "model reply truncated at output token budget",
            "signal": "finish_reason:length",
        }

    text = "\n".join(part for part in (evidence, kind, gate, verdict) if part).strip()
    if text:
        for pattern, category, reason in (_STOP_PATTERNS if stop else []) + _EVIDENCE_PATTERNS:
            if pattern.search(text):
                return {
                    "category": category,
                    "reason": reason,
                    "signal": "evidence_pattern",
                }

    return {
        "category": "unknown",
        "reason": "insufficient evidence to classify failure",
        "signal": "none",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", default="", help="escalation or event kind")
    parser.add_argument("--gate", default="", help="gate name that rejected")
    parser.add_argument("--verdict", default="", help="EM diagnosis verdict")
    parser.add_argument("--finish-reason", default="", help="LLM finish_reason")
    parser.add_argument("--evidence", default="", help="failure evidence text")
    parser.add_argument("--stop", action="store_true", help="the evidence is the run's own stop message")
    parser.add_argument("--json", action="store_true", help="emit JSON object")
    parser.add_argument(
        "--category-only", action="store_true", help="emit only category name"
    )
    args = parser.parse_args(argv)

    result = classify(
        kind=args.kind,
        evidence=args.evidence,
        gate=args.gate,
        finish_reason=args.finish_reason,
        verdict=args.verdict,
        stop=args.stop,
    )
    if args.json:
        sys.stdout.write(json.dumps(result) + "\n")
    elif args.category_only:
        sys.stdout.write(result["category"] + "\n")
    else:
        sys.stdout.write(f"{result['category']} — {result['reason']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
