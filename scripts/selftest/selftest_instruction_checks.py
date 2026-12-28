"""D-269..D-272: one staging, every problem, before the build starts.

Each case marked with a freeze number replays how a real app lost an
instruction or a round trip. The two marked "constructed" have no archived
original to replay.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from selftest_gates import (  # noqa: F401  (freezable_repo, synth_repo are fixtures)
    SCRIPTS, VALID_ERD_DELTA, VALIDATE_PLAN, _PIN_ROW, _run_refreeze_diff,
    _run_refreeze_install, _synth_erd, _three_file_synth_repo, _write_delta,
    freezable_repo, run_synthesize, synth_repo)

sys.path.insert(0, str(SCRIPTS))
import repair_history as rh  # noqa: E402

A, B, C = "src/static/index.html", "src/static/sync-ui.js", "src/static/device-auth.js"
CONTRACTS = {"files": [A, B, C], "entry_points": [],
             "ui": [{"id": "ui:key", "testid": "sync-reveal-key", "description": "key"}]}


def spec(briefs=None, dag="", extra="", heading="## Coder briefs (verbatim)"):
    briefs = briefs if briefs is not None else [
        ("T1", A, "Build the page."), ("T2", B, "Wire the page."), ("T3", C, "Add handlers.")]
    blocks = "\n\n".join(f"### {t} — {f} (edit)\n{body}" for t, f, body in briefs)
    return f"# Spec\n\n{extra}\n\n## Task DAG\n\n{dag}\n\n{heading}\n\n{blocks}\n"


@pytest.fixture
def check(tmp_path):
    (tmp_path / "tests").mkdir()

    def run(text, contracts=None, tests="", source="", seed="0"):
        (tmp_path / "erd.md").write_text(text)
        (tmp_path / "contracts.json").write_text(json.dumps(contracts or CONTRACTS))
        (tmp_path / "tests/test_db.py").write_text(tests)
        if source:
            (tmp_path / "src/static").mkdir(parents=True, exist_ok=True)
            (tmp_path / B).write_text(source)
        return subprocess.run(
            [sys.executable, str(VALIDATE_PLAN), "--check-instructions",
             "erd.md", "contracts.json", "tests"],
            cwd=tmp_path, capture_output=True, text=True,
            env=dict(os.environ, PYTHONHASHSEED=seed))
    return run


# --- Item 15: a brief the builder never reads -------------------------------

@pytest.mark.parametrize("heading", [
    "## Coder briefs", "### Coder briefs (verbatim)", "## Coder Briefs (verbatim)",
    "## Verbatim coder briefs", "## Coder briefs (verbatim):", "## Changed files",
])
def test_briefs_under_another_heading_are_named(check, heading):
    """Everything v94 (dry run) and Vortex v18/v19: zero briefs were read."""
    r = check(spec(heading=heading))
    assert r.returncode == 1
    for task in ("T1", "T2", "T3"):
        assert f"### {task} — " in r.stderr
    assert "## Coder briefs (verbatim)" in r.stderr


def test_a_near_miss_heading_is_named_even_without_task_blocks(check):
    r = check(f"# Spec\n\n## Coder Briefs\n\n### {B}\nWire the page.\n")
    assert r.returncode == 1 and "`## Coder Briefs` is not the brief heading" in r.stderr


@pytest.mark.parametrize("line,why", [
    (f"### T4 – {A} (en dash)", "not a readable brief heading"),
    (f"## T4 — {A}", "not a readable brief heading"),
    ("### Notes for the coder", "not a brief heading"),
    (f"### T4 — {B} (again)", "second brief"),
    ("### T4 — src/static/typo.js (edit)", "not in this milestone's files"),
    ("```python\n## step two\n```", "inside a code sample"),
])
def test_text_the_parser_would_cut_is_named(check, line, why):
    r = check(spec() + f"\n{line}\nMust reach the coder.\n")
    assert r.returncode == 1 and why in r.stderr, r.stderr


def test_an_empty_brief_is_named_unless_the_file_is_locked(check):
    text = spec([("T1", A, ""), ("T2", B, "Wire."), ("T3", C, "Add.")])
    r = check(text)
    assert r.returncode == 1 and f"{A} has no brief" in r.stderr
    r = check(text, dict(CONTRACTS, no_edit_files=[A]))
    assert r.returncode == 0, r.stderr


# --- Item 17: syntax only planning used to reject ---------------------------

def test_multi_file_headings_and_arrow_lines_are_rejected_together(check):
    """Everything v64-v66: both forms froze and failed at planning."""
    text = spec([("T1", f"{A}, {B}", "Build both."), ("T2", C, "Add handlers.")],
                dag="- T1 (index.html, sync-ui.js) -> none\n- T2 (device-auth.js) -> T1")
    r = check(text)
    assert r.returncode == 1
    assert "one file per block" in r.stderr
    assert "- T2 (device-auth.js) -> T1" in r.stderr
    assert "-> none" not in r.stderr        # says there is no dependency: nothing lost


@pytest.mark.parametrize("dag,why", [
    ("T2 depends on T1", "not a readable dependency"),
    (f"{B} depends on {A}", "not a readable dependency"),
    ("Task order: T1 → T2 → T3", "not a readable dependency"),
    ("Task order: T1 -> T9", "T9, which matches no single brief"),
    (f"`{B}` depends on `src/static/gone.js`", "gone.js, which is not in"),
    (f"`{A}` depends on `{B}`\n`{B}` depends on `{A}`", "form a loop"),
])
def test_unusable_dependencies_are_rejected(check, dag, why):
    r = check(spec(dag=dag))
    assert r.returncode == 1 and why in r.stderr, r.stderr


def test_hyphenated_labels_keep_the_whole_chain(synth_repo):  # noqa: F811
    """Everything v36, testchat v107: the first hyphen in a label ended the
    chain, so later tasks lost their stated order without a word."""
    _three_file_synth_repo(synth_repo, "Task order: T1 (a.py) -> T2 (b-side.py) -> T3 (c.py)")
    r = run_synthesize(synth_repo, "delta.json")
    assert r.returncode == 0, r.stderr
    deps = {t["id"]: t["depends_on"] for t in json.loads(r.stdout)["tasks"]}
    assert deps == {"T1": [], "T2": ["T1"], "T3": ["T2"]}


def test_a_repair_freeze_may_order_tasks_it_does_not_rebrief(check):
    """Testchat v136 names paths, Everything v3 file names. Both stay valid."""
    one = [("T2", B, "Fix the wiring.")]
    r = check(spec(one, dag=f"Task order: T1 ({A}) -> T2 ({B}) -> T3 ({C})"))
    assert r.returncode == 0, r.stderr
    r = check(spec(one, dag="Task order: T1 (index.html) -> T2 (sync-ui.js)\n\n"
                            f"`{B}` depends on `{A}`"))
    assert r.returncode == 0, r.stderr
    r = check(spec(one, dag="Task order: T1 (index.html) -> T2 (sync-ui.js)"))
    assert r.returncode == 1 and "T1 (src/path/to/file)" in r.stderr


# --- Item 13: names that must agree across parts ----------------------------

DDL = ("CREATE TABLE devices(device_id TEXT PRIMARY KEY, label TEXT NOT NULL, "
       "token_hash TEXT NOT NULL UNIQUE, created_at TEXT, CHECK(length(label) > 0));")


def brief(sql):
    return spec([("T1", A, "Page."), ("T2", B, "Wire."), ("T3", C, sql)])


def test_a_wrong_column_is_rejected(check):
    """Constructed. The M3.5 record (Everything v108) names a wrong column, but
    its brief had every name right and the coder bound a value to the wrong
    one. Only names and counts written in a brief can be checked here."""
    r = check(brief("Run INSERT INTO devices(device_id,label,token) VALUES (?,?,?)."), tests=DDL)
    assert r.returncode == 1 and "devices has no column `token`" in r.stderr
    r = check(brief("Run INSERT INTO devices(device_id,label) VALUES (?,?,lower(?))."), tests=DDL)
    assert r.returncode == 1 and "2 columns but 3 values" in r.stderr
    r = check(brief("Run UPDATE devices SET name=? and SELECT token_sum FROM devices."), tests=DDL)
    assert "`name`" in r.stderr and "`token_sum`" in r.stderr


def test_known_added_and_undeclared_columns_pass(check):
    good = "INSERT INTO devices(device_id,label,token_hash) VALUES (?,coalesce(?,'a,b'),?)"
    assert check(brief(good), tests=DDL).returncode == 0
    added = ("ALTER TABLE devices ADD COLUMN code_hash TEXT, then "
             "UPDATE devices SET code_hash=?")
    assert check(brief(added), tests=DDL).returncode == 0
    marks = "INSERT INTO devices(device_id,label) VALUES ({marks})"
    assert check(brief(marks), tests=DDL).returncode == 0
    assert check(brief("INSERT INTO elsewhere(any,thing) VALUES (?,?)"), tests=DDL).returncode == 0


def test_a_table_declared_in_contracts_schemas_counts(check):
    contracts = dict(CONTRACTS, schemas=[
        {"id": "schema:Device", "table": "devices", "fields": {"device_id": "str"}}])
    r = check(brief("SELECT token FROM devices"), contracts)
    assert r.returncode == 1 and "`token`" in r.stderr


@pytest.mark.parametrize("ref", [
    'data-testid="sync_reveal_key"', "data-testid sync-revealkey", "getByTestId('syncRevealKey')"])
def test_a_test_id_spelled_two_ways_is_rejected(check, ref):
    """Constructed: M3.5's mismatched test ids left no archived freeze."""
    r = check(spec([("T1", A, f"Add an input with {ref}."), ("T2", B, "Wire."), ("T3", C, "Add.")]))
    assert r.returncode == 1 and "`sync-reveal-key` in contracts.ui" in r.stderr, r.stderr


