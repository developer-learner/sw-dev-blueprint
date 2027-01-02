#!/usr/bin/env python3
"""Who may do another role's work, and the record that the CEO said so (D-319).

In a milestone the coder writes the code. Anyone else who writes it, or hands
the coder finished code, needs the CEO's yes first. This keeps that yes in
`.pipeline-exceptions.jsonl`, committed with the app, and lets the freeze and the
build ask for it. The roles count, not which model holds them.

  record --kind K --files F... --why TEXT --by WHO --approved "CEO'S WORDS"
      K is supplied-code (a brief carries finished code), direct-change (code
      written outside the coder), or method (another agreed step changed).
      It covers the milestone that is open, or the next one.
  record ... --found-late [--approved ...] [--spec N]
      A breach discovered afterwards. It is reported and permits nothing in a build.
      With --approved it may be released, for exactly that kind and those files.
      Nothing clears an audit that did not finish.
  direct [--lanes "src/"]
      Exit 1 and name each commit of the open milestone that changed the app's
      code, was not made by the coder, and has no approval. The first freeze counts.
  list [--spec N]
  verdict [--spec N]
      The two verdicts of a milestone, as recorded at its acceptance (D-329).

The record says what the CEO was reported to have said. It cannot prove it:
everything here runs as one user. It turns a silent substitution into a stopped
build or a false statement signed into history.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

try:    # reuses immutable git reads within one process; some test copies carry this file alone
    from authorship import run_git as _run_git
except ImportError:
    _run_git = None

RECORD = Path(".pipeline-exceptions.jsonl")
KINDS = ("supplied-code", "direct-change", "method")
SCOPES = ("milestone", "standalone")
CLASSIFICATIONS = (
    "normal_coder",
    "prior_authorized_milestone",
    "prior_authorized_standalone",
    "retrospectively_accepted_breach",
    "unapproved_breach",
)
CODE_ROLES = {"coder", "pipeline"}   # pipeline: the shell restoring a rejected attempt
VERDICTS = Path(".pipeline-adherence.json")   # written by adherence_audit.py --gate, committed with the app
REPORTS = Path(".pipeline-reports.json")   # what the CEO was told, by `swbp report`, committed with the app (D-333)
RULES = ("followed", "excepted", "not proven", "broken", "not audited")
STOPS = ("broken", "not audited")   # neither accepted nor released
VERSION, LEDGER = Path("scripts/.approved/VERSION"), Path(".pipeline-completions.json")
FIELDS = {"kind": str, "files": list, "why": str, "by": str, "approved": str, "found_late": bool,
          "spec": int, "after": int, "date": str}   # after: the last finished spec when it was written
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_AUTH_ID = re.compile(r"^[0-9a-f]{12}$")
_PLACEHOLDER_TEXT = frozenset({"", "n/a", "na", "none", "tbd", "todo", "unknown", "same", "yes", "ok", "approved"})
_WILDCARD_ACTORS = frozenset({"", "*", "any", "anyone", "all", "everybody", "everyone"})
_GENERIC_ROLES = frozenset({"human", "supervisor", "tpm", "em", "coder", "pipeline", "agent", "assistant", "model", "user"})
_MILESTONE_BOUNDARY = re.compile(r"^\[(?:refreeze v\d+|success\] spec v\d+)")


def _is_valid_rel_file(value: object) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and not value.startswith("/")
            and not value.endswith("/") and ".." not in Path(value).parts and not any(c in value for c in "*?["))


def is_standalone(row: dict) -> bool:
    """True when `row` is a standalone prior authorization outside any milestone (D-347)."""
    return row.get("scope") == "standalone"


def parse_iso_ts(value: object) -> datetime.datetime | None:
    """Parse a timezone-aware ISO-8601 timestamp (date-only strings are rejected)."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or ("T" not in text and " " not in text):
        return None
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None and dt.utcoffset() is not None else None


def repo_identity(root: Path) -> str:
    """Canonical repository identifier: normalized origin slug when present, else repo root folder name."""
    done = subprocess.run(["git", "config", "--get", "remote.origin.url"], cwd=root, capture_output=True, text=True)
    url = done.stdout.strip() if done.returncode == 0 else ""
    if url:
        cleaned = url.rstrip("/")
        if cleaned.endswith(".git"):
            cleaned = cleaned[:-4]
        for pattern in (r"^[^@]+@[^:]+:(.+)$", r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/]+/(.+)$"):
            match = re.match(pattern, cleaned)
            if match:
                return match.group(1).strip("/").lower()
        return Path(cleaned).name.lower()
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            cwd=root, capture_output=True, text=True)
    if common.returncode == 0 and common.stdout.strip():
        common_path = Path(common.stdout.strip())
        if common_path.name == ".git":
            return common_path.parent.name.lower()
    return root.resolve().name.lower()


def repo_root_commit(root: Path, rev: str = "HEAD") -> str:
    """Root commit SHA on the first-parent lineage of `rev` (binds authorization to one repo history)."""
    lines = [line.strip() for line in git(root, "rev-list", "--max-parents=0", "--first-parent", rev).splitlines() if line.strip()]
    return lines[-1] if lines else ""


