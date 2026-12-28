"""swbp_compare — a failed comparison shows both values (D-324).

Loaded by the pipeline's sandboxed acceptance runs (`pytest -p swbp_compare`),
mounted read-only from the builder. Pytest shortens a list to its first six
items and says "Use -v to get more diff". The coder cannot, so it guessed:
testchat v164 was told "Right contains 4 more items" and never saw which.

It only adds text to a failure pytest already explains. It never fails, skips
or changes a test.
"""
import pytest

ROOM = 180   # characters per side; test-verdict.py keeps the start of the message


def part(mine: str, other: str) -> str:
    """The whole text, or the part around the first difference."""
    if len(mine) <= ROOM:
        return mine
    same = next((i for i, (a, b) in enumerate(zip(mine, other)) if a != b), min(len(mine), len(other)))
    start = min(max(0, same - ROOM // 3), len(mine) - ROOM)
    return ("..." if start else "") + mine[start:start + ROOM] + ("..." if start + ROOM < len(mine) else "")


@pytest.hookimpl(hookwrapper=True)
def pytest_assertrepr_compare(op, left, right):
    found = (yield).get_result()
    if op == "==" and found and found[0] and all(type(v) in (list, tuple, dict) for v in (left, right)):
        try:
            a, b = repr(left), repr(right)
        except Exception as exc:   # a value that cannot be shown keeps pytest's own text
            a = b = f"<cannot be shown: {type(exc).__name__}>"
        found[0] = [found[0][0], f"Left side: {part(a, b)}", f"Right side: {part(b, a)}", *found[0][1:]]