def test_an_unlocked_test_id_warns_and_one_in_use_is_silent(check):
    text = spec([("T1", A, 'Add data-testid="sync-extra".'), ("T2", B, "Wire."), ("T3", C, "Add.")])
    r = check(text)
    assert r.returncode == 0 and "WARNING" in r.stderr and "sync-extra" in r.stderr
    r = check(text, source='el.dataset.testid = "sync-extra";')
    assert r.returncode == 0 and r.stderr == ""


# --- Item 18: repair notes --------------------------------------------------

@pytest.mark.parametrize("note", [
    f"Repair strategy for `{B}`: await the key",
    f"- Repair strategy for `{B}`: await the key",
    f"  * **Repair strategy for `{B}`:** await the key",
    f"1. repair strategy for {B}: await the key",
    f"- Repair strategy for `{B}`:\n  await\n  the key",
])
def test_every_reasonable_spelling_is_one_note(note):
    """Everything v70: a leading bullet lost both notes."""
    text = f"## Repair strategies\n\n{note}\n\n## Changed files\n\nafter\n"
    assert rh.directive_in(text, B, "strategy") == "await the key"
    assert rh.directed_files(text) == {B}
    assert rh.note_errors(text, {B}) == []


def test_neighbouring_bullets_stay_separate_notes():
    text = f"- Repair strategy for `{A}`: one\n- Repair strategy for `{B}`: two\n- unrelated\n"
    assert rh.directive_in(text, A, "strategy") == "one"
    assert rh.directive_in(text, B, "strategy") == "two"


