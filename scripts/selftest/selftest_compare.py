"""D-324: the coder sees both values of a failed comparison, not "Use -v"."""
import json
import os
import subprocess
import sys

import pytest
from selftest_gates import SCRIPTS

CASES = {
    "list(range(1, 9)) == [*range(1, 9), 20, 21, 22, 23]": ("Left side: [1, 2, 3, 4, 5, 6, 7, 8] Right side: [1, 2, 3, 4, 5, 6, 7, 8, 20, 21, 22, 23]",),
    "{'a': [1, 2]} == {'a': [1, 3]}": ("Left side: {'a': [1, 2]} Right side: {'a': [1, 3]}",),
    "list(range(500)) == [*range(250), 'odd', *range(250, 500)]": ("Left side: ...", "Right side: ...", "249, 250, 251", "249, 'odd', 250"),
    "Odd([1]) == [2]": (),
    "[Shy()] == [1]": (),
    "'one' == 'two'": (),
    "1 in [2, 3]": (),
}


@pytest.fixture(scope="module")
def messages(tmp_path_factory):
    work = tmp_path_factory.mktemp("compare")
    (work / "test_a.py").write_text(
        "class Odd(list):\n    pass\n\nclass Shy:\n    def __repr__(self):\n        raise RuntimeError('no')\n\n"
        + "".join(f"def test_{n}():\n    assert {case}\n\n" for n, case in enumerate(CASES))
        + "def test_good():\n    assert [1] == [1]\n")
    r = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "swbp_compare", "--rootdir=.",
                        "--json-report", "--json-report-file=r.json", "test_a.py"], cwd=work, capture_output=True, text=True,
                       env={k: v for k, v in os.environ.items() if k not in ("CI", "BUILD_NUMBER")}   # there pytest shortens nothing
                       | {"PYTHONPATH": str(SCRIPTS / "pytest_plugins")})
    assert r.returncode == 1, r.stdout + r.stderr
    tests = json.loads((work / "r.json").read_text())["tests"]
    assert [t["outcome"] for t in tests] == ["failed"] * len(CASES) + ["passed"]
    return dict(zip(CASES, (" ".join(t["call"]["crash"]["message"].split()) for t in tests[:-1])))


@pytest.mark.parametrize("case", CASES)
def test_both_values_are_shown(messages, case):
    for part in CASES[case]:
        assert part in messages[case]
    assert ("Left side:" in messages[case]) == bool(CASES[case]) or "cannot be shown" in messages[case] or "Shy" in case
    assert len(messages[case]) < 800


def test_the_acceptance_run_loads_it():
    assert "-p swbp_compare --rootdir=." in (SCRIPTS / "orchestrate.sh").read_text()
