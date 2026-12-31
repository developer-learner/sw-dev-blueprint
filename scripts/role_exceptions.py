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
      Nothing clears an audit that did not finish.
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
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

try:    # reuses immutable git reads within one process; some test copies carry this file alone
    from authorship import run_git as _run_git
except ImportError:
    _run_git = None

RECORD = Path(".pipeline-exceptions.jsonl")
KINDS = ("supplied-code", "direct-change", "method")
CODE_ROLES = {"coder", "pipeline"}   # pipeline: the shell restoring a rejected attempt
VERDICTS = Path(".pipeline-adherence.json")   # written by adherence_audit.py --gate, committed with the app
REPORTS = Path(".pipeline-reports.json")   # what the CEO was told, by `swbp report`, committed with the app (D-333)
RULES = ("followed", "excepted", "not proven", "broken", "not audited")
STOPS = ("broken", "not audited")   # neither accepted nor released
VERSION, LEDGER = Path("scripts/.approved/VERSION"), Path(".pipeline-completions.json")
FIELDS = {"kind": str, "files": list, "why": str, "by": str, "approved": str, "found_late": bool,
          "spec": int, "after": int, "date": str}   # after: the last finished spec when it was written


def git(root: Path, *args: str) -> str:
    if _run_git is None:
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout
    done = _run_git(root, *args, text=True)
    done.check_returncode()
    return done.stdout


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


def contains(root: Path, later: str, earlier: str) -> bool:
    done = subprocess.run(["git", "merge-base", "--is-ancestor", earlier, later], cwd=root, capture_output=True, text=True)
    if done.returncode not in (0, 1):
        raise ValueError(f"the history cannot be read: {done.stderr.strip()[:200]}")
    return done.returncode == 0


def acceptances(root: Path, spec: int, rev: str) -> list[str]:
    """Every [success] commit of `spec` in the history of `rev`, wherever it was made."""
    rows = [line.split(" ", 1) for line in git(root, "log", "--topo-order", "--format=%H %s", rev).splitlines()]
    return [sha for sha, subject in rows if re.match(rf"\[success\] spec v{spec}\b", subject)]


def candidate_of(root: Path, success: str) -> str:
    """The tested revision a [success] commit was put on: what an approval or a report is bound to."""
    return git(root, "rev-parse", f"{success}^").strip()


def rivals(root: Path, spec: int, success: str, rev: str) -> list[str]:
    """Other work accepted under the same number: neither contains the other."""
    return [sha for sha in acceptances(root, spec, rev)
            if not contains(root, success, sha) and not contains(root, sha, success)]


def brought_in(root: Path, spec: int, rev: str) -> set[str] | None:
    """A squash can bring other work in under a number that was accepted here: then the completion row at `rev`
    is not the one of any acceptance in the history. The revisions that work was tested and reported as, or None."""
    row, known = accepted(root, spec, rev), acceptances(root, spec, rev)
    if row is None or not known or row in [accepted(root, spec, sha) for sha in known]:
        return None
    return own_names(root, spec, rev, [verdict(root, spec, sha) for sha in known])


def own_names(root: Path, spec: int, rev: str, others: list[dict | None]) -> set[str]:
    """What a squashed work is called in its own records: not in those that `others` left there."""
    said, report = verdict(root, spec, rev), report_for(root, spec, rev)
    names = {report["candidate"]} if report else set()
    if said and said not in others and isinstance(said.get("judged"), str):
        names.add(said["judged"])
    return names


def report_for(root: Path, spec: int, rev: str) -> dict | None:
    """The report about the very work that the completion row at `rev` describes."""
    row = mark(accepted(root, spec, rev))
    return next((report for report in reports_of(root, spec, rev) if report["accepted"] == row), None)


def settled(rows: list[dict], n: int) -> str:
    """The CEO's words on the breach told in row `n`: in it, or given for the same thing afterwards."""
    return rows[n]["approved"].strip() or yes_to([r for r in rows[n + 1:] if r["found_late"]], rows[n]["kind"], rows[n]["files"])


def for_this_work(root: Path, rows: list[dict], spec: int, success: str, rev: str) -> list[dict]:
    """The rows that speak of the work accepted in `success`. Only where a number stands for two
    works does this matter: then a yes counts for the one it was given for, and one that does not
    say which counts for neither (D-333)."""
    others, squash = rivals(root, spec, success, rev), brought_in(root, spec, rev)
    if not others and squash is None:
        return rows
    mine = {candidate_of(root, sha) for sha in acceptances(root, spec, rev)
            if contains(root, success, sha) and not any(contains(root, other, sha) for other in others)}
    theirs = {candidate_of(root, sha) for sha in others} | (squash or set())
    had, they_had = records(root, success), [row for sha in others for row in records(root, sha)]
    out = []
    for row in rows:
        if not row["found_late"]:    # given while it was built: it is on record where that build ended
            out += [row] if row in had and row not in they_had else []
        elif row.get("work") in mine:
            out.append(row)
        elif row.get("work") not in theirs:
            out.append({**row, "approved": ""})
    return out