def test_a_bulleted_note_reaches_the_coder_prompt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".pipeline-state").mkdir()
    rh.APPROVED.mkdir(parents=True)
    (rh.APPROVED / "ERD-DELTA.md").write_text(
        f"## Repair strategies\n\n- Repair strategy for `{B}`: await the key\n  before saving\n")
    Path("replies").mkdir()
    Path("replies/1").write_text(f"=== FILE: {B} ===\nexport const x = 1;\n=== END FILE ===\n")
    r = subprocess.run(["bash", str(SCRIPTS / "selftest/drive-coder.sh"),
                        str(tmp_path), "T1", B, "0"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "await the key before saving" in Path("prompts/1").read_text()


@pytest.mark.parametrize("text,why", [
    (f"Repair strategy for `{B}` await the key", "not a readable repair note"),
    (f"## Repair strategies\n\n### {B}\nawait the key", "not a readable repair note"),
    (f"Repair strategy for `{B}`:", "is empty"),
    (f"Repair strategy for `{B}`: a\nRepair strategy for `{B}`: b", "a second repair strategy"),
    ("Repair strategy for `src/gone.js`: a", "not in this milestone's files"),
])
def test_a_note_that_cannot_arrive_is_rejected(check, text, why):
    r = check(spec(extra=text))
    assert r.returncode == 1 and why in r.stderr, r.stderr


# --- Compatibility: shapes real, valid specs use ----------------------------

def test_valid_specs_stay_valid(check):
    text = spec(
        [("T1", A, "Page.\n\n#### Detail\n`x` depends on the page.\n\n    ## indented sample"),
         ("T2", B, "Wire."), ("T3", C, "NO EDIT.")],
        dag=f"Task order: T1 ({A}) -> T2 (sync-ui.js)\n\n`{B}` depends on `{A}`\n\n"
            f"- **T2** `{B}` — depends on T1 (imports it).\n"       # Vortex v34, restated
            f"`{C}` depends on nothing in this delta.",             # Vortex v39
        extra=f"None (adds repair strategy for `{B}`).\n\n## Repair strategies\n\n"
              f"Repair strategy for `{B}`: wait\nRepair strategy for `{C}`: retry\n\n"
              "## Brief history\n\nT1 -> T2 was the old order.")
    r = check(text)
    assert r.returncode == 0 and r.stderr == "", r.stderr
    r = check("# Spec\n\n## Changed files\n\nPlanned by the EM.\n")
    assert r.returncode == 0, r.stderr


def test_the_tpm_role_example_is_accepted(check):
    guide = (SCRIPTS.parent / "docs/TPM-ROLE.md").read_text()
    example = guide.split("```markdown\n# ERD delta", 1)[1].split("\n```\n", 1)[0]
    r = check("# ERD delta" + example, {
        "files": ["src/store.py", "src/static/notes.js"], "entry_points": [],
        "ui": [{"id": "ui:count", "testid": "note-count", "description": "count"}]},
        tests="CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT)")
    assert r.returncode == 0 and r.stderr == "", r.stderr
    assert "2 brief(s), 1 dependency edge(s)" in r.stdout
    assert rh.directed_files("# ERD delta" + example) == {"src/static/notes.js"}


# --- D-311: a name from another module without its home ----------------------

R, D = "src/riddle.py", "src/repos.py"
HOMES = {"files": [R, D], "entry_points": ["src.repos:Commit", "src.repos:read_town"],
         "modules": {"src/desk.py": {"exports": ["first_day", "shelf"]}}, "ui": []}
SIGNATURE = "Create `riddle_of(histories: dict[str, list[Commit]]) -> dict`."


ORDER = "Task order: T1 (index.html) -> T2 (sync-ui.js) -> T3 (device-auth.js)"


def test_a_brief_naming_a_later_file_is_refused_at_the_freeze(check):
    """D-324, testchat v164: the plan gate said so only after two EM calls."""
    briefs = [("T1", A, "Build the page."), ("T2", B, f"Wire it; `{C}` comes next."), ("T3", C, f"Uses {A} and {B}.")]
    r = check(spec(briefs, ORDER))
    assert r.returncode == 1
    lines = [line for line in r.stderr.splitlines() if "not an ancestor" in line]
    assert len(lines) == 1 and f"task T2 brief references '{C}'" in lines[0]
    assert "not an ancestor" not in check(spec(briefs[:1] + [("T2", B, "Wire it.")] + briefs[2:], ORDER)).stderr
    assert "not an ancestor" not in check(spec(briefs)).stderr, "no order stated: the EM still sets it"


@pytest.mark.parametrize("size,warned,code", [(2000, False, 0), (2001, True, 0), (2500, True, 0), (2501, False, 1)])
def test_a_nearly_full_brief_is_a_warning(tmp_path, size, warned, code):
    """D-324."""
    (tmp_path / "erd.md").write_text(spec([("T1", A, "a" * size), ("T2", B, "Short.")]))
    r = subprocess.run([sys.executable, str(VALIDATE_PLAN), "--check-brief-lengths", "erd.md"],
                       cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == code
    assert (f"WARNING: verbatim brief T1 — {A} is {size} of 2500 chars" in r.stderr) == warned
    assert B not in r.stderr


def test_a_name_without_its_module_is_reported(check):
    """gazette v13: the coder imported `Commit` from a made-up module, four times."""
    r = check(spec([("T1", R, SIGNATURE)]), HOMES)
    assert r.returncode == 1
    assert f"brief T1 — {R}: uses `Commit` but never says it lives in `{D}`" in r.stderr
    r = check(spec([("T1", R, "Call `first_day(histories)`.")]), HOMES)
    assert r.returncode == 1 and "`first_day`" in r.stderr and "src/desk.py" in r.stderr


@pytest.mark.parametrize("brief", [
    SIGNATURE + " `Commit` is in `src/repos.py`.",
    SIGNATURE + " Use `from src.repos import Commit`.",
    SIGNATURE + " See repos.py.",
    "Quote one Commit of the day.",
    "Print `Commit to the plan` on the first line.",
    "Return the `shelf`.",
    "Read `data/Commit` and `x.Commit`."])
def test_a_name_with_its_module_or_an_ordinary_word_is_fine(check, brief):
    r = check(spec([("T1", R, brief)]), HOMES)
    assert r.returncode == 0, r.stderr


def test_a_dependency_its_own_file_or_known_use_needs_no_home(check, tmp_path):
    r = check(spec([("T1", R, SIGNATURE), ("T2", D, "Define `Commit`.")], dag=f"`{R}` depends on `{D}`"), HOMES)
    assert r.returncode == 0, r.stderr
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / R).write_text("from src.repos import Commit\n")
    r = check(spec([("T1", R, SIGNATURE)]), HOMES)
    assert r.returncode == 0, r.stderr


def test_a_name_with_two_homes_or_a_page_file_is_not_judged(check):
    two = {**HOMES, "entry_points": ["src.repos:Commit", "src.desk:Commit"]}
    assert check(spec([("T1", R, SIGNATURE)]), two).returncode == 0
    page = {**HOMES, "files": [B]}
    assert check(spec([("T1", B, "Show `Commit`.")]), page).returncode == 0


def test_findings_do_not_depend_on_hash_order(check):
    text = brief("INSERT INTO devices(zeta,alpha,mid) VALUES (?,?)").replace(
        "Page.", 'data-testid="b-x" data-testid="a-x" data-testid="sync_reveal_key"')
    runs = {check(text, tests=DDL, seed=str(s)).stderr for s in range(6)}
    assert len(runs) == 1 and "`zeta`" in runs.pop()


# --- Item 8: every finding in one refreeze ----------------------------------

def approved(repo):
    return repo / "scripts/.approved"


def stage(repo, contracts=None, **files):
    incoming = approved(repo) / "incoming"
    if contracts is not None:
        base = {"files": ["src/app.py"], "entry_points": [], "erd_version": 2,
                "changed_files": ["src/app.py"]}
        (incoming / "contracts.json").write_text(json.dumps({**base, **contracts}))
    for name, text in files.items():
        (incoming / name.replace("__", "/").replace("_md", ".md").replace("_py", ".py")
         ).write_text(text)


def test_one_refreeze_reports_every_kind_of_problem(freezable_repo):  # noqa: F811
    repo = freezable_repo
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src/app.py").write_text("def preexisting():\n    return 1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "app"], cwd=repo, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True).stdout
    stage(repo, {"erd_version": 9, "remove": {"routes": ["route:none"]},
                 "smoke_checks": {"src/app.py": "grep -q 'def preexisting' src/app.py"}},
          tests__test_ui_py="import os\nfrom playwright.sync_api import Page\n\n\n"
                            "def test_new(page: Page):\n    page.click('button')\n"
                            "    page.wait_for_timeout(5)\n",
          tests__test_bad_py="def test_x(:\n",
          REMOVED="tests/../scripts/refreeze.sh\ntests/test_missing.py\n",
          ERD_DELTA_md="")
    (approved(repo) / "incoming/ERD_DELTA.md").unlink()
    (approved(repo) / "incoming/ERD-DELTA.md").write_text(
        VALID_ERD_DELTA.replace("## Superseded acceptance criteria\n\nNone.\n\n", "")
        + "\n- AC-9: the app deletes the note.\n"
        "\nRepair strategy for `src/app.py` retry\n"
        "\n## Coder briefs\n\n### T1 — src/app.py (edit)\nDo it.\n")
    for run in (_run_refreeze_diff, _run_refreeze_install):
        r = run(repo)
        assert r.returncode != 0
        for finding in (
                "no traversal", "does not exist in the repo: tests/test_missing.py",
                "test_bad.py:1", "fails lint", "D-58 determinism gate",
                "erd_version must be 2", "remove.routes names route:none",
                "missing required section(s): ## Superseded acceptance criteria",
                "INV-4 rejected", "coder brief outside",
                "not a readable repair note", "tests/test_ui.py::test_new",
                "smoke check for src/app.py already passes",
                "Nothing was applied"):
            assert finding in r.stderr, (finding, r.stderr)
        assert "Traceback" not in r.stderr, r.stderr
        assert "PREVIEW ONLY" not in r.stdout
    now = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True).stdout
    assert now == head and (approved(repo) / "VERSION").read_text() == "1\n"
    dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                           cwd=repo, capture_output=True, text=True).stdout
    assert dirty == "" and (approved(repo) / "incoming/ERD-DELTA.md").is_file()


