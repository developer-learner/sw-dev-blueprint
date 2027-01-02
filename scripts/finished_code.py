#!/usr/bin/env python3
"""Finds finished code in instructions (D-319).

The supervisor says what must be true; the coder writes the code (D-221). That
rule was prose, and most briefs of 2026-09 to 2026-12 broke it. This counts the
*statements* a text carries: assignments, returns, branches, calls that stand
alone, style rules, page elements. It does not look for wording or for code
fences, so code in a sentence, on one line or in a table cell counts the same.

Not statements, and always welcome in a brief: names, paths and signatures,
interfaces and data shapes, input and output examples, queries, commands, and
any line the file already holds (an anchor that says where to work).

It cannot judge everything. Prose that dictates each step passes, and so does an
answer below the limit, or one hidden in a test or an approved design. What gets
through is measured after the build (authorship.py). The limit is set from past
briefs; docs/PROVENANCE.md has the figures.

  finished_code.py TEXT [--current SOURCE]     judge one brief before a freeze
  finished_code.py --replay APP [--spec 218-223]
      judge the briefs an app's coder was really given, read from its history,
      beside what authorship.py measured for the same file. Changes nothing.
"""
from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BLOCK_LIMIT = 3    # code set out on its own lines
TOTAL_LIMIT = 12   # with statements inside sentences, which also state rules

_FENCE = re.compile(r"^\s*(```|~~~)")
_INLINE = re.compile(r"`+([^`]+)`+")
_COMMENT = re.compile(r"^\s*(?://|#(?!\w[\w-]*[\s.:{\[>,]|\[)|/\*|\*(?:\s|/|$)|<!--)")
_CONTROL = r"(?:if|for|while|switch|elif|else|try|catch|except|finally|with|do)"
_NAME = r"[A-Za-z_$][\w$]*(?:\??\.[\w$]+|\[[^\]]*\]|\([^()]*\))*"
_CODEISH = re.compile(r"[()\[\]{}=.'\"`+*/<>!?_]|^\S+$")
_EDIT_MARK = re.compile(r"^\s*(?:<{7} SEARCH|>{7} REPLACE)\s*$", re.M)
_NOT_CODE = {"json", "jsonc", "text", "txt", "sh", "bash", "shell", "console", "http", "sql", "yaml", "toml",
             "csv", "markdown", "md", "diagram", "mermaid"}

_STATEMENT = [re.compile(p) for p in (
    r"^(?:export\s+)?(?:const|let|var)\s+[\w$\[{][^=]*=(?![=>])\s*\S",
    rf"^{_NAME}\s*(?::\s*[\w\[\], .|]+)?\s*(?:[-+*/|&?]{{1,2}})?=(?![=>])\s*\S",
    r"^(?:await|yield|del|raise|throw|assert)\s+[\w$(\[]\S*[(.\[\w]",
    rf"^(?:\}}\s*)?{_CONTROL}\s*\(.*\)?",
    r"^(?:if|for|while|with|elif|async for|async with)\s+[^,]*[\w)\]'\"]:$",
    r"^(?:try|else|finally|except\b[^,]*):$",
)]
_BRANCH = re.compile(r"^(?:if|for|while|with|elif|async for|async with|except)\s.+:$")
_BODY = re.compile(r"(?:\)|=>|\belse|\btry|\bfinally)\s*\{(?=[^{}]*[;}])")
_COPY = re.compile(r"(?:\b[\w'’-]+[,.:;]? ){4}")   # words for the page, not code
_RETURN = re.compile(r"^return\b\s*(.*)$")
_CALL = re.compile(rf"^(?:await\s+|void\s+)?{_NAME}\(.*$")
_STYLE = re.compile(r"^-{0,2}[a-z][a-z-]*\s*:\s*[^\s:{}][^:{}]*$")
_ELEMENT = re.compile(r"<(?!!)[a-zA-Z][\w-]*(?:\s+[\w:@-]+(?:=(?:\"[^\"]*\"|'[^']*'|\S+))?)*\s*/?>")
_SIGNATURE = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:def|function|class|interface|type|enum|struct|protocol|func)\b")
_DATA = re.compile(r"^[\"'][^\"']*[\"']\s*:|^[\[\]{}(),;\s]*$")


