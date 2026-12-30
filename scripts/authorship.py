#!/usr/bin/env python3
"""Where the code of a milestone came from (D-289, corrected by D-320).

A brief may describe a behavior, or carry the finished code ("Find exactly /
Replace by"). Accepting a copied change says the pipeline works. It says
nothing about whether the coder could have written it. For every file the coder
changed, this compares the lines it added with what it was told (the committed
prompt, without context it was only shown):

  independent  at most 10% of the new lines stood in the instructions
  guided       between the two
  supplied     at least 80% did
  prototype    at least 80% stood in the instructions or in the design the CEO
               approved (D-235), and the instructions alone do not reach 80%
  direct       changed by a commit no pipeline role made; no coder claim at all
  unmeasured   a prompt is missing, or no added line is worth comparing; `why`
               says which

Only independent and guided are evidence about the coder, and never across
models: `models` names who answered. Not counted as told: the file itself, the
files it depends on, and the coder's own earlier attempt, which a retry quotes.
Lines under 8 characters, such as a lone bracket, are not compared.

This compares text. It is a measurement, not proof of who had an idea: reworded
or renamed code reads as independent, and a common line can match by chance.

Reads git only, so it works on any finished milestone. A model call seen on two
branches or in two ranges counts once:

    authorship.py [--root APP] <first commit>..<milestone> [<range>...]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path

CLASSES = ("independent", "guided", "supplied", "prototype", "direct", "unmeasured")
INDEPENDENT_AT_MOST, SUPPLIED_AT_LEAST, SHORTEST_LINE = 0.1, 0.8, 8
EVIDENCE = ".swbp-evidence/"
RE_TASK = re.compile(r"^\[task ([^\]]+)\] attempt (\d+)")
RE_INTERFACE = re.compile(r"\n### interface \(.*?\n```\n.*?\n```(?=\n|$)", re.S)
RE_PROTOTYPE = re.compile(r"\n### prototype \((prototype/[^)\n]+)\)[^\n]*\n```\n(.*?)\n```(?=\n|$)", re.S)
# What orchestrate.sh's task_attempt_brief adds to a retry, after the brief.
RIDER, RETRY = "Write EXACTLY one file: ", "The previous attempt failed with:"
OWN_DIFF = "That attempt changed the file like this (unified diff)"
DIFF_END = " Fix the cause, do not just retry the same content."


# One finish step (an audit, a report, a metrics row) reads the same history many times. Within one
# process, a read of git objects named only by full commit or object ids is reused: those objects never
# change, so neither does the answer. Nothing that names a branch, HEAD, the index, the working tree or
# the clock is reused, and neither is a failed read. SWBP_GIT_CACHE=0 turns it off.
_IMMUTABLE_READS = {"log", "rev-list", "show", "cat-file", "ls-tree", "diff-tree", "rev-parse", "merge-base"}
_OBJECT_ID = re.compile(r"\^?[0-9a-f]{40}(?:[\^~][0-9]*|\^\{[a-z]+\})*(?:(?:\.\.\.?)\^?[0-9a-f]{40}(?:[\^~][0-9]*)*)?(?::.*)?")
_MOVING = ("--all", "--branches", "--tags", "--remotes", "--glob", "--stdin", "--batch", "--since", "--until",
           "--after", "--before", "--max-age", "--min-age", "--date=relative", "%cr", "%ar")
_READS: dict[tuple, subprocess.CompletedProcess] = {}


def _immutable(args: tuple[str, ...]) -> bool:
    if not args or args[0] not in _IMMUTABLE_READS:
        return False
    named = False
    for i, arg in enumerate(args[1:], 1):
        if arg == "--":
            return named    # paths inside fixed objects
        if any(arg.startswith(m) or m in arg for m in _MOVING):
            return False
        if arg.startswith("-"):
            continue
        if _OBJECT_ID.fullmatch(arg):
            named = True
        elif not (args[0] == "cat-file" and i == 1 and arg in ("blob", "tree", "commit", "tag")):
            return False    # a ref name or anything else that can move
    return named


def run_git(root: Path, *args: str, **kw) -> subprocess.CompletedProcess:
    """subprocess.run(["git", *args], cwd=root, capture_output=True, **kw), reusing immutable reads."""
    if os.environ.get("SWBP_GIT_CACHE", "1") == "0" or "input" in kw or not _immutable(args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, **kw)
    key = (str(Path(root).resolve()), args, tuple(sorted(kw.items())))
    if key not in _READS:
        done = subprocess.run(["git", *args], cwd=root, capture_output=True, **kw)
        if done.returncode:
            return done
        _READS[key] = done
    return _READS[key]


def git(root: Path, *args: str) -> str:
    return run_git(root, *args, text=True, errors="replace").stdout


def squeeze(text: str) -> str:
    return "".join(text.split())


def told(prompt: str, path: str, before: str, frozen) -> tuple[str, str, str]:
    """(instructions, failure report, approved design) of one prompt, squeezed.

    `frozen(ref)` is the frozen prototype file. A block headed as a prototype
    that is not that file's text stays an instruction."""
    prompt = prompt.replace(f"### existing ({path})\n```\n{before}\n```\n", "")
    prompt = RE_INTERFACE.sub("", prompt)
    designs = []

    def design(block: re.Match) -> str:
        shown = block[2].split("\n... (truncated at the prompt budget;")[0]
        if not shown.strip() or shown.strip() not in frozen(block[1]):
            return block[0]
        designs.append(shown)
        return "\n"

    prompt = RE_PROTOTYPE.sub(design, prompt)
    report = ""
    start = prompt.find(RETRY, max(prompt.rfind(RIDER), 0))
    if start >= 0:
        prompt, report = prompt[:start], prompt[start:]
        quoted, end = report.find(OWN_DIFF), report.rfind(DIFF_END)
        if 0 <= quoted < end:
            report = report[:quoted] + report[end:]
    return squeeze(prompt), squeeze(report), squeeze("\n".join(designs))


