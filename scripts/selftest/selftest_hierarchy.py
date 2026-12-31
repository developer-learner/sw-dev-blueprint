"""Exercise bounded planning, including a complete offline launcher run."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
import lifecycle

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hierarchy as h  # noqa: E402

SOURCE = "FIRST = 1\nSECOND = 2\n"
FILE = "src/main.py"


def inventory():
    return dict(
        file=FILE,
        chunk="numbers",
        sha256=h.digest(SOURCE.encode()),
        regions={"first": [1, 1], "second": [2, 2]},
        ac=[1],
        changes=[
            dict(
                id="a",
                region="first",
                ac=[1],
                phase=1,
                after=[],
                instruction="Set FIRST to 10 and add a comment above it.",
            ),
            dict(
                id="b",
                region="second",
                ac=[1],
                phase=2,
                after=["a"],
                instruction="Set SECOND to 20.",
            ),
        ],
    )


@pytest.mark.parametrize(
    "reply",
    [
        {"blocked": "missing decision"},
        {"groups": [["a"]]},
        {"groups": [["b"], ["a"]]},
        {"groups": [["a", "b"]]},
        {"groups": [["a"], ["a"], ["b"]]},
        {"groups": [["a"], ["c"]]},
        {"groups": [["a"], ["b"]], "brief": "rewrite"},
    ],
)
def test_reject_em(reply):
    with pytest.raises(ValueError):
        h.compile_groups(inventory(), reply)


def test_merge_and_limit():
    p = inventory()
    a, b = p["changes"]
    b.update(region="first", phase=1, after=[])
    reply = {"groups": [["a", "b"]]}
    assert h.compile_groups(p, reply) == [
        ("first", h.header(p) + a["instruction"] + "\n" + b["instruction"])
    ]
    a["instruction"] = b["instruction"] = "z" * 1300
    with pytest.raises(ValueError):
        h.compile_groups(p, reply)


@pytest.mark.parametrize("bad", ["cycle", "coverage", "duplicate", "overlap", "size"])
def test_tpm_gate(bad):
    p = inventory()
    a, b = p["changes"]
    if bad == "cycle":
        a.update(after=["b"], phase=2)
    elif bad == "coverage":
        p["ac"].append(2)
    elif bad == "duplicate":
        b.update(id="a")
    elif bad == "overlap":
        p["regions"]["second"] = [1, 2]
    else:
        b.update(instruction="z" * 2500)
    with pytest.raises(ValueError):
        h.validate(p)


# The production launcher, freeze, scheduler, broker, retries, test selection
# and verdict run unchanged. Only inference, VM and container are fixtures.
STUB = """#!/usr/bin/env python3
import os,sys,json
from pathlib import Path
prompt=sys.stdin.read()
if prompt=='SMOKE_OK':
    print(prompt)
    sys.exit()
