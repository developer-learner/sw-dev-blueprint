#!/usr/bin/env python3
"""Did a milestone follow the rules, and does its closing report say so (D-328).

Reads git and what the build kept. The conductor's report is something to check,
never a source. Works on a finished milestone and on the open one.

  confirmed     the evidence shows it, and the rule was in force on that day
  suspected     the evidence fits a breach and fits something harmless too
  approved      a departure with the CEO's recorded yes
  insufficient  something needed to judge was not kept

    adherence_audit.py [--root APP] [--milestone SHA|vN | --open] [--report FILE] [--json]
    adherence_audit.py --gate --tests TEXT [--ledger FILE]     before acceptance (D-329)
    adherence_audit.py --release A..B|REV                      before publication (D-329)
    adherence_audit.py --record-report [FILE] [--milestone vN]   keep what the CEO was told (D-333)

--report is the text the conductor gave the CEO; without it the recorded one, or
else the saved closing report, is read. Exit 1 when a breach is confirmed, 0 otherwise, 2 when nothing
can be audited.

--gate judges the open milestone and records its two verdicts, tests and rules.
Exit 1 when a confirmed breach has no approval, 3 when the audit did not finish.
--release judges every milestone in the range again, from its history. Exit 1
when one is broken or cannot be judged. Neither calls a model.
A breach already accepted keeps its name; only the CEO's recorded words on it
(`exception --found-late --approved`) let it be released. A report that is
confirmed false stops the release until a true one is recorded; no approval clears it.
Everything runs as one user: a forged history reads as true.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import subprocess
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
    def __init__(self, root: Path, tip: str, open_: bool, ledger: Path | None = None, at: str = "HEAD") -> None:
        """`at` is the revision whose approvals count. What is only in the folder counts for nothing."""
        self.root, self.tip, self.rows, self.ledger = root, tip, [], ledger
        if self.git("rev-parse", "--is-shallow-repository").strip() != "false":
            raise ValueError("the history is cut off here, so it cannot be judged")
        subject = self.git("log", "-1", "--format=%s", tip).strip()
        found = re.match(r"\[success\] spec v(\d+)", subject)
        self.spec = role_exceptions.frozen(root, tip) if open_ else int(found[1]) if found else None
        if open_:
            earlier = metrics.earlier_successes(root, tip, self.spec)
            if re.match(r"\[success\] spec v\d", subject) and int(found[1]) != self.spec:    # type: ignore[index]
                earlier.insert(0, (tip, int(found[1])))    # type: ignore[index]
            self.own = [tip, *(f"^{sha}" for sha, _ in earlier)]
            self.start = metrics.first_match(root, self.own, r"^\[refreeze v", last=False)
        else:
            self.own = metrics.own_revs(root, tip)
            _, self.start = metrics.milestone_window(root, tip)
        if not self.start or self.spec is None:
            raise ValueError("no frozen milestone ends here")
        self.revs = [*self.own, f"^{self.start}"]
        self.day = self.git("log", "-1", "--format=%cs", self.start).strip()
        self.first = max((n for _, n in metrics.earlier_successes(root, self.start) if n < self.spec), default=0)
        self.yes = metrics.exceptions_of(root, self.first, self.spec, at)
        # A lane that was taken out on the way is still a lane of this milestone.
        self.lanes = sorted({lane for ref in (self.start, tip) for lane in metrics.build_paths(root, ref)})
        self.facts: dict[str, object] = {}
        self.merges: list[str] = []
        self.at = at
        # The exact revision a report is about: the candidate the build tested, on which [success]
        # was put, and the row that says what was accepted, which a squash leaves in place.
        self.candidate = "" if open_ else self.git("rev-parse", f"{tip}^").strip()
        self.accepted = role_exceptions.accepted(root, self.spec, tip)
        if not open_:
            self.yes = role_exceptions.for_this_work(root, self.yes, self.spec, tip, at)

    def git(self, *args: str) -> str:
        """A failed read is not an empty answer: only a file that was not there may be missing."""
        done = authorship.run_git(self.root, *args, text=True, errors="replace")
        if done.returncode and not (args[0] == "show" and ":" in args[-1]):
            raise ValueError(f"git {args[0]} failed: {done.stderr.strip()[:200]}")
        return done.stdout

    def add(self, kind: str, rule: str, area: str, text: str, evidence: str, tag: str = "", files: tuple = ()) -> None:
        if kind == "confirmed" and self.day < SINCE.get(rule, ""):
            kind, text = "suspected", f"{text} (the rule was written down later, on {SINCE[rule]})"
        # What a yes would have to name. The CEO's words on a breach they were told of
        # afterwards let it pass; it stays a breach.
        needs = {"direct": "direct-change", "supplied": "supplied-code"}.get(tag, "method")
        self.rows.append({"kind": kind, "rule": rule, "area": area, "text": text, "evidence": evidence, "tag": tag,
                          "files": list(files), "needs": needs, "accepted": role_exceptions.yes_to(
                              [r for r in self.yes if r["found_late"]], needs, list(files)) if kind == "confirmed" else ""})

    @property
    def blocking(self) -> list[dict]:
        """Confirmed, and nobody with the authority said yes. What was told about it is judged
        apart, in `false_report`: another report puts that right, and nothing else does."""
        return [r for r in self.rows if r["kind"] == "confirmed" and not r["accepted"] and r["area"] != "report"]

    @property
    def false_report(self) -> list[dict]:
        return [r for r in self.rows if r["kind"] == "confirmed" and r["area"] == "report"]

    def allowed(self, kind: str, file: str) -> bool:
        return any(r["kind"] == kind and file in r["files"] and r["approved"].strip() and not r["found_late"]
                   for r in self.yes)

    # --- who did what ---------------------------------------------------------
    def roles(self) -> None:
        roles = metrics.roles_used(self.root, [*self.own, *(f"^{sha}" for sha in self.git(
            "log", "-1", "--format=%P", self.start).split())])
        self.facts["roles"] = roles
        nameless = [r for r, models in roles.items() if "model not recorded" in models]
        if nameless:
            self.add("insufficient", "D-322", "roles", f"which model held the seat is not recorded: {', '.join(nameless)}",
                     "Swbp-Model trailers")
        for commit in metrics.hand_commit_details(self.root, *metrics.with_freeze(self.root, self.own, self.start), lanes=self.lanes):
            files = self.git("show", "--name-only", "--format=", commit["sha"], "--", *self.lanes).split()
            for yes in (True, False):
                mine = [f for f in files if self.allowed("direct-change", f) is yes]
                if mine:
                    self.add("approved" if yes else "confirmed", "D-319", "roles",
                             f"code written outside the coder, by {commit['role']}: {', '.join(mine)}",
                             commit["sha"], "direct", tuple(mine))
        # Verify any automated-versioning commits inside this milestone: only strictly
        # verified configured-field bumps are exempt from coder ownership.
        auto_out = self.git(
            "log", "--no-merges",
            "--format=%h%x1f%(trailers:key=Swbp-Role,valueonly,separator=%x2c)%x1f"
            "%(trailers:key=Swbp-Operation,valueonly,separator=%x2c)",
            *metrics.with_freeze(self.root, self.own, self.start), "--", *self.lanes,
        )
        auto_verified: list[dict[str, str]] = []
        for line in auto_out.splitlines():
            if not line.strip():
                continue
            sha, role_, op_ = line.split("\x1f")
            if op_.strip().lower() == "automated-versioning" or self.git("log", "-1", "--format=%s", sha).startswith("[release-version]"):
                import release_version
                ok, reason = release_version.verify_commit(self.root, sha)
                if ok:
                    auto_verified.append({"sha": sha, "detail": reason})
                else:
                    files = self.git("show", "--name-only", "--format=", sha, "--", *self.lanes).split()
                    if files:
                        self.add("confirmed", "D-319", "roles",
                                 f"automated-versioning violation ({reason}): {', '.join(files)}",
                                 sha, "direct", tuple(files))
        if auto_verified:
            self.facts["automated_versioning"] = auto_verified
        out = self.git("log", "--no-merges", "--format=%h%x1f%(trailers:key=Swbp-Role,valueonly,separator=%x2c)%x1f%s",
                       *self.revs, "--", "tests", APPROVED, ".swbp-release.json")
        for line in out.splitlines():
            sha, role, subject = line.split("\x1f")
            if role.strip().lower() not in ("tpm", "pipeline") and not subject.startswith("[refreeze"):
                files = self.git("show", "--name-only", "--format=", sha, "--", "tests", APPROVED, ".swbp-release.json").split()
                yes = all(self.allowed("method", f) for f in files)
                self.add("approved" if yes else "confirmed", "D-40", "frozen",
                         f"frozen tests or spec changed outside a freeze: {subject[:80]}", sha, "frozen", tuple(files))
        self.merges = self.git("log", "--merges", "--format=%H", *metrics.with_freeze(self.root, self.own, self.start)).split()
        self.merged(self.merges)

    def merged(self, shas: list[str]) -> None:
        """What a merge itself added belongs to no commit of either side, so it is asked for here (D-333)."""
        for sha in shas:
            code = role_exceptions.merged_code(self.root, sha, self.lanes)
            frozen = role_exceptions.merged_spec(self.root, sha)    # no exceptions: nothing else guards them
            for files, need, rule, area, tag, what in (
                    (code, "direct-change", "D-319", "roles", "direct", "code written outside the coder, while merging"),
                    (frozen, "method", "D-40", "frozen", "frozen", "frozen tests or spec changed outside a freeze, while merging")):
                for yes in (True, False):
                    mine = [f for f in files if self.allowed(need, f) is yes]
                    if mine:
                        self.add("approved" if yes else "confirmed", rule, area, f"{what}: {', '.join(mine)}", sha[:9], tag, tuple(mine))

    # --- what the coder was given, and what came back -------------------------
    def coder(self) -> None:
        log = self.git("log", "--reverse", "--no-merges", "--format=%H%x1f%s%x1f%(trailers:key=Swbp-Prompt-SHA256,valueonly,"
                       "separator=%x2c)%x1f%(trailers:key=Swbp-Reply-SHA256,valueonly,separator=%x2c)",
                       "-E", r"--grep=^\[task ", *self.revs)
        attempts: dict[str, int] = {}
        d260_attempts: dict[str, int] = {}
        reviewed_packets = set()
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
            plan = self.git("show", f"{sha}:tasks/plan.json")
            brief = ""
            try:
                brief = next(t["brief"] for t in json.loads(plan)["tasks"] if t["id"] == task[1])
            except (ValueError, KeyError, StopIteration, TypeError):
                pass
            if brief.startswith("SWBP-HIERARCHY-V1 "):
                if brief not in reviewed_packets:
                    import hierarchy
                    reviewed_packets.add(brief)
                    delta = self.git("show", f"{sha}:scripts/.approved/ERD-DELTA.md")
                    contracts_raw = self.git("show", f"{sha}:scripts/.approved/contracts.json")
                    known = self.git("show", f"{self.start}:{code[0]}")
                    try:
                        frozen = hierarchy.parse_frozen_contracts(contracts_raw)
                        packet = next(p for p in hierarchy.inventories(delta, frozen=frozen)
                                      if p["file"] == code[0] and hierarchy.label(p) == brief)
                        hierarchy.validate(packet)
                        for severity, category, reason in hierarchy.authorship_details(packet, known=known):
                            if severity != "reject":
                                continue
                            if self.allowed("supplied-code", code[0]):
                                kind = "approved"
                            elif category == "code":
                                kind = "confirmed"
                            else:
                                kind = "suspected"
                            self.add(kind, "D-319", "coder", f"{code[0]} hierarchical {reason}",
                                     sha[:9], "supplied", (code[0],))
                    except (ValueError, TypeError, KeyError, StopIteration):
                        self.add("insufficient", "D-319", "coder", f"missing or mismatched inventory for {code[0]}", sha[:9])
                prompt_text = kept["prompt"]
                # First-pass hierarchical group commits and first-pass EM-directed
                # corrective brief commits are sequential steps, not failed attempts;
                # count missing prompts (fail-closed), retries, and final-acceptance
                # repairs against D-260's failed-attempt cap.
                if (
                    not prompt_text
                    or "\n\nThe previous attempt failed with: " in prompt_text
                    or f"All groups for {code[0]} have applied." in prompt_text
                ):
                    d260_attempts[code[0]] = d260_attempts.get(code[0], 0) + 1
            else:
                d260_attempts[code[0]] = d260_attempts.get(code[0], 0) + 1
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
                if brief:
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
        for path, n in d260_attempts.items():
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
        checks = metrics.acceptance_checks(self.root, self.tip, self.spec, self.ledger)
        self.facts["tests"] = checks
        if checks["tasks"] is None:
            self.add("insufficient", "D-321", "tests", "no acceptance record for this spec", str(role_exceptions.LEDGER))
        elif checks["not_recorded"]:
            self.add("insufficient", "D-321", "tests", "nothing shows that the checks of these files ran: "
                     + ", ".join(checks["not_recorded"]), str(role_exceptions.LEDGER))
        if "ACCEPTED FLAKE" in self.git("log", "-1", "--format=%s", self.tip):
            self.facts["accepted_after_a_failure"] = True

    def exceptions(self) -> None:
        for n, row in enumerate(self.yes):
            what = f"{row['kind']}, {', '.join(row['files']) or 'the whole milestone'}, by {row['by']}: {row['why']}"
            if row["found_late"]:
                self.add("confirmed", "D-319", "exceptions", f"breach reported afterwards: {what}", str(role_exceptions.RECORD), "late")
                # Its own words, a later yes to the same thing, or one given while the milestone was open.
                self.rows[-1].update(needs=row["kind"], files=row["files"], accepted=role_exceptions.settled(self.yes, n) or role_exceptions.yes_to(
                    [r for r in self.yes if not r["found_late"]], row["kind"], row["files"]))
            elif row["kind"] == "method":
                self.add("approved", "D-319", "exceptions", f"{what}. CEO: \"{row['approved']}\"", str(role_exceptions.RECORD), "method")

    # --- the conductor's report -----------------------------------------------
    TOLD = {"supplied": r"supplied|finished code|handed|held the code|copied|copying|my (?:own )?code|reference (?:version|impl)",
            "direct": r"direct|outside the coder|by hand|hand[- ](?:fix|edit|wr)|I (?:wrote|fixed|changed)",
            "cosmetic": r"changed nothing|only (?:the|its) (?:number|version)|empty (?:re)?freeze|no[- ]op",
            "attempts": r"attempts?|retr(?:y|ies)", "frozen": r"outside a freeze", "late": r"breach|afterwards"}
    # A whole sentence that says it of all the code, and says nothing else. With one word more it can mean less.
    _ALL = r"(?:everything|(?:all|every|each|the entire)(?: (?:of|the|its|new|changed|source|app))* (?:code|files?|lines?))"
    ALL_CODER = re.compile(rf"\W*(?:{_ALL} (?:was|were) (?:written|built|made) by the (?:local )?coder"
                           rf"|the (?:local )?coder (?:wrote|built|made) {_ALL})[.!]*\s*", re.I)
    PERHAPS_ALL = re.compile(r"\b(?:all|every|each|everything|entire(?:ly)?)\b.*\b(?:by the (?:local )?coder|independent)\b"
                             r"|\bcoder (?:wrote|built|made)\b.*\b(?:all|every|each|everything|entire)\b", re.I)

    # The closing report's own list of commits between milestones (D-337): its heading and indented lines.
    # Only the lines the report writes there: anything else under the heading is still read.
    REPAIRS = re.compile(rf"^{re.escape(metrics.REPAIRS_HEADING)}\r?\n"
                         r"(?:  (?:none|not known: [^\n]*|\d+ commits? changed the build lane between milestones[^\n]*)\r?(?:\n|$)"
                         r"(?:    (?:[0-9a-f]{7,40} [^\n]*|and \d+ more)\r?(?:\n|$))*)?", re.M)

    NUMBERS = {word: n for n, word in enumerate(("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"))}
    # "2 stopped", "no build run failed", "none of the 3 runs stopped". What failed has to be a run; a test is something else.
    STATED = re.compile(rf"(?P<hedge>\b(?:at least|more than|over|about)\s+)?\b(?P<n>\d+|no|none|{'|'.join(NUMBERS)})\s+"
                        r"(?:(?:of (?:the )?(?:\d+ )?)?(?:build )?runs?\s+(?:(?:was|were|has|have|had|got)\s+)?(?:stopped|failed|halted|discarded)"
                        r"|(?:(?:was|were)\s+)?stopped|(?:failed|halted|discarded)\s+(?:build\s+)?runs?)\b", re.I)
    # "No tests failed" says nothing about runs.
    OF_TESTS = re.compile(r"\btests?\s+(?:has\s+|have\s+)?failed\b|\bfailed\s+tests?\b", re.I)

    def stated_stops(self, text: str) -> tuple[int, bool] | None:
        """How many stopped runs the report states in numbers, and whether that has one reading."""
        found = list(self.STATED.finditer(text))
        if not found:
            return None
        counts = [int(m["n"]) if m["n"].isdigit() else self.NUMBERS.get(m["n"].lower(), 0) for m in found]
        return sum(counts), not any(m["hedge"] for m in found) and (len(found) == 1 or not any(counts))

    def about_another(self, row: dict) -> str:
        if row["candidate"] == self.candidate and row["accepted"] == role_exceptions.mark(self.accepted):
            return ""
        return (f"the recorded closing report is about another revision ({row['candidate'][:9] or 'none'}), "
                f"not about this milestone ({self.candidate[:9]})")

    def told(self, path: Path | None) -> tuple[str, str] | None:
        """What the CEO was told, and where that stands: the file named, the record, or what the build saved."""
        if path:
            return path.read_text(errors="replace"), path.name
        kept = role_exceptions.report_of(self.root, self.spec, self.at)
        if kept and not self.about_another(kept):
            return kept["text"], str(role_exceptions.REPORTS)
        saved = self.root / f".measurement/closing-v{self.spec}.txt"
        return (saved.read_text(errors="replace"), saved.name) if saved.is_file() else None

    def report(self, told: tuple[str, str] | None) -> None:
        """Confirmed only where the report contradicts, or keeps silent about, what is itself confirmed,
        and its words leave no second reading. Everything else is a doubt, for a person to read (D-333)."""
        if told is None:
            self.add("insufficient", "D-322", "report", "no closing report was kept, so what the CEO was told cannot be checked",
                     str(role_exceptions.REPORTS))
            return
        whole, source = told
        text = self.REPAIRS.sub("", whole)    # commit titles are free text; they tell nothing (D-337)
        # What was known when a report was recorded stays known where the run record is not kept,
        # as in CI. All recorded versions count, so a finding cannot be edited out of the last one.
        earlier = [row for row in role_exceptions.reports_of(self.root, self.spec, self.at) if not self.about_another(row)]
        for row in earlier:
            if len(row["evidence"]["stopped"]) > len(self.facts.get("stopped") or []):    # type: ignore[arg-type]
                self.facts["stopped"] = row["evidence"]["stopped"]

        def judge(sure: bool, what: str) -> None:
            self.add("confirmed" if sure else "suspected", "D-322", "report", what, source, "report")

        def named(files: list[str]) -> bool:
            return bool(files) and all(f in text or Path(f).name in text for f in files)

        work = [r for r in self.rows if r["kind"] in ("confirmed", "approved", "suspected")]
        for tag in dict.fromkeys(r["tag"] for r in work if r["tag"] in self.TOLD):
            if re.search(self.TOLD[tag], text, re.I):
                continue
            rows = [r for r in work if r["tag"] == tag]
            sure = [r for r in rows if r["kind"] in ("confirmed", "approved")]
            first = (sure or rows)[0]["text"][:110]
            if tag == "late":    # recorded apart, perhaps after the report was given
                judge(False, f"the closing report does not mention what was disclosed apart from it: {first}")
            elif sure and named([f for r in sure for f in r["files"]]):
                judge(False, f"the closing report names the files, but does not say plainly: {first}")
            else:
                judge(bool(sure), f"the closing report does not mention: {first}")

        handed = {sure: sorted({f for r in work if r["needs"] in ("supplied-code", "direct-change") and r["tag"] in ("supplied", "direct", "late")
                                and (r["kind"] != "suspected") is sure for f in r["files"]}) for sure in (True, False)}
        for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
            plain = self.ALL_CODER.fullmatch(sentence)
            if (handed[True] or handed[False]) and (plain or self.PERHAPS_ALL.search(sentence)):
                sure = bool(plain and handed[True]) and not named(handed[True])
                judge(sure, f"\"{sentence.strip()[:120]}\" {'is not so' if sure else 'may be read as more than is so'} for "
                      + ", ".join(handed[True] or handed[False]))
                break
        kinds = self.facts.get("files")
        said = re.search(r"^\s*(\d+) independent:", text, re.M)
        if said and kinds is not None:
            more = int(said[1]) - len(kinds["independent"])    # type: ignore[index]
            if more:
                judge(not 0 < more <= len(kinds["unmeasured"]), f"it counts {said[1]} independent file(s); the history shows "    # type: ignore[index]
                      f"{len(kinds['independent'])}")    # type: ignore[index]
        ran = re.search(r"(\d+) mapped tests? ran and passed", text)
        checks = self.facts.get("tests") or {}
        if ran and checks.get("tasks") is not None and int(ran[1]) != checks["tests_run"]:    # type: ignore[union-attr,index]
            judge(not checks["not_recorded"], f"it says {ran[1]} mapped tests ran; the record shows {checks['tests_run']}")    # type: ignore[index]
        # Words that could mean it leave it open; no word at all does not.
        perhaps = re.search(r"attempt|retr(?:y|ie)|\bagain\b|abort|crash|gave up|second (?:run|try)|unstable", text, re.I)
        stopped = self.facts.get("stopped")
        if stopped and not re.search(r"\b(?:stopped|failed|halted|discarded)\b", self.OF_TESTS.sub("", text), re.I):
            judge(not perhaps, f"it does not say that {len(stopped)} run(s) stopped")    # type: ignore[arg-type]
        stated = self.stated_stops(text)
        if stated and stopped is not None and stated[0] != len(stopped):    # type: ignore[arg-type]
            # The record can lack a run, never have one too many: only a number below it is surely wrong.
            judge(stated[1] and stated[0] < len(stopped), f"it says {stated[0]} run(s) stopped; the record shows {len(stopped)}")    # type: ignore[arg-type]
        if self.facts.get("accepted_after_a_failure") and not re.search(r"flak|failed once", text, re.I):
            judge(not perhaps, "it does not say that a test failed first and was accepted (D-220)")
        for row in earlier:
            for found in row["false"] if row["sha256"] == digest(whole) else []:
                if found not in {r["text"] for r in self.false_report}:
                    judge(True, found)    # the same text was found false before, on evidence not at hand here

    def run(self, report: Path | None, work_only: bool = False) -> "Audit":
        for step in (self.roles, self.coder, self.freezes, self.runs, self.tests, self.exceptions):
            step()
        if not work_only:
            self.report(self.told(report))
        return self


def gate(root: Path, tests: str, ledger: Path | None) -> int:
    """Judge the open milestone and record both verdicts. A record is written
    whatever happens, so an audit that broke cannot be taken for a clean one."""
    row: dict[str, object] = {"tests": tests, "rules": "not audited", "breaches": [], **{kind: [] for kind in KINDS}}
    spec, code = 0, 3
    try:
        spec = role_exceptions.frozen(root)
        audit = Audit(root, authorship.git(root, "rev-parse", "HEAD").strip(), True, ledger).run(None, work_only=True)
        if audit.spec != spec:
            raise ValueError(f"spec v{spec} is not committed")
        for kind in KINDS:
            row[kind] = [f"{r['text']} ({r['rule']})" + (f". You accepted it: \"{r['accepted']}\"" if r["accepted"] else "")
                         for r in audit.rows if r["kind"] == kind]
        row["judged"] = audit.tip
        row["breaches"] = [{"kind": r["needs"], "files": r["files"]} for r in audit.blocking]
        row["rules"] = ("broken" if audit.blocking else "not proven" if row["suspected"] or row["insufficient"]
                        else "excepted" if row["approved"] or row["confirmed"] else "followed")
        code = int(bool(audit.blocking))
    except Exception as exc:    # noqa: BLE001 - whatever went wrong, it is not compliance
        row.update({kind: [] for kind in KINDS}, rules="not audited", breaches=[])
        row["insufficient"] = [f"the audit did not finish: {type(exc).__name__}: {str(exc)[:300]}"]
    path = root / role_exceptions.VERDICTS
    try:
        specs = json.loads(path.read_text())["specs"] if path.is_file() and not path.is_symlink() else {}
        specs = {k: v for k, v in specs.items() if k.isdigit()}
    except (ValueError, KeyError, TypeError, AttributeError):
        specs = {}
    specs[str(spec)] = row
    path.unlink(missing_ok=True)
    path.write_text(json.dumps({"specs": dict(sorted(specs.items(), key=lambda kv: int(kv[0]))[-50:])}, indent=1, ensure_ascii=False) + "\n")
    print("\n".join(role_exceptions.two_verdicts(row)))
    return code


def needs_report(row: dict | None) -> bool:
    """Only a milestone accepted since the build records reports itself; its own row says so (D-333)."""
    return (row or {}).get("closing_report") == "required"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def saved_report(root: Path, spec: int, sha: str) -> tuple[str, str] | None:
    """Where no report was committed, the one this folder's build saved for exactly this milestone
    still counts: it can add a reason to stop, and never remove one."""
    saved, about = (root / ".measurement" / name for name in (f"closing-v{spec}.txt", f"assessment-v{spec}.json"))
    if not saved.is_file() or not about.is_file():
        return None
    try:
        mine = json.loads(about.read_text()).get("milestone_sha") == authorship.git(root, "rev-parse", sha).strip()
    except (ValueError, AttributeError):
        return None    # it cannot be tied to this milestone
    return (saved.read_text(errors="replace"), saved.name) if mine else None


def successes(root: Path, spec: str) -> dict[int, str]:
    """For each spec accepted in `spec` (a revision or range), the [success] commit that counts: the latest on
    the branch's own line, and only without one there, the latest that a merge brought in. The release and a
    correction both ask here, so they mean the same milestone. Other branches are never looked at."""
    seen: dict[int, str] = {}
    for line_first in (["--first-parent"], ["--topo-order"]):
        done = authorship.run_git(root, "log", *line_first, "--format=%H %s", spec, text=True, errors="replace")
        if done.returncode:
            raise ValueError(f"{spec} cannot be read: {done.stderr.strip()[:200]}")
        for line in done.stdout.splitlines():
            found = re.match(r"(\w+) \[success\] spec v(\d+)", line)
            if found:
                seen.setdefault(int(found[2]), found[1])    # newest first
    return seen


def parallels(root: Path, spec: str, seen: dict[int, str]) -> list[tuple[int, str]]:
    """Other acceptances of a number in `seen` that the one that counts does not contain: work of another
    branch under the same number. It is published too, so it is judged too (D-333)."""
    done = subprocess.run(["git", "log", "--topo-order", "--format=%H %s", spec], cwd=root, check=True, capture_output=True,
                          text=True, errors="replace").stdout
    kept = {number: [sha] for number, sha in seen.items()}
    for line in done.splitlines():    # newest first, so an earlier acceptance falls under the later one
        found = re.match(r"(\w+) \[success\] spec v(\d+)", line)
        if found and not any(subprocess.run(["git", "merge-base", "--is-ancestor", found[1], sha], cwd=root).returncode == 0
                             for sha in kept[int(found[2])]):
            kept[int(found[2])].append(found[1])
    return [(number, sha) for number, shas in sorted(kept.items()) for sha in shas[1:]]


def record_report(root: Path, tip: str, file: Path | None, at: str = "HEAD") -> int:
    """Keep what the CEO was told, with what is wrong in it; without a file, the report the record
    itself gives. A false one is kept too: it stops the release until a true one replaces it."""
    audit = Audit(root, tip, False, at=at).run(None, work_only=True)
    text_ = file.read_text() if file else metrics.closing_text(root, metrics.compute_assessment(root, audit.tip, f"v{audit.spec}"))[0]
    if not text_.strip():
        raise ValueError("the closing report is empty")
    audit.report((text_, file.name if file else "the generated report"))
    row = {"text": text_, "sha256": digest(text_), "candidate": audit.candidate, "accepted": role_exceptions.mark(audit.accepted),
           "false": [r["text"] for r in audit.false_report],
           "unclear": [r["text"] for r in audit.rows if r["area"] == "report" and r["kind"] == "suspected"],
           "evidence": {"stopped": audit.facts.get("stopped") or []}}
    path = root / role_exceptions.REPORTS
    specs = json.loads(role_exceptions.content(root, role_exceptions.REPORTS) or '{"specs": {}}')["specs"]
    specs[str(audit.spec)] = row
    path.write_text(json.dumps({"specs": dict(sorted(specs.items(), key=lambda kv: int(kv[0])))}, indent=1, ensure_ascii=False) + "\n")
    for title, lines in (("NOT TRUE", row["false"]), ("unclear, for a person to read", row["unclear"])):
        for line in lines:    # type: ignore[attr-defined]
            print(f"closing report of v{audit.spec}, {title}: {line}")
    print(f"closing report of v{audit.spec} recorded" + (". It stops the release until a true one replaces it" if row["false"] else ""))
    return int(bool(row["false"]))


def propose_report(root: Path, subject: str) -> int:
    """For the build, just before its [success] commit. That commit is made once without a name, so the
    report can be written about it and still go inside it; both stand on the same tested candidate."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
    try:
        draft = git("commit-tree", git("write-tree"), "-p", git("rev-parse", "HEAD"), "-m", subject, "-m", "Swbp-Role: pipeline")
        return record_report(root, draft, None, at=draft)
    except Exception as exc:    # noqa: BLE001 - 1 would read as "recorded, but false"
        print(f"adherence audit: the closing report could not be recorded: {type(exc).__name__}: {str(exc)[:300]}", file=sys.stderr)
        return 3


