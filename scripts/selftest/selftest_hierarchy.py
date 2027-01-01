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
    for change in packet["changes"]:
        change["uses"] = ["units"]
    delta.write_text(
        delta.read_text().split("## Coder briefs")[0]
        + h.render({
            "contracts": {"units": "Both values are counts in whole units."},
            "packets": [packet],
        })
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
    assert prompt0.count("Both values are counts in whole units.") == 1
    assert "Set FIRST to 10." in prompt0 and "Set SECOND to 20." in prompt0
    assert not (app.root / "request-1").exists()


@pytest.mark.parametrize(
    "raw_val,expected_mode",
    [
        ("", "deterministic"),
        ("   ", "deterministic"),
        ("DETERMINISTIC", "deterministic"),
        (" deterministic ", "deterministic"),
        ("EM", "em"),
        (" em ", "em"),
        ("e m", "error"),
        ("bogus", "error"),
    ],
)
def test_scheduler_flag_normalization(tmp_path, monkeypatch, raw_val, expected_mode):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / FILE).write_text(SOURCE)
    (tmp_path / ".pipeline-state").mkdir()
    packet = inventory()
    delta = h.render([packet])
    plan = {"tasks": [{"id": "T1", "file": FILE, "brief": h.label(packet)}]}
    monkeypatch.setenv("SWBP_HIERARCHY_SCHEDULER", raw_val)

    em_calls = []

    def fake_schedule(pkt, base, timeout):
        em_calls.append(pkt["file"])
        return {"groups": [["a"], ["b"]]}

    monkeypatch.setattr(h, "schedule", fake_schedule)
    if expected_mode == "error":
        with pytest.raises(ValueError, match="unknown scheduler mode"):
            h.prepare(delta, plan, "1", "60")
        return

    h.prepare(delta, plan, "1", "60")
    if expected_mode == "em":
        assert em_calls == [FILE]
    else:
        assert em_calls == []
        assert (tmp_path / ".em-archive/hierarchy-1/T1.json").is_file()


@pytest.mark.parametrize("retry_mode", [False, True])
def test_d260_audit_ignores_successful_hierarchical_groups_but_counts_retries(tmp_path, retry_mode):
    import hashlib
    import adherence_audit as aa
    import authorship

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
    (repo / "scripts/.approved/ERD-DELTA.md").write_text("# ERD delta v1\n")
    (repo / FILE).write_text("v = 0\n")
    (repo / "tasks/plan.json").write_text(
        json.dumps({"tasks": [{"id": "T1", "file": FILE, "brief": "SWBP-HIERARCHY-V1 deadbeef"}]})
    )
    lifecycle.git(repo, "add", ".")
    lifecycle.git(repo, "commit", "-q", "-m", "[refreeze v1]\n\nSwbp-Role: tpm")

    # Commit 8 hierarchical steps (> CAP=6): first-pass group commits vs retry/repair commits.
    for i in range(1, 9):
        old_line = f"v = {i - 1}"
        new_line = f"v = {i}"
        (repo / FILE).write_text(f"{new_line}\n")
        if retry_mode:
            if i == 8:
                prompt_text = f"All groups for {FILE} have applied. Fix only the reported acceptance failure."
            else:
                prompt_text = f"Edit only {FILE}.\n\nThe previous attempt failed with: test failed #{i}"
        else:
            prompt_text = f"Edit only {FILE}. Group {i}.\nAssigned region: lines 1 through 1."
        reply_text = f"<<<<<<< SEARCH\n{old_line}\n=======\n{new_line}\n>>>>>>> REPLACE\n"
        ev_dir = repo / authorship.EVIDENCE / f"step-{i}"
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
            f"[task T1] attempt {i}\n\nSwbp-Role: coder\nSwbp-Model: sim-coder\nSwbp-Prompt-SHA256: {p_sha}\nSwbp-Reply-SHA256: {r_sha}",
        )

    lifecycle.git(repo, "commit", "-q", "--allow-empty", "-m", "[success] spec v1\n\nSwbp-Role: pipeline")
    audit = aa.Audit(repo, "HEAD", False).run(None, work_only=True)
    assert audit.facts["attempts"][FILE] == 8
    d260_rows = [r for r in audit.rows if r["rule"] == "D-260" and r["area"] == "attempts"]
    if retry_mode:
        assert len(d260_rows) == 1
        assert "8 attempts" in d260_rows[0]["text"]
    else:
        assert d260_rows == []


