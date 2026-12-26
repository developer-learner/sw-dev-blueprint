#!/usr/bin/env python3
"""apply-edit-blocks.py <target-file> <raw-reply-file> [--new-this-milestone] — D-59 coder applier.

The coder's contract for EXISTING files is anchored edit blocks:

    <<<<<<< SEARCH
    (exact copy of a short existing section)
    =======
    (that section with the change applied)
    >>>>>>> REPLACE

or the literal line `=== NO CHANGES ===` when the brief is already satisfied
(the mapped tests still gate the task either way).

Fail-closed: every SEARCH must match the target exactly once; a missing or
ambiguous anchor, or a truncated block, aborts with nothing written. Code the
model never quotes is code it can never delete — the M5..M7 deletion disease
(testchat: full-file retypes silently dropped 99 and 119 lines of working
logic) is impossible by construction.

A complete `=== FILE: <target> ===` … `=== END FILE ===` reply is accepted only
with --new-this-milestone (D-308): no earlier milestone accepted that file, so
every behaviour in it is tested now and a retype has no older work to drop.

Exit: 0 applied (or no-op) · 1 failure, reason on stderr, target untouched.
"""
import re
import sys

from source_paths import read_source, validate_source_path, write_source

OPEN, SEP, CLOSE = "<<<<<<< SEARCH", "=======", ">>>>>>> REPLACE"
NO_CHANGES = "=== NO CHANGES ==="


def fail(msg: str) -> None:
    print(f"edit-block FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def full_markers(raw: str) -> str:
    """D-310: a marker line with fewer or more arrows still says what it is."""
    raw = re.sub(r"(?m)^<{3,} SEARCH[ \t]*$", OPEN, raw)
    return re.sub(r"(?m)^>{3,} REPLACE[ \t]*$", CLOSE, raw)


def whole_file(raw: str) -> tuple[str, str] | None:
    """The path and content of a reply that is one complete, closed file."""
    m = re.fullmatch(r"\s*=== FILE: (.+?) ===\n(.*?)\n=== END FILE ===\s*", raw, re.S)
    return (m.group(1).strip(), m.group(2)) if m and m.group(2).strip() else None


def replace_whole(target: str, reply: tuple[str, str], new_this_milestone: bool) -> None:
    """D-308: write a complete file the coder sent instead of edit blocks."""
    path, content = reply
    if path != target:
        fail(f"coder wrote to '{path}', task named '{target}'")
    if not new_this_milestone:
        fail(f"reply was the whole file; {target} carries work from an earlier milestone, "
             "so only SEARCH/REPLACE edit blocks are accepted — send just the changes")
    try:
        write_source(target, content)
    except (OSError, ValueError) as exc:
        fail(f"unsafe source destination: {exc}")
    print(f"replaced {target} with the complete file in the reply (new this milestone, D-308)")


def parse_blocks(raw: str) -> list[tuple[str, str]]:
    """Extract well-formed blocks; any dangling opener means truncation."""
    blocks = []
    pos = 0
    while True:
        s = raw.find(OPEN, pos)
        if s == -1:
            break
        m = raw.find(SEP, s)
        e = raw.find(CLOSE, s)
        if m == -1 or e == -1 or not (s < m < e):
            fail("malformed or truncated edit block (opener without separator/closer)")
        search = raw[s + len(OPEN):m].strip("\n")
        replace = raw[m + len(SEP):e].strip("\n")
        if not search.strip():
            fail("edit block with empty SEARCH section")
        blocks.append((search, replace))
        pos = e + len(CLOSE)
    return blocks


def main() -> None:
    args = sys.argv[1:]
    new_this_milestone = args[2:] == ["--new-this-milestone"]
    if len(args) != 2 and not new_this_milestone:
        fail("usage: apply-edit-blocks.py <target-file> <raw-reply-file> [--new-this-milestone]")
    target, reply_path = args[0], args[1]
    try:
        validate_source_path(target)
    except (OSError, ValueError) as exc:
        fail(f"unsafe source destination: {exc}")
    raw = full_markers(open(reply_path).read())

    no_changes_declared = bool(
        re.search(rf"^\s*{re.escape(NO_CHANGES)}\s*$", raw, re.M)
    )
    blocks = parse_blocks(raw)
    if no_changes_declared and blocks:
        # A reply that both declares NO CHANGES and carries edit blocks is
        # ambiguous — treating it as a no-op silently discards the edits.
        # Fail; the retry rung then re-briefs with the specific error.
        fail(
            "reply contains both '=== NO CHANGES ===' and edit blocks; "
            "pick one — either omit all edit blocks (true no-op) or omit "
            "the NO-CHANGES line (real edit)"
        )
    if no_changes_declared:
        print("no changes (coder judged brief already satisfied — mapped tests still gate)")
        return
    if not blocks:
        complete = whole_file(raw)
        if complete:
            replace_whole(target, complete, new_this_milestone)
            return
        # Agent-trained models sometimes answer with a tool invocation (e.g.
        # `<tool_call><function=Read>`) instead of edits — vortex v42/v43's
        # Flash Next coder did so on every edit-mode retry. Name that exactly,
        # so the retry brief tells the model what it did wrong.
        if re.search(r"<tool_call>|<function=|\"tool_calls\"", raw):
            fail("reply was a tool call, not edit blocks — the coder has no tools; "
                 "the file's current content is already in the message: reply "
                 "with SEARCH/REPLACE edit blocks (or === NO CHANGES ===) only")
        fail("reply contained no edit blocks and no NO-CHANGES line")

    try:
        src = read_source(target)
    except (OSError, ValueError) as exc:
        fail(f"unsafe source destination: {exc}")

    # Uniqueness is validated against the ORIGINAL file — the one the coder
    # actually saw — for every block, before anything is applied. Checking
    # against progressively-mutated text let an anchor that was ambiguous in
    # the original become "unique" after an earlier block in the same reply
    # consumed one of its occurrences (audit find, 2026-07-11): the exact
    # confident-wrong-edit class this applier exists to make impossible.
    for i, (search, _replace) in enumerate(blocks, 1):
        n = src.count(search)
        if n == 0:
            head = search.splitlines()[0][:60] if search.splitlines() else ""
            fail(f"block {i}: SEARCH not found in {target} (starts: {head!r})")
        if n > 1:
            fail(f"block {i}: SEARCH matches {n} places in {target} — ambiguous anchor")

    out = src
    for i, (search, replace) in enumerate(blocks, 1):
        if out.count(search) != 1:
            fail(
                f"block {i}: SEARCH was unique in the original file but not "
                f"after earlier blocks were applied — blocks overlap or "
                f"repeat; nothing written"
            )
        out = out.replace(search, replace, 1)

    # Post-apply integrity (testchat M20/M21): a REPLACE payload that itself
    # contains marker lines parses as a well-formed block yet writes raw
    # conflict markers into the target — the corruption then ships silently
    # (browsers skip malformed CSS; greps still match). The applied result
    # must never contain any marker line, fail-closed.
    for ln in out.splitlines():
        stripped = ln.strip()
        if stripped.startswith("<<<<<<<") or stripped.startswith(">>>>>>>") or stripped == SEP:
            fail(
                f"applied result would contain an edit-block marker line "
                f"({stripped[:30]!r}) — a REPLACE payload embedded markers; "
                f"nothing written"
            )

    try:
        write_source(target, out)
    except (OSError, ValueError) as exc:
        fail(f"unsafe source destination: {exc}")
    print(f"applied {len(blocks)} edit block(s) to {target}")


if __name__ == "__main__":
    main()
