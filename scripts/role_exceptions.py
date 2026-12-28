#!/usr/bin/env python3
"""Who may do another role's work, and the record that the CEO said so (D-319).

In a milestone the coder writes the code. Anyone else who writes it, or hands
the coder finished code, needs the CEO's yes first. This keeps that yes in
`.pipeline-exceptions.jsonl`, committed with the app, and lets the freeze and the
build ask for it. The roles count, not which model holds them.

  record --kind K --files F... --why TEXT --by WHO --approved "CEO'S WORDS"
      K is supplied-code (a brief carries finished code), direct-change (code
      written outside the coder), or method (another agreed step changed).
      It covers the milestone that is open, or the next one.
  record ... --found-late [--approved ...] [--spec N]
      A breach discovered afterwards. It is reported and permits nothing in a build.
      With --approved it may be released, for exactly that kind and those files.
      Kind unaudited, only here: releasing a milestone that nobody could judge.
  direct [--lanes "src/"]
      Exit 1 and name each commit of the open milestone that changed the app's
      code, was not made by the coder, and has no approval. The first freeze counts.
  list [--spec N]
  verdict [--spec N]
      The two verdicts of a milestone, as recorded at its acceptance (D-329).

The record says what the CEO was reported to have said. It cannot prove it:
everything here runs as one user. It turns a silent substitution into a stopped
build or a false statement signed into history.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

RECORD = Path(".pipeline-exceptions.jsonl")
KINDS = ("supplied-code", "direct-change", "method", "unaudited")
CODE_ROLES = {"coder", "pipeline"}   # pipeline: the shell restoring a rejected attempt
VERDICTS = Path(".pipeline-adherence.json")   # written by adherence_audit.py --gate, committed with the app
RULES = ("followed", "excepted", "not proven", "broken", "not audited")
STOPS = ("broken", "not audited")   # neither accepted nor released
VERSION, LEDGER = Path("scripts/.approved/VERSION"), Path(".pipeline-completions.json")
FIELDS = {"kind": str, "files": list, "why": str, "by": str, "approved": str, "found_late": bool,
          "spec": int, "after": int, "date": str}   # after: the last finished spec when it was written


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def content(root: Path, path: Path, rev: str = "") -> str | None:
    """The file in the checkout, or in `rev`: what is judged for release is the
    revision released, not what happens to lie in the folder (D-333)."""
    if not rev:
        if (root / path).is_symlink():
            raise ValueError(f"{path} is a link")
        return (root / path).read_text() if (root / path).is_file() else None
    entry = git(root, "ls-tree", "--full-tree", rev, "--", path.as_posix()).split()
    if not entry:
        return None
    if entry[0] not in ("100644", "100755"):
        raise ValueError(f"{path} is a link")
    return git(root, "cat-file", "blob", entry[2])


def frozen(root: Path, rev: str = "") -> int:
    return int(content(root, VERSION, rev) or 0)


def finished(root: Path) -> int:
    """The newest spec version that was built and accepted."""
    text = content(root, LEDGER)
    return max(map(int, json.loads(text)["specs"]), default=0) if text else 0


def records(root: Path, rev: str = "") -> list[dict]:
    rows = [json.loads(line) for line in (content(root, RECORD, rev) or "").splitlines() if line.strip()]
    for row in rows:
        if not isinstance(row, dict) or any(type(row.get(k)) is not t for k, t in FIELDS.items()):
            raise ValueError(f"unreadable row in {RECORD}: {row}")
    return rows


def yes_to(rows: list[dict], kind: str, files: list[str]) -> str:
    """The CEO's words on exactly this, or "". Each file has to be named, under
    this kind: a yes to something else, or to nothing in particular, is no yes (D-333)."""
    named = {file: row["approved"].strip() for row in rows if row["kind"] == kind and row["approved"].strip()
             for file in row["files"]}
    return " / ".join(dict.fromkeys(named[file] for file in files)) if files and set(files) <= set(named) else ""


def verdict(root: Path, spec: int | None, rev: str = "") -> dict | None:
    """What was recorded when `spec` was judged, or None. Never a guess."""
    try:
        row = json.loads(content(root, VERDICTS, rev) or "{}")["specs"].get(str(spec))
        return row if row is None or (row["rules"] in RULES and isinstance(row["tests"], str) and all(
            isinstance(row[k], list) for k in ("confirmed", "suspected", "insufficient", "approved"))) else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def two_verdicts(row: dict | None) -> list[str]:
    """Tests and rules, apart: the one says nothing about the other."""
    if row is None:
        return ["Two verdicts", "  TESTS: see below", "  BLUEPRINT RULES: NOT AUDITED. No verdict was recorded; this is not compliance"]
    says = {"followed": "followed, as far as the record shows", "excepted": "followed, with exceptions you approved",
            "not proven": "NOT PROVEN. Nothing confirmed, but read what follows",
            "broken": "BROKEN. Not accepted, whatever the tests say",
            "not audited": "NOT AUDITED. The audit did not finish; this is not compliance"}
    out = ["Two verdicts", f"  TESTS: {row['tests']}", f"  BLUEPRINT RULES: {says[row['rules']]}"]
    for kind, title in (("confirmed", "CONFIRMED BREACH"), ("suspected", "SUSPECTED"), ("insufficient", "EVIDENCE MISSING"),
                        ("approved", "approved exception")):
        out += [f"    {title}: {text}" for text in row[kind]]
    return out


def approved_files(root: Path, kind: str) -> set[str]:
    """Files the CEO excepted for the milestone now open, or about to start."""
    since = finished(root)
    return {file for row in records(root)
            if row["kind"] == kind and row["approved"].strip() and not row["found_late"] and row["after"] == since
            for file in row["files"]}


def direct_changes(root: Path, lanes: list[str]) -> list[dict[str, object]]:
    """Commits on this line since the open milestone's first freeze that changed
    `lanes` and that neither the coder nor the shell made. A merge brings work
    from elsewhere and is judged there."""
    since = finished(root)
    start = ""
    for row in git(root, "log", "--first-parent", "--format=%H %s", "-E", r"--grep=^\[refreeze v[0-9]+").splitlines():
        found = re.match(r"(\w+) \[refreeze v(\d+)", row)
        if found and int(found[2]) > since:
            start = found[1]
    if not start:
        return []
    before = [f"^{sha}" for sha in git(root, "log", "-1", "--format=%P", start).split()]    # the freeze itself counts
    out = git(root, "log", "--first-parent", "--no-merges", "--format=%h%x1f%s%x1f"
              "%(trailers:key=Swbp-Role,valueonly,separator=%x2c)", "HEAD", *before, "--", *lanes)
    changes = []
    for line in out.splitlines():
        sha, subject, role = line.split("\x1f")
        if role.strip().lower() not in CODE_ROLES:
            changes.append({"sha": sha, "subject": subject, "role": role.strip() or "not recorded",
                            "files": git(root, "show", "--name-only", "--format=", sha, "--", *lanes).split("\n")[:-1]})
    return changes


def record(root: Path, args: argparse.Namespace) -> None:
    if not args.found_late and not args.approved.strip():
        raise ValueError("--approved needs the CEO's own words. Ask first; a breach already made is --found-late")
    if args.spec is not None and not args.found_late:
        raise ValueError("--spec is only for a breach found late: an approval covers the open or the next milestone")
    if args.kind == "unaudited" and not (args.found_late and args.approved.strip()):
        raise ValueError("unaudited is only for a release nobody could judge: it needs --found-late and --approved")
    for text in (args.why, args.by):
        if not text.strip():
            raise ValueError("--why and --by may not be empty")
    if args.kind not in ("method", "unaudited") and not args.files:
        raise ValueError(f"--files must name each file for {args.kind}")
    for file in args.files:
        if file.startswith("/") or ".." in Path(file).parts or any(c in file for c in "*?["):
            raise ValueError(f"name one file, not {file}")
    records(root)   # never append to a record that cannot be read
    row = {"date": datetime.date.today().isoformat(), "spec": frozen(root) if args.spec is None else args.spec,
           "after": finished(root), "kind": args.kind, "files": sorted(set(args.files)), "by": args.by, "why": args.why,
           "approved": args.approved, "found_late": args.found_late}
    with (root / RECORD).open("a") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"recorded: {'breach found late' if args.found_late else 'approved exception'}, {args.kind}, "
          f"{', '.join(row['files']) or 'the whole milestone'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("record")
    add.add_argument("--kind", choices=KINDS, required=True)
    add.add_argument("--files", nargs="*", default=[])
    add.add_argument("--why", required=True)
    add.add_argument("--by", required=True, help="the role that did or will do the work, and the model")
    add.add_argument("--approved", default="", help="the CEO's own words")
    add.add_argument("--found-late", action="store_true")
    add.add_argument("--spec", type=int)
    direct = commands.add_parser("direct")
    direct.add_argument("--lanes", default="src/")
    said = commands.add_parser("verdict")
    said.add_argument("--spec", type=int)
    show = commands.add_parser("list")
    show.add_argument("--spec", type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            record(args.root, args)
        elif args.command == "verdict":
            spec = frozen(args.root) if args.spec is None else args.spec
            print("\n".join([f"spec v{spec}", *two_verdicts(verdict(args.root, spec))]))
        elif args.command == "list":
            print(json.dumps([r for r in records(args.root) if args.spec in (None, r["spec"])], indent=2))
        else:
            allowed = approved_files(args.root, "direct-change")
            open_changes = [c for c in direct_changes(args.root, args.lanes.split()) if set(c["files"]) - allowed]
            for c in open_changes:
                print(f"{c['sha']} {c['subject']} (role: {c['role']}): {', '.join(sorted(set(c['files']) - allowed))}")
            return 1 if open_changes else 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"role-exceptions: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