def added_lines(before: str, after: str) -> list[str]:
    had = Counter(squeeze(line) for line in before.splitlines())
    lines = []
    for line in map(squeeze, after.splitlines()):
        if had[line]:
            had[line] -= 1
        elif len(line) >= SHORTEST_LINE:
            lines.append(line)
    return lines


def classify(added: int, given: int, designed: int = 0) -> str:
    if not added:
        return "unmeasured"
    share, shown = given / added, (given + designed) / added
    return ("supplied" if share >= SUPPLIED_AT_LEAST else
            "prototype" if shown >= SUPPLIED_AT_LEAST else
            "independent" if shown <= INDEPENDENT_AT_MOST else "guided")


def _meta(root: Path, sha: str, names: list[str]) -> dict[str, str]:
    name = next((n for n in names if n.startswith(EVIDENCE) and n.endswith("/meta.txt")), "")
    text = git(root, "show", f"{sha}:{name}") if name else ""
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def files_written(root: Path, *revs: str, seen: set[str] | None = None) -> list[dict[str, object]]:
    """One entry per file the coder changed in the range, oldest first. `revs`
    is what `git log` takes. A model call in `seen` is skipped, and each one
    read here is added to it: its id with its prompt and reply, the same on a
    copied commit."""
    seen = set() if seen is None else seen
    found: dict[str, dict] = {}
    log = git(root, "log", "--reverse", "--no-merges", "--topo-order", "-E", r"--grep=^\[task ",
              "--format=%H%x1f%(trailers:key=Swbp-Call-Id,key=Swbp-Prompt-SHA256,key=Swbp-Reply-SHA256,"
              "valueonly,separator=%x2c)%x1f%(trailers:key=Swbp-Model,valueonly,separator=%x2c)%x1f%s", *revs)
    for row in log.splitlines():
        sha, call, model, subject = row.split("\x1f", 3)
        task = RE_TASK.match(subject)
        names = git(root, "show", "--name-only", "--format=", sha).splitlines()
        code = [name for name in names if not name.startswith(EVIDENCE)]
        if not task or not code or {call, sha} & seen:
            continue
        seen.update({call, sha} - {""})
        model = _meta(root, sha, names).get("model") or model or "not recorded"
        prompt = next((git(root, "show", f"{sha}:{n}") for n in names
                       if n.startswith(EVIDENCE) and n.endswith("/prompt.txt")), "")
        for path in code:
            before = git(root, "show", f"{sha}^:{path}")
            entry = found.setdefault(path, {
                "attempts": 0, "retry": False, "before": before, "heard": [],
                "own": set(), "models": [], "why": ""})
            entry.update(task=task[1], sha=sha, attempts=entry["attempts"] + 1)
            if model not in entry["models"]:
                entry["models"].append(model)
            entry["retry"] |= int(task[2]) > 1 or RETRY in prompt
            if not prompt or len(code) > 1:
                entry["why"] = "a prompt was not kept" if not prompt else "one commit changed several files"
                continue
            heard = told(prompt, path, before,
                         lambda ref, at=sha: git(root, "show", f"{at}:scripts/.approved/{ref}"))
            # A line is handed over only if the coder heard it before writing
            # it: a report, or a revised brief, may quote its own work back.
            entry["heard"].append((*heard, frozenset(entry["own"])))
            entry["own"].update(added_lines("", git(root, "show", f"{sha}:{path}")))
    result = []
    for path, entry in found.items():
        added = added_lines(entry["before"], git(root, "show", f"{entry['sha']}:{path}"))
        given = [any(line not in own and (line in brief or line in report)
                     for brief, report, _, own in entry["heard"]) for line in added]
        designed = sum(not had and any(line in design for _, _, design, _ in entry["heard"])
                       for had, line in zip(given, added))
        why = entry["why"] or ("" if added else "no added line worth comparing")
        result.append({
            "file": path, "task": entry["task"], "models": entry["models"],
            "class": "unmeasured" if why else classify(len(added), sum(given), designed),
            **({"why": why} if why else {}),
            "new_lines": len(added), "given_lines": None if entry["why"] else sum(given),
            "prototype_lines": None if entry["why"] else designed,
            "attempts_committed": entry["attempts"],
            "first_attempt": entry["attempts"] == 1 and not entry["retry"]})
    return result