def commit_metadata(root: Path, sha: str) -> dict[str, str]:
    """Commit hash, timestamp, Git author, and Swbp trailers for `sha`."""
    raw = git(
        root, "log", "-1",
        "--format=%H%x1f%cI%x1f%an%x1f%ae%x1f"
        "%(trailers:key=Swbp-Actor,valueonly,separator=%x2c)%x1f"
        "%(trailers:key=Swbp-Role,valueonly,separator=%x2c)%x1f"
        "%(trailers:key=Swbp-Model,valueonly,separator=%x2c)%x1f"
        "%(trailers:key=Swbp-Auth,valueonly,separator=%x2c)%x1f"
        "%(trailers:key=Swbp-Work,valueonly,separator=%x2c)",
        sha,
    ).rstrip("\r\n")
    parts = raw.split("\x1f")
    while len(parts) < 9:
        parts.append("")
    return {
        "sha": parts[0].strip(),
        "committed_at": parts[1].strip(),
        "author_name": parts[2].strip(),
        "author_email": parts[3].strip(),
        "actor": parts[4].strip(),
        "role": parts[5].strip(),
        "model": parts[6].strip(),
        "auth_id": parts[7].strip(),
        "work": parts[8].strip(),
    }


def actor_matches(authorized_by: str, meta: dict[str, str]) -> tuple[bool, str]:
    """Verify that the commit's concrete actor matches the authorized actor (generic roles fail closed)."""
    auth = authorized_by.strip().lower()
    if auth in _WILDCARD_ACTORS or auth in _GENERIC_ROLES:
        return False, "blank, wildcard, or generic-role authorized actor"
    actor_t = meta.get("actor", "").strip().lower()
    role = meta.get("role", "").strip().lower()
    raw_model = meta.get("model", "").strip().lower()
    model = "" if raw_model in ("", "unset") else raw_model
    an = meta.get("author_name", "").strip().lower()
    ae = meta.get("author_email", "").strip().lower()
    af = f"{an} <{ae}>" if an and ae else an or ae
    auth_parts = [p.strip() for p in auth.split(",") if p.strip()]

    if actor_t:
        if actor_t in _GENERIC_ROLES:
            return False, f"ambiguous generic Swbp-Actor trailer {meta.get('actor')!r}"
        if auth == actor_t:
            return True, ""
        return False, f"actor mismatch (authorized {authorized_by!r}, commit Swbp-Actor {meta.get('actor')!r})"

    if role and model:
        accepted = {f"{role}, {model}", f"{role}/{model}", f"{role}:{model}", f"{role} ({model})"}
        if auth in accepted or (len(auth_parts) == 2 and auth_parts[0] == role and auth_parts[1] == model):
            return True, ""
        return False, f"actor mismatch (authorized {authorized_by!r}, commit {role}, {model})"

    if role:
        if len(auth_parts) >= 2:
            if auth_parts[0] == role and auth_parts[1] not in _GENERIC_ROLES and auth_parts[1] in {an, ae, af}:
                return True, ""
            return False, f"actor mismatch (authorized {authorized_by!r}, commit role {role!r} without matching model/author)"
        if auth in {an, ae, af}:
            return True, ""
        return False, f"ambiguous commit identity (role {role!r} without Swbp-Model; authorized {authorized_by!r})"

    if auth in {an, ae, af}:
        return True, ""
    return False, (
        f"actor mismatch (authorized {authorized_by!r}, commit has no Swbp-Role/Model trailers; "
        f"author {meta.get('author_name')} <{meta.get('author_email')}>)"
    )


def work_matches(row: dict, meta: dict[str, str], *, require_trailer: bool) -> tuple[bool, str]:
    """Verify that a commit explicitly binds to the authorized work/auth_id (D-347)."""
    aid = str(row.get("auth_id", "")).strip().lower()
    work = str(row.get("work", "")).strip().lower()
    commit_aid = meta.get("auth_id", "").strip().lower()
    commit_work = meta.get("work", "").strip().lower()
    if commit_aid and commit_aid != aid:
        return False, f"commit Swbp-Auth {meta.get('auth_id')!r} does not match {row.get('auth_id')!r}"
    if commit_work and commit_work != work:
        return False, f"commit Swbp-Work {meta.get('work')!r} does not match {row.get('work')!r}"
    if require_trailer and not (commit_aid == aid or commit_work == work):
        return False, f"commit lacks work binding trailer (expected Swbp-Auth: {row.get('auth_id')} or Swbp-Work: {row.get('work')})"
    return True, ""


