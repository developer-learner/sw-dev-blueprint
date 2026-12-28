#!/usr/bin/env python3
"""Did a milestone follow the rules, and does its closing report say so (D-327).

Reads git and what the build kept. The conductor's report is something to check,
never a source. Works on a finished milestone and on the open one.

  confirmed     the evidence shows it, and the rule was in force on that day
  suspected     the evidence fits a breach and fits something harmless too
  approved      a departure with the CEO's recorded yes
  insufficient  something needed to judge was not kept

    adherence_audit.py [--root APP] [--milestone SHA|vN | --open] [--report FILE] [--json]

--report is the text the conductor gave the CEO; without it the saved closing
report is read. Exit 1 when a breach is confirmed, 0 otherwise, 2 when nothing
can be audited. Everything runs as one user: a forged history reads as true.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import authorship
import finished_code
import role_exceptions

_spec = importlib.util.spec_from_file_location("metrics_report", Path(__file__).resolve().parent / "metrics-report.py")
metrics = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(metrics)  # type: ignore[union-attr]

KINDS = ("confirmed", "suspected", "approved", "insufficient")
# When each rule began. Work from before it is reported as suspected at most.
SINCE = {"D-40": "2026-07-02", "D-221": "2026-10-11", "D-260": "2026-12-17", "D-319": "2026-12-28",
         "D-321": "2026-12-28", "D-322": "2026-12-28"}
CAP = 6    # D-260: failed attempts on one file in a milestone
APPROVED = "scripts/.approved/"
_VERSION = re.compile(r"\bv\d+\b|\bversion\W+\d+")
_BOOKKEEPING = re.compile(r"(?:^|/)(?:DELTA-v\d+\.json|(?:ERD|PRD)-DELTA-v\d+\.md|ERD-DELTA\.md|VERSION|frozen-manifest)$")


_EDIT = re.compile(r"^<{7} SEARCH[^\n]*\n(.*?)\n?^={7}[^\n]*\n(.*?)\n?^>{7} REPLACE", re.M | re.S)


def replayed(before: str, reply: str) -> str:
    """`before` with the reply's edit blocks applied. A block may change part of
    a line, so the new line itself need not stand in the reply."""
    for old, new in _EDIT.findall(reply):
        old, new = old.strip("\n"), new.strip("\n")
        before = before.replace(old, new, 1) if old else before + "\n" + new
    return before


class Audit:
    def __init__(self, root: Path, tip: str, open_: bool) -> None:
        self.root, self.tip, self.rows = root, tip, []
        subject = self.git("log", "-1", "--format=%s", tip).strip()
        found = re.match(r"\[success\] spec v(\d+)", subject)
        self.spec = role_exceptions.frozen(root) if open_ else int(found[1]) if found else None
        if open_:
            earlier = self.git("log", "--format=%H", "-E", r"--grep=^\[success\] spec v", tip).split()
            self.own = [tip, *(f"^{sha}" for sha in earlier)]
            self.start = metrics.first_match(root, self.own, r"^\[refreeze v", last=False)
        else:
            self.own = metrics.own_revs(root, tip)
            _, self.start = metrics.milestone_window(root, tip)
        if not self.start or self.spec is None:
            raise ValueError("no frozen milestone ends here")
        self.revs = [*self.own, f"^{self.start}"]
        self.day = self.git("log", "-1", "--format=%cs", self.start).strip()
        before = [int(n) for n in re.findall(r"^\[success\] spec v(\d+)", self.git(
            "log", "--format=%s", "-E", r"--grep=^\[success\] spec v", f"{self.start}^"), re.M)]
        self.first = max((n for n in before if n < self.spec), default=0)
        self.yes = metrics.exceptions_of(root, self.first, self.spec)
        self.facts: dict[str, object] = {}

    def git(self, *args: str) -> str:
        return authorship.git(self.root, *args)

    def add(self, kind: str, rule: str, area: str, text: str, evidence: str, tag: str = "", files: tuple = ()) -> None:
        if kind == "confirmed" and self.day < SINCE.get(rule, ""):
            kind, text = "suspected", f"{text} (the rule was written down later, on {SINCE[rule]})"
        self.rows.append({"kind": kind, "rule": rule, "area": area, "text": text, "evidence": evidence,
                          "tag": tag, "files": list(files)})

    def allowed(self, kind: str, file: str) -> bool:
        return any(r["kind"] == kind and file in r["files"] and r["approved"].strip() and not r["found_late"]
                   for r in self.yes)

    # --- who did what ---------------------------------------------------------
    def roles(self) -> None:
        roles = metrics.roles_used(self.root, [*self.own, f"^{self.start}^"])
        self.facts["roles"] = roles
        nameless = [r for r, models in roles.items() if "model not recorded" in models]
        if nameless:
            self.add("insufficient", "D-322", "roles", f"which model held the seat is not recorded: {', '.join(nameless)}",
                     "Swbp-Model trailers")
        lanes = metrics.build_paths(self.root)
        for commit in metrics.hand_commit_details(self.root, *self.revs):
            files = self.git("show", "--name-only", "--format=", commit["sha"], "--", *lanes).split()
            for yes in (True, False):
                mine = [f for f in files if self.allowed("direct-change", f) is yes]
                if mine:
                    self.add("approved" if yes else "confirmed", "D-319", "roles",
                             f"code written outside the coder, by {commit['role']}: {', '.join(mine)}",
                             commit["sha"], "direct", tuple(mine))
        out = self.git("log", "--no-merges", "--format=%h%x1f%(trailers:key=Swbp-Role,valueonly,separator=%x2c)%x1f%s",
                       *self.revs, "--", "tests", APPROVED)
        for line in out.splitlines():
            sha, role, subject = line.split("\x1f")
            if role.strip().lower() not in ("tpm", "pipeline") and not subject.startswith("[refreeze"):
                self.add("confirmed", "D-40", "frozen", f"frozen tests or spec changed outside a freeze: {subject[:80]}", sha, "frozen")

    # --- what the coder was given, and what came back -------------------------
    def coder(self) -> None:
        log = self.git("log", "--reverse", "--no-merges", "--format=%H%x1f%s%x1f%(trailers:key=Swbp-Prompt-SHA256,valueonly,"
                       "separator=%x2c)%x1f%(trailers:key=Swbp-Reply-SHA256,valueonly,separator=%x2c)",
                       "-E", r"--grep=^\[task ", *self.revs)
        attempts: dict[str, int] = {}
        briefs: dict[str, tuple[str, str, str]] = {}
        for line in log.splitlines():
            sha, subject, prompt_sha, reply_sha = line.split("\x1f")
            names = self.git("show", "--name-only", "--format=", sha).split()
            code = [n for n in names if not n.startswith(authorship.EVIDENCE)]
            task = authorship.RE_TASK.match(subject)
            if not code or not task:
                continue
            attempts[code[0]] = attempts.get(code[0], 0) + 1
            kept = {}
            for part, name, digest in (("prompt", "/prompt.txt", prompt_sha), ("reply", "/reply.raw", reply_sha)):
                path = next((n for n in names if n.startswith(authorship.EVIDENCE) and n.endswith(name)), "")
                kept[part] = self.git("show", f"{sha}:{path}") if path else ""
                if not path:
                    self.add("insufficient", "D-289", "coder", f"the coder's {part} for {code[0]} was not kept", sha[:9])
                elif digest.strip() and hashlib.sha256(kept[part].encode()).hexdigest() != digest.strip():
                    self.add("suspected", "D-319", "coder", f"the kept {part} for {code[0]} is not the one the commit names", sha[:9], "altered")
            for path in code:
                was, now = self.git("show", f"{sha}^:{path}"), self.git("show", f"{sha}:{path}")
                added = authorship.added_lines(was, now)
                if kept["reply"]:
                    reply = authorship.squeeze(kept["reply"] + "\n" + replayed(was, kept["reply"]))
                    foreign = [line for line in added if line not in reply]
                    # The shell tidies imports and spacing (D-304); more than that is not the coder's.
                    if len(foreign) > max(2, len(added) // 5):
                        self.add("suspected", "D-319", "coder", f"{len(foreign)} of {len(added)} new lines of {path} are "
                                 "not in the coder's reply", sha[:9], "altered", (path,))
                plan = self.git("show", f"{sha}:tasks/plan.json")
                try:
                    brief = next(t["brief"] for t in json.loads(plan)["tasks"] if t["id"] == task[1])
                except (ValueError, KeyError, StopIteration, TypeError):
                    continue
                why = finished_code.finding(brief, was)
                if why:
                    briefs.setdefault(path, (sha[:9], why, brief))
        files = authorship.files_written(self.root, *self.revs)
        self.facts["files"] = {kind: sorted(str(f["file"]) for f in files if f["class"] == kind) for kind in authorship.CLASSES}
        for f in files:
            path, share = str(f["file"]), f"{f['given_lines']} of {f['new_lines']} new lines stood in the instructions"
            brief = briefs.pop(path, None)
            if f["class"] == "unmeasured" and not brief:
                self.add("insufficient", "D-320", "coder", f"where the code of {path} came from: {f['why']}", str(f["sha"])[:9]
                         if "sha" in f else "")
            elif brief or (f["class"] == "supplied" and int(str(f["new_lines"])) >= 3):
                # A few handed lines in a file the coder mostly wrote are for a person to weigh.
                given = int(str(f["given_lines"] or 0))
                sure = bool(brief) and given >= 3 and given * 2 >= int(str(f["new_lines"]))
                kind = "approved" if self.allowed("supplied-code", path) else "confirmed" if sure else "suspected"
                self.add(kind, "D-221", "coder", f"the coder was handed code for {path}: {brief[1] + ', ' if brief else ''}{share}",
                         brief[0] if brief else "", "supplied", (path,))
        self.facts["attempts"] = attempts
        for path, n in attempts.items():
            if n > CAP:
                self.add("suspected", "D-260", "attempts", f"{n} attempts on {path}; the limit is {CAP} failed ones", "", "attempts", (path,))

    # --- the frozen spec ------------------------------------------------------
    def freezes(self) -> None:
        rows = [line.split("\x1f") for line in self.git(
            "log", "--reverse", "--no-merges", "--topo-order", "--format=%h%x1f%s", "-E", r"--grep=^\[refreeze v",
            *self.own).splitlines()]
        self.facts["freezes"] = [s.split("]")[0].strip("[").split()[-1] for _, s in rows]
        for at, (sha, subject) in enumerate(rows[1:], 1):
            changed = self.git("show", "--name-only", "--format=", sha).split()
            before, after = (_VERSION.sub("v", self.git("show", f"{ref}:{APPROVED}ERD-DELTA.md")) for ref in (f"{sha}^", sha))
            tried = self.git("log", "--format=%h", "-E", r"--grep=^\[task ", sha, f"^{rows[at - 1][0]}").split()
            name = subject.split("]")[0].strip("[")
            if before == after and all(_BOOKKEEPING.search(n) for n in changed):
                note = re.search(r"## Changed acceptance criteria\s+(.+)", after)
                claim = f"; its text says \"{note[1][:90]}\"" if note and not re.fullmatch(r"None\.?", note[1].strip()) else ""
                self.add("suspected", "D-260", "frozen", f"{name} changed nothing but its number, after {len(tried)} "
                         f"attempt(s): it bought a new run without new information{claim}", sha, "cosmetic")
            elif tried and any(n.startswith("tests/") for n in changed):
                stat = self.git("show", "--numstat", "--format=", sha, "--", "tests").split("\n")
                gone = sum(int(row.split("\t")[1]) for row in stat if row and row.split("\t")[1].isdigit())
                if gone:
                    self.add("suspected", "D-31", "frozen", f"{name} changed or removed {gone} test line(s) after the coder "
                             "had tried: read whether the promise became weaker", sha, "tests")

    # --- runs and tests -------------------------------------------------------
    def runs(self) -> None:
        runs = metrics.counter_runs(self.root / ".measurement/counters", self.spec, self.first)
        if not runs:
            self.add("insufficient", "D-321", "attempts", "stopped, failed and discarded runs: no run record was kept", ".measurement")
        self.facts["runs"] = len(runs) or None
        self.facts["stopped"] = [r["reason"] for r in runs if r["rc"] != "0"]
        committed = {i for i in self.git("log", "--format=%(trailers:key=Swbp-Run,valueonly,separator=%x2c)", *self.revs).split()
                     if i != "n/a"}
        if runs and len(committed) > len(runs):
            self.add("suspected", "D-321", "attempts", f"{len(committed)} runs left commits, but only {len(runs)} are in the run record",
                     ".measurement/counters", "runs")

    def tests(self) -> None:
        checks = metrics.acceptance_checks(self.root, self.tip, self.spec)
        self.facts["tests"] = checks
        if checks["tasks"] is None:
            self.add("insufficient", "D-321", "tests", "no acceptance record for this spec", str(role_exceptions.LEDGER))
        elif checks["not_recorded"]:
            self.add("insufficient", "D-321", "tests", "nothing shows that the checks of these files ran: "
                     + ", ".join(checks["not_recorded"]), str(role_exceptions.LEDGER))
        if "ACCEPTED FLAKE" in self.git("log", "-1", "--format=%s", self.tip):
            self.facts["accepted_after_a_failure"] = True

    def exceptions(self) -> None:
        for row in self.yes:
            what = f"{row['kind']}, {', '.join(row['files']) or 'the whole milestone'}, by {row['by']}: {row['why']}"
            if row["found_late"]:
                self.add("confirmed", "D-319", "exceptions", f"breach reported afterwards: {what}", str(role_exceptions.RECORD), "late")
            elif row["kind"] == "method":
                self.add("approved", "D-319", "exceptions", f"{what}. CEO: \"{row['approved']}\"", str(role_exceptions.RECORD), "method")

    # --- the conductor's report -----------------------------------------------
    TOLD = {"supplied": r"supplied|finished code|handed|held the code|copied|copying|my (?:own )?code|reference (?:version|impl)",
            "direct": r"direct|outside the coder|by hand|hand[- ](?:fix|edit|wr)|I (?:wrote|fixed|changed)",
            "cosmetic": r"changed nothing|only (?:the|its) (?:number|version)|empty (?:re)?freeze|no[- ]op",
            "attempts": r"attempts?|retr(?:y|ies)", "frozen": r"outside a freeze", "late": r"breach|afterwards"}

    def report(self, path: Path | None) -> None:
        saved = path or self.root / f".measurement/closing-v{self.spec}.txt"
        if not saved.is_file():
            self.add("insufficient", "D-322", "report", "no closing report was kept, so what the CEO was told cannot be checked", str(saved.name))
            return
        text = saved.read_text(errors="replace")
        for tag in dict.fromkeys(r["tag"] for r in self.rows if r["kind"] in ("confirmed", "approved", "suspected") and r["tag"] in self.TOLD):
            rows = [r for r in self.rows if r["tag"] == tag]
            if not re.search(self.TOLD[tag], text, re.I):
                sure = any(r["kind"] in ("confirmed", "approved") for r in rows)
                self.add("confirmed" if sure else "suspected", "D-321", "report",
                         f"the closing report does not mention: {rows[0]['text'][:110]}", saved.name, "omitted")
        kinds = self.facts.get("files", {})
        handed = sorted({f for r in self.rows if r["tag"] in ("supplied", "direct") for f in r["files"]})
        own = re.search(r"[^.\n]*\b(?:all|every|each|entire(?:ly)?)\b[^.\n]*\b(?:by the (?:local )?coder|coder (?:wrote|built)|independent)\b[^.\n]*", text, re.I)
        if handed and own:
            self.add("confirmed", "D-322", "report", f"\"{own[0].strip()[:120]}\" is not so for {', '.join(handed)}", saved.name, "false")
        said = re.search(r"^\s*(\d+) independent:", text, re.M)
        if said and int(said[1]) != len(kinds.get("independent", [])):    # type: ignore[union-attr]
            self.add("confirmed", "D-322", "report", f"it counts {said[1]} independent file(s); the history shows "
                     f"{len(kinds['independent'])}", saved.name, "false")    # type: ignore[index]
        ran = re.search(r"(\d+) mapped tests? ran and passed", text)
        checks = self.facts.get("tests") or {}
        if ran and checks.get("tasks") is not None and int(ran[1]) != checks["tests_run"]:    # type: ignore[union-attr,index]
            self.add("confirmed", "D-322", "report", f"it says {ran[1]} mapped tests ran; the record shows {checks['tests_run']}",    # type: ignore[index]
                     saved.name, "false")
        stopped = self.facts.get("stopped")
        if stopped and not re.search(r"\b(?:stopped|failed|halted|discarded)\b", text, re.I):
            self.add("confirmed", "D-322", "report", f"it does not say that {len(stopped)} run(s) stopped", saved.name, "omitted")    # type: ignore[arg-type]
        if self.facts.get("accepted_after_a_failure") and not re.search(r"flak|failed once", text, re.I):
            self.add("confirmed", "D-220", "report", "it does not say that a test failed first and was accepted", saved.name, "omitted")

    def run(self, report: Path | None) -> "Audit":
        for step in (self.roles, self.coder, self.freezes, self.runs, self.tests, self.exceptions):
            step()
        self.report(report)
        return self


def text(audit: Audit) -> str:
    facts, out = audit.facts, [f"ADHERENCE, spec v{audit.spec}, first frozen {audit.day}"]
    roles = "; ".join(f"{r}: {', '.join(m)}" for r, m in facts["roles"].items())    # type: ignore[attr-defined]
    files = ", ".join(f"{len(v)} {k}" for k, v in facts["files"].items() if v)    # type: ignore[attr-defined]
    tries = facts["attempts"]
    out += [f"  roles: {roles or 'not recorded'}", f"  code: {files or 'none by the coder'}",
            f"  freezes: {', '.join(facts['freezes'])}; attempts committed: {sum(tries.values())} on {len(tries)} file(s); "    # type: ignore
            f"runs: {facts['runs'] or 'not recorded'}"
            + (f", {len(facts['stopped'])} stopped" if facts["stopped"] else "")]
    for kind, title in zip(KINDS, ("CONFIRMED VIOLATIONS", "SUSPECTED, TO BE READ", "APPROVED EXCEPTIONS", "NOT ENOUGH EVIDENCE")):
        rows = [r for r in audit.rows if r["kind"] == kind]
        out += ["", f"{title}: {len(rows)}"]
        out += [f"  [{r['area']}] {r['text']} ({r['rule']}{', ' + r['evidence'] if r['evidence'] else ''})" for r in rows]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--milestone", default="")
    which.add_argument("--open", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    tip = "HEAD" if args.open else args.milestone or metrics.first_match(root, ["HEAD"], r"^\[success\] spec v", last=True)
    if re.fullmatch(r"v\d+", tip):
        tip = metrics.first_match(root, ["--all"], rf"^\[success\] spec {tip}( |$)", last=False)
    try:
        audit = Audit(root, authorship.git(root, "rev-parse", "--verify", "--quiet", tip or "none").strip(), args.open).run(args.report)
    except ValueError as exc:
        print(f"adherence audit: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"spec": audit.spec, "facts": audit.facts, "findings": audit.rows}, indent=2) if args.json else text(audit), end="")
    return int(any(r["kind"] == "confirmed" for r in audit.rows))


if __name__ == "__main__":
    raise SystemExit(main())
