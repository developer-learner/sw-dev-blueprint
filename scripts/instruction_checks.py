"""D-270..D-272: find instructions the build would drop, before it starts.

The pipeline reads three hand-written forms out of an ERD-DELTA: coder briefs,
dependency statements and repair notes. Text that misses a form by one
character used to be skipped without a word, and the gap surfaced at planning
or halfway through a build. Each check here names the line and the accepted
form. All of them are pure functions of the staged text, the merged contracts
and the tree, with sorted output, so one input always gives one answer.

`errors` are instructions that provably cannot arrive as written. `warnings`
are suspicions the text alone cannot settle. validate-plan.py owns the
parsers and calls in through `--check-instructions`; nothing here re-parses a
form with rules of its own.
"""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
import re

BRIEF_HEADING = "## Coder briefs (verbatim)"
BRIEF_FORM = "`### T<n> — <one file> (<label>)`"
_BRIEF_SECTION = re.compile(r"^##\s+Coder briefs \(verbatim\)\s*$")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s*(\S.*?)\s*$")
_FENCE = re.compile(r"^\s{0,3}(?:```|~~~)")
# Headings that can only have been meant as the brief section.
_BRIEF_TITLE = re.compile(
    r"^(?:briefs|(?:(?:verbatim|task|coding|implementation|coder(?:'s)?)\s+)+briefs?)\b"
    r"(?:\s*[(\[—–:-].*)?$", re.I)
_TASK_TITLE = re.compile(r"^(?:T|Task\s*)\d+\b", re.I)
_PATH = r"[\w.-]+(?:/[\w.-]+)+|[\w-]+\.(?:py|m?js|css|html|swift|sql|json|webmanifest)\b"
_TASK_WITH_FILE = re.compile(rf"^(?:T|Task\s*)\d+\b\W.*(?:{_PATH})", re.I)

_DAG_TITLE = re.compile(r"\bDAG\b|\bdependenc|\btask (?:dependency )?order\b", re.I)
_REF = rf"(?:T\d+\b|`[^`\n]+`|(?:{_PATH}))"
_LOST_DEPENDS = re.compile(rf"{_REF}[^\n]*?\bdepends?\s+on\s+[*_]*{_REF}", re.I)
_LOST_ARROW = re.compile(rf"{_REF}[^\n]*?(?:->|=>|→|⇒|<-|←)\s*[*_]*{_REF}", re.I)
_LOST_ORDER = re.compile(r"\btask order\b[^\n]*\bT\d+\b[^\n]*(?:->|=>|→|⇒|,|\bthen\b)[^\n]*\bT\d+", re.I)


