"""swbp_iphone — make Playwright's WebKit behave like Safari on an iPhone (D-300).

Loaded by ui_check.py only. It changes the browser, never a test or its outcome.

Text size: `font: -apple-system-body` is 17px on an iPhone and 13px in a desktop
WebKit, so every row is shorter than on the phone. Pages that use it get 17px.

Service worker: requests that pass through one are invisible to `page.route` in
WebKit, so a test's stand-in server is bypassed. It is blocked, except for a
test whose own code (or a module string it uses) names `serviceWorker`, or that
is marked `@pytest.mark.service_worker`.
"""
import inspect
import os

import pytest
from playwright.sync_api import Browser

BODY_TEXT = """() => {
  const fix = () => {
    const root = document.documentElement;
    if (!root || !CSS.supports("font", "-apple-system-body")) return;
    const probe = document.createElement("i");
    probe.style.font = "-apple-system-body";
    root.append(probe);
    const mac = getComputedStyle(probe).fontSize;
    probe.remove();
    if (mac !== "17px" && getComputedStyle(root).fontSize === mac) root.style.fontSize = "17px";
  };
  document.addEventListener("DOMContentLoaded", fix);
}"""
_new_context = Browser.new_context
_needs_worker = False


def _iphone_context(self, *args, **kwargs):
    if not _needs_worker:
        kwargs.setdefault("service_workers", "block")
    context = _new_context(self, *args, **kwargs)
    context.add_init_script(f"({BODY_TEXT})()")
    return context


Browser.new_context = _iphone_context


def needs_worker(function, module) -> bool:
    source = inspect.getsource(function)
    return "serviceWorker" in source or any(
        name in source for name, value in vars(module).items()
        if isinstance(value, str) and "serviceWorker" in value)


class FailedTests:
    """Name the failed tests for iphone_check.py, one node id per line."""

    def __init__(self, path):
        self.path = path

    def pytest_runtest_logreport(self, report):
        if report.failed:
            with open(self.path, "a", encoding="utf-8") as out:
                out.write(report.nodeid + "\n")


def pytest_configure(config):
    path = os.environ.get("SWBP_IPHONE_FAILED")
    if path and not hasattr(config, "workerinput"):     # xdist workers report to the main process
        config.pluginmanager.register(FailedTests(path), "swbp-iphone-failed")
    config.addinivalue_line("markers", "service_worker: runs with the app's service worker (D-300)")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    global _needs_worker
    _needs_worker = (item.get_closest_marker("service_worker") is not None
                     or needs_worker(item.function, item.module))
