"""Behavioral tests for D-161's report-only mutation measurement."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


RUNNER = Path(__file__).resolve().parents[1] / "mutation-pass.sh"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture()
def child(tmp_path: Path) -> Path:
    repo = tmp_path / "child"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "calc.py").write_text(
        "def add(left: int, right: int) -> int:\n    return left + right\n",
        encoding="utf-8",
    )
    (repo / "src" / "unused.py").write_text("FLAG = True\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "import unittest\n"
        "from src.calc import add\n\n"
        "class CalcTest(unittest.TestCase):\n"
        "    def test_add(self):\n"
        "        self.assertEqual(add(2, 3), 5)\n",
        encoding="utf-8",
    )
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.name=Mutation Test",
        "-c",
        "user.email=mutation@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )
    return repo


def _run(child: Path, mutants: Path, report: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            str(RUNNER),
            "--repo",
            str(child),
            "--mutants",
            str(mutants),
            "--suite",
            "python3 -m unittest discover -s tests -q",
            "--out",
            str(report),
        ],
        capture_output=True,
        text=True,
    )


def test_mutants_run_in_exact_head_clone_and_source_is_unchanged(
    child: Path, tmp_path: Path
) -> None:
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text(
        "src/calc.py\treturn left + right\treturn left - right\taddition operator\n"
        "src/unused.py\tFLAG = True\tFLAG = False\tunused flag\n",
        encoding="utf-8",
    )
    before = _git(child, "status", "--porcelain").stdout
    report = tmp_path / "report.md"

    result = _run(child, mutants, report)

    assert result.returncode == 0, result.stderr
    assert "total=2 killed=1 survived=1 authoring_errors=0" in result.stdout
    report_text = report.read_text(encoding="utf-8")
    assert "1 killed; 1 survived" in report_text
    assert "`return left + right`" in report_text
    assert _git(child, "status", "--porcelain").stdout == before
    assert (child / "src" / "calc.py").read_text(encoding="utf-8").endswith(
        "return left + right\n"
    )


def test_the_suite_knows_that_faults_are_being_planted(child: Path, tmp_path: Path) -> None:
    """A check that every listed fault still fits the code fails on any planted
    one. Left on, it reported every fault as caught (D-291)."""
    (child / "tests" / "test_list.py").write_text(
        "import os, unittest\n\n"
        "class ListTest(unittest.TestCase):\n"
        "    @unittest.skipIf(os.environ.get('SWBP_MUTATION_PASS'), 'a fault is planted')\n"
        "    def test_list_fits(self):\n"
        "        self.assertIn('FLAG = True', open('src/unused.py').read())\n",
        encoding="utf-8",
    )
    _git(child, "add", "-A")
    _git(child, "-c", "user.name=Mutation Test", "-c", "user.email=mutation@example.invalid",
         "commit", "-qm", "list check")
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("src/unused.py\tFLAG = True\tFLAG = False\tunused flag\n", encoding="utf-8")

    result = _run(child, mutants, tmp_path / "report.md")

    assert result.returncode == 0, result.stderr
    assert "total=1 killed=0 survived=1" in result.stdout


def test_dirty_green_checkout_cannot_mask_red_head(child: Path, tmp_path: Path) -> None:
    source = child / "src" / "calc.py"
    source.write_text(source.read_text().replace("left + right", "left - right"))
    _git(child, "add", "src/calc.py")
    _git(
        child,
        "-c",
        "user.name=Mutation Test",
        "-c",
        "user.email=mutation@example.invalid",
        "commit",
        "-qm",
        "red head",
    )
    source.write_text(source.read_text().replace("left - right", "left + right"))
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text(
        "src/calc.py\treturn left - right\treturn left + right\toperator\n",
        encoding="utf-8",
    )

    result = _run(child, mutants, tmp_path / "report.md")

    assert result.returncode == 3
    assert "exact-HEAD baseline is not green" in result.stderr
    assert "return left + right" in source.read_text(encoding="utf-8")


def test_authoring_error_fails_loud_without_touching_source(
    child: Path, tmp_path: Path
) -> None:
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text(
        "src/calc.py\tnot present\treplacement\tinvalid anchor\n",
        encoding="utf-8",
    )
    report = tmp_path / "report.md"

    result = _run(child, mutants, report)

    assert result.returncode == 4
    assert "AUTHORING_ERROR" in result.stdout
    assert "find text occurs 0 times" in report.read_text(encoding="utf-8")
    assert _git(child, "status", "--porcelain").stdout == ""


# --- C11a: tests that caught a fault before are tried first -------------------

CATCHER = "tests/test_calc.py::CalcTest::test_add"


def _ledger(tmp_path: Path, faults: dict[tuple[str, str, str], list[str]]) -> Path:
    import json
    import sys
    sys.path.insert(0, str(RUNNER.parent))
    import mutation_catches
    path = tmp_path / "catches.json"
    path.write_text(json.dumps({"format": 1, "source": "test", "catches": [
        {"key": mutation_catches.key(*fault), "list": "x.tsv", "file": fault[0], "tests": tests}
        for fault, tests in faults.items()]}))
    return path


def _counted(child: Path, mutants: Path, report: Path, catches: Path, counter: Path):
    """Run with a suite that counts its own runs, so a test can see when it ran."""
    suite = f"echo run >> {counter} && python3 -m unittest discover -s tests -q"
    return subprocess.run(["bash", str(RUNNER), "--repo", str(child), "--mutants", str(mutants), "--suite", suite,
                           "--out", str(report), "--catches", str(catches)], capture_output=True, text=True)


ADD = ("src/calc.py", "return left + right", "return left - right")


def test_a_catching_test_decides_a_known_fault_without_the_suite(child: Path, tmp_path: Path) -> None:
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("\t".join(ADD) + "\taddition operator\n")
    counter, report = tmp_path / "runs", tmp_path / "report.md"
    result = _counted(child, mutants, report, _ledger(tmp_path, {ADD: [CATCHER]}), counter)
    assert result.returncode == 0, result.stderr
    assert "total=1 killed=1 survived=0 authoring_errors=0 killed_by_catch=1" in result.stdout
    assert "catching tests: 1 of 1 pass on the unchanged clone" in result.stdout
    assert counter.read_text().count("run") == 1          # the baseline only
    assert "| catching test |" in report.read_text()


def test_a_catching_test_that_fails_unchanged_counts_nothing(child: Path, tmp_path: Path) -> None:
    # A pytest-style test: red on the unchanged code, and not part of the unittest suite.
    (child / "tests" / "test_red.py").write_text("def test_red():\n    assert False, 'red before any fault'\n")
    _git(child, "add", "-A")
    _git(child, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "red catcher")
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("src/unused.py\tFLAG = True\tFLAG = False\tunused flag\n")
    fault = ("src/unused.py", "FLAG = True", "FLAG = False")
    counter, report = tmp_path / "runs", tmp_path / "report.md"
    result = _counted(child, mutants, report, _ledger(tmp_path, {fault: ["tests/test_red.py::test_red"]}), counter)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "catching tests: 0 of 1 pass on the unchanged clone" in result.stdout
    assert "total=1 killed=0 survived=1 authoring_errors=0 killed_by_catch=0" in result.stdout
    assert counter.read_text().count("run") == 2          # baseline, then the suite decided


def test_a_catching_test_that_passes_leaves_the_verdict_to_the_suite(child: Path, tmp_path: Path) -> None:
    (child / "tests" / "test_other.py").write_text(
        "import unittest\n\nclass Other(unittest.TestCase):\n    def test_other(self):\n        self.assertTrue(True)\n")
    _git(child, "add", "-A")
    _git(child, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "other")
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("\t".join(ADD) + "\taddition operator\n")
    counter, report = tmp_path / "runs", tmp_path / "report.md"
    ledger = _ledger(tmp_path, {ADD: ["tests/test_other.py::Other::test_other"]})
    result = _counted(child, mutants, report, ledger, counter)
    assert result.returncode == 0, result.stderr
    assert "total=1 killed=1 survived=0 authoring_errors=0 killed_by_catch=0" in result.stdout
    assert counter.read_text().count("run") == 2
    assert "suite (catching test: SURVIVED)" in report.read_text()


def test_a_fault_not_in_the_ledger_goes_to_the_suite(child: Path, tmp_path: Path) -> None:
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("src/calc.py\treturn left + right\treturn left * right\tchanged fault\n")
    counter, report = tmp_path / "runs", tmp_path / "report.md"
    result = _counted(child, mutants, report, _ledger(tmp_path, {ADD: [CATCHER]}), counter)
    assert result.returncode == 0, result.stderr
    assert "total=1 killed=1 survived=0 authoring_errors=0 killed_by_catch=0" in result.stdout
    assert counter.read_text().count("run") == 2
    assert "| suite |" in report.read_text()


def test_an_error_in_a_catching_test_is_not_a_catch(child: Path, tmp_path: Path) -> None:
    """A fault that breaks the test's own setup proves nothing by itself; the suite decides."""
    (child / "tests" / "test_setup.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef flag():\n    from src.unused import FLAG\n"
        "    assert FLAG, 'setup needs the flag'\n    return FLAG\n\ndef test_runs(flag):\n    assert True\n")
    _git(child, "add", "-A")
    _git(child, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "setup")
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("src/unused.py\tFLAG = True\tFLAG = False\tunused flag\n")
    counter, report = tmp_path / "runs", tmp_path / "report.md"
    fault = ("src/unused.py", "FLAG = True", "FLAG = False")
    result = _counted(child, mutants, report, _ledger(tmp_path, {fault: ["tests/test_setup.py::test_runs"]}), counter)
    assert result.returncode == 0, result.stderr
    assert "killed_by_catch=0" in result.stdout
    assert counter.read_text().count("run") == 2
    assert "suite (catching test: INCONCLUSIVE)" in report.read_text()