def test_a_missing_delta_does_not_hide_contract_problems(freezable_repo):  # noqa: F811
    stage(freezable_repo, {"files": ["src/app.py", "src/extra.py"]})
    (approved(freezable_repo) / "incoming/ERD-DELTA.md").unlink()
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0
    assert "must stage ERD-DELTA.md" in r.stderr and "src/extra.py" in r.stderr


def test_unreadable_contracts_say_what_was_not_checked(freezable_repo):  # noqa: F811
    (approved(freezable_repo) / "incoming/contracts.json").write_text("{not json")
    stage(freezable_repo, tests__test_bad_py="def test_x(:\n")
    r = _run_refreeze_diff(freezable_repo)
    assert r.returncode != 0
    assert "not valid JSON" in r.stderr and "test_bad.py:1" in r.stderr
    assert "NOT CHECKED: contracts.json" in r.stderr and "Traceback" not in r.stderr


def test_a_sound_staging_still_freezes(freezable_repo):  # noqa: F811
    stage(freezable_repo, {})
    (approved(freezable_repo) / "incoming/ERD-DELTA.md").write_text(
        VALID_ERD_DELTA + "\n- Repair strategy for `src/app.py`: retry\n"
        "\n## Coder briefs (verbatim)\n\n### T1 — src/app.py (edit)\nDo it.\n")
    r = _run_refreeze_install(freezable_repo)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "instructions ok: 1 brief(s)" in r.stdout
    assert (approved(freezable_repo) / "VERSION").read_text() == "2\n"


