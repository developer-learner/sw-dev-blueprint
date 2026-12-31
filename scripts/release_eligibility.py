#!/usr/bin/env python3
"""Shared fail-closed release eligibility gate for Blueprint and Night Manager.

Used by:
- `.githooks/pre-push` (before GitHub publication)
- `scripts/release_deploy.py` (before production deployment)
- Night Manager `manager/release.py` (avoiding duplicated policy in NM)

Checks (fail-closed whenever evidence is missing, stale, or unverifiable):
1. Clean working tree and exact candidate commit SHA.
2. Frozen-spec manifest integrity (`phase-gate.sh manifest HEAD`).
3. Valid readiness seal (`readiness.py show --json`) for the EXACT candidate commit,
   including all required application-specific host checks.
4. Role-integrity & approval checks (`check-app-guard.py --enforce`, which also runs
   `adherence_audit.py --release` and verifies any automated-versioning commits), and the CEO's
   signed approval of every prototype file that a build copied exactly or by named rules (D-342).
5. Release-version consistency across configured targets (when `.swbp-release.json` exists).
6. CEO release authorization bound to the exact candidate commit (when required).
7. Confirmed GitHub `origin/main` alignment with the exact candidate commit (for deployment).
8. Clean, verified deployment contents derived byte-for-byte from the candidate commit
   (when `--deploy-dir` is provided).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import release_version

HERE = Path(__file__).resolve().parent
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
APPROVAL_FILE = Path(".measurement/ceo-release-approval.json")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, errors="replace"
    )


def _digest(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode("utf-8")).hexdigest()


def _check_clean_and_commit(root: Path, expected_commit: str | None) -> tuple[bool, str, str]:
    head_p = _git(root, "rev-parse", "--verify", "HEAD")
    if head_p.returncode != 0:
        return False, "cannot resolve HEAD", ""
    head = head_p.stdout.strip()
    if expected_commit:
        exp_p = _git(root, "rev-parse", "--verify", f"{expected_commit}^{{commit}}")
        if exp_p.returncode != 0:
            return False, f"cannot resolve expected commit {expected_commit}", head
        if exp_p.stdout.strip() != head:
            return False, f"HEAD ({head[:12]}) does not match candidate commit ({exp_p.stdout.strip()[:12]})", head
    st = _git(root, "status", "--porcelain", "--untracked-files=all")
    if st.returncode != 0 or st.stdout.strip():
        return False, "working tree has uncommitted or untracked changes", head
    return True, f"clean at {head[:12]}", head


def _check_manifest(root: Path) -> tuple[bool, str]:
    p = subprocess.run(
        ["bash", str(HERE / "phase-gate.sh"), "manifest", "HEAD"],
        cwd=root, capture_output=True, text=True, errors="replace",
    )
    if p.returncode != 0:
        msg = (p.stderr or p.stdout).strip().splitlines()
        return False, f"manifest gate failed: {msg[-1][:200] if msg else p.returncode}"
    return True, "frozen manifest intact"


def _plane_sha(root: Path) -> str:
    env_sha = os.environ.get("SWBP_PLANE_SHA", "").strip()
    if SHA_RE.fullmatch(env_sha):
        return env_sha
    swbp_pin = root / ".swbp"
    if swbp_pin.is_file() and not swbp_pin.is_symlink():
        for line in swbp_pin.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("ref="):
                val = line.split("=", 1)[1].strip()
                if SHA_RE.fullmatch(val):
                    return val
    return ""


def _check_readiness(root: Path, candidate: str, required_checks: list[str]) -> tuple[bool, str, dict]:
    plane = _plane_sha(root)
    env = dict(os.environ)
    if plane:
        env["SWBP_PLANE_SHA"] = plane
    p = subprocess.run(
        [sys.executable, str(HERE / "readiness.py"), "show", "--json"],
        cwd=root, env=env, capture_output=True, text=True, errors="replace",
    )
    if p.returncode != 0:
        return False, f"readiness check failed: {(p.stderr or p.stdout).strip()[:200]}", {}
    try:
        data = json.loads(p.stdout)
    except ValueError as exc:
        return False, f"unreadable readiness JSON: {exc}", {}
    status = data.get("status")
    if status != "ready":
        return False, f"readiness is {status!r}: {data.get('reason', 'not ready')}", data
    if data.get("current") != candidate:
        return False, f"readiness current ({data.get('current')}) != candidate ({candidate[:12]})", data
    # Verify any app-specific required host checks passed.
    host = (data.get("evidence") or {}).get("host") or {}
    for chk in required_checks:
        entry = host.get(chk)
        if not isinstance(entry, dict) or entry.get("result") != "pass":
            return False, f"required application verification check not passed: {chk}", data
    return True, f"readiness sealed at {candidate[:12]}", data


def _resolve_guard_rev_spec(
    root: Path,
    candidate: str,
    rev_spec: str | None,
    cfg: dict | None,
) -> tuple[bool, str, str]:
    """Resolve the commit range for guard + adherence enforcement.

    When `rev_spec` is omitted, uses the frozen-manifest-pinned `baseline_commit`
    from `.swbp-release.json` if configured (verified to be an ancestor of `candidate`),
    bounding scans on legacy repos without weakening post-baseline enforcement.
    Falls back to `candidate` (full reachable history) when no baseline is configured.
    """
    if rev_spec:
        return True, "", rev_spec
    baseline = (cfg or {}).get("baseline_commit") if isinstance(cfg, dict) else None
    if not baseline:
        return True, "", candidate
    if not isinstance(baseline, str) or not SHA_RE.fullmatch(baseline):
        return False, f"invalid baseline_commit in release config: {baseline!r}", ""
    anc = _git(root, "merge-base", "--is-ancestor", baseline, candidate)
    if anc.returncode != 0:
        return False, f"configured baseline_commit {baseline[:12]} is not an ancestor of {candidate[:12]}", ""
    if baseline == candidate:
        parent = _git(root, "rev-parse", "--verify", f"{candidate}~1")
        if parent.returncode == 0:
            return True, "", f"{candidate}~1..{candidate}"
        return True, "", candidate
    return True, "", f"{baseline}..{candidate}"


def _check_guard_and_adherence(root: Path, rev_spec: str, *, enforce_guard: bool = True) -> tuple[bool, str]:
    cmd = [sys.executable, str(HERE / "check-app-guard.py"), "--rev", rev_spec]
    if enforce_guard:
        cmd.append("--enforce")
    p = subprocess.run(cmd, cwd=root, capture_output=True, text=True, errors="replace")
    if p.returncode != 0:
        lines = [ln.strip() for ln in (p.stdout + "\n" + p.stderr).splitlines() if ln.strip()]
        blocked = [ln for ln in lines if "BLOCKED" in ln or "REFUSED" in ln or "swbp-guard:" in ln]
        summary = "; ".join(blocked[:3]) if blocked else (lines[-1] if lines else "guard failed")
        return False, f"role-integrity / guard check failed: {summary[:300]}"
    return True, "guard and role-integrity audit passed"


def _check_version_consistency(root: Path) -> tuple[bool, str, str | None]:
    if not (root / release_version.CONFIG_FILE).is_file():
        return True, "no .swbp-release.json configured", None
    try:
        info = release_version.inspect_versions(root)
    except release_version.VersionError as exc:
        return False, f"release version consistency failed: {exc}", None
    return True, f"release version consistent ({info['current']})", info["current"]


def _check_origin_main(root: Path, candidate: str, *, fetch: bool = True) -> tuple[bool, str]:
    if fetch:
        fp = _git(root, "fetch", "-q", "origin", "main")
        if fp.returncode != 0:
            return False, f"cannot verify GitHub origin/main (fetch failed): {fp.stderr.strip()[:200]}"
    rp = _git(root, "rev-parse", "--verify", "origin/main")
    if rp.returncode != 0:
        return False, "cannot resolve origin/main"
    remote_sha = rp.stdout.strip()
    if remote_sha != candidate:
        return False, f"origin/main ({remote_sha[:12]}) does not match release commit ({candidate[:12]})"
    return True, f"origin/main aligned at {candidate[:12]}"


def _load_ceo_approval_key() -> str:
    """Load trusted HMAC key for CEO release approval verification."""
    key = os.environ.get("SWBP_CEO_APPROVAL_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("SWBP_CEO_APPROVAL_KEY_FILE", "").strip()
    if key_file:
        p = Path(key_file)
        if p.is_file() and not p.is_symlink():
            try:
                return p.read_text(encoding="utf-8").strip()
            except OSError:
                return ""
    return ""


def _is_tree_identical_merge_of(root: Path, merge_sha: str, target_sha: str) -> bool:
    """Return True iff `merge_sha` is a 2-parent merge commit whose second parent is
    `target_sha`, whose first parent is already an ancestor of `target_sha` (no concurrent
    commits on main), and whose git tree SHA is byte-for-byte identical to `target_sha`.
    """
    if not SHA_RE.fullmatch(merge_sha) or not SHA_RE.fullmatch(target_sha):
        return False
    par_p = _git(root, "rev-list", "--parents", "-n", "1", merge_sha)
    if par_p.returncode != 0:
        return False
    parents = par_p.stdout.strip().split()[1:]
    if len(parents) != 2 or parents[1] != target_sha:
        return False
    anc_p = _git(root, "merge-base", "--is-ancestor", parents[0], target_sha)
    if anc_p.returncode != 0:
        return False
    m_tree = _git(root, "rev-parse", "--verify", f"{merge_sha}^{{tree}}")
    t_tree = _git(root, "rev-parse", "--verify", f"{target_sha}^{{tree}}")
    if m_tree.returncode != 0 or t_tree.returncode != 0:
        return False
    return m_tree.stdout.strip() == t_tree.stdout.strip()


def _check_design_approvals(root: Path) -> tuple[bool, str]:
    """D-342: each exact or rule prototype reference in the frozen contracts names a file whose exact
    contents the CEO approved, signed with the CEO approval key. No such reference: nothing to check."""
    import prototype_fidelity as pf
    approved = root / "scripts/.approved"
    items = pf.compared(pf.refs_of(approved / "contracts.json", strict=False), None, approved)
    if not items:
        return True, ""
    probs, _ = pf.approval_problems(items, root, require_signature=True)
    if probs:
        return False, "; ".join(probs)
    return True, f"the CEO approved the contents of {len(items)} compared prototype file(s)"


def verify_ceo_approval(
    root: Path,
    candidate: str,
    release_ver: str | None,
    approval_path: Path | None = None,
) -> tuple[bool, str]:
    """Verify explicit CEO release authorization bound to the exact candidate commit.

    Fail-closed: requires a trusted HMAC verification key (SWBP_CEO_APPROVAL_KEY or
    SWBP_CEO_APPROVAL_KEY_FILE) and a valid HMAC signature over the record checksum.
    Unsigned checksum-only files and commit-message claims are NEVER accepted.
    For GitHub PR `--merge` commits, an approval bound to the PR head commit is accepted
    ONLY when the merge commit is proven tree-identical with no concurrent main commits.
    """
    key = _load_ceo_approval_key()
    if not key:
        return False, (
            "trusted CEO approval verification unavailable "
            "(set SWBP_CEO_APPROVAL_KEY or SWBP_CEO_APPROVAL_KEY_FILE)"
        )
    path = approval_path or (root / APPROVAL_FILE)
    if path.is_symlink() or not path.is_file():
        return False, f"missing CEO release authorization record ({path.name})"
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"unreadable CEO release authorization: {exc}"
    if not isinstance(envelope, dict) or not isinstance(envelope.get("record"), dict):
        return False, "malformed CEO release authorization envelope"
    rec = envelope["record"]
    if rec.get("version") != 1:
        return False, "unsupported CEO release authorization version"
    expected_checksum = _digest(rec)
    if envelope.get("checksum") != expected_checksum:
        return False, "CEO release authorization checksum mismatch (tampered or fabricated)"
    provided_mac = str(envelope.get("hmac", "")).strip()
    if not provided_mac:
        return False, "CEO release authorization missing HMAC signature (unsigned approval rejected)"
    expected_mac = hmac.new(key.encode("utf-8"), expected_checksum.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(provided_mac, expected_mac):
        return False, "CEO release authorization HMAC verification failed (fabricated approval)"
    approved_commit = str(rec.get("commit", ""))
    if approved_commit != candidate and not _is_tree_identical_merge_of(root, candidate, approved_commit):
        return False, (
            f"CEO release authorization is for commit {approved_commit[:12] or 'none'}, "
            f"not candidate {candidate[:12]}"
        )
    if release_ver is not None and str(rec.get("release_version", "")) != str(release_ver):
        return False, (
            f"CEO release authorization is for release {rec.get('release_version')!r}, "
            f"not {release_ver!r}"
        )
    words = str(rec.get("words", "")).strip()
    approved_by = str(rec.get("approved_by", "")).strip()
    if not words or not approved_by:
        return False, "CEO release authorization missing approved_by or CEO words"
    if approved_by.lower() in ("agent", "coder", "em", "tpm", "bot", "auto", "unknown"):
        return False, f"invalid CEO approver identity: {approved_by!r}"
    return True, f"CEO release authorization verified for {candidate[:12]}"


def write_ceo_approval(
    root: Path,
    candidate: str,
    approved_by: str,
    words: str,
    release_ver: str | None = None,
    approval_path: Path | None = None,
) -> Path:
    """Create a commit-bound, HMAC-signed CEO release authorization record."""
    if not SHA_RE.fullmatch(candidate):
        raise ValueError("candidate must be a full 40-char commit SHA")
    if not approved_by.strip() or not words.strip():
        raise ValueError("approved_by and words are required")
    key = _load_ceo_approval_key()
    if not key:
        raise ValueError(
            "SWBP_CEO_APPROVAL_KEY or SWBP_CEO_APPROVAL_KEY_FILE is required to issue a trusted CEO approval"
        )
    rec: dict[str, object] = {
        "version": 1,
        "commit": candidate,
        "approved_by": approved_by.strip(),
        "words": words.strip(),
    }
    if release_ver is not None:
        rec["release_version"] = str(release_ver)
    checksum = _digest(rec)
    envelope: dict[str, object] = {
        "checksum": checksum,
        "hmac": hmac.new(key.encode("utf-8"), checksum.encode("utf-8"), hashlib.sha256).hexdigest(),
        "record": rec,
    }
    path = approval_path or (root / APPROVAL_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(envelope, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_deploy_dir(root: Path, candidate: str, deploy_dir: Path, cfg: dict | None = None) -> tuple[bool, str]:
    """Verify every file in `deploy_dir` matches the exact committed bytes of `candidate`."""
    if not deploy_dir.is_dir() or deploy_dir.is_symlink():
        return False, f"deployment directory missing or invalid: {deploy_dir}"
    deploy_cfg = (cfg or {}).get("deploy") if isinstance(cfg, dict) else None
    asset_map = deploy_cfg.get("asset_map") if isinstance(deploy_cfg, dict) else None

    expected: dict[str, str] = {}
    if isinstance(asset_map, dict) and asset_map:
        for dest_rel, src_rel in asset_map.items():
            blob = subprocess.run(
                ["git", "show", f"{candidate}:{src_rel}"],
                cwd=root, capture_output=True,
            )
            if blob.returncode != 0:
                return False, f"configured deploy asset {src_rel} missing in commit {candidate[:12]}"
            expected[dest_rel] = _sha256_bytes(blob.stdout)
    else:
        # Default: every file present in deploy_dir must match the same relative path in candidate.
        ls = _git(root, "ls-tree", "-r", "--name-only", candidate)
        if ls.returncode != 0:
            return False, f"cannot list files in commit {candidate[:12]}"
        tracked = set(ls.stdout.splitlines())
        for path in sorted(deploy_dir.rglob("*")):
            if path.is_symlink():
                return False, f"symlink not allowed in deployment directory: {path.relative_to(deploy_dir)}"
            if path.is_file():
                rel = path.relative_to(deploy_dir).as_posix()
                if rel not in tracked:
                    return False, f"unexpected file in deployment directory not in commit {candidate[:12]}: {rel}"
                blob = subprocess.run(["git", "show", f"{candidate}:{rel}"], cwd=root, capture_output=True)
                if blob.returncode != 0:
                    return False, f"cannot read {rel} from commit {candidate[:12]}"
                expected[rel] = _sha256_bytes(blob.stdout)
        if not expected:
            return False, "deployment directory is empty"

    actual: dict[str, str] = {}
    for path in sorted(deploy_dir.rglob("*")):
        if path.is_symlink():
            return False, f"symlink not allowed in deployment directory: {path.relative_to(deploy_dir)}"
        if path.is_file():
            rel = path.relative_to(deploy_dir).as_posix()
            actual[rel] = _sha256_bytes(path.read_bytes())

    missing = sorted(set(expected) - set(actual))
    if missing:
        return False, f"missing deployment asset(s): {', '.join(missing[:5])}"
    extra = sorted(set(actual) - set(expected))
    if extra:
        return False, f"unexpected deployment asset(s): {', '.join(extra[:5])}"
    modified = [rel for rel in sorted(expected) if actual[rel] != expected[rel]]
    if modified:
        return False, f"modified deployment asset(s) differ from commit {candidate[:12]}: {', '.join(modified[:5])}"
    return True, f"verified {len(actual)} deployment asset(s) match {candidate[:12]}"


def evaluate(
    root: Path,
    *,
    commit: str | None = None,
    rev_spec: str | None = None,
    require_origin_main: bool = False,
    fetch: bool = True,
    require_ceo_approval: bool | None = None,
    approval_file: Path | None = None,
    deploy_dir: Path | None = None,
    enforce_guard: bool = True,
) -> dict:
    """Run all release eligibility checks fail-closed and return a structured verdict."""
    checks: dict[str, dict] = {}
    failures: list[str] = []

    def record(name: str, ok: bool, detail: str) -> bool:
        checks[name] = {"ok": ok, "detail": detail}
        if not ok:
            failures.append(f"{name}: {detail}")
        return ok

    ok, detail, candidate = _check_clean_and_commit(root, commit)
    record("clean_commit", ok, detail)
    if not candidate:
        return {"eligible": False, "candidate": "", "checks": checks, "failures": failures}

    cfg: dict | None = None
    if (root / release_version.CONFIG_FILE).is_file():
        try:
            cfg, _ = release_version.load_config(root)
        except release_version.VersionError as exc:
            record("release_config", False, str(exc))

    ok, detail = _check_manifest(root)
    record("manifest", ok, detail)

    req_host = list((cfg or {}).get("required_host_checks") or [])
    ok, detail, _ = _check_readiness(root, candidate, req_host)
    record("readiness", ok, detail)

    ok_spec, spec_err, effective_rev_spec = _resolve_guard_rev_spec(root, candidate, rev_spec, cfg)
    if not ok_spec:
        record("role_integrity", False, spec_err)
    else:
        ok, detail = _check_guard_and_adherence(root, effective_rev_spec, enforce_guard=enforce_guard)
        record("role_integrity", ok, detail)

    ok, detail = _check_design_approvals(root)
    if detail:
        record("design_approvals", ok, detail)

    ok, detail, release_ver = _check_version_consistency(root)
    record("version_consistency", ok, detail)

    # Explicit flags can add a requirement. Neither configuration level can
    # cancel a requirement set by the other.
    deploy = (cfg or {}).get("deploy")
    if (require_ceo_approval or (cfg or {}).get("require_ceo_approval")
            or (isinstance(deploy, dict) and deploy.get("require_ceo_approval"))):
        ok, detail = verify_ceo_approval(root, candidate, release_ver, approval_file)
        record("ceo_approval", ok, detail)

    if require_origin_main:
        ok, detail = _check_origin_main(root, candidate, fetch=fetch)
        record("origin_main", ok, detail)

    if deploy_dir is not None:
        ok, detail = verify_deploy_dir(root, candidate, deploy_dir, cfg)
        record("deploy_assets", ok, detail)

    return {
        "eligible": len(failures) == 0,
        "candidate": candidate,
        "release_version": release_ver,
        "checks": checks,
        "failures": failures,
    }


def _main_approve(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Issue an HMAC-signed CEO release authorization record")
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--commit", default="HEAD", help="Commit ref/SHA to authorize (default: HEAD)")
    ap.add_argument("--approved-by", required=True, help="Human CEO approver identity")
    ap.add_argument("--words", required=True, help="Explicit CEO release authorization words")
    ap.add_argument("--release-version", default=None, help="Release version (auto-detected if omitted)")
    ap.add_argument("--approval-file", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    root = args.root.resolve()
    rp = _git(root, "rev-parse", "--verify", f"{args.commit}^{{commit}}")
    if rp.returncode != 0:
        print(f"approve-release: cannot resolve commit {args.commit}", file=sys.stderr)
        return 1
    candidate = rp.stdout.strip()
    rel_ver = args.release_version
    if rel_ver is None and (root / release_version.CONFIG_FILE).is_file():
        try:
            rel_ver = release_version.inspect_versions(root, rev=candidate)["current"]
        except release_version.VersionError as exc:
            print(f"approve-release: {exc}", file=sys.stderr)
            return 1
    try:
        out_path = write_ceo_approval(
            root,
            candidate,
            args.approved_by,
            args.words,
            release_ver=rel_ver,
            approval_path=args.approval_file,
        )
    except ValueError as exc:
        print(f"approve-release: {exc}", file=sys.stderr)
        return 1
    payload = {"ok": True, "commit": candidate, "release_version": rel_ver, "approval_file": str(out_path)}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"approve-release: signed CEO approval for {candidate[:12]} -> {out_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "approve":
        return _main_approve(raw_argv[1:])

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--commit", default=None, help="Expected candidate commit SHA")
    ap.add_argument("--rev-spec", default=None, help="Commit range/rev for guard and adherence checks")
    ap.add_argument("--require-origin-main", action="store_true")
    ap.add_argument("--no-fetch", action="store_true", help="Do not fetch origin/main before comparing")
    ap.add_argument("--require-ceo-approval", action="store_true")
    ap.add_argument("--approval-file", type=Path, default=None)
    ap.add_argument("--deploy-dir", type=Path, default=None)
    ap.add_argument("--enforce-guard", action="store_true", default=True, help="Enforce check-app-guard findings (default: enabled)")
    ap.add_argument("--no-enforce-guard", dest="enforce_guard", action="store_false", help="Advisory-only guard mode")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(raw_argv)

    result = evaluate(
        args.root.resolve(),
        commit=args.commit,
        rev_spec=args.rev_spec,
        require_origin_main=args.require_origin_main,
        fetch=not args.no_fetch,
        require_ceo_approval=True if args.require_ceo_approval else None,
        approval_file=args.approval_file,
        deploy_dir=args.deploy_dir,
        enforce_guard=args.enforce_guard,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        status = "ELIGIBLE" if result["eligible"] else "BLOCKED"
        print(f"release-eligibility: {status} at {result['candidate'][:12] or 'unknown'}")
        for name, item in result["checks"].items():
            mark = "OK" if item["ok"] else "FAIL"
            print(f"  [{mark}] {name}: {item['detail']}")
    return 0 if result["eligible"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