base=Path(os.environ['HOME'])
index=len(list(base.glob('request-*')))
(base/f'request-{index}').write_text(prompt)
role,reply=json.loads((base/'replies').read_text())[index]
assert sys.argv[1]==role
Path(os.environ['SWBP_LLM_META_OUT']).write_text(f'model=sim-{role}\\ncall_id=call-{index}\\nrole={role}\\noutcome=ok\\n')
print(reply)
"""


@pytest.mark.parametrize("scenario", ["omit", "scope", "repair"])
def test_bounded_milestone(tmp_path, monkeypatch, scenario):
    monkeypatch.setenv("SWBP_HIERARCHY_SCHEDULER", "em")
    monkeypatch.setattr(lifecycle, "Models", lambda: SimpleNamespace(port=12345))
    builder = lifecycle.make_builder(tmp_path)
    (builder / "scripts/llm-call.sh").write_text(STUB)
    lifecycle.commit_all(builder, "scripted model replies")
    app = lifecycle.App(tmp_path / "run", builder).create()
    curl = app.root / "bin/curl"
    curl.write_text("#!/bin/sh\nexit 0\n")
    curl.chmod(0o755)
    (app.repo / "src").mkdir()
    (app.repo / FILE).write_text(SOURCE)
    lifecycle.commit_all(app.repo, "baseline")
    monkeypatch.chdir(app.repo)
    criteria = "- AC-1: WHEN values are read, the app SHALL return ten and twenty."
    app.stage(
        [FILE],
        {},
        pins={"tests/test_numbers.py::test_numbers": FILE},
        tests={
            "test_numbers.py": "from src.main import FIRST, SECOND\n\n\ndef test_numbers():\n    assert (FIRST, SECOND) == (10, 20)\n"
        },
        criteria=criteria,
        prd="# PRD\n\n" + criteria + "\n",
        erd="# ERD\n\nTwo integer constants.\n",
        entry_points=["src.main:FIRST", "src.main:SECOND"],
        routes=[],
        schemas=[],
        errors=[],
    )
    delta = Path("scripts/.approved/incoming/ERD-DELTA.md")
    delta.write_text(
        delta.read_text().split("## Coder briefs")[0] + h.render([inventory()])
    )
    replies = [
        ("em", '{"groups":[["a"],["b"]]}'),
        ("coder", lifecycle.edit("SECOND = 2", "SECOND = 99")),
        ("coder", lifecycle.edit("FIRST = 1", "# First value\nFIRST = 10")),
        ("coder", lifecycle.edit("SECOND = 2", "SECOND = 20")),
    ]
    if scenario == "repair":
        replies[1:] = [
            ("coder", lifecycle.edit("FIRST = 1", "# First value\nFIRST = 11")),
            ("coder", lifecycle.edit("SECOND = 2", "SECOND = 20")),
            ("coder", lifecycle.edit("FIRST = 11", "FIRST = 10")),
        ]
    if scenario == "omit":
        replies = [("em", '{"groups":[["a"]]}')]
    (app.root / "replies").write_text(json.dumps(replies))
    for step in (app.freeze, app.build):
        result = step()
        if scenario == "omit" and step == app.build:
            assert result.returncode != 0 and "missing changes" in result.stderr
            assert not (app.root / "request-1").exists()
            assert Path(FILE).read_text() == SOURCE
            return
        assert result.returncode == 0, result.stdout[-3500:] + result.stderr[-2000:]
    assert Path(FILE).read_text() == "# First value\nFIRST = 10\nSECOND = 20\n"
    prompts = [(app.root / f"request-{i}").read_text() for i in range(4)]
    if scenario == "repair":
        assert "Set FIRST" not in prompts[2] and "Set SECOND" in prompts[2]
        assert "first: 1-2" in prompts[3] and "second: 3-3" in prompts[3]
        assert "Reported validation error:" in prompts[3]
        assert sum(s.startswith("[task ") for s in app.subjects()) == 3
        return
    assert "Set SECOND" not in prompts[1] and "outside first" in prompts[2]
    assert "Set FIRST" not in prompts[3] and "Set SECOND" in prompts[3]
    assert sum(s.startswith("[task ") for s in app.subjects()) == 2


def test_repair_moves_bounds_across_protected_gap():
    regions = {"one": [2, 2], "two": [4, 5]}
    before = b"head\na\ngap\nb\nc\nend\n".splitlines(True)
    after = b"head\nx\ny\ngap\nz\nend\n".splitlines(True)
    h.repair_bounds(before, after, regions)
    assert regions == {"one": [2, 3], "two": [5, 5]}
    h.repair_bounds(after, before, regions)
    assert regions == {"one": [2, 2], "two": [4, 5]}


@pytest.mark.parametrize(
    "bad",
    [
        b"x\na\ngap\nb\nend\n",
        b"head\nx\nBAD\ny\nend\n",
        b"head\na\ngap\nb\nend\nx\n",
        b"head\na\ngap\r\nb\nend\n",
    ],
)
def test_repair_rejects_protected_edits(bad):
    with pytest.raises(ValueError, match="outside repair"):
        h.repair_bounds(
            b"head\na\ngap\nb\nend\n".splitlines(True),
            bad.splitlines(True),
            {"a": [2, 2], "b": [4, 4]},
        )


def test_repair_adjacent_regions():
    regions = {"a": [1, 1], "b": [2, 2]}
    h.repair_bounds([b"a\n", b"b\n"], [b"x\n", b"y\n", b"z\n"], regions)
    assert regions == {"a": [1, 1], "b": [2, 3]}


def test_repair_brief_targets_failing_lines_regions_and_instructions():
    source = "\n".join(
        [
            "// header",
            "function initStream() {",
            "  return {};",
            "}",
            "// gap",
            "function onDone() {",
            "  streamState.active = false;",
            "  clearUI();",
            "  clearInterval(tpsTimer);",
            "}",
            "// gap",
            "export function boot() {",
            "  return true;",
            "}",
        ]
    )
    packet = dict(
        file="src/static/app.js",
        chunk="stream",
        sha256=h.digest(source.encode()),
        regions={
            "stream_setup": [2, 4],
            "stream_handlers": [6, 10],
            "app_exports": [12, 14],
        },
        ac=[1],
        changes=[
            dict(
                id="c1",
                region="stream_setup",
                ac=[1],
                phase=1,
                after=[],
                instruction="Declare streamState and tpsTimer in stream_setup.",
            ),
            dict(
                id="c2",
                region="stream_handlers",
                ac=[1],
                phase=1,
                after=[],
                instruction="Reset streamState.active and clear tpsTimer on completion.",
            ),
            dict(
                id="c3",
                region="app_exports",
                ac=[1],
                phase=1,
                after=[],
                instruction="Export boot helper.",
            ),
        ],
    )
    failure = (
        "JavaScript check (D-290): src/static/app.js:7: 'streamState' is not defined;"
        "src/static/app.js:9: 'tpsTimer' is not defined"
    )
    brief = h.repair_brief(packet, packet["regions"], source, failure)
    assert "stream_setup: 2-4, stream_handlers: 6-10, app_exports: 12-14" in brief
    assert "Reported validation error:" in brief
    assert "Line 7 (stream_handlers):" in brief
    assert "> 7:   streamState.active = false;" in brief
    assert "Line 9 (stream_handlers):" in brief
    assert "> 9:   clearInterval(tpsTimer);" in brief
    assert "[stream_handlers (lines 6-10)]" in brief
    assert "Reset streamState.active and clear tpsTimer on completion." in brief
    assert "[stream_setup (lines 2-4)]" in brief
    assert "Declare streamState and tpsTimer in stream_setup." in brief
    assert "[app_exports" not in brief


def test_repair_brief_fallback_and_cap():
    p = inventory()
    assigned = {"first": [1, 2], "second": [3, 3]}
    no_line_brief = h.repair_brief(
        p,
        assigned,
        "# First\nFIRST = 11\nSECOND = 20\n",
        "Playwright timeout waiting for #stop",
    )
    assert "first: 1-2, second: 3-3" in no_line_brief
    assert "Reported validation error:" in no_line_brief
    assert "Playwright timeout waiting for #stop" in no_line_brief
    assert "Failing lines:" not in no_line_brief

    huge_p = inventory()
    huge_p["changes"][0]["instruction"] = "X" * 2000
    huge_p["changes"][1]["instruction"] = "Y" * 2000
    huge_source = "\n".join(f"line_{i} = {i}" for i in range(1, 20))
    huge_assigned = {"first": [1, 10], "second": [11, 19]}
    huge_failure = "; ".join(f"src/main.py:{i}: error {'E' * 80}" for i in range(1, 15))
    capped = h.repair_brief(huge_p, huge_assigned, huge_source, huge_failure)
    assert len(capped) <= h.REPAIR_BRIEF_LIMIT
    assert capped.startswith("All groups for src/main.py have applied.")
    assert capped.endswith("...")


def test_non_repair_rejects_newline_gluing(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    lifecycle.git(repo, "init", "-q")
    lifecycle.git(repo, "config", "user.name", "test")
    lifecycle.git(repo, "config", "user.email", "test@example.com")
    (repo / "src").mkdir()
    initial = "L1\nL2\nL3\n"
    (repo / FILE).write_text(initial)
    lifecycle.commit_all(repo, "baseline")
    monkeypatch.chdir(repo)

    packet = dict(
        file=FILE,
        chunk="lines",
        sha256=h.digest(initial.encode()),
        regions={"mid": [2, 2], "tail": [3, 3]},
        ac=[1],
        changes=[
            dict(id="a", region="mid", ac=[1], phase=1, after=[], instruction="Edit L2."),
            dict(id="b", region="tail", ac=[1], phase=2, after=["a"], instruction="Edit L3."),
        ],
    )
    state_path = tmp_path / "T1"
    h.save(
        state_path,
        dict(
            packet=packet,
            reply={"groups": [["a"], ["b"]]},
            index=0,
            sha=packet["sha256"],
            regions=dict(packet["regions"]),
        ),
    )

    # Missing trailing newline glues L2_edited onto protected L3.
    (repo / FILE).write_bytes(b"L1\nL2_editedL3\n")
    with pytest.raises(ValueError, match="missing trailing newline before line 3"):
        h.step("check", state_path, FILE)

    # Emptying the region cleanly (no glued suffix) is allowed and formats as an insertion point.
    (repo / FILE).write_bytes(b"L1\nL3\n")
    h.step("check", state_path, FILE)
    next_state = h.parse(state_path.with_suffix(".next").read_text())
    assert next_state["regions"]["mid"] == [2, 1]
    assert next_state["regions"]["tail"] == [2, 2]


def test_emptied_region_formats_as_insertion_point(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    content = "L1\nL3\n"
    (repo / FILE).write_text(content)
    monkeypatch.chdir(repo)

    packet = dict(
        file=FILE,
        chunk="lines",
        sha256=h.digest(content.encode()),
        regions={"mid": [2, 2]},
        ac=[1],
        changes=[
            dict(id="a", region="mid", ac=[1], phase=1, after=[], instruction="Insert replacement."),
        ],
    )
    state_path = tmp_path / "T1"
    h.save(
        state_path,
        dict(
            packet=packet,
            reply={"groups": [["a"]]},
            index=0,
            sha=packet["sha256"],
            regions={"mid": [2, 1]},
        ),
    )
    h.step("brief", state_path, FILE)
    out = capsys.readouterr().out
    assert "Assigned region: insert before line 2." in out
    assert "lines 2 through 1" not in out

    rep = h.repair_brief(
        packet,
        {"mid": [2, 1], "tail": [2, 2]},
        content,
        "src/main.py:2: 'missingSym' is not defined",
    )
    assert "mid: insert before line 2, tail: 2-2" in rep
    assert "2-1" not in rep


@pytest.mark.parametrize("ceiling_hit", [False, True])
def test_intermediate_group_resets_strikes_with_file_ceiling(tmp_path, monkeypatch, ceiling_hit):
    monkeypatch.setenv("SWBP_HIERARCHY_SCHEDULER", "em")
    monkeypatch.setattr(lifecycle, "Models", lambda: SimpleNamespace(port=12345))
    if ceiling_hit:
        monkeypatch.setenv("SWBP_HIERARCHY_MAX_RETRIES", "2")
    builder = lifecycle.make_builder(tmp_path)
    (builder / "scripts/llm-call.sh").write_text(STUB)
    lifecycle.commit_all(builder, "scripted model replies")
    app = lifecycle.App(tmp_path / "run", builder).create()
    curl = app.root / "bin/curl"
    curl.write_text("#!/bin/sh\nexit 0\n")
    curl.chmod(0o755)
    (app.repo / "src").mkdir()
    (app.repo / FILE).write_text(SOURCE)
    lifecycle.commit_all(app.repo, "baseline")
    monkeypatch.chdir(app.repo)
    criteria = "- AC-1: WHEN values are read, the app SHALL return ten and twenty."
    app.stage(
        [FILE],
        {},
        pins={"tests/test_numbers.py::test_numbers": FILE},
        tests={
            "test_numbers.py": "from src.main import FIRST, SECOND\n\n\ndef test_numbers():\n    assert (FIRST, SECOND) == (10, 20)\n"
        },
        criteria=criteria,
        prd="# PRD\n\n" + criteria + "\n",
        erd="# ERD\n\nTwo integer constants.\n",
        entry_points=["src.main:FIRST", "src.main:SECOND"],
        routes=[],
        schemas=[],
        errors=[],
    )
    delta = Path("scripts/.approved/incoming/ERD-DELTA.md")
    delta.write_text(
        delta.read_text().split("## Coder briefs")[0] + h.render([inventory()])
    )
    # Group 1 fails scope once, succeeds on retry (with wrong FIRST=11);
    # Group 2 succeeds (triggering acceptance failure).
    # Without ceiling_hit: strike reset lets acceptance enter targeted repair and pass.
    # With ceiling_hit (SWBP_HIERARCHY_MAX_RETRIES=2): acceptance failure hits ceiling and escalates.
    replies = [
        ("em", '{"groups":[["a"],["b"]]}'),
        ("coder", lifecycle.edit("SECOND = 2", "SECOND = 99")),
        ("coder", lifecycle.edit("FIRST = 1", "# First value\nFIRST = 11")),
        ("coder", lifecycle.edit("SECOND = 2", "SECOND = 20")),
        ("coder", lifecycle.edit("FIRST = 11", "FIRST = 10")),
    ]
    (app.root / "replies").write_text(json.dumps(replies))
    assert app.freeze().returncode == 0
    result = app.build()
    if ceiling_hit:
        assert result.returncode != 0
        assert "reached hierarchical file retry ceiling (2/2)" in result.stdout
        assert not (app.root / "request-4").exists()
    else:
        assert result.returncode == 0, result.stdout[-3500:] + result.stderr[-2000:]
        assert Path(FILE).read_text() == "# First value\nFIRST = 10\nSECOND = 20\n"
        assert (app.root / "request-4").exists()



def test_native_js_diagnostic_recovers_remote_declaration_and_cleanup():
    failure = (
        "JavaScript check (D-290): src/static/app.js:696: uses streamState, "
        "which is not declared, imported or built in;src/static/app.js:725: "
        "uses tpsTimer, which is not declared, imported or built in"
    )
    assert h.failure_identifiers(failure) == ["streamState", "tpsTimer"]
    source = [""] * 730
    source[695] = "streamState.end();"
    source[724] = "clearInterval(tpsTimer);"
    regions = {"globals": [60, 95], "setup": [280, 375], "cleanup": [690, 730]}
    packet = dict(
        file="src/static/app.js",
        changes=[
            dict(region="globals", instruction="Remove the global tpsTimer."),
            dict(region="globals", instruction="Other change " + "x" * 2100),
            dict(region="setup", instruction="Unrelated edit " + "y" * 2100),
            dict(region="setup", instruction="Declare streamState in sendMessage."),
            dict(
                region="cleanup", instruction="Clear streamState.timer on completion."
            ),
        ],
    )
    brief = h.repair_brief(packet, regions, "\n".join(source), failure)
    assert "Declare streamState in sendMessage." in brief
    assert "Remove the global tpsTimer." in brief
    assert "Clear streamState.timer on completion." in brief
    assert "> 696: streamState.end();" in brief
    assert "> 725: clearInterval(tpsTimer);" in brief


def test_deterministic_schedule_batches_v173_like_inventories():
    # Replay the exact multi-region distribution from TestChat v173 (11/9, 3/3, 12/7).
    specs = [
        (
            "src/static/threads.js",
            "per-chat-thread-state",
            [
                ("tc_state", 1),
                ("unsaved_check", 1),
                ("reconcile_migrate", 2),
                ("persist_rewind", 1),
                ("render_live", 1),
                ("delete_pair_guard", 1),
                ("delete_thread_abort", 1),
                ("create_thread_sync", 2),
                ("switch_thread_sync", 1),
            ],
            9,
        ),
        (
            "src/static/answers.js",
            "per-chat-answer-guards",
            [
                ("choose_guard", 1),
                ("show_waiting", 1),
                ("open_menu_guard", 1),
            ],
            3,
        ),
        (
            "src/static/app.js",
            "per-chat-stream-lifecycle",
            [
                ("status_and_controls", 3),
                ("stop_and_send_entry", 2),
                ("stream_setup", 2),
                ("fetch_signal", 1),
                ("stream_finally", 1),
                ("edit_guards", 2),
                ("app_exports", 1),
            ],
            7,
        ),
    ]
    total_groups = 0
    for filename, chunk, region_counts, expected_groups in specs:
        regions = {}
        changes = []
        line = 1
        idx = 1
        for region_name, count in region_counts:
            regions[region_name] = [line, line + 9]
            line += 15
            for _ in range(count):
                changes.append(
                    dict(
                        id=f"c{idx}",
                        region=region_name,
                        ac=[1],
                        phase=1,
                        after=[],
                        instruction=f"Update {region_name} item {idx}.",
                    )
                )
                idx += 1
        packet = dict(
            file=filename,
            chunk=chunk,
            sha256=h.digest(b"dummy"),
            regions=regions,
            ac=[1],
            changes=changes,
        )
        reply = h.deterministic_schedule(packet)
        compiled = h.compile_groups(packet, reply)
        assert len(compiled) == expected_groups
        by_id = {c["id"]: c["region"] for c in changes}
        for group in reply["groups"]:
            assert len({by_id[cid] for cid in group}) == 1
        total_groups += len(compiled)
    assert total_groups == 19


def test_deterministic_schedule_respects_dependencies_phases_and_budget():
    packet = dict(
        file=FILE,
        chunk="constraints",
        sha256=h.digest(SOURCE.encode()),
        regions={"first": [1, 1], "second": [2, 2]},
        ac=[1],
        changes=[
            dict(id="c1", region="first", ac=[1], phase=1, after=[], instruction="A" * 1200),
            dict(id="c2", region="first", ac=[1], phase=1, after=[], instruction="B" * 1300),
            dict(id="c3", region="first", ac=[1], phase=1, after=["c1"], instruction="C"),
            dict(id="c4", region="second", ac=[1], phase=2, after=["c3"], instruction="D"),
        ],
    )
    reply = h.deterministic_schedule(packet)
    # c1 and c2 exceed BODY_LIMIT together; c3 waits for c1; c4 waits for phase 2 & c3.
    assert reply["groups"] == [["c1"], ["c2", "c3"], ["c4"]]
    compiled = h.compile_groups(packet, reply)
    assert len(compiled) == 3


def test_deterministic_default_skips_em_in_launcher(tmp_path, monkeypatch):
    monkeypatch.delenv("SWBP_HIERARCHY_SCHEDULER", raising=False)
    monkeypatch.setattr(lifecycle, "Models", lambda: SimpleNamespace(port=12345))
    builder = lifecycle.make_builder(tmp_path)
    (builder / "scripts/llm-call.sh").write_text(STUB)
    lifecycle.commit_all(builder, "scripted model replies")
    app = lifecycle.App(tmp_path / "run", builder).create()
    curl = app.root / "bin/curl"
    curl.write_text("#!/bin/sh\nexit 0\n")
    curl.chmod(0o755)
    (app.repo / "src").mkdir()
    (app.repo / FILE).write_text(SOURCE)
    lifecycle.commit_all(app.repo, "baseline")
    monkeypatch.chdir(app.repo)
    criteria = "- AC-1: WHEN values are read, the app SHALL return ten and twenty."
    app.stage(
        [FILE],
        {},
        pins={"tests/test_numbers.py::test_numbers": FILE},
        tests={
            "test_numbers.py": "from src.main import FIRST, SECOND\n\n\ndef test_numbers():\n    assert (FIRST, SECOND) == (10, 20)\n"
        },
        criteria=criteria,
        prd="# PRD\n\n" + criteria + "\n",
        erd="# ERD\n\nTwo integer constants.\n",
        entry_points=["src.main:FIRST", "src.main:SECOND"],
        routes=[],
        schemas=[],
        errors=[],
    )
    packet = dict(
        file=FILE,
        chunk="numbers",
        sha256=h.digest(SOURCE.encode()),
        regions={"both": [1, 2]},
        ac=[1],
        changes=[
            dict(id="a", region="both", ac=[1], phase=1, after=[], instruction="Set FIRST to 10."),
            dict(id="b", region="both", ac=[1], phase=1, after=[], instruction="Set SECOND to 20."),
        ],
    )
    delta = Path("scripts/.approved/incoming/ERD-DELTA.md")
    delta.write_text(
        delta.read_text().split("## Coder briefs")[0] + h.render([packet])
    )
    # Only 1 coder call is expected (0 EM calls); both same-region changes batch together.
    replies = [
        ("coder", lifecycle.edit("FIRST = 1\nSECOND = 2", "FIRST = 10\nSECOND = 20")),
    ]
    (app.root / "replies").write_text(json.dumps(replies))
    assert app.freeze().returncode == 0
    result = app.build()
    assert result.returncode == 0, result.stdout[-3500:] + result.stderr[-2000:]
    assert Path(FILE).read_text() == "FIRST = 10\nSECOND = 20\n"
    prompt0 = (app.root / "request-0").read_text()
    assert "Set FIRST to 10." in prompt0 and "Set SECOND to 20." in prompt0
    assert not (app.root / "request-1").exists()