def test_every_ledger_entry_names_a_listed_fault() -> None:
    """A ledger entry for a fault that was edited or removed would never match; keep the ledger honest."""
    import json
    import sys
    sys.path.insert(0, str(RUNNER.parent))
    import mutation_catches
    lists = RUNNER.parents[1] / "docs/mutation"
    listed = {mutation_catches.key(*fault): tsv.name for tsv in lists.glob("*.tsv")
              for fault in mutation_catches.tsv_faults(tsv)}
    ledger = json.loads((lists / "catches.json").read_text())
    assert ledger["format"] == mutation_catches.LEDGER_FORMAT
    for entry in ledger["catches"]:
        assert listed.get(entry["key"]) == entry["list"], entry
        assert entry["tests"] and all(t.startswith("scripts/selftest/selftest_") and "::" in t for t in entry["tests"])


FLAG_OFF = ("src/unused.py", "FLAG = True", "FLAG = False")


def _flag_catcher(child: Path, body: str) -> None:
    """A pytest-style test (outside the unittest suite) that reacts to the flag fault with `body`."""
    (child / "tests" / "test_flag.py").write_text(
        "import pytest\n\ndef test_flag():\n    from src.unused import FLAG\n    if not FLAG:\n        " + body + "\n")
    _git(child, "add", "-A")
    _git(child, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "flag catcher")