def validate_standalone(row: dict) -> tuple[bool, str]:
    """Validate structural integrity of a standalone prior authorization row (D-347)."""
    if not is_standalone(row):
        return False, "not a standalone authorization"
    if row.get("found_late") is not False:
        return False, "standalone authorization cannot set found_late=true"
    if row.get("kind") != "direct-change":
        return False, f"standalone authorization requires kind='direct-change' (got {row.get('kind')!r})"
    if row.get("spec") != 0:
        return False, f"standalone authorization must have spec=0, not {row.get('spec')!r}"
    approved = row.get("approved")
    if not isinstance(approved, str) or not approved.strip() or approved.strip().lower() in _PLACEHOLDER_TEXT:
        return False, "missing or placeholder CEO consent"
    by = row.get("by")
    if not isinstance(by, str) or not by.strip() or by.strip().lower() in _WILDCARD_ACTORS or by.strip().lower() in _GENERIC_ROLES:
        return False, "authorized actor must name a specific actor/model or email, not a generic role"
    why = row.get("why")
    if not isinstance(why, str) or not why.strip():
        return False, "missing rationale (--why)"
    work = row.get("work")
    if not isinstance(work, str) or not work.strip():
        return False, "missing work scope (--work-ref / work)"
    auth_id = row.get("auth_id")
    if not isinstance(auth_id, str) or not _AUTH_ID.fullmatch(auth_id):
        return False, "missing or malformed auth_id"
    repo = row.get("repo")
    if not isinstance(repo, str) or not repo.strip():
        return False, "missing repository binding (repo)"
    repo_root = row.get("repo_root")
    if not isinstance(repo_root, str) or not _SHA40.fullmatch(repo_root):
        return False, "missing or malformed repo_root commit SHA"
    base = row.get("base")
    if not isinstance(base, str) or not _SHA40.fullmatch(base):
        return False, "missing or malformed base commit SHA"
    files = row.get("files")
    if not isinstance(files, list) or not files:
        return False, "standalone authorization must name explicit files"
    for f in files:
        if not _is_valid_rel_file(f):
            return False, f"invalid file scope entry: {f!r}"
    consented_dt = parse_iso_ts(row.get("consented_at"))
    recorded_dt = parse_iso_ts(row.get("recorded_at"))
    if consented_dt is None:
        return False, "missing or invalid consented_at ISO-8601 timestamp with timezone"
    if recorded_dt is None:
        return False, "missing or invalid recorded_at ISO-8601 timestamp with timezone"
    if consented_dt > recorded_dt:
        return False, "consented_at cannot be later than recorded_at"
    after_edit = row.get("recorded_after_edit", False)
    if type(after_edit) is not bool:
        return False, "recorded_after_edit must be a boolean"
    commits = row.get("commits")
    if commits is not None:
        if not isinstance(commits, list) or not commits or not all(isinstance(c, str) and _SHA40.fullmatch(c) for c in commits):
            return False, "commits must be a non-empty list of 40-char commit SHAs"
    if after_edit:
        if not commits:
            return False, "recorded_after_edit requires explicit commits binding"
        if not consented_dt < recorded_dt:
            return False, "recorded_after_edit requires consented_at strictly earlier than recorded_at"
        evidence = row.get("prior_consent_evidence")
        if not isinstance(evidence, str) or not evidence.strip() or evidence.strip().lower() in _PLACEHOLDER_TEXT:
            return False, "recorded_after_edit requires non-placeholder prior_consent_evidence"
    return True, ""


def standalone_auth_history(root: Path, tip: str) -> tuple[dict[str, str], set[str]]:
    """Return `(first_commit_by_auth_id, mutated_auth_ids)` across `tip`'s history.

    Any standalone authorization row whose canonical JSON changes after introduction
    (or appears more than once in a commit) is marked mutated and rejected so scope
    cannot be expanded retroactively under an earlier introduction commit (D-347).
    """
    first_commit: dict[str, str] = {}
    canonical_body: dict[str, str] = {}
    mutated: set[str] = set()
    shas = git(root, "log", "--reverse", "--format=%H", tip, "--", RECORD.as_posix()).split()
    for sha in shas:
        text = content(root, RECORD, sha) or ""
        seen_in_commit: set[str] = set()
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or not is_standalone(row):
                continue
            aid = row.get("auth_id")
            if not isinstance(aid, str):
                continue
            body = json.dumps(row, sort_keys=True, ensure_ascii=False)
            if aid in seen_in_commit:
                mutated.add(aid)
            seen_in_commit.add(aid)
            if aid not in first_commit:
                first_commit[aid] = sha
                canonical_body[aid] = body
            elif canonical_body[aid] != body:
                mutated.add(aid)
    return first_commit, mutated


def has_milestone_boundary(root: Path, earlier: str, later: str) -> bool:
    """True if any commit in `earlier..later` is a milestone refreeze or acceptance boundary."""
    subjects = git(root, "log", "--format=%s", f"{earlier}..{later}").splitlines()
    return any(_MILESTONE_BOUNDARY.match(subj.strip()) for subj in subjects)


def _first_pre_edit_consumer(
    root: Path,
    row: dict,
    auth_commit: str,
    tip: str,
    lanes: list[str] | None,
) -> str:
    """First non-coder build-lane commit in `auth_commit..tip` matching `row` (range-independent)."""
    pathspec = lanes or list(row["files"])
    log_out = git(
        root, "log", "--reverse", "--no-merges",
        "--format=%H%x1f%(trailers:key=Swbp-Role,valueonly,separator=%x2c)%x1f"
        "%(trailers:key=Swbp-Operation,valueonly,separator=%x2c)",
        f"{auth_commit}..{tip}", "--", *pathspec,
    )
    for line in log_out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\x1f", 2)
        if len(parts) != 3:
            continue
        csha, role_, op_ = parts
        if role_.strip().lower() in CODE_ROLES or op_.strip().lower() == "automated-versioning":
            continue
        if has_milestone_boundary(root, auth_commit, csha):
            continue
        cfiles = [f for f in git(root, "show", "--name-only", "--format=", csha, "--", *pathspec).splitlines() if f]
        if not cfiles or set(cfiles) - set(row["files"]):
            continue
        cmeta = commit_metadata(root, csha)
        if not actor_matches(row["by"], cmeta)[0]:
            continue
        if not work_matches(row, cmeta, require_trailer=True)[0]:
            continue
        return csha
    return ""


