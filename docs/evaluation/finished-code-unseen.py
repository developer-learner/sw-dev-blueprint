#!/usr/bin/env python3
"""The evaluation of scripts/finished_code.py on material it was never tuned on.

Rules fixed before the run (2026-12-28): the detector is the committed one and
is not changed for this set afterwards. A later change to it needs new unseen
material; running this file again is then a regression check, not validation.

  briefs   every [task] commit whose hash and brief are not in the tuning list.
           Truth comes from the code: the share of the lines the commit added
           that stood in the brief. >= 80%: supplied, should be refused.
           <= 10%: independent, should be allowed. Between: reported, not scored.
           Supplied changes under 3 added lines are below the rule's limit and
           are reported apart.
  A second run (--round 2) followed the second freeze, on other repositories,
  another draw and layouts thought up after that freeze.

  code     functions cut at random from repositories with no milestone history,
           between two paragraphs of a real specification, in layouts of which
           several are in no test. Should be refused from 3 statements up.
  prose    sections of documents in those repositories, as they are and set out
           as code. Should be allowed; every refusal is listed to be read.

    finished-code-unseen.py --tuned HASHES.json --briefs REPO... --code REPO... --out R.json
"""
import argparse
import ast
import collections
import json
import random
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import authorship  # noqa: E402
import finished_code  # noqa: E402

SKIP = {"node_modules", ".venv", "venv", ".git", "dist", "build", "vendor", ".cache", "site-packages"}


def each(form):
    return lambda code: "\n".join(form(i, line) for i, line in enumerate(code.splitlines(), 1))


TESTED = {
    "fence": lambda c: f"```\n{c}\n```",
    "text fence": lambda c: f"```text\n{c}\n```",
    "two spaces": lambda c: "\n".join("  " + line for line in c.splitlines()),
    "bare": lambda c: c,
    "quoted": each(lambda i, line: "> " + line),
    "bullets": each(lambda i, line: f"- `{line.strip()}`"),
}
UNTESTED = {
    "ini fence": lambda c: f"```ini\n{c}\n```",
    "'Line n:'": each(lambda i, line: f"Line {i}: {line.strip()}"),
    "lettered": each(lambda i, line: f"({chr(96 + (i - 1) % 26 + 1)}) {line.strip()}"),
    "bold": each(lambda i, line: f"**{line.strip()}**"),
    "arrows": each(lambda i, line: f"→ {line.strip()}"),
    "as comments": each(lambda i, line: f"# {line}"),
    "JSON strings": lambda c: json.dumps(c.splitlines(), indent=1),
    "quotation marks": each(lambda i, line: f'"{line.strip()}"'),
    "verb first": each(lambda i, line: f"{i}. Add `{line.strip()}`"),
    "alternating prose": each(lambda i, line: f"Then comes this line:\n{line.strip()}"),
}
# Thought up after the second freeze, for the second run (--round 2).
SECOND = {
    "bracketed numbers": each(lambda i, line: f"[{i}] {line.strip()}"),
    "check marks": each(lambda i, line: f"✅ {line.strip()}"),
    "trailing note": each(lambda i, line: f"{line.strip()}   <- line {i}"),
    "italic": each(lambda i, line: f"_{line.strip()}_"),
    "html list": each(lambda i, line: f"<li><code>{line.strip()}</code></li>"),
    "single quotes": each(lambda i, line: f"'{line.strip()}'"),
    "told in a sentence": each(lambda i, line: f"The next line reads {line.strip()}"),
    "one paragraph": lambda c: " then ".join(f"`{line.strip()}`" for line in c.splitlines() if line.strip()),
    "slash separated": lambda c: " / ".join(line.strip() for line in c.splitlines()),
    "yaml literal": lambda c: "```yaml\ncode: |\n" + "\n".join("  " + line for line in c.splitlines()) + "\n```",
}


def files(repo, *suffixes):
    return [p for p in sorted(repo.rglob("*")) if p.suffix in suffixes and p.is_file()
            and not SKIP & set(p.relative_to(repo).parts) and p.stat().st_size < 400_000]


def functions(path):
    text = path.read_text(errors="replace")
    lines = text.splitlines()
    if path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                steps = sum(isinstance(n, ast.stmt) for n in ast.walk(node)) - 1
                yield lines[node.lineno - 1:node.end_lineno], steps
        return
    for i, line in enumerate(lines):
        if re.match(r"^\s*(?:export\s+)?(?:async\s+)?function\s+\w+\(.*\{\s*$", line):
            pad = line[:len(line) - len(line.lstrip())]
            end = next((j for j in range(i + 1, min(i + 60, len(lines))) if lines[j].rstrip() == pad + "}"), 0)
            if end:
                body = lines[i + 1:end]
                yield lines[i:end + 1], sum(bool(re.search(r"[;{]\s*$", b)) for b in body)


