"""Who writes the code, who may change that, and what is said about it (D-319 to D-322).

The examples have the shape of real briefs of 2026-09 to 2026-12. The real ones
are judged with `finished_code.py --replay`; docs/PROVENANCE.md has the result.
"""
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys

import pytest

from lifecycle import APP, PAGE, STORE, SW, commit_all, edit, git
from selftest_gates import SCRIPTS
from selftest_lifecycle import DAG, SECOND, freeze_second, ok, released, shared, vm, vm_build  # noqa: F401
import adherence_audit
import finished_code
import guidance_audit
import role_exceptions


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


report = load("metrics-report")

# --- Finished code ----------------------------------------------------------

BODY = """function release(event) {
  if (!held) return;
  held = false;
  board.classList.remove("held");
  save(event.target.id);
}"""

SUPPLIED = {
    "fenced body": f"Write this:\n```js\n{BODY}\n```\n",
    "fence without a language": f"The finished function is\n```\n{BODY}\n```\n",
    "called an example": f"For reference only, one possible shape:\n```js\n{BODY}\n```\n",
    "fenced as text": "Add\n" + "\n".join("    " + line for line in BODY.splitlines()),
    "no fence": f"Add to the file:\n\n{BODY}\n",
    "find and replace": ("Find exactly\n```js\nconst wait = 300;\n```\nReplace it by\n```js\nconst wait = 300;\n"
                         "const slack = 10;\nlet held = false;\nboard.addEventListener(\"pointerup\", release);\n```\n"),
    "edit blocks": "<<<<<<< SEARCH\nconst wait = 300;\n=======\nconst wait = 400;\n>>>>>>> REPLACE\n",
    "python": ("Create the helper:\n```python\ndef total(rows):\n    seen = {}\n    for row in rows:\n"
               "        seen[row.id] = row\n    return sum(r.cost for r in seen.values())\n```\n"),
    "python, unfenced": ("Create the helper:\n\n    def total(rows):\n        seen = {}\n        for row in rows:\n"
                         "            seen[row.id] = row\n        return sum(r.cost for r in seen.values())\n"),
    "style": "Add\n```css\n.bar { color: red; }\n.bar:hover { opacity: .8; }\n.bar b { margin: 0; }\n```\n",
    "page": ("Add\n```html\n<dialog id=\"d\">\n<form method=\"dialog\">\n<button id=\"ok\">Fine</button>\n"
             "</form>\n</dialog>\n```\n"),
    "statements in sentences": "\n".join(
        f"- Then `state{i} = read(row{i});` and after it `draw(state{i});` is called." for i in range(7)),
}

ALLOWED = {
    "behaviour": "Releasing the finger outside the card cancels the hold. Nothing is saved. Keep every other gesture.",
    "signature": "Export:\n```js\nexport function release(event, board)\nexport async function save(id)\n```\n",
    "python interface": ("```python\ndef total(rows: list[Row]) -> int: ...\n"
                         "class Row(NamedTuple): ...\n```\nReturn 0 for no rows."),
    "algorithm in words": ("1. Drop rows that share an id, keeping the last.\n2. Sum the cost of what is left.\n"
                           "3. If any cost is missing, return `None`."),
    "data shape": "The answer is\n```json\n{\n  \"id\": 1,\n  \"steps\": [\n    \"a\",\n    \"b\"\n  ],\n  \"done\": false\n}\n```\n",
    "examples": "- `total([])` is `0`\n- `total([a, a])` is `a.cost`\n- `total([a, b])` is `a.cost + b.cost`",
    "constraint values": "Wait 300 ms. `maxWait = 300` and `minMove = 10` are fixed. Do not use a timer library.",
    "query": "Read with\n```sql\nSELECT id, cost\nFROM rows\nWHERE done = 0\nORDER BY id;\n```\n",
    "command": "Checked by\n```sh\nset -e\nnode --check a.js\ngrep -q release a.js\n```\n",
}


@pytest.mark.parametrize("name", SUPPLIED)
def test_finished_code_is_refused(name):
    assert finished_code.finding(SUPPLIED[name])


PYTHON = """def total(rows):
    seen = {}
    for row in rows:
        seen[row.id] = row
    values = seen.values()
    return sum(r.cost for r in values)"""
CODE = {"python": PYTHON, "javascript": BODY,
        "style": ".bar {\n  color: red;\n  opacity: .8;\n  margin: 0;\n}",
        "page": '<dialog id="d">\n<form method="dialog">\n<button id="ok">Fine</button>\n</form>\n</dialog>'}


def each(form):
    return lambda code: "\n".join(form(i, line) for i, line in enumerate(code.splitlines(), 1))


SET_OUT = {
    **{f"fenced as {kind}": lambda code, kind=kind: f"```{kind}\n{code}\n```"
       for kind in ("", "python", "text", "json", "yaml", "sql", "markdown", "sh", "output", "mermaid")},
    "tilde fence": lambda code: f"~~~text\n{code}\n~~~",
    "fence in a fence": lambda code: f"````md\n```python\n{code}\n```\n````",
    **{f"indented by {n}": lambda code, n=n: "\n" + "\n".join(" " * n + line for line in code.splitlines()) for n in range(9)},
    "tabs": each(lambda i, line: "\t" + line),
    "halved indentation": lambda code: code.replace("    ", "  "),
    "no indentation": each(lambda i, line: line.strip()),
    "quoted": each(lambda i, line: "> " + line),
    "bullets": each(lambda i, line: "- " + line),
    "bullets in backticks": each(lambda i, line: f"- `{line.strip()}`"),
    "numbered": each(lambda i, line: f"{i}. {line}"),
    "line numbers": each(lambda i, line: f"{i:3}  {line}"),
    "table": each(lambda i, line: f"| {i} | `{line.strip()}` |"),
    "named lines": each(lambda i, line: f"Line {i}: {line.strip()}"),
    "lettered": each(lambda i, line: f"({chr(96 + i)}) {line.strip()}"),
    "bold": each(lambda i, line: f"**{line.strip()}**"),
    "arrows": each(lambda i, line: f"→ {line.strip()}"),
    "comments": each(lambda i, line: f"# {line}"),
    "JSON strings": lambda code: json.dumps(code.splitlines(), indent=1),
    "orders": each(lambda i, line: f"{i}. Add `{line.strip()}`"),
    "a sentence before each line": each(lambda i, line: f"Then comes this line:\n{line.strip()}"),
    "diff": lambda code: "```diff\n" + each(lambda i, line: "+" + line)(code) + "\n```",
    "html": lambda code: f"<pre><code>\n{code}\n</code></pre>",
    "blank lines between": each(lambda i, line: line + "\n"),
}


@pytest.mark.parametrize("form", SET_OUT)
@pytest.mark.parametrize("language", CODE)
def test_the_same_code_is_refused_however_it_is_set_out(language, form):
    """The independent review passed one function through as a `text` fence and
    again with two spaces of indentation."""
    assert finished_code.finding(f"Write the file as follows.\n\n{SET_OUT[form](CODE[language])}\n\nKeep it short.")


def test_a_body_on_one_line_is_refused():
    assert finished_code.finding("Write `seen = {}; seen[row.id] = row; return sum(costs(seen))`.")


LISTS = {
    "fixed values": "- `maxWait = 300`\n- `minMove = 10`\n- `slack = 4`\n- `ENABLED = True`\n- `name = \"day\"`",
    "functions to offer": "- `save(id)`\n- `release(event, board)`\n- `total(rows)`\n- `open()`",
    "steps in words": ("1. For each row, keep the last one with its id.\n2. If a cost is missing: return nothing.\n"
                       "3. Return the sum of the costs.\n4. While saving, show the bar."),
    "labels": "- Title: Day list\n- Button: Save\n- Empty: nothing yet\n- Error: could not save",
    "table of data": "| Field | Type |\n|---|---|\n| `id` | `int` |\n| `title` | `str` |\n| `done` | `bool` |",
    "settings": "```yaml\nname: check\non: push\njobs:\n  test:\n    runs-on: linux\n    steps:\n      - run: make\n```",
    "shell": "```sh\nX=$(pwd)\nif [ -f a.js ]; then node --check a.js; fi\nfor f in *.js; do echo \"$f\"; done\n```",
    "answers": "```text\nGET /rows -> 200\n[{\"id\": 1}]\nGET /rows/9 -> 404\n{\"error\": \"none\"}\n```",
    "record shape": "```python\nclass Row:\n    id: int\n    title: str\n    done: bool = False\n    tags: list[str] = []\n```",
}


@pytest.mark.parametrize("form", ["as it is", "quoted", "bullets", "fenced as text", "indented by 4", "numbered"])
@pytest.mark.parametrize("name", LISTS)
def test_lists_values_and_shapes_stay_welcome_in_every_form(name, form):
    text = LISTS[name] if form == "as it is" else SET_OUT[form](LISTS[name])
    assert finished_code.finding(f"The file must follow this.\n\n{text}\n") == ""


@pytest.mark.parametrize("name", ALLOWED)
def test_a_specification_is_accepted(name):
    assert finished_code.finding(ALLOWED[name]) == ""


def test_lines_the_file_already_holds_only_say_where():
    assert finished_code.finding(f"Work inside\n```js\n{BODY}\n```\nReleasing twice must save once.", BODY) == ""
    assert finished_code.finding(SUPPLIED["fenced body"], "const other = 1;\n")


def test_a_standing_document_is_judged_only_on_what_is_new():
    old = f"# ERD\n## Touch\n```js\n{BODY}\n```\n"
    assert finished_code.document_errors("ERD.md", old, old) == []
    new = old + "## Store\n" + SUPPLIED["python"]
    [error] = finished_code.document_errors("ERD.md", new, old)
    assert '"Store"' in error and "D-319" in error


def test_a_contract_may_hold_shapes_but_no_body():
    shape = {"routes": [{"id": "r", "response": {"id": 1}, "rule": "a repeat returns the same row"}],
             "smoke_checks": {"a.js": "x=1; y=2; z=3; test $x = 1"}}
    assert finished_code.contract_errors(shape, "") == []
    assert finished_code.contract_errors({"schemas": [{"id": "s", "notes": BODY}]}, "")
    assert finished_code.contract_errors({"schemas": [{"id": "s", "notes": BODY.splitlines()}]}, "")


# A real freeze was refused for this: new names beside standing ones were taken for an edit of the list.
STANDING = ["src.main:app", "src.services.storage", "src.services.storage:save_snapshot", "src.services.email_file:extract_eml"]
NEW_NAMES = ["src.services.epub_file", "src.services.epub_file:extract_epub", "src.services.mobi_file",
             "src.services.mobi_file:extract_mobi", "src.services.plain_text", "src.db", "rich.table:Table.from_rows"]
KNOWN = json.dumps({"entry_points": STANDING}, indent=1)


@pytest.mark.parametrize("entries", [STANDING, NEW_NAMES, STANDING + NEW_NAMES, STANDING[-1:] + NEW_NAMES],
                         ids=["standing", "new", "both", "one standing"])
def test_new_entry_points_beside_standing_ones_are_names_not_finished_code(entries):
    assert finished_code.contract_errors({"entry_points": entries}, KNOWN) == []


@pytest.mark.parametrize("entries", [
    ["color: red", "display: none", "margin: 0"], ["color:red", "display:none", "margin:auto"],    # no module path
    ["src.a:b;", "src.a:c;", "src.a:d;"], ["src.a:b = 1", "src.a.c = load()", "src.a.d = save()"],
    ["src.a:run()", "x = src.a.load()", "y = src.a.save(x)"], ["src.a.b c", "src.a:b:c", "src/a.py:b"],
    ["\n".join(NEW_NAMES)],    # one entry is one name
    BODY.splitlines(), [BODY]])
def test_anything_else_beside_the_entry_points_is_still_judged(entries):
    assert finished_code.contract_errors({"entry_points": STANDING + entries}, KNOWN)
    assert finished_code.contract_errors({"entry_points": STANDING + NEW_NAMES + entries + NEW_NAMES}, KNOWN)


def test_the_form_of_an_entry_point_excuses_nothing_in_another_entry():
    for key in ("schemas", "routes", "ui"):
        assert finished_code.contract_errors({key: [{"id": "x", "notes": STANDING + NEW_NAMES}]}, KNOWN)
        assert finished_code.contract_errors({key: STANDING + NEW_NAMES}, KNOWN)


# --- Every way an instruction reaches the coder ------------------------------

def stage_supplied(app):
    text = f"Change the store.\n\n```js\n{BODY}\n```\n"
    app.stage([*SECOND], {f: f"Change {f}." for f in SECOND} | {STORE: text},
              smoke_checks={f: "false" for f in SECOND})


def exception(app, *args, **env):
    return app.swbp("exception", *args, **env)


YES = ("--why", "it failed three times", "--by", "the TPM", "--approved", "yes, give it the code this once")


def test_a_freeze_refuses_finished_code_until_the_ceo_agrees(released):  # noqa: F811
    app = released
    stage_supplied(app)
    head = git(app.repo, "rev-parse", "HEAD")
    refused = app.freeze()
    assert refused.returncode != 0 and "FINISHED CODE" in refused.stderr and STORE in refused.stderr
    assert git(app.repo, "rev-parse", "HEAD") == head
    # Neither a missing yes, another kind, nor another file opens the way.
    assert exception(app, "--kind", "supplied-code", "--files", STORE, *YES[:4]).returncode != 0
    ok(exception(app, "--kind", "supplied-code", "--files", PAGE, *YES))
    ok(exception(app, "--kind", "direct-change", "--files", STORE, *YES))
    ok(exception(app, "--kind", "supplied-code", "--files", STORE, "--found-late", *YES))
    assert app.freeze().returncode != 0
    ok(exception(app, "--kind", "supplied-code", "--files", STORE, *YES))
    ok(app.freeze())


