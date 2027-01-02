#!/usr/bin/env python3
"""code_surface.py — what a source file offers and what it wires (D-236).

Two views of one file, for the coder prompt:

  interface <file>   what OTHER files may use: exported names and call
                     shapes (JS), top-level signatures (Python), element ids
                     and data-* values (HTML). Pasted for the files a task
                     depends on, so the coder calls them as they really are.
  keep <file>        what THIS file defines and wires: functions, classes,
                     event-listener registrations, action cases. Pasted in
                     edit mode as "keep every one of these unless the brief
                     says otherwise".

Everything M2 stopped most often at the seams between files: `app.js`
called `moveDayToPast`, which `store.js` did not export; `rows.js` and
`app.js` disagreed on `data-action` values. A later step also dropped
earlier wiring from `app.js`. The coder had only its brief and its own file.

Read-only and best-effort: an unparseable file yields nothing (the prompt
simply lacks the hint), never an error that blocks a task.

A third view is evidence for a gate, not a hint (D-238):

  exports <file>     the exact names a JavaScript or Python module exports,
                     one per line ("default" for a default export, "*" for
                     an unresolved star re-export). Exit 3 when the file cannot be read
                     or parsed, so the module gate can say so instead of
                     reporting every contracted name missing.

A fourth view is of the contracts, not of a file (D-312):

  shapes <file> <contracts.json>   brief on stdin: the fields of every
                     contracts.schemas entry the brief for <file> uses.

A fifth view is evidence for a diagnosis (D-332):

  work <file>        what this milestone's coder wrote: the lines added (+) or
                     removed (-) since the last [success] commit, with the
                     lines around them and their numbers.
"""

from __future__ import annotations

import ast
import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

JS_SUFFIXES = (".js", ".mjs")


def _py_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    args = ast.unparse(node.args)
    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({args}){ret}"