def classify_standalone_commit(
    root: Path,
    sha: str,
    files: list[str],
    tip: str,
    all_rows: list[dict],
    told_rows: list[dict],
    auth_commits: dict[str, str],
    mutated_auth_ids: set[str] | None = None,
    lanes: list[str] | None = None,
) -> dict[str, object]:
    """Classify a non-coder, non-milestone build-lane commit (D-347).

    Returns a dict with `classification` in:
      - `prior_authorized_standalone` (requires pre-edit Git commit ancestry)
      - `retrospectively_accepted_breach`
      - `unapproved_breach`
    """
    full_sha = git(root, "rev-parse", f"{sha}^{{commit}}").strip()
    meta = commit_metadata(root, full_sha)
    current_repo = repo_identity(root)
    current_repo_root = repo_root_commit(root, tip)
    mutated = mutated_auth_ids or set()

    standalone_rows = [r for r in all_rows if is_standalone(r)]
    id_counts = Counter(r.get("auth_id") for r in standalone_rows if isinstance(r.get("auth_id"), str))
    reasons: list[str] = []

    for row in standalone_rows:
        aid = row.get("auth_id")
        if isinstance(aid, str) and id_counts[aid] > 1:
            reasons.append(f"duplicate standalone auth_id {aid}")
            continue
        if isinstance(aid, str) and aid in mutated:
            reasons.append(f"standalone authorization {aid} was modified after introduction; immutable records cannot be expanded")
            continue
        ok, why = validate_standalone(row)
        if not ok:
            reasons.append(why)
            continue
        if row["repo_root"] != current_repo_root or row["repo"].strip().lower() != current_repo:
            reasons.append(
                f"repository mismatch (authorized {row['repo']}@{row['repo_root'][:9]}, "
                f"current {current_repo}@{current_repo_root[:9]})"
            )
            continue
        extra = sorted(set(files) - set(row["files"]))
        if extra:
            reasons.append(f"unauthorized file(s) outside scope: {', '.join(extra)}")
            continue
        actor_ok, actor_why = actor_matches(row["by"], meta)
        if not actor_ok:
            reasons.append(actor_why)
            continue
        auth_commit = auth_commits.get(aid, "")
        if not auth_commit:
            reasons.append(f"standalone authorization {aid} not found in commit history")
            continue
        if auth_commit == full_sha:
            reasons.append("same-commit self-approval is not allowed")
            continue
        if row.get("recorded_after_edit"):
            reasons.append(
                f"post-edit standalone record {aid} (self-declared consented_at={row['consented_at']}) "
                "cannot independently establish prior consent without pre-edit commit ancestry; "
                "use --found-late --approved for retrospective release acceptance"
            )
            continue
        pinned = row.get("commits")
        work_ok, work_why = work_matches(row, meta, require_trailer=pinned is None)
        if not work_ok:
            reasons.append(work_why)
            continue
        if not contains(root, full_sha, auth_commit):
            reasons.append(
                f"standalone authorization {aid} was committed after {full_sha[:9]} (pre-edit commit ancestry required)"
            )
            continue
        if has_milestone_boundary(root, auth_commit, full_sha):
            reasons.append(f"milestone boundary between standalone authorization {aid} and {full_sha[:9]}")
            continue
        if pinned is not None:
            if full_sha not in pinned:
                reasons.append(f"commit {full_sha[:9]} not pinned in standalone authorization {aid}")
                continue
        else:
            consumer = _first_pre_edit_consumer(root, row, auth_commit, tip, lanes)
            if consumer and consumer != full_sha:
                reasons.append(f"standalone authorization {aid} already consumed by commit {consumer[:9]}")
                continue
        return {
            "classification": "prior_authorized_standalone",
            "auth_id": aid,
            "by": row["by"],
            "recorded_after_edit": False,
            "consented_at": row["consented_at"],
            "recorded_at": row["recorded_at"],
            "approved": row["approved"],
            "reasons": [],
        }

    retro = yes_to(told_rows, "direct-change", files)
    if retro:
        return {
            "classification": "retrospectively_accepted_breach",
            "auth_id": "",
            "by": meta.get("role") or meta.get("author_name") or "not recorded",
            "recorded_after_edit": False,
            "approved": retro,
            "reasons": [],
        }

    return {
        "classification": "unapproved_breach",
        "auth_id": "",
        "by": meta.get("role") or meta.get("author_name") or "not recorded",
        "recorded_after_edit": False,
        "approved": "",
        "reasons": list(dict.fromkeys(reasons)),
    }


def git(root: Path, *args: str) -> str:
    if _run_git is None:
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout
    done = _run_git(root, *args, text=True)
    done.check_returncode()
    return done.stdout


def content(root: Path, path: Path, rev: str = "") -> str | None:
    """The file in the checkout, or in `rev`: what is judged for release is the
    revision released, not what happens to lie in the folder (D-333)."""
    if not rev:
        if (root / path).is_symlink():
            raise ValueError(f"{path} is a link")
        return (root / path).read_text() if (root / path).is_file() else None
    entry = git(root, "ls-tree", "--full-tree", rev, "--", path.as_posix()).split()
    if not entry:
        return None
    if entry[0] not in ("100644", "100755"):
        raise ValueError(f"{path} is a link")
    return git(root, "cat-file", "blob", entry[2])


def frozen(root: Path, rev: str = "") -> int:
    return int(content(root, VERSION, rev) or 0)


def finished(root: Path) -> int:
    """The newest spec version that was built and accepted."""
    text = content(root, LEDGER)
    return max(map(int, json.loads(text)["specs"]), default=0) if text else 0