# --- D-330: a brief that uses another file depends on it --------------------
CHAT, PAGES, WORDS = "src/api/chat.py", "src/services/web_pages.py", "src/services/followup_prompt.py"
APP = {"files": [CHAT, PAGES, WORDS], "ui": [], "entry_points": [
    "src.services.web_pages:keep", "src.services.followup_prompt:build_followup_prompt"]}
V165 = ("Web pages found by a search are kept. The module src.services.web_pages stores the pages, and "
        "build_followup_prompt in src.services.followup_prompt does the wording.")


def _links(check, chat, dag, contracts=APP):
    r = check(spec([("T1", PAGES, "Keep pages."), ("T2", WORDS, "Word pages."), ("T3", CHAT, chat)], dag), contracts)
    return r, [line for line in r.stderr.splitlines() if "its task does not depend on" in line]


def test_a_missing_link_is_refused_at_the_freeze(check):
    """testchat v165: three builds in a row. chat.py came after both files, but
    depended on neither, so its coder never saw how to call them."""
    chain = f"`{WORDS}` depends on `{PAGES}`\n`{CHAT}` depends on `{WORDS}`"
    r, found = _links(check, V165, chain)
    assert r.returncode == 1 and len(found) == 1, r.stderr
    assert f"brief T3 — {CHAT}: uses `src.services.web_pages`" in found[0]
    assert f"add \"`{CHAT}` depends on `{PAGES}`\"" in found[0]
    r, found = _links(check, V165, chain.replace(f"on `{WORDS}`", f"on `{WORDS}` and `{PAGES}`"))
    assert r.returncode == 0 and not found, r.stderr


