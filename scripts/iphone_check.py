#!/usr/bin/env python3
"""iphone_check.py — run an app's browser tests as an iPhone in Safari's engine (D-300).

    scripts/swbp iphone-check --app <app> [-- pytest args]

The pipeline tests in Chromium. This runs the same frozen browser tests again on
the Mac in WebKit with an iPhone's screen, touch and text size, plus the app's
own `uichecks/test_*.py`, which hold what only this engine needs. A person is
then asked about look, feel and speed, never whether a flow works.

`uichecks/not-on-iphone.txt` lists frozen tests this engine cannot run, one per
line: `tests/test_x.py::test_y  reason`. Each is printed. A line without a
reason, or naming a test that is gone, fails the run.

An app with a `uichecks/` folder is not ready for product review until this
passes on its commit (readiness, D-247). The result is recorded as the host check
`iphone-safari` beside the finalized full run. With pytest args nothing is recorded.
Up to three failed tests are repeated alone: if each then passes three times it is
reported as FLAKY and does not fail the run.
WebKit is Safari's engine, not Safari: a real iPhone can still differ.
Exit: 0 all passed, 1 a test failed or the list is wrong, 2 could not run.
"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
CHECK = "iphone-safari"
DEVICE = "iPhone 15"
CHECKS = Path("uichecks")
FAILED = Path(".cache/iphone-failed")
REPEATS = 3
SKIPS = CHECKS / "not-on-iphone.txt"


def skipped(path=SKIPS):
    """{test: reason} from the app's list."""
    tests = {}
    for line in path.read_text().splitlines() if path.is_file() else []:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        test, _, reason = line.partition(" ")
        if not reason.strip():
            raise ValueError(f"{path}: {test} has no reason")
        tests[test] = reason.strip()
    return tests


def environment():
    """A cached Python with the app's requirements and the WebKit build that matches them."""
    wanted = Path("requirements.txt").read_bytes()
    key = hashlib.sha256(wanted + sys.version.encode()).hexdigest()[:12]
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "swbp-iphone" / key
    python = cache / "bin/python"
    if not (cache / ".ready").is_file():
        shutil.rmtree(cache, ignore_errors=True)
        base = shutil.which("python3.12") or sys.executable     # the sandbox's version (D-204)
        subprocess.run([base, "-m", "venv", cache], check=True)
        subprocess.run([python, "-m", "pip", "install", "-q", "-r", "requirements.txt",
                        "pytest-playwright", "pytest-xdist"], check=True)
        subprocess.run([python, "-m", "playwright", "install", "webkit"], check=True)
        (cache / ".ready").touch()
    return python


def command(python, skips, extra, workers=None):
    paths = ["tests"] + ([str(CHECKS)] if any(CHECKS.glob("test_*.py")) else [])
    workers = str(max(1, min(6, (os.cpu_count() or 2) // 2)) if workers is None else workers)
    return [str(python), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "swbp_iphone",
            "-p", "swbp_hung_test", "-n", workers, "--browser", "webkit", "--device", DEVICE, "-k", "webkit",
            *(f"--deselect={test}" for test in skips), *(extra or paths)]


def missing(skips):
    """Listed tests that no longer exist; a stale line would hide a renamed test."""
    gone = []
    for test in skips:
        file, _, name = test.partition("::")
        if not name or not Path(file).is_file() or f"def {name.split('[')[0]}(" not in Path(file).read_text():
            gone.append(test)
    return gone


def only_flaky(python, env):
    """The failed tests, if each passes alone REPEATS times in a row; else []."""
    failed = sorted(set(FAILED.read_text().splitlines())) if FAILED.is_file() else []
    if not failed or len(failed) > REPEATS:         # many at once is no timing accident
        return []
    alone = {k: v for k, v in env.items() if k != "SWBP_IPHONE_FAILED"}
    for test in failed:
        for _ in range(REPEATS):
            if subprocess.run(command(python, {}, [test], workers=0), env=alone).returncode:
                return []
    return failed


def record(outcome):
    """Tell readiness, if there is a finalized run of this commit to attach it to."""
    done = subprocess.run([sys.executable, HERE / "readiness.py", "show", "--host", CHECK, outcome],
                          capture_output=True, text=True)
    return (done.stderr.strip().splitlines()[-1:] or ["no reason given"]) if done.returncode else []


def main(extra):
    if sys.platform != "darwin" and not os.environ.get("SWBP_IPHONE_ANY_OS"):
        print("iphone-check: run it on the Mac; WebKit elsewhere draws with other fonts", file=sys.stderr)
        return 2
    try:
        skips = skipped()
        if gone := missing(skips):
            raise ValueError(f"{SKIPS} names tests that do not exist: {', '.join(gone)}")
    except ValueError as error:
        print(f"iphone-check: {error}", file=sys.stderr)
        return 1
    try:
        python = environment()
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"iphone-check: could not prepare WebKit: {error}", file=sys.stderr)
        return 2
    head = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True).stdout
    path = os.pathsep.join(filter(None, [str(HERE / "pytest_plugins"), os.environ.get("PYTHONPATH")]))
    Path(".cache").mkdir(exist_ok=True)         # the hung-test guard (D-278) writes there
    FAILED.unlink(missing_ok=True)
    env = {"SWBP_TEST_TIMEOUT": "90", **os.environ, "PYTHONPATH": path,
           "SWBP_IPHONE_FAILED": str(FAILED.resolve())}
    ran = subprocess.run(command(python, skips, extra), env=env).returncode
    if ran == 1 and (flaky := only_flaky(python, env)):
        ran = 0
        for test in flaky:
            print(f"FLAKY: {test} failed once, then passed alone {REPEATS} times. Fix it if it returns.")
    for test, reason in skips.items():
        print(f"not run as an iPhone: {test}: {reason}")
    if ran not in (0, 1):               # 5 = nothing collected: silence is not a pass
        print(f"iphone-check: pytest did not give a verdict (exit {ran})", file=sys.stderr)
        return 2
    outcome = "fail" if ran else "pass"
    if extra or head:
        print(f"iphone-check: {outcome}; not recorded ({'partial run' if extra else 'uncommitted changes'})")
    elif why := record(outcome):
        print(f"iphone-check: {outcome}; not recorded: {why[0]}")
    else:
        print(f"iphone-check: {outcome}; recorded as host check {CHECK}")
    return ran


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
