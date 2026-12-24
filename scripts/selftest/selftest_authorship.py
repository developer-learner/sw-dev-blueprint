"""D-289: supplied code is never counted as the coder's own ability."""
import json
import subprocess
import sys

import pytest

from lifecycle import APP, SW, edit
from selftest_gates import SCRIPTS                 # puts scripts/ on sys.path
import authorship
from selftest_lifecycle import DAG, SECOND, T, case, BASE, ok, released, shared  # noqa: F401

STORE = "src/static/store.js"
BEFORE = "export function save(task) {\n  return task;\n}\n"
CODE = "  const kept = { ...task, at: Date.now() };\n  localStorage.setItem('tasks', JSON.stringify(kept));\n  return kept;\n"
AFTER = "export function save(task) {\n" + CODE + "}\n"


@pytest.fixture
def repo(tmp_path):
    run(tmp_path, "init", "-q", "-b", "main")
    run(tmp_path, "config", "user.email", "t@t")
    run(tmp_path, "config", "user.name", "t")
    put(tmp_path, BEFORE)
    run(tmp_path, "commit", "-qm", "[success] spec v1")
    return tmp_path


def run(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def put(repo, text, path=STORE):
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    run(repo, "add", "-A")


def attempt(repo, brief, after, n=1, evidence=True):
    before = (repo / STORE).read_text()
    if evidence:
        put(repo, f"\n### existing ({STORE})\n```\n{before}\n```\n{brief}", f".swbp-evidence/r/T1-a{n}/prompt.txt")
    put(repo, after)
    run(repo, "commit", "-qm", f"[task T1] attempt {n}")


def written(repo):
    return authorship.summary(authorship.files_written(repo, "main~{}..main".format(
        int(run(repo, "rev-list", "--count", "HEAD")) - 1)))


@pytest.mark.parametrize("brief,kind,given", [
    ("Save the task with the time it was kept.", "independent", 0),
    ("Build `const kept = { ...task, at: Date.now() };` and store it.", "guided", 1),
    ("(1) Find exactly:\n~~~\n  return task;\n~~~\nReplace by:\n~~~\n" + CODE + "~~~\n", "supplied", 3),
    ("Replace by:\n" + CODE.replace("  ", "\t"), "supplied", 3),              # other indentation
])
def test_the_class_follows_what_the_brief_already_contained(repo, brief, kind, given):
    attempt(repo, brief, AFTER)
    found = written(repo)
    assert found[kind] == {"files": 1, "first_attempt_accepted": 1, "rate": 1.0}
    assert all(found[k]["files"] == 0 and found[k]["rate"] is None for k in authorship.CLASSES if k != kind)
    assert (found["files"][0]["given_lines"], found["files"][0]["new_lines"]) == (given, 3)


def test_code_the_coder_was_only_shown_is_not_supplied(repo):
    """Its own file and the files it depends on are context, not an answer."""
    attempt(repo, f"\n### interface (src/static/kept.js) — the whole file\n```\n{CODE}\n```\nKeep the time.", AFTER)
    assert written(repo)["independent"]["files"] == 1
    attempt(repo, "Move the function to the end of the file.", "// tasks are kept\n" + AFTER)
    assert written(repo)["independent"]["files"] == 1


def test_an_approved_prototype_is_supplied_code(repo):
    attempt(repo, f"\n### prototype (prototype/store.js) — the reference\n```\n{CODE}\n```\nMatch it.", AFTER)
    assert written(repo)["supplied"]["files"] == 1


def test_a_second_attempt_is_not_a_first_attempt_success(repo):
    attempt(repo, "Save the time.", BEFORE.replace("return task", "return [task, 'time']"))
    attempt(repo, "Save the time.\n\nThe previous attempt failed with: no time", AFTER, n=2)
    assert written(repo)["independent"] == {"files": 1, "first_attempt_accepted": 0, "rate": 0.0}


def test_code_given_only_on_the_retry_counts_as_given(repo):
    """An answer handed over after a failure is still handed over."""
    attempt(repo, "Save the time.", BEFORE.replace("return task", "return [task]"))
    attempt(repo, f"The previous attempt failed with: no time. Use:\n{CODE}", AFTER, n=2)
    assert written(repo)["supplied"]["files"] == 1 and written(repo)["independent"]["files"] == 0


def test_without_a_prompt_or_a_new_line_nothing_is_claimed(repo):
    attempt(repo, "", AFTER, evidence=False)
    assert written(repo)["unmeasured"]["files"] == 1
    attempt(repo, "Remove it.", BEFORE)
    assert written(repo)["independent"]["files"] == 0


def test_a_milestone_reports_the_three_apart(released):  # noqa: F811
    """One finished milestone through the shipped pipeline: one file dictated
    by its brief, one written from a description."""
    app = released
    supplied = "(1) Find exactly:\n~~~\nsave('one');\n~~~\nReplace by:\n~~~\nsave('two on another day');\n~~~"
    app.stage([APP, SW], {APP: supplied, SW: "Cache the files under a new name."}, DAG.splitlines()[-1],
              pins={T + "test_cache_is_new": SW}, tests={"test_page.py": BASE + case("cache_is_new", "sw.js", "release 2")},
              smoke_checks={APP: "grep -q two src/static/app.js"},
              remove={"test_mapping": [T + "test_page_loads_the_app", T + "test_store_saves"]})
    ok(app.freeze())
    app.models.coder = {APP: [edit("save('one');", "save('two on another day');")], SW: [edit(*SECOND[SW])]}
    ok(app.build())
    row = dict(zip(*(line.split("\t") for line in
                     (app.repo / ".measurement/metrics.tsv").read_text().splitlines()[::2])))
    assert (row["coded_independent"], row["coded_guided"], row["coded_supplied"]) == ("1/1", "0/0", "1/1")
    found = json.loads((app.repo / ".measurement/assessment-v2.json").read_text())
    assert found["first_attempt_acceptance"]["rate"] == 1.0
    assert {f["file"]: f["class"] for f in found["coding"]["files"]} == {APP: "supplied", SW: "independent"}
    shown = subprocess.run([sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(app.repo),
                            "--evidence"], capture_output=True, text=True).stdout
    assert "independent 1/1, guided 0/0, supplied by the brief 1/1 (not coder evidence)" in shown
