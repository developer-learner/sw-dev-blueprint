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


def freeze_design(repo, text):
    put(repo, text, "scripts/.approved/prototype/store.js")
    run(repo, "commit", "-qm", "the design")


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


PROTO = f"\n### prototype (prototype/store.js) — the reference\n```\n{CODE}\n```\n"


def test_an_approved_design_is_reproduced_not_supplied(repo):
    freeze_design(repo, "// design\n" + CODE)
    attempt(repo, PROTO + "Match it.", AFTER)
    found = written(repo)
    assert found["prototype"]["files"] == 1 and found["supplied"]["files"] == 0
    assert (found["files"][0]["given_lines"], found["files"][0]["prototype_lines"]) == (0, 3)


def test_code_under_a_prototype_heading_must_be_the_frozen_design(repo):
    """The heading alone excuses nothing."""
    freeze_design(repo, "// another design\n")
    attempt(repo, PROTO + "Match it.", AFTER)
    assert written(repo)["supplied"]["files"] == 1


def test_a_brief_that_repeats_the_design_supplies_it(repo):
    freeze_design(repo, CODE)
    attempt(repo, PROTO + "Replace by:\n" + CODE, AFTER)
    assert written(repo)["supplied"]["files"] == 1


def retry_text(diff, reason="no time"):
    """The retry text as orchestrate.sh's task_attempt_brief writes it."""
    return (f"Save the time.\n\nWrite EXACTLY one file: {STORE} — the gate rejects any other change.\n\n"
            f"The previous attempt failed with: {reason}.\n\nThat attempt changed the file like this (unified diff) "
            f"— do not repeat a change that did not fix the failure:\n{diff} Fix the cause, do not just retry the "
            "same content.")


def test_the_coders_own_earlier_attempt_is_not_supplied(repo):
    partial = AFTER.replace("  return kept;\n", "  return task;\n")
    attempt(repo, "Save the time.", partial)
    own = run(repo, "show", "--format=", "HEAD", "--", STORE)
    attempt(repo, retry_text(own, "lint: " + CODE.splitlines()[0]), AFTER, n=2)
    found = written(repo)
    assert found["independent"] == {"files": 1, "first_attempt_accepted": 0, "rate": 0.0}
    assert found["files"][0]["given_lines"] == 0


def test_a_revised_brief_that_adds_the_answer_supplies_it(repo):
    attempt(repo, "Save the time.", BEFORE.replace("return task", "return [task]"))
    own = run(repo, "show", "--format=", "HEAD", "--", STORE)
    attempt(repo, retry_text(own).replace("Save the time.", "Use:\n" + CODE), AFTER, n=2)
    assert written(repo)["supplied"]["files"] == 1


def test_the_retry_text_read_here_is_the_one_the_build_writes():
    shell = (SCRIPTS / "orchestrate.sh").read_text()
    for phrase in (authorship.RIDER, authorship.RETRY, authorship.OWN_DIFF, authorship.DIFF_END):
        assert phrase in shell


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


def meta(repo, model, n=1):
    put(repo, f"role=coder\nmodel={model}\n", f".swbp-evidence/r/T1-a{n}/meta.txt")


def test_models_are_measured_apart(repo):
    meta(repo, "small")
    attempt(repo, "Save the time.", AFTER)
    found = authorship.files_written(repo, "main~1..main", seen=set())
    put(repo, "x\n", "other.txt")
    run(repo, "commit", "-qm", "[success] spec v2")
    meta(repo, "large", n=3)
    attempt(repo, "Say it.", AFTER + "// a second change to the file\n", n=3)
    found += authorship.files_written(repo, "main~1..main", seen=set())
    models = authorship.summary(found)["by_model"]
    assert {name: row["independent"]["files"] for name, row in models.items()} == {"small": 1, "large": 1}


def test_two_models_on_one_file_are_neither_ones_result(repo):
    meta(repo, "small")
    attempt(repo, "Save the time.", BEFORE.replace("return task", "return [task]"))
    meta(repo, "large", n=2)
    attempt(repo, retry_text(""), AFTER, n=2)
    assert list(written(repo)["by_model"]) == ["small + large"]


def test_a_missing_prompt_is_never_filled_in_by_a_later_one(repo):
    attempt(repo, "", BEFORE.replace("return task", "return [task]"), evidence=False)
    attempt(repo, retry_text(""), AFTER, n=2)
    assert written(repo)["files"][0]["why"] == "a prompt was not kept"


def call(repo, brief, after, call_id):
    attempt(repo, brief, after)
    run(repo, "commit", "-q", "--amend", "-m", f"[task T1] attempt 1\n\nSwbp-Call-Id: {call_id}")


def test_the_same_call_on_two_branches_counts_once(repo):
    base = run(repo, "rev-parse", "HEAD").strip()
    call(repo, "Save the time.", AFTER, "c1")
    run(repo, "checkout", "-q", "-b", "other", base)
    put(repo, "x\n", "other.txt")
    run(repo, "commit", "-qm", "elsewhere")
    call(repo, "Save the time.", AFTER, "c1")
    seen = set()
    counted = [len(authorship.files_written(repo, f"{base}..{branch}", seen=seen)) for branch in ("main", "other")]
    assert counted == [1, 0]


def test_a_merged_branch_is_not_counted_again(repo):
    """Everything v183 and later: two milestones built side by side, then merged."""
    report = [sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(repo), "--assessment"]
    run(repo, "checkout", "-q", "-b", "side")
    put(repo, "1\n", "scripts/.approved/VERSION")
    run(repo, "commit", "-qm", "[refreeze v2] side")
    call(repo, "Save the time.", AFTER, "c1")
    run(repo, "commit", "-q", "--allow-empty", "-m", "[success] spec v2")
    run(repo, "checkout", "-q", "main")
    put(repo, "x\n", "other.txt")
    run(repo, "commit", "-qm", "[refreeze v3] main")
    run(repo, "commit", "-q", "--allow-empty", "-m", "[success] spec v3")
    run(repo, "merge", "-q", "side", "-m", "merge")
    put(repo, "y\n", "other.txt")
    run(repo, "commit", "-qm", "[refreeze v4] next")
    run(repo, "commit", "-q", "--allow-empty", "-m", "[success] spec v4")
    found = json.loads(run_out(report))
    assert found["coding"]["files"] == [] and found["first_attempt_acceptance"]["tasks_total"] == 0


def run_out(command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def test_a_file_changed_by_hand_is_a_direct_intervention(repo):
    put(repo, "x\n", "other.txt")
    run(repo, "commit", "-qm", "[refreeze v2] start")
    put(repo, AFTER)
    run(repo, "commit", "-qm", "fix it by hand")
    run(repo, "commit", "-q", "--allow-empty", "-m", "[success] spec v2")
    found = json.loads(run_out([sys.executable, str(SCRIPTS / "metrics-report.py"), "--root", str(repo),
                                "--assessment"]))["coding"]
    assert found["direct"] == {"files": 1, "first_attempt_accepted": 0, "rate": None}
    assert found["by_model"] == {} and found["files"][0]["new_lines"] == 3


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