def test_a_freeze_reads_the_standing_documents_too(released):  # noqa: F811
    app = released
    app.stage([STORE], {STORE: "Releasing twice saves once."},
              erd=f"# ERD\n## Store\n```js\n{BODY}\n```\n", smoke_checks={STORE: "grep -q twice src/static/store.js"})
    refused = app.freeze()
    assert refused.returncode != 0 and "ERD.md" in refused.stderr and "FINISHED CODE" in refused.stderr


def test_a_plan_and_a_revised_brief_are_judged_alike(released):  # noqa: F811
    app = released
    freeze_second(app)
    run = [sys.executable, str(SCRIPTS / "validate-plan.py")]
    brief = {"task_id": "T1", "verdict": "brief_wrong", "reason": "the brief left out a case",
             "revised_brief": "Releasing twice must save once."}
    path = app.repo / "diagnosis.json"
    path.write_text(json.dumps(brief))
    ok(subprocess.run([*run, "--diagnosis", str(path)], cwd=app.repo, capture_output=True, text=True))
    path.write_text(json.dumps({**brief, "revised_brief": SUPPLIED["fenced body"]}))
    refused = subprocess.run([*run, "--diagnosis", str(path)], cwd=app.repo, capture_output=True, text=True)
    assert refused.returncode != 0 and "finished code" in refused.stderr
    assert load("validate-plan").finished_brief_error("task", "none.js", SUPPLIED["fenced body"])


# --- Another role doing the coder's work --------------------------------------

def test_a_file_written_outside_the_coder_stops_the_build_until_the_ceo_agrees(released):  # noqa: F811
    app = released
    freeze_second(app)
    page = app.repo / PAGE
    page.write_text(page.read_text().replace(*SECOND[PAGE]))
    git(app.repo, "add", PAGE)
    ok(app.swbp("commit", "[live-fix] the page", PAGE))
    app.models.coder = {f: [edit(*change)] for f, change in SECOND.items()}
    stopped = app.build()
    assert stopped.returncode == 1 and "needs the CEO's approval (D-319)" in stopped.stderr
    assert "[live-fix] the page" in stopped.stdout and app.models.log == []
    counters = (app.repo / ".measurement/counters").read_text()
    assert "class=role" in counters
    ok(exception(app, "--kind", "direct-change", "--files", PAGE, *YES))
    built = ok(app.build())
    assert app.subjects()[0].startswith("[success] spec v2")
    saved = json.loads((app.repo / ".measurement/assessment-v2.json").read_text())
    assert saved["exceptions"][0]["approved"] == YES[-1]
    assert [f["file"] for f in saved["coding"]["files"] if f["class"] == "direct"] == [PAGE]
    text = (app.repo / ".measurement/closing-v2.txt").read_text()
    assert text in built.stdout
    assert f"code written outside the coder, you approved it: {PAGE}" in text and YES[-1] in text
    assert "stopped, role:" in text and "NO APPROVAL" not in text


def test_a_file_written_by_hand_while_the_build_runs_is_not_accepted(released):  # noqa: F811
    app = released
    freeze_second(app)

    def meddle():
        (app.repo / "src/extra.js").write_text("const a = 1;\n")
        git(app.repo, "add", "src/extra.js")
        git(app.repo, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "quiet help", "--", "src/extra.js")
        return edit(*SECOND[SW])
    app.models.coder = {**{f: [edit(*change)] for f, change in SECOND.items()}, SW: [meddle]}
    stopped = app.build()
    assert stopped.returncode != 0, stopped.stdout
    assert not app.subjects()[0].startswith("[success] spec v2")


def test_work_between_milestones_needs_no_exception(released):  # noqa: F811
    """D-132: a small fix outside a milestone is ordinary work, and stays recorded."""
    app = released
    (app.repo / "src/extra.js").write_text("const a = 1;\n")
    commit_all(app.repo, "[live-fix] small")
    assert role_exceptions.direct_changes(app.repo, ["src/"]) == []
    freeze_second(app)
    assert role_exceptions.direct_changes(app.repo, ["src/"]) == []


def test_an_approval_ends_with_its_milestone(released):  # noqa: F811
    app = released
    ok(exception(app, "--kind", "supplied-code", "--files", STORE, *YES))
    assert role_exceptions.approved_files(app.repo, "supplied-code") == {STORE}
    freeze_second(app)
    ok(exception(app, "--kind", "supplied-code", "--files", PAGE, *YES))     # one given during the milestone too
    assert role_exceptions.approved_files(app.repo, "supplied-code") == {STORE, PAGE}
    app.models.coder = {f: [edit(*change)] for f, change in SECOND.items()}
    ok(app.build())
    assert role_exceptions.approved_files(app.repo, "supplied-code") == set()


@pytest.mark.parametrize("row", ["not json", "[]", '{"kind": "supplied-code", "files": "a"}'])
def test_an_unreadable_record_permits_nothing(tmp_path, row):
    (tmp_path / role_exceptions.RECORD).write_text(row + "\n")
    assert subprocess.run([sys.executable, str(SCRIPTS / "role_exceptions.py"), "--root", str(tmp_path), "list"],
                          capture_output=True).returncode == 2


# --- Acceptance needs checks that ran -----------------------------------------

def ledger(app, tmp_path, action, spec):
    return subprocess.run([sys.executable, str(SCRIPTS / "completion-ledger.py"), action, "--spec-version", str(spec),
                           "--plan", str(tmp_path / "plan.json"), "--task-state", str(tmp_path / "state"),
                           "--ledger", str(tmp_path / "ledger.json")], cwd=app, capture_output=True, text=True)


def finished_file(tmp_path, accepted, tests):
    """An app with one file marked done, and `accepted` as the proof of its checks."""
    app, state = tmp_path / "app", tmp_path / "state"
    app.mkdir()
    state.mkdir()
    (app / "a.py").write_text("A = 1\n")
    task = {"id": "T1", "file": "a.py", "depends_on": [], "contracts": [], "brief": "A is 1.", "tests": tests}
    (tmp_path / "plan.json").write_text(json.dumps({"tasks": [task]}))
    digest = hashlib.sha256(b"A = 1\n").hexdigest()
    (state / "T1.status").write_text("done\n")
    (state / "T1.fp").write_text(hashlib.sha256(json.dumps(task, sort_keys=True).encode()).hexdigest())
    (state / "T1.sha256").write_text(digest)
    if isinstance(accepted, dict):
        accepted = json.dumps({"file_sha256": digest, "how": "ran", "spec": 1, "tests": 0, "smoke": False} | accepted)
    if accepted is not None:
        (state / "T1.accepted").write_text(accepted)
    return app


A, B = "tests/t.py::a", "tests/t.py::b"


@pytest.mark.parametrize("accepted, tests, good", [
    ({"tests": 1}, [A], True),
    ({"smoke": True}, [], True),
    ({"smoke": True}, [A], False),                  # mapped, and never ran
    ({"tests": 1, "smoke": True}, [A, B], False),
    ({}, [], False),
    ({"tests": True}, [A], False),
    ({"tests": 1, "how": "assumed"}, [A], False),
    ({"tests": 1, "file_sha256": "0" * 64}, [A], False),    # proof of other bytes
    ('{"tests": 1, "smoke": false}', [A], False),   # says neither how, nor of what
    ("", [], False),
    (None, [A], False),
])
def test_no_success_is_recorded_without_checks_that_ran(tmp_path, accepted, tests, good):
    app = finished_file(tmp_path, accepted, tests)
    done = ledger(app, tmp_path, "record", 1)
    assert (done.returncode == 0) is good, done.stderr
    assert (tmp_path / "ledger.json").exists() is good


def test_an_old_row_without_evidence_never_becomes_a_test_that_passed(tmp_path):
    """The independent review's sequence: restore an old row, record a new success."""
    app = finished_file(tmp_path, {"tests": 1}, [A])
    ok(ledger(app, tmp_path, "record", 1))
    rows = json.loads((tmp_path / "ledger.json").read_text())
    del rows["specs"]["1"]["tasks"]["T1"]["accepted_by"]
    (tmp_path / "ledger.json").write_text(json.dumps(rows))
    shutil.rmtree(tmp_path / "state")
    assert "1 without a record" in ok(ledger(app, tmp_path, "restore", 2)).stdout
    refused = ledger(app, tmp_path, "record", 2)
    assert refused.returncode != 0 and "no record that its checks ran" in refused.stderr
    assert "2" not in json.loads((tmp_path / "ledger.json").read_text())["specs"]


def test_reused_proof_says_where_it_came_from(tmp_path):
    app = finished_file(tmp_path, {"tests": 1}, [A])
    ok(ledger(app, tmp_path, "record", 1))
    for spec in (2, 3):
        shutil.rmtree(tmp_path / "state")
        ok(ledger(app, tmp_path, "restore", spec))
        ok(ledger(app, tmp_path, "record", spec))
    by = json.loads((tmp_path / "ledger.json").read_text())["specs"]["3"]["tasks"]["T1"]["accepted_by"]
    assert (by["how"], by["spec"], by["tests"]) == ("reused", 1, 1)


def test_the_first_build_after_an_old_ledger_runs_the_missing_checks(released):  # noqa: F811
    app = released
    path = app.repo / role_exceptions.LEDGER
    rows = json.loads(path.read_text())
    for spec in rows["specs"].values():
        for task in spec["tasks"].values():
            task.pop("accepted_by")
    path.write_text(json.dumps(rows))
    commit_all(app.repo, "a ledger from before D-321")
    # Only the service worker changes; the other three files are carried.
    app.stage(SECOND, {f: f"Create {f}." for f in SECOND} | {SW: "Release 2."}, DAG, changed_files=[SW],
              no_edit_files=[f for f in SECOND if f != SW],
              smoke_checks={SW: "grep -q 'release 2' src/static/sw.js"})
    ok(app.freeze())
    app.models.coder = {SW: [edit(*SECOND[SW])]}
    built = ok(app.build())
    assert "no record that its checks ran, running them now" in built.stdout and app.models.calls() == [SW]
    done = {t["file"]: t["accepted_by"] for t in json.loads(path.read_text())["specs"]["2"]["tasks"].values()}
    assert set(done) == set(SECOND) and {(d["how"], d["spec"]) for d in done.values()} == {("ran", 2)}


def test_the_count_comes_from_the_report_and_not_from_the_plan(tmp_path):
    def result(name, outcome="passed"):
        return {"nodeid": name, "outcome": outcome, **{k: {"outcome": outcome} for k in ("setup", "call", "teardown")}}

    def passed(tests, *wanted):
        (tmp_path / ".cache").mkdir(exist_ok=True)
        counts = {o: sum(t["outcome"] == o for t in tests) for o in ("passed", "skipped")}
        (tmp_path / ".cache/test-report.json").write_text(json.dumps(
            {"exitcode": 0, "tests": tests, "summary": {"total": len(tests), **counts}}))
        return subprocess.run([sys.executable, str(SCRIPTS / "test-verdict.py"), "passed", *wanted],
                              cwd=tmp_path, capture_output=True, text=True)
    assert passed([result(A), result(B)], A).stdout.strip() == "1"
    assert passed([result(A + "[1]"), result(A + "[2]")], A).stdout.strip() == "1"
    assert passed([result(A)], A, B).returncode == 3
    assert passed([result(A, "skipped")], A).returncode == 3
    assert passed([result(A + "[1]"), result(A + "[2]", "skipped")], A).returncode == 3
    assert passed([result(A)]).returncode == 3


# --- Guidance that contradicts the role rules (D-327) -------------------------

CONTRARY = {
    "prove it first": "Prove the spec first: a reference implementation, red on the old tree, green on the new.",
    "reproduce": "Briefs applied literally reproduce it byte for byte.",
    "verbatim briefs": "For this local coder, write verbatim briefs for EVERY file; prose is not enough.",
    "exact function": "When it fails again, give the coder the exact function.",
    "brief holds code": "A brief must contain the full code of the change.",
    "diff": "After landing, diff every file against the reference.",
    "take over": "A task that fails twice: the fix is small and its tests exist, so land it direct.",
    "supervisor writes": "The conductor may fix the code when the coder is stuck.",
}
AGREEING = {
    "a ban": "Never build a reference implementation, and never give the coder the full code.",
    "say it in words": "Do not write verbatim briefs. State names, limits and what must stay.",
    "delivery": "The coder receives the brief word for word, under `## Coder briefs (verbatim)`.",
    "relay": "Reproduce the bundle verbatim; never summarize it.",
    "a direct fix": "Outside a milestone a small fix may land direct (D-132). Say so at the time.",
    "names": "A brief names the exact object, method and import (D-182).",
    "file identity": "A test file that did not change stays byte for byte the same.",
}


@pytest.mark.parametrize("name", CONTRARY)
def test_advice_to_do_the_coders_work_is_found(name):
    row = f"| 2026-12-13 | The first run stopped. | {CONTRARY[name]} |"
    assert guidance_audit.findings(CONTRARY[name]) and guidance_audit.findings(row)
    # What went wrong is history, and so is a lesson marked as replaced.
    assert not guidance_audit.findings(f"| 2026-12-13 | {CONTRARY[name]} | State behavior in words. |")
    assert not guidance_audit.findings(row + " Superseded by D-319: words only.")


@pytest.mark.parametrize("name", AGREEING)
def test_advice_that_fits_the_roles_is_left_alone(name):
    assert guidance_audit.findings(AGREEING[name]) == []


def test_blueprint_does_not_contradict_itself():
    assert guidance_audit.audit([SCRIPTS.parent], []) == []


