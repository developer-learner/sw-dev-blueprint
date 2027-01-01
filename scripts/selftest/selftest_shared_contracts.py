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


def test_reuses_frozen_contracts_and_auto_injects_module_exports(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("src").mkdir()
    Path("src/a.js").write_text("// begin\n// end\n")
    Path("scripts/.approved").mkdir(parents=True)
    Path("scripts/.approved/contracts.json").write_text(
        '{"schemas":[{"id":"schema:ThreadState","fields":{"active":"boolean"}}],'
        '"ui":[{"id":"ui:unused","testid":"unused-btn"}],'
        '"modules":{"src/a.js":{"exports":["render","cancel"]}}}'
    )
    p = packet()
    p["changes"][0]["uses"] = ["schema:ThreadState"]
    p["changes"][1]["uses"] = ["stop"]
    delta = h.render(dict(packets=[p], contracts={"stop": "stop(id: string): void"}))
    resolved = next(h.inventories(delta))
    assert "schema:ThreadState" in resolved["shared"]
    assert "module:src/a.js" in resolved["shared"]
    assert "ui:unused" not in resolved["shared"]
    brief = h.compile_groups(resolved, h.deterministic_schedule(resolved))[0][1]
    assert "Contract module:src/a.js: exports: render, cancel" in brief
    assert "Contract schema:ThreadState:" in brief
    assert "Contract stop: stop(id: string): void" in brief


def test_source_anchors_and_scalar_invariants_allowed_while_code_and_aggregate_rejected():
    known = "const existing = initState();\nfunction keepMe() { return 1; }\n"
    p = packet()
    p["changes"][0]["uses"] = []
    p["changes"][1]["uses"] = []
    p["changes"][0]["instruction"] = (
        "Keep `const existing = initState();` untouched and ensure btn.disabled = true while streaming."
    )
    p["changes"][1]["instruction"] = (
        "On abort, ensure stream.active = false and restore the send label."
    )
    assert list(h.authorship_details(p, known=known)) == []

    # Literal code replacement directive and chained statements are rejected as 'code'.
    p_repl = packet()
    p_repl["changes"][0]["uses"] = []
    p_repl["changes"][1]["uses"] = []
    p_repl["changes"][0]["instruction"] = "Replace `if (streaming)` with `if (isActive(id)) { return; }`."
    p_repl["changes"][1]["instruction"] = "Clean up using `clearInterval(t); resetUi();`."
    details = list(h.authorship_details(p_repl))
    assert [(sev, cat) for sev, cat, _ in details] == [("reject", "code"), ("reject", "code")]

    # Distributed implementation across 6 small changes triggers 'aggregate'.
    p_agg = dict(
        file="src/a.js",
        sha256=h.digest(b"a\nb\n"),
        chunk="chat",
        ac=[1],
        regions={"status": [1, 2]},
        changes=[
            dict(
                id=f"c{i}",
                region="status",
                phase=1,
                after=[],
                ac=[1],
                instruction=f"Update field `x{i} = compute({i})` and `y{i} = format({i})`.",
            )
            for i in range(6)
        ],
    )
    agg_details = list(h.authorship_details(p_agg))
    assert any(sev == "reject" and cat == "aggregate" for sev, cat, _ in agg_details)


def test_render_rejects_implementation_immediately(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("src").mkdir()
    Path("src/a.js").write_text("// begin\n// end\n")
    p = packet()
    p["changes"][0]["uses"] = []
    p["changes"][1]["uses"] = []
    p["changes"][0]["instruction"] = "Declare const ctrl = new AbortController();"
    with pytest.raises(ValueError, match="local variable declaration"):
        h.render([p])


def test_closing_audit_confirms_hard_code_and_ignores_advisory(tmp_path):
    import hashlib
    import json
    import adherence_audit as aa
    import authorship
    import lifecycle

    repo = tmp_path / "repo"
    repo.mkdir()
    lifecycle.git(repo, "init", "-q")
    lifecycle.git(repo, "config", "user.name", "test")
    lifecycle.git(repo, "config", "user.email", "test@example.com")
    (repo / "src").mkdir()
    (repo / "scripts/.approved").mkdir(parents=True)
    (repo / "tasks").mkdir()
    (repo / ".gate-paths").write_text("build=src/\n")
    (repo / "scripts/.approved/VERSION").write_text("1\n")
    (repo / "scripts/.approved/contracts.json").write_text("{}\n")
    baseline = "// begin\n// end\n"
    (repo / "src/a.js").write_text(baseline)

    # Hard-code packet (bypassing render/refreeze) + advisory prose on change 2.
    bad_packet = dict(
        file="src/a.js",
        sha256=h.digest(baseline.encode()),
        chunk="chat",
        ac=[1],
        regions={"status": [1, 2]},
        changes=[
            dict(
                id="c1",
                region="status",
                phase=1,
                after=[],
                ac=[1],
                instruction="Declare const ctrl = new AbortController();",
            ),
            dict(
                id="c2",
                region="status",
                phase=1,
                after=[],
                ac=[1],
                instruction="First check state, then update status, then refresh.",
            ),
        ],
    )
    brief_label = h.label(bad_packet)
    delta = f"# ERD delta v1\n\n## Coder briefs (verbatim)\n\n### T1 — src/a.js (replaces)\n{brief_label}\n\n## Hierarchical inventories\n\n{h.MARK} {h.encode(bad_packet)}\n"
    (repo / "scripts/.approved/ERD-DELTA.md").write_text(delta)
    (repo / "tasks/plan.json").write_text(
        json.dumps({"tasks": [{"id": "T1", "file": "src/a.js", "brief": brief_label}]})
    )
    lifecycle.git(repo, "add", ".")
    lifecycle.git(repo, "commit", "-q", "-m", "[refreeze v1]\n\nSwbp-Role: tpm")

    (repo / "src/a.js").write_text("// begin\n// updated\n")
    prompt_text = "Edit only src/a.js.\nAssigned region: lines 1 through 2."
    reply_text = "<<<<<<< SEARCH\n// end\n=======\n// updated\n>>>>>>> REPLACE\n"
    ev_dir = repo / authorship.EVIDENCE / "step-1"
    ev_dir.mkdir(parents=True, exist_ok=True)
    (ev_dir / "prompt.txt").write_text(prompt_text)
    (ev_dir / "reply.raw").write_text(reply_text)
    p_sha = hashlib.sha256(prompt_text.encode()).hexdigest()
    r_sha = hashlib.sha256(reply_text.encode()).hexdigest()
    lifecycle.git(repo, "add", ".")
    lifecycle.git(
        repo,
        "commit",
        "-q",
        "-m",
        f"[task T1] attempt 1\n\nSwbp-Role: coder\nSwbp-Model: sim-coder\nSwbp-Prompt-SHA256: {p_sha}\nSwbp-Reply-SHA256: {r_sha}",
    )
    lifecycle.git(repo, "commit", "-q", "--allow-empty", "-m", "[success] spec v1\n\nSwbp-Role: pipeline")

    audit = aa.Audit(repo, "HEAD", False).run(None, work_only=True)
    hier_rows = [r for r in audit.rows if "hierarchical" in r["text"]]
    assert len(hier_rows) == 1
    assert hier_rows[0]["kind"] == "confirmed"
    assert "local variable declaration" in hier_rows[0]["text"]


def test_local_contract_cannot_override_frozen_contract(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("src").mkdir()
    Path("src/a.js").write_text("// begin\n// end\n")
    frozen = {"schema:ThreadState": 'fields={"active":"boolean"}'}
    p = packet()
    p["changes"][0]["uses"] = ["schema:ThreadState"]
    p["changes"][1]["uses"] = []
    with pytest.raises(ValueError, match="overrides frozen contract"):
        h.resolve(p, {"schema:ThreadState": "local override"}, frozen=frozen)
    with pytest.raises(ValueError, match="overrides frozen contract"):
        h.render(
            dict(packets=[p], contracts={"schema:ThreadState": "local override"}),
            frozen=frozen,
        )


def test_contract_fingerprint_reflects_all_meaningful_fields():
    err_404 = {
        "errors": [
            {
                "id": "error:NotFound",
                "status": 404,
                "code": "NOT_FOUND",
                "message": "Missing",
            }
        ]
    }
    err_500 = {
        "errors": [
            {
                "id": "error:NotFound",
                "status": 500,
                "code": "NOT_FOUND",
                "message": "Missing",
            }
        ]
    }
    c404 = h.parse_frozen_contracts(err_404)
    c500 = h.parse_frozen_contracts(err_500)
    assert c404["error:NotFound"] != c500["error:NotFound"]
    p = packet()
    p["changes"][0]["uses"] = ["error:NotFound"]
    p["changes"][1]["uses"] = []
    assert h.label(h.resolve(p, {}, frozen=c404)) != h.label(
        h.resolve(p, {}, frozen=c500)
    )


def test_prose_false_positive_not_flagged_as_declaration():
    p = packet()
    p["changes"][0]["uses"] = []
    p["changes"][1]["uses"] = []
    p["changes"][0]["instruction"] = "Please let users choose mode=compact."
    p["changes"][1]["instruction"] = "Let the panel keep focus when layout=split."
    assert list(h.authorship_details(p)) == []


def test_scheduler_splits_when_combined_contracts_exceed_contract_budget():
    p = packet()
    p["changes"][0]["uses"] = ["c1"]
    p["changes"][1]["uses"] = ["c2"]
    resolved = h.resolve(p, {"c1": "X" * 800, "c2": "Y" * 800})
    sched = h.deterministic_schedule(resolved)
    assert sched == {"groups": [["display"], ["cancel"]]}
    groups = h.compile_groups(resolved, sched)
    assert len(groups) == 2


def test_parameterized_route_ids_with_braces_validate():
    frozen = h.parse_frozen_contracts(
        {
            "routes": [
                {
                    "id": "route:DELETE /api/threads/{thread_id}",
                    "method": "DELETE",
                    "path": "/api/threads/{thread_id}",
                    "status": 204,
                }
            ]
        }
    )
    p = packet()
    p["changes"][0]["uses"] = ["route:DELETE /api/threads/{thread_id}"]
    p["changes"][1]["uses"] = []
    resolved = h.resolve(p, {}, frozen=frozen)
    h.validate(resolved)
    assert "route:DELETE /api/threads/{thread_id}" in resolved["shared"]


def test_module_boundaries_extracted_without_module_exports():
    frozen = h.parse_frozen_contracts(
        {
            "module_boundaries": {
                "src/a.js": {
                    "responsibility": "Own thread view rendering",
                    "owns": "DOM updates inside thread pane",
                    "compatibility": "No breaking global state changes",
                    "failure": "Show inline error banner",
                }
            }
        }
    )
    assert "module:src/a.js" in frozen
    assert "responsibility: Own thread view rendering" in frozen["module:src/a.js"]
    assert "owns: DOM updates inside thread pane" in frozen["module:src/a.js"]
    p = packet()
    p["changes"][0]["uses"] = []
    p["changes"][1]["uses"] = []
    resolved = h.resolve(p, {}, frozen=frozen)
    assert "module:src/a.js" in resolved["shared"]


def test_loop_bodies_arrow_bodies_and_distributed_scalar_assignments_detected():
    p_code = packet()
    p_code["changes"][0]["uses"] = []
    p_code["changes"][1]["uses"] = []
    p_code["changes"][0]["instruction"] = "Run `for (item of items) { render(item); }`."
    p_code["changes"][1]["instruction"] = "Wire `onClick = () => { stop(); return; }`."
    details = list(h.authorship_details(p_code))
    assert [(sev, cat) for sev, cat, _ in details] == [
        ("reject", "code"),
        ("reject", "code"),
    ]

    p_dist = dict(
        file="src/a.js",
        sha256=h.digest(b"a\nb\n"),
        chunk="chat",
        ac=[1],
        regions={"status": [1, 2]},
        changes=[
            dict(
                id=f"s{i}",
                region="status",
                phase=1,
                after=[],
                ac=[1],
                instruction=f"Ensure state.flag{i} = false when idle.",
            )
            for i in range(6)
        ],
    )
    dist_details = list(h.authorship_details(p_dist))
    assert any(sev == "reject" and cat == "aggregate" for sev, cat, _ in dist_details)


def test_render_and_check_finished_code_share_explicit_contracts_flag(tmp_path, monkeypatch):
    import json

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SWBP_ACTIVE_CONTRACTS", raising=False)
    Path("src").mkdir()
    Path("src/a.js").write_text("// begin\n// end\n")
    Path("scripts/.approved").mkdir(parents=True)
    Path("scripts/.approved/contracts.json").write_text(json.dumps({"files": ["src/a.js"]}))

    staged = tmp_path / "staged"
    staged.mkdir()
    merged_contracts = tmp_path / "merged_contracts.json"
    merged_contracts.write_text(
        json.dumps(
            {
                "files": ["src/a.js"],
                "modules": {"src/a.js": {"exports": ["render", "cancel"]}},
            }
        )
    )
    (staged / "contracts.json").write_text(merged_contracts.read_text())

    p = packet()
    p["changes"][0]["uses"] = []
    p["changes"][1]["uses"] = []
    inv_path = staged / "inventory.json"
    inv_path.write_text(json.dumps([p]))

    # 1. Explicit --contracts PATH on both render and --check-finished-code must match.
    r_render = subprocess.run(
        [sys.executable, str(SCRIPTS / "hierarchy.py"), "render", "--contracts", str(merged_contracts), str(inv_path)],
        capture_output=True,
        text=True,
    )
    assert r_render.returncode == 0, r_render.stderr
    (staged / "ERD-DELTA.md").write_text(r_render.stdout)

    r_check = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "validate-plan.py"),
            "--check-finished-code",
            str(staged),
            "--contracts",
            str(merged_contracts),
        ],
        capture_output=True,
        text=True,
    )
    assert r_check.returncode == 0, r_check.stderr

    # 2. Sibling staged/contracts.json is also picked up by render without SWBP_ACTIVE_CONTRACTS.
    r_render_auto = subprocess.run(
        [sys.executable, str(SCRIPTS / "hierarchy.py"), "render", str(inv_path)],
        capture_output=True,
        text=True,
    )
    assert r_render_auto.returncode == 0, r_render_auto.stderr
    assert r_render_auto.stdout == r_render.stdout

    # 3. Fingerprint mismatch is reported distinctly from FINISHED CODE authorship violations.
    other_contracts = tmp_path / "other_contracts.json"
    other_contracts.write_text(
        json.dumps(
            {
                "files": ["src/a.js"],
                "modules": {"src/a.js": {"exports": ["render", "cancel", "extraExport"]}},
            }
        )
    )
    r_mismatch = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "validate-plan.py"),
            "--check-finished-code",
            str(staged),
            "--contracts",
            str(other_contracts),
        ],
        capture_output=True,
        text=True,
    )
    assert r_mismatch.returncode != 0
    assert "FINGERPRINT MISMATCH" in r_mismatch.stderr, r_mismatch.stderr
    assert "FINISHED CODE:" not in r_mismatch.stderr, r_mismatch.stderr

    # 4. Genuine finished-code authorship violations still fail under FINISHED CODE.
    bad_p = packet()
    bad_p["changes"][0]["uses"] = []
    bad_p["changes"][1]["uses"] = []
    bad_p["changes"][0]["instruction"] = "Declare const ctrl = new AbortController();"
    bad_label = h.label(h.resolve(bad_p, {}, frozen=h.load_frozen_contracts(merged_contracts)))
    bad_delta = (
        f"## Coder briefs (verbatim)\n\n### T1 — src/a.js (replaces)\n{bad_label}\n\n"
        f"## Hierarchical inventories\n\n{h.MARK} {h.encode(bad_p)}\n"
    )
    (staged / "ERD-DELTA.md").write_text(bad_delta)
    r_auth = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "validate-plan.py"),
            "--check-finished-code",
            str(staged),
            "--contracts",
            str(merged_contracts),
        ],
        capture_output=True,
        text=True,
    )
    assert r_auth.returncode != 0
    assert "FINISHED CODE:" in r_auth.stderr, r_auth.stderr
    assert "FINGERPRINT MISMATCH" not in r_auth.stderr, r_auth.stderr