def py_interface(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                out.append(_py_signature(node))
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            # D-307: a class without its fields left the caller to guess them.
            marks = [f"@{ast.unparse(d)}" for d in node.decorator_list]
            bases = ", ".join(ast.unparse(b) for b in [*node.bases, *node.keywords])
            out.append(" ".join([*marks, f"class {node.name}"]) + (f"({bases})" if bases else ""))
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and not ast.unparse(item.target).startswith("_"):
                    out.append("    " + ast.unparse(item)[:120])
                elif isinstance(item, ast.Assign) and not ast.unparse(item.targets[0]).startswith("_"):
                    out.append("    " + ast.unparse(item)[:80])
                if (isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and (not item.name.startswith("_") or item.name == "__init__")):
                    out.append("    " + _py_signature(item))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.isupper() and target.id[0] != "_":
                    out.append(f"{target.id} = {ast.unparse(node.value)[:80]}")
    return out


def py_keep(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(f"function {node.name}")
        elif isinstance(node, ast.ClassDef):
            out.append(f"class {node.name}")
    return out


def js_interface(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("export"):
            continue
        s = s.split("{", 1)[0].rstrip() if re.match(
            r"export\s+(default\s+)?(async\s+)?(function|class)\b", s) else s
        s = re.sub(r"\s*=\s*(?!>).*$", "", s) if re.match(
            r"export\s+(const|let|var)\b", s) and "=>" not in s else s
        out.append(s.rstrip(";").rstrip())
    return out


_JS_FUNCTION = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)")
_JS_ARROW = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>")
_JS_CLASS = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)")
_JS_LISTENER = re.compile(r"([A-Za-z_$][\w$.\[\]\"']*)\.addEventListener\(\s*[\"'`]([\w:-]+)[\"'`]")
_JS_CASE = re.compile(r"\bcase\s+[\"'`]([^\"'`]+)[\"'`]\s*:")


def js_keep(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        for pattern, kind in ((_JS_FUNCTION, "function"), (_JS_ARROW, "function"),
                              (_JS_CLASS, "class")):
            m = pattern.match(line)
            if m:
                out.append(f"{kind} {m.group(1)}")
                break
        for target, event in _JS_LISTENER.findall(line):
            out.append(f"listener {target} {event}")
        for label in _JS_CASE.findall(line):
            out.append(f"case \"{label}\"")
    return list(dict.fromkeys(out))


_HTML_ID = re.compile(r"\bid\s*=\s*[\"']([^\"']+)[\"']")
_HTML_DATA = re.compile(r"\b(data-[\w-]+)\s*=\s*[\"']([^\"']+)[\"']")


def html_interface(text: str) -> list[str]:
    out = [f"#{i}" for i in _HTML_ID.findall(text)]
    out += [f"[{name}=\"{value}\"]" for name, value in _HTML_DATA.findall(text)]
    return list(dict.fromkeys(out))


def surface(kind: str, path: Path) -> list[str]:
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return []
    suffix = path.suffix
    if suffix == ".py":
        return py_interface(text) if kind == "interface" else py_keep(text)
    if suffix in JS_SUFFIXES:
        return js_interface(text) if kind == "interface" else js_keep(text)
    if suffix in (".html", ".htm"):
        return html_interface(text)
    return []


# --- D-238: exact exported names, for the module gate --------------------
# The views above are hints for a prompt; this one is evidence for a gate,
# so it reports what it cannot read (None) instead of an empty list, and
# names a star re-export "*" rather than guessing what it carries.

# Consume literals and comments together so comment delimiters inside a
# string cannot hide code and example exports in prose cannot satisfy a pin.
_JS_NON_CODE = re.compile(
    r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`""",
    re.DOTALL,
)
_JS_EXPORT_DECL = re.compile(
    r"(?:^|(?<=[;}]))\s*export\s+(?:async\s+)?(?:function\s*\*?|class)\s*([A-Za-z_$][\w$]*)",
    re.MULTILINE)
_JS_EXPORT_VARS_HEAD = re.compile(
    r"(?:^|(?<=[;}]))\s*export\s+(const|let|var)\s+",
    re.MULTILINE)
_JS_EXPORT_LIST = re.compile(r"\bexport\s*\{([^}]*)\}", re.DOTALL)
_JS_EXPORT_DEFAULT = re.compile(r"(?:^|(?<=[;}]))\s*export\s+default\b", re.MULTILINE)
_JS_EXPORT_STAR = re.compile(r"(?:^|(?<=[;}]))\s*export\s*\*\s*from\b", re.MULTILINE)

_JS_BRACKET_PAIRS = {"(": ")", "[": "]", "{": "}"}
_JS_BRACKET_CLOSERS = frozenset(_JS_BRACKET_PAIRS.values())
_JS_LINE_CONTINUATORS = frozenset(",=?:+-*/%&|^!~<>.")
_JS_NEXT_CONTINUATORS = frozenset(",=.?:")


def _js_declarator_names(decls: str, kind: str = "var") -> list[str]:
    """`a = 1, b = f(x, y)` -> [a, b]: validate and split on commas outside brackets."""
    names: list[str] = []
    stack: list[str] = []
    segments: list[str] = []
    start = 0
    for i, ch in enumerate(decls):
        if ch in _JS_BRACKET_PAIRS:
            stack.append(_JS_BRACKET_PAIRS[ch])
        elif ch in _JS_BRACKET_CLOSERS:
            if not stack or stack[-1] != ch:
                return []
            stack.pop()
        elif ch == "," and not stack:
            segments.append(decls[start:i])
            start = i + 1
    if stack:
        return []
    segments.append(decls[start:])
    for seg in segments:
        m = re.match(r"^\s*([A-Za-z_$][\w$]*)\s*(?:=(.*))?$", seg, re.DOTALL)
        if not m:
            return []
        name, rhs = m.group(1), m.group(2)
        if kind == "const" and (rhs is None or not rhs.strip()):
            return []
        if rhs is not None and not rhs.strip():
            return []
        names.append(name)
    return names


def _js_scan_var_export(text: str, start: int, kind: str) -> list[str]:
    """Scan an `export const|let|var` declaration across lines with balanced brackets."""
    stack: list[str] = []
    last_non_ws = ""
    prev_non_ws = ""
    end = len(text)
    i = start
    while i < len(text):
        ch = text[i]
        if ch in _JS_BRACKET_PAIRS:
            stack.append(_JS_BRACKET_PAIRS[ch])
        elif ch in _JS_BRACKET_CLOSERS:
            if not stack or stack[-1] != ch:
                return []
            stack.pop()
        elif ch == ";" and not stack:
            end = i
            break
        elif ch == "\n" and not stack:
            j = i + 1
            while j < len(text) and text[j].isspace():
                j += 1
            next_ch = text[j] if j < len(text) else ""
            continues = (
                last_non_ws in _JS_LINE_CONTINUATORS
                or (prev_non_ws + last_non_ws) == "=>"
                or next_ch in _JS_NEXT_CONTINUATORS
            )
            if not continues:
                end = i
                break
        if not ch.isspace():
            prev_non_ws, last_non_ws = last_non_ws, ch
        i += 1
    if stack:
        return []
    return _js_declarator_names(text[start:end], kind=kind)


def _mask_js_non_code(m: re.Match[str]) -> str:
    s = m.group(0)
    if s[0] in "\"'`":
        return " _ "
    return "\n" * s.count("\n") or " "


def js_export_names(text: str) -> list[str]:
    text = _JS_NON_CODE.sub(_mask_js_non_code, text)
    names = set(_JS_EXPORT_DECL.findall(text))
    for m in _JS_EXPORT_VARS_HEAD.finditer(text):
        names.update(_js_scan_var_export(text, m.end(), m.group(1)))
    for body in _JS_EXPORT_LIST.findall(text):
        for item in body.split(","):
            parts = item.split()
            if parts:
                names.add(parts[-1])          # `a as b` exports b
    if _JS_EXPORT_DEFAULT.search(text):
        names.add("default")
    if _JS_EXPORT_STAR.search(text):
        names.add("*")
    return sorted(names)


def _py_bound_names(stmts: list[ast.stmt]) -> set[str]:
    names: set[str] = set()
    for node in stmts:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name):
                names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name != "*":
                    names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.If):
            if isinstance(node.test, ast.Constant):
                names |= _py_bound_names(node.body if node.test.value else node.orelse)
            else:
                names |= _py_bound_names(node.body) & _py_bound_names(node.orelse)
        elif isinstance(node, ast.Try):
            provided = _py_bound_names(node.body) | _py_bound_names(node.orelse)
            for handler in node.handlers:
                provided &= _py_bound_names(handler.body)
            names |= provided | _py_bound_names(node.finalbody)
        elif isinstance(node, ast.Delete):
            names.difference_update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def py_export_names(text: str) -> list[str] | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    bound = _py_bound_names(tree.body)
    for node in reversed(tree.body):
        if (isinstance(node, (ast.Assign, ast.AnnAssign))
                and any(isinstance(t, ast.Name) and t.id == "__all__"
                        for t in (node.targets if isinstance(node, ast.Assign) else [node.target]))):
            try:
                declared = ast.literal_eval(node.value)
            except (TypeError, ValueError):
                return None
            if not isinstance(declared, (list, tuple)) or not all(
                    isinstance(n, str) for n in declared):
                return None
            # __all__ restricts visibility. It does not create a binding.
            return sorted(bound.intersection(declared))
    return sorted(n for n in bound if not n.startswith("_"))


def _js_file_exports(path: Path, text: str, visiting: set[Path]) -> dict[str, Path]:
    """Follow local export-star edges without evaluating any app code."""
    direct = dict.fromkeys(js_export_names(text), path)
    if "*" not in direct:
        return direct
    del direct["*"]
    # Keep offsets so a real declaration can be paired with its quoted
    # target without interpreting a comment or example string as code.
    masked = _JS_NON_CODE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    inherited: dict[str, Path] = {}
    ambiguous: set[str] = set()
    for match in _JS_EXPORT_STAR.finditer(masked):
        target = re.match(r"""\s*(["'])(\.{1,2}/[^'"\n]+)\1""", text[match.end():])
        if not target:
            direct["*"] = path
            continue
        try:
            child = (path.parent / target[2]).resolve()
            if (not child.is_relative_to(Path.cwd()) or child.suffix not in JS_SUFFIXES
                    or not child.is_file()):
                direct["*"] = path
                continue
            if child in visiting:
                continue
            names = _js_file_exports(child, child.read_text(), visiting | {child})
        except (OSError, UnicodeError, RuntimeError, ValueError):
            direct["*"] = path
            continue
        # ES modules omit default and conflicting star names. An explicit
        # local export always wins, even if stars also export that name.
        for name, origin in names.items():
            if name == "default":
                continue
            if name != "*" and inherited.setdefault(name, origin) != origin:
                ambiguous.add(name)
            inherited[name] = origin
    return {n: src for n, src in inherited.items() if n not in ambiguous} | direct


def export_names(path: Path) -> list[str] | None:
    """The names a module exports, or None when it cannot be read."""
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return None
    if path.suffix == ".py":
        return py_export_names(text)
    if path.suffix in JS_SUFFIXES:
        return sorted(_js_file_exports(path, text, {path.resolve()}))
    return None


# --- D-312: the data shapes a brief uses ----------------------------------
# A shape under the wrong name misleads more than none, so an ordinary word
# (`answer`) counts only where the brief uses it as data of that shape.

def _words(name: str) -> tuple[str, ...]:
    return tuple(w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name))


