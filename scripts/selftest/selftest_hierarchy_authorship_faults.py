"""D2 deliberate-fault tests: Python implementation code supplied by the TPM or EM.

The hierarchical authorship gate (finished_code.hierarchical_findings) rejects
a single JavaScript declaration or guard, but let a short Python body through:
two lines set out as code stay under BLOCK_LIMIT, and Python has no `const`
or `let` for the declaration check to see. The same gate guards the TPM
inventory, EM corrective briefs and L4 TPM guidance, so each is tested here,
with controls that must keep passing.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import finished_code  # noqa: E402
import hierarchy as h  # noqa: E402
import hierarchy_recovery as hr  # noqa: E402
import role_failure_log  # noqa: E402
import selftest_hierarchy_escalation as esc  # noqa: E402

PYTHON_BODIES = {
    "fenced": "Use this:\n```python\ntotal = sum(i.price for i in items)\nreturn round(total, 2)\n```",
    "indented": "Change compute_total so that:\n    total = sum(i.price for i in items)\n    return round(total, 2)",
    "backticks": "In compute_total use `total = sum(i.price for i in items)` and then `return round(total, 2)`.",
    "single_return": "```\nreturn x + BASE\n```",
}

ALLOWED = {
    "behaviour": "compute_total(items) returns the sum of item prices rounded to two decimals; an empty list returns 0.",
    "signature": "Add `def compute_total(items: list[Item]) -> float` that returns the rounded sum.",
    "invariant": "Keep the invariant `total = subtotal + tax` for every order.",
    "example": "Example: `compute_total([Item('a', 2)])` returns `2.0`.",
    "example_fence": "Example of use:\n```\nresult = parse(raw_text)\n```",
    "dataclass": "```python\n@dataclass\nclass Item:\n    id: str\n    qty: int = 0\n    tags: list[str] = field(default_factory=list)\n```",
    "ts_shape": "```ts\ninterface Item {\n  id: string;\n  qty: number;\n}\n```",
    "constant": "```python\nMAX_ITEMS = 20\n```",
}


def rejects(text: str, known: str = "") -> bool:
    return any(sev == "reject" for sev, _cat, _msg in finished_code.hierarchical_findings([("change c1", text)], known))


@pytest.mark.parametrize("name", sorted(PYTHON_BODIES))
def test_python_body_is_rejected(name):
    assert rejects(PYTHON_BODIES[name]), name


@pytest.mark.parametrize("name", sorted(ALLOWED))
def test_contracts_examples_and_invariants_still_pass(name):
    assert not rejects(ALLOWED[name]), name


def test_lines_the_file_already_holds_are_anchors_not_code():
    known = "def f(items):\n    total = sum(i.price for i in items)\n    return total\n"
    text = "After `total = sum(i.price for i in items)` and `return total`, round once."
    assert not rejects(text, known)


def test_tpm_inventory_with_python_body_is_rejected():
    packet = dict(
        file="src/cart.py",
        sha256=h.digest(b"def compute_total(items):\n    return 0\n"),
        chunk="cart",
        ac=[1],
        regions={"total": [1, 2]},
        changes=[dict(id="sum", region="total", phase=1, after=[], ac=[1],
                      instruction="Make compute_total add up prices:\n```python\n"
                                  "total = sum(i.price for i in items)\nreturn round(total, 2)\n```")],
    )
    details = list(h.authorship_details(packet))
    assert any(sev == "reject" for sev, _cat, _msg in details), details


def test_em_corrective_brief_with_python_body_is_rejected_before_it_runs():
    state = esc._sample_state(esc.SAMPLE_SOURCE)
    plan = {
        "verdict": "coder_error",
        "reason": "The worker ignores the tracked active count and returns only the input argument.",
        "code_quote": "total = x",
        "incomplete_obligations": ["compute"],
        "corrective_briefs": [{
            "id": "CB1",
            "file": "src/demo.py",
            "region": "worker",
            "brief": "Use the count:\n```python\nactive = COUNT + 1\nreturn {'ok': True, 'value': x + active}\n```",
            "completion_condition": "run combines the input argument with the tracked active count.",
        }],
    }
    errs = hr.validate_corrective_plan(plan, state, esc.SAMPLE_SOURCE)
    assert any("authorship" in e or "supplied" in e for e in errs), errs

    in_condition = copy.deepcopy(plan)
    in_condition["corrective_briefs"][0]["brief"] = "Include the tracked active count in the returned value."
    in_condition["corrective_briefs"][0]["completion_condition"] = (
        "Done when `total = x + COUNT` and `return total` are in run."
    )
    errs = hr.validate_corrective_plan(in_condition, state, esc.SAMPLE_SOURCE)
    assert any("authorship" in e or "supplied" in e for e in errs), errs

    clean = copy.deepcopy(plan)
    clean["corrective_briefs"][0]["brief"] = "Include the tracked active count in the returned value."
    assert hr.validate_corrective_plan(clean, state, esc.SAMPLE_SOURCE) == []


def test_l4_tpm_guidance_with_python_body_is_rejected(tmp_path):
    payload = {
        "escalation_id": "E1",
        "assistance_level": "L4",
        "failure_origin": "CODER_LIMITATION",
        "resolution_action": "Clarify how the cart total is computed.",
        "guidance": "Compute it as:\n```python\ntotal = sum(i.price for i in items)\nreturn round(total, 2)\n```",
        "explanation": "The coder summed quantities instead of prices.",
    }
    errs = role_failure_log.enforce_tpm_assistance_boundary(tmp_path, payload, target_file="src/cart.py")
    assert any("L4" in e and "implementation code" in e for e in errs), errs

    payload["guidance"] = "The total is the sum of item prices, rounded to two decimals once at the end."
    assert role_failure_log.enforce_tpm_assistance_boundary(tmp_path, payload, target_file="src/cart.py") == []