def direct_files(root: Path, commits: list[dict[str, str]], lanes: list[str]) -> list[dict[str, object]]:
    """One entry per file that `commits`, made by no pipeline role, changed."""
    found: dict[str, dict[str, object]] = {}
    for commit in commits:
        for path in git(root, "show", "--name-only", "--format=", commit["sha"], "--", *lanes).splitlines():
            entry = found.setdefault(path, {"file": path, "task": "", "models": [], "class": "direct",
                                            "new_lines": 0, "given_lines": None, "prototype_lines": None,
                                            "commits": [], "first_attempt": False})
            entry["commits"].append(commit["sha"])  # type: ignore[attr-defined]
            entry["new_lines"] += len(added_lines(  # type: ignore[operator]
                git(root, "show", f"{commit['sha']}^:{path}"), git(root, "show", f"{commit['sha']}:{path}")))
    return list(found.values())


def _rates(files: list[dict[str, object]], accepted: set[str] | None) -> dict[str, dict[str, object]]:
    out = {}
    for kind in CLASSES:
        mine = [f for f in files if f["class"] == kind]
        first = sum(bool(f["first_attempt"]) and (accepted is None or f["task"] in accepted) for f in mine)
        out[kind] = {"files": len(mine), "first_attempt_accepted": first,
                     "rate": round(first / len(mine), 4) if mine and kind != "direct" else None}
    return out


def summary(files: list[dict[str, object]], accepted: set[str] | None = None) -> dict[str, object]:
    """Files and first-attempt acceptance per class, in all and per model.
    `accepted` limits success to those task ids; None means the milestone, so
    every file, was accepted. A file two models worked on has its own row."""
    out: dict[str, object] = dict(_rates(files, accepted))
    by_model: dict[str, list] = {}
    for f in files:
        if f["class"] != "direct":
            by_model.setdefault(" + ".join(f["models"]), []).append(f)  # type: ignore[arg-type]
    out["by_model"] = {name: _rates(mine, accepted) for name, mine in sorted(by_model.items())}
    out["files"] = files
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("range", nargs="+", help="each range is one milestone")
    args = parser.parse_args()
    seen: set[str] = set()
    files = [f for revs in args.range for f in files_written(args.root, *revs.split(), seen=seen)]
    print(json.dumps(summary(files), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
