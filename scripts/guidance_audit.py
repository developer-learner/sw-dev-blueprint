#!/usr/bin/env python3
"""Guidance that tells a role to do another role's work (D-327).

The rule was written down (D-221), and supervisors broke it on advice they also
found written down: correction logs of the apps told them to build a reference
version first and to hand the coder briefs that reproduce it. An agent reads
those files as instructions, whichever model it is.

Reads what an agent loads by itself or is sent to: CLAUDE.md, AGENTS.md,
CONVENTIONS.md, tasks/CURRENT.md, handoffs, agent files, and any folder of saved
notes named with --also. In a correction log only the last cell, the guard, is an
instruction; the other cells say what happened. History is never deleted. A line
that says "superseded by D-<n>" is history too.

It finds the known ways of saying it, not every way. No finding is not proof.

    guidance_audit.py [APP...] [--also NOTES_DIR...]      exit 1 when it finds any
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

LOADED = ("CLAUDE.md", "AGENTS.md", "CONVENTIONS.md", "HANDOFF.md", "tasks/CURRENT.md",
          "docs/**/*handoff*.md", "docs/**/*HANDOFF*.md", ".opencode/**/*.md", ".claude/**/*.md")
_CODE = r"(?:code|edits?|function|body|implementation|lines|instance|version)"
RULES = [(re.compile(p, re.I), rule, why) for p, rule, why in (
    (r"\b(?:prove|build|write|make|copy|against|start (?:from|with)|using)\b[^.;|]{0,60}\breference "
     r"(?:implementation|solution|version|copy|code|in\b)|\bfile against the reference\b|: a reference implementation",
     "D-319", "builds the code before the coder does"),
    (r"\bbriefs?\b[^.;|]{0,60}\b(?:reproduces?\b|the code (?:the|that) brief)"
     r"|\bapplied result byte for byte|\bcoder output against the brief",
     "D-319", "checks that the coder copied the brief"),
    (rf"\b(?:write|give|use|need|want|prefer)\w*\b[^.;|]{{0,50}}\bverbatim (?:briefs?|{_CODE})"
     rf"|\bgive\b[^.;|]{{0,40}}\bcoders?\b[^.;|]{{0,30}}\b(?:exact|full|finished|complete) {_CODE}"
     rf"|\bbriefs? (?:must |should )?(?:hold|carry|contain|include|spell out)s? (?:the )?(?:exact|full|finished|complete) {_CODE}",
     "D-319", "hands the coder finished code"),
    (r"\b(?:escalat|fail)\w*\b[^|]{0,400}\bland it direct\b|\b(?:TPM|EM|conductor|supervisor) (?:may|should|can) (?:write|fix|edit) "
     r"(?:the )?(?:src|code|app)", "D-319", "another role finishes the coder's task"),
)]
_NOT = re.compile(r"superseded by D-\d|\b(?:never|not|no|don't|instead of|without|refuse[sd]?|against)\b[^.;|]{0,45}$", re.I)


def instructions(line: str) -> str:
    """The part of a line that tells the reader what to do."""
    cells = re.split(r"(?<!\\)\|", line.strip().strip("|"))
    if line.lstrip().startswith("|") and len(cells) >= 3 and re.match(r"\s*\d{4}-\d\d-\d\d\s*$", cells[0]):
        return "|".join(cells[2:])
    return line


def findings(text: str) -> list[tuple[int, str, str, str]]:
    """(line number, rule, why, the words) for each instruction that contradicts a role rule."""
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        if re.search(r"superseded by D-\d", line, re.I):
            continue
        told = instructions(line)
        for pattern, rule, why in RULES:
            for hit in pattern.finditer(told):
                if not _NOT.search(told[max(0, hit.start() - 60):hit.start()]):
                    out.append((number, rule, why, " ".join(hit[0].split())[-110:]))
                    break
    return out


def guidance_files(root: Path) -> list[Path]:
    seen, out = set(), []
    for pattern in LOADED:
        for path in sorted(root.glob(pattern)):
            real = path.resolve()
            if path.is_file() and real not in seen:
                seen.add(real)
                out.append(path)
    return out


def audit(roots: list[Path], also: list[Path]) -> list[dict[str, object]]:
    files = [(path, path.relative_to(root.parent)) for root in map(Path.resolve, roots) for path in guidance_files(root)]
    files += [(path, path.relative_to(folder.parent)) for folder in map(Path.resolve, also) for path in sorted(folder.rglob("*.md"))]
    return [{"file": str(name), "line": line, "rule": rule, "why": why, "words": words}
            for path, name in files for line, rule, why, words in findings(path.read_text(errors="replace"))]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("apps", type=Path, nargs="*", default=[Path(".")])
    parser.add_argument("--also", type=Path, nargs="*", default=[])
    args = parser.parse_args(argv)
    found = audit(args.apps, args.also)
    for f in found:
        print(f"{f['file']}:{f['line']}: {f['why']}: \"{f['words']}\" ({f['rule']})")
    if found:
        print("The role rules win over all of these (docs/TPM-ROLE.md, \"Which instruction wins\"). Keep the history and "
              "add \"superseded by D-319\" to the line, with what to do instead.")
    return bool(found)


if __name__ == "__main__":
    sys.exit(main())
