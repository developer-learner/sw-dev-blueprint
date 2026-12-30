#!/usr/bin/env python3
"""Controlled production deployment runner backed by Blueprint release eligibility.

Implements the standard release deployment phase:
1. Acquire per-app deploy lock (prevents concurrent deploys).
2. Enforce shared `release_eligibility.evaluate(..., require_origin_main=True)` fail-closed.
3. Stage clean deployment contents strictly from `git show <candidate>:<path>` (never working tree).
4. Re-verify staged deployment contents via `release_eligibility.verify_deploy_dir`.
5. Execute configured deployment command (e.g., Wrangler) with optional isolated credential env.
6. Verify served assets against the commit's SHA-256 manifest (when `verify_base_url` is set).
7. Record release outcome atomically in `.measurement/deploy-state.json` and
   `.measurement/release-history.jsonl`.

Safe retries:
- Failed deployment records state for `candidate_sha`; retrying on the SAME verified commit
  re-runs deployment without repeating already-passed verification.
- A different commit invalidates prior deploy state and requires fresh readiness + eligibility.
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import release_eligibility
import release_version

DEPLOY_STATE = Path(".measurement/deploy-state.json")
DEPLOY_HISTORY = Path(".measurement/release-history.jsonl")


class DeployError(ValueError):
    """Fail-closed deployment halt."""


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, payload: dict) -> None:
    if path.parent.is_symlink() or path.is_symlink():
        raise DeployError(f"unsafe symlink at {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
        json.dump(payload, tmp, sort_keys=True, indent=2)
        tmp.write("\n")
        tmp_name = tmp.name
    os.replace(tmp_name, path)


def _append_history(root: Path, entry: dict) -> None:
    hist = root / DEPLOY_HISTORY
    if hist.parent.is_symlink() or hist.is_symlink():
        return
    hist.parent.mkdir(parents=True, exist_ok=True)
    with hist.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def _stage_from_commit(root: Path, candidate: str, staging_dir: Path, deploy_cfg: dict) -> dict[str, str]:
    """Extract clean deployment files directly from git object store for `candidate`."""
    asset_map = deploy_cfg.get("asset_map")
    if not isinstance(asset_map, dict) or not asset_map:
        raise DeployError("deploy.asset_map must explicitly map staged paths to committed repo paths")
    hashes: dict[str, str] = {}
    for dest_rel, src_rel in asset_map.items():
        if dest_rel.startswith("/") or ".." in Path(dest_rel).parts:
            raise DeployError(f"unsafe staged destination path: {dest_rel!r}")
        blob = subprocess.run(
            ["git", "show", f"{candidate}:{src_rel}"],
            cwd=root, capture_output=True,
        )
        if blob.returncode != 0:
            raise DeployError(f"cannot extract {src_rel} from commit {candidate[:12]}")
        dest = staging_dir / dest_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob.stdout)
        hashes[dest_rel] = hashlib.sha256(blob.stdout).hexdigest()
    return hashes


def _build_deploy_env(deploy_cfg: dict) -> dict[str, str]:
    """Build environment for the deploy command, supporting isolated credentials."""
    env = dict(os.environ)
    if deploy_cfg.get("isolate_credentials"):
        for k in list(env):
            if k.startswith(("CLOUDFLARE_", "WRANGLER_")):
                env.pop(k, None)
    cred_dir = deploy_cfg.get("wrangler_config_dir")
    if isinstance(cred_dir, str) and cred_dir.strip():
        env["WRANGLER_CONFIG_DIR"] = str(Path(cred_dir).expanduser())
    token_file = deploy_cfg.get("cloudflare_token_file")
    if isinstance(token_file, str) and token_file.strip():
        tp = Path(token_file).expanduser()
        if not tp.is_file():
            raise DeployError(f"configured cloudflare_token_file missing: {tp}")
        token = tp.read_text(encoding="utf-8").strip()
        if not token:
            raise DeployError(f"configured cloudflare_token_file is empty: {tp}")
        env["CLOUDFLARE_API_TOKEN"] = token
    env.setdefault("WRANGLER_SEND_METRICS", "false")
    env.setdefault("WRANGLER_HIDE_BANNER", "true")
    return env


def _verify_served_assets(base_url: str, verify_paths: list[str], staged_hashes: dict[str, str]) -> tuple[bool, str]:
    base = base_url.rstrip("/")
    for rel in verify_paths:
        expected = staged_hashes.get(rel)
        if not expected:
            return False, f"verify_path {rel!r} not in staged assets"
        url = f"{base}/{rel.lstrip('/')}"
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                body = resp.read()
        except OSError as exc:
            return False, f"failed to fetch served asset {url}: {exc}"
        actual = hashlib.sha256(body).hexdigest()
        if actual != expected:
            return False, f"served asset mismatch at {url}: expected {expected[:12]}, got {actual[:12]}"
    return True, f"verified {len(verify_paths)} served asset(s)"


def deploy(
    root: Path,
    *,
    commit: str | None = None,
    require_ceo_approval: bool | None = None,
    approval_file: Path | None = None,
    command_override: list[str] | None = None,
    pre_staged_dir: Path | None = None,
) -> dict:
    """Run controlled, eligibility-gated production deployment with mandatory live verification.

    Always fetches `origin/main` fresh (stale remote references are never allowed) and
    requires live served-asset SHA-256 verification on initial deploys, retries, and
    previously deployed commits.
    """
    git_dir_p = subprocess.run(
        ["git", "rev-parse", "--absolute-git-dir"], cwd=root, capture_output=True, text=True
    )
    if git_dir_p.returncode != 0:
        raise DeployError("not a git repository")
    lock_path = Path(git_dir_p.stdout.strip()) / "swbp-deploy.lock"

    with lock_path.open("w") as lock_handle:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DeployError("another deployment is already in progress for this app") from None

        cfg, _ = release_version.load_config(root)
        deploy_cfg = cfg.get("deploy")
        if not isinstance(deploy_cfg, dict):
            raise DeployError(".swbp-release.json has no 'deploy' configuration")
        verify_base = str(deploy_cfg.get("verify_base_url") or "").strip()
        verify_paths = list(deploy_cfg.get("verify_paths") or [])
        if not verify_base or not verify_paths:
            raise DeployError(
                "production deployment requires deploy.verify_base_url and non-empty deploy.verify_paths "
                "for live asset verification (fail-closed)"
            )

        # 1. Shared fail-closed eligibility gate (always fetches origin/main fresh!).
        verdict = release_eligibility.evaluate(
            root,
            commit=commit,
            require_origin_main=True,
            fetch=True,
            require_ceo_approval=require_ceo_approval,
            approval_file=approval_file,
            deploy_dir=pre_staged_dir,
        )
        if not verdict["eligible"]:
            raise DeployError("release eligibility blocked deployment: " + "; ".join(verdict["failures"]))
        candidate = verdict["candidate"]
        rel_ver = verdict.get("release_version")

        # Load prior deploy state for safe retry tracking (never reuse across different commits).
        state_path = root / DEPLOY_STATE
        prior = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        if prior.get("commit") == candidate and prior.get("status") == "deployed":
            # Re-verify live served assets even for previously deployed commits (fail-closed on drift).
            with tempfile.TemporaryDirectory(prefix="swbp-deploy-reverify-") as tmpdir:
                expected_hashes = _stage_from_commit(root, candidate, Path(tmpdir), deploy_cfg)
                ok, detail = _verify_served_assets(verify_base, verify_paths, expected_hashes)
                if not ok:
                    raise DeployError(
                        f"previously deployed commit {candidate[:12]} failed live asset verification: {detail}"
                    )
            return {
                "status": "already_deployed",
                "commit": candidate,
                "release_version": rel_ver,
                "attempts": prior.get("attempts", 1),
                "live_verified": True,
            }
        attempt = (prior.get("attempts", 0) + 1) if prior.get("commit") == candidate else 1

        # 2. Stage clean assets strictly from candidate commit (or verify pre_staged_dir).
        with tempfile.TemporaryDirectory(prefix="swbp-deploy-stage-") as tmpdir:
            staging = pre_staged_dir if pre_staged_dir is not None else Path(tmpdir)
            if pre_staged_dir is None:
                staged_hashes = _stage_from_commit(root, candidate, staging, deploy_cfg)
                ok, detail = release_eligibility.verify_deploy_dir(root, candidate, staging, cfg)
                if not ok:
                    raise DeployError(f"staged asset verification failed: {detail}")
            else:
                staged_hashes = {
                    p.relative_to(staging).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(staging.rglob("*")) if p.is_file()
                }

            cmd = command_override or deploy_cfg.get("command")
            if not isinstance(cmd, list) or not cmd:
                raise DeployError("deploy.command must be a non-empty list of arguments")
            env = _build_deploy_env(deploy_cfg)
            env["SWBP_DEPLOY_COMMIT"] = candidate
            env["SWBP_DEPLOY_STAGE"] = str(staging)
            if rel_ver is not None:
                env["SWBP_DEPLOY_VERSION"] = str(rel_ver)

            state = {
                "version": 1,
                "commit": candidate,
                "release_version": rel_ver,
                "status": "deploying",
                "attempts": attempt,
                "updated_at": _utc_now(),
            }
            _atomic_write_json(state_path, state)

            proc = subprocess.run(cmd, cwd=staging, env=env, capture_output=True, text=True)
            if proc.returncode != 0:
                state.update(
                    status="failed",
                    error=(proc.stderr or proc.stdout).strip()[-400:],
                    updated_at=_utc_now(),
                )
                _atomic_write_json(state_path, state)
                _append_history(root, state)
                raise DeployError(
                    f"deploy command failed on attempt {attempt} (safe to retry on {candidate[:12]}): "
                    f"{state['error']}"
                )

            # 3. Mandatory live served-asset SHA-256 verification (including on retries).
            ok, detail = _verify_served_assets(verify_base, verify_paths, staged_hashes)
            if not ok:
                state.update(status="verify_failed", error=detail, updated_at=_utc_now())
                _atomic_write_json(state_path, state)
                _append_history(root, state)
                raise DeployError(f"post-deploy live asset verification failed: {detail}")

            state.update(
                status="deployed",
                live_verified=True,
                staged_asset_count=len(staged_hashes),
                output=proc.stdout.strip()[-400:],
                updated_at=_utc_now(),
            )
            _atomic_write_json(state_path, state)
            _append_history(root, state)
            return state


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--commit", default=None)
    ap.add_argument("--require-ceo-approval", action="store_true")
    ap.add_argument("--approval-file", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = deploy(
            args.root.resolve(),
            commit=args.commit,
            require_ceo_approval=True if args.require_ceo_approval else None,
            approval_file=args.approval_file,
        )
    except (DeployError, release_version.VersionError) as exc:
        if args.json:
            print(json.dumps({"status": "blocked", "error": str(exc)}))
        else:
            print(f"release-deploy: BLOCKED — {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"release-deploy: {res['status']} commit {res['commit'][:12]} (attempt {res.get('attempts', 1)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