def records(root: Path, rev: str = "") -> list[dict]:
    rows = [json.loads(line) for line in (content(root, RECORD, rev) or "").splitlines() if line.strip()]
    for row in rows:
        if not isinstance(row, dict) or any(type(row.get(k)) is not t for k, t in FIELDS.items()):
            raise ValueError(f"unreadable row in {RECORD}: {row}")
    return rows


def yes_to(rows: list[dict], kind: str, files: list[str]) -> str:
    """The CEO's words on exactly this, or "". Each file has to be named, under
    this kind: a yes to something else, or to nothing in particular, is no yes (D-333)."""
    named = {file: row["approved"].strip() for row in rows if row["kind"] == kind and row["approved"].strip()
             for file in row["files"]}
    return " / ".join(dict.fromkeys(named[file] for file in files)) if files and set(files) <= set(named) else ""


def contains(root: Path, later: str, earlier: str) -> bool:
    done = subprocess.run(["git", "merge-base", "--is-ancestor", earlier, later], cwd=root, capture_output=True, text=True)
    if done.returncode not in (0, 1):
        raise ValueError(f"the history cannot be read: {done.stderr.strip()[:200]}")
    return done.returncode == 0


def acceptances(root: Path, spec: int, rev: str) -> list[str]:
    """Every [success] commit of `spec` in the history of `rev`, wherever it was made."""
    rows = [line.split(" ", 1) for line in git(root, "log", "--topo-order", "--format=%H %s", rev).splitlines()]
    return [sha for sha, subject in rows if re.match(rf"\[success\] spec v{spec}\b", subject)]


def candidate_of(root: Path, success: str) -> str:
    """The tested revision a [success] commit was put on: what an approval or a report is bound to."""
    return git(root, "rev-parse", f"{success}^").strip()


def rivals(root: Path, spec: int, success: str, rev: str) -> list[str]:
    """Other work accepted under the same number: neither contains the other."""
    return [sha for sha in acceptances(root, spec, rev)
            if not contains(root, success, sha) and not contains(root, sha, success)]


def brought_in(root: Path, spec: int, rev: str) -> set[str] | None:
    """A squash can bring other work in under a number that was accepted here: then the completion row at `rev`
    is not the one of any acceptance in the history. The revisions that work was tested and reported as, or None."""
    row, known = accepted(root, spec, rev), acceptances(root, spec, rev)
    if row is None or not known or row in [accepted(root, spec, sha) for sha in known]:
        return None
    return own_names(root, spec, rev, [verdict(root, spec, sha) for sha in known])


def own_names(root: Path, spec: int, rev: str, others: list[dict | None]) -> set[str]:
    """What a squashed work is called in its own records: not in those that `others` left there."""
    said, report = verdict(root, spec, rev), report_for(root, spec, rev)
    names = {report["candidate"]} if report else set()
    if said and said not in others and isinstance(said.get("judged"), str):
        names.add(said["judged"])
    return names


def report_for(root: Path, spec: int, rev: str) -> dict | None:
    """The report about the very work that the completion row at `rev` describes."""
    row = mark(accepted(root, spec, rev))
    return next((report for report in reports_of(root, spec, rev) if report["accepted"] == row), None)


def settled(rows: list[dict], n: int) -> str:
    """The CEO's words on the breach told in row `n`: in it, or given for the same thing afterwards."""
    return rows[n]["approved"].strip() or yes_to([r for r in rows[n + 1:] if r["found_late"]], rows[n]["kind"], rows[n]["files"])


def for_this_work(root: Path, rows: list[dict], spec: int, success: str, rev: str) -> list[dict]:
    """The rows that speak of the work accepted in `success`. Only where a number stands for two
    works does this matter: then a yes counts for the one it was given for, and one that does not
    say which counts for neither (D-333)."""
    others, squash = rivals(root, spec, success, rev), brought_in(root, spec, rev)
    if not others and squash is None:
        return rows
    mine = {candidate_of(root, sha) for sha in acceptances(root, spec, rev)
            if contains(root, success, sha) and not any(contains(root, other, sha) for other in others)}
    theirs = {candidate_of(root, sha) for sha in others} | (squash or set())
    had, they_had = records(root, success), [row for sha in others for row in records(root, sha)]
    out = []
    for row in rows:
        if not row["found_late"]:    # given while it was built: it is on record where that build ended
            out += [row] if row in had and row not in they_had else []
        elif row.get("work") in mine:
            out.append(row)
        elif row.get("work") not in theirs:
            out.append({**row, "approved": ""})
    return out


def verdict(root: Path, spec: int | None, rev: str = "") -> dict | None:
    """What was recorded when `spec` was judged, or None. Never a guess."""
    try:
        row = json.loads(content(root, VERDICTS, rev) or "{}")["specs"].get(str(spec))
        return row if row is None or (row["rules"] in RULES and isinstance(row["tests"], str) and all(
            isinstance(row[k], list) for k in ("confirmed", "suspected", "insufficient", "approved"))) else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def accepted(root: Path, spec: int, rev: str) -> dict | None:
    """The completion row of `spec` at `rev`: what was accepted, file by file. A squash keeps it."""
    text = content(root, LEDGER, rev)
    return json.loads(text)["specs"].get(str(spec)) if text else None


