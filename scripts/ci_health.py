#!/usr/bin/env python3
"""ci_health.py — a red CI stops the line (D-85), asked where GitHub answers (D-298).

CI is the one check outside this pipeline's own gates, so it catches what they
cannot (types, lint, packaging). A build runs in the VM, on a copy without a
remote, so the check there always skipped itself. `vm-sync` now asks on the Mac
before a run starts and before each build; `orchestrate.sh` asks as well, for a
build in a checkout that has a remote.

Prints one line and exits 0 (green, unknown or not applicable) or 3 (red). An
answer that cannot be had is INCONCLUSIVE, never green.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

RED = 3
FAILED = {"failure", "timed_out", "startup_failure"}
NO_VERDICT = {"cancelled", "skipped", "stale"}      # look at the run before it


def run(*cmd: str, seconds: int = 20) -> str | None:
    """The command's output, or None when it is absent, slow or fails."""
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def newest_runs(branch: str) -> dict[str, dict[str, str]] | None:
    """The newest run of EACH workflow: a green sibling must not hide a red one."""
    text = run("gh", "run", "list", "--branch", branch, "--limit", "20",
               "--json", "conclusion,status,workflowName,headSha")
    try:
        rows = json.loads(text or "")
        newest: dict[str, dict[str, str]] = {}
        for row in rows:                             # gh returns newest first
            if row.get("conclusion") not in NO_VERDICT:
                newest.setdefault(row.get("workflowName") or "?", row)
    except (ValueError, AttributeError, TypeError):
        return None
    return newest


def inconclusive(why: str) -> int:
    print(f"  WARNING: CI health INCONCLUSIVE — {why}. Proceeding.")
    return 0


def check(branch: str, commit: str) -> int:
    if os.environ.get("SWBP_SKIP_CI_CHECK", "0") == "1":
        print("  CI health: SKIPPED (SWBP_SKIP_CI_CHECK=1)")
        return 0
    if not run("git", "remote", "get-url", "origin"):
        print("  CI health: no 'origin' remote — skipped here (a VM run is checked on the Mac, by vm-sync)")
        return 0
    if run("gh", "--version", seconds=10) is None:
        return inconclusive("'gh' not installed, cannot read CI status")
    if run("gh", "auth", "status", seconds=10) is None:
        return inconclusive("'gh' not authenticated ('gh auth status' fails); CI verdict unknown")
    branch = branch or run("git", "symbolic-ref", "--quiet", "--short", "HEAD") or ""
    if not branch:
        return inconclusive("detached HEAD, no branch to query")
    newest = newest_runs(branch)
    if newest is None:
        return inconclusive("'gh run list' gave no usable answer (not valid JSON, or network)")
    if not newest:
        # A branch CI never ran on still contains the default branch's commits.
        main = (run("git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD") or "").removeprefix("origin/")
        if not main or main == branch:
            print("  CI health: no CI runs on this branch yet — proceeding")
            return 0
        newest = newest_runs(main)
        if newest is None:
            return inconclusive(f"no CI runs on '{branch}', and those on '{main}' cannot be read")
        newest = {name: row for name, row in newest.items()
                  if run("git", "merge-base", "--is-ancestor", row.get("headSha") or "-", commit) is not None}
        if not newest:
            print(f"  CI health: no CI runs on '{branch}' yet, nor on the '{main}' commits it contains — proceeding")
            return 0
        branch = main
    red = sorted(n for n, r in newest.items() if r.get("conclusion") in FAILED)
    pending = sorted(n for n, r in newest.items() if r.get("status") != "completed")
    if red:
        print(f"""CI is RED on branch '{branch}' — failing workflow(s): {', '.join(red)}.
  The pipeline would build on a codebase whose external checks are failing.
  CI catches what these gates structurally cannot (types, lint, packaging).
    see it:     gh run list --branch {branch} --limit 5
    diagnose:   gh run view --log-failed
  If the failure is unrelated to this run, or this run is what fixes it, give
  the same command again with SWBP_SKIP_CI_CHECK=1 in front.""")
        return RED
    if pending:
        print(f"  CI health: run(s) still in flight on '{branch}' ({', '.join(pending)}) — not a failure; proceeding")
    else:
        print(f"  CI health: green on '{branch}' ({', '.join(sorted(newest))})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--branch", default="", help="default: the branch checked out here")
    ap.add_argument("--commit", default="HEAD", help="the commit the build starts from")
    a = ap.parse_args()
    return check(a.branch, a.commit)


if __name__ == "__main__":
    sys.exit(main())
