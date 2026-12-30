#!/usr/bin/env python3
"""Opt-in parallel execution for the initial full-suite final verdict.

Runs full pytest discovery once inside an isolated read-only clone via the
unchanged sandbox helper, shards the discovered test node-IDs deterministically
across independent per-worker clones with separate `.cache` directories,
validates every worker's assigned coverage and combined completeness, and
writes one merged `.cache/test-report.json` for unchanged `test-verdict.py` and
`readiness.py` consumption.

Never weakens sandbox restrictions, discovery coverage, timeout diagnostics,
container-stop classification, or fail-closed evidence validation.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
from typing import Any

CONTAINER_STOP_CODES = frozenset({125, 126, 127})
RUNTIME_EXCLUDES = (
    ":(exclude).cache",
    ":(exclude).pipeline-state",
    ":(exclude).measurement",
    ":(exclude).coder-archive",
)
COLLECTOR_CONTAINER_TYPES = frozenset({
    "Session",
    "Dir",
    "Package",
    "Module",
    "Class",
    "Instance",
    "File",
    "DoctestModule",
})


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise ValueError(f"git {' '.join(args)} failed: {detail}")
    return res.stdout.strip()


def verify_clean_candidate(repo: Path) -> tuple[str, str]:
    """Return (head_sha, tree_sha) only when the candidate working tree is clean."""
    head_sha = _git(repo, "rev-parse", "--verify", "HEAD")
    tree_sha = _git(repo, "rev-parse", "--verify", "HEAD^{tree}")
    diff_res = subprocess.run(
        ["git", "diff", "--quiet", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if diff_res.returncode != 0:
        raise ValueError("working tree has uncommitted changes to tracked files")
    status = _git(
        repo,
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--",
        ".",
        *RUNTIME_EXCLUDES,
    )
    if status:
        first = status.splitlines()[0]
        raise ValueError(f"working tree is not clean ({first})")
    return head_sha, tree_sha


def _clone_candidate(repo: Path, dest: Path, head_sha: str, tree_sha: str) -> None:
    """Create an isolated clone checked out at the exact verified candidate commit."""
    clone_res = subprocess.run(
        ["git", "clone", "-q", "--no-local", "--no-checkout", "--depth=1",
         "--single-branch", "--no-tags", str(repo), str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    if clone_res.returncode != 0:
        raise ValueError(f"isolated clone failed: {(clone_res.stderr or clone_res.stdout).strip()}")
    co_res = subprocess.run(
        ["git", "checkout", "-q", "--detach", head_sha],
        cwd=dest,
        capture_output=True,
        text=True,
        check=False,
    )
    if co_res.returncode != 0:
        raise ValueError(f"isolated checkout failed: {(co_res.stderr or co_res.stdout).strip()}")
    got_head, got_tree = verify_clean_candidate(dest)
    if got_head != head_sha or got_tree != tree_sha:
        raise ValueError("isolated clone candidate mismatch")
    (dest / ".cache").mkdir(exist_ok=False)


def _open_cache_dir(root: Path) -> int:
    cache_path = root / ".cache"
    try:
        os.mkdir(cache_path)
    except FileExistsError:
        pass
    return os.open(cache_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _read_cache_bytes(root: Path, filename: str, max_bytes: int) -> bytes:
    dir_fd = _open_cache_dir(root)
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"{filename} must be a regular file with one link")
            data = stream.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"{filename} exceeds size limit")
            return data
    finally:
        os.close(dir_fd)


def _write_cache_bytes(root: Path, filename: str, data: bytes) -> None:
    dir_fd = _open_cache_dir(root)
    tmp_name = f"{filename}.{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o644,
            dir_fd=dir_fd,
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(tmp_name, filename, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except Exception:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except FileNotFoundError:
                pass
            raise
    finally:
        os.close(dir_fd)


def _unlink_cache_file(root: Path, filename: str) -> None:
    try:
        dir_fd = _open_cache_dir(root)
    except OSError:
        return
    try:
        try:
            os.unlink(filename, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
    finally:
        os.close(dir_fd)


def _copy_interrupted_evidence(src_root: Path, dst_root: Path, max_bytes: int,
                               names: tuple[str, ...]) -> None:
    for name in names:
        try:
            data = _read_cache_bytes(src_root, name, max_bytes)
        except (OSError, ValueError):
            continue
        try:
            _write_cache_bytes(dst_root, name, data)
        except OSError:
            pass


def extract_collected_nodeids(report: dict[str, Any]) -> list[str]:
    """Extract all leaf test node-IDs from pytest --collect-only JSON output."""
    collectors = report.get("collectors")
    if not isinstance(collectors, list) or any(not isinstance(c, dict) for c in collectors):
        raise ValueError("invalid collectors in discovery report")
    collector_ids = {
        c["nodeid"] for c in collectors if isinstance(c.get("nodeid"), str)
    }
    found: list[str] = []
    seen: set[str] = set()
    for collector in collectors:
        items = collector.get("result")
        if items is None:
            continue
        if not isinstance(items, list):
            raise ValueError("invalid collector result list in discovery report")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("invalid collector item in discovery report")
            nodeid = item.get("nodeid")
            item_type = item.get("type")
            if not isinstance(nodeid, str) or not nodeid:
                raise ValueError("missing nodeid in discovery report")
            if item_type in COLLECTOR_CONTAINER_TYPES or nodeid in collector_ids:
                continue
            if nodeid in seen:
                raise ValueError(f"duplicate discovered nodeid: {nodeid}")
            seen.add(nodeid)
            found.append(nodeid)
    if not found:
        raise ValueError("discovery produced no leaf test node-IDs")
    # A bare frozen family can match even one surviving parameter. Compare
    # against pytest's independent count before distributing any cases.
    summary = report.get("summary")
    count = summary.get("collected") if isinstance(summary, dict) else None
    if type(count) is not int or count != len(found):
        raise ValueError("discovery count disagrees with collected test cases")
    return found


def shard_nodeids(nodeids: list[str], workers: int) -> list[list[str]]:
    """Deterministically deal sorted individual test node-IDs across workers."""
    if workers < 1:
        raise ValueError(f"workers must be >= 1, got {workers}")
    if not nodeids or len(nodeids) != len(set(nodeids)):
        raise ValueError("nodeids must be non-empty and unique")
    ordered = sorted(nodeids)
    count = min(workers, len(ordered))
    return [ordered[i::count] for i in range(count)]


def validate_worker_report(
    shard: list[str],
    rc: int,
    report: dict[str, Any],
    checked_records: Any,
) -> tuple[list[dict[str, Any]], set[str], list[dict[str, Any]]]:
    """Validate one worker's report against its exact assigned shard."""
    if rc not in (0, 1, 2):
        raise ValueError(f"unexpected worker exit code {rc}")
    tests, ids, failed_collectors = checked_records(report, rc)
    if (rc == 2) != bool(failed_collectors):
        raise ValueError("inconsistent worker collection status")
    failed = any(t["outcome"] in ("failed", "error") for t in tests)
    if rc == 1 and not failed:
        raise ValueError("worker failed without a failing test record")
    if rc == 0 and failed:
        raise ValueError("worker exited 0 despite failed/error test records")
    expected_shard = set(shard)
    extra = sorted(ids - expected_shard)
    if extra:
        raise ValueError(f"worker reported unassigned tests: {extra[:5]}")
    if not failed_collectors:
        missing = sorted(expected_shard - ids)
        if missing:
            raise ValueError(f"worker missed assigned tests: {missing[:5]}")
    return tests, ids, failed_collectors


