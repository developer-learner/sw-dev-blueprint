"""Who writes the code, who may change that, and what is said about it (D-319 to D-322).

The examples have the shape of real briefs of 2026-09 to 2026-12. The real ones
are judged with `finished_code.py --replay`; docs/PROVENANCE.md has the result.
"""
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys

import pytest

from lifecycle import APP, PAGE, STORE, SW, commit_all, edit, git
from selftest_gates import SCRIPTS
from selftest_lifecycle import DAG, SECOND, freeze_second, ok, released, shared, vm  # noqa: F401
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


# --- Guidance that contradicts the role rules (D-326) -------------------------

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
    assert refused.returncode != 0 and "CLAUDE.md" in refused.stdout + refused.stderr and "D-326" in refused.stderr
    guide.write_text(before + "\n" + line + " Superseded by D-319: say it in words.\n")
    commit_all(app.repo, "the lesson is history now")
    ok(app.freeze())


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
