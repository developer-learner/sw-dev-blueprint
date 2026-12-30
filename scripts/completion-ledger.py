#!/usr/bin/env python3
"""Persist and safely restore task completions across successful runs.

The live crash checkpoint remains in gitignored .pipeline-state/. This small,
tracked cache records only successful task definitions and output hashes. A
record is reusable only when both still match byte-for-byte.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import subprocess
import tempfile
from pathlib import Path

DEFAULT_LEDGER = Path(".pipeline-completions.json")
DEFAULT_PLAN = Path("tasks/plan.json")
DEFAULT_TASK_STATE = Path(".pipeline-state/tasks")
SCHEMA_VERSION = 1
MAX_SPECS = 50
SAFE_TASK_ID = re.compile(r"^[A-Za-z0-9_.-]+$")


class LedgerError(ValueError):
    """The ledger or its source state cannot be trusted."""


def task_fingerprint(task):
    return hashlib.sha256(
        json.dumps(task, sort_keys=True).encode()
    ).hexdigest()


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_output_path(raw_path):
    path = Path(raw_path)
    if path.is_absolute() or ".." in path.parts:
        raise LedgerError(f"unsafe task output path: {raw_path}")
    resolved = path.resolve()
    try:
        resolved.relative_to(Path.cwd().resolve())
    except ValueError as exc:
        raise LedgerError(
            f"task output escapes the repository: {raw_path}"
        ) from exc
    if not resolved.is_file():
        raise LedgerError(f"task output is not a file: {raw_path}")
    return resolved


def load_plan(plan_path):
    try:
        plan = json.loads(plan_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise LedgerError(f"cannot read validated plan: {exc}") from exc
    tasks = plan.get("tasks") if isinstance(plan, dict) else None
    if not isinstance(tasks, list):
        raise LedgerError("validated plan tasks is not an array")
    for task in tasks:
        task_id = task.get("id") if isinstance(task, dict) else None
        if not isinstance(task_id, str) or not SAFE_TASK_ID.fullmatch(task_id):
            raise LedgerError(f"unsafe or missing task id: {task_id!r}")
        if not isinstance(task.get("file"), str):
            raise LedgerError(f"task {task_id} has no output file")
    return tasks


def empty_ledger():
    return {"schema_version": SCHEMA_VERSION, "specs": {}}


def validate_record(task_id, record):
    if not isinstance(record, dict):
        raise LedgerError(f"task record {task_id} is not an object")
    for field in ("file", "fingerprint", "file_sha256"):
        if not isinstance(record.get(field), str) or not record[field]:
            raise LedgerError(f"task record {task_id} has invalid {field}")


def load_ledger(ledger_path, missing_ok):
    if not ledger_path.exists():
        if missing_ok:
            return empty_ledger()
        raise LedgerError(f"ledger not found: {ledger_path}")
    try:
        ledger = json.loads(ledger_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise LedgerError(f"cannot read ledger: {exc}") from exc
    if not isinstance(ledger, dict):
        raise LedgerError("ledger root is not an object")
    if ledger.get("schema_version") != SCHEMA_VERSION:
        raise LedgerError(
            f"unsupported ledger schema: {ledger.get('schema_version')!r}"
        )
    specs = ledger.get("specs")
    if not isinstance(specs, dict):
        raise LedgerError("ledger specs is not an object")
    for spec_version, run in specs.items():
        if (
            not isinstance(spec_version, str)
            or not spec_version.isdigit()
            or int(spec_version) < 1
            or str(int(spec_version)) != spec_version
        ):
            raise LedgerError(f"invalid ledger spec version: {spec_version!r}")
        records = run.get("tasks") if isinstance(run, dict) else None
        if not isinstance(records, dict):
            raise LedgerError(f"spec v{spec_version} tasks is not an object")
        for task_id, record in records.items():
            if not SAFE_TASK_ID.fullmatch(task_id):
                raise LedgerError(f"unsafe ledger task id: {task_id!r}")
            validate_record(task_id, record)
    return ledger


def atomic_write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", dir=path.parent, prefix=f".{path.name}.", delete=False
    )
    tmp_path = Path(handle.name)
    try:
        with handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def accepted_digest(state, task):
    """Return the digest only for bytes observed during task acceptance."""
    stamp = state / (task["id"] + ".sha256")
    digest = file_sha256(safe_output_path(task["file"]))
    if stamp.is_file() and stamp.read_text().strip() == digest:
        return digest
    return None


def proven(found: object, digest: str, task: dict) -> dict | None:
    """`found` if it records that the checks of this task accepted these bytes."""
    if (not isinstance(found, dict) or found.get("how") not in ("ran", "reused")
            or found.get("file_sha256") != digest or type(found.get("spec")) is not int
            or type(found.get("tests")) is not int or type(found.get("smoke")) is not bool
            or found["tests"] != len(set(task.get("tests", []))) or not (found["tests"] or found["smoke"])):
        return None
    return {key: found[key] for key in ("file_sha256", "how", "smoke", "spec", "tests")}


def accepted_by(state: Path, task: dict, digest: str) -> dict:
    """What accepted the task's file (D-321). A success needs proof that every
    test of the task ran and passed, or that its smoke check did. Proof is
    written where the checks run, never worked out from the plan (D-325)."""
    try:
        found = proven(json.loads((state / (task["id"] + ".accepted")).read_text()), digest, task)
    except (OSError, ValueError):
        found = None
    if not found:
        raise LedgerError(f"task {task['id']} has no record that its checks ran on this file; refusing success record")
    return found


def reusable(args: argparse.Namespace) -> None:
    """Schedule acceptance again only when both task and output still match.
    --any-entry (D-264) drops the plan-entry match: a re-plan that rewords a
    passing task's brief must not by itself send its file back to the coder.
    It also keeps a task still waiting for its recheck (D-266): the run halted
    first, and the marker is removed before any check that could fail."""
    for task in load_plan(args.plan):
        tid = task["id"]
        state = args.task_state
        try:
            status = (state / f"{tid}.status").read_text().strip()
            waiting = status == "pending" and (state / f"{tid}.recheck").is_file()
            if ((status == "done" or (args.any_entry and waiting))
                    and (args.any_entry
                         or (state / f"{tid}.fp").read_text().strip() == task_fingerprint(task))
                    and accepted_digest(state, task)):
                print(tid)
        except (FileNotFoundError, LedgerError):
            continue


def checkpoint_digests(state: Path) -> tuple[int, dict[str, str]]:
    """Spec version and accepted digest per output file of one checkpoint."""
    spec, plan = state / "spec_version", state / "plan-validated.json"
    if not (spec.is_file() and plan.is_file()) or spec.is_symlink() or plan.is_symlink():
        return 0, {}
    try:
        spec_text = spec.read_text().strip()
        if not spec_text.isdigit() or int(spec_text) < 1:
            return 0, {}
        tasks = load_plan(plan)
    except (OSError, LedgerError, UnicodeDecodeError) as exc:
        print(f"completion-ledger: skipping unreadable checkpoint {state}: {exc}", file=sys.stderr)
        return 0, {}
    accepted = {}
    for task in tasks:
        raw_file = task.get("file", "")
        if not raw_file or Path(raw_file).is_absolute() or ".." in Path(raw_file).parts:
            continue
        stem = state / "tasks" / task["id"]
        status, stamp = stem.with_suffix(".status"), stem.with_suffix(".sha256")
        if not (status.is_file() and stamp.is_file()) or status.is_symlink() or stamp.is_symlink():
            continue
        try:
            value = status.read_text().strip()
            digest = stamp.read_text().strip()
        except (OSError, UnicodeDecodeError):
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        if value == "done" or (value == "pending" and stem.with_suffix(".recheck").is_file()):
            accepted[raw_file] = digest
    return int(spec_text), accepted


def evidence(args: argparse.Namespace) -> None:
    """D-267: `<spec>\\t<task>\\t<sha256>` for each planned file whose current
    bytes were accepted, by the last success or by a checkpoint of the
    unfinished milestone. The caller drops files a later freeze touched."""
    ledger = load_ledger(args.ledger, missing_ok=True)
    success = max((int(version) for version in ledger["specs"]), default=0)
    sources = []
    if success:
        newest: dict[str, str] = {}
        for version in sorted(ledger["specs"], key=int):
            for row in ledger["specs"][version]["tasks"].values():
                newest[row["file"]] = row["file_sha256"]
        sources.append((success, newest))
    for state in args.checkpoint:
        version, accepted = checkpoint_digests(state)
        if success < version <= args.spec_version:
            sources.append((version, accepted))
    for task in load_plan(args.plan):
        try:
            digest = file_sha256(safe_output_path(task["file"]))
        except LedgerError:
            continue
        found = [version for version, accepted in sources
                 if accepted.get(task["file"]) == digest]
        if found:
            print(f"{max(found)}\t{task['id']}\t{digest}")


def restore_rejected(args: argparse.Namespace) -> None:
    """Restore only a committed rejected attempt. The launcher owns the commit."""
    from source_paths import source_parts

    def git(*command: str) -> str:
        return subprocess.check_output(["git", "--literal-pathspecs", *command], text=True).strip()

    tid = args.output
    tasks = [t for t in load_plan(args.plan) if t["id"] == tid]
    if len(tasks) != 1:
        raise LedgerError("expected one rejected task")
    path = tasks[0]["file"]
    source_parts(path)
    state = args.task_state
    base = (state / f"{tid}.lintbase").read_text().strip()
    if (not re.fullmatch(r"[0-9a-f]{40,64}", base)
            or (state / f"{tid}.status").read_text().strip() != "escalated"
            or git("status", "--porcelain", "--untracked-files=no")
            or Path(path).resolve() != Path(path).absolute()
            or file_sha256(safe_output_path(path)) != (state / f"{tid}.lasthash").read_text().strip()):
        raise LedgerError("expected unchanged, committed output of an escalated task")
    git("merge-base", "--is-ancestor", base, "HEAD")
    history = git("log", "--format=%H", base+"..HEAD", "--", path).splitlines()
    if not history:
        raise LedgerError("no rejected commits")
    for sha in history:
        trailers = git("show", "-s", "--format=%(trailers:only)", sha).splitlines()
        if "Swbp-Role: coder" not in trailers or f"Swbp-Task: {tid}" not in trailers:
            raise LedgerError("refusing to overwrite unrelated work")
    if not git("ls-tree", base, "--", path).startswith(("100644 ", "100755 ")):
        raise LedgerError("no regular pre-task file to restore")
    stamp = state / f"{tid}.sha256"
    if stamp.is_file():
        original = subprocess.check_output(["git", "show", f"{base}:{path}"])
        if hashlib.sha256(original).hexdigest() != stamp.read_text().strip():
            raise LedgerError("pre-task revision differs from last acceptance, review the repair")
    git("restore", "--source="+base, "--worktree", "--", path)
    print(path)


def stale(args):
    """Inspect done tasks in one pass. A legacy checkpoint needs verification."""
    for task in load_plan(args.plan):
        status = args.task_state / (task["id"] + ".status")
        if status.is_file() and status.read_text().strip() == "done":
            if not accepted_digest(args.task_state, task):
                print(task["id"])


def record(args):
    tasks = load_plan(args.plan)
    ledger = load_ledger(args.ledger, missing_ok=True)
    records = {}
    for task in tasks:
        task_id = task["id"]
        status_path = args.task_state / f"{task_id}.status"
        fingerprint_path = args.task_state / f"{task_id}.fp"
        status = status_path.read_text().strip() \
            if status_path.is_file() else ""
        if status != "done":
            raise LedgerError(
                f"task {task_id} is not done; refusing success record"
            )
        expected_fingerprint = task_fingerprint(task)
        saved_fingerprint = fingerprint_path.read_text().strip() \
            if fingerprint_path.is_file() else ""
        if saved_fingerprint != expected_fingerprint:
            raise LedgerError(
                f"task {task_id} fingerprint is missing or stale"
            )
        digest = accepted_digest(args.task_state, task)
        if not digest:
            raise LedgerError(f"task {task_id} output changed or lacks acceptance evidence")
        records[task_id] = {
            "file": task["file"],
            "file_sha256": digest,
            "fingerprint": expected_fingerprint,
            "accepted_by": accepted_by(args.task_state, task, digest),
        }
    # D-333: from this builder on, a milestone is released only with its closing report recorded.
    # The row says so itself, so earlier milestones, whose row does not, are not asked for one.
    ledger["specs"][str(args.spec_version)] = {"tasks": records, "closing_report": "required"}
    newest = sorted(ledger["specs"], key=int, reverse=True)[:MAX_SPECS]
    ledger["specs"] = {
        version: ledger["specs"][version]
        for version in sorted(newest, key=int)
    }
    atomic_write_json(args.ledger, ledger)
    print(
        f"completion ledger: recorded {len(records)} task(s) "
        f"for spec v{args.spec_version}"
    )


def matching_record(task, ledger):
    task_id = task["id"]
    fingerprint = task_fingerprint(task)
    output = safe_output_path(task["file"])
    output_hash = file_sha256(output)
    unproven = None
    for spec_version in sorted(ledger["specs"], key=int, reverse=True):
        record = ledger["specs"][spec_version]["tasks"].get(task_id)
        if record is None:
            continue
        if (
            record["file"] == task["file"]
            and record["fingerprint"] == fingerprint
            and record["file_sha256"] == output_hash
        ):
            # A row from before D-321 says the file finished, not what ran.
            proof = proven(record.get("accepted_by"), output_hash, task)
            if proof:
                return fingerprint, output_hash, {**proof, "how": "reused"}
            unproven = fingerprint, output_hash, None
    return unproven


def restore(args):
    if args.task_state.exists() and any(args.task_state.iterdir()):
        print("completion ledger: live task state present — restore skipped")
        return
    if not args.ledger.exists():
        print("completion ledger: no successful history — restored 0 task(s)")
        return
    tasks = load_plan(args.plan)
    ledger = load_ledger(args.ledger, missing_ok=False)
    matches = []
    for task in tasks:
        try:
            matched = matching_record(task, ledger)
        except LedgerError as exc:
            if str(exc).startswith("task output is not a file:"):
                continue
            raise
        if matched is not None:
            matches.append((task["id"], *matched))
    args.task_state.mkdir(parents=True, exist_ok=True)
    for task_id, fingerprint, digest, accepted in matches:
        if accepted:
            (args.task_state / f"{task_id}.accepted").write_text(json.dumps(accepted, sort_keys=True) + "\n")
        else:
            (args.task_state / f"{task_id}.unverified").touch()
        (args.task_state / f"{task_id}.fp").write_text(f"{fingerprint}\n")
        (args.task_state / f"{task_id}.sha256").write_text(f"{digest}\n")
        (args.task_state / f"{task_id}.status").write_text("done\n")
    unproven = sum(accepted is None for *_, accepted in matches)
    print(f"completion ledger: restored {len(matches)} task(s)"
          + (f", {unproven} without a record that their checks ran" if unproven else ""))


def latest(args):
    """Print the newest successfully recorded spec, or 0 when none exists.

    The orchestrator uses this after intentional success cleanup, when the
    gitignored runtime state no longer carries its prior spec version. Loading
    still validates the entire ledger so damaged history fails closed.
    """
    ledger = load_ledger(args.ledger, missing_ok=True)
    print(max((int(version) for version in ledger["specs"]), default=0))


def parse_args(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("record", "restore", "latest", "stale", "digest", "reusable", "evidence", "restore-rejected"))
    parser.add_argument("--output")
    parser.add_argument("--any-entry", action="store_true")
    parser.add_argument("--checkpoint", type=Path, action="append", default=[])
    parser.add_argument("--spec-version", type=int)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    parser.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    parser.add_argument(
        "--task-state", type=Path, default=DEFAULT_TASK_STATE
    )
    args = parser.parse_args(argv)
    if args.action == "digest" and not args.output:
        parser.error("--output is required for digest")
    if args.action in ("record", "restore", "evidence") and args.spec_version is None:
        parser.error("--spec-version is required for record, restore and evidence")
    if args.spec_version is not None and args.spec_version < 1:
        parser.error("--spec-version must be positive")
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        if args.action == "digest":
            print(file_sha256(safe_output_path(args.output)))
        elif args.action == "reusable":
            reusable(args)
        elif args.action == "evidence":
            evidence(args)
        elif args.action == "restore-rejected":
            restore_rejected(args)
        elif args.action == "stale":
            stale(args)
        elif args.action == "record":
            record(args)
        elif args.action == "restore":
            restore(args)
        else:
            latest(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"completion-ledger: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
