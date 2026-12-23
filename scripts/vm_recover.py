#!/usr/bin/env python3
"""vm_recover.py — supported recovery for nonstandard VM workspaces (#12, #27).

When a workspace was not started with `vm-sync start` (so it lacks the
standard `refs/heads/swbp-run` host handoff record), this tool validates the
workspace before importing anything into the destination repository.

Checks performed:
  1. Project and milestone identity (repo basename + scripts/.approved/VERSION).
  2. Blueprint version (.swbp pin compatibility).
  3. Source revision and changes (reusing vm_land.validate: linear history,
     no symlinks/submodules/.git/ignored paths).
  4. Test and readiness evidence (envelope SHA-256 checksum, version, tested
     SHA matches workspace HEAD, clean == True). If missing or unverified,
     marks `fresh_verification_required` rather than claiming green.
  5. Destination repository compatibility (branch unmoved/ancestor, no dirty
     files colliding with touched paths).

By default, runs read-only and prints a JSON report. With `--apply`, creates a
backup ref on the destination repo, bundles the linear commits, and lands
them through `vm_land.py`. The source workspace is never deleted or modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import vm_land  # noqa: E402


def _read_file_at_commit(repo: Path, rev: str, rel_path: str) -> str | None:
    proc = vm_land.git(repo, "show", f"{rev}:{rel_path}", check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _parse_swbp_pin(text: str | None) -> str | None:
    if not text:
        return None
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and not line.startswith("track="):
            return line
    return None


def verify_readiness_evidence(
    readiness_path: Path | None, expected_sha: str
) -> dict[str, object]:
    """Validate readiness.json envelope integrity without trusting unverified claims."""
    if readiness_path is None or not readiness_path.exists():
        return {
            "status": "fresh_verification_required",
            "reason": "no readiness evidence found",
            "verified": False,
        }
    if readiness_path.is_symlink() or not readiness_path.is_file():
        return {
            "status": "fresh_verification_required",
            "reason": "readiness file is a symlink or not a regular file",
            "verified": False,
        }
    try:
        envelope = json.loads(readiness_path.read_text())
    except (OSError, ValueError, TypeError) as exc:
        return {
            "status": "fresh_verification_required",
            "reason": f"unreadable readiness JSON: {exc}",
            "verified": False,
        }
    if not isinstance(envelope, dict) or not isinstance(envelope.get("record"), dict):
        return {
            "status": "fresh_verification_required",
            "reason": "invalid readiness envelope structure",
            "verified": False,
        }
    rec = envelope["record"]
    expected_sum = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
    if rec.get("version") != 1 or envelope.get("checksum") != expected_sum:
        return {
            "status": "fresh_verification_required",
            "reason": "readiness checksum mismatch or unsupported version",
            "verified": False,
        }
    tested = rec.get("finalized") or rec.get("tested")
    if tested != expected_sha:
        return {
            "status": "fresh_verification_required",
            "reason": f"readiness tested SHA ({str(tested)[:12]}) != workspace HEAD ({expected_sha[:12]})",
            "verified": False,
        }
    if rec.get("clean") is not True or rec.get("verdict") != 0:
        return {
            "status": "fresh_verification_required",
            "reason": "readiness record is not clean/passing",
            "verified": False,
        }
    return {
        "status": "verified",
        "reason": "checksum, tested SHA, and clean verdict verified",
        "verified": True,
        "scope": rec.get("scope"),
        "tested": tested,
    }


def _uncommitted(repo: Path, paths: list[str] | None = None) -> list[str]:
    """Edited and untracked files, inside new folders too; optionally only *paths*."""
    raw = vm_land.git(repo, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all",
                      *(["--", *paths] if paths else [])).stdout.decode("utf-8", errors="surrogateescape")
    return sorted(entry[3:] for entry in raw.split("\0") if len(entry) > 3)


def _host_dirty_conflicts(host: Path, touched: list[str]) -> list[str]:
    return _uncommitted(host, touched) if touched else []


def _import_verified_readiness(host: Path, readiness_path: Path) -> None:
    meas_dir = host / ".measurement"
    if meas_dir.is_symlink():
        raise vm_land.Rejected("host .measurement directory is a symlink")
    meas_dir.mkdir(parents=True, exist_ok=True)
    target = meas_dir / "readiness.json"
    if target.is_symlink():
        raise vm_land.Rejected("host readiness.json target is a symlink")
    tmp = meas_dir / f".readiness.recover.{os.getpid()}.tmp"
    shutil.copyfile(readiness_path, tmp)
    os.replace(tmp, target)


def inspect_recovery(
    host: Path,
    workspace: Path,
    branch: str | None = None,
    readiness_path: Path | None = None,
) -> dict[str, object]:
    """Run all recovery checks without mutating host or workspace."""
    host = host.resolve()
    workspace = workspace.resolve()
    errors: list[str] = []

    if not (host / ".git").exists():
        raise vm_land.Rejected(f"destination is not a git repository: {host}")
    if not (workspace / ".git").exists():
        raise vm_land.Rejected(f"workspace is not a git repository: {workspace}")

    target_branch = branch or vm_land.out(host, "rev-parse", "--abbrev-ref", "HEAD")
    if not target_branch or target_branch == "HEAD":
        raise vm_land.Rejected("destination is on detached HEAD; specify --branch")
    host_sha = vm_land.out(host, "rev-parse", "--verify", f"refs/heads/{target_branch}")
    ws_sha = vm_land.out(workspace, "rev-parse", "--verify", "HEAD")

    # 1. Project & milestone identity
    host_ver = _read_file_at_commit(host, host_sha, "scripts/.approved/VERSION")
    ws_ver = _read_file_at_commit(workspace, ws_sha, "scripts/.approved/VERSION")
    identity_ok = True
    if host_ver and ws_ver and host_ver != ws_ver:
        # Allow forward spec progression in workspace, reject downgrade.
        if host_ver.isdigit() and ws_ver.isdigit() and int(ws_ver) < int(host_ver):
            identity_ok = False
            errors.append(
                f"workspace milestone VERSION (v{ws_ver}) is behind host (v{host_ver})"
            )

    # 2. Blueprint version (.swbp pin)
    host_pin = _parse_swbp_pin(_read_file_at_commit(host, host_sha, ".swbp"))
    ws_pin = _parse_swbp_pin(_read_file_at_commit(workspace, ws_sha, ".swbp"))
    blueprint_compatible = (host_pin == ws_pin) or (host_pin is None) or (ws_pin is None)
    if not blueprint_compatible:
        errors.append(
            f"blueprint .swbp pin mismatch: host={host_pin} workspace={ws_pin}"
        )

    # 3. Source revision and changes (fetch into temporary quarantine ref? No,
    # inspect via read-only alternate object check by creating a temp bundle).
    touched: list[str] = []
    commit_count = 0
    is_fast_forward = False
    bundle_tmp = None
    try:
        fd, bundle_name = tempfile.mkstemp(prefix="swbp-recover-", suffix=".bundle")
        os.close(fd)
        bundle_tmp = Path(bundle_name)
        vm_land.git(workspace, "bundle", "create", str(bundle_tmp), "HEAD")
        verify = vm_land.git(host, "bundle", "verify", str(bundle_tmp), check=False)
        if verify.returncode != 0:
            errors.append("workspace bundle does not verify against destination repo")
        else:
            qref = f"refs/swbp-recover-check/{os.getpid()}"
            try:
                vm_land.git(host, "fetch", "--no-tags", str(bundle_tmp), f"HEAD:{qref}")
                is_ancestor = vm_land.git(
                    host, "merge-base", "--is-ancestor", host_sha, qref, check=False
                ).returncode == 0
                if not is_ancestor:
                    errors.append(
                        f"workspace HEAD ({ws_sha[:12]}) does not extend destination branch "
                        f"{target_branch} ({host_sha[:12]})"
                    )
                else:
                    is_fast_forward = True
                    commits = vm_land.out(host, "rev-list", f"{host_sha}..{qref}").split()
                    commit_count = len(commits)
                    touched = vm_land.validate(host, host_sha, qref)
            except vm_land.Rejected as exc:
                errors.append(str(exc))
            finally:
                vm_land.git(host, "update-ref", "-d", qref, check=False)
    finally:
        if bundle_tmp and bundle_tmp.exists():
            bundle_tmp.unlink(missing_ok=True)

    # 4. Readiness evidence
    candidate_readiness = readiness_path
    if candidate_readiness is None:
        default_r = workspace / ".measurement" / "readiness.json"
        if default_r.exists() or default_r.is_symlink():
            candidate_readiness = default_r
    readiness = verify_readiness_evidence(candidate_readiness, ws_sha)

    # 5. Destination working-tree compatibility
    dirty_conflicts = _host_dirty_conflicts(host, touched)
    if dirty_conflicts:
        errors.append(
            f"destination has uncommitted edits in touched files: {dirty_conflicts}"
        )

    return {
        "ok": len(errors) == 0,
        "host": str(host),
        "workspace": str(workspace),
        "branch": target_branch,
        "host_sha": host_sha,
        "workspace_sha": ws_sha,
        "identity": {
            "host_project": host.name,
            "workspace_project": workspace.name,
            "host_spec_version": host_ver,
            "workspace_spec_version": ws_ver,
            "compatible": identity_ok,
        },
        "blueprint": {
            "host_pin": host_pin,
            "workspace_pin": ws_pin,
            "compatible": blueprint_compatible,
        },
        "changes": {
            "fast_forward": is_fast_forward,
            "commit_count": commit_count,
            "touched_paths": touched,
        },
        "readiness": readiness,
        "dirty_conflicts": dirty_conflicts,
        # Only commits are recovered; say what stays behind in the workspace.
        "workspace_uncommitted": _uncommitted(workspace),
        "errors": errors,
        "verification_status": (
            "verified" if readiness.get("verified") else "fresh_verification_required"
        ),
    }


def apply_recovery(
    host: Path,
    workspace: Path,
    report: dict[str, object],
    readiness_path: Path | None = None,
) -> dict[str, object]:
    """Create backup ref and land verified workspace commits via vm_land.py."""
    if not report.get("ok"):
        raise vm_land.Rejected("cannot apply recovery while validation errors remain")
    branch = str(report["branch"])
    host_sha = str(report["host_sha"])
    backup_ref = f"refs/swbp-recover-backup/{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    vm_land.git(host, "update-ref", backup_ref, host_sha)

    fd, bundle_name = tempfile.mkstemp(prefix="swbp-recover-apply-", suffix=".bundle")
    os.close(fd)
    bundle_tmp = Path(bundle_name)
    try:
        changes = report["changes"]
        assert isinstance(changes, dict)
        if int(changes["commit_count"]) > 0:
            vm_land.git(
                workspace,
                "bundle",
                "create",
                str(bundle_tmp),
                "HEAD",
                f"^{host_sha}",
            )
            qref = f"refs/swbp-recover/{os.getpid()}"
            try:
                vm_land.git(host, "fetch", "--no-tags", str(bundle_tmp), f"HEAD:{qref}")
                tip = vm_land.out(host, "rev-parse", "--verify", qref)
                touched = vm_land.validate(host, host_sha, tip)
                conflicts = _host_dirty_conflicts(host, touched)
                if conflicts:
                    raise vm_land.Rejected(
                        f"destination has uncommitted edits in touched files: {conflicts}"
                    )
                cur_branch = vm_land.out(host, "rev-parse", "--abbrev-ref", "HEAD")
                if cur_branch == branch:
                    vm_land.git(host, "merge", "--ff-only", tip)
                else:
                    vm_land.git(host, "update-ref", f"refs/heads/{branch}", tip, host_sha)
            finally:
                vm_land.git(host, "update-ref", "-d", qref, check=False)
    finally:
        bundle_tmp.unlink(missing_ok=True)

    readiness_imported = False
    readiness_info = report["readiness"]
    if isinstance(readiness_info, dict) and readiness_info.get("verified"):
        src = readiness_path or (workspace / ".measurement" / "readiness.json")
        if src.is_file() and not src.is_symlink():
            _import_verified_readiness(host, src)
            readiness_imported = True

    return {
        "applied": True,
        "backup_ref": backup_ref,
        "readiness_imported": readiness_imported,
        "verification_status": report["verification_status"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, required=True, help="destination repository")
    parser.add_argument("--workspace", type=Path, required=True, help="nonstandard VM workspace")
    parser.add_argument("--branch", default=None, help="destination branch (default: host HEAD branch)")
    parser.add_argument("--readiness", type=Path, default=None, help="optional readiness.json path")
    parser.add_argument("--apply", action="store_true", help="land commits after all checks pass")
    args = parser.parse_args(argv)

    try:
        report = inspect_recovery(args.host, args.workspace, args.branch, args.readiness)
        if args.apply and report["ok"]:
            report["apply"] = apply_recovery(args.host, args.workspace, report, args.readiness)
    except vm_land.Rejected as exc:
        sys.stdout.write(json.dumps({"ok": False, "errors": [str(exc)]}, indent=2) + "\n")
        return 1

    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
