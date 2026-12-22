"""swbp_hung_test — stop a run at a hung test, and name it (D-278).

Loaded by the pipeline's sandboxed test runs (`pytest -p swbp_hung_test`),
mounted read-only from the builder. Before each test it writes the test's id
to `.cache/running-test.json` and arms a timer. If the test, with its setup and
teardown, is still going after SWBP_TEST_TIMEOUT seconds (default 300, 0 turns
it off), Python's faulthandler writes every stack to `.cache/hung-trace.txt`
and ends the process. test-verdict.py then reports that test as failed.

The timer is a C thread, so it also fires while a regular expression or an
extension module holds the interpreter lock, where a signal or Python thread
would wait too. The process ends instead of raising inside the test, because a
hang usually leaves the shared browser or event loop unusable for later tests.
It never turns a red run green: a stopped run has no report.
"""

import faulthandler
import json
import os

import pytest

RUNNING = ".cache/running-test.json"
TRACE = ".cache/hung-trace.txt"


class HungTestGuard:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.trace = open(TRACE, "w", encoding="utf-8")

    def watch(self, where: str) -> None:
        with open(RUNNING, "w", encoding="utf-8") as out:
            json.dump({"test": where, "limit": self.limit}, out)
        faulthandler.dump_traceback_later(self.limit, exit=True, file=self.trace)

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection(self) -> None:
        self.watch("(collecting tests)")

    # First in, so app plugins and fixtures count towards the test's limit.
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_logstart(self, nodeid: str) -> None:
        self.watch(nodeid)

    # Session-wide teardown runs inside the last test. This covers what is
    # left: report writing and threads that keep the process alive.
    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self) -> None:
        self.watch("(after the last test)")


def pytest_configure(config: pytest.Config) -> None:
    limit = int(os.environ.get("SWBP_TEST_TIMEOUT", "300"))
    if limit > 0 and not config.option.collectonly:
        config.pluginmanager.register(HungTestGuard(limit), "swbp-hung-test-guard")