def merge_worker_results(
    collected: list[str],
    shards: list[list[str]],
    results: list[tuple[int, dict[str, Any]]],
    checked_records: Any,
) -> tuple[int, dict[str, Any]]:
    """Validate every worker result and merge them into one canonical report."""
    if not shards or len(results) != len(shards):
        raise ValueError("worker result count disagrees with shard count")
    merged_tests: list[dict[str, Any]] = []
    merged_collectors: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    worker_rcs: list[int] = []
    any_failed_collectors = False

    for shard, (rc, report) in zip(shards, results):
        tests, ids, failed_collectors = validate_worker_report(
            shard, rc, report, checked_records
        )
        duplicates = sorted(seen_ids & ids)
        if duplicates:
            raise ValueError(f"duplicate test node-IDs across workers: {duplicates[:5]}")
        seen_ids.update(ids)
        merged_tests.extend(tests)
        merged_collectors.extend(report.get("collectors") or [])
        worker_rcs.append(rc)
        if failed_collectors:
            any_failed_collectors = True

    expected_all = set(collected)
    if not any_failed_collectors and seen_ids != expected_all:
        missing = sorted(expected_all - seen_ids)
        extra = sorted(seen_ids - expected_all)
        raise ValueError(f"combined coverage mismatch: missing={missing[:5]}, extra={extra[:5]}")

    if any(r == 2 for r in worker_rcs) or any_failed_collectors:
        combined_rc = 2
    elif any(r == 1 for r in worker_rcs) or any(
        t["outcome"] in ("failed", "error") for t in merged_tests
    ):
        combined_rc = 1
    elif all(r == 0 for r in worker_rcs):
        combined_rc = 0
    else:
        raise ValueError(f"inconsistent worker exit codes: {worker_rcs}")

    counts = Counter(t["outcome"] for t in merged_tests)
    summary: dict[str, int] = {"total": len(merged_tests)}
    for outcome, count in sorted(counts.items()):
        summary[outcome] = count
    merged_report: dict[str, Any] = {
        "exitcode": combined_rc,
        "summary": summary,
        "collectors": merged_collectors,
        "tests": merged_tests,
    }
    checked_records(merged_report, combined_rc)
    return combined_rc, merged_report