def mark(row: dict | None) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def reports_of(root: Path, spec: int, rev: str) -> list[dict]:
    """Every report about `spec` committed up to `rev`, the one that counts first. A report that was
    taken out again still counts as it last stood: a correction replaces it, removal does not."""
    rows: list[dict] = []
    for at in [rev, *git(root, "log", "--full-history", "--format=%H", rev, "--", REPORTS.as_posix()).split()]:
        try:
            row = json.loads(content(root, REPORTS, at) or '{"specs": {}}')["specs"].get(str(spec))
            if row is None or row in rows:
                continue
            if not all(isinstance(row[k], str) for k in ("text", "sha256", "candidate", "accepted")) or not all(
                    isinstance(row[k], list) for k in ("false", "unclear")) or not isinstance(row["evidence"]["stopped"], list):
                raise ValueError("a field has the wrong form")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            if rows:
                continue    # an older one that was put right
            raise ValueError(f"unreadable row for v{spec} in {REPORTS}: {exc}") from exc
        rows.append(row)
    return rows


def report_of(root: Path, spec: int, rev: str) -> dict | None:
    return next(iter(reports_of(root, spec, rev)), None)


def two_verdicts(row: dict | None) -> list[str]:
    """Tests and rules, apart: the one says nothing about the other."""
    if row is None:
        return ["Two verdicts", "  TESTS: see below", "  BLUEPRINT RULES: NOT AUDITED. No verdict was recorded; this is not compliance"]
    says = {"followed": "followed, as far as the record shows", "excepted": "followed, with exceptions you approved",
            "not proven": "NOT PROVEN. Nothing confirmed, but read what follows",
            "broken": "BROKEN. Not accepted, whatever the tests say",
            "not audited": "NOT AUDITED. The audit did not finish; this is not compliance"}
    out = ["Two verdicts", f"  TESTS: {row['tests']}", f"  BLUEPRINT RULES: {says[row['rules']]}"]
    for kind, title in (("confirmed", "CONFIRMED BREACH"), ("suspected", "SUSPECTED"), ("insufficient", "EVIDENCE MISSING"),
                        ("approved", "approved exception")):
        out += [f"    {title}: {text}" for text in row[kind]]
    return out


def approved_files(root: Path, kind: str) -> set[str]:
    """Files the CEO excepted for the milestone now open, or about to start."""
    since = finished(root)
    return {file for row in records(root)
            if row["kind"] == kind and row["approved"].strip() and not row["found_late"] and row["after"] == since
            and not is_standalone(row)
            for file in row["files"]}


def blob_of(root: Path, rev: str, name: str) -> str:
    entry = git(root, "ls-tree", "--full-tree", rev, "--", name).split() if rev else []
    return entry[2] if entry else ""


def merged_spec(root: Path, sha: str) -> list[str]:
    """Files of the frozen spec that a merge put together itself (D-333). A freeze is one whole: all of
    tests/ and scripts/.approved/, on the checksum list or not. A merge may take one side's, never a
    mixture, even when each line, or each file, stood on some side. Git's own clean joining of two
    freezes is a mixture too: nobody froze the result. Named are the files that differ from the nearest side."""
    parents = git(root, "log", "-1", "--format=%P", sha).split()
    if len(parents) < 2:
        return []
    apart = [[n for n in git(root, "diff-tree", "-r", "--name-only", "-z", side, sha, "--",
                             "tests", VERSION.parent.as_posix(), ".swbp-release.json").split("\0") if n] for side in parents]
    return sorted(min(apart, key=len))


def merged_code(root: Path, sha: str, lanes: list[str]) -> list[str]:
    """Files under `lanes` to which the merge itself gave content that neither side had, or
    from which it took what every side kept (D-333). What came in with a side is judged where
    it was made; choosing between the sides, line by line, adds nothing."""
    parents = git(root, "log", "-1", "--format=%P", sha).split()
    # Only a file that differs from every parent can hold something of the merge's own.
    names = [n for n in git(root, "diff-tree", "-c", "-r", "--name-only", "-z", "--no-commit-id", sha, "--", *lanes).split("\0") if n]
    if len(parents) < 2 or not names:
        return []

    def blob(rev: str, name: str) -> str:
        return blob_of(root, rev, name)

    def lines(rev: str, name: str) -> Counter:
        found = blob(rev, name)
        data = subprocess.run(["git", "cat-file", "blob", found], cwd=root, check=True, capture_output=True).stdout if found else b""
        return Counter(line.rstrip() for line in data.decode("utf-8", "replace").splitlines() if line.strip())

    common = subprocess.run(["git", "merge-base", "--octopus", *parents], cwd=root, capture_output=True, text=True)
    if common.returncode not in (0, 1):    # 1: the sides share no history
        raise ValueError(f"the merge {sha[:9]} cannot be read: {common.stderr.strip()[:200]}")
    base = common.stdout.split()[0] if common.stdout.strip() else ""
    # What git makes of the two sides alone, renames included. An older git cannot say; then the lines decide.
    again = subprocess.run(["git", "merge-tree", "--write-tree", *parents], cwd=root, capture_output=True, text=True) \
        if len(parents) == 2 else None
    plain = again.stdout.split()[0] if again and again.returncode in (0, 1) and again.stdout.strip() else ""

    def own(name: str) -> bool:
        if plain and blob(plain, name) == blob(sha, name):
            return False
        now, before, sides = lines(sha, name), lines(base, name), [lines(parent, name) for parent in parents]
        for line in set(now).union(*sides):
            counts = [side[line] for side in sides]
            joined = sum(counts) - (len(counts) - 1) * before[line]
            if not min(joined, *counts) <= now[line] <= max(joined, *counts):
                return True
        return False
    return sorted(name for name in names if own(name))