def _line(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _headings(text: str) -> list[tuple[int, int, str, bool]]:
    """(line, level, title, inside a code fence) for every heading-like line."""
    out, fenced = [], False
    for number, line in enumerate(text.splitlines(), 1):
        if _FENCE.match(line):
            fenced = not fenced
        elif (m := _HEADING.match(line)):
            out.append((number, len(m.group(1)), m.group(2), fenced))
    return out


def brief_errors(text: str, brief_re: re.Pattern[str], inventory: Iterable[str],
                 no_edit: Iterable[str] = ()) -> list[str]:
    """Briefs that would not reach the coder word for word (items 15 and 17)."""
    lines = text.splitlines()
    start = next((n for n, line in enumerate(lines, 1)
                  if _BRIEF_SECTION.match(line)), None)
    errors: list[str] = []
    seen: dict[str, int] = {}
    inventory, no_edit = set(inventory), set(no_edit)
    in_section = False      # between the section heading and the next ## one
    block: str | None = None
    headings = _headings(text)
    for index, (number, level, title, fenced) in enumerate(headings):
        raw = lines[number - 1]
        where = f"line {number}: `{raw.strip()}`"
        cuts = re.match(r"^#{2,3}\s", raw) is not None
        parsed = brief_re.match(raw)
        if _BRIEF_SECTION.match(raw):
            in_section, block = True, None
            continue
        if fenced:
            if cuts and block and start is not None and number > start:
                errors.append(f"{where} is inside a code sample but ends the brief for "
                              f"{block} there; indent it or drop the leading #s")
                block = None
            continue
        if parsed and start is not None and number > start:
            block = parsed.group(2)
            if block in seen:
                errors.append(f"{where} is a second brief for {block} (first at line "
                              f"{seen[block]}); only the last one would be used, so merge them")
            seen[block] = number
            end = headings[index + 1][0] - 1 if index + 1 < len(headings) else len(lines)
            if block not in no_edit and not "".join(lines[number:end]).strip() \
                    and (index + 1 == len(headings) or headings[index + 1][1] <= 3):
                errors.append(f"{where} has no text under it, so {block} has no brief")
            if inventory and block not in inventory:
                errors.append(f"{where} briefs {block}, which is not in this milestone's "
                              "files, so no task would receive it; add the file to "
                              "contracts.files or fix the path")
            continue
        if parsed or _TASK_WITH_FILE.match(title) or (in_section and _TASK_TITLE.match(title)):
            if start is None or number < start:
                errors.append(f"{where} is a coder brief outside `{BRIEF_HEADING}`, so it "
                              "would be ignored; put that exact heading above the briefs")
            else:
                errors.append(f"{where} is not a readable brief heading, so its text would "
                              f"be ignored; write {BRIEF_FORM}, one file per block")
            block = None
            continue
        if start is None and level > 1 and _BRIEF_TITLE.match(title):
            errors.append(f"{where} is not the brief heading the builder reads, so briefs "
                          f"under it would be ignored; write `{BRIEF_HEADING}`")
            continue
        if level == 2:
            in_section, block = False, None
        elif in_section and cuts:
            errors.append(f"{where} is not a brief heading, so the text under it would be "
                          f"ignored; use `####` inside a brief, or {BRIEF_FORM}")
            block = None
    return errors


def _blank(text: str, spans: Iterable[tuple[int, int]]) -> str:
    for a, b in spans:
        text = text[:a] + re.sub(r"[^\n]", " ", text[a:b]) + text[b:]
    return text


def dag_errors(text: str, briefs: dict[str, tuple[str, str]],
               edges: dict[str, list[str]], read_spans: Iterable[tuple[int, int]],
               unplaced: Iterable[str], inventory: Iterable[str]) -> list[str]:
    """Dependency statements the planner cannot read or resolve (item 17).

    `read_spans` are the parts of `text` the planner's own parser consumed, so
    whatever still looks like a dependency afterwards is one it dropped.
    `unplaced` are the Task-order steps it could not match to one file."""
    errors: list[str] = []
    body = _blank(text, read_spans)
    for _, brief in briefs.values():        # brief prose is not a statement
        if (at := body.find(brief)) >= 0:
            body = _blank(body, [(at, at + len(brief))])
    in_dag = False
    for number, line in enumerate(body.splitlines(), 1):
        if (m := _HEADING.match(line)):
            if len(m.group(1)) <= 3:
                in_dag = m.group(1) != "#" and _DAG_TITLE.search(m.group(2)) is not None
            continue
        lost = _LOST_ORDER.search(line) or (
            in_dag and (_LOST_DEPENDS.search(line) or _LOST_ARROW.search(line)))
        if lost and not _already_stated(line, briefs, edges):
            errors.append(
                f"line {number}: `{text.splitlines()[number - 1].strip()}` is not a readable "
                "dependency, so it would be ignored; write `` `a` depends on `b`, `c` `` with "
                "file paths, or `Task order: T1 (a) -> T2 (b)`")
    if briefs:
        for tid in sorted(set(unplaced)):
            errors.append(f"Task order uses {tid}, which matches no single brief here, so "
                          "its place in the order would be ignored; write the step as "
                          f"`{tid} (src/path/to/file)`")
    known = set(inventory)
    if briefs and known:
        for file in sorted({f for f, deps in edges.items() for f in (f, *deps)} - known):
            errors.append(f"a dependency names {file}, which is not in this milestone's "
                          "files; no task can carry it")
    if (loop := _cycle(edges)):
        errors.append("the dependencies form a loop: " + " -> ".join(loop))
    return errors


def _already_stated(line: str, briefs: dict[str, tuple[str, str]],
                    edges: dict[str, list[str]]) -> bool:
    """True when every pair a prose line relates is an edge the planner has."""
    halves = re.split(r"\bdepends?\s+on\b|->|=>|→|⇒|<-|←", line, maxsplit=1, flags=re.I)
    if len(halves) != 2:
        return False
    files = {tid: file for file, (tid, _) in briefs.items()}

    def named(half: str) -> set[str]:
        refs = re.findall(rf"T\d+\b|{_PATH}", re.sub(r"\([^)]*\)", "", half))
        return {files.get(ref, ref) for ref in refs}

    left, right = map(named, halves)
    return bool(left and right) and all(
        any(b in edges.get(a, ()) or a in edges.get(b, ()) for a in left) for b in right)


def _cycle(edges: dict[str, list[str]]) -> list[str]:
    done: set[str] = set()

    def walk(node: str, path: list[str]) -> list[str]:
        if node in path:
            return path[path.index(node):] + [node]
        if node in done:
            return []
        for dep in sorted(set(edges.get(node, ()))):
            if (found := walk(dep, [*path, node])):
                return found
        done.add(node)
        return []

    for start in sorted(edges):
        if (found := walk(start, [])):
            return found
    return []


# --- Item 13: names shared between parts ------------------------------------

_TESTID_REF = re.compile(
    r"""data-testid(?:\s*=\s*\\?["'`]?|\s+["'`])([A-Za-z][\w-]*)"""
    r"""|data-testid`?\s+([A-Za-z]\w*-[\w-]+)"""
    r"""|(?:get_by_test_id|getByTestId)\(\s*\\?["'`]([A-Za-z][\w-]*)""")
_CREATE = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)[\"`\]]?\s*\(", re.I)
_ALTER = re.compile(
    r"\bALTER\s+TABLE\s+[\"`\[]?(\w+)[\"`\]]?\s+ADD\s+(?:COLUMN\s+)?([\w/]+)", re.I)