@pytest.mark.parametrize("body", ["raise TimeoutError('waited too long')", "raise ValueError('bad value')",
                                  "raise KeyError('missing')", "raise RuntimeError('broke')",
                                  "pytest.fail('failed without an assertion')"])
def test_only_an_assertion_failure_is_a_catch(child: Path, tmp_path: Path, body: str) -> None:
    """Codex's case: a TimeoutError in the test's body was reported as a catch. Any
    exception other than an assertion goes back to the suite, which decides."""
    _flag_catcher(child, body)
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("\t".join(FLAG_OFF) + "\tunused flag\n")
    counter, report = tmp_path / "runs", tmp_path / "report.md"
    result = _counted(child, mutants, report, _ledger(tmp_path, {FLAG_OFF: ["tests/test_flag.py::test_flag"]}), counter)
    assert result.returncode == 0, result.stderr
    assert "catching tests: 1 of 1 pass on the unchanged clone" in result.stdout
    assert "total=1 killed=0 survived=1 authoring_errors=0 killed_by_catch=0" in result.stdout
    assert counter.read_text().count("run") == 2
    assert "suite (catching test: INCONCLUSIVE)" in report.read_text()


@pytest.mark.parametrize("body", ["assert FLAG, 'the flag is off'", "raise AssertionError('the flag is off')"])
def test_an_assertion_in_the_body_is_a_catch(child: Path, tmp_path: Path, body: str) -> None:
    _flag_catcher(child, body)
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("\t".join(FLAG_OFF) + "\tunused flag\n")
    counter, report = tmp_path / "runs", tmp_path / "report.md"
    result = _counted(child, mutants, report, _ledger(tmp_path, {FLAG_OFF: ["tests/test_flag.py::test_flag"]}), counter)
    assert result.returncode == 0, result.stderr
    assert "total=1 killed=1 survived=0 authoring_errors=0 killed_by_catch=1" in result.stdout
    assert counter.read_text().count("run") == 1