def _uses_shape(name: str, fields: dict, brief: str, code: str) -> bool:
    exact = rf"(?<![\w-]){re.escape(name)}(?![\w-])"
    words = _words(name)
    if re.search(exact, code) or (len(words) > 1 and re.search(exact, brief)):
        return True
    if len(words) > 1:                    # ThreadSnapshot: thread_snapshot, threadSnapshot
        return any(_words(token) == words for token in re.findall(r"(?<![\w-])[A-Za-z][\w-]*", code))
    word = re.escape(name.lower())
    # What the brief reads from a variable of that name: x["day"], x.day, not
    # x.strip() and not the file x.html.
    read = {a or b for a, b in re.findall(
        rf"""(?<![\w.\-"'/]){word}(?:\[["'](\w+)["']\]|"""
        r"""\??\.(?!(?:html?|css|m?js|py|json|md)\b)([A-Za-z]\w*)\b(?!\())""", code)}
    if read - fields.keys():
        return False                      # another object with the same name
    return bool(read or re.search(rf"/{word}(?![\w/.-])", code)
                or re.search(rf"[(,]\s*{word}:\s*(?:dict|Mapping|object|Any)\b", code))


def _speaks_of(name: str, fields: dict, brief: str) -> bool:
    """Plain words for a shape: its name in words ("chat request", "sources" for
    SSESources), and one of its fields. A name of one ordinary word is not enough."""
    words = [word for word in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)]
    said = [word.lower() for word in words if not (len(word) > 1 and word.isupper())]
    if len(words) < 2 or not said:
        return False
    text = brief.lower()
    return bool(re.search(rf"\b{r'[ _-]'.join(map(re.escape, said))}\b", text)) and any(
        re.search(rf"\b{re.escape(field.lower())}\b", text) for field in fields if field.lower() not in said)


