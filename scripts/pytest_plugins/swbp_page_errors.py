"""swbp_page_errors — record browser page and console errors per test (D-232).

Loaded by the pipeline's sandboxed acceptance runs (`pytest -p
swbp_page_errors`), mounted read-only from the builder. For any test that
uses pytest-playwright's `page` fixture, it listens for uncaught page errors
and console errors and stores them in the test's `user_properties`, which
pytest-json-report writes into the report. test-verdict.py then quotes them
in the retry evidence.

It only observes. It never fails, skips or changes a test, and a test that
does not use `page` is untouched (INV-1: the frozen suite stays the oracle).
everything v26: `app.js` threw a ReferenceError at load; every browser test
reported only a 30 s locator timeout, and the cause never reached the coder.
"""

import pytest


@pytest.fixture(autouse=True)
def _swbp_page_errors(request):
    if "page" not in request.fixturenames:
        yield
        return
    page = request.getfixturevalue("page")
    errors: list[str] = []

    def on_page_error(error) -> None:
        errors.append(f"{getattr(error, 'name', 'Error')}: "
                      f"{getattr(error, 'message', error)}")

    def on_console(message) -> None:
        if message.type == "error":
            errors.append(f"console.error: {message.text}")

    page.on("pageerror", on_page_error)
    page.on("console", on_console)
    request.node.user_properties.append(("swbp_page_errors", errors))
    yield