_INSERT = re.compile(
    r"\bINSERT\s+(?:OR\s+\w+\s+)?INTO\s+[\"`\[]?(\w+)[\"`\]]?\s*\(([\w\s,\"`]+)\)"
    r"(\s*VALUES\s*\()?", re.I)
_UPDATE = re.compile(r"\bUPDATE\s+[\"`\[]?(\w+)[\"`\]]?\s+SET\s+(\w+)\s*=", re.I)
_SELECT = re.compile(
    r"\bSELECT\s+((?:\w+)(?:\s*,\s*\w+)*)\s+FROM\s+[\"`\[]?(\w+)[\"`\]]?", re.I)
_NOT_COLUMNS = {"primary", "unique", "check", "foreign", "constraint", "key"}


def _split_args(text: str, start: int) -> list[str] | None:
    """Top-level comma parts of a parenthesised list starting after its `(`."""
    depth, quote, parts, current = 0, "", [], ""
    for ch in text[start:start + 8000]:
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                return [p.strip() for p in [*parts, current]]
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(current)
            current = ""
            continue
        current += ch
    return None


def declared_columns(sources: Iterable[str], schemas: object = ()) -> dict[str, set[str]]:
    """{table: columns} from every CREATE/ALTER TABLE in `sources`, joined with
    contracts.schemas entries that name a `table`. A union on purpose: a column
    any declaration knows is never reported."""
    tables: dict[str, set[str]] = {}
    altered: list[tuple[str, str]] = []
    for text in sources:
        for m in _CREATE.finditer(text):
            parts = _split_args(text, m.end())
            if parts is None:
                continue
            names = {w.group(0).lower() for p in parts
                     if (w := re.match(r"\w+", p.lstrip("\"`[")))}
            tables.setdefault(m.group(1).lower(), set()).update(names - _NOT_COLUMNS)
        altered += [(m.group(1).lower(), c) for m in _ALTER.finditer(text)
                    for c in m.group(2).lower().split("/")]
    for entry in schemas if isinstance(schemas, list) else []:
        if (isinstance(entry, dict) and isinstance(entry.get("table"), str)
                and isinstance(entry.get("fields"), dict)):
            tables.setdefault(entry["table"].lower(), set()).update(
                name.lower() for name in entry["fields"])
    for table, column in altered:
        if table in tables:
            tables[table].add(column)
    return tables