def brief_shapes(file: str, brief: str, contracts: dict, changed: frozenset[str] = frozenset()) -> list[tuple[str, dict]]:
    """(name, fields) of each shape the brief uses, then of those they refer to.

    `changed` holds the contract ids this milestone changed. Such a shape comes
    along when it is this file's own, or when the brief speaks of it in plain
    words (D-331): its new field is what the build is about."""
    from instruction_checks import brief_code

    if Path(file).suffix in (".css", ".html", ".htm"):
        return []
    known = {entry["id"].split(":", 1)[-1]: entry["fields"]
             for entry in contracts.get("schemas") or []
             if isinstance(entry, dict) and isinstance(entry.get("id"), str)
             and entry.get("fields") and isinstance(entry["fields"], dict)}
    code = brief_code(brief)
    own = {entry["id"].split(":", 1)[-1] for entry in contracts.get("schemas") or []
           if isinstance(entry, dict) and entry.get("id") in changed and entry.get("file") == file}
    new = {i.split(":", 1)[-1] for i in changed if i.startswith("schema:")}
    found = [name for name, fields in known.items()
             if name in own or _uses_shape(name, fields, brief, code)
             or (name in new and _speaks_of(name, fields, brief))]
    for name in found:                    # grows while it is read
        types = " ".join(map(str, known[name].values()))
        found += [other for other in known if other not in found
                  and re.search(rf"\b{re.escape(other)}\b", types)]
    return [(name, known[name]) for name in found]


# --- D-314: the modules a brief uses without depending on them -------------