def test_the_report_without_a_ledger_is_unchanged(child: Path, tmp_path: Path) -> None:
    """Without --catches the summary and the report are exactly what they were before C11a."""
    mutants = tmp_path / "mutants.tsv"
    mutants.write_text("src/calc.py\treturn left + right\treturn left - right\taddition operator\n"
                       "src/unused.py\tFLAG = True\tFLAG = False\tunused flag\n")
    report = tmp_path / "report.md"
    result = _run(child, mutants, report)
    assert result.returncode == 0, result.stderr
    assert "== summary: total=2 killed=1 survived=1 authoring_errors=0\n" in result.stdout
    head = _git(child, "rev-parse", "HEAD").stdout.strip()
    assert report.read_text() == "\n".join([
        "# D-161 mutation-pass results",
        "",
        f"- source: `{child}@{head}` (isolated exact-HEAD clone)",
        "- baseline: green",
        "- suite: `python3 -m unittest discover -s tests -q`",
        "- totals: 2 mutants; 1 killed; 1 survived; 0 authoring errors",
        "- enforcement: report-only; survivors are evidence for oracle improvement, never a build gate",
        "",
        "| verdict | file | mutation | reason |",
        "|---|---|---|---|",
        "| KILLED | `src/calc.py` | `return left + right` → `return left - right` | addition operator |",
        "| SURVIVED | `src/unused.py` | `FLAG = True` → `FLAG = False` | unused flag |",
    ]) + "\n"


def test_the_failure_kind_survives_parallel_workers(tmp_path: Path) -> None:
    """Under xdist the controller sees reports, not exceptions; the kind rides on the report."""
    pytest.importorskip("xdist")
    import json
    (tmp_path / "test_kinds.py").write_text(
        "def test_assertion():\n    assert False\n\n"
        "def test_timeout():\n    raise TimeoutError('waited')\n\n"
        "def test_passes():\n    pass\n")
    outcomes = tmp_path / "outcomes.json"
    env = {**__import__("os").environ, "SWBP_CATCH_OUTCOMES": str(outcomes), "PYTHONPATH": str(RUNNER.parent)}
    subprocess.run(["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "mutation_catches", "-n", "2",
                    "test_kinds.py"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert json.loads(outcomes.read_text()) == {"test_kinds.py::test_assertion": "assertion-failed",
                                                "test_kinds.py::test_timeout": "raised TimeoutError",
                                                "test_kinds.py::test_passes": "passed"}