def _segments(line: str) -> list[tuple[str, bool]]:
    """The line cut where a statement can end, outside quotes and brackets,
    each piece with whether a `;` or a brace closed it."""
    out, piece, depth, quote = [], "", 0, ""
    for at, ch in enumerate(line):
        if quote:
            piece += ch
            if ch == quote and line[at - 1] != "\\":
                quote = ""
            continue
        if ch in "\"`" or (ch == "'" and not (at and line[at - 1].isalnum())):
            quote = ch
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(depth - 1, 0)
        if ch in ";{}" and (depth == 0 or ch != ";"):
            out.append((piece, True))
            piece = ""
        else:
            piece += ch
    out.append((piece, False))
    return out


def _is_statement(piece: str, closed: bool, code: bool, calls: bool) -> bool:
    piece = piece.strip().rstrip(",")
    if len(piece) < 4 or _SIGNATURE.match(piece) or _DATA.match(piece) or _COMMENT.match(piece):
        return False
    found = _RETURN.match(piece)
    if found:
        value = found[1].strip()
        return bool(value) and (code or closed) and bool(_CODEISH.search(value)) and (
            closed or not re.match(r"[a-z]+ [a-z]+ [a-z]+", value))
    if code and _BRANCH.match(piece):
        return True
    if any(p.match(piece) for p in _STATEMENT):
        # "x = 3" in a sentence is a value; in code it is a step.
        return code or closed
    if _CALL.match(piece) and piece.count("(") <= piece.count(")") and piece.endswith(")"):
        return closed or calls
    return closed and bool(_STYLE.match(piece))


def _count(line: str, code: bool, calls: bool = False) -> int:
    if _COMMENT.match(line):
        return 0
    elements = len(_ELEMENT.findall(line))
    plain = _ELEMENT.sub(" ", line)
    return elements + sum(_is_statement(piece, closed, code, calls) for piece, closed in _segments(plain))


def measure(text: str, known: str = "") -> tuple[int, int]:
    """(lines of finished code set out as code, statements in all) that `text`
    adds to `known`, the file as it is now."""
    have = {squeezed for line in known.splitlines() if (squeezed := "".join(line.split()))}

    def held(piece: str) -> bool:
        piece = "".join(piece.split())
        return piece in have or (len(piece) > 11 and any(piece in old for old in have))

    block = total = other = 0
    anchored, fence, kind, before = False, "", "", ""
    for line in text.splitlines():
        mark = _FENCE.match(line)
        if mark and (not fence or mark[1] == fence):
            fence = "" if fence else mark[1]
            kind = line.strip(" `~").lower() if fence else ""
            continue
        if not line.strip():
            before = ""
            continue
        # Set out as code: fenced, or indented on its own under a blank line,
        # a colon or another such line.
        indented = bool(re.match(r"^(?: {4}|\t)", line)) and (
            before in ("", "code") or bool(re.search(r"(?::|\b(?:with|by|is|add|insert))$", before)))
        if fence and kind in _NOT_CODE:
            continue
        if fence or indented:
            before = "code"
            if held(line):
                anchored = anchored or len("".join(line.split())) > 11
                continue
            # A call against the margin is an example of use; inside a body, a step.
            found = _count(line, True, calls=line[0] in " \t")
            block += found
            other += not (found or not fence or _COMMENT.match(line) or _COPY.search(line)
                          or _SIGNATURE.match(line.strip()))
            total += found
            continue
        before = line.strip()
        for span in _INLINE.findall(line):
            if held(span):
                anchored = anchored or len("".join(span.split())) > 11
            else:
                total += _count(span, True)
        if not held(line):
            found = _count(_INLINE.sub(" ", line), False)
            total += found
            # A whole line that is code needs no fence to be code.
            block += found if _bare_code(line) else 0
    # New lines beside a line the file holds say where they go: an edit.
    return (block + other if anchored else block), total


