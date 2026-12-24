#!/usr/bin/env python3
"""Who wrote each file of a milestone: the coder, or its instructions (D-289).

A brief may describe a behavior, or carry the finished code ("Find exactly /
Replace by"). Accepting a copied change says the pipeline works. It says
nothing about whether the coder could have written it. For every file the coder
changed, this compares the lines it added with everything it was given to read
(the committed prompt, without the file itself and the files it depends on):

  independent  at most 10% of the new lines stood in the instructions
  guided       between the two
  supplied     at least 80% did
  unmeasured   no prompt was kept, or the change added no line worth comparing

Only the first two are evidence about the coder; each has its own first-attempt
figure. Lines under 8 characters, such as a lone bracket, are not compared.
Reads git only, so it works on any finished milestone:

    authorship.py [--root APP] <first commit>..<milestone>
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import Counter
from pathlib import Path

CLASSES = ("independent", "guided", "supplied", "unmeasured")
INDEPENDENT_AT_MOST, SUPPLIED_AT_LEAST, SHORTEST_LINE = 0.1, 0.8, 8
EVIDENCE = ".swbp-evidence/"
RE_TASK = re.compile(r"^\[task ([^\]]+)\] attempt (\d+)")
RE_INTERFACE = re.compile(r"\n### interface \(.*?\n```\n.*?\n```(?=\n|$)", re.S)
RETRY = "The previous attempt failed with:"


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, errors="replace").stdout


def squeeze(text: str) -> str:
    return "".join(text.split())


def given_text(prompt: str, path: str, before: str) -> str:
    """The prompt without the code the coder was only shown: the current file
    and the files it depends on."""
    prompt = prompt.replace(f"### existing ({path})\n```\n{before}\n```\n", "")
    return squeeze(RE_INTERFACE.sub("", prompt))


def added_lines(before: str, after: str) -> list[str]:
    had = Counter(squeeze(line) for line in before.splitlines())
    lines = []
    for line in map(squeeze, after.splitlines()):
        if had[line]:
            had[line] -= 1
        elif len(line) >= SHORTEST_LINE:
            lines.append(line)
    return lines


def classify(added: int, given: int) -> str:
    if not added:
        return "unmeasured"
    share = given / added
    return ("supplied" if share >= SUPPLIED_AT_LEAST else
            "independent" if share <= INDEPENDENT_AT_MOST else "guided")


def files_written(root: Path, rev_range: str) -> list[dict[str, object]]:
    """One entry per file the coder changed in the range, oldest first."""
    found: dict[str, dict] = {}
    log = git(root, "log", "--reverse", "--no-merges", "--topo-order", "-E", r"--grep=^\[task ", "--format=%H%x1f%s", rev_range)
    for row in log.splitlines():
        sha, subject = row.split("\x1f", 1)
        task = RE_TASK.match(subject)
        names = git(root, "show", "--name-only", "--format=", sha).splitlines()
        code = [name for name in names if not name.startswith(EVIDENCE)]
        if not task or len(code) != 1:
            continue
        path = code[0]
        before = git(root, "show", f"{sha}^:{path}")
        entry = found.setdefault(path, {"file": path, "attempts": 0, "retry": False, "before": before, "given": ""})
        entry.update(task=task.group(1), sha=sha, attempts=entry["attempts"] + 1)
        prompt = next((git(root, "show", f"{sha}:{n}") for n in names
                       if n.startswith(EVIDENCE) and n.endswith("/prompt.txt")), "")
        entry["retry"] |= int(task.group(2)) > 1 or RETRY in prompt
        entry["given"] = entry["given"] + "\n" + given_text(prompt, path, before) if prompt else ""
    result = []
    for path, entry in found.items():
        added = added_lines(entry["before"], git(root, "show", f"{entry['sha']}:{path}"))
        copied = sum(line in entry["given"] for line in added)
        kind = classify(len(added), copied) if entry["given"] else "unmeasured"
        result.append({"file": path, "task": entry["task"], "class": kind, "new_lines": len(added),
                       "given_lines": copied if entry["given"] else None,
                       "first_attempt": entry["attempts"] == 1 and not entry["retry"]})
    return result


def summary(files: list[dict[str, object]], accepted: set[str] | None = None) -> dict[str, object]:
    """Files and first-attempt acceptance per class. `accepted` limits success
    to those task ids; None means the milestone, so every file, was accepted."""
    out: dict[str, object] = {}
    for kind in CLASSES:
        mine = [f for f in files if f["class"] == kind]
        first = sum(bool(f["first_attempt"]) and (accepted is None or f["task"] in accepted) for f in mine)
        out[kind] = {"files": len(mine), "first_attempt_accepted": first,
                     "rate": round(first / len(mine), 4) if mine else None}
    out["files"] = files
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("range")
    args = parser.parse_args()
    print(json.dumps(summary(files_written(args.root, args.range)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