def direct_changes(root: Path, lanes: list[str]) -> list[dict[str, object]]:
    """Commits on this line since the open milestone's first freeze that changed
    `lanes` and that neither the coder nor the shell made. The work a merge brings
    is judged where it was made; what the merge itself adds is judged here,
    whatever role it claims: the build never makes a merge."""
    since = finished(root)
    start = ""
    for row in git(root, "log", "--first-parent", "--format=%H %s", "-E", r"--grep=^\[refreeze v[0-9]+").splitlines():
        found = re.match(r"(\w+) \[refreeze v(\d+)", row)
        if found and int(found[2]) > since:
            start = found[1]
    if not start:
        return []
    before = [f"^{sha}" for sha in git(root, "log", "-1", "--format=%P", start).split()]    # the freeze itself counts
    out = git(root, "log", "--first-parent", "--no-merges", "--format=%h%x1f%s%x1f"
              "%(trailers:key=Swbp-Role,valueonly,separator=%x2c)%x1f"
              "%(trailers:key=Swbp-Operation,valueonly,separator=%x2c)", "HEAD", *before, "--", *lanes)
    changes = []
    for line in out.splitlines():
        sha, subject, role, op = line.split("\x1f")
        role_l = role.strip().lower()
        op_l = op.strip().lower()
        if op_l == "automated-versioning" or subject.startswith("[release-version]"):
            import release_version
            ok, reason = release_version.verify_commit(root, sha)
            if ok:
                continue
            changes.append({"sha": sha, "subject": subject,
                            "role": f"automated-versioning INVALID ({reason})",
                            "files": git(root, "show", "--name-only", "--format=", sha, "--", *lanes).split("\n")[:-1]})
            continue
        if role_l not in CODE_ROLES:
            changes.append({"sha": sha, "subject": subject, "role": role.strip() or "not recorded",
                            "files": git(root, "show", "--name-only", "--format=", sha, "--", *lanes).split("\n")[:-1]})
    for line in git(root, "log", "--first-parent", "--merges", "--format=%h%x1f%s", "HEAD", *before).splitlines():
        sha, subject = line.split("\x1f")
        files = merged_code(root, sha, lanes)
        if files:
            changes.append({"sha": sha, "subject": subject, "role": "in a merge", "files": files})
    return changes


def work_meant(root: Path, args: argparse.Namespace) -> str:
    """The accepted work a late row speaks of, or "" while nothing was accepted under that number."""
    spec = frozen(root) if args.spec is None else args.spec
    known = acceptances(root, spec, "HEAD")
    known = [sha for sha in known if not any(contains(root, other, sha) for other in known if other != sha)]
    if args.work:
        known = [sha for sha in known if sha.startswith(args.work)]
    if len(known) > 1 or (args.work and not known):
        raise ValueError(f"v{spec} was accepted on more than one branch, or not in {args.work or 'one place'}: say which with "
                         f"--work and its [success] commit: {', '.join(sha[:12] for sha in acceptances(root, spec, 'HEAD'))}")
    return candidate_of(root, known[0]) if known else ""