def brief_modules(file: str, brief: str, contracts: dict) -> list[str]:
    """Python modules on disk the brief for <file> uses, sorted.

    Used means: in code, a name only that module exports, in the contracts and
    in the module as it is now (D-311's rule), or the module's own import path
    (`src.repos`). A name the file or its brief defines itself is not a use."""
    from instruction_checks import brief_code, exported_names, foreign_names

    if not file.endswith(".py"):
        return []
    code = brief_code(brief)
    try:
        own = Path(file).read_text()
    except (OSError, UnicodeDecodeError):
        own = ""
    defined = set(re.findall(r"^\s*(?:class|def|async def)\s+(\w+)", own, re.M)
                  + re.findall(r"\b(?:class|def)\s+(\w+)", code))
    found = {home for name, home in foreign_names(file, brief, exported_names(contracts)).items()
             if home.endswith(".py") and name not in defined
             and name in (export_names(Path(home)) or [])}
    for dotted in re.findall(r"(?<![\w./])[A-Za-z_]\w*(?:\.\w+)+", code):
        parts = dotted.split(".")
        if parts[0] != Path(file).parts[0]:
            continue                      # not this source tree: a test, a library
        while len(parts) > 1 and not Path(*parts).with_suffix(".py").is_file():
            parts.pop()                   # src.repos.Commit: the module is src.repos
        if len(parts) > 1:
            found.add(Path(*parts).with_suffix(".py").as_posix())
    return sorted(found - {file})


def _print_shapes(file: str, contracts_path: str) -> int:
    try:
        contracts = json.loads(Path(contracts_path).read_text())
    except (OSError, ValueError):
        print(f"code_surface: cannot read {contracts_path}", file=sys.stderr)
        return 3
    changed: set[str] = set()
    for delta in os.environ.get("SWBP_ACTIVE_DELTA_FILES", "").splitlines():
        try:
            changed.update(json.loads(Path(delta).read_text()).get("changed_contract_ids") or [])
        except (OSError, ValueError):
            print(f"code_surface: cannot read {delta}", file=sys.stderr)
            return 3
    for name, fields in brief_shapes(file, sys.stdin.read(), contracts, frozenset(changed)):
        print("\n".join([name, *(f"    {field}: {kind}" for field, kind in fields.items())]))
    return 0


# --- D-332: what the coder wrote, for the diagnosis -------------------------

def _work_lines(old: list[str], new: list[str], around: int) -> list[str]:
    rows: list[tuple[bool, str]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            rows += [(False, f"  {n + 1:4}| {new[n]}") for n in range(j1, j2)]
        else:
            rows += [(True, f"-     | {line}") for line in old[i1:i2]]
            rows += [(True, f"+ {n + 1:4}| {new[n]}") for n in range(j1, j2)]
    near = {n + step for n, (changed, _) in enumerate(rows) if changed for step in range(-around, around + 1)}
    out, last = [], -1
    for n, (_, line) in enumerate(rows):
        if n in near:
            if n > last + 1:
                out.append("  ...")
            out.append(line)
            last = n
    return out


def coder_work(path: Path) -> str:
    """The coder's lines, within SWBP_CONSULT_CODE_CHARS (default 24000)."""
    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], capture_output=True, text=True)
        return done.stdout if done.returncode == 0 else ""

    base = git("log", "-1", "--format=%H", r"--grep=^\[success\] spec v").strip()
    old = git("show", f"{base}:{path.as_posix()}") if base else ""
    new = path.read_text(errors="replace")
    limit = int(os.environ.get("SWBP_CONSULT_CODE_CHARS", "24000"))
    text = ""
    for around in (12, 3, 0):
        text = "\n".join(_work_lines(old.splitlines(), new.splitlines(), around))
        if len(text) <= limit:
            return text
    return text[:limit].rsplit("\n", 1)[0] + "\n(cut here: the rest does not fit)"


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "shapes":
        return _print_shapes(argv[1], argv[2])
    if len(argv) == 2 and argv[0] == "exports":
        names = export_names(Path(argv[1]))
        if names is None:
            print(f"code_surface: cannot read the exports of {argv[1]}",
                  file=sys.stderr)
            return 3
        print("\n".join(names))
        return 0
    if len(argv) == 2 and argv[0] == "work":
        if Path(argv[1]).is_file():
            print(coder_work(Path(argv[1])))
        return 0
    if len(argv) != 2 or argv[0] not in ("interface", "keep"):
        print("usage: code_surface.py <interface|keep|exports|work> <file> | shapes <file> <contracts.json>",
              file=sys.stderr)
        return 2
    print("\n".join(surface(argv[0], Path(argv[1]))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
