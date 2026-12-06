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
"""

from __future__ import annotations

import ast
import re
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
            out.append(f"class {node.name}")
            for item in node.body:
                if (isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and (not item.name.startswith("_") or item.name == "__init__")):
                    out.append("    " + _py_signature(item))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.isupper():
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


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("interface", "keep"):
        print("usage: code_surface.py <interface|keep> <file>", file=sys.stderr)
        return 2
    print("\n".join(surface(argv[0], Path(argv[1]))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