@pytest.mark.parametrize("source_kind", ["done", "recheck_lock", "recheck_fp", "ledger"])
def test_prepare_skips_completed_tasks_from_live_state_recheck_and_ledger(
    tmp_path, monkeypatch, source_kind
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    built = "# First value\nFIRST = 10\nSECOND = 20\n"
    (tmp_path / FILE).write_text(built)
    built_sha = h.digest(built.encode())
    (tmp_path / ".pipeline-state/tasks").mkdir(parents=True)

    # Packet still references original SOURCE baseline hash (different from built output).
    packet = inventory()
    assert packet["sha256"] != built_sha
    delta = (
        f"## Coder briefs (verbatim)\n\n### T1 — {FILE} (replaces)\n{h.label(packet)}\n\n"
        f"## Hierarchical inventories\n\n{h.MARK} {h.encode(packet)}"
    )
    task = {
        "id": "T1",
        "file": FILE,
        "brief": h.label(packet),
        "depends_on": [],
        "contracts": [],
        "tests": ["tests/test_numbers.py::test_numbers"],
    }
    plan = {"tasks": [task]}
    fp = h.digest(json.dumps(task, sort_keys=True).encode())

    tasks_dir = tmp_path / ".pipeline-state/tasks"
    if source_kind == "done":
        (tasks_dir / "T1.status").write_text("done\n")
        (tasks_dir / "T1.fp").write_text(f"{fp}\n")
        (tasks_dir / "T1.sha256").write_text(f"{built_sha}\n")
    elif source_kind in ("recheck_lock", "recheck_fp"):
        (tasks_dir / "T1.status").write_text("pending\n")
        (tasks_dir / "T1.sha256").write_text(f"{built_sha}\n")
        (tasks_dir / "T1.recheck").write_text(
            "lock\n" if source_kind == "recheck_lock" else f"{fp}\n"
        )
        prior_dir = tmp_path / ".pipeline-state/hierarchy-1"
        prior_dir.mkdir(parents=True)
        h.save(
            prior_dir / "T1",
            dict(
                packet=packet,
                reply={"groups": [["a"], ["b"]]},
                index=1,
                attempted=True,
                sha=built_sha,
                baseline_sha=packet["sha256"],
                regions={"first": [1, 2], "second": [3, 3]},
                original_regions={"first": [1, 1], "second": [2, 2]},
                stage="succeeded",
                em_interventions=0,
                corrective_touched_regions=[],
            ),
        )
    else:
        ledger = {
            "schema_version": 1,
            "specs": {
                "1": {
                    "tasks": {
                        "T1": {
                            "file": FILE,
                            "fingerprint": fp,
                            "file_sha256": built_sha,
                        }
                    }
                }
            },
        }
        (tmp_path / ".pipeline-completions.json").write_text(json.dumps(ledger))

    sched_calls = []
    monkeypatch.setattr(h, "deterministic_schedule", lambda p: sched_calls.append(p) or {"groups": [["a"], ["b"]]})

    h.prepare(delta, plan, "2", "60")
    assert sched_calls == []
    if source_kind in ("recheck_lock", "recheck_fp"):
        carried = tmp_path / ".pipeline-state/hierarchy-2/T1"
        assert carried.is_file()
        # Recheck in orchestrate.sh calls `hierarchy.py accepted <state> <file>`.
        h.step("accepted", carried, FILE)
        carried_state = h.parse(carried.read_text())
        assert carried_state["sha"] == built_sha
        assert carried_state["regions"] == {"first": [1, 2], "second": [3, 3]}
    else:
        assert not (tmp_path / ".pipeline-state/hierarchy-2/T1").exists()


@pytest.mark.parametrize(
    "case",
    ["done_tampered", "done_invalidated_fp", "recheck_tampered", "pending_drifted"],
)
def test_prepare_rejects_unauthorized_drift_and_invalidated_completed_tasks(
    tmp_path, monkeypatch, case
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    built = "# First value\nFIRST = 10\nSECOND = 20\n"
    tampered = "# Tampered\nFIRST = 999\nSECOND = 20\n"
    built_sha = h.digest(built.encode())
    (tmp_path / FILE).write_text(tampered if "tampered" in case or case == "pending_drifted" else built)
    (tmp_path / ".pipeline-state/tasks").mkdir(parents=True)

    packet = inventory()
    delta = (
        f"## Coder briefs (verbatim)\n\n### T1 — {FILE} (replaces)\n{h.label(packet)}\n\n"
        f"## Hierarchical inventories\n\n{h.MARK} {h.encode(packet)}"
    )
    task = {
        "id": "T1",
        "file": FILE,
        "brief": h.label(packet),
        "depends_on": [],
        "contracts": [],
        "tests": ["tests/test_numbers.py::test_numbers"],
    }
    plan = {"tasks": [task]}
    fp = h.digest(json.dumps(task, sort_keys=True).encode())
    tasks_dir = tmp_path / ".pipeline-state/tasks"

    if case == "done_tampered":
        (tasks_dir / "T1.status").write_text("done\n")
        (tasks_dir / "T1.fp").write_text(f"{fp}\n")
        (tasks_dir / "T1.sha256").write_text(f"{built_sha}\n")
    elif case == "done_invalidated_fp":
        (tasks_dir / "T1.status").write_text("done\n")
        (tasks_dir / "T1.fp").write_text("0" * 64 + "\n")
        (tasks_dir / "T1.sha256").write_text(f"{built_sha}\n")
    elif case == "recheck_tampered":
        (tasks_dir / "T1.status").write_text("pending\n")
        (tasks_dir / "T1.recheck").write_text("lock\n")
        (tasks_dir / "T1.sha256").write_text(f"{built_sha}\n")
    elif case == "pending_drifted":
        (tasks_dir / "T1.status").write_text("pending\n")

    with pytest.raises(ValueError, match="stale source"):
        h.prepare(delta, plan, "2", "60")


def test_resume_spec_bump_preserves_completed_hierarchical_task(tmp_path, monkeypatch):
    monkeypatch.delenv("SWBP_HIERARCHY_SCHEDULER", raising=False)
    monkeypatch.setenv("MAX_TASK_STRIKES", "1")
    monkeypatch.setattr(lifecycle, "Models", lambda: SimpleNamespace(port=12345))
    builder = lifecycle.make_builder(tmp_path)
    (builder / "scripts/llm-call.sh").write_text(STUB)
    lifecycle.commit_all(builder, "scripted model replies")
    app = lifecycle.App(tmp_path / "run", builder).create()
    curl = app.root / "bin/curl"
    curl.write_text("#!/bin/sh\nexit 0\n")
    curl.chmod(0o755)
    (app.repo / "src").mkdir()
    src_a = "A = 1\n"
    src_b = "B = 2\n"
    (app.repo / "src/a.py").write_text(src_a)
    (app.repo / "src/b.py").write_text(src_b)
    lifecycle.commit_all(app.repo, "baseline")
    monkeypatch.chdir(app.repo)

    pkt_a = dict(
        file="src/a.py",
        chunk="mod-a",
        sha256=h.digest(src_a.encode()),
        regions={"val": [1, 1]},
        ac=[1],
        changes=[
            dict(id="a1", region="val", ac=[1], phase=1, after=[], instruction="Set A to 10.")
        ],
    )
    pkt_b = dict(
        file="src/b.py",
        chunk="mod-b",
        sha256=h.digest(src_b.encode()),
        regions={"val": [1, 1]},
        ac=[2],
        changes=[
            dict(id="b1", region="val", ac=[2], phase=1, after=[], instruction="Set B to 20.")
        ],
    )
    criteria = (
        "- AC-1: WHEN A is read, the app SHALL return 10.\n"
        "- AC-2: WHEN B is read, the app SHALL return 20."
    )
    rendered_v1 = h.render([pkt_a, pkt_b])

    # Spec v1: test_b has a TPM defect (expects 999 instead of 20).
    app.stage(
        ["src/a.py", "src/b.py"],
        {},
        dag="- `src/b.py` depends on `src/a.py`",
        pins={
            "tests/test_a.py::test_a": "src/a.py",
            "tests/test_b.py::test_b": "src/b.py",
        },
        tests={
            "test_a.py": "from src.a import A\n\ndef test_a():\n    assert A == 10\n",
            "test_b.py": "from src.b import B\n\ndef test_b():\n    assert B == 999\n",
        },
        criteria=criteria,
        prd="# PRD\n\n" + criteria + "\n",
        erd="# ERD\n\nTwo constant modules.\n",
        entry_points=["src.a:A", "src.b:B"],
        routes=[],
        schemas=[],
        errors=[],
    )
    delta = Path("scripts/.approved/incoming/ERD-DELTA.md")
    delta.write_text(delta.read_text().split("## Coder briefs")[0] + rendered_v1)
    replies_v1 = [
        ("coder", lifecycle.edit("A = 1", "A = 10")),
        ("coder", lifecycle.edit("B = 2", "B = 20")),
    ]
    (app.root / "replies").write_text(json.dumps(replies_v1))
    f1 = app.freeze()
    assert f1.returncode == 0, f1.stdout + f1.stderr
    res1 = app.build()
    assert res1.returncode != 0
    assert (app.repo / "src/a.py").read_text() == "A = 10\n", res1.stdout[-2000:] + res1.stderr[-1000:]
    assert (app.repo / ".pipeline-state/tasks/T1.status").read_text().strip() == "done"

    # Spec v2: TPM fixes test_b (expects 20) and updates T2's brief, then refreezes.
    # T1 (src/a.py) is already built; its packet still carries v1's baseline sha256.
    pkt_b_v2 = dict(
        pkt_b,
        sha256=h.digest((app.repo / "src/b.py").read_bytes()),
        changes=[
            dict(
                id="b1",
                region="val",
                ac=[2],
                phase=1,
                after=[],
                instruction="Set B to 20 and add a comment explaining the constant.",
            )
        ],
    )
    rendered_v2 = (
        f"## Coder briefs (verbatim)\n\n"
        f"### T1 — src/a.py (replaces)\n{h.label(pkt_a)}\n\n"
        f"### T2 — src/b.py (replaces)\n{h.label(pkt_b_v2)}\n\n"
        f"## Hierarchical inventories\n\n"
        f"{h.MARK} {h.encode(pkt_a)}\n"
        f"{h.MARK} {h.encode(pkt_b_v2)}"
    )
    app.stage(
        ["src/a.py", "src/b.py"],
        {},
        dag="- `src/b.py` depends on `src/a.py`",
        pins={
            "tests/test_a.py::test_a": "src/a.py",
            "tests/test_b.py::test_b": "src/b.py",
        },
        tests={
            "test_a.py": "from src.a import A\n\ndef test_a():\n    assert A == 10\n",
            "test_b.py": "from src.b import B\n\ndef test_b():\n    assert B == 20\n",
        },
        criteria=criteria,
        prd="# PRD\n\n" + criteria + "\n",
        erd="# ERD\n\nTwo constant modules.\n",
        entry_points=["src.a:A", "src.b:B"],
        routes=[],
        schemas=[],
        errors=[],
    )
    delta = Path("scripts/.approved/incoming/ERD-DELTA.md")
    delta.write_text(delta.read_text().split("## Coder briefs")[0] + rendered_v2)
    # Remove old request files and provide 1 coder reply for T2 only (T1 must NOT call coder!).
    for req in app.root.glob("request-*"):
        req.unlink()
    replies_v2 = [
        ("coder", lifecycle.edit("B = 20", "# B value\nB = 20")),
    ]
    (app.root / "replies").write_text(json.dumps(replies_v2))
    f2 = app.freeze()
    assert f2.returncode == 0, f2.stdout + f2.stderr
    res2 = app.build()
    assert res2.returncode == 0, res2.stdout[-3500:] + res2.stderr[-2000:]
    assert (app.repo / "src/a.py").read_text() == "A = 10\n"
    assert (app.repo / "src/b.py").read_text() == "# B value\nB = 20\n"
    # T1 must not have been sent to the coder in v2 (only T2).
    reqs = sorted(app.root.glob("request-*"))
    assert len(reqs) == 1
    assert "Edit only src/b.py." in reqs[0].read_text()
    assert "Edit only src/a.py." not in reqs[0].read_text()


def test_preflight_catches_truncated_and_eof_omitted_regions_without_false_positives(tmp_path):
    app_root = tmp_path / "app"
    (app_root / "src/static").mkdir(parents=True)
    # 1. JS file where closing brace sits on the final line (line 7).
    js_src = (
        "export function makePanel() {\n"
        "  let open = false;\n"
        "  function setOpen(v) {\n"
        "    open = v;\n"
        "  }\n"
        "  return { setOpen };\n"
        "}\n"
    )
    (app_root / "src/static/panel.js").write_text(js_src)
    # 2. Multi-rule CSS file for legitimate partial region test.
    css_lines = [f".r{i} {{ color: red; }}" for i in range(1, 61)]
    (app_root / "src/static/base.css").write_text("\n".join(css_lines) + "\n")

    # Bad handoff: panel.js region stops at line 6, omitting final closing `}`.
    bad_dir = tmp_path / "bad_handoff"
    bad_dir.mkdir()
    bad_inv = {
        "packets": [
            {
                "file": "src/static/panel.js",
                "chunk": "panel",
                "regions": {"body": [1, 6]},
                "ac": [1],
                "changes": [
                    {
                        "id": "c1",
                        "region": "body",
                        "phase": 1,
                        "ac": [1],
                        "after": [],
                        "instruction": "Update setOpen behavior.",
                    }
                ],
            }
        ]
    }
    (bad_dir / "inventory.json").write_text(json.dumps(bad_inv))
    findings = h.preflight_handoff(bad_dir, app_root=app_root)
    assert any("src/static/panel.js" in f and "body" in f for f in findings), findings

    # Good handoff: panel.js covers [1, 7] and base.css edits a legitimate partial region [10, 12].
    good_dir = tmp_path / "good_handoff"
    good_dir.mkdir()
    good_inv = {
        "packets": [
            {
                "file": "src/static/panel.js",
                "chunk": "panel",
                "regions": {"body": [1, 7]},
                "ac": [1],
                "changes": [
                    {
                        "id": "c1",
                        "region": "body",
                        "phase": 1,
                        "ac": [1],
                        "after": [],
                        "instruction": "Update setOpen behavior.",
                    }
                ],
            },
            {
                "file": "src/static/base.css",
                "chunk": "css",
                "regions": {"partial_rule": [10, 12]},
                "ac": [1],
                "changes": [
                    {
                        "id": "c2",
                        "region": "partial_rule",
                        "phase": 1,
                        "ac": [1],
                        "after": [],
                        "instruction": "Update rule 10-12.",
                    }
                ],
            },
        ]
    }
    (good_dir / "inventory.json").write_text(json.dumps(good_inv))
    assert h.preflight_handoff(good_dir, app_root=app_root) == []


def test_preflight_catches_csp_inline_styles_and_respects_permissive_csp(tmp_path):
    strict_app = tmp_path / "strict_app"
    (strict_app / "src").mkdir(parents=True)
    (strict_app / "src/main.py").write_text(
        'response.headers["Content-Security-Policy"] = (\n'
        '    "default-src \'self\'; script-src \'self\'; style-src \'self\';"\n'
        ')\n'
    )

    permissive_app = tmp_path / "permissive_app"
    (permissive_app / "src").mkdir(parents=True)
    (permissive_app / "src/main.py").write_text(
        'response.headers["Content-Security-Policy"] = (\n'
        '    "default-src \'self\'; style-src \'self\' \'unsafe-inline\';"\n'
        ')\n'
    )

    handoff = tmp_path / "handoff"
    (handoff / "tests").mkdir(parents=True)
    (handoff / "tests/test_ui.py").write_text(
        'def test_pull(page):\n'
        '    page.evaluate("""() => {\n'
        '        document.body.innerHTML = \'<div style="height: 200px">hi</div>\';\n'
        '    }""")\n'
    )
    strict_findings = h.preflight_handoff(handoff, app_root=strict_app)
    assert any("style-src" in f and "test_ui.py" in f for f in strict_findings), strict_findings
    assert h.preflight_handoff(handoff, app_root=permissive_app) == []

    # CSSOM property access and class-only innerHTML must NOT trigger CSP findings.
    clean_handoff = tmp_path / "clean_handoff"
    (clean_handoff / "tests").mkdir(parents=True)
    (clean_handoff / "tests/test_ui.py").write_text(
        'def test_pull(page):\n'
        '    page.evaluate("""() => {\n'
        '        document.body.innerHTML = \'<div class="tall">hi</div>\';\n'
        '        return document.body.firstChild.style.transform;\n'
        '    }""")\n'
    )
    assert h.preflight_handoff(clean_handoff, app_root=strict_app) == []