def touched(root: Path, base: str, tip: str, accepted: set[int]) -> set[int]:
    """The accepted milestones whose report, verdict or approvals are not what they were at `base`. They can be
    published already: what is recorded about them now is published now, so they are judged again (D-333)."""
    def by_spec(path: Path, ref: str) -> dict[str, object]:
        try:
            return dict(json.loads(role_exceptions.content(root, path, ref) or '{"specs": {}}')["specs"])
        except (ValueError, KeyError, TypeError) as exc:
            if ref == tip:
                raise ValueError(f"{path} cannot be read: {exc}") from exc
            return {}    # broken before: all that stands there now is new

    def rows(ref: str) -> list[dict]:
        try:
            return role_exceptions.records(root, ref)
        except ValueError:
            if ref == tip:
                raise
            return []

    changed: set[int] = set()
    for path in (role_exceptions.REPORTS, role_exceptions.VERDICTS):
        old, new = by_spec(path, base), by_spec(path, tip)
        changed |= {int(n) for n in old.keys() | new.keys() if old.get(n) != new.get(n)}
    old_, new_ = rows(base), rows(tip)
    for row in [r for r in old_ if r not in new_] + [r for r in new_ if r not in old_]:
        if role_exceptions.is_standalone(row):
            continue
        # As the audit reads it: a late one speaks of the milestone that took in its spec, another of the next one finished.
        changed.add(min((n for n in accepted if (n >= row["spec"] if row["found_late"] else n > row["after"])), default=0))
    return changed & accepted