def verdict(root: Path, spec: int | None, rev: str = "") -> dict | None:
    """What was recorded when `spec` was judged, or None. Never a guess."""
    try:
        row = json.loads(content(root, VERDICTS, rev) or "{}")["specs"].get(str(spec))
        return row if row is None or (row["rules"] in RULES and isinstance(row["tests"], str) and all(
            isinstance(row[k], list) for k in ("confirmed", "suspected", "insufficient", "approved"))) else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def accepted(root: Path, spec: int, rev: str) -> dict | None:
    """The completion row of `spec` at `rev`: what was accepted, file by file. A squash keeps it."""
    text = content(root, LEDGER, rev)
    return json.loads(text)["specs"].get(str(spec)) if text else None


def mark(row: dict | None) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def reports_of(root: Path, spec: int, rev: str) -> list[dict]:
    """Every report about `spec` committed up to `rev`, the one that counts first. A report that was
    taken out again still counts as it last stood: a correction replaces it, removal does not."""
    rows: list[dict] = []
    for at in [rev, *git(root, "log", "--full-history", "--format=%H", rev, "--", REPORTS.as_posix()).split()]:
        try:
            row = json.loads(content(root, REPORTS, at) or '{"specs": {}}')["specs"].get(str(spec))
            if row is None or row in rows:
                continue
            if not all(isinstance(row[k], str) for k in ("text", "sha256", "candidate", "accepted")) or not all(
                    isinstance(row[k], list) for k in ("false", "unclear")) or not isinstance(row["evidence"]["stopped"], list):
                raise ValueError("a field has the wrong form")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            if rows:
                continue    # an older one that was put right
            raise ValueError(f"unreadable row for v{spec} in {REPORTS}: {exc}") from exc
        rows.append(row)
    return rows


def report_of(root: Path, spec: int, rev: str) -> dict | None:
    return next(iter(reports_of(root, spec, rev)), None)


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


def blob_of(root: Path, rev: str, name: str) -> str:
    entry = git(root, "ls-tree", "--full-tree", rev, "--", name).split() if rev else []
    return entry[2] if entry else ""


def merged_spec(root: Path, sha: str) -> list[str]:
    """Files of the frozen spec that a merge put together itself (D-333). A freeze is one whole: all of
    tests/ and scripts/.approved/, on the checksum list or not. A merge may take one side's, never a
    mixture, even when each line, or each file, stood on some side. Git's own clean joining of two
    freezes is a mixture too: nobody froze the result. Named are the files that differ from the nearest side."""
    parents = git(root, "log", "-1", "--format=%P", sha).split()
    if len(parents) < 2:
        return []
    apart = [[n for n in git(root, "diff-tree", "-r", "--name-only", "-z", side, sha, "--",
                             "tests", VERSION.parent.as_posix(), ".swbp-release.json").split("\0") if n] for side in parents]
    return sorted(min(apart, key=len))


def merged_code(root: Path, sha: str, lanes: list[str]) -> list[str]:
    """Files under `lanes` to which the merge itself gave content that neither side had, or
    from which it took what every side kept (D-333). What came in with a side is judged where
    it was made; choosing between the sides, line by line, adds nothing."""
    parents = git(root, "log", "-1", "--format=%P", sha).split()
    # Only a file that differs from every parent can hold something of the merge's own.
    names = [n for n in git(root, "diff-tree", "-c", "-r", "--name-only", "-z", "--no-commit-id", sha, "--", *lanes).split("\0") if n]
    if len(parents) < 2 or not names:
        return []

    def blob(rev: str, name: str) -> str:
        return blob_of(root, rev, name)

    def lines(rev: str, name: str) -> Counter:
        found = blob(rev, name)
        data = subprocess.run(["git", "cat-file", "blob", found], cwd=root, check=True, capture_output=True).stdout if found else b""
        return Counter(line.rstrip() for line in data.decode("utf-8", "replace").splitlines() if line.strip())

    common = subprocess.run(["git", "merge-base", "--octopus", *parents], cwd=root, capture_output=True, text=True)
    if common.returncode not in (0, 1):    # 1: the sides share no history
        raise ValueError(f"the merge {sha[:9]} cannot be read: {common.stderr.strip()[:200]}")
    base = common.stdout.split()[0] if common.stdout.strip() else ""
    # What git makes of the two sides alone, renames included. An older git cannot say; then the lines decide.
    again = subprocess.run(["git", "merge-tree", "--write-tree", *parents], cwd=root, capture_output=True, text=True) \
        if len(parents) == 2 else None
    plain = again.stdout.split()[0] if again and again.returncode in (0, 1) and again.stdout.strip() else ""

    def own(name: str) -> bool:
        if plain and blob(plain, name) == blob(sha, name):
            return False
        now, before, sides = lines(sha, name), lines(base, name), [lines(parent, name) for parent in parents]
        for line in set(now).union(*sides):
            counts = [side[line] for side in sides]
            joined = sum(counts) - (len(counts) - 1) * before[line]
            if not min(joined, *counts) <= now[line] <= max(joined, *counts):
                return True
        return False
    return sorted(name for name in names if own(name))