def column_errors(briefs: dict[str, tuple[str, str]],
                  tables: dict[str, set[str]]) -> list[str]:
    """SQL in a brief that names a column its table does not have, or that
    lists more or fewer values than columns. An undeclared table is no signal."""
    errors = []
    for file, (tid, brief) in sorted(briefs.items()):
        used: list[tuple[str, str]] = []
        for m in _INSERT.finditer(brief):
            columns = [c.strip(" \n\"`") for c in m.group(2).split(",")]
            used += [(m.group(1), c) for c in columns]
            values = _split_args(brief, m.end()) if m.group(3) else None
            # A templated list (`{marks}`, `...`) has no count to compare.
            if values is not None and not re.search(r"[{*…]|\.\.\.", " ".join(values)) \
                    and len(values) != len(columns):
                errors.append(f"brief {tid} — {file}: INSERT INTO {m.group(1)} lists "
                              f"{len(columns)} columns but {len(values)} values")
        used += [(m.group(1), m.group(2)) for m in _UPDATE.finditer(brief)]
        used += [(m.group(2), c.strip()) for m in _SELECT.finditer(brief)
                 for c in m.group(1).split(",")]
        for table, column in sorted(set(used)):
            known = tables.get(table.lower())
            if known and column and column.lower() not in known | {"rowid"} \
                    and not column.isdigit():
                errors.append(f"brief {tid} — {file}: table {table} has no column "
                              f"`{column}` (declared: {', '.join(sorted(known))})")
    return errors