def record(root: Path, args: argparse.Namespace) -> None:
    standalone = bool(getattr(args, "standalone", False))
    if standalone:
        if args.found_late:
            raise ValueError("--standalone and --found-late are mutually exclusive")
        if args.kind != "direct-change":
            raise ValueError("--standalone requires --kind direct-change")
        if args.spec is not None:
            raise ValueError("--spec cannot be used with --standalone (standalone work is not bound to a milestone)")
        if args.work:
            raise ValueError("--work is only for --found-late; use --work-ref with --standalone")
        if frozen(root) > finished(root):
            raise ValueError("--standalone is only for work outside an open milestone; omit --standalone for the open milestone")
    else:
        if getattr(args, "recorded_after_edit", False) or getattr(args, "commits", None) or getattr(args, "prior_consent_evidence", ""):
            raise ValueError("--recorded-after-edit, --commits, and --prior-consent-evidence require --standalone")
        if getattr(args, "consented_at", "") or getattr(args, "work_ref", "") or getattr(args, "repo", ""):
            raise ValueError("--consented-at, --work-ref, and --repo require --standalone")
    if not args.found_late and not args.approved.strip():
        raise ValueError("--approved needs the CEO's own words. Ask first; a breach already made is --found-late")
    if args.work and not args.found_late:
        raise ValueError("--work is only for a breach found late")
    if args.spec is not None and not args.found_late:
        raise ValueError("--spec is only for a breach found late: an approval covers the open or the next milestone")
    for text in (args.why, args.by):
        if not text.strip():
            raise ValueError("--why and --by may not be empty")
    if args.kind != "method" and not args.files:
        raise ValueError(f"--files must name each file for {args.kind}")
    for file in args.files:
        if not _is_valid_rel_file(file):
            raise ValueError(f"name one file, not {file}")
    existing = records(root)   # never append to a record that cannot be read
    if standalone:
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        recorded_at = now_utc.isoformat().replace("+00:00", "Z")
        consented_at = (args.consented_at or "").strip() or recorded_at
        repo = (args.repo or "").strip().lower() or repo_identity(root)
        repo_root = repo_root_commit(root, "HEAD")
        base = git(root, "rev-parse", "HEAD^{commit}").strip()
        work_ref = (args.work_ref or "").strip() or args.why.strip()
        commits_resolved: list[str] | None = None
        if args.commits:
            commits_resolved = [git(root, "rev-parse", "--verify", f"{c}^{{commit}}").strip() for c in args.commits]
            commits_resolved = list(dict.fromkeys(commits_resolved))
        seed = json.dumps({
            "repo": repo, "repo_root": repo_root, "base": base, "by": args.by.strip(),
            "files": sorted(set(args.files)), "work": work_ref, "consented_at": consented_at,
            "recorded_at": recorded_at, "n": len(existing),
        }, sort_keys=True)
        auth_id = hashlib.sha256(seed.encode()).hexdigest()[:12]
        row: dict[str, object] = {
            "date": now_utc.date().isoformat(),
            "spec": 0,
            "after": finished(root),
            "scope": "standalone",
            "auth_id": auth_id,
            "repo": repo,
            "repo_root": repo_root,
            "base": base,
            "kind": args.kind,
            "files": sorted(set(args.files)),
            "by": args.by.strip(),
            "why": args.why.strip(),
            "work": work_ref,
            "approved": args.approved.strip(),
            "consented_at": consented_at,
            "recorded_at": recorded_at,
            "found_late": False,
        }
        if commits_resolved is not None:
            row["commits"] = commits_resolved
        if args.recorded_after_edit:
            row["recorded_after_edit"] = True
            row["prior_consent_evidence"] = (args.prior_consent_evidence or "").strip()
        ok, err = validate_standalone(row)
        if not ok:
            raise ValueError(err)
        if args.recorded_after_edit:
            consented_dt = parse_iso_ts(consented_at)
            assert consented_dt is not None
            for csha in commits_resolved or []:
                cdt = parse_iso_ts(commit_metadata(root, csha)["committed_at"])
                if cdt is None or consented_dt > cdt:
                    raise ValueError(
                        f"consented_at ({consented_at}) is after commit {csha[:9]} ({commit_metadata(root, csha)['committed_at']}); "
                        "cannot record as prior authorization — use --found-late for retrospective acceptance"
                    )
        with (root / RECORD).open("a") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
        if args.recorded_after_edit:
            hint = " — historical post-edit note only (does not establish pre-edit ancestry for release; use --found-late --approved for retrospective release acceptance)"
        elif commits_resolved:
            hint = ""
        else:
            hint = f" — include trailer 'Swbp-Auth: {auth_id}' or 'Swbp-Work: {work_ref}' in the edit commit"
        print(f"recorded: standalone prior authorization ({auth_id}), {args.kind}, {', '.join(row['files'])}{hint}")
        return
    work = work_meant(root, args) if args.found_late else ""
    row = {"date": datetime.date.today().isoformat(), "spec": frozen(root) if args.spec is None else args.spec,
           "after": finished(root), "kind": args.kind, "files": sorted(set(args.files)), "by": args.by, "why": args.why,
           "approved": args.approved, "found_late": args.found_late, **({"work": work} if work else {})}
    with (root / RECORD).open("a") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"recorded: {'breach found late' if args.found_late else 'approved exception'}, {args.kind}, "
          f"{', '.join(row['files']) or 'the whole milestone'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("record")
    add.add_argument("--kind", choices=KINDS, required=True)
    add.add_argument("--files", nargs="*", default=[])
    add.add_argument("--why", required=True)
    add.add_argument("--by", required=True, help="the role that did or will do the work, and the model")
    add.add_argument("--approved", default="", help="the CEO's own words")
    add.add_argument("--found-late", action="store_true")
    add.add_argument("--spec", type=int)
    add.add_argument("--work", default="", help="with --found-late, where two branches accepted the number: the [success] commit meant")
    add.add_argument("--standalone", action="store_true", help="CEO prior authorization for a standalone direct edit outside any milestone (D-347)")
    add.add_argument("--repo", default="", help="with --standalone, override canonical repo slug (defaults to git origin or repo folder)")
    add.add_argument("--work-ref", default="", help="with --standalone, specific work/change scope identifier (defaults to --why)")
    add.add_argument("--consented-at", default="", help="with --standalone, ISO-8601 timestamp with TZ when the CEO gave consent")
    add.add_argument("--recorded-after-edit", action="store_true", help="with --standalone, record genuine prior CEO consent after the edit commit")
    add.add_argument("--commits", nargs="+", default=None, help="with --standalone, explicit commit SHA(s) bound to this authorization")
    add.add_argument("--prior-consent-evidence", default="", help="with --standalone --recorded-after-edit, recorded context for prior consent (self-declared under single-user trust model)")
    direct = commands.add_parser("direct")
    direct.add_argument("--lanes", default="src/")
    said = commands.add_parser("verdict")
    said.add_argument("--spec", type=int)
    show = commands.add_parser("list")
    show.add_argument("--spec", type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            record(args.root, args)
        elif args.command == "verdict":
            spec = frozen(args.root) if args.spec is None else args.spec
            print("\n".join([f"spec v{spec}", *two_verdicts(verdict(args.root, spec))]))
        elif args.command == "list":
            print(json.dumps([r for r in records(args.root) if args.spec in (None, r["spec"])], indent=2))
        else:
            allowed = approved_files(args.root, "direct-change")
            open_changes = [c for c in direct_changes(args.root, args.lanes.split()) if set(c["files"]) - allowed]
            for c in open_changes:
                print(f"{c['sha']} {c['subject']} (role: {c['role']}): {', '.join(sorted(set(c['files']) - allowed))}")
            return 1 if open_changes else 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"role-exceptions: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