def direct_changes(root: Path, lanes: list[str]) -> list[dict[str, object]]:
    """Commits on this line since the open milestone's first freeze that changed
    `lanes` and that neither the coder nor the shell made. The work a merge brings
    is judged where it was made; what the merge itself adds is judged here,
    whatever role it claims: the build never makes a merge."""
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
              "%(trailers:key=Swbp-Role,valueonly,separator=%x2c)%x1f"
              "%(trailers:key=Swbp-Operation,valueonly,separator=%x2c)", "HEAD", *before, "--", *lanes)
    changes = []
    for line in out.splitlines():
        sha, subject, role, op = line.split("\x1f")
        role_l = role.strip().lower()
        op_l = op.strip().lower()
        if op_l == "automated-versioning" or subject.startswith("[release-version]"):
            import release_version
            ok, reason = release_version.verify_commit(root, sha)
            if ok:
                continue
            changes.append({"sha": sha, "subject": subject,
                            "role": f"automated-versioning INVALID ({reason})",
                            "files": git(root, "show", "--name-only", "--format=", sha, "--", *lanes).split("\n")[:-1]})
            continue
        if role_l not in CODE_ROLES:
            changes.append({"sha": sha, "subject": subject, "role": role.strip() or "not recorded",
                            "files": git(root, "show", "--name-only", "--format=", sha, "--", *lanes).split("\n")[:-1]})
    for line in git(root, "log", "--first-parent", "--merges", "--format=%h%x1f%s", "HEAD", *before).splitlines():
        sha, subject = line.split("\x1f")
        files = merged_code(root, sha, lanes)
        if files:
            changes.append({"sha": sha, "subject": subject, "role": "in a merge", "files": files})
    return changes


def work_meant(root: Path, args: argparse.Namespace) -> str:
    """The accepted work a late row speaks of, or "" while nothing was accepted under that number."""
    spec = frozen(root) if args.spec is None else args.spec
    known = acceptances(root, spec, "HEAD")
    known = [sha for sha in known if not any(contains(root, other, sha) for other in known if other != sha)]
    if args.work:
        known = [sha for sha in known if sha.startswith(args.work)]
    if len(known) > 1 or (args.work and not known):
        raise ValueError(f"v{spec} was accepted on more than one branch, or not in {args.work or 'one place'}: say which with "
                         f"--work and its [success] commit: {', '.join(sha[:12] for sha in acceptances(root, spec, 'HEAD'))}")
    return candidate_of(root, known[0]) if known else ""


def record(root: Path, args: argparse.Namespace) -> None:
    if not args.found_late and not args.approved.strip():
        raise ValueError("--approved needs the CEO's own words. Ask first; a breach already made is --found-late")
    if args.work and not args.found_late:
        raise ValueError("--work is only for a breach found late")
    if args.spec is not None and not args.found_late:
        raise ValueError("--spec is only for a breach found late: an approval covers the open or the next milestone")
    for text in (args.why, args.by):
        if not text.strip():
            raise ValueError("--why and --by may not be empty")
    if args.kind != "method" and not args.files:
        raise ValueError(f"--files must name each file for {args.kind}")
    for file in args.files:
        if file.startswith("/") or ".." in Path(file).parts or any(c in file for c in "*?["):
            raise ValueError(f"name one file, not {file}")
    records(root)   # never append to a record that cannot be read
    work = work_meant(root, args) if args.found_late else ""
    row = {"date": datetime.date.today().isoformat(), "spec": frozen(root) if args.spec is None else args.spec,
           "after": finished(root), "kind": args.kind, "files": sorted(set(args.files)), "by": args.by, "why": args.why,
           "approved": args.approved, "found_late": args.found_late, **({"work": work} if work else {})}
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
    add.add_argument("--work", default="", help="with --found-late, where two branches accepted the number: the [success] commit meant")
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
