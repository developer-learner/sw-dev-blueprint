"""Resolve a Blueprint release without ever switching the builder worktree.

A successful freeze already records the immutable builder in its commit.
That is also the recovery record in a new clone, before task state exists.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SHA = re.compile(r"[0-9a-f]{40}")
BUILDER = Path(__file__).resolve().parents[1]


def git(*args, cwd=BUILDER):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True,
                                   env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).strip()


def resolve(ref):
    return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")


def latest():
    if "origin" not in git("remote").splitlines():
        return resolve("refs/heads/main")
    # Take an immutable answer from this fetch even when several apps start
    # together. Never trust the currently checked-out branch or stale tracking ref.
    git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin",
        "refs/heads/main:refs/remotes/origin/main")
    return resolve("refs/remotes/origin/main")


BOUNDARY = r"^\[(refreeze v[0-9]+|success)\]"


def boundary_heads(app):
    """The newest boundary on every line of history reachable from HEAD.

    A pull request merge has several parents (D-265). Following only the first
    missed a milestone that finished, or was frozen, on the merged branch."""
    heads = []
    while True:
        row = git("log", "-1", "--topo-order", "--format=%H%n%s%n%(trailers:key=Swbp-Plane,valueonly)",
                  "--extended-regexp", "--grep=" + BOUNDARY, "HEAD",
                  *("^" + commit for commit, _, _ in heads), cwd=app)
        if not row:
            return heads
        commit, subject, *planes = row.splitlines()
        if len(planes) > 1:
            raise ValueError("ambiguous milestone revision")
        heads.append((commit, subject, planes[0] if planes else ""))


def spec_of(subject):
    match = re.match(r"\[(?:refreeze|success\] spec) v([0-9]+)", subject)
    return int(match.group(1)) if match else 0


def committed_success(app, version):
    """A squash merge drops the [success] commit but keeps its tracked record."""
    shown = subprocess.run(["git", "show", "HEAD:.pipeline-completions.json"],
                           cwd=app, capture_output=True, text=True)
    if shown.returncode:
        return False
    try:
        return str(version) in json.loads(shown.stdout)["specs"]
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError("unreadable committed completion ledger") from error


def last_boundary(app):
    if subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=app, stdout=subprocess.DEVNULL).returncode:
        return "", "", ""
    heads = boundary_heads(app)
    if not heads:
        return "", "", ""
    newest = max(spec_of(subject) for _, subject, _ in heads)
    heads = [head for head in heads if spec_of(head[1]) == newest]
    # Diverged lines at one version: unfinished work wins, so a merge can
    # never release a builder that a freeze still depends on.
    frozen = [head for head in heads if head[1].startswith("[refreeze v")]
    if len({plane for _, _, plane in frozen}) > 1:
        raise ValueError("ambiguous milestone revision")
    commit, subject, plane = (frozen or heads)[0]
    if frozen and committed_success(app, newest):
        subject = f"[success] spec v{newest}"
    return commit, subject, plane


# Written by refreeze.sh between a preview and its apply, not by a run.
PREVIEW = ("last-preview-sha", "refreeze-")


def finished_checkpoint(state, subject):
    """True when history records the success this checkpoint led up to (D-265).

    Success removes the checkpoint only where the run happened. A milestone
    landed from a VM leaves an older host checkpoint behind. Tasks without an
    older recorded spec may be in flight and are never treated as finished."""
    if not subject.startswith("[success]"):
        return False
    tasks = state / "tasks"
    if not tasks.is_dir() or not any(tasks.iterdir()):
        return True
    spec = state / "spec_version"
    version = spec.read_text().strip() if spec.is_file() else ""
    return version.isdigit() and int(version) < spec_of(subject)


def set_aside(state, gitdir):
    leftovers = [path for path in state.iterdir() if not path.name.startswith(PREVIEW)]
    archive = Path(tempfile.mkdtemp(prefix="swbp-stale-", dir=gitdir)) / state.name
    archive.mkdir()
    for path in leftovers:
        path.rename(archive / path.name)
    print(f"swbp: finished milestone's leftover checkpoint archived in {archive}", file=sys.stderr)


def choose(app, command, requested, args):
    pin = app / ".swbp"
    if pin.is_symlink():
        raise ValueError("invalid .swbp")
    lines = pin.read_text().splitlines() if pin.exists() else []
    refs = [line[4:].strip() for line in lines if line.startswith("ref=")]
    tracks = [line for line in lines if line.startswith("track=")]
    if len(refs) > 1 or tracks not in ([], ["track=main"]):
        raise ValueError("invalid .swbp")
    ref = refs[0] if refs else ""
    if not ref and not requested:
        raise ValueError("no builder ref: pass --ref or configure .swbp")
    state = app / ".pipeline-state"
    lock = state / "plane-sha"
    if state.is_symlink() or lock.is_symlink():
        raise ValueError("unsafe checkpoint path")
    active = lock.read_text().strip() if lock.exists() else ""
    if lock.exists() and not SHA.fullmatch(active):
        raise ValueError("invalid plane-sha checkpoint")
    commit, subject, prior = last_boundary(app)
    gitdir = Path(git("rev-parse", "--absolute-git-dir", cwd=app))
    cancelled = gitdir / "swbp-cancelled"
    if active and finished_checkpoint(state, subject):
        active = ""
        if command in ("refreeze", "orchestrate") and "--diff" not in args:
            set_aside(state, gitdir)
        in_flight = False
    else:
        in_flight = (state / "tasks").is_dir() and any((state / "tasks").iterdir())
    abandoned = cancelled.exists() and cancelled.read_text().strip() == commit
    if subject.startswith("[refreeze v") and not abandoned:
        frozen = prior or ref
        if not SHA.fullmatch(frozen) or (active and active != frozen):
            raise ValueError("inconsistent or missing builder on frozen milestone")
        active = frozen
    if not active and in_flight:
        raise ValueError("active tasks missing a builder checkpoint")
    if command == "cancel":
        if not active:
            raise ValueError("no active milestone")
        if git("status", "--porcelain", cwd=app):
            raise ValueError("preserve or commit local edits before cancellation")
        if state.exists():
            archive = Path(tempfile.mkdtemp(prefix="swbp-cancelled-", dir=gitdir))
            state.rename(archive / state.name)
            print(f"checkpoint archived in {archive}", file=sys.stderr)
        with tempfile.NamedTemporaryFile(mode="w", dir=gitdir, delete=False) as marker:
            marker.write(commit + "\n")
        os.replace(marker.name, cancelled)
        return "cancelled"
    if active:
        if ((requested and requested != "main" and resolve(requested) != active)
                or (ref and ref != "main" and ref != active)):
            raise ValueError(f"mid-milestone plane adoption forbidden (D-168): resume {active}")
        return active
    if abandoned and command == "orchestrate":
        raise ValueError("refreeze before starting a cancelled milestone")
    if command == "refreeze" and (ref == "main" or SHA.fullmatch(ref)):
        release = latest()
        if requested and requested != "main" and resolve(requested) != release:
            raise ValueError("new milestones must use current main")
        previous = ref if ref != "main" else prior
        if SHA.fullmatch(previous):
            try:
                git("merge-base", "--is-ancestor", previous, release)
            except subprocess.CalledProcessError as error:
                raise ValueError(f"main {release} does not verifiably include {previous}") from error
        git("cat-file", "-e", release + ":scripts/milestone_plane.py")
        migrate = "--diff" not in args and (ref != release or not tracks)
        return release + (" migrate" if migrate else "")
    target = requested or ref
    if target == "main":
        return latest()
    return target if SHA.fullmatch(target) else resolve(target)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["latest"]:
            print(latest())
        else:
            print(choose(Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4:]))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"swbp: {error}. Cannot verify builder revision; keeping current state.")
