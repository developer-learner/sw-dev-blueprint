#!/usr/bin/env python3
"""Deterministic, explicitly authorized Blueprint automated release numbering.

Performs strictly bounded mechanical version bumps with zero LLM calls:
- Reads app-specific release targets from `.swbp-release.json` (guarded by check-app-guard).
- Computes the next release version from authoritative state and verifies all targets agree.
- Rejects dirty working trees, symlinks, path traversal, ambiguous/missing matches,
  conflicting versions, unrelated edits, and concurrent release conflicts.
- Records each bump in `.pipeline-release-versions.jsonl` and commits via `swbp_commit`
  with `Swbp-Role: pipeline` and `Swbp-Operation: automated-versioning`.
- Provides `verify_commit(root, sha)` so `adherence_audit.py` and `role_exceptions.py`
  independently prove that a versioning commit touched ONLY configured release fields.
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG_FILE = Path(".swbp-release.json")
LEDGER_FILE = Path(".pipeline-release-versions.jsonl")
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
INT_RE = re.compile(r"^\d+$")
ALLOWED_SCHEMES = ("integer", "semver")
ALLOWED_PARTS = ("patch", "minor", "major")


class VersionError(ValueError):
    """Fail-closed error for automated release numbering."""


def git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, errors="replace"
    )
    if done.returncode != 0:
        raise VersionError(f"git {' '.join(args[:2])} failed: {done.stderr.strip()[:200]}")
    return done.stdout


PROTECTED_PREFIXES = (
    "tests/",
    "scripts/.approved/",
    ".git/",
    ".githooks/",
    ".github/",
    ".measurement/",
    ".cache/",
    ".pipeline-state/",
    ".swbp-evidence/",
)
PROTECTED_EXACT = frozenset({
    ".swbp",
    ".swbp-release.json",
    ".gate-paths",
    ".gitignore",
    "conftest.py",
})


def _validate_target_path(rel: str) -> str:
    """Validate and reject protected, metadata, traversal, or non-portable target paths."""
    if not isinstance(rel, str) or not rel.strip():
        raise VersionError("empty path in release config")
    if rel != rel.strip() or "\x00" in rel or "\\" in rel or rel.startswith("/"):
        raise VersionError(f"unsafe target path: {rel!r}")
    if any(c in rel for c in "*?[]"):
        raise VersionError(f"glob characters not allowed in target path: {rel!r}")
    raw_parts = rel.split("/")
    if any(p in ("", ".", "..") for p in raw_parts):
        raise VersionError(f"indirect or traversal path not allowed: {rel!r}")
    parts = tuple(raw_parts)
    norm = "/".join(parts)
    if (
        norm in PROTECTED_EXACT
        or norm.startswith(PROTECTED_PREFIXES)
        or norm.startswith(".pipeline-")
        or (len(parts) == 1 and (norm.startswith("test_") or norm.endswith("_test.py")))
    ):
        raise VersionError(f"protected or metadata path forbidden as release target: {norm!r}")
    return norm


def _safe_relpath(root: Path, rel: str, *, allow_missing: bool = False, target_only: bool = False) -> Path:
    if target_only:
        rel = _validate_target_path(rel)
    else:
        if not isinstance(rel, str) or not rel.strip():
            raise VersionError("empty path in release config")
        if rel.startswith("/") or "\\" in rel or ".." in Path(rel).parts or any(c in rel for c in "*?[]"):
            raise VersionError(f"unsafe target path: {rel!r}")
    full = root / rel
    # Reject symlinks anywhere along the path inside root.
    cur = root
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            raise VersionError(f"symlink not allowed in release target path: {rel}")
    root_real = root.resolve()
    full_real = full.resolve()
    try:
        full_real.relative_to(root_real)
    except ValueError as exc:
        raise VersionError(f"target path escapes repository root: {rel}") from exc
    if not allow_missing and not full.is_file():
        raise VersionError(f"release target file missing: {rel}")
    return full


MANIFEST_REL = "scripts/.approved/frozen-manifest"


def _verify_config_pinned(root: Path, cfg_sha: str, rev: str = "") -> None:
    """Fail closed if scripts/.approved/frozen-manifest exists and does not pin .swbp-release.json."""
    if rev:
        entry = git(root, "ls-tree", "--full-tree", rev, "--", MANIFEST_REL).split()
        if not entry:
            return
        if entry[0] not in ("100644", "100755"):
            raise VersionError(f"{MANIFEST_REL} is not a regular file at {rev[:12]}")
        mf_text = subprocess.run(
            ["git", "cat-file", "blob", entry[2]], cwd=root, check=True, capture_output=True
        ).stdout.decode("utf-8")
    else:
        mf_path = root / MANIFEST_REL
        if mf_path.is_symlink():
            raise VersionError(f"{MANIFEST_REL} cannot be a symlink")
        if not mf_path.is_file():
            return
        mf_text = mf_path.read_text(encoding="utf-8")
    expected = f"{cfg_sha}  {CONFIG_FILE.as_posix()}"
    if not any(line.strip() == expected for line in mf_text.splitlines()):
        where = f"at {rev[:12]}" if rev else "in checkout"
        raise VersionError(
            f"{CONFIG_FILE} is not pinned with matching SHA-256 in {MANIFEST_REL} {where} "
            "(possible config tampering outside TPM freeze)"
        )


def load_config(root: Path, rev: str = "") -> tuple[dict, str]:
    """Load and validate `.swbp-release.json` from checkout or a git revision."""
    if rev:
        entry = git(root, "ls-tree", "--full-tree", rev, "--", CONFIG_FILE.as_posix()).split()
        if not entry:
            raise VersionError(f"missing {CONFIG_FILE} at {rev[:12]}")
        if entry[0] not in ("100644", "100755"):
            raise VersionError(f"{CONFIG_FILE} is not a regular file at {rev[:12]}")
        raw_bytes = subprocess.run(
            ["git", "cat-file", "blob", entry[2]], cwd=root, check=True, capture_output=True
        ).stdout
    else:
        cfg_path = _safe_relpath(root, CONFIG_FILE.as_posix())
        raw_bytes = cfg_path.read_bytes()
    cfg_sha = hashlib.sha256(raw_bytes).hexdigest()
    _verify_config_pinned(root, cfg_sha, rev=rev)
    try:
        cfg = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise VersionError(f"unreadable {CONFIG_FILE}: {exc}") from exc
    if not isinstance(cfg, dict) or cfg.get("version") != 1:
        raise VersionError(f"{CONFIG_FILE} must be a JSON object with version=1")
    baseline = cfg.get("baseline_commit")
    if baseline is not None:
        if not isinstance(baseline, str) or not re.fullmatch(r"[0-9a-f]{40}", baseline):
            raise VersionError(f"{CONFIG_FILE} baseline_commit must be a 40-char lowercase hex commit SHA")
    scheme = cfg.get("scheme", "integer")
    if scheme not in ALLOWED_SCHEMES:
        raise VersionError(f"unsupported release scheme: {scheme!r}")
    targets = cfg.get("targets")
    if not isinstance(targets, list) or not targets:
        raise VersionError(f"{CONFIG_FILE} must define a non-empty 'targets' list")
    seen_files: set[tuple[str, str]] = set()
    for idx, t in enumerate(targets):
        if not isinstance(t, dict):
            raise VersionError(f"target[{idx}] must be an object")
        f = _validate_target_path(t.get("file", ""))
        pat = t.get("pattern")
        tmpl = t.get("template")
        if not isinstance(pat, str) or "(?P<ver>" not in pat:
            raise VersionError(f"target[{idx}] pattern must include named group (?P<ver>...)")
        if (
            not isinstance(tmpl, str)
            or tmpl.count("{ver}") != 1
            or "\n" in tmpl
            or "\r" in tmpl
        ):
            raise VersionError(
                f"target[{idx}] template must be a single line containing '{{ver}}' exactly once"
            )
        # Ensure template uses no other format fields besides {ver}.
        try:
            rendered_probe = tmpl.format(ver="1")
        except (KeyError, IndexError, ValueError) as exc:
            raise VersionError(f"target[{idx}] invalid template placeholders: {exc}") from exc
        if "{" in rendered_probe or "}" in rendered_probe:
            if tmpl.replace("{ver}", "1") != rendered_probe:
                raise VersionError(f"target[{idx}] template may only substitute {{ver}}")
        try:
            re.compile(pat, re.M)
        except re.error as exc:
            raise VersionError(f"target[{idx}] invalid regex: {exc}") from exc
        line_no = t.get("line")
        if line_no is not None and (not isinstance(line_no, int) or isinstance(line_no, bool) or line_no < 1):
            raise VersionError(f"target[{idx}] line must be a positive integer")
        key = (f, pat)
        if key in seen_files:
            raise VersionError(f"duplicate target rule for {f}")
        seen_files.add(key)
    return cfg, cfg_sha


def parse_version(ver: str, scheme: str) -> tuple[int, ...]:
    if scheme == "integer":
        if not INT_RE.fullmatch(ver):
            raise VersionError(f"invalid integer release version: {ver!r}")
        return (int(ver),)
    m = SEMVER_RE.fullmatch(ver)
    if not m:
        raise VersionError(f"invalid semver release version: {ver!r}")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def next_version(current: str, scheme: str, part: str = "patch") -> str:
    parsed = parse_version(current, scheme)
    if scheme == "integer":
        return str(parsed[0] + 1)
    major, minor, patch = parsed
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise VersionError(f"unsupported semver part: {part!r}")


def _extract_target_match(text: str, target: dict, scheme: str) -> tuple[int, str, str]:
    """Return (0-based line index, full matched line, extracted version) or raise VersionError."""
    pat = re.compile(target["pattern"])
    lines = text.splitlines()
    matches: list[tuple[int, str, str]] = []
    for idx, line in enumerate(lines):
        m = pat.fullmatch(line)
        if m:
            ver = m.group("ver")
            parse_version(ver, scheme)
            # Mathematical proof that template changes ONLY the version value:
            # rendering template with the matched version MUST equal the original line byte-for-byte.
            if target["template"].format(ver=ver) != line:
                raise VersionError(
                    f"{target['file']}:{idx + 1}: template would alter non-version text on matched line"
                )
            matches.append((idx, line, ver))
    if not matches:
        raise VersionError(f"{target['file']}: expected release pattern not found ({target['pattern']})")
    if len(matches) > 1:
        raise VersionError(
            f"{target['file']}: ambiguous release pattern matched {len(matches)} lines "
            f"({', '.join(str(i + 1) for i, _, _ in matches)})"
        )
    idx, line, ver = matches[0]
    expected_line = target.get("line")
    if expected_line is not None and (idx + 1) != expected_line:
        raise VersionError(
            f"{target['file']}: matched release line {idx + 1}, expected line {expected_line}"
        )
    expected_formatted = target["template"].format(ver=ver)
    if line != expected_formatted:
        raise VersionError(
            f"{target['file']}: line {idx + 1} ({line!r}) does not match template ({expected_formatted!r})"
        )
    return idx, line, ver


def _read_text(root: Path, rel: str, rev: str = "") -> str:
    if rev:
        entry = git(root, "ls-tree", "--full-tree", rev, "--", rel).split()
        if not entry:
            raise VersionError(f"{rel} missing at {rev[:12]}")
        if entry[0] not in ("100644", "100755"):
            raise VersionError(f"{rel} is not a regular file at {rev[:12]}")
        raw = subprocess.run(
            ["git", "cat-file", "blob", entry[2]], cwd=root, check=True, capture_output=True
        ).stdout
        return raw.decode("utf-8")
    return _safe_relpath(root, rel).read_text(encoding="utf-8")


def _authoritative_state_version(root: Path, cfg: dict, rev: str = "") -> str | None:
    """Read highest known release version from configured state file and ledger."""
    scheme = cfg.get("scheme", "integer")
    best: tuple[tuple[int, ...], str] | None = None

    def consider(ver: str | None) -> None:
        nonlocal best
        if not ver:
            return
        parsed = parse_version(ver, scheme)
        if best is None or parsed > best[0]:
            best = (parsed, ver)

    state_rel = cfg.get("state_file")
    if isinstance(state_rel, str) and state_rel.strip():
        try:
            raw = _read_text(root, state_rel, rev) if rev else (
                _safe_relpath(root, state_rel, allow_missing=True).read_text(encoding="utf-8")
                if (root / state_rel).is_file() else ""
            )
            if raw.strip():
                obj = json.loads(raw)
                if isinstance(obj, dict) and obj.get("current_version") is not None:
                    consider(str(obj["current_version"]))
        except VersionError:
            if rev:
                pass
            else:
                raise
        except (ValueError, KeyError, TypeError) as exc:
            raise VersionError(f"unreadable state_file {state_rel}: {exc}") from exc

    # Check tracked ledger file as well.
    try:
        ledger_raw = _read_text(root, LEDGER_FILE.as_posix(), rev) if rev else (
            _safe_relpath(root, LEDGER_FILE.as_posix(), allow_missing=True).read_text(encoding="utf-8")
            if (root / LEDGER_FILE).is_file() else ""
        )
    except VersionError:
        ledger_raw = ""
    for line in ledger_raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise VersionError(f"unreadable {LEDGER_FILE}: {exc}") from exc
        if isinstance(row, dict) and row.get("to") is not None:
            consider(str(row["to"]))

    return best[1] if best else None


def inspect_versions(root: Path, rev: str = "") -> dict:
    """Inspect all configured release targets and verify version consistency."""
    cfg, cfg_sha = load_config(root, rev)
    scheme = cfg.get("scheme", "integer")
    found: list[dict] = []
    versions: set[str] = set()
    for target in cfg["targets"]:
        text = _read_text(root, target["file"], rev)
        idx, line, ver = _extract_target_match(text, target, scheme)
        versions.add(ver)
        found.append({"file": target["file"], "line": idx + 1, "version": ver, "text": line})
    if len(versions) != 1:
        summary = ", ".join(f"{r['file']}={r['version']}" for r in found)
        raise VersionError(f"conflicting release numbers across configured targets: {summary}")
    current = next(iter(versions))
    state_ver = _authoritative_state_version(root, cfg, rev)
    if state_ver is not None and parse_version(state_ver, scheme) > parse_version(current, scheme):
        raise VersionError(
            f"concurrent release conflict: authoritative release state is {state_ver}, "
            f"ahead of target files ({current})"
        )
    return {
        "scheme": scheme,
        "current": current,
        "authoritative_state": state_ver,
        "config_sha256": cfg_sha,
        "targets": found,
        "config": cfg,
    }


def _replace_single_line(text: str, idx: int, old_line: str, new_line: str) -> str:
    ends_nl = text.endswith("\n")
    lines = text.splitlines()
    if lines[idx] != old_line:
        raise VersionError("unexpected file contents during replacement")
    lines[idx] = new_line
    return "\n".join(lines) + ("\n" if ends_nl else "")


def _check_remote_conflict(root: Path, cfg: dict, local_ver: str) -> None:
    """Verify origin/main does not have a newer release or diverged history."""
    remotes = git(root, "remote").splitlines()
    if "origin" not in remotes:
        raise VersionError("cannot check remote release conflict: no 'origin' remote")
    git(root, "fetch", "-q", "origin", "main")
    remote_sha = git(root, "rev-parse", "origin/main").strip()
    local_sha = git(root, "rev-parse", "HEAD").strip()
    if remote_sha != local_sha:
        # Check if remote is ancestor of local; if not, concurrent remote commits exist.
        anc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", remote_sha, local_sha],
            cwd=root, capture_output=True, text=True,
        )
        if anc.returncode != 0:
            raise VersionError(
                f"concurrent release conflict: origin/main ({remote_sha[:12]}) has commits not in HEAD ({local_sha[:12]})"
            )
    try:
        remote_info = inspect_versions(root, rev=remote_sha)
        scheme = cfg.get("scheme", "integer")
        if parse_version(remote_info["current"], scheme) > parse_version(local_ver, scheme):
            raise VersionError(
                f"concurrent release conflict: origin/main is already at release {remote_info['current']} "
                f"(local is {local_ver})"
            )
    except VersionError as exc:
        if "missing .swbp-release.json" not in str(exc):
            raise


def bump(
    root: Path,
    *,
    to_version: str | None = None,
    part: str = "patch",
    dry_run: bool = False,
    check_remote: bool = False,
    no_commit: bool = False,
) -> dict:
    """Execute deterministic automated release bump with zero LLM calls."""
    if git(root, "status", "--porcelain", "--untracked-files=all").strip():
        raise VersionError("working tree is not clean; commit or stash changes before automated version bump")

    git_dir = Path(git(root, "rev-parse", "--absolute-git-dir").strip())
    lock_path = git_dir / "swbp-release-version.lock"
    with lock_path.open("w") as lock_handle:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise VersionError("concurrent release conflict: another release-version operation is active") from None

        info = inspect_versions(root)
        cfg = info["config"]
        scheme = info["scheme"]
        current = info["current"]
        if check_remote:
            _check_remote_conflict(root, cfg, current)

        if to_version is not None:
            parse_version(to_version, scheme)
            if parse_version(to_version, scheme) <= parse_version(current, scheme):
                raise VersionError(f"target version {to_version} must be strictly greater than {current}")
            target_ver = to_version
        else:
            target_ver = next_version(current, scheme, part)

        # Compute exact file replacements in memory before touching disk.
        planned: dict[str, tuple[str, str, int, str, str]] = {}
        file_texts: dict[str, str] = {}
        for t in cfg["targets"]:
            rel = t["file"]
            text = file_texts.get(rel)
            if text is None:
                text = _read_text(root, rel)
            idx, old_line, ver = _extract_target_match(text, t, scheme)
            if ver != current:
                raise VersionError(f"conflicting version in {rel}: {ver} != {current}")
            new_line = t["template"].format(ver=target_ver)
            # Ensure the replacement line still matches the configured pattern with target_ver.
            m = re.fullmatch(t["pattern"], new_line)
            if not m or m.group("ver") != target_ver:
                raise VersionError(f"replacement line for {rel} does not round-trip its own pattern")
            updated = _replace_single_line(text, idx, old_line, new_line)
            file_texts[rel] = updated
            planned[f"{rel}:{idx + 1}"] = (rel, old_line, idx + 1, new_line, updated)

        changed_files = sorted(file_texts.keys())
        result = {
            "operation": "automated-versioning",
            "from": current,
            "to": target_ver,
            "scheme": scheme,
            "files": changed_files,
            "config_sha256": info["config_sha256"],
            "llm_calls": 0,
            "dry_run": dry_run,
        }
        if dry_run:
            return result

        # Atomic writes for every target file.
        for rel, new_text in file_texts.items():
            dest = _safe_relpath(root, rel)
            with tempfile.NamedTemporaryFile(
                mode="w", dir=dest.parent, encoding="utf-8", delete=False
            ) as tmp:
                tmp.write(new_text)
                tmp_name = tmp.name
            os.replace(tmp_name, dest)

        # Append immutable integrity ledger entry.
        base_sha = git(root, "rev-parse", "HEAD").strip()
        ledger_entry = {
            "version": 1,
            "operation": "automated-versioning",
            "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "base_commit": base_sha,
            "from": current,
            "to": target_ver,
            "scheme": scheme,
            "files": changed_files,
            "config_sha256": info["config_sha256"],
            "llm_calls": 0,
        }
        ledger_path = _safe_relpath(root, LEDGER_FILE.as_posix(), allow_missing=True)
        with ledger_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(ledger_entry, sort_keys=True) + "\n")

        # Update optional untracked/tracked state_file if configured under .measurement/.
        state_rel = cfg.get("state_file")
        if isinstance(state_rel, str) and state_rel.strip() and state_rel.startswith(".measurement/"):
            sp = _safe_relpath(root, state_rel, allow_missing=True)
            sp.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", dir=sp.parent, encoding="utf-8", delete=False
            ) as tmp:
                json.dump(
                    {
                        "version": 1,
                        "current_version": target_ver,
                        "previous_version": current,
                        "base_commit": base_sha,
                        "updated_at": ledger_entry["at"],
                    },
                    tmp,
                    sort_keys=True,
                    indent=2,
                )
                tmp.write("\n")
                tmp_name = tmp.name
            os.replace(tmp_name, sp)

        commit_files = [*changed_files, LEDGER_FILE.as_posix()]
        if no_commit:
            result["staged_files"] = commit_files
            return result

        # Commit through Blueprint's provenance broker with explicit automated-versioning trailers.
        broker = Path(__file__).resolve().parent / "git-provenance.sh"
        extra_trailers = "\n".join([
            "Swbp-Operation: automated-versioning",
            f"Swbp-Release-From: {current}",
            f"Swbp-Release-To: {target_ver}",
            f"Swbp-Release-Config-SHA256: {info['config_sha256']}",
        ])
        subject = f"[release-version] bump {current} -> {target_ver}"
        env = {**os.environ, "SWBP_EXTRA_TRAILERS": extra_trailers}
        # Honest no-LLM identity: never inherit a model name into automated-versioning commits.
        env.pop("SWBP_PROV_MODEL", None)
        cmd = [
            "bash", "-c",
            'source "$1"; shift; swbp_commit pipeline "$1" "${@:2}"',
            "--", str(broker), subject, *commit_files,
        ]
        done = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True)
        if done.returncode != 0:
            raise VersionError(f"provenance commit failed: {(done.stderr or done.stdout).strip()[:300]}")
        new_sha = git(root, "rev-parse", "HEAD").strip()
        # Self-verify the commit we just created!
        ok, reason = verify_commit(root, new_sha)
        if not ok:
            raise VersionError(f"post-commit verification failed: {reason}")
        result["commit"] = new_sha
        return result


def verify_commit(root: Path, sha: str) -> tuple[bool, str]:
    """Independently verify that `sha` is a strictly valid automated-versioning commit.

    Used by `adherence_audit.py`, `role_exceptions.py`, and `readiness.py` so a spoofed or
    tampered versioning commit (wrong author/model, unpinned config, or ANY unrelated edit)
    is rejected as a D-319 breach.
    """
    try:
        full_sha = git(root, "rev-parse", "--verify", f"{sha}^{{commit}}").strip()
        parents = git(root, "rev-list", "--parents", "-n", "1", full_sha).split()[1:]
        if len(parents) != 1:
            return False, "automated-versioning commit must have exactly one parent"
        parent = parents[0]

        def trailer(key: str) -> str:
            out = git(root, "log", "-1", f"--format=%(trailers:key={key},valueonly,separator=%x2c)", full_sha)
            return out.strip()

        author_email = git(root, "log", "-1", "--format=%ae", full_sha).strip().lower()
        if author_email != "swbp-pipeline-unset@swbp.invalid":
            return False, f"impersonated author email: {author_email!r} (expected swbp-pipeline-unset@swbp.invalid)"
        role = trailer("Swbp-Role").lower()
        model = trailer("Swbp-Model").lower()
        plane = trailer("Swbp-Plane")
        op = trailer("Swbp-Operation").lower()
        ver_from = trailer("Swbp-Release-From")
        ver_to = trailer("Swbp-Release-To")
        cfg_sha_trailer = trailer("Swbp-Release-Config-SHA256")
        if role != "pipeline" or op != "automated-versioning":
            return False, f"invalid trailers (role={role!r}, operation={op!r})"
        if model != "unset":
            return False, f"expected Swbp-Model=unset (0 LLM calls), got {model!r}"
        if not plane:
            return False, "missing Swbp-Plane trailer"
        if not ver_from or not ver_to:
            return False, "missing Swbp-Release-From or Swbp-Release-To trailer"

        # Verify .swbp-release.json is pinned in scripts/.approved/frozen-manifest at BOTH parent and commit.
        _, parent_cfg_sha = load_config(root, rev=parent)
        cfg, cfg_sha = load_config(root, rev=full_sha)
        if parent_cfg_sha != cfg_sha:
            return False, ".swbp-release.json cannot be modified inside an automated-versioning commit"
        if cfg_sha_trailer and cfg_sha_trailer != cfg_sha:
            return False, "Swbp-Release-Config-SHA256 does not match committed .swbp-release.json"
        # Config itself must not have been altered in the versioning commit.
        cfg_parent_entry = git(root, "ls-tree", "--full-tree", parent, "--", CONFIG_FILE.as_posix()).split()
        cfg_now_entry = git(root, "ls-tree", "--full-tree", full_sha, "--", CONFIG_FILE.as_posix()).split()
        if not cfg_parent_entry or cfg_parent_entry[2] != cfg_now_entry[2]:
            return False, ".swbp-release.json cannot be modified inside an automated-versioning commit"

        scheme = cfg.get("scheme", "integer")
        if parse_version(ver_to, scheme) <= parse_version(ver_from, scheme):
            return False, f"non-monotonic version bump: {ver_from} -> {ver_to}"

        changed = [
            p for p in git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", parent, full_sha).splitlines()
            if p
        ]
        target_files = {t["file"] for t in cfg["targets"]}
        allowed_files = target_files | {LEDGER_FILE.as_posix()}
        unexpected = sorted(set(changed) - allowed_files)
        if unexpected:
            return False, f"automated-versioning commit touched unconfigured file(s): {', '.join(unexpected)}"
        missing_targets = sorted(target_files - set(changed))
        if missing_targets:
            return False, f"automated-versioning commit missed configured target(s): {', '.join(missing_targets)}"

        # Reconstruct exact expected file content for every target from parent and compare byte-for-byte.
        expected_texts: dict[str, str] = {}
        for t in cfg["targets"]:
            rel = t["file"]
            before = expected_texts.get(rel)
            if before is None:
                before = _read_text(root, rel, rev=parent)
            idx, old_line, found_from = _extract_target_match(before, t, scheme)
            if found_from != ver_from:
                return False, f"{rel}: parent version {found_from!r} != Swbp-Release-From {ver_from!r}"
            new_line = t["template"].format(ver=ver_to)
            expected_texts[rel] = _replace_single_line(before, idx, old_line, new_line)

        for rel, expected in expected_texts.items():
            actual = _read_text(root, rel, rev=full_sha)
            if actual != expected:
                return False, f"{rel}: commit changed content outside configured release field"

        # Verify ledger entry if ledger changed.
        if LEDGER_FILE.as_posix() in changed:
            before_ledger = ""
            try:
                before_ledger = _read_text(root, LEDGER_FILE.as_posix(), rev=parent)
            except VersionError:
                before_ledger = ""
            after_ledger = _read_text(root, LEDGER_FILE.as_posix(), rev=full_sha)
            if not after_ledger.startswith(before_ledger):
                return False, f"{LEDGER_FILE} was rewritten instead of appended"
            added_lines = [ln for ln in after_ledger[len(before_ledger):].splitlines() if ln.strip()]
            if len(added_lines) != 1:
                return False, f"{LEDGER_FILE} must append exactly one record"
            entry = json.loads(added_lines[0])
            if (
                entry.get("operation") != "automated-versioning"
                or str(entry.get("from")) != ver_from
                or str(entry.get("to")) != ver_to
                or entry.get("llm_calls") != 0
            ):
                return False, f"{LEDGER_FILE} entry does not match commit trailers"

        return True, f"verified automated-versioning {ver_from} -> {ver_to}"
    except (VersionError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        return False, str(exc)


def verify_full(root: Path, plane: Path | None = None, workers: int = 1) -> int:
    """Run full-suite verification and seal readiness on a verified automated-versioning HEAD.

    Preserves the full-suite readiness mechanism from feat/version-bump without requiring
    an artificial coding milestone or synthetic [success] commit.
    """
    ok, detail = verify_commit(root, "HEAD")
    if not ok:
        raise VersionError(f"HEAD is not a verified automated-versioning commit: {detail}")
    if git(root, "status", "--porcelain", "--untracked-files=all").strip():
        raise VersionError("working tree is not clean")
    if not 1 <= workers <= 9:
        raise VersionError(f"--workers must be between 1 and 9, got {workers}")

    plane_dir = (plane or Path(__file__).resolve().parent.parent).resolve()
    readiness = str(plane_dir / "scripts/readiness.py")
    key = subprocess.check_output(
        [sys.executable, readiness, "begin", "full"], cwd=root, text=True
    ).strip()
    cache_dir = root / ".cache"
    cache_dir.mkdir(exist_ok=True)
    report_file = cache_dir / "test-report.json"
    if report_file.exists():
        report_file.unlink()

    if workers > 1:
        runner = subprocess.run(
            [
                sys.executable,
                str(plane_dir / "scripts/parallel-tests.py"),
                "--plane",
                str(plane_dir),
                "--workers",
                str(workers),
            ],
            cwd=root,
        )
        pytest_rc = runner.returncode
    else:
        runner = subprocess.run(
            [
                str(plane_dir / "scripts/sandbox-run.sh"),
                "--rw",
                ".cache",
                "--",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-p",
                "swbp_page_errors",
                "-p",
                "swbp_hung_test",
                "-p",
                "swbp_compare",
                "--rootdir=.",
                "--json-report",
                "--json-report-file=.cache/test-report.json",
                "tests/",
            ],
            cwd=root,
        )
        pytest_rc = runner.returncode

    verdict = subprocess.run(
        [sys.executable, str(plane_dir / "scripts/test-verdict.py"), str(pytest_rc)],
        cwd=root,
        text=True,
        capture_output=True,
    )
    verdict_rc = verdict.returncode
    obs = subprocess.run(
        [sys.executable, readiness, "observe", key, str(verdict_rc), str(pytest_rc), "whole-suite"],
        cwd=root,
    )
    if obs.returncode != 0:
        raise VersionError(f"readiness observe failed (rc={obs.returncode})")
    if verdict_rc != 0:
        print(f"release-version verify-full: FAIL (verdict_rc={verdict_rc}, pytest_rc={pytest_rc})", file=sys.stderr)
        return 1
    fin = subprocess.run([sys.executable, readiness, "finish-version-bump", key], cwd=root)
    if fin.returncode != 0:
        raise VersionError(f"readiness finish-version-bump failed (rc={fin.returncode})")
    print(f"release-version verify-full: PASS — full-suite readiness sealed ({detail})")
    return 0


def check_hardcoded_tests(root: Path) -> list[dict]:
    """Advisory scan: detect frozen tests that hardcode the current release number."""
    info = inspect_versions(root)
    ver = info["current"]
    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        return []
    findings: list[dict] = []
    # Match explicit release literal assertions (e.g. // release 188, RELEASE = "188").
    pat = re.compile(rf'(?:release\s+{re.escape(ver)}\b|RELEASE\s*=\s*["\']{re.escape(ver)}["\'])')
    for path in sorted(tests_dir.rglob("*.py")):
        if path.is_symlink():
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if pat.search(line):
                findings.append({
                    "file": path.relative_to(root).as_posix(),
                    "line": lineno,
                    "text": line.strip(),
                })
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path.cwd())
    sub = ap.add_subparsers(dest="command", required=True)

    p_bump = sub.add_parser("bump", help="Deterministically bump configured release fields")
    p_bump.add_argument("--to", dest="to_version", default=None)
    p_bump.add_argument("--part", choices=ALLOWED_PARTS, default="patch")
    p_bump.add_argument("--dry-run", action="store_true")
    p_bump.add_argument("--check-remote", action="store_true")
    p_bump.add_argument("--no-commit", action="store_true")
    p_bump.add_argument("--json", action="store_true")

    p_status = sub.add_parser("status", help="Inspect current release version and consistency")
    p_status.add_argument("--rev", default="")
    p_status.add_argument("--json", action="store_true")

    p_verify = sub.add_parser("verify", help="Verify an automated-versioning commit")
    p_verify.add_argument("commit")
    p_verify.add_argument("--json", action="store_true")

    p_vfull = sub.add_parser(
        "verify-full",
        help="Run full-suite verification and seal readiness on a verified automated-versioning HEAD",
    )
    p_vfull.add_argument("--plane", type=Path, default=None, help="Blueprint control-plane root")
    p_vfull.add_argument("--workers", type=int, default=1, help="Parallel worker count (1..9)")

    p_tests = sub.add_parser("check-tests", help="Warn on frozen tests hardcoding current release number")
    p_tests.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "status":
            info = inspect_versions(root, rev=args.rev)
            out = {k: v for k, v in info.items() if k != "config"}
            if args.json:
                print(json.dumps(out, indent=2))
            else:
                print(f"release {out['current']} ({out['scheme']}, {len(out['targets'])} target(s) consistent)")
            return 0
        if args.command == "verify":
            ok, reason = verify_commit(root, args.commit)
            if args.json:
                print(json.dumps({"ok": ok, "reason": reason, "commit": args.commit}))
            else:
                print(f"{'ok' if ok else 'REJECTED'}: {reason}")
            return 0 if ok else 1
        if args.command == "verify-full":
            return verify_full(root, plane=args.plane, workers=args.workers)
        if args.command == "check-tests":
            hits = check_hardcoded_tests(root)
            if args.json:
                print(json.dumps({"findings": hits}, indent=2))
            elif hits:
                for h in hits:
                    print(f"hardcoded release assertion: {h['file']}:{h['line']}: {h['text']}")
            else:
                print("no hardcoded release assertions found in tests/")
            return 1 if hits else 0
        if args.command == "bump":
            res = bump(
                root,
                to_version=args.to_version,
                part=args.part,
                dry_run=args.dry_run,
                check_remote=args.check_remote,
                no_commit=args.no_commit,
            )
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                prefix = "[dry-run] " if res["dry_run"] else ""
                sha = f" at {res['commit'][:12]}" if res.get("commit") else ""
                print(f"{prefix}release-version: bumped {res['from']} -> {res['to']} ({', '.join(res['files'])}){sha} [0 LLM calls]")
            return 0
    except VersionError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"release-version: REFUSED — {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