def _signal_group(proc: subprocess.Popen[str], sig: int) -> None:
    # A child may still hold the pipe after the session leader exited.
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass


def _cleanup_work_containers(work: Path) -> None:
    if shutil.which("podman") is None:
        return
    prefix = str(work.resolve())
    try:
        ps = subprocess.run(
            ["podman", "ps", "-q"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    cids = [line.strip() for line in ps.stdout.splitlines() if line.strip()]
    if not cids:
        return
    try:
        insp = subprocess.run(
            [
                "podman",
                "inspect",
                "--format",
                "{{.Id}}\t{{json .Mounts}}",
                *cids,
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    victims: list[str] = []
    for line in insp.stdout.splitlines():
        cid, sep, mounts = line.partition("\t")
        if not sep:
            continue
        try:
            sources = [m["Source"] for m in json.loads(mounts)]
        except (ValueError, TypeError, KeyError):
            continue
        if any(isinstance(m, str) and m.startswith(prefix + os.sep) for m in sources):
            victims.append(cid.strip())
    if victims:
        try:
            subprocess.run(
                ["podman", "rm", "-f", *victims],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass


def run_parallel(repo: Path, plane: Path, workers: int) -> int:
    if not 2 <= workers <= 9:
        print(f"parallel-tests: workers must be between 2 and 9, got {workers}", file=sys.stderr)
        return 3
    sandbox = (plane / "scripts" / "sandbox-run.sh").resolve()
    verdict_script = (plane / "scripts" / "test-verdict.py").resolve()
    if not sandbox.is_file() or not verdict_script.is_file():
        print(f"parallel-tests: plane helpers missing under {plane}", file=sys.stderr)
        return 3

    verdict_mod = runpy.run_path(str(verdict_script))
    checked_records = verdict_mod["checked_records"]
    max_bytes = int(verdict_mod["MAX_REPORT_BYTES"])
    interrupt_files = (str(verdict_mod["RUNNING"]), str(verdict_mod["TRACE"]))

    try:
        head_sha, tree_sha = verify_clean_candidate(repo)
    except ValueError as exc:
        print(f"parallel-tests: {exc}", file=sys.stderr)
        return 3

    work = Path(tempfile.mkdtemp(prefix="swbp-parallel-")).resolve()
    state_lock = threading.Lock()
    cancel_event = threading.Event()
    interrupted_sig: list[int] = []
    fatal: dict[str, Any] = {}

    def record_fatal(kind: str, rc: int, detail: str, worker_dir: Path | None = None) -> None:
        with state_lock:
            if not fatal:
                fatal.update(kind=kind, rc=rc, detail=detail, worker_dir=worker_dir)
                cancel_event.set()

    def run_sandbox(cwd: Path, args: list[str]) -> tuple[int, str]:
        if interrupted_sig or cancel_event.is_set():
            return 143, ""
        proc = subprocess.Popen(
            [str(sandbox), *args],
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        # Each thread must reap its own group before the pool can shut down.
        while not interrupted_sig and not cancel_event.is_set():
            try:
                _, stderr = proc.communicate(timeout=0.25)
                return proc.returncode, stderr or ""
            except subprocess.TimeoutExpired:
                continue
        _signal_group(proc, signal.SIGTERM)
        try:
            proc.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            _signal_group(proc, signal.SIGKILL)
            proc.communicate()
        return 143, ""

    def handle_signal(signum: int, _frame: Any) -> None:
        # Never take a lock from a signal handler.
        if not interrupted_sig:
            interrupted_sig.append(signum)

    def run() -> int:
        # Step 1: Discover the complete suite in an isolated clone via unchanged sandbox.
        collect_dir = work / "collect"
        try:
            _clone_candidate(repo, collect_dir, head_sha, tree_sha)
        except ValueError as exc:
            print(f"parallel-tests: {exc}", file=sys.stderr)
            return 3

        collect_rc, collect_err = run_sandbox(
            collect_dir,
            [
                "--rw", ".cache", "--",
                "pytest", "-p", "no:cacheprovider",
                "-p", "swbp_page_errors", "-p", "swbp_hung_test", "-p", "swbp_compare",
                "--rootdir=.", "--collect-only", "-q",
                "--json-report", "--json-report-file=.cache/collect-report.json",
                "tests/",
            ],
        )
        if interrupted_sig:
            return 128 + interrupted_sig[0]
        if collect_rc in CONTAINER_STOP_CODES:
            if collect_err:
                print(collect_err, file=sys.stderr, end="")
            return collect_rc
        try:
            raw_collect = _read_cache_bytes(collect_dir, "collect-report.json", max_bytes)
        except FileNotFoundError:
            _copy_interrupted_evidence(collect_dir, repo, max_bytes, interrupt_files)
            if collect_err:
                print(collect_err, file=sys.stderr, end="")
            return collect_rc if collect_rc != 0 else 3
        except (OSError, ValueError) as exc:
            print(f"parallel-tests: invalid discovery report: {exc}", file=sys.stderr)
            return 3

        try:
            collect_report = json.loads(raw_collect)
            if not isinstance(collect_report, dict):
                raise ValueError("discovery report is not a JSON object")
            if type(collect_report.get("exitcode")) is not int or collect_report["exitcode"] != collect_rc:
                raise ValueError(f"discovery exitcode disagrees with runner status {collect_rc}")
            collectors = collect_report.get("collectors")
            if not isinstance(collectors, list) or any(not isinstance(c, dict) for c in collectors):
                raise ValueError("invalid collectors in discovery report")
        except ValueError as exc:
            print(f"parallel-tests: {exc}", file=sys.stderr)
            return 3

        failed_collectors = [c for c in collectors if c.get("outcome") == "failed"]
        if failed_collectors or collect_rc in (2, 5):
            if collect_rc == 0:
                print("parallel-tests: discovery exited 0 with failed collectors", file=sys.stderr)
                return 3
            passthrough = {
                "exitcode": collect_rc,
                "summary": {"total": 0},
                "collectors": collectors,
                "tests": [],
            }
            try:
                head_now, tree_now = verify_clean_candidate(repo)
                if head_now != head_sha or tree_now != tree_sha:
                    raise ValueError("candidate changed during discovery")
                _write_cache_bytes(repo, "test-report.json", json.dumps(passthrough).encode())
            except (OSError, ValueError) as exc:
                print(f"parallel-tests: {exc}", file=sys.stderr)
                return 3
            return collect_rc
        if collect_rc != 0:
            if collect_err:
                print(collect_err, file=sys.stderr, end="")
            return collect_rc

        try:
            collected = extract_collected_nodeids(collect_report)
            shards = shard_nodeids(collected, workers)
        except ValueError as exc:
            print(f"parallel-tests: {exc}", file=sys.stderr)
            return 3

        # Step 2: Execute each shard in its own isolated clone and sandbox.
        worker_results: list[tuple[int, dict[str, Any]] | None] = [None] * len(shards)

        def execute_shard(idx: int, shard: list[str]) -> None:
            if interrupted_sig or cancel_event.is_set():
                return
            wdir = work / f"w{idx + 1}"
            try:
                _clone_candidate(repo, wdir, head_sha, tree_sha)
            except ValueError as exc:
                if not cancel_event.is_set():
                    record_fatal("invalid", 3, f"worker {idx + 1}: {exc}")
                return
            if interrupted_sig or cancel_event.is_set():
                return
            rc, stderr = run_sandbox(
                wdir,
                [
                    "--rw", ".cache", "--",
                    "pytest", "-p", "no:cacheprovider",
                    "-p", "swbp_page_errors", "-p", "swbp_hung_test", "-p", "swbp_compare",
                    "--rootdir=.", "--json-report", "--json-report-file=.cache/test-report.json",
                    "--", *shard,
                ],
            )
            if interrupted_sig:
                return
            if rc in CONTAINER_STOP_CODES:
                if not cancel_event.is_set():
                    record_fatal("container_stop", rc, stderr)
                return
            try:
                raw_report = _read_cache_bytes(wdir, "test-report.json", max_bytes)
            except FileNotFoundError:
                if not cancel_event.is_set():
                    record_fatal("no_report", rc if rc != 0 else 3, stderr, worker_dir=wdir)
                return
            except (OSError, ValueError) as exc:
                if not cancel_event.is_set():
                    record_fatal("invalid", 3, f"worker {idx + 1}: {exc}")
                return

            try:
                parsed = json.loads(raw_report)
                if not isinstance(parsed, dict):
                    raise ValueError("worker report is not a JSON object")
                validate_worker_report(shard, rc, parsed, checked_records)
            except ValueError as exc:
                if not cancel_event.is_set():
                    record_fatal("invalid", 3, f"worker {idx + 1}: {exc}")
                return

            worker_results[idx] = (rc, parsed)

        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            futures = [
                pool.submit(execute_shard, idx, shard)
                for idx, shard in enumerate(shards)
            ]
            for fut in as_completed(futures):
                exc = fut.exception()
                if exc is not None and not cancel_event.is_set():
                    record_fatal("invalid", 3, f"worker thread failed: {exc}")

        if interrupted_sig:
            _unlink_cache_file(repo, "test-report.json")
            return 128 + interrupted_sig[0]

        if fatal:
            _unlink_cache_file(repo, "test-report.json")
            if fatal["kind"] == "no_report" and fatal.get("worker_dir") is not None:
                _copy_interrupted_evidence(
                    fatal["worker_dir"], repo, max_bytes, interrupt_files
                )
            if fatal.get("detail"):
                print(fatal["detail"], file=sys.stderr)
            return int(fatal["rc"])

        if any(item is None for item in worker_results):
            _unlink_cache_file(repo, "test-report.json")
            print("parallel-tests: incomplete worker results", file=sys.stderr)
            return 3

        final_results: list[tuple[int, dict[str, Any]]] = [
            item for item in worker_results if item is not None
        ]
        try:
            combined_rc, merged_report = merge_worker_results(
                collected, shards, final_results, checked_records
            )
            head_now, tree_now = verify_clean_candidate(repo)
            if head_now != head_sha or tree_now != tree_sha:
                raise ValueError("candidate changed during parallel test run")
            data = json.dumps(merged_report).encode()
            if len(data) > max_bytes:
                raise ValueError("combined report exceeds size limit")
            _write_cache_bytes(repo, "test-report.json", data)
        except (OSError, ValueError) as exc:
            _unlink_cache_file(repo, "test-report.json")
            print(f"parallel-tests: {exc}", file=sys.stderr)
            return 3

        return combined_rc

    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {sig: signal.signal(sig, handle_signal) for sig in signals}
    try:
        rc = run()
    finally:
        try:
            if interrupted_sig or fatal:
                _cleanup_work_containers(work)
            shutil.rmtree(work, ignore_errors=True)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            if interrupted_sig:
                _unlink_cache_file(repo, "test-report.json")
    return 128 + interrupted_sig[0] if interrupted_sig else rc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the initial full-suite final verdict across isolated parallel workers."
    )
    parser.add_argument("--plane", required=True, help="Blueprint control-plane root")
    parser.add_argument("--workers", required=True, type=int, help="Parallel worker count (2 to 9)")
    args = parser.parse_args(argv)
    return run_parallel(Path.cwd().resolve(), Path(args.plane).resolve(), args.workers)


if __name__ == "__main__":
    sys.exit(main())