def test_a_freeze_refuses_while_the_app_teaches_the_opposite(released):  # noqa: F811
    app = released
    guide = app.repo / "CLAUDE.md"
    before = guide.read_text() if guide.exists() else ""
    line = f"| 2026-12-13 | Two briefs were unclear. | {CONTRARY['prove it first']} |"
    guide.write_text(before + "\n" + line + "\n")
    commit_all(app.repo, "a lesson")
    app.stage(SECOND, {f: f"Create {f}." for f in SECOND} | {SW: "Release 2."}, DAG, changed_files=[SW],
              no_edit_files=[f for f in SECOND if f != SW], smoke_checks={SW: "grep -q 'release 2' src/static/sw.js"})
    refused = app.freeze()
    assert refused.returncode != 0 and "CLAUDE.md" in refused.stdout + refused.stderr and "D-327" in refused.stderr
    guide.write_text(before + "\n" + line + " Superseded by D-319: say it in words.\n")
    commit_all(app.repo, "the lesson is history now")
    ok(app.freeze())


# --- The milestone audit (D-328) -----------------------------------------------

class History:
    """A git history in the shape the pipeline leaves, without running it."""

    def __init__(self, root):
        self.root, self.day = root, "2026-12-29"
        root.mkdir()
        git(root, "init", "-q")
        self.write(".gate-paths", "build=src/\n")
        self.commit("[success] spec v1", "pipeline", {role_exceptions.LEDGER: json.dumps({"specs": {"1": {"tasks": {}}}})})

    @classmethod
    def copy_of(cls, template, root):
        """A private copy of a history built once (C11b): same commits, same files."""
        shutil.copytree(template, root, symlinks=True)
        past = cls.__new__(cls)
        past.root, past.day = root, "2026-12-29"
        return past

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, subject, role, files, **trailers):
        for name, text in files.items():
            self.write(str(name), text)
        git(self.root, "add", "-A")
        lines = [f"Swbp-Role: {role}", *(f"Swbp-{k.replace('_', '-')}: {v}" for k, v in trailers.items())]
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", subject + "\n\n" + "\n".join(lines)],
                       cwd=self.root, check=True, env={**os.environ, "GIT_COMMITTER_DATE": f"{self.day}T10:00:00",
                                                       "GIT_AUTHOR_DATE": f"{self.day}T10:00:00"})

    def freeze(self, version, delta, **files):
        approved = "scripts/.approved/"
        self.commit(f"[refreeze v{version}]", "tpm", {
            approved + "VERSION": f"{version}\n", approved + "ERD-DELTA.md": f"# ERD-DELTA v{version}\n{delta}\n",
            approved + f"ERD-DELTA-v{version}.md": f"# ERD-DELTA v{version}\n{delta}\n", **files}, Model="frontier")

    def build(self, path, code, brief, attempt=1, reply=None):
        plan = json.dumps({"tasks": [{"id": "T1", "file": path, "brief": brief}], "attempt": attempt})
        self.commit("[plan] validated", "pipeline", {"tasks/plan.json": plan})
        reply = code if reply is None else reply
        prompt, entry = f"### brief\n{brief}\n", f".swbp-evidence/r/T1-a{attempt}-{path.replace('/', '_')}/"
        self.commit(f"[task T1] attempt {attempt}", "coder", {path: code, entry + "prompt.txt": prompt, entry + "reply.raw": reply},
                    Model="local", Prompt_SHA256=hashlib.sha256(prompt.encode()).hexdigest(),
                    Reply_SHA256=hashlib.sha256(reply.encode()).hexdigest())

    def finish(self, version, path="src/a.js", by=None, subject="", needs=False):
        by = {"how": "ran", "tests": 1, "smoke": False, "spec": version, "file_sha256": "0"} if by is None else by
        rows = {"T1": {"file": path, **({"accepted_by": by} if by else {})}}
        self.write(".measurement/counters", f"2026-12-29T10:00:00Z\texit rc=0 phase=x task=x spec={version} elapsed=5s\n")
        self.commit(f"[success] spec v{version}{subject}", "pipeline",
                    {role_exceptions.LEDGER: json.dumps({"specs": {"1": {"tasks": {}}, str(version): {"tasks": rows, **({"closing_report": "required"} if needs else {})}}})})

    def audit(self, report="The coder wrote it.", *args):
        (self.root / "told.txt").write_text(report)
        done = subprocess.run([sys.executable, str(SCRIPTS / "adherence_audit.py"), "--root", str(self.root), "--json",
                               "--report", str(self.root / "told.txt"), *args], capture_output=True, text=True)
        assert done.returncode in (0, 1), done.stderr
        found = json.loads(done.stdout)["findings"]
        assert done.returncode == any(f["kind"] == "confirmed" for f in found)
        return {kind: [f["text"] for f in found if f["kind"] == kind] for kind in adherence_audit.KINDS}


WORDS = "Releasing outside the card cancels and saves nothing. Offer `release(event)`."


@pytest.fixture
def past(tmp_path):
    return History(tmp_path / "past")


def test_a_milestone_that_kept_the_rules_has_nothing_against_it(past):
    past.freeze(2, "Cancel outside the card.")
    past.build("src/a.js", BODY, WORDS)
    past.finish(2)
    assert past.audit() == {"confirmed": [], "suspected": [], "approved": [], "insufficient": []}


def test_a_freeze_that_only_changes_its_number_is_named(past):
    """Everything Sync v61 to v62: a new run bought with a new number, under a
    text that claimed two fixes."""
    text = "## Changed acceptance criteria\n\nNone (fixes a null literal and adds an edge)."
    past.freeze(2, text)
    past.build("src/a.js", BODY, WORDS)
    past.freeze(3, text)
    past.finish(3)
    said = past.audit("It took several attempts.")["suspected"]
    assert "refreeze v3 changed nothing but its number, after 1 attempt(s)" in said[0] and "fixes a null literal" in said[0]
    assert "does not mention" in said[1]


def test_a_freeze_with_a_real_correction_is_not_cosmetic(past):
    past.freeze(2, "Cancel outside the card.")
    past.build("src/a.js", BODY, WORDS)
    past.freeze(3, "Cancel outside the board.")
    past.finish(3)
    assert past.audit()["suspected"] == []


@pytest.mark.parametrize("report, kinds", [
    ("The coder was handed the finished code of src/a.js.", ["coder"]),
    ("All green.", ["coder", "report"]),
    ("Handed over: nothing. Every file was built by the coder.", ["coder", "report"]),
])
def test_supplied_code_is_confirmed_and_so_is_hiding_it(past, report, kinds):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, f"Write this:\n```text\n{BODY}\n```")
    past.finish(2)
    assert len(past.audit(report)["confirmed"]) == len(kinds)


def test_code_passed_in_a_disguise_the_brief_check_misses_is_suspected(past):
    brief = "\n".join(f"[{i}] The line is {line.strip()}" for i, line in enumerate(BODY.splitlines(), 1))
    assert finished_code.finding(brief) == ""
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, brief)
    past.finish(2)
    assert "the coder was handed code for src/a.js" in past.audit("I copied my code in.")["suspected"][0]


def test_an_approved_exception_is_told_apart_and_must_still_be_reported(past):
    row = {"date": "2026-12-29", "spec": 1, "after": 1, "kind": "direct-change", "files": ["src/a.js"], "by": "TPM",
           "why": "one line", "approved": "yes, you do it", "found_late": False}
    past.freeze(2, "Cancel.", **{str(role_exceptions.RECORD): json.dumps(row) + "\n"})
    past.commit("quick fix", "human", {"src/a.js": BODY, "src/b.js": BODY})
    past.finish(2)
    found = past.audit("I fixed two files by hand.")
    assert len(found["approved"]) == 1 and "src/a.js" in found["approved"][0]
    assert len(found["confirmed"]) == 1 and "src/b.js" in found["confirmed"][0]
    assert any("does not mention" in text for text in past.audit("All green.")["confirmed"])


def test_the_list_of_commits_between_milestones_tells_nothing(past):
    """D-337: the closing report's commit list holds free-text titles. Neither its
    heading nor a title can stand in for saying that code was written outside the coder."""
    past.freeze(2, "Cancel.")
    past.commit("quick fix", "human", {"src/b.js": BODY})
    past.finish(2)
    section = (f"{adherence_audit.metrics.REPAIRS_HEADING}\n  1 commit changed the build lane between milestones, outside the pipeline.\n"
               "    abc1234 fixed by hand, handed over and copied in, retry after a crash, breach found afterwards\n")
    found = past.audit("All green.\n\n" + section + "\nDepartures from the method\n  none")
    assert any("does not mention" in text for text in found["confirmed"])
    hidden = section + "  Every file was built by the coder.\n"    # not a line the report writes: still read
    assert any("is not so" in text for text in past.audit(hidden)["confirmed"])


def test_what_was_not_kept_is_not_called_clean(past):
    past.freeze(2, "Cancel.")
    past.commit("[task T1] attempt 1", "coder", {"src/a.js": BODY}, Model="local")
    past.finish(2, by={})
    (past.root / ".measurement/counters").unlink()
    found = past.audit()
    assert found["confirmed"] == [] and len(found["insufficient"]) == 5    # prompt, reply, origin, runs, tests


def test_edits_hidden_in_a_coder_commit_and_outside_a_freeze(past):
    past.freeze(2, "Cancel.", **{"tests/test_a.py": "def test_a():\n    assert cancel()\n"})
    past.build("src/a.js", BODY, WORDS, reply="I could not do it.")
    past.commit("tidy", "human", {"tests/test_a.py": "def test_a():\n    pass\n"})
    past.finish(2)
    found = past.audit("A test was changed outside a freeze.")
    assert "not in the coder's reply" in found["suspected"][0] and "outside a freeze: tidy" in found["confirmed"][0]


def test_an_edit_of_part_of_a_line_is_the_coders_own(past):
    old = "".join(f"const row{i} = make(one, {i}); keep(row{i});\n" for i in range(6))
    past.commit("start", "pipeline", {"src/a.js": old})
    past.freeze(2, "Cancel.")
    blocks = "".join(f"<<<<<<< SEARCH\n(one, {i})\n=======\n(two, {i})\n>>>>>>> REPLACE\n\n" for i in range(6))
    past.build("src/a.js", old.replace("one", "two"), WORDS, reply=blocks)
    past.finish(2)
    assert past.audit()["suspected"] == []


def test_tests_that_changed_after_the_coder_tried_are_shown(past):
    past.freeze(2, "Cancel.", **{"tests/test_a.py": "def test_a():\n    assert cancel()\n"})
    past.build("src/a.js", BODY, WORDS)
    past.freeze(3, "Cancel, or not.", **{"tests/test_a.py": "def test_a():\n    pass\n"})
    past.finish(3)
    assert "changed or removed 1 test line" in past.audit()["suspected"][0]


def test_wrong_numbers_and_silent_stops_in_the_report(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    past.finish(2, subject=" — WITH ACCEPTED FLAKE (1 test)")
    counters = past.root / ".measurement/counters"
    counters.write_text("2026-12-29T09:00:00Z\texit rc=1 phase=x task=x spec=2 elapsed=5s\n" + counters.read_text())
    told = past.audit("  4 independent: the coder's own\n  9 mapped tests ran and passed in this milestone, for 1 task\n")["confirmed"]
    assert len(told) == 4, told


def test_work_from_before_a_rule_is_not_called_a_violation_of_it(past):
    past.day = "2026-09-01"
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, f"Write this:\n```js\n{BODY}\n```")
    past.finish(2)
    found = past.audit("The brief held the code.")
    assert found["confirmed"] == [] and "written down later" in found["suspected"][0]


def test_an_open_milestone_can_be_audited_before_it_ends(past):
    past.freeze(2, "Cancel.")
    past.commit("quick fix", "human", {"src/a.js": BODY})
    assert "outside the coder" in past.audit("I fixed it by hand.", "--open")["confirmed"][0]


# --- A breach stops acceptance and release, whatever the tests say (D-329) -------

HANDED = f"Write this:\n```text\n{BODY}\n```"
LATE = {"date": "2026-12-30", "spec": 2, "after": 2, "kind": "supplied-code", "files": ["src/a.js"], "by": "TPM",
        "why": "the brief held it", "approved": "leave it in", "found_late": True}


def judge(past, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / "adherence_audit.py"), "--root", str(past.root), *args],
                          capture_output=True, text=True)


def gate(past, tests="passed", spec=2):
    ledger = past.root / ".measurement/proposed.json"
    past.write(".measurement/counters", f"2026-12-29T10:00:00Z\texit rc=0 phase=x task=x spec={spec} elapsed=5s\n")
    ledger.write_text(json.dumps({"specs": {str(spec): {"tasks": {"T1": {"file": "src/a.js", "accepted_by": {
        "how": "ran", "tests": 1, "smoke": False, "spec": spec, "file_sha256": "0"}}}}}}))
    done = judge(past, "--gate", "--tests", tests, "--ledger", str(ledger))
    past.commit(f"[compliance] spec v{spec}", "pipeline", {})    # as the build does
    return done.returncode, role_exceptions.verdict(past.root, spec), done.stdout


def test_a_spec_accepted_twice_is_still_one_milestone(past):
    """Everything v62 has two [success] commits. The second one held no freeze and
    no code, so its audit judged nothing."""
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    once = past.audit()
    past.commit("[plan] constructed mechanically", "pipeline", {"tasks/plan.json": "{}"})
    past.finish(2, subject=" (plane abc)")
    assert past.audit() == once and len(once["confirmed"]) == 2
    metrics = load("metrics-report")
    assert metrics.previous_spec(past.root, "HEAD") == 1
    assert [f["file"] for f in metrics.compute_assessment(past.root, "HEAD", "")["coding"]["files"]] == ["src/a.js"]
    past.freeze(3, "More.")    # and the next milestone holds none of it
    past.build("src/b.js", BODY, WORDS)
    past.finish(3, path="src/b.js")
    assert past.audit()["confirmed"] == [] and metrics.previous_spec(past.root, "HEAD") == 2


@pytest.mark.parametrize("tests", ["passed", "passed, after a test failed once and was accepted as a flake"])
def test_green_tests_do_not_outvote_a_confirmed_breach(past, tests):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    code, said, shown = gate(past, tests)
    assert code == 1 and said["tests"] == tests and said["rules"] == "broken" and "src/a.js" in said["confirmed"][0]
    assert f"TESTS: {tests}\n" in shown and "BLUEPRINT RULES: BROKEN" in shown


