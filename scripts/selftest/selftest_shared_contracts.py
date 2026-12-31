"""Frozen contract transport and the authorship boundary for bounded plans."""

from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import hierarchy as h  # noqa: E402


def packet():
    return dict(
        file="src/a.js",
        sha256=h.digest(b"// begin\n// end\n"),
        chunk="chat",
        ac=[1],
        regions={"status": [1, 2]},
        changes=[
            dict(
                id="display",
                region="status",
                phase=1,
                after=[],
                ac=[1],
                instruction="Show the active thread's current state.",
                uses=["state"],
            ),
            dict(
                id="cancel",
                region="status",
                phase=1,
                after=[],
                ac=[1],
                instruction="Cancel only the displayed thread.",
                uses=["stop", "state"],
            ),
        ],
    )


def test_contract_resolution_and_group_budget():
    contracts = {
        "state": "ThreadState { id: string, active: boolean }",
        "stop": "stop(id: string): void",
        "unrelated": "Private",
    }
    p = h.resolve(packet(), contracts)
    assert not list(h.authorship_findings(p))
    assert "unrelated" not in p["shared"]
    brief = h.compile_groups(p, h.deterministic_schedule(p))[0][1]
    assert brief.count(contracts["state"]) == 1 and contracts["stop"] in brief
    split = h.compile_groups(p, {"groups": [["display"], ["cancel"]]})
    assert contracts["stop"] not in split[0][1] and contracts["state"] in split[0][1]
    assert contracts["stop"] in h.repair_brief(
        p, p["regions"], "a\nb", "src/a.js:1: issue"
    )
    p["shared"]["state"] = "A" * 1220
    p["changes"][0]["instruction"] = "I" * 800
    p["changes"][1]["instruction"] = "J" * 800
    assert h.deterministic_schedule(p) == {"groups": [["display"], ["cancel"]]}
    with pytest.raises(ValueError, match="budget"):
        h.compile_groups(p, {"groups": [["display", "cancel"]]})


def test_contract_identity():
    with pytest.raises(ValueError, match="unknown contract"):
        h.resolve(packet(), {"state": "schema"})
    assert h.label(h.resolve(packet(), {"state": "v1", "stop": "stop()"})) != h.label(
        h.resolve(packet(), {"state": "v2", "stop": "stop()"})
    )


@pytest.mark.parametrize(
    "text",
    [
        "Use `if (active) return;` here.",
        "Declare const controller = new AbortController();",
        "Set button.textContent = 'Send';",
        "def work(x):\n    return x + 1",
        "diff --git a/src/a.js b/src/a.js",
        "<<<<<<< SEARCH\nold\n=======\nnew\n>>>>>>> REPLACE",
    ],
)
def test_implementation_is_rejected_in_either_channel(text):
    p = h.resolve(packet(), {"state": text, "stop": "stop(id)"})
    p["changes"][0]["instruction"] = text
    assert [k for k, _ in h.authorship_findings(p)] == ["reject", "reject"]


def test_real_preflight_and_prepare(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("src").mkdir()
    Path("src/a.js").write_text("// begin\n// end\n")
    p = packet()
    shared = {
        "state": "ThreadState { active: boolean }",
        "stop": "stop(id: string): void",
    }
    p["changes"][0]["instruction"] = (
        "First check availability, then display status, then refresh."
    )
    delta = h.render(dict(packets=[p], contracts=shared))
    assert delta.count(shared["state"]) == 1
    staged = Path("in")
    staged.mkdir()

    def preflight(text):
        (staged / "ERD-DELTA.md").write_text(text)
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "validate-plan.py"),
                "--check-finished-code",
                str(staged),
            ],
            capture_output=True,
            text=True,
        )

    good = preflight(delta)
    assert good.returncode == 0 and "TPM review" in good.stderr, good.stderr
    assert preflight(delta.replace("active: boolean", "active: string")).returncode != 0
    shared["state"] = "const state = {};"
    bad = h.resolve(p, shared)
    delta = delta.replace(h.label(next(h.inventories(delta))), h.label(bad)).replace(
        "ThreadState { active: boolean }", shared["state"]
    )
    result = preflight(delta)
    assert result.returncode != 0 and "contract state" in result.stderr, result.stderr
    with pytest.raises(ValueError, match="contract state"):
        h.prepare(
            delta,
            dict(tasks=[dict(id="T1", file=p["file"], brief=h.label(bad))]),
            "1",
            "10",
        )
    assert not h.STATE.exists()