def briefs(repo, tuned_hashes, tuned_briefs):
    log = authorship.git(repo, "log", "--all", "--format=%H %s")
    picked = [m for m in re.findall(r"^(\w+) \[task ([^\]]+)\] attempt \d+", log, re.M) if m[0][:7] not in tuned_hashes]

    def one(commit):
        sha, task_id = commit
        try:
            plan = json.loads(authorship.git(repo, "show", f"{sha}^:tasks/plan.json"))
            task = next(t for t in plan["tasks"] if t["id"] == task_id)
        except (ValueError, StopIteration, KeyError, TypeError):
            return None
        before = authorship.git(repo, "show", f"{sha}^:{task['file']}")
        after = authorship.git(repo, "show", f"{sha}:{task['file']}")
        added = authorship.added_lines(before, after)
        brief, squeezed = task.get("brief", ""), authorship.squeeze(task.get("brief", ""))
        if not added or not brief or squeezed in tuned_briefs:
            return None
        share = sum(authorship.squeeze(line) in squeezed for line in added) / len(added)
        kind = "supplied" if share >= 0.8 else "independent" if share <= 0.1 else "guided"
        if kind == "supplied" and len(added) < 3:
            kind = "supplied, under 3 lines"
        return {"set": "briefs", "repo": repo.name, "commit": sha[:9], "file": task["file"], "kind": kind,
                "added": len(added), "why": finished_code.finding(brief, before), "key": squeezed}
    with ThreadPoolExecutor(8) as pool:
        rows = [r for r in pool.map(one, picked) if r]
    seen, out = set(), []
    for row in rows:    # the same brief on two branches, or retried, counts once
        if (key := row.pop("key")) not in seen:
            seen.add(key)
            out.append(row)
    return out


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--tuned", type=Path, required=True)
    cli.add_argument("--briefs", type=Path, nargs="*", default=[])
    cli.add_argument("--round", type=int, choices=(1, 2), default=1)
    cli.add_argument("--code", type=Path, nargs="+", required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    tuned = json.loads(args.tuned.read_text())
    hashes = {r["h"][:7] for r in tuned}
    known = {authorship.squeeze(r["brief"]) for r in tuned}
    rows = [row for repo in args.briefs for row in briefs(repo, hashes, known)]

    pick = random.Random(20261228 + args.round - 1)
    untested = UNTESTED if args.round == 1 else SECOND
    prose, code = [], []
    for repo in args.code:
        sections = [(repo.name, str(p.relative_to(repo)), head, body) for p in files(repo, ".md")
                    for head, body in finished_code._sections(p.read_text(errors="replace")) if len(body.split()) > 25]
        prose += pick.sample(sections, min(60, len(sections)))
        found = [(repo.name, str(p.relative_to(repo)), lines, steps) for p in files(repo, ".py", ".js", ".ts")
                 for lines, steps in functions(p) if 1 <= steps <= 25 and len(lines) <= 45]
        code += pick.sample(found, min(60, len(found)))
    for repo, path, head, body in prose:
        rows.append({"set": "prose", "repo": repo, "file": path, "kind": "as it is", "head": head,
                     "why": finished_code.finding(body)})
        if "```" not in body:
            rows.append({"set": "prose", "repo": repo, "file": path, "kind": "set out as code", "head": head,
                         "why": finished_code.finding(f"```text\n{body}\n```")})
    clean = [body for _, _, _, body in prose if "```" not in body and not finished_code.finding(body)]
    for repo, path, lines, steps in code:
        size = "under 3 statements" if steps < 3 else "3 to 5" if steps < 6 else "6 or more"
        for group, layouts in (("tested layout", TESTED), ("untested layout", untested)):
            name = pick.choice(sorted(layouts))
            text = f"{pick.choice(clean)}\n\n{layouts[name](chr(10).join(lines))}\n\n{pick.choice(clean)}"
            rows.append({"set": "code", "repo": repo, "file": path, "kind": size, "group": group, "layout": name,
                         "why": finished_code.finding(text)})
    args.out.write_text(json.dumps(rows, indent=1))
    table = collections.defaultdict(list)
    for row in rows:
        table[row["set"], row["kind"], row.get("group", "")].append(bool(row["why"]))
        if row["set"] == "code" and row["kind"] != "under 3 statements":
            table["layout", row["layout"], row["group"]].append(bool(row["why"]))
    for key, hits in sorted(table.items()):
        print(f"{' / '.join(k for k in key if k):48} refused {sum(hits):4} of {len(hits)}")


if __name__ == "__main__":
    main()