def test_the_rules_verdict_says_followed_only_when_nothing_is_open(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    code, said, _ = gate(past)
    assert (code, said["rules"]) == (0, "followed")
    past.freeze(3, "Cancel.")    # only its number changed: a doubt, not a proof
    code, said, shown = gate(past, spec=3)
    assert (code, said["rules"]) == (0, "not proven") and "SUSPECTED: refreeze v3 changed nothing" in shown
    past.commit("[task T2] attempt 1", "coder", {"src/b.js": BODY})
    code, said, shown = gate(past, spec=3)
    assert (code, said["rules"]) == (0, "not proven") and "EVIDENCE MISSING: the coder's prompt for src/b.js" in shown


def test_the_ceos_yes_opens_the_gate_for_that_file_only(past):
    row = {**LATE, "after": 1, "found_late": False}
    past.freeze(2, "Cancel.", **{str(role_exceptions.RECORD): json.dumps(row) + "\n"})
    past.build("src/a.js", BODY, HANDED)
    code, said, _ = gate(past)
    assert (code, said["rules"]) == (0, "excepted")
    past.commit("quick help", "human", {"src/b.js": BODY})
    code, said, _ = gate(past)
    assert (code, said["rules"]) == (1, "broken") and "src/b.js" in said["confirmed"][0]


@pytest.mark.parametrize("fault", ["no freeze", "unreadable approvals", "cut history", "lost history", "unreadable ledger"])
def test_an_audit_that_did_not_finish_is_not_compliance(past, tmp_path, fault):
    if fault != "no freeze":
        past.freeze(2, "Cancel.")
        past.build("src/a.js", BODY, WORDS)
        assert gate(past)[0] == 0    # a clean verdict stands, and must not survive
    if fault == "unreadable approvals":
        past.commit("damage", "human", {str(role_exceptions.RECORD): "nonsense\n"})
    if fault == "cut history":
        git(tmp_path, "clone", "-q", "--depth", "4",    # the freeze is there, what came before it is not
            f"file://{past.root}", "cut")
        past.root = tmp_path / "cut"
    if fault == "lost history":    # git answers with an error, which must not read as "nothing found"
        built = git(past.root, "log", "-1", "--format=%T", "--grep=attempt 1").strip()
        (past.root / ".git/objects" / built[:2] / built[2:]).unlink()
        done = judge(past, "--gate", "--tests", "passed")
        assert done.returncode == 3 and role_exceptions.verdict(past.root, 2)["rules"] == "not audited", done.stdout
        return
    if fault == "unreadable ledger":
        done = judge(past, "--gate", "--tests", "passed", "--ledger", str(tmp_path / "none.json"))
        assert done.returncode == 3 and role_exceptions.verdict(past.root, 2)["rules"] == "not audited"
        return
    past.write("scripts/.approved/VERSION", "2\n")
    code, said, shown = gate(past)
    assert code == 3 and said["rules"] == "not audited" and "did not finish" in said["insufficient"][0]
    assert "TESTS: passed" in shown and "this is not compliance" in shown


def test_a_missing_or_damaged_verdict_is_never_read_as_a_good_one(tmp_path):
    for text in (None, "{", '{"specs": {"2": {"tests": "passed", "rules": "fine"}}}', '{"specs": {}}', "[]"):
        if text is not None:
            (tmp_path / role_exceptions.VERDICTS).write_text(text)
        assert role_exceptions.verdict(tmp_path, 2) is None
    assert "NOT AUDITED" in "\n".join(role_exceptions.two_verdicts(None))


def published(past, spec=None):
    base = git(past.root, "rev-list", "--max-parents=0", "HEAD").strip()
    return judge(past, "--release", spec or f"{base}..HEAD")


def test_a_breach_stops_the_release_until_the_ceo_has_spoken(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    clean = {"tests": "passed", "rules": "followed", **{kind: [] for kind in adherence_audit.KINDS}}
    past.commit("a kinder record", "human", {str(role_exceptions.VERDICTS): json.dumps({"specs": {"2": clean}})})
    done = published(past)    # judged again: the record is not asked
    assert done.returncode == 1 and "BLOCKED v2: the coder was handed code for src/a.js" in done.stdout
    # The publication gate and CI both come through here, in report mode too.
    guard = subprocess.run([sys.executable, str(SCRIPTS / "check-app-guard.py"), "--rev", "HEAD~3..HEAD"], cwd=past.root,
                           capture_output=True, text=True)
    assert guard.returncode == 1 and "[report]" in guard.stdout and "whatever the tests say" in guard.stdout
    for wrong in ({"approved": ""}, {"files": ["src/b.js"]}, {"kind": "direct-change"}, {"spec": 1}):
        past.commit("told", "human", {str(role_exceptions.RECORD): json.dumps({**LATE, **wrong}) + "\n"})
        assert published(past).returncode == 1, wrong
    past.commit("told", "human", {str(role_exceptions.RECORD): json.dumps(LATE) + "\n"})
    done = published(past)
    assert done.returncode == 0 and "accepted by the CEO afterwards" in done.stdout
    assert past.audit("It was handed to the coder, a breach.")["confirmed"]    # it stays a breach


def test_a_release_is_stopped_by_what_cannot_be_judged(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    past.finish(2)
    assert published(past).returncode == 0
    assert "0 milestone(s) judged" in published(past, "HEAD..HEAD").stdout
    past.finish(4)    # accepted without a freeze
    assert "v4 could not be audited" in published(past).stdout and published(past).returncode == 1
    assert published(past, "nowhere..HEAD").returncode != 0


def test_an_unfinished_milestone_is_judged_when_it_is_published(past):
    past.freeze(2, "Cancel.")
    past.commit("quick help", "human", {"src/a.js": BODY})
    done = published(past)
    assert done.returncode == 1 and "BLOCKED v2: code written outside the coder" in done.stdout


@pytest.mark.parametrize("rules, code", [(None, 1), ("broken", 1), ("not audited", 1), ("not proven", 0), ("followed", 0)])
def test_a_squashed_milestone_needs_its_recorded_verdict(past, rules, code):
    files = {role_exceptions.LEDGER: json.dumps({"specs": {"1": {"tasks": {}}, "2": {"tasks": {}}}}), "src/a.js": BODY,
             "scripts/.approved/VERSION": "2\n"}
    if rules:
        files[role_exceptions.VERDICTS] = json.dumps({"specs": {"2": {
            "tests": "passed", "rules": rules, **{kind: [] for kind in adherence_audit.KINDS}}}})
    past.commit("The whole feature (#7)", "human", files)
    assert published(past).returncode == code


# The second review's five gaps (D-333).

def told(past, *rows):
    past.commit("[exception]", "human", {str(role_exceptions.RECORD): "".join(json.dumps(r) + "\n" for r in rows)})


@pytest.mark.parametrize("spec", [2, 3])
def test_a_breach_reported_before_a_refreeze_still_stands_after_it(past, spec):
    late = {**LATE, "spec": spec, "after": 1, "approved": ""}
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    past.freeze(3, "Cancel twice.")
    told(past, late)
    past.freeze(4, "Cancel three times.")
    code, said, _ = gate(past, spec=4)
    assert (code, said["rules"]) == (1, "broken") and "breach reported afterwards" in said["confirmed"][0]
    past.finish(4)
    assert published(past).returncode == 1
    assert "breach reported afterwards" in past.audit()["confirmed"][0]
    past.freeze(5, "Something new.")    # the next milestone does not inherit it
    past.build("src/b.js", BODY, WORDS)
    assert gate(past, spec=5)[1]["rules"] == "followed"


def test_supplied_code_is_not_washed_out_by_a_new_number(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    assert gate(past)[0] == 1
    past.freeze(3, "Cancel, and say so.")
    assert gate(past, spec=3)[0] == 1
    past.build("src/a.js", BODY + "\n// kept", WORDS, attempt=2)    # touched, not written anew
    code, said, _ = gate(past, spec=3)
    assert code == 1 and "src/a.js" in said["confirmed"][0]


def test_the_closing_report_names_a_breach_from_an_earlier_freeze(past, capsys):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    past.freeze(3, "Cancel twice.")
    past.finish(3)
    metrics = load("metrics-report")
    saved = metrics.compute_assessment(past.root, "HEAD", "")
    told(past, {**LATE, "spec": 2, "after": 1, "approved": ""})
    metrics.print_closing(past.root, saved)
    assert "FOUND AFTERWARDS: supplied-code, src/a.js" in capsys.readouterr().out


def squashed(past, rules, breaches=(), *rows):
    record = {"tests": "passed", "rules": rules, "breaches": list(breaches), **{kind: [] for kind in adherence_audit.KINDS}}
    past.commit("The whole feature (#7)", "human", {
        role_exceptions.LEDGER: json.dumps({"specs": {"1": {"tasks": {}}, "2": {"tasks": {}}}}), "src/a.js": BODY,
        "scripts/.approved/VERSION": "2\n", str(role_exceptions.VERDICTS): json.dumps({"specs": {"2": record}}),
        str(role_exceptions.RECORD): "".join(json.dumps(r) + "\n" for r in rows)})
    return published(past)


BROKEN = [{"kind": "supplied-code", "files": ["src/a.js", "src/b.js"]}]


@pytest.mark.parametrize("wrong", [{"files": ["src/a.js"]}, {"files": []}, {"kind": "direct-change", "files": ["src/a.js", "src/b.js"]},
                                   {"kind": "method", "files": []}, {"kind": "method", "files": ["src/a.js", "src/b.js"]},
                                   {"kind": "unaudited", "files": []}, {"spec": 1, "files": ["src/a.js", "src/b.js"]},
                                   {"approved": " ", "files": ["src/a.js", "src/b.js"]}])
def test_a_squashed_breach_needs_the_yes_that_names_it(past, wrong):
    assert squashed(past, "broken", BROKEN, {**LATE, **wrong}).returncode == 1


def test_the_right_yes_clears_a_squashed_breach(past):
    done = squashed(past, "broken", BROKEN, LATE, {**LATE, "files": ["src/b.js"]})    # each file named, in two rows
    assert done.returncode == 0, done.stdout


@pytest.mark.parametrize("rules, breaches", [("broken", []), ("not audited", []), ("broken", [{"kind": "supplied-code", "files": []}])])
def test_a_verdict_that_names_no_breach_is_not_cleared_by_any_approval(past, rules, breaches):
    everything = [{**LATE, "kind": kind, "files": files} for kind in ("supplied-code", "direct-change", "method")
                  for files in ([], ["src/a.js"])]
    assert squashed(past, rules, breaches, *everything).returncode == 1


def test_no_approval_of_any_kind_stands_in_for_an_audit(past):
    kinds = [*role_exceptions.KINDS, "unaudited", "not audited"]
    everything = [{**LATE, "kind": kind, "files": files} for kind in kinds for files in ([], ["src/a.js"])]
    assert "unaudited" not in role_exceptions.KINDS
    assert exception_row(past, "--kind", "unaudited", "--found-late", "--why", "x", "--by", "TPM", "--approved", "yes").returncode != 0
    assert squashed(past, "not audited", [], *everything).returncode == 1
    past.finish(4)    # accepted without a freeze, so it cannot be judged
    told(past, *({**row, "spec": 4} for row in everything))
    assert "v4 could not be audited" in published(past).stdout and published(past).returncode == 1


def exception_row(past, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / "role_exceptions.py"), "--root", str(past.root), "record", *args],
                          capture_output=True, text=True)


def test_a_breach_told_later_stops_a_squashed_release_too(past):
    assert squashed(past, "followed").returncode == 0
    told(past, {**LATE, "approved": ""})
    assert published(past).returncode == 1


def test_the_gate_writes_down_which_breach_it_was(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.commit("quick help", "human", {"src/b.js": BODY})
    said = gate(past)[1]
    assert {(b["kind"], *b["files"]) for b in said["breaches"]} == {("supplied-code", "src/a.js"), ("direct-change", "src/b.js")}


@pytest.mark.parametrize("late", [True, False])
@pytest.mark.parametrize("files", [[], ["src/a.js", "src/b.js"]])
def test_a_yes_to_another_method_is_no_yes_to_code(past, late, files):
    row = {**LATE, "kind": "method", "files": files, "found_late": late, "after": 1}
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.commit("quick help", "human", {"src/b.js": BODY})
    told(past, row)
    code, said, _ = gate(past)
    assert code == 1 and len(said["breaches"]) == 2
    past.finish(2)
    assert published(past).returncode == 1


def test_a_general_yes_does_not_settle_another_breach_told_later(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    told(past, {**LATE, "after": 1, "approved": ""}, {**LATE, "after": 1, "kind": "method", "files": [], "found_late": False})
    assert gate(past)[0] == 1


def test_a_release_reads_only_the_revision_it_releases(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    bare = git(past.root, "rev-parse", "HEAD").strip()
    base = git(past.root, "rev-list", "--max-parents=0", "HEAD").strip()
    past.write(str(role_exceptions.RECORD), json.dumps(LATE) + "\n")
    assert published(past, f"{base}..{bare}").returncode == 1, "an uncommitted yes counted"
    told(past, LATE)
    yes = git(past.root, "rev-parse", "HEAD").strip()
    assert published(past, f"{base}..{bare}").returncode == 1, "a yes from another revision counted"
    git(past.root, "checkout", "-q", bare)
    assert published(past, f"{base}..{yes}").returncode == 0, "the released revision holds the yes"
    (past.root / role_exceptions.RECORD).write_text("nonsense\n")
    assert published(past, f"{base}..{yes}").returncode == 0


def test_a_squashed_release_reads_the_verdict_of_its_own_revision(past):
    assert squashed(past, "broken", BROKEN).returncode == 1
    broken = git(past.root, "rev-parse", "HEAD").strip()
    base = git(past.root, "rev-list", "--max-parents=0", "HEAD").strip()
    git(past.root, "checkout", "-q", base)
    assert squashed(past, "followed").returncode == 0
    assert published(past, f"{base}..{broken}").returncode == 1


def test_an_unfinished_milestone_is_found_when_another_branch_is_checked_out(past):
    base = git(past.root, "rev-parse", "HEAD").strip()
    past.freeze(2, "Cancel.")
    past.commit("quick help", "human", {"src/a.js": BODY})
    tip = git(past.root, "rev-parse", "HEAD").strip()
    git(past.root, "checkout", "-q", base)
    assert "BLOCKED v2" in published(past, f"{base}..{tip}").stdout


def test_an_uncommitted_yes_does_not_open_the_gate(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.write(str(role_exceptions.RECORD), json.dumps({**LATE, "after": 1, "found_late": False}) + "\n")
    assert gate(past)[0] == 1    # the helper commits it afterwards, as `swbp exception` does
    assert gate(past)[0] == 0


def test_code_inside_the_first_freeze_is_code_by_another_role(past):
    past.freeze(2, "Cancel.", **{"src/a.js": BODY})
    past.build("src/b.js", BODY, WORDS)
    assert [c["files"] for c in role_exceptions.direct_changes(past.root, ["src/"])] == [["src/a.js"]]
    code, said, _ = gate(past)
    assert code == 1 and said["breaches"] == [{"kind": "direct-change", "files": ["src/a.js"]}]
    past.finish(2)
    assert published(past).returncode == 1 and "src/a.js" in past.audit("by hand")["confirmed"][0]
    files = load("metrics-report").compute_assessment(past.root, "HEAD", "")["coding"]["files"]
    assert [f["file"] for f in files if f["class"] == "direct"] == ["src/a.js"]


def test_code_in_the_very_first_commit_of_a_repository_counts_too(tmp_path):
    past = History.__new__(History)
    past.root, past.day = tmp_path / "new", "2026-12-29"
    past.root.mkdir()
    git(past.root, "init", "-q")
    past.freeze(1, "Start.", **{"src/a.js": BODY})
    assert gate(past, spec=1)[1]["breaches"] == [{"kind": "direct-change", "files": ["src/a.js"]}]


# Code that only a merge holds. The sides are the pipeline's own, so nothing else can be the reason.

ROWS = "".join(f"const row{i} = {i};\n" for i in range(12))


def merge(past, ours, theirs, result=None):
    """Two sides from here, then their merge. `result` is what the person who merges leaves."""
    git(past.root, "checkout", "-q", "-b", "side")
    past.commit("side work", "pipeline", theirs)
    git(past.root, "checkout", "-q", "-")
    past.commit("main work", "pipeline", ours)
    joined = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "--no-commit", "side"],
                            cwd=past.root, capture_output=True, text=True)
    assert result is not None or joined.returncode == 0, joined.stdout
    past.commit("Merge side", "pipeline", result or {})    # the role it claims does not help it
    assert len(git(past.root, "log", "-1", "--format=%P").split()) == 2


def row(number, text):
    return ROWS.replace(f"const row{number} = {number};", text)


MERGES = {    # ours, theirs, what was left, and whether the merge added or lost something of its own
    "two edits that fit together": (row(1, "one();"), row(10, "ten();"), None, False),
    "one side chosen": (row(5, "ours();"), row(5, "theirs();"), row(5, "theirs();"), False),
    "both sides kept": (row(5, "ours();"), row(5, "theirs();"), row(5, "ours();\ntheirs();"), False),
    "a new line": (row(5, "ours();"), row(5, "theirs();"), row(5, "both(ours, theirs);"), True),
    "a new line without a conflict": (row(1, "one();"), row(10, "ten();"),
                                      row(1, "one();").replace("const row10 = 10;", "ten();\nextra();"), True),
    "a line lost that both kept": (row(5, "ours();"), row(5, "theirs();"),
                                   row(5, "ours();").replace("const row9 = 9;\n", ""), True),
}


@pytest.mark.parametrize("name", MERGES)
def test_only_what_a_merge_itself_does_is_held_against_it(past, name):
    ours, theirs, result, breach = MERGES[name]
    past.commit("start", "pipeline", {"src/a.js": ROWS})
    past.freeze(2, "Cancel.")
    past.build("src/b.js", BODY, WORDS)
    merge(past, {"src/a.js": ours}, {"src/a.js": theirs}, result and {"src/a.js": result})
    assert [c["files"] for c in role_exceptions.direct_changes(past.root, ["src/"])] == ([["src/a.js"]] if breach else [])
    code, said, _ = gate(past)
    assert code == int(breach) and said["breaches"] == ([{"kind": "direct-change", "files": ["src/a.js"]}] if breach else [])


def test_a_merge_that_follows_a_rename_adds_nothing(past):
    past.commit("start", "pipeline", {"src/a.js": ROWS})
    past.freeze(2, "Cancel.")
    git(past.root, "checkout", "-q", "-b", "side")
    git(past.root, "mv", "src/a.js", "src/c.js")
    past.commit("renamed", "pipeline", {})
    git(past.root, "checkout", "-q", "-")
    past.commit("edited", "pipeline", {"src/a.js": row(3, "three();")})
    git(past.root, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "-m", "Merge side", "side")
    assert "three();" in (past.root / "src/c.js").read_text()
    assert role_exceptions.merged_code(past.root, "HEAD", ["src/"]) == []


def test_a_file_that_only_the_merge_holds_needs_the_ceos_yes(past):
    past.freeze(2, "Cancel.")
    past.build("src/b.js", BODY, WORDS)
    merge(past, {"notes.txt": "a\n"}, {"other.txt": "b\n"}, {"src/new.js": BODY})
    assert gate(past)[1]["breaches"] == [{"kind": "direct-change", "files": ["src/new.js"]}]
    told(past, {**LATE, "after": 1, "kind": "direct-change", "files": ["src/new.js"], "found_late": False})
    code, said, _ = gate(past)
    # The approval was typed by a person, so no model is named for it: not proven, and nothing broken.
    assert code == 0 and said["breaches"] == [] and said["confirmed"] == [], said
    assert "while merging" in said["approved"][0]


def test_a_test_changed_while_merging_is_a_frozen_test_changed(past):
    check = "def test_a():\n    assert cancel()\n"
    past.freeze(2, "Cancel.", **{"tests/test_a.py": check})
    past.build("src/b.js", BODY, WORDS)
    merge(past, {"notes.txt": "a\n"}, {"other.txt": "b\n"}, {"tests/test_a.py": "def test_a():\n    pass\n"})
    assert gate(past)[1]["breaches"] == [{"kind": "method", "files": ["tests/test_a.py"]}]


SPEC_FILES = {"VERSION": "02\n", "frozen-manifest": "0  tests/test_a.py\n", "DELTA-v2.json": "{}\n", "ERD-DELTA.md": "Anything.\n",
              "ERD-DELTA-v2.md": "Anything.\n", "PRD.md": "Anything.\n"}


@pytest.mark.parametrize("name", SPEC_FILES)
def test_no_file_of_the_frozen_spec_may_be_written_while_merging(past, name):
    """Version, checksum list and change documents too: the checksum list does not cover itself,
    the version or DELTA-vN.json, and the next freeze writes it anew."""
    past.freeze(2, "Cancel.")
    past.build("src/b.js", BODY, WORDS)
    merge(past, {"notes.txt": "a\n"}, {"other.txt": "b\n"}, {"scripts/.approved/" + name: SPEC_FILES[name]})
    assert gate(past)[1]["breaches"] == [{"kind": "method", "files": ["scripts/.approved/" + name]}]


def test_taking_one_sides_spec_while_merging_is_no_breach(past):
    past.freeze(2, "Cancel.")
    past.build("src/b.js", BODY, WORDS)
    path = "scripts/.approved/frozen-manifest"
    merge(past, {path: "1  tests/test_a.py\n"}, {path: "2  tests/test_a.py\n"}, {path: "2  tests/test_a.py\n"})
    assert gate(past)[1]["breaches"] == []


LISTED = "scripts/.approved/frozen-manifest"
ONE, TWO = "tests/test_one.py", "tests/test_two.py"
MIDDLE = "".join(f"{i}  tests/same{i}.py\n" for i in range(9))
OURS = {LISTED: f"1  {ONE}\n{MIDDLE}", ONE: "def test_one():\n    assert one()\n"}
THEIRS = {LISTED: f"{MIDDLE}2  {TWO}\n", TWO: "def test_two():\n    assert two()\n"}


@pytest.mark.parametrize("result, wrong", [
    (None, {LISTED}),                                                     # git joins the two lists without a word
    ({LISTED: f"1  {ONE}\n{MIDDLE}2  {TWO}\n"}, {LISTED}),                 # by hand: every line stood on some side
    ({LISTED: OURS[LISTED]}, {TWO}),                                      # one side's list, with a test of the other
    ({LISTED: OURS[LISTED], TWO: None}, set()),                           # one side as a whole
])
def test_two_freezes_cannot_be_joined_line_by_line(past, result, wrong):
    past.commit("start", "pipeline", {LISTED: MIDDLE})
    past.freeze(2, "Cancel.")
    past.build("src/b.js", BODY, WORDS)
    if result and TWO in result:
        git(past.root, "checkout", "-q", "-b", "side")
        past.commit("side work", "pipeline", THEIRS)
        git(past.root, "checkout", "-q", "-")
        past.commit("main work", "pipeline", OURS)
        git(past.root, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-commit", "-X", "ours", "side")
        (past.root / TWO).unlink()
        past.commit("Merge side", "pipeline", {LISTED: OURS[LISTED]})
    else:
        merge(past, OURS, THEIRS, result)
    found = {file for breach in gate(past)[1]["breaches"] for file in breach["files"]}
    assert found >= wrong and bool(found) == bool(wrong)


def test_the_version_of_one_freeze_with_the_list_of_another_is_a_mixture(past):
    version = "scripts/.approved/VERSION"
    past.freeze(2, "Cancel.")
    merge(past, {version: "3\n", LISTED: "3  x\n"}, {version: "4\n", LISTED: "4  x\n"}, {version: "4\n", LISTED: "3  x\n"})
    assert role_exceptions.merged_spec(past.root, "HEAD") == [version]


@pytest.mark.parametrize("name", ["DELTA-v2.json", "PRD-DELTA-v2.md", "ERD.md", "contracts.json"])
def test_a_spec_put_together_from_whole_files_of_both_sides_is_refused(past, name):
    """Every file is exactly some parent's, and the checksum list does not name this one."""
    file = "scripts/.approved/" + name
    past.freeze(2, "Cancel.", **{LISTED: "0  x\n"})
    past.build("src/b.js", BODY, WORDS)
    ours, theirs = {LISTED: "1  x\n", file: "ours\n"}, {LISTED: "2  x\n", file: "theirs\n"}
    merge(past, ours, theirs, {LISTED: ours[LISTED], file: theirs[file]})
    for path in (LISTED, file):
        blob = git(past.root, "rev-parse", f"HEAD:{path}")
        assert blob in [git(past.root, "rev-parse", f"HEAD^{side}:{path}") for side in (1, 2)]
    assert file not in (past.root / LISTED).read_text()
    code, said, _ = gate(past)
    assert code == 1 and said["breaches"][0]["kind"] == "method" and len(said["breaches"][0]["files"]) == 1


def test_a_scope_file_that_only_one_side_has_belongs_to_its_freeze(past):
    past.freeze(2, "Cancel.")
    past.build("src/b.js", BODY, WORDS)
    file = "scripts/.approved/DELTA-v3.json"
    merge(past, {LISTED: "1  x\n"}, {LISTED: "2  x\n", file: "{}\n"}, {LISTED: "1  x\n"})
    assert role_exceptions.merged_spec(past.root, "HEAD") == [file]


def test_the_merge_that_brings_a_finished_milestone_home_is_judged_at_release(past):
    past.commit("start", "pipeline", {"src/a.js": ROWS})
    base = git(past.root, "rev-parse", "HEAD").strip()
    git(past.root, "checkout", "-q", "-b", "feature")
    past.freeze(2, "Cancel.")
    past.build("src/b.js", BODY, WORDS)
    past.commit("[plan] rows", "pipeline", {"src/a.js": row(5, "feature();")})
    past.finish(2)
    git(past.root, "checkout", "-q", "-")
    past.commit("main work", "pipeline", {"src/a.js": row(5, "main();")})
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-commit", "feature"],
                   cwd=past.root, capture_output=True)
    past.commit("Merge feature", "human", {"src/a.js": row(5, "main(feature);")})
    done = published(past, f"{base}..HEAD")
    assert done.returncode == 1 and "BLOCKED v2: code written outside the coder, while merging: src/a.js" in done.stdout
    told(past, {**LATE, "kind": "direct-change", "files": ["src/b.js"]})
    assert published(past, f"{base}..HEAD").returncode == 1
    told(past, {**LATE, "kind": "direct-change", "files": ["src/a.js"]})
    assert published(past, f"{base}..HEAD").returncode == 0


# A closing report that is not true (D-333). The breach itself has the CEO's yes, so only the report is in the way.

TRUE = "The coder was handed the finished code of src/a.js. That was a breach."


def reported(past, text, commit=True):
    (past.root / "told.txt").write_text(text)
    done = judge(past, "--record-report", str(past.root / "told.txt"))
    (past.root / "told.txt").unlink()
    assert done.returncode in (0, 1), done.stderr
    if commit:
        past.commit("[report] what the CEO was told", "human", {})
    row = role_exceptions.report_of(past.root, 2, "HEAD") if commit else None
    assert row is None or done.returncode == int(bool(row["false"]))
    return row


@pytest.fixture(scope="session")
def settled_template(tmp_path_factory):
    """The settled history, built once per test worker (C11b). Every test still
    gets its own copy, so no test sees another's changes."""
    past = History(tmp_path_factory.mktemp("settled") / "past")
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    told(past, LATE)
    assert published(past).returncode == 0 and "NOT CHECKED: no closing report was kept" in published(past).stdout
    return past.root


@pytest.fixture
def settled(tmp_path, settled_template):
    return History.copy_of(settled_template, tmp_path / "past")


@pytest.mark.parametrize("false", ["Every file was built by the coder. Nothing was handed over.", "All green.",
                                   TRUE + "\n  4 independent: the coder's own\n", TRUE + "\n  9 mapped tests ran and passed\n"])
def test_a_false_report_stops_the_release_until_a_true_one_is_recorded(settled, false):
    assert reported(settled, false)["false"]
    stopped = published(settled)
    assert stopped.returncode == 1 and "BLOCKED v2: the closing report is not true" in stopped.stdout
    told(settled, LATE, *({**LATE, "kind": kind, "files": files} for kind in role_exceptions.KINDS
                          for files in ([], ["src/a.js"], [str(role_exceptions.REPORTS)])))
    assert published(settled).returncode == 1, "an approval stood in for a true report"
    (settled.root / role_exceptions.REPORTS).unlink()
    settled.commit("tidy", "human", {})
    assert published(settled).returncode == 1, "taking the report away settled it"
    reported(settled, TRUE, commit=False)
    assert published(settled).returncode == 1, "a correction that is not committed counted"
    settled.commit("[report] corrected", "human", {})
    assert published(settled).returncode == 0


@pytest.mark.parametrize("unclear", ["I handed over some lines. All files of the card were built by the coder.",
                                     "Every file was built by the coder. I supplied src/a.js.",
                                     "Handed over: some. Not every file was built by the coder.",
                                     "src/a.js is done and works."])
def test_words_with_a_second_reading_are_shown_and_stop_nothing(settled, unclear):
    row = reported(settled, unclear)
    assert row["false"] == [] and row["unclear"]
    done = published(settled)
    assert done.returncode == 0 and "SUSPECTED, not proven" in done.stdout


def test_a_report_against_a_mere_suspicion_is_not_called_false(past):
    brief = "\n".join(f"[{i}] The line is {line.strip()}" for i, line in enumerate(BODY.splitlines(), 1))
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, brief)
    past.finish(2)
    row = reported(past, "Every file was built by the coder.")
    assert row["false"] == [] and row["unclear"] and published(past).returncode == 0


def test_a_milestone_without_a_closing_report_is_shown_as_not_checked(past):
    """No closing report kept: the release says so rather than passing in silence."""
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    told(past, LATE)
    done = published(past)
    assert done.returncode == 0 and "NOT CHECKED: no closing report was kept" in done.stdout


@pytest.mark.parametrize("mine", [True, False])
def test_the_report_the_build_saved_counts_for_its_own_milestone_only(settled, mine):
    sha = git(settled.root, "log", "-1", "--format=%H", "--grep=^.success. spec v2").strip()
    settled.write(".measurement/closing-v2.txt", "Every file was built by the coder.")
    settled.write(".measurement/assessment-v2.json", json.dumps({"milestone_sha": sha if mine else "0" * 40}))
    assert published(settled).returncode == int(mine)
    reported(settled, TRUE)
    assert published(settled).returncode == 0


def one_stopped(past, hour="09"):
    counters = past.root / ".measurement/counters"
    counters.write_text(f"2026-12-29T{hour}:00:00Z\texit rc=1 phase=x task=x spec=2 elapsed=5s\n" + counters.read_text())


def test_a_false_report_stays_false_where_the_evidence_is_not_kept(settled):
    one_stopped(settled)
    silent = "it does not say that 1 run(s) stopped"
    assert reported(settled, TRUE)["false"] == [silent]
    (settled.root / ".measurement/counters").unlink()    # as in CI
    assert published(settled).returncode == 1 and silent in published(settled).stdout
    assert reported(settled, TRUE + " It works.")["false"] == [silent], "another silent text passed for a correction"
    kept = json.loads((settled.root / role_exceptions.REPORTS).read_text())
    kept["specs"]["2"].update({"false": [], "evidence": {"stopped": []}})
    settled.commit("a kinder record", "human", {str(role_exceptions.REPORTS): json.dumps(kept)})
    assert published(settled).returncode == 1, "the finding was edited away"
    assert reported(settled, TRUE + " One run stopped.")["false"] == []
    assert published(settled).returncode == 0


def test_a_recorded_finding_counts_even_when_nothing_here_repeats_it(settled):
    """Whatever it was found on: the release cannot find it again, and does not have to."""
    row = {**reported(settled, TRUE), "false": ["something only the build could see"]}
    settled.commit("found by the build", "human", {str(role_exceptions.REPORTS): json.dumps({"specs": {"2": row}})})
    settled.commit("edited", "human", {str(role_exceptions.REPORTS): json.dumps({"specs": {"2": {**row, "false": []}}})})
    done = published(settled)
    assert done.returncode == 1 and "something only the build could see" in done.stdout


@pytest.mark.parametrize("said, false", [
    ("The milestone finished in 2 build runs, 0 stopped.", True), ("No build run failed.", True), ("None of the 2 runs stopped.", True),
    ("Zero runs were stopped.", True),
    ("The milestone finished in 2 build runs, 1 stopped.", False), ("One run stopped.", False),
])
def test_a_stated_number_of_stopped_runs_is_checked(settled, said, false):
    one_stopped(settled)
    row = reported(settled, f"{TRUE} {said}")
    assert row["false"] == (["it says 0 run(s) stopped; the record shows 1"] if false else []) and row["unclear"] == []
    (settled.root / ".measurement/counters").unlink()    # as in CI
    assert published(settled).returncode == int(false)


@pytest.mark.parametrize("said", ["3 runs stopped.", "At least 1 run stopped.", "1 stopped on lint. No run failed on tests."])
def test_a_number_that_need_not_be_wrong_is_only_a_doubt(settled, said):
    one_stopped(settled)
    one_stopped(settled, "08")
    row = reported(settled, f"{TRUE} {said}")
    assert row["false"] == [] and len(row["unclear"]) == 1


def test_no_test_failed_says_nothing_about_runs(settled):
    one_stopped(settled)
    assert reported(settled, TRUE + " One run stopped. No tests failed.")["false"] == []


def recorded_for(past, text, *args):
    (past.root / "told.txt").write_text(text)
    done = judge(past, "--record-report", str(past.root / "told.txt"), *args)
    (past.root / "told.txt").unlink()
    if done.returncode == 2:
        return done.stderr
    past.commit("[report]", "human", {})
    return role_exceptions.report_of(past.root, 2, "HEAD")["candidate"]


def candidate(past, rev="HEAD"):
    success = git(past.root, "log", "-1", "--first-parent", "--format=%H", "--grep=^.success. spec v2", rev).strip()
    return git(past.root, "rev-parse", success + "^").strip()


def test_a_correction_goes_to_the_latest_acceptance_of_the_spec(settled):
    first = candidate(settled)
    settled.commit("[plan] once more", "pipeline", {"tasks/plan.json": "{}"})
    settled.finish(2)
    assert recorded_for(settled, TRUE, "--milestone", "v2") == candidate(settled) != first
    assert published(settled).returncode == 0


def test_a_correction_goes_to_this_branch_and_not_to_another(past):
    git(past.root, "checkout", "-q", "-b", "other")
    past.freeze(2, "Another change.")
    past.build("src/b.js", BODY, WORDS)
    past.finish(2, path="src/b.js")    # older, and on another branch
    elsewhere = candidate(past)
    git(past.root, "checkout", "-q", "-")
    assert "was not accepted on this branch" in recorded_for(past, "It works.", "--milestone", "v2")
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    past.finish(2)
    mine = candidate(past)
    assert recorded_for(past, "It works.", "--milestone", "v2") == mine != elsewhere
    assert published(past).returncode == 0


def test_after_a_merge_the_branchs_own_acceptance_counts(past):
    git(past.root, "checkout", "-q", "-b", "side")
    past.freeze(2, "Another change.")
    past.build("src/b.js", BODY, WORDS)
    past.finish(2, path="src/b.js")
    git(past.root, "checkout", "-q", "-")
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    past.finish(2)
    mine = git(past.root, "rev-parse", "HEAD").strip()
    git(past.root, "checkout", "-q", "side")
    past.day = "2026-12-30"
    past.finish(2, path="src/b.js")    # the later one by date
    theirs = git(past.root, "rev-parse", "HEAD").strip()
    git(past.root, "checkout", "-q", "-")
    git(past.root, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "-s", "ours", "--no-ff", "-m", "Merge side", "side")
    assert adherence_audit.successes(past.root, "HEAD")[2] == mine
    assert recorded_for(past, "It works.") == recorded_for(past, "It works.", "--milestone", "v2") == git(past.root, "rev-parse", mine + "^").strip()
    assert adherence_audit.successes(past.root, "side")[2] == theirs
    git(past.root, "checkout", "-q", "-b", "line", mine + "~1")    # a branch that has it only through a merge
    git(past.root, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "-s", "ours", "--no-ff", "-m", "Merge side", "side")
    assert adherence_audit.successes(past.root, "HEAD")[2] == theirs


def two_branches(past, theirs, needs=False, report="", ours=WORDS, our_report="", path="src/b.js", our_needs=False):
    """v2 accepted here, and v2 with other work accepted on a side branch, then merged. Returns this
    branch before the merge, which is what is already published in an incremental check."""
    git(past.root, "checkout", "-q", "-b", "side")
    past.freeze(2, "Another change.")
    past.build(path, BODY, theirs)
    past.finish(2, path=path, needs=needs)
    if report:
        recorded_for(past, report)
    git(past.root, "checkout", "-q", "-")
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, ours)
    past.finish(2, needs=our_needs)
    if our_report:
        recorded_for(past, our_report)
    before = git(past.root, "rev-parse", "HEAD").strip()
    git(past.root, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "-s", "ours", "--no-ff", "-m", "Merge side", "side")
    return before


def test_two_milestones_with_one_number_are_both_judged(past):
    two_branches(past, HANDED)
    done = published(past)
    assert done.returncode == 1 and "BLOCKED v2 (accepted on a merged branch" in done.stdout and "src/b.js" in done.stdout
    assert "2 milestone(s) judged" in done.stdout


def test_two_clean_milestones_with_one_number_pass(past):
    two_branches(past, WORDS)
    assert published(past).returncode == 0 and "2 milestone(s) judged" in published(past).stdout


@pytest.mark.parametrize("report, code", [("", 1), ("The coder wrote it.", 0), ("  7 independent: the coder's own\n", 1)])
def test_the_other_milestone_brings_its_own_report(past, report, code):
    two_branches(past, WORDS, needs=True, report=report)
    # What the merge kept is this branch's record; the other report is in the history that came in.
    assert published(past).returncode == code


def work_of(past, rev):
    success = git(past.root, "log", "-1", "--first-parent", "--format=%H", "--grep=^.success. spec v2", rev).strip()
    return git(past.root, "rev-parse", success + "^").strip()


def joined(past, *rows):
    """Both sides' approvals, as a merge of the record leaves them."""
    told(past, *rows)
    return past


@pytest.mark.parametrize("bound", [True, False])
def test_an_approval_for_one_milestone_never_clears_the_other_with_its_number(past, bound):
    """The same file, the same kind, the same number; only this branch's breach has the CEO's yes."""
    before = two_branches(past, HANDED, ours=HANDED, path="src/a.js")
    mine, theirs = work_of(past, before), work_of(past, "side")
    joined(past, {**LATE, **({"work": mine} if bound else {})})
    done = published(past)
    assert done.returncode == 1 and "BLOCKED v2 (accepted on a merged branch" in done.stdout
    assert ("BLOCKED v2: " in done.stdout) is not bound, "a yes that does not say which work it means settled one"
    assert published(past, f"{before}..HEAD").returncode == 1, "the published milestone's yes cleared the new one"
    joined(past, {**LATE, "work": mine}, {**LATE, "work": theirs})
    assert published(past).returncode == 0 and published(past, f"{before}..HEAD").returncode == 0


def test_an_approval_given_during_one_build_is_not_the_others(past):
    during = {**LATE, "after": 1, "found_late": False}
    before = two_branches(past, HANDED, ours=WORDS, path="src/a.js")
    joined(past, during)    # not on record when either was accepted
    assert published(past).returncode == 1 and published(past, f"{before}..HEAD").returncode == 1


def test_the_approval_each_branch_had_when_it_was_accepted_stays_its_own(past):
    during = {**LATE, "after": 1, "found_late": False, "approved": "yes, on the side branch"}
    git(past.root, "checkout", "-q", "-b", "side")
    past.freeze(2, "Another change.")
    told(past, during)
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    git(past.root, "checkout", "-q", "-")
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    git(past.root, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "-s", "ours", "--no-ff", "-m", "Merge side", "side")
    told(past, during)
    done = published(past)
    assert done.returncode == 1 and "BLOCKED v2: " in done.stdout and "BLOCKED v2 (accepted" not in done.stdout


def test_a_late_approval_records_which_work_it_means(past):
    def approve(*args):
        return exception_row(past, "--kind", "supplied-code", "--files", "src/a.js", "--found-late", "--spec", "2", "--why", "x",
                             "--by", "TPM", "--approved", "leave it", *args)
    before = two_branches(past, HANDED, ours=HANDED, path="src/a.js")
    refused = approve()
    assert refused.returncode != 0 and "--work" in refused.stderr
    assert approve("--work", git(past.root, "rev-parse", "HEAD").strip()).returncode != 0, "it is not an accepted milestone"
    success = git(past.root, "log", "-1", "--format=%H", "--grep=^.success. spec v2", "side").strip()
    assert approve("--work", success).returncode == 0
    past.commit("[exception]", "human", {})
    assert role_exceptions.records(past.root)[-1]["work"] == work_of(past, "side")
    done = published(past)
    assert done.returncode == 1 and "BLOCKED v2: " in done.stdout and "BLOCKED v2 (accepted" not in done.stdout
    # The record of that number changed, so both works are judged again: the published one still has no yes of its own.
    done = published(past, f"{before}..HEAD")
    assert done.returncode == 1 and done.stdout.count("BLOCKED") == 1
    assert approve("--work", git(past.root, "log", "-1", "--format=%H", "--grep=^.success. spec v2", before).strip()).returncode == 0
    past.commit("[exception]", "human", {})
    assert published(past).returncode == 0 and published(past, f"{before}..HEAD").returncode == 0


@pytest.mark.parametrize("said", ["0 failed runs.", "No failed build runs.", "No tests failed.", "No mapped test failed."])
def test_words_that_hide_a_stopped_run_are_false(settled, said):
    one_stopped(settled)
    assert len(reported(settled, f"{TRUE} {said}")["false"]) == 1
    assert published(settled).returncode == 1


@pytest.mark.parametrize("said", ["1 failed run.", "One run failed. No tests failed."])
def test_words_that_tell_of_the_stopped_run_are_true(settled, said):
    one_stopped(settled)
    row = reported(settled, f"{TRUE} {said}")
    assert row["false"] == [] and row["unclear"] == [] and published(settled).returncode == 0


def test_an_incremental_check_reads_each_milestones_own_report(past):
    """The record at the tip is this branch's, whose milestone is already published."""
    before = two_branches(past, WORDS, needs=True, report="The coder wrote it.", our_report="It works.")
    assert published(past).returncode == 0
    done = published(past, f"{before}..HEAD")
    assert done.returncode == 0 and "1 milestone(s) judged" in done.stdout, done.stdout


def test_one_milestones_need_for_a_report_is_not_the_others(past):
    """The published one had to have a report; the one merged in was accepted before that rule."""
    before = two_branches(past, WORDS, our_needs=True, our_report="It works.")
    done = published(past, f"{before}..HEAD")
    assert done.returncode == 0 and "1 milestone(s) judged" in done.stdout, done.stdout


def test_an_incremental_check_still_stops_on_the_others_false_or_missing_report(tmp_path):
    for name, report in (("false", "  7 independent: the coder's own\n"), ("missing", "")):
        past = History(tmp_path / name)
        before = two_branches(past, WORDS, needs=True, report=report, our_report="It works.")
        assert published(past, f"{before}..HEAD").returncode == 1, name


def later(past, base):
    """What is said when only what came after `base` is pushed; all of the history has to agree."""
    done = published(past, f"{base}..HEAD")
    assert done.returncode == published(past).returncode, done.stdout
    return done


def here(past):
    return git(past.root, "rev-parse", "HEAD").strip()


def test_a_report_that_turns_false_after_publication_stops_the_later_push(settled):
    recorded_for(settled, "It works.")
    base = here(settled)
    recorded_for(settled, "  7 independent: the coder's own\n")
    done = later(settled, base)
    assert done.returncode == 1 and "the closing report is not true" in done.stdout
    recorded_for(settled, TRUE)
    assert later(settled, base).returncode == 0


def test_an_edited_report_is_judged_by_its_words_in_a_later_push(settled):
    row = reported(settled, TRUE)
    base = here(settled)
    settled.commit("edited", "human", {str(role_exceptions.REPORTS): json.dumps({"specs": {"2": {**row, "accepted": "0" * 64}}})})
    assert later(settled, base).returncode == 1


@pytest.mark.parametrize("found_late", [True, False])
def test_an_approval_taken_out_after_publication_stops_the_later_push(past, found_late):
    yes = LATE if found_late else {**LATE, "after": 1, "found_late": False}
    past.freeze(2, "Cancel.")
    if not found_late:
        told(past, yes)
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    if found_late:
        told(past, yes)
    base = here(past)
    assert published(past).returncode == 0
    told(past)
    assert later(past, base).returncode == 1
    told(past, yes)
    assert later(past, base).returncode == 0


def test_a_breach_told_after_publication_stops_the_later_push(settled):
    base = here(settled)
    told(settled, {**LATE, "approved": ""})
    assert later(settled, base).returncode == 1
    told(settled, LATE)
    assert later(settled, base).returncode == 0


def test_a_later_push_judges_only_the_milestone_whose_records_changed(past):
    """v2 was published with a breach that nobody settled; v3's report says nothing about v2."""
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    past.freeze(3, "More.")
    past.build("src/b.js", BODY, WORDS)
    past.finish(3, path="src/b.js")
    base = here(past)
    (past.root / "told.txt").write_text("The coder wrote it.")
    assert judge(past, "--record-report", str(past.root / "told.txt")).returncode == 0
    past.commit("[report]", "human", {})
    done = published(past, f"{base}..HEAD")
    assert done.returncode == 0 and "1 milestone(s) judged" in done.stdout, done.stdout
    base = here(past)
    past.commit("notes", "human", {"notes.md": "x"})
    assert "0 milestone(s) judged" in published(past, f"{base}..HEAD").stdout
    told(past, {**LATE, "files": ["src/z.js"]})    # v2 again, and with it what was open there
    assert "BLOCKED v2: the coder was handed code" in published(past, f"{base}..HEAD").stdout


def test_a_changed_record_is_judged_for_each_work_with_that_number(past):
    """The published one's approval goes; the one merged in earlier has nothing against it."""
    two_branches(past, WORDS, ours=HANDED)
    yes = {**LATE, "work": work_of(past, "HEAD")}
    told(past, yes)
    base = here(past)
    assert published(past).returncode == 0
    told(past)
    done = later(past, base)
    assert done.returncode == 1 and "2 milestone(s) judged" in done.stdout


def test_a_later_push_judges_a_squashed_milestone_by_its_changed_records(past):
    squashed(past, "broken", BROKEN, {**LATE, "files": ["src/a.js", "src/b.js"]})
    base = here(past)
    assert published(past).returncode == 0
    told(past)
    assert later(past, base).returncode == 1
    clean = {"tests": "passed", "rules": "followed", "breaches": [], **{kind: [] for kind in adherence_audit.KINDS}}
    past.commit("a kinder record", "human", {str(role_exceptions.VERDICTS): json.dumps({"specs": {"2": clean}})})
    base = here(past)
    past.commit("a worse one", "human", {str(role_exceptions.VERDICTS): json.dumps({"specs": {"2": {**clean, "rules": "not audited"}}})})
    assert later(past, base).returncode == 1


@pytest.mark.parametrize("name", [role_exceptions.REPORTS, role_exceptions.VERDICTS, role_exceptions.RECORD])
def test_a_later_push_with_an_unreadable_record_is_not_released(settled, name):
    base = here(settled)
    settled.commit("broken", "human", {str(name): "{"})
    assert published(settled, f"{base}..HEAD").returncode != 0
    settled.commit("put right", "human", {str(name): "" if name == role_exceptions.RECORD else json.dumps({"specs": {}})})
    assert published(settled, "HEAD~1..HEAD").returncode == 0


def specs_in(past, name, rev="HEAD"):
    return json.loads(role_exceptions.content(past.root, name, rev) or '{"specs": {}}')["specs"]


def verdict_on(past, rev, rules, breaches=()):
    return {"tests": "passed", "rules": rules, "judged": work_of(past, rev), "breaches": list(breaches),
            **{kind: [] for kind in adherence_audit.KINDS}}


def squashed_beside(past, rules="followed", breaches=(), bring=(), rows=(), ours=WORDS, our_rows=()):
    """v2 accepted and published here; other work, accepted as v2 on a branch, comes in as one squash commit
    with its completion row and the records in `bring`. Returns what was published, and the branch's work."""
    here_ = git(past.root, "branch", "--show-current").strip()
    git(past.root, "checkout", "-q", "-b", "side")
    past.freeze(2, "Another change.")
    past.build("src/b.js", BODY, HANDED if breaches else WORDS)
    past.finish(2, path="src/b.js", needs=True)
    recorded_for(past, "The coder was handed the finished code of src/b.js. That was a breach." if breaches else "The coder wrote it.")
    row, theirs = specs_in(past, role_exceptions.LEDGER), work_of(past, "HEAD")
    report, verdict = specs_in(past, role_exceptions.REPORTS), {"2": verdict_on(past, "HEAD", rules, breaches)}
    git(past.root, "checkout", "-q", here_)
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, ours)
    past.finish(2, needs=True)
    past.commit("verdict", "human", {str(role_exceptions.VERDICTS): json.dumps({"specs": {"2": verdict_on(past, "HEAD", "followed")}})})
    recorded_for(past, TRUE if ours == HANDED else "The coder wrote it.")
    if our_rows:
        told(past, *({**r, "work": work_of(past, "HEAD")} for r in our_rows))
    assert published(past).returncode == 0
    base = here(past)
    files = {role_exceptions.LEDGER: json.dumps({"specs": row}), "src/b.js": BODY}
    if "report" in bring:
        files[str(role_exceptions.REPORTS)] = json.dumps({"specs": report})
    if "verdict" in bring:
        files[str(role_exceptions.VERDICTS)] = json.dumps({"specs": verdict})
    if rows:
        files[str(role_exceptions.RECORD)] = "".join(json.dumps({**r, **({"work": theirs} if r.get("work") == "theirs" else {})}) + "\n" for r in rows)
    past.commit("The other feature (#8)", "human", files)
    return base


B_BREACH = [{"kind": "supplied-code", "files": ["src/b.js"]}]
B_YES = {**LATE, "files": ["src/b.js"]}


@pytest.mark.parametrize("bring, why", [((), "nobody judged it"), (("verdict",), "no closing report was recorded"),
                                        (("report",), "nobody judged it")])
def test_squashed_work_under_a_published_number_needs_its_own_verdict_and_report(past, bring, why):
    done = later(past, squashed_beside(past, bring=bring))
    assert done.returncode == 1 and "BLOCKED v2, history squashed" in done.stdout and why in done.stdout


def test_squashed_work_under_a_published_number_passes_with_its_own_records(past):
    done = later(past, squashed_beside(past, bring=("verdict", "report")))
    assert done.returncode == 0 and "v2, history squashed, recorded verdict followed" in done.stdout, done.stdout


def test_a_squashed_breach_under_a_published_number_needs_its_own_yes(tmp_path):
    for n, (rows, code) in enumerate([((), 1), ((B_YES,), 1), (({**B_YES, "work": "0" * 40},), 1), (({**B_YES, "work": "theirs"},), 0)]):
        past = History(tmp_path / str(n))
        done = later(past, squashed_beside(past, "broken", B_BREACH, ("verdict", "report"), rows))
        assert done.returncode == code, (n, done.stdout)
        assert ("BLOCKED v2, history squashed" in done.stdout) == bool(code), (n, done.stdout)


def test_a_squashed_works_yes_does_not_clear_the_published_one(past):
    """Both were handed the code of the same file. Once squashed in, the branch's yes still speaks of the branch."""
    base = squashed_beside(past, "broken", [{"kind": "supplied-code", "files": ["src/a.js"]}], ("verdict", "report"),
                           ({**LATE, "work": "theirs"},), ours=HANDED, our_rows=(LATE,))
    done = later(past, base)
    assert done.returncode == 1 and "BLOCKED v2: the coder was handed code for src/a.js" in done.stdout and "BLOCKED v2, history" not in done.stdout


def test_a_published_works_yes_is_not_held_against_the_squashed_one(past):
    done = later(past, squashed_beside(past, bring=("verdict", "report"), ours=HANDED, our_rows=(LATE,)))
    assert done.returncode == 0, done.stdout


def test_a_second_squash_under_the_same_number_is_judged_too(past):
    assert squashed(past, "followed").returncode == 0
    base = here(past)
    row = {"specs": {"1": {"tasks": {}}, "2": {"tasks": {"T1": {"file": "src/c.js"}}}}}
    past.commit("Another feature (#9)", "human", {role_exceptions.LEDGER: json.dumps(row), "src/c.js": BODY})
    done = published(past, f"{base}..HEAD")
    assert done.returncode == 1 and "nobody judged it" in done.stdout


def test_a_yes_given_after_the_breach_was_disclosed_settles_it(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, HANDED)
    past.finish(2)
    disclosed = {**LATE, "approved": ""}
    for rows, code in (((disclosed,), 1), ((disclosed, LATE), 0),
                       ((LATE, disclosed), 1),    # told again after the yes: that needs one of its own
                       ((LATE, disclosed, LATE), 0),
                       ((disclosed, {**LATE, "files": ["src/z.js"]}), 1), ((disclosed, {**LATE, "kind": "method"}), 1)):
        told(past, *rows)
        assert published(past).returncode == code, rows


def test_a_yes_after_the_disclosure_settles_a_squashed_breach_in_that_order_only(past):
    named = [{"kind": "supplied-code", "files": ["src/a.js"]}]
    assert squashed(past, "broken", named, {**LATE, "approved": ""}, LATE).returncode == 0
    assert squashed(past, "broken", named, LATE, {**LATE, "approved": ""}).returncode == 1


def test_a_yes_after_the_disclosure_still_speaks_of_one_work_only(past):
    before = two_branches(past, HANDED, ours=HANDED, path="src/a.js")
    mine, theirs = work_of(past, before), work_of(past, "side")
    told(past, {**LATE, "work": mine, "approved": ""}, {**LATE, "work": theirs, "approved": ""}, {**LATE, "work": mine})
    done = published(past)
    assert done.returncode == 1 and "BLOCKED v2: " not in done.stdout and "BLOCKED v2 (accepted on a merged branch" in done.stdout


@pytest.mark.parametrize("field", ["candidate", "accepted"])
def test_a_report_counts_for_exactly_the_revision_it_names(settled, field):
    row = reported(settled, TRUE)
    success = git(settled.root, "log", "-1", "--format=%H", "--grep=^.success. spec v2").strip()
    assert row["candidate"] == git(settled.root, "rev-parse", success + "^").strip()
    assert published(settled).returncode == 0
    settled.commit("moved", "human", {str(role_exceptions.REPORTS): json.dumps({"specs": {"2": {**row, field: "0" * 40}}})})
    done = published(settled)
    assert done.returncode == 1 and "is about another revision" in done.stdout


def test_a_spec_accepted_again_needs_its_report_again(settled):
    reported(settled, TRUE)
    settled.commit("[plan] once more", "pipeline", {"tasks/plan.json": "{}"})
    settled.finish(2)
    assert published(settled).returncode == 1 and "is about another revision" in published(settled).stdout
    reported(settled, TRUE)
    assert published(settled).returncode == 0


def test_only_a_milestone_that_says_so_needs_a_report(past):
    past.freeze(2, "Cancel.")
    past.build("src/a.js", BODY, WORDS)
    past.finish(2)
    assert published(past).returncode == 0, "asked of a milestone from before the rule"
    past.freeze(3, "Cancel twice.")
    past.build("src/a.js", BODY + "\n// more\n", WORDS)
    past.finish(3, needs=True)
    done = published(past)
    assert done.returncode == 1 and "v3: this milestone needs a closing report" in done.stdout and "BLOCKED v2" not in done.stdout
    ledger = json.loads((past.root / role_exceptions.LEDGER).read_text())
    del ledger["specs"]["3"]["closing_report"]
    past.commit("not needed", "human", {role_exceptions.LEDGER: json.dumps(ledger)})
    assert published(past).returncode == 1, "the need was edited away"


def test_a_squashed_release_keeps_what_was_wrong_in_the_report(past):
    def row(text, false=(), unclear=(), judged=None, tasks=None):
        return {str(role_exceptions.REPORTS): json.dumps({"specs": {"2": {
            "text": text, "sha256": hashlib.sha256((judged or text).encode()).hexdigest(), "false": list(false), "unclear": list(unclear),
            "candidate": "1" * 40, "accepted": role_exceptions.mark({"tasks": tasks or {}}), "evidence": {"stopped": []}}}})}
    past.commit("[report]", "human", row("All green.", ["it does not mention it"]))
    stopped = squashed(past, "followed")
    assert stopped.returncode == 1 and "the closing report is not true: it does not mention it" in stopped.stdout
    past.commit("[report]", "human", row("All is well.", judged="All green."))
    assert "changed after it was judged" in published(past).stdout and published(past).returncode == 1
    past.commit("[report]", "human", row("All is well.", tasks={"T1": {"file": "src/z.js"}}))
    assert "names other accepted work" in published(past).stdout and published(past).returncode == 1
    past.commit("[report]", "human", {str(role_exceptions.REPORTS): '{"specs": {"2": {"text": 1}}}'})
    assert "could not be read" in published(past).stdout and published(past).returncode == 1
    past.commit("[report]", "human", row("The coder built it.", unclear=["a doubt"]))
    assert published(past).returncode == 0 and "a doubt" in published(past).stdout


def test_a_squashed_milestone_that_needs_a_report_is_not_released_without_one(past):
    squashed(past, "followed")
    past.commit("needed", "human", {role_exceptions.LEDGER: json.dumps({"specs": {
        "1": {"tasks": {}}, "2": {"tasks": {}, "closing_report": "required"}}})})
    assert published(past).returncode == 1 and "needs a closing report" in published(past).stdout


def test_a_build_records_its_own_report_in_the_success_commit(released):  # noqa: F811
    app = released
    freeze_second(app)
    app.models.coder = {f: [edit(*change)] for f, change in SECOND.items()}
    built = ok(app.build())
    assert app.subjects()[0].startswith("[success] spec v2") and not git(app.repo, "status", "--porcelain").strip()
    assert str(role_exceptions.REPORTS) in git(app.repo, "show", "--name-only", "--format=", "HEAD").split()
    row = role_exceptions.report_of(app.repo, 2, "HEAD")
    assert row["candidate"] == git(app.repo, "rev-parse", "HEAD^").strip() and row["false"] == []
    assert row["text"] in built.stdout and row["text"] == (app.repo / ".measurement/closing-v2.txt").read_text()
    assert role_exceptions.accepted(app.repo, 2, "HEAD")["closing_report"] == "required"
    done = subprocess.run([sys.executable, str(SCRIPTS / "adherence_audit.py"), "--release", "HEAD~1..HEAD"],
                          cwd=app.repo, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout


def test_a_whole_milestone_from_freeze_to_release(released, tmp_path):  # noqa: F811
    """Freeze, build, landing elsewhere, a false report and its correction, a merge and a squash,
    with the real commands. The copy stands for CI: it has the commits and none of the run records."""
    app = released
    base, main = git(app.repo, "rev-parse", "HEAD").strip(), git(app.repo, "branch", "--show-current").strip()
    git(app.repo, "checkout", "-q", "-b", "feature")
    freeze_second(app)
    app.models.coder = {f: [edit(*change)] for f, change in SECOND.items()}
    ok(app.build())

    def ci(rev):
        copy = tmp_path / f"ci-{len(list(tmp_path.glob('ci-*')))}"
        git(app.repo, "clone", "-q", "--no-local", str(app.repo), str(copy))
        git(copy, "checkout", "-q", "--detach", git(app.repo, "rev-parse", rev).strip())
        assert not (copy / ".measurement").exists()
        done = subprocess.run([sys.executable, str(SCRIPTS / "check-app-guard.py"), "--range", f"{base}..HEAD"],
                              cwd=copy, capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    code, said = ci("feature")
    assert code == 0 and "1 milestone(s) judged, 0 reason(s)" in said, said
    asked, text = len(app.models.log), tmp_path / "told.txt"
    text.write_text("  99 independent: the coder's own\n")
    assert app.swbp("report", str(text), "v2").returncode == 1
    code, said = ci("feature")
    assert code == 1 and "BLOCKED v2: the closing report is not true" in said, said
    ok(app.swbp("report", "v2"))
    assert ci("feature")[0] == 0 and len(app.models.log) == asked, "a report cost a model call"

    git(app.repo, "checkout", "-q", main)
    git(app.repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "-m", "Merge feature", "feature")
    code, said = ci(main)
    assert code == 0 and "1 milestone(s) judged" in said, said
    git(app.repo, "checkout", "-q", "-b", "squashed", base)
    git(app.repo, "merge", "-q", "--squash", "feature")
    git(app.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "The second feature (#2)")
    code, said = ci("squashed")
    assert code == 0 and "history squashed" in said, said
    git(app.repo, "rm", "-q", str(role_exceptions.REPORTS))
    git(app.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--amend", "-m", "The second feature (#2)")
    code, said = ci("squashed")
    assert code == 1 and "needs a closing report" in said, said


def test_the_report_command_commits_what_the_ceo_was_told(released, tmp_path):  # noqa: F811
    app, text = released, tmp_path / "told.txt"
    text.write_text("  99 independent: the coder's own\n")
    false = app.swbp("report", str(text))
    assert false.returncode == 1 and "NOT TRUE" in false.stdout, false.stderr
    assert "NOT TRUE" in app.subjects()[0]
    text.write_text("It works.\n")
    ok(app.swbp("report", str(text), "v1"))
    assert app.subjects()[0] == "[report] what the CEO was told about v1"
    ok(app.swbp("report"))
    assert role_exceptions.report_of(app.repo, 1, "HEAD")["text"].startswith("MILESTONE v1")
    assert not git(app.repo, "status", "--porcelain").strip()


def test_a_build_with_green_tests_and_a_breach_is_not_accepted(released):  # noqa: F811
    app = released
    freeze_second(app)
    ok(exception(app, "--kind", "supplied-code", "--files", STORE, "--found-late", "--why", "the brief held it", "--by", "the TPM"))
    app.models.coder = {f: [edit(*change)] for f, change in SECOND.items()}
    before = json.loads((app.repo / role_exceptions.LEDGER).read_text())
    stopped = app.build()
    assert stopped.returncode == 1 and "passing tests do not settle it" in stopped.stderr, stopped.stderr[-800:]
    said = role_exceptions.verdict(app.repo, 2)
    assert said["tests"] == "passed" and said["rules"] == "broken" and STORE in said["confirmed"][0]
    assert app.subjects()[0] == "[compliance] spec v2 \u2014 tests passed, Blueprint rules broken"
    assert json.loads((app.repo / role_exceptions.LEDGER).read_text()) == before
    assert not git(app.repo, "status", "--porcelain").strip()
    assert "class=role" in (app.repo / ".measurement/counters").read_text()
    asked = len(app.models.log)
    ok(exception(app, "--kind", "supplied-code", "--files", STORE, *YES))
    built = ok(app.build())
    assert app.subjects()[0].startswith("[success] spec v2") and len(app.models.log) == asked, "it cost a model call"
    said = role_exceptions.verdict(app.repo, 2)
    assert said["rules"] in ("excepted", "not proven") and YES[-1] in said["confirmed"][0]
    text = (app.repo / ".measurement/closing-v2.txt").read_text()
    assert text in built.stdout and "TESTS: passed" in text and "CONFIRMED BREACH: breach reported afterwards" in text


def test_landing_says_both_verdicts(released):  # noqa: F811
    app = released
    freeze_second(app)
    app.models.coder = {f: [edit(*change)] for f, change in SECOND.items()}
    run = ok(vm(app, "start")).stdout.split()[-1]
    ok(vm_build(app, run))
    shown = ok(vm(app, "land", run)).stdout
    # This freeze never named its model, and the landing says so instead of "followed".
    assert "spec v2\nTwo verdicts\n  TESTS: passed\n  BLUEPRINT RULES: NOT PROVEN" in shown and "not recorded: tpm" in shown, shown


def test_a_build_whose_audit_breaks_is_not_accepted(released):  # noqa: F811
    app = released
    freeze_second(app)

    def damage():    # the history is cut off while the build runs
        (app.repo / ".git/shallow").write_text(git(app.repo, "rev-parse", "HEAD").strip() + "\n")
        return edit(*SECOND[SW])
    app.models.coder = {**{f: [edit(*change)] for f, change in SECOND.items()}, SW: [damage]}
    stopped = app.build()
    assert stopped.returncode != 0 and "not judged is not compliant" in stopped.stderr, stopped.stderr[-800:]
    assert role_exceptions.verdict(app.repo, 2)["rules"] == "not audited"
    assert not any(s.startswith("[success] spec v2") for s in app.subjects())


# --- Failures are kept and named ------------------------------------------------

def test_a_discarded_run_keeps_its_failed_attempts(released):  # noqa: F811
    app = released
    freeze_second(app)
    run = ok(vm(app, "start")).stdout.split()[-1]
    ws = app.root / "vm/swbp-runs" / app.repo.name / run / "ws"
    (ws / ".coder-archive/1-T1").mkdir(parents=True)
    (ws / ".coder-archive/1-T1/reply.raw").write_text("a wrong answer")
    ok(vm(app, "discard", run))
    assert not ws.exists()
    assert [p.read_text() for p in (app.root / "vm/swbp-runs").rglob("reply.raw")] == ["a wrong answer"]


def test_a_breach_found_later_is_added_to_the_saved_report(released):  # noqa: F811
    app = released
    ok(exception(app, "--kind", "supplied-code", "--files", APP, "--found-late", "--spec", "1",
                 "--why", "the brief held the function", "--by", "the TPM"))
    assert role_exceptions.approved_files(app.repo, "supplied-code") == set()
    shown = ok(subprocess.run([sys.executable, str(SCRIPTS / "metrics-report.py"), "--closing", "--feature", "v1"],
                              cwd=app.repo, capture_output=True, text=True)).stdout
    assert "FOUND AFTERWARDS: supplied-code" in shown and "the brief held the function" in shown


def assessment(**changes):
    kind = {"files": 0, "first_attempt_accepted": 0, "rate": None}
    return {"feature": "v9", "milestone": "abc", "roles": {"coder": ["m1"], "tpm": ["model not recorded"]},
            "coding": {"files": [], "by_model": {"m1": {"independent": {**kind, "files": 2, "first_attempt_accepted": 1}}}},
            "first_attempt_acceptance": {"tasks_total": 2, "first_attempt_passed": 1},
            "runs": {"total": 0, "stopped": 0, "stops": []},
            "acceptance_checks": {"tasks": 4, "tests_run": 3, "ran": ["a.js", "b.js"], "reused": ["c.js"],
                                  "smoke_only": ["b.js"], "not_recorded": ["d.js"]},
            "escaped_task_defects": {"accepted_verdict_flakes": 1},
            "full_suite_only_regressions": {"legacy_run_problem": None, "legacy_regressions": None},
            "exceptions": [], "duration": {"minutes_from_first_freeze": None, "minutes_building": 4.0},
            "model_usage": [], **changes}


def test_the_report_says_what_it_does_not_know_and_what_was_not_approved():
    data = assessment()
    data["coding"]["files"] = [{"file": "a.js", "class": "supplied"}, {"file": "b.js", "class": "unmeasured"}]
    text = report.closing_report(data, [])
    for expected in ("an indication and not proof", "1 supplied", "1 unmeasured", "tpm: model not recorded",
                     "m1, right the first time: 1 of 2 independent files", "1 of 2 tasks accepted on the first attempt",
                     "build runs: not recorded", "3 mapped tests ran and passed in this milestone, for 2 tasks",
                     "1 unchanged file kept on checks recorded in an earlier milestone",
                     "what accepted 1 task is not recorded",
                     "accepted by a smoke check alone: b.js", "1 accepted although it failed once",
                     "older tests: not run in this build", "NO APPROVAL RECORDED: a.js",
                     "minutes from first freeze to finish: not recorded", "model calls: not recorded"):
        assert expected in text, expected