@pytest.mark.parametrize("brief,word", [
    ("Save them with web_pages.keep and go on.", "web_pages.keep"),
    ("Save them with `web_pages.keep(pages)`.", "web_pages.keep"),
    ("Import `src.services.web_pages`.", "src.services.web_pages")])
def test_every_way_to_name_a_file_counts(check, brief, word):
    _, found = _links(check, brief, f"`{CHAT}` depends on `{WORDS}`")
    assert len(found) == 1 and f"uses `{word}`" in found[0]


@pytest.mark.parametrize("brief", [
    "Keep the web pages of a search.", "Build the followup prompt from the pages.",
    "Leave `src/services/web_pages.py` as it is.", "Read `data/web_pages.json` and other_web_pages.", "Return src.services.web_pages_old."])
def test_ordinary_words_and_other_names_are_no_link(check, brief):
    assert _links(check, brief, f"`{CHAT}` depends on `{WORDS}`")[1] == []


def test_a_missing_link_between_two_scripts(check):
    """The page's scripts count by the names contracts.modules gives them."""
    app = {**CONTRACTS, "modules": {B: {"exports": ["moveDay", "open"]}, "src/api.py": {"exports": ["readDay"]}}}

    def run(brief):
        return check(spec([("T1", A, "Page."), ("T2", B, "Wire."), ("T3", C, brief)],
                          f"`{B}` depends on `{A}`\n`{C}` depends on `{A}`"), app).stderr
    assert f"{C}: uses `moveDay`, but its task does not depend on `{B}`" in run("Call moveDay when clicked.")
    for brief in ("Open the day.", "Call `open` and `row.moveDay`.", f"Loads after {A}; {A} calls readDay."):
        assert "its task does not depend" not in run(brief), brief