_LEAD = re.compile(r"^\s*(?:(?:[Ll]ine|[Ss]tep)\s+\d+\s*[:.)]\s*|\(?[a-z]\)\s+|(?:→|->|=>|–|—|◦)\s+|>\s?|[-*•]\s+|\+\s?|\(?\d+[.):]\s+|\d+\s{2,}|</?(?:pre|code|samp)[^>]*>)")
_QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|`[^`]*`|/(?:[^/\s\\]|\\.)+/")
_WORDS = {"and", "as", "async", "await", "case", "catch", "class", "const", "def", "del", "delete", "elif", "else",
          "except", "export", "extends", "finally", "for", "from", "function", "if", "import", "in", "instanceof", "is",
          "lambda", "let", "new", "not", "of", "or", "raise", "return", "static", "throw", "try", "typeof", "var",
          "void", "while", "with", "yield", "func", "guard", "private", "public", "final"}
_LITERAL = re.compile(r"^[\s\d.,_+\-*/%()\[\]{}:\"]*(?:(?:true|false|null|none|undefined|px|ms|rem|em|s)\b[\s\d.,;)\]}]*)*$", re.I)
_ASSIGN = re.compile(rf"^(?:(?:export|const|let|var|static|final|private|public)\s+)*[\[{{(]?{_NAME}(?:\s*,\s*{_NAME})*[\]}})]?"
                     r"\s*(?::\s*[\w\[\], .|<>?]+)?\s*(?:[-+*/|&?%]{1,2})?=(?![=>])\s*(.+)$")


def _plain(line: str) -> str:
    """The line without what a document puts around it: a quote mark, a bullet,
    a number, a diff sign, a table row, backticks."""
    line = line.strip()
    if line.startswith("|") and line.endswith("|"):
        cells = [c.strip() for c in line.strip("|").split("|") if c.strip()]
        line = cells[-1] if cells else ""
    while (cut := _LEAD.sub("", line, count=1).strip()) != line:
        line = cut
    named = re.match(r"^(?:[A-Za-z]+ ){0,3}`([^`]+)`[.,;]?$", line)    # "Add `x`"
    if named:
        line = named[1].strip()
    if len(line) > 4 and line[:2] == line[-2:] == "**":
        line = line[2:-2].strip()
    return re.sub(r"</?(?:pre|code|samp)[^>]*>$", "", line).strip()


def _strict(line: str) -> tuple[bool, bool]:
    """(a statement, no prose) for a line taken alone, whatever stands around it.
    Two plain words side by side, neither of them a keyword, are prose."""
    bare = _QUOTED.sub('""', line)
    if _ELEMENT.match(line):
        return True, True
    for a, b in re.findall(r"(?<![\w$.])([A-Za-z]\w*)(?= ([A-Za-z]\w*))", bare):
        if a not in _WORDS and b not in _WORDS:
            return False, False
    if not bare or _COMMENT.match(line) or _SIGNATURE.match(bare) or _DATA.match(line):
        return False, True
    ended = bare[-1] in ";{"
    if re.match(r"^return\b", bare):
        return len(bare) > 7 and bool(_CODEISH.search(bare[7:]) or ended), True
    if re.match(r"^(?:raise|throw|yield|await|del)\s+[\w(]", bare):
        return "(" in bare or ended, True
    if re.match(rf"^(?:\}}\s*)?{_CONTROL}\b", bare) and (bare[-1] in ":{;" or re.match(r"^\}?\s*\w+(?: if)?\s*\(.*\).+$", bare)):
        return bare not in ("with:", "do:", "for:", "if:"), True
    found = _ASSIGN.match(bare)
    if found:
        return not _LITERAL.match(found[1]), True
    if bare[-1] == ";" and (_CALL.match(bare) or _STYLE.match(bare[:-1])):
        return True, True
    code = bool(_CALL.match(bare) and bare[-1] in "),") or bare[0] in "})]" or bare.endswith((",", "(", "[", "=>"))
    return False, code


def _wrapped(line: str) -> str:
    """The statement a comment sign or quotation marks stand around, or ""."""
    inner = re.sub(r"^(?:#|//)\s+", "", line)
    if re.match(r"^\".{4,}\",?$", line):
        inner = line.rstrip(",")[1:-1].replace('\\"', '"').strip()
    return inner if inner != line and _strict(inner)[0] else ""


def disguised(text: str, known: str = "") -> int:
    """The most statements that follow each other, however they are set out:
    fenced under any name, indented by any amount, quoted, numbered, as bullets,
    in a table, as a diff, or on one line."""
    have = {"".join(line.split()) for line in known.splitlines()}
    most = run = small = 0    # small: steps that count beside a real statement only
    fence, shell, doc = "", False, False
    for raw in text.splitlines():
        mark = _FENCE.match(raw)
        if mark:
            fence = "" if fence else mark[1]
            shell = raw.strip(" `~").lower() in ("sh", "bash", "shell", "console")
            continue
        for span in _INLINE.findall(raw):    # a whole body in one line of a sentence
            if not shell and "".join(span.split()) not in have:
                parts = [p for p, _ in _segments(span) if p.strip()]
                most = max(most, sum(_strict(p.strip() + ";")[0] for p in parts) if len(parts) > 2 else 0)
        line = _plain(raw)
        if raw.count('"""') == 1:
            doc = not doc
            continue
        if not line or doc or "".join(line.split()) in have:
            continue
        line = _wrapped(line) or line
        statement, code = _strict(line)
        if shell and (statement or code) and not re.search(r"^<\w|\s=\s|[:;{]$|^return\b", line):
            statement = code = False
        if statement:
            run += 1
        elif code:
            small += bool(_CALL.match(line) or _ASSIGN.match(line) or re.search(r"(?:\+\+|--);?$", line))
        elif not (_COMMENT.match(line) or _SIGNATURE.match(line) or re.match(r"^(?:[\w'`]+ ){1,7}[\w'`]+:$", line)):
            run = small = 0
        most = max(most, run + small if run else 0)
    return most


def _bare_code(line: str) -> bool:
    """A line that is code without a fence, or holds a whole body in braces."""
    line = line.strip()
    return bool(_BODY.search(line)) or (
        "`" not in line and (line[-1] in ";{}" or line.startswith(("<", "}"))))


def finding(text: str, known: str = "") -> str:
    """Why `text` may not go to a coder, or "" when it may."""
    if _EDIT_MARK.search(text):
        return "it is written as edit blocks, which is the coder's own answer"
    block, total = measure(text, known)
    block = max(block, disguised(text, known))
    if block >= BLOCK_LIMIT:
        return f"it sets out {block} lines of finished code"
    if total >= TOTAL_LIMIT:
        return f"it carries {total} finished statements in its sentences"
    return ""


# Unambiguous implementation syntax prohibited even once in hierarchical
# instructions or shared contracts (unless already present in `known`).
_HIER_DIFF = re.compile(r"(?m)^\s*(?:diff --git |@@ -\d|<<<<<<< SEARCH|>>>>>>> REPLACE)")
_HIER_DECL = re.compile(
    r"\b(?:var|let|const)\s+"
    r"(?:[\w$]+|\{[^}\n]+\}|\[[^\]\n]+\])"
    r"(?:\s*:\s*[\w$<>\[\], .|?]+)?\s*=(?![=>])"
)
_HIER_CONTROL = re.compile(
    r"\bif\s*\([^\n;]+?\)\s*(?:\{|return\b|throw\b)"
    r"|\b(?:for|while)\s*\([^\n{}]+\)\s*\{"
    r"|\b(?:if|elif|while)\s+[^:\n]+:\s*(?:return|raise|break|continue)\b"
)
_HIER_FUNC_BODY = re.compile(
    r"\bdef\s+\w+\([^)]*\)(?:\s*->[^:\n]+)?:\s*(?:return|raise|\w+\s*=)"
    r"|\bfunction\s*[\w$]*\s*\([^)]*\)\s*\{\s*[^}\s]"
    r"|=>\s*\{[^{}\n]*(?:;|\b(?:return|throw|const|let|var)\b)"
)
_HIER_SEMI_ASSIGN = re.compile(
    r"\b[\w$]+(?:\.[\w$]+|\[[^\]\n]+\])+\s*=(?![=>])\s*[^;\n]+;"
)
_HIER_PROP_ASSIGN = re.compile(
    r"\b[\w$]+(?:\.[\w$]+|\[[^\]\n]+\])+\s*=(?![=>])\s*\S+"
)
_HIER_REPLACE = re.compile(
    r"\b(?:replace|change)\s+`([^`]+)`\s+(?:with|to)\s+`([^`]+)`",
    re.I,
)
_HIER_ADVISORY = re.compile(
    r"\b(?:if|for|while)\s*\(|\b\w+(?:\.\w+)+\([^\n)]*\)\s*;"
    r"|\b(?:first|step 1)\b.{0,280}\bthen\b.{0,280}\b(?:then|finally)\b",
    re.I | re.S,
)
_HIER_AGG_ASSIGN_LIMIT = 6

# Python has no declaration keyword, so the JavaScript-shaped checks above
# (`const x = ...;`, `if (...) {`) let a Python body through when it stays
# under BLOCK_LIMIT (D2 audit). These are Python statements: a local
# assignment with a computed value, a return, raise, yield or del, or a
# control line ending in a colon. Signatures, data, annotated fields and
# lines ending like JavaScript are left to the checks above.
_PY_STATEMENT = re.compile(
    r"^(?:return\s+\S|raise\s+\w|yield\b|del\s+\w"
    r"|(?:if|elif|while|for|with|except|async\s+for|async\s+with)\b.*:$"
    r"|(?:else|try|finally):$)"
)
_PY_ANNOTATED = re.compile(r"^[A-Za-z_]\w*\s*:\s*[^=]+=")
_PY_INLINE_LIMIT = 2   # one `total = a + b` in a sentence can be an invariant
# Assignments alone stay with the calibrated aggregate check; a return, raise
# or branch beside another statement is a function body.


def _python_statement(line: str) -> bool:
    bare = line.strip()
    if len(bare) < 4 or _SIGNATURE.match(bare) or _DATA.match(bare) or _COMMENT.match(bare):
        return False
    if _PY_STATEMENT.match(bare):
        return True
    if bare.endswith((";", "{", "}", ",", "(", "[")):
        return False
    if _PY_ANNOTATED.match(bare) or "==" in bare:
        return False
    found = _ASSIGN.match(_QUOTED.sub('""', bare))
    return bool(found) and not _LITERAL.match(found[1])


def _python_code_reason(text: str, have: set[str]) -> str:
    """A Python statement set out as code, or two in backticks, that the file
    does not already hold."""
    fence, kind, before, inline, steps, setout = "", "", "", 0, 0, 0
    for line in text.splitlines():
        mark = _FENCE.match(line)
        if mark and (not fence or mark[1] == fence):
            fence = "" if fence else mark[1]
            kind = line.strip(" `~").lower() if fence else ""
            continue
        if not line.strip():
            before = ""
            continue
        if _in_known(line, have):
            before = "code" if fence else line.strip()
            continue
        indented = bool(re.match(r"^(?: {4}|\t)", line)) and (
            before == "code" or before.endswith(":"))
        if (fence and kind not in _NOT_CODE) or indented:
            before = "code"
            if _python_statement(line):
                # One assignment at the margin can be an example of use.
                setout += 1
                if _PY_STATEMENT.match(line.strip()) or setout >= 2:
                    return "Python implementation statement"
            continue
        before = line.strip()
        for span in _INLINE.findall(line):
            if not _in_known(span, have) and _python_statement(span):
                inline += 1
                steps += bool(_PY_STATEMENT.match(span.strip()))
        if inline >= _PY_INLINE_LIMIT and steps:
            return "Python implementation statements in backticks"
    return ""


def _known_lines(known: str) -> set[str]:
    return {s for line in known.splitlines() if (s := "".join(line.split()))}


def _in_known(piece: str, have: set[str]) -> bool:
    squeezed = "".join(piece.split())
    return bool(squeezed) and (
        squeezed in have or (len(squeezed) > 11 and any(squeezed in old for old in have))
    )


def _hierarchical_code_reason(text: str, known: str = "") -> str:
    """Detect unambiguous implementation code in a single hierarchical entry."""
    why = finding(text, known)
    if why:
        return why
    have = _known_lines(known)
    # Strip existing-file anchors before scanning for inline implementation syntax.
    lines = [line for line in text.splitlines() if not _in_known(line, have)]
    if not lines:
        return ""
    scrubbed_lines = []
    for line in lines:
        if _HIER_DIFF.search(line):
            return "patch or diff block"
        for m in _HIER_REPLACE.finditer(line):
            repl = m.group(2).strip()
            if not _in_known(repl, have) and (
                _HIER_CONTROL.search(repl)
                or _HIER_DECL.search(repl)
                or _HIER_FUNC_BODY.search(repl)
                or ";" in repl
                or _count(repl, True, calls=True) > 0
            ):
                return "literal code replacement directive"
        # Check backticked spans for chained statements (`a(); b();`).
        for span in _INLINE.findall(line):
            if _in_known(span, have):
                continue
            parts = [p.strip() for p, _ in _segments(span) if p.strip()]
            if len(parts) >= 2 and sum(_count(p, True, calls=True) for p in parts) >= 2:
                return "chained inline implementation statements"
        # Remove backticked spans that are verbatim anchors from `known`.
        scrubbed = _INLINE.sub(
            lambda m: "" if _in_known(m.group(1), have) else m.group(0), line
        )
        scrubbed_lines.append(scrubbed)
    scrubbed_text = "\n".join(scrubbed_lines)
    if _HIER_DECL.search(scrubbed_text):
        return "local variable declaration"
    if _HIER_CONTROL.search(scrubbed_text):
        return "inline control-flow implementation"
    if _HIER_FUNC_BODY.search(scrubbed_text):
        return "inline function body"
    if _HIER_SEMI_ASSIGN.search(scrubbed_text):
        return "inline assignment statement"
    return _python_code_reason(text, have)


def hierarchical_findings(
    entries: list[tuple[str, str]],
    known: str = "",
) -> list[tuple[str, str, str]]:
    """Return (severity, category, reason) for hierarchical instructions/contracts.

    severity: 'reject' or 'warn'
    category: 'code' (unambiguous implementation), 'aggregate' (distributed across
              changes), or 'advisory' (prose-style nudge, render-only).
    """
    results: list[tuple[str, str, str]] = []
    change_texts: list[str] = []
    any_change_code_reject = False
    for name, text in entries:
        if name.startswith("change "):
            change_texts.append(text)
        reason = _hierarchical_code_reason(text, known)
        if reason:
            if name.startswith("change "):
                any_change_code_reject = True
            results.append(("reject", "code", f"{name}: {reason}"))
        elif _HIER_ADVISORY.search(text):
            results.append(
                ("warn", "advisory", f"{name}: check for step-by-step implementation directions")
            )
    if len(change_texts) > 1 and not any_change_code_reject:
        combined = "\n".join(change_texts)
        combined_why = finding(combined, known)
        if combined_why:
            results.append(
                (
                    "reject",
                    "aggregate",
                    f"combined instructions across {len(change_texts)} changes: {combined_why}",
                )
            )
        else:
            have = _known_lines(known)
            prop_assigns = [
                m.group(0)
                for m in _HIER_PROP_ASSIGN.finditer(combined)
                if not _in_known(m.group(0), have)
            ]
            if len(prop_assigns) >= _HIER_AGG_ASSIGN_LIMIT:
                results.append(
                    (
                        "reject",
                        "aggregate",
                        f"combined instructions across {len(change_texts)} changes: "
                        f"{len(prop_assigns)} distributed property assignments",
                    )
                )
    return results


ADVICE = ("Say what must be true, the names and signatures, the data shapes and an example; the coder writes the "
          "code (D-221, D-319). If the CEO agreed to hand over the code, record it first: swbp exception --kind supplied-code")


def _sections(text: str) -> Iterator[tuple[str, str]]:
    """(heading, body) for each heading of a document, fences respected."""
    heading, body, fence = "the opening", [], ""
    for line in text.splitlines():
        mark = _FENCE.match(line)
        if mark and (not fence or mark[1] == fence):
            fence = "" if fence else mark[1]
        if not fence and re.match(r"#{1,6}\s", line):
            yield heading, "\n".join(body)
            heading, body = line.lstrip("# ").strip(), []
        else:
            body.append(line)
    yield heading, "\n".join(body)


def document_errors(name: str, text: str, known: str) -> list[str]:
    """Finished code in a requirements or architecture document. `known` holds
    the frozen copy and the app's files: carried text is not judged again."""
    return [f"{name}, \"{heading}\": {why}. {ADVICE}"
            for heading, body in _sections(text) if (why := finding(body, known))]


# A dotted module, and at most one name in it: `src.services.files:extract`. No statement has this form.
_ENTRY_POINT = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?::[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)?", re.ASCII)


def contract_errors(contracts: dict, known: str) -> list[str]:
    """Finished code inside a contract entry. Checks and maps are not entries."""
    def texts(value: object) -> Iterator[str]:
        if isinstance(value, str):
            yield value
        elif isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            yield "\n".join(value)
        elif isinstance(value, (list, dict)):
            for child in value.values() if isinstance(value, dict) else value:
                yield from texts(child)

    errors = []
    for key, value in contracts.items():
        if key in ("smoke_checks", "test_mapping", "files", "changed_files", "no_edit_files", "prototype_refs"):
            continue
        if key == "entry_points" and isinstance(value, list):
            # New names beside standing ones are not an edit. The standing ones stay: anything else beside them is.
            value = [v for v in value if not (isinstance(v, str) and _ENTRY_POINT.fullmatch(v)) or (len(v) > 11 and v in known)]
        for text in texts(value):
            # A string is set out as code when it has lines of its own.
            why = finding(f"```\n{text}\n```" if "\n" in text else text, known)
            if why:
                errors.append(f"contracts.json, {key}: {why}. {ADVICE}")
    return errors


def brief_error(name: str, text: str, known: str, excepted: bool) -> str:
    """One brief, whoever wrote it. An exception never hides that it was used."""
    why = finding(text, known)
    return "" if not why or excepted else f"{name}: {why}. {ADVICE}"


def replay(app: Path, first: int, last: int) -> list[dict[str, object]]:
    """The first-attempt brief of every recorded coder call, each once."""
    import authorship

    def show(ref: str) -> str:
        return authorship.git(app, "show", ref)

    def judge(sha: str) -> dict[str, object] | None:
        task = authorship.RE_TASK.match(authorship.git(app, "log", "-1", "--format=%s", sha).strip())
        version = show(f"{sha}:scripts/.approved/VERSION").strip()
        if not task or int(task[2]) > 1 or not version.isdigit() or not first <= int(version) <= last:
            return None
        names = authorship.git(app, "show", "--name-only", "--format=", sha).splitlines()
        code = [n for n in names if not n.startswith(authorship.EVIDENCE)]
        prompt = next((show(f"{sha}:{n}") for n in names
                       if n.startswith(authorship.EVIDENCE) and n.endswith("/prompt.txt")), "")
        if len(code) != 1 or not prompt or authorship.RETRY in prompt:
            return None
        plan = json.loads(show(f"{sha}:tasks/plan.json") or "{}").get("tasks", [])
        brief = next((t["brief"] for t in plan if t["id"] == task[1]), "")
        before = show(f"{sha}^:{code[0]}")
        told, _, design = authorship.told(prompt, code[0], before, lambda ref: show(f"{sha}:scripts/.approved/{ref}"))
        added = authorship.added_lines(before, show(f"{sha}:{code[0]}"))
        given = sum(line in told for line in added)
        drawn = sum(line in design and line not in told for line in added)
        return {"spec": int(version), "file": code[0], "brief": brief, "new_lines": len(added), "given_lines": given,
                "measured": authorship.classify(len(added), given, drawn), "refused": finding(brief, before)}

    shas = authorship.git(app, "log", "--all", "--no-merges", "-E", r"--grep=^\[task ", "--format=%H").split()
    with ThreadPoolExecutor(8) as pool:
        rows = [row for row in pool.map(judge, shas) if row and row["brief"]]
    unique = {(row["file"], row["brief"]): row for row in rows}
    return sorted(unique.values(), key=lambda row: (row["spec"], row["file"]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("text", nargs="?", type=Path)
    parser.add_argument("--current", type=Path, help="the source file as it is now")
    parser.add_argument("--replay", type=Path, metavar="APP")
    parser.add_argument("--spec", default="0-999999", metavar="FIRST-LAST")
    args = parser.parse_args(argv)
    if args.replay:
        first, _, last = args.spec.partition("-")
        rows = replay(args.replay, int(first), int(last or first))
        for row in rows:
            print(f"v{row['spec']} {row['file']}: {'REFUSED, ' + str(row['refused']) if row['refused'] else 'accepted'}"
                  f" | measured {row['measured']}, {row['given_lines']} of {row['new_lines']} new lines were in the prompt")
        for kind in sorted({str(row["measured"]) for row in rows}):
            mine = [row for row in rows if row["measured"] == kind]
            print(f"{kind}: {sum(bool(row['refused']) for row in mine)} of {len(mine)} refused")
        return 0
    if not args.text:
        parser.error("name a text file, or --replay APP")
    why = finding(args.text.read_text(), args.current.read_text() if args.current and args.current.is_file() else "")
    print(f"REFUSED: {why}. {ADVICE}" if why else "accepted")
    return 1 if why else 0


if __name__ == "__main__":
    raise SystemExit(main())