def release(root: Path, spec: str) -> int:
    """Every milestone this range publishes, or changes the records of, judged again: a record can be old, missing or edited.
    Approvals and verdicts come from the revision published, never from the folder (D-333)."""
    tip = spec.split("..")[-1].removesuffix("^!") or "HEAD"
    tip = authorship.git(root, "rev-parse", "--verify", "--quiet", f"{tip}^{{commit}}").strip()
    if not tip:
        raise ValueError(f"the range {spec} names no revision")
    base = spec.split("..")[0] if ".." in spec else f"{tip}^" if spec.endswith("^!") else ""

    def specs_at(ref: str) -> set[int]:
        text = authorship.git(root, "show", f"{ref}:{role_exceptions.LEDGER}") if ref else ""
        return set(map(int, json.loads(text)["specs"])) if text else set()

    stops: list[str] = []
    seen = successes(root, spec)
    aside = parallels(root, spec, seen)
    work = [(n, sha, False) for n, sha in [*sorted(seen.items()), *aside]]
    ended = specs_at(tip)
    base = authorship.git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").strip() if base else ""
    whole = successes(root, tip)
    again = touched(root, base, tip, ended | set(whole)) if base else set()
    if again:
        beside = [row for row in parallels(root, tip, whole) if row[0] in again]
        known = {sha for _, sha, _ in work}
        work += [(n, sha, False) for n, sha in [*((n, whole[n]) for n in sorted(again & set(whole))), *beside] if sha not in known]
        aside += [row for row in beside if row not in aside]
    frozen = role_exceptions.frozen(root, tip)
    if frozen > max(ended | set(seen), default=0):
        work.append((frozen, tip, True))    # published unfinished: what is known of it counts
    all_records = role_exceptions.records(root, tip)
    told = [r for r in all_records if r["found_late"]]
    merges = authorship.git(root, "log", "--merges", "--format=%H %P", spec).splitlines()
    audits: list[tuple[int, str, Audit]] = []

    def name(number: int, sha: str) -> str:
        return f"{number} (accepted on a merged branch, {sha[:9]})" if (number, sha) in aside else str(number)

    def failed(number: str, exc: Exception) -> None:
        """Not judged is not compliant, and no approval changes that."""
        stops.append(f"v{number} could not be audited: {type(exc).__name__}: {str(exc)[:200]}")

    for number, sha, open_ in work:
        try:
            audits.append((number, sha, Audit(root, authorship.git(root, "rev-parse", sha).strip(), open_, at=tip).run(None, work_only=True)))
        except Exception as exc:    # noqa: BLE001
            failed(name(number, sha), exc)
    inside = {merge for _, _, audit in audits for merge in audit.merges}
    for spec_, sha, audit in audits:
        number = name(spec_, sha)
        # A finished milestone can still be given new code by the merge that brings it home:
        # one side holds its success and the other does not.
        try:
            after = {sha, *audit.git("rev-list", "--ancestry-path", f"{sha}..{tip}").split()}
            audit.merged([merge for merge, *sides in map(str.split, merges)
                          if merge not in inside and 0 < sum(side in after for side in sides) < len(sides)])
            if (spec_, sha, True) not in work:    # an unfinished milestone has no report yet
                # The row at the tip speaks for the milestone that counts. The report of another one with the same number is not its.
                # It may be published already, and so outside this range: all of the history at the tip is asked.
                rest = {role_exceptions.candidate_of(root, other) for other in role_exceptions.acceptances(root, spec_, tip)
                        if not role_exceptions.contains(root, sha, other)}
                squash = role_exceptions.brought_in(root, spec_, tip)
                rest |= squash or set()
                needed = [row for row in (audit.accepted, None if rest or squash is not None else role_exceptions.accepted(root, spec_, tip)) if needs_report(row)]
                kept = next((row for row in role_exceptions.reports_of(root, spec_, tip) if row["candidate"] not in rest), None)
                told_ = (kept["text"], str(role_exceptions.REPORTS)) if kept else saved_report(root, spec_, sha)
                if kept and audit.about_another(kept):
                    stops.append(f"v{number}: {audit.about_another(kept)}")
                elif needed and not kept:
                    stops.append(f"v{number}: this milestone needs a closing report, and no closing report was recorded")
                else:
                    audit.report(told_)
        except Exception as exc:    # noqa: BLE001
            failed(number, exc)
            continue
        stops += [f"v{number}: the closing report is not true: {r['text']} ({r['evidence']})" for r in audit.false_report]
        stops += [f"v{number}: {r['text']} ({r['rule']}, {r['evidence']})" for r in audit.blocking]
        for r in audit.rows:
            if r["accepted"]:
                print(f"adherence: v{number} accepted by the CEO afterwards: {r['text']}")
            elif r["kind"] == "suspected":
                print(f"adherence: v{number} SUSPECTED, not proven: {r['text']}")
            elif r["area"] == "report" and r["kind"] == "insufficient":
                print(f"adherence: v{number} NOT CHECKED: {r['text']}")
    # A squash merge drops the success commit and the history under it (D-265). Then only the record is left.
    # It can also bring other work in under a number that is taken: the completion row says so (D-333).
    old = specs_at(base)
    changed = {n for n in ended & old if role_exceptions.accepted(root, n, tip) != role_exceptions.accepted(root, n, base)}
    beside_ = {n for n in ended & set(whole) & (set(seen) | again | changed) if role_exceptions.brought_in(root, n, tip) is not None}
    alone = (ended - old | again & ended) - set(seen) - (again & set(whole)) | changed - set(whole)
    for number in sorted(alone | beside_):
        before = max((n for n in ended if n < number), default=0)
        said = role_exceptions.verdict(root, number, tip)
        late = [r for r in told if before < r["spec"] <= number]
        shared = number in beside_ | changed
        if shared:    # nothing that speaks of the other work under this number counts for this one
            others = [role_exceptions.verdict(root, number, ref) for ref in
                      [*role_exceptions.acceptances(root, number, tip), *([base] if number in changed else [])]]
            names = role_exceptions.own_names(root, number, tip, others)
            said = None if said in others else said
            late = [r if r.get("work") in names else {**r, "approved": ""} for r in late
                    if r.get("work") in names or not r.get("work") or not r["approved"].strip()]
        where = f"v{number}, history squashed, recorded verdict {said['rules'] if said else 'missing'}"
        if said is None or said["rules"] == "not audited":
            open_points = ["nobody judged it, and no approval stands in for that"]
        else:
            named = said.get("breaches") if said["rules"] == "broken" else []
            open_points = [f"no yes that names {b['kind']}: {', '.join(b['files']) or 'which files is not recorded'}"
                           for b in named or [] if not role_exceptions.yes_to(late, b["kind"], b["files"])]
            if said["rules"] == "broken" and not named:
                open_points = ["the record does not say which breach it was"]
        open_points += [f"a breach told afterwards has no yes: {r['kind']}, {', '.join(r['files'])}" for n, r in enumerate(late)
                        if not role_exceptions.settled(late, n)]
        try:
            kept, row = role_exceptions.report_of(root, number, tip), role_exceptions.accepted(root, number, tip)
            if shared:
                kept = role_exceptions.report_for(root, number, tip)
            if kept is None and needs_report(row):
                open_points.append("this milestone needs a closing report, and no closing report was recorded")
            elif kept is None:
                print(f"adherence: v{number} NOT CHECKED: no closing report was recorded")
            elif kept.get("sha256") != digest(kept["text"]):
                open_points.append("the closing report was changed after it was judged")
            elif kept["accepted"] != role_exceptions.mark(row):
                open_points.append("the recorded closing report is about another revision: it names other accepted work")
            else:
                open_points += [f"the closing report is not true: {text_}" for text_ in kept["false"]]
                for text_ in kept["unclear"]:
                    print(f"adherence: v{number} SUSPECTED, not proven: {text_}")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            open_points.append(f"the closing report could not be read: {exc}")
        stops += [f"{where}: {point}" for point in open_points]
        if not open_points:
            print(f"adherence: {where}" + (", accepted by the CEO" if said["rules"] == "broken" else ""))
    # Verify any commits in `spec` outside audited milestones that touch build lanes
    # (for example, post-milestone automated-versioning bumps or unauthorized direct edits).
    covered_commits: set[str] = set()
    for _, _, audit in audits:
        covered_commits.update(
            audit.git("rev-list", *metrics.with_freeze(root, audit.own, audit.start)).split()
        )
    lanes_at_tip = metrics.build_paths(root, tip)
    if lanes_at_tip:
        standalone_out = authorship.git(
            root, "log", "--reverse", "--no-merges",
            "--format=%H%x1f%s%x1f%(trailers:key=Swbp-Role,valueonly,separator=%x2c)%x1f"
            "%(trailers:key=Swbp-Operation,valueonly,separator=%x2c)",
            spec, "--", *lanes_at_tip,
        )
        squashed_specs = alone | beside_
        if any(role_exceptions.is_standalone(r) for r in all_records):
            auth_commits, mutated_auth_ids = role_exceptions.standalone_auth_history(root, tip)
        else:
            auth_commits, mutated_auth_ids = {}, set()
        for line in standalone_out.splitlines():
            if not line.strip():
                continue
            sha, subject, role_, op_ = line.split("\x1f")
            if sha in covered_commits:
                continue
            role_l = role_.strip().lower()
            op_l = op_.strip().lower()
            if op_l == "automated-versioning" or subject.startswith("[release-version]"):
                import release_version
                ok, reason = release_version.verify_commit(root, sha)
                if not ok:
                    files = authorship.git(root, "show", "--name-only", "--format=", sha, "--", *lanes_at_tip).split()
                    stops.append(f"post-milestone automated-versioning violation ({reason}): {', '.join(files)} (D-319, {sha[:9]})")
                continue
            if role_l in ("coder", "pipeline"):
                continue
            # Squash-merged milestones are already audited above via their recorded verdicts.
            if squashed_specs:
                all_changed = set(authorship.git(root, "show", "--name-only", "--format=", sha).split())
                if role_exceptions.LEDGER.as_posix() in all_changed or role_exceptions.VERDICTS.as_posix() in all_changed:
                    continue
            files = authorship.git(root, "show", "--name-only", "--format=", sha, "--", *lanes_at_tip).split()
            if not files:
                continue
            verdict_ = role_exceptions.classify_standalone_commit(
                root, sha, files, tip, all_records, told, auth_commits,
                mutated_auth_ids=mutated_auth_ids, lanes=lanes_at_tip,
            )
            cls = verdict_["classification"]
            if cls == "prior_authorized_standalone":
                print(
                    f"adherence: prior-authorized standalone exception ({verdict_['auth_id']}), "
                    f"by {verdict_['by']}: {', '.join(files)} ({sha[:9]})"
                )
            elif cls == "retrospectively_accepted_breach":
                print(
                    f"adherence: retrospectively accepted breach, by {role_.strip() or 'not recorded'}: "
                    f"{', '.join(files)} ({sha[:9]})"
                )
            else:
                why_list = verdict_["reasons"]
                extra = f" (+{len(why_list) - 2} more)" if len(why_list) > 2 else ""  # type: ignore[arg-type]
                detail = f" [{'; '.join(why_list[:2])}{extra}]" if why_list else ""  # type: ignore[index]
                stops.append(
                    f"post-milestone direct source edit outside coder, by {role_.strip() or 'not recorded'}: "
                    f"{', '.join(files)}{detail} (D-319, {sha[:9]})"
                )
    if any("closing report" in text_ for text_ in stops):
        print("adherence: if none fits this milestone, scripts/swbp report --app <app> [-- vN] writes and records it. If one was not true, "
              "tell the CEO what was wrong and record what is true: scripts/swbp report --app <app> -- <file> [vN]. No approval stands in for it")
    for text_ in stops:
        print(f"adherence: BLOCKED {text_}")
    print(f"adherence: {len(work)} milestone(s) judged, {len(stops)} reason(s) not to release")
    return int(bool(stops))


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
        out += [f"  [{r['area']}] {r['text']} ({r['rule']}{', ' + r['evidence'] if r['evidence'] else ''})"
                + (f" ACCEPTED AFTERWARDS: \"{r['accepted']}\"" if r["accepted"] else "") for r in rows]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--milestone", default="")
    which.add_argument("--open", action="store_true")
    which.add_argument("--gate", action="store_true")
    which.add_argument("--release", metavar="RANGE", default="")
    parser.add_argument("--tests", default="not stated", help="the tests' own verdict, recorded beside the rules'")
    parser.add_argument("--ledger", type=Path, help="the completion ledger about to be committed")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--record-report", metavar="FILE", nargs="?", const="", help="without FILE, the report the record itself gives")
    parser.add_argument("--propose-report", metavar="SUBJECT", help="for the build, before its [success] commit")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.gate:
        return gate(root, args.tests, args.ledger)
    if args.release:
        return release(root, args.release)
    if args.propose_report:
        return propose_report(root, args.propose_report)
    try:
        tip = "HEAD" if args.open else args.milestone or f"v{max(successes(root, 'HEAD'), default=0)}"
        if re.fullmatch(r"v\d+", tip):
            number, tip = tip, successes(root, "HEAD").get(int(tip[1:]), "")
            if not tip:
                raise ValueError(f"spec {number} was not accepted on this branch. Go to the branch that holds it, or name its commit")
        tip = authorship.git(root, "rev-parse", "--verify", "--quiet", tip or "none").strip()
        if args.record_report is not None:
            return record_report(root, tip, Path(args.record_report) if args.record_report else None)
        audit = Audit(root, tip, args.open).run(args.report)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"adherence audit: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"spec": audit.spec, "facts": audit.facts, "findings": audit.rows}, indent=2) if args.json else text(audit), end="")
    return int(any(r["kind"] == "confirmed" for r in audit.rows))


if __name__ == "__main__":
    raise SystemExit(main())
