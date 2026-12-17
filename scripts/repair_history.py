"""D-254: remember exhausted acceptance repairs in one live milestone.

Only orchestrator-owned state survives refreezes. Never copy raw error text,
source, or report paths into the ledger. Task numbers can change on replan.
"""
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile

STATE = Path(".pipeline-state/repair-history.json")
APPROVED = Path("scripts/.approved")


def directive(owner, kind):
    path = APPROVED / "ERD-DELTA.md"
    if not path.exists():
        return ""
    prefix = f"Repair {kind} for `{owner}`:"
    values = [line.strip()[len(prefix):].strip() for line in path.read_text().splitlines()
              if line.strip().startswith(prefix)]
    if len(values) > 1 or (values and not values[0]):
        raise ValueError(f"expected one nonempty {kind} for {owner}")
    return values[0] if values else ""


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


def load():
    if STATE.is_symlink() or STATE.parent.is_symlink():
        raise ValueError("unsafe repair history")
    if not STATE.exists():
        return {}
    data = json.loads(STATE.read_text())
    if not isinstance(data, dict):
        raise ValueError("invalid repair history")
    return data


def save(data):
    if not data:
        STATE.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE.parent, delete=False) as f:
        json.dump(data, f, sort_keys=True)
    os.replace(f.name, STATE)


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


def main():
    action, owner, version, *args = sys.argv[1:]
    if action == "render":
        print(instructions(owner), end="")
        return
    if action == "verify":
        verify_prompt(owner, args[0], sys.stdin.buffer.read())
        return
    if action == "prefetch":
        sys.exit(int(any(len(row["versions"]) >= 2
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
    elif action != "before":
        raise ValueError(action)
    message = check(owner, int(version), task["tests"],
                    [files[d] for d in task.get("depends_on", [])],
                    passed=passed, exhausted=exhausted)
    if message:
        print(message)


if __name__ == "__main__":
    main()
