"""D-254: remember exhausted acceptance repairs in one live milestone.

Only orchestrator-owned state survives refreezes. Never copy raw error text,
source, or report paths into the ledger. Task numbers can change on replan.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile

STATE = Path(".pipeline-state/repair-history.json")
APPROVED = Path("scripts/.approved")


# D-272: one reader for every spelling a TPM uses. Bullets, numbering, bold and
# a missing pair of backticks are style, and a wrapped line is still the note.
_NOTE = re.compile(
    r"^(\s*)((?:[-*+]|\d+[.)]|>)\s+)?(?:\*\*|__)?Repair (diagnosis|strategy) for "
    r"(?:`([^`]+)`|([^\s`:*]+))(?:\*\*|__)?\s*:(?:\*\*|__)?(.*)$", re.I)
_ITEM = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s")
_NOTE_SECTION = re.compile(r"^#{2,6}\s+Repair (?:strateg(?:y|ies)|diagnos[ei]s|notes?)\b[^`]*$", re.I)
_NOTE_WORDS = re.compile(r"^([\s>*_#+\-\d.)]*)(repair) (?:strateg|diagnos)\w*(.*)$", re.I)
NOTE_FORM = "`Repair strategy for `<file>`: <observation and different fix>`"


def _attempted_note(line):
    """A line written as a repair note, well formed or not. Prose that merely
    wraps onto "repair strategy for ..." names a file but has no colon."""
    match = _NOTE_WORDS.match(line)
    if not match:
        return False
    mark, word, rest = match.groups()
    if re.match(r"[\s`*_]*[:—–]", rest):
        return True
    names_file = re.match(r" for \S*[/`.]", rest)
    return bool(names_file and (mark.strip() or word[0] == "R" or ":" in rest))


def notes_in(text):
    """[(line, kind, file, note)] plus the line numbers those notes span."""
    notes, used = [], set()
    lines = text.splitlines()
    open_note = None
    for number, line in enumerate(lines, 1):
        if match := _NOTE.match(line):
            indent, bullet, kind, quoted, bare, value = match.groups()
            open_note = [number, kind.lower(), quoted or bare, [value.strip()]]
            notes.append(open_note)
            depth = len(indent) if bullet else None
            used.add(number)
            continue
        item = _ITEM.match(line)
        if (not line.strip() or line.lstrip().startswith(("#", "```", "~~~"))
                or _attempted_note(line)
                or (item and open_note and depth is not None and len(item[1]) <= depth)):
            open_note = None
        elif open_note:
            open_note[3].append(line.strip())
            used.add(number)
    return [(n, kind, owner, " ".join(v for v in parts if v))
            for n, kind, owner, parts in notes], used


def note_errors(text, inventory=()):
    """Repair notes that would not reach the coder of the file they name."""
    notes, used = notes_in(text)
    errors, seen, in_section = [], {}, False
    for number, kind, owner, value in notes:
        if not value:
            errors.append(f"line {number}: the repair {kind} for {owner} is empty; put the "
                          "text on the same line, after the colon")
        if (owner, kind) in seen:
            errors.append(f"line {number}: a second repair {kind} for {owner} (first at line "
                          f"{seen[owner, kind]}); the run stops on duplicates, so merge them")
        seen.setdefault((owner, kind), number)
        if inventory and owner not in inventory:
            errors.append(f"line {number}: the repair {kind} names {owner}, which is not in "
                          "this milestone's files, so no task would receive it")
    for number, line in enumerate(text.splitlines(), 1):
        section = _NOTE_SECTION.match(line)
        if re.match(r"^#{1,2}\s", line):
            in_section = bool(section)
        if section or number in used or not line.strip():
            continue
        if _attempted_note(line) or (in_section and not re.match(r"^\W*none\b", line, re.I)):
            errors.append(f"line {number}: `{line.strip()[:120]}` is not a readable repair "
                          f"note, so it would be ignored; write {NOTE_FORM}")
    return errors


def directed_files(text):
    return {owner for _, _, owner, _ in notes_in(text)[0]}


def directive_in(text, owner, kind):
    values = [value for _, k, file, value in notes_in(text)[0]
              if k == kind and file == owner]
    if len(values) > 1 or (values and not values[0]):
        raise ValueError(f"expected one nonempty {kind} for {owner}")
    return values[0] if values else ""


def directive(owner, kind):
    path = APPROVED / "ERD-DELTA.md"
    return directive_in(path.read_text(), owner, kind) if path.exists() else ""


def strategy(owner):
    return " ".join(directive(owner, "strategy").split())


def instructions(owner):
    # One authoritative source for mechanical plans, model plans and overrides.
    return "".join(f"Repair {kind} for `{owner}`: {value}\n"
                   for kind in ("diagnosis", "strategy")
                   if (value := directive(owner, kind)))


def verify_prompt(owner, path, instruction):
    suffix = instructions(owner).encode() + instruction + b"\n"
    if not instruction.strip() or not Path(path).read_bytes().endswith(suffix):
        raise ValueError(f"final coder instructions missing or stale for {owner}")


def load(path=STATE):
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("unsafe repair history")
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("invalid repair history")
    return data


def save(data, path=STATE):
    if not data:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f, sort_keys=True)
    os.replace(f.name, path)


def check(owner, version, mapped, dependencies, *, passed=(), exhausted=()):
    """Return a TPM escalation, or an empty string. Missing tests are not passes."""
    data = load()
    history = data.get(owner, {})
    for node in passed:
        history.pop(node, None)
    note = strategy(owner)
    blocked = []
    for node in sorted(set(mapped)):
        prior = history.get(node, {})
        versions = prior.get("versions", [])
        if len(versions) >= 2:
            changed = (set(mapped).difference(prior["tests"])
                       or set(dependencies).difference(prior["dependencies"])
                       or (note and note != prior["strategy"]))
            if version > versions[-1] and changed:
                del history[node]
                versions = []
            else:
                blocked.append((node, versions))
                continue
        if node in exhausted and version not in versions:
            versions = versions + [version]
            history[node] = dict(versions=versions, tests=sorted(mapped),
                                 dependencies=sorted(dependencies), strategy=note)
            if len(versions) >= 2:
                blocked.append((node, versions))
    if history:
        data[owner] = history
    else:
        data.pop(owner, None)
    if passed or exhausted or blocked or STATE.exists():
        save(data)
    if not blocked:
        return ""
    details = ", ".join(f"{n} (v{v[0]}, v{v[1]})" for n, v in blocked)
    return (f"Repeated acceptance failure on {owner}: {details}. "
            "TPM: reproduce the smallest failing input and compare expected and actual output. "
            "Check creation, updates and integration separately. Refreeze with a new mapped "
            "diagnostic test, a new dependency, or a changed ERD-DELTA line "
            f"'Repair strategy for `{owner}`: <observation and different fix>'. "
            "Preserve the failing test. Do not request a CEO implementation decision.")


# D-260: separate from D-254's per-test history. Task IDs, failure signatures
# and mapped tests may all change while the same output is being repaired.
BUDGET = STATE.with_name("repair-budget.json")
LIMIT = 6


def digest(text):
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def failures(owner):
    rows = load(BUDGET).get(owner, [])
    if not isinstance(rows, list) or len(rows) > LIMIT:
        raise ValueError("invalid failure count")
    for row in rows:
        if not isinstance(row, dict) or type(row.get("version")) is not int or any(
                not re.fullmatch(r"[0-9a-f]{64}", row.get(key, ""))
                for key in ("brief", "strategy", "diagnosis", "evidence")):
            raise ValueError("invalid repair receipt")
    return rows


def ticket(owner, version, brief):
    # The template adds prior evidence and a diff after this fixed rider.
    # Neither file context nor changing evidence is a revised instruction.
    base, _, retry = brief.partition("\n\nWrite EXACTLY one file: ")
    evidence = retry.partition("\n\nThe previous attempt failed with: ")[2]
    evidence = evidence.partition("\n\nThat attempt changed the file like this")[0]
    return dict(version=version, brief=digest(base), strategy=digest(strategy(owner)),
                diagnosis=digest(directive(owner, "diagnosis")), evidence=digest(evidence))


def halt(owner):
    return (f"Automatic repair limit reached for {owner} ({LIMIT} failed coder attempts "
            "in this milestone). TPM: stop automatic edits. Preserve evidence, review "
            "the entire lifecycle and split the work or arrange an independent correction. "
            "Recheck the corrected output without a coder call. Refreezing does not reset this limit.")


def room(owner):
    """D-302: may a progressing file have one more attempt on the same brief? Only
    its third in the milestone: from four failures on, a new diagnosis is due."""
    return len(failures(owner)) == 1


def admission(owner, current, progressed=False):
    rows = failures(owner)
    if not rows:
        return ""
    if len(rows) >= LIMIT:
        return halt(owner)
    # A second attempt may use fresh gate feedback in this spec. A refreeze
    # or an alternating A/B/A sequence cannot recycle an exhausted brief.
    prior = rows[-1]
    same = [r for r in rows if r["brief"] == current["brief"]
            and r["strategy"] == current["strategy"]]
    feedback = (len(rows) % 2 == 1 and len(same) == 1 and prior == same[0]
                and current["version"] == prior["version"]
                and current["evidence"] not in (digest(""), prior["evidence"]))
    # D-302: D-210 grants a third attempt when the second fixed what the first
    # failed on. Refusing it here stopped an improving file without the EM
    # consult a stuck one gets.
    feedback = feedback or (progressed and len(rows) == 2 and same == rows
                            and {r["version"] for r in rows} == {current["version"]}
                            and current["evidence"] not in
                            {digest(""), *(r["evidence"] for r in rows)})
    if len(rows) >= 4:
        diagnosis = directive(owner, "diagnosis")
        parts = diagnosis.split(" | ")
        if (len(parts) != 3 or not all(p.strip() for p in parts)
                or current["version"] <= rows[3]["version"]
                or current["diagnosis"] in {r["diagnosis"] for r in rows[:4]}
                or current["strategy"] == digest("")
                or current["strategy"] in {r["strategy"] for r in rows[:4]}):
            return (f"{len(rows)} failed coder attempts on {owner}. TPM: audit all interacting "
                    "modules and refreeze with both a new Repair strategy and "
                    f"'Repair diagnosis for `{owner}`: observation | cross-module cause | verification'.")
    if (same and not feedback) or (current["strategy"] == digest("")
            and prior["strategy"] != digest("") and prior["brief"] == current["brief"]):
        return (f"Blocked repeated instructions for {owner} after {len(rows)} failed coder "
                "attempts. Revise the actual brief or supply a new "
                f"'Repair strategy for `{owner}`: <observation and different fix>'.")
    return ""


def record_failure(owner, receipt):
    data = load(BUDGET)
    rows = failures(owner)
    if len(rows) >= LIMIT:
        raise ValueError("automatic repair limit already reached")
    data[owner] = rows + [receipt]
    save(data, BUDGET)
    return halt(owner) if len(rows) + 1 == LIMIT else ""


def main():
    action, owner, version, *args = sys.argv[1:]
    if action == "render":
        print(instructions(owner), end="")
        return
    if action == "room":
        sys.exit(0 if room(owner) else 1)
    if action == "ceiling":
        if len(failures(owner)) >= LIMIT:
            print(halt(owner))
        return
    if action == "failed":
        print(record_failure(owner, json.loads(sys.stdin.read())))
        return
    if action in ("admit", "verify"):
        instr, brief = sys.stdin.buffer.read().split(b"\0", 1)
        if not brief.strip() or not instr.startswith(brief + b"\n"):
            raise ValueError(f"missing task brief for {owner}")
        verify_prompt(owner, args[0], instr)
        if action == "verify":
            return
        receipt = ticket(owner, int(version), brief.decode())
        message = admission(owner, receipt, os.environ.get("SWBP_REPAIR_PROGRESS") == "1")
        if message:
            print(message)
            return
        if not STATE.exists() and not STATE.is_symlink():
            print(json.dumps(receipt))
            return
    if action == "prefetch":
        sys.exit(int(bool(failures(owner)) or any(len(row["versions"]) >= 2
                         for row in load().get(owner, {}).values())))
    tasks = json.loads(Path("tasks/plan.json").read_text())["tasks"]
    files = {t["id"]: t["file"] for t in tasks}
    task = next(t for t in tasks if t["file"] == owner)
    passed, exhausted = set(), set()
    if action in ("red", "exhausted"):
        # The shell just validated this report. Use exact IDs, including
        # param values containing pipes, not the human-readable failure list.
        read = runpy.run_path(str(Path(__file__).with_name("test-verdict.py")))["read_report"]
        for row in read()["tests"]:
            if row["outcome"] == "passed":
                passed.add(row["nodeid"])
            elif action == "exhausted" and row["outcome"] == "failed":
                exhausted.add(row["nodeid"])
    elif action == "green":
        passed.update(task["tests"])
    elif action not in ("before", "admit"):
        raise ValueError(action)
    message = check(owner, int(version), task["tests"],
                    [files[d] for d in task.get("depends_on", [])],
                    passed=passed, exhausted=exhausted)
    if message:
        print(message)
    elif action == "admit":
        print(json.dumps(receipt))


if __name__ == "__main__":
    main()