def _squash(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def testid_findings(briefs: dict[str, tuple[str, str]], locked: Iterable[str],
                    in_source: Iterable[str]) -> tuple[list[str], list[str]]:
    """Test ids a brief hands the coder that contracts.ui does not lock.

    An error when the id is a locked one spelled differently: the page and the
    tests would then never meet. Any other id nobody else knows is a warning,
    since a brief may add an element no test looks at."""
    errors, warnings = [], []
    locked = set(locked)
    spelled = {_squash(name): name for name in sorted(locked)}
    known = locked | set(in_source)
    for file, (tid, brief) in sorted(briefs.items()):
        for name in sorted({next(filter(None, m)) for m in _TESTID_REF.findall(brief)} - known):
            where = f"brief {tid} — {file}: test id `{name}`"
            if (match := spelled.get(_squash(name))):
                errors.append(f"{where} is `{match}` in contracts.ui; use one spelling")
            elif locked:
                warnings.append(f"{where} is not in contracts.ui, so no test can find it; "
                                "lock it there or confirm the spelling")
    return errors, warnings


def source_testids(paths: Iterable[Path]) -> set[str]:
    found: set[str] = set()
    for path in paths:
        text = path.read_text(errors="ignore")
        found |= {next(filter(None, m)) for m in _TESTID_REF.findall(text)}
        found |= set(re.findall(r"""(?:testid|testId)["'\]]*\s*[=:,]\s*["'`]([A-Za-z][\w-]*)""", text))
    return found


def exported_names(contracts: dict) -> dict[str, set[str]]:
    """{name: files that export it}, from contracts.entry_points and modules."""
    homes: dict[str, set[str]] = {}
    for entry in contracts.get("entry_points", []):
        if isinstance(entry, str) and entry.count(":") == 1:
            module, name = entry.split(":")
            homes.setdefault(name.split(".")[0], set()).add(module.replace(".", "/") + ".py")
    for file, spec in (contracts.get("modules") or {}).items():
        for name in spec.get("exports", []) if isinstance(spec, dict) else []:
            homes.setdefault(name, set()).add(file)
    return homes


_NAME = re.compile(r"(?<![\w./-])[A-Za-z_]\w*(?:[./]\w+)*(?![\w/])")


def brief_code(brief: str) -> str:
    """The code a brief speaks of: what it marks as code, then, one to a line,
    the names in its plain words that cannot be ordinary words (D-330).

    Such a name is a path or a dotted name, or has an underscore or a capital
    inside. Briefs in plain words mark nothing, and every check that read only
    the marked code went blind on them without saying so."""
    marked = re.findall(r"```.*?```|`[^`\n]+`", brief, re.S)
    plain = re.sub(r"```.*?```|`[^`\n]+`", " ", brief, flags=re.S)
    return "\n".join([*marked, *(
        name for name in _NAME.findall(plain) if re.search(r"[./_]|[a-z][A-Z]", name))])


_PAGE = {".js", ".mjs", ".html", ".htm", ".css"}


def _can_use(file: str, other: str) -> bool:
    """Whether code in one file can use the other directly: the same language,
    or both parts of a page. A page that calls the server is not such a use."""
    pair = {Path(file).suffix, Path(other).suffix}
    return len(pair) == 1 or pair <= _PAGE


def used_files(file: str, brief: str, homes: dict[str, set[str]], others: Iterable[str]) -> dict[str, str]:
    """{file: the word that names it} for each of `others` this brief uses:
    its path, its import path, `module.name` for a name it exports, or a name
    only it exports."""
    code = brief_code(brief)
    names = foreign_names(file, brief, homes)
    found = {}
    for other in sorted(other for other in set(others) - {file} if _can_use(file, other)):
        words = [name for name, home in names.items() if home == other]
        path = re.escape(other)
        if re.search(rf"(?<![\w/]){path}(?![\w/])", brief):
            words.insert(0, other)
        if other.endswith(".py"):
            dotted = other[:-3].replace("/", ".")
            stem = Path(other).stem
            words += re.findall(rf"(?<![\w.]){re.escape(dotted)}(?![\w])", code)
            words += [f"{stem}.{name}" for name in re.findall(rf"(?<![\w.]){re.escape(stem)}\.(\w+)", code)
                      if other in homes.get(name, ())]
        if words:
            found[other] = words[0]
    return found


def missing_links(briefs: dict[str, tuple[str, str]], homes: dict[str, set[str]],
                  depends: dict[str, Iterable[str]]) -> list[str]:
    """D-330: a brief that uses another file of this build must depend on it
    directly, so that file is finished first and the coder is shown its interface."""
    return [
        f"brief {tid} — {file}: uses `{word}`, but its task does not depend on `{other}` "
        f"({briefs[other][0]}); add \"`{file}` depends on `{other}`\""
        for file, (tid, brief) in sorted(briefs.items())
        for other, word in used_files(file, brief, homes, briefs).items()
        if other not in depends.get(file, ())]


def foreign_names(file: str, brief: str, homes: dict[str, set[str]]) -> dict[str, str]:
    """{name: its file} for the names of another module a Python brief uses in code.

    Only names that cannot be ordinary words count: CamelCase or with an
    underscore, exported by one module only."""
    if not file.endswith(".py"):
        return {}
    code = brief_code(brief)
    used = set(re.findall(r"(?<![\w./\"'])[A-Za-z_]\w+(?!\w|\s+[A-Za-z])", code))
    return {name: next(iter(homes[name])) for name in sorted(used & set(homes))
            if len(homes[name]) == 1 and file not in homes[name]
            and (re.search(r"[a-z][A-Z]|\w_\w", name) or re.match(r"[A-Z][a-z]", name))}


def homeless_names(briefs: dict[str, tuple[str, str]], homes: dict[str, set[str]],
                   depends: dict[str, Iterable[str]], source: dict[str, str]) -> list[str]:
    """D-311: names of another module a brief uses without saying where they live.

    The coder sees its brief, its own file and the interfaces of the files it
    depends on. A name from anywhere else it has to guess."""
    errors = []
    for file, (tid, brief) in sorted(briefs.items()):
        for name, home in foreign_names(file, brief, homes).items():
            # Any spelling of the module will do: `src/a/b.py`, `b.py`, `a.b`.
            said = re.search(rf"[./]{re.escape(Path(home).stem)}\b|\b{re.escape(Path(home).name)}", brief)
            if said or home in depends.get(file, ()) \
                    or re.search(rf"\b{re.escape(name)}\b", source.get(file, "")):
                continue
            errors.append(f"brief {tid} — {file}: uses `{name}` but never says it lives in `{home}`, "
                          "and the file does not depend on it, so the coder would have to guess; "
                          "name the file in the brief or add the dependency")
    return errors
