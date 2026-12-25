#!/usr/bin/env bash
# sandbox-run.sh — run a command inside a disposable Podman container over the repo.
#
# D-30: the repo is mounted READ-ONLY; write access is granted per-lane with
# --rw. Lane violations and gate-tampering are therefore physically impossible
# in-loop, not merely detected — phase-gate.sh remains as the backstop for the
# interactive/human path. The control-plane manifest and the frozen spec get
# their out-of-band anchor for free: no agent can write the gate that polices
# it, nor the manifest, nor the frozen tests.
#
# D-53: this sandbox now runs ONLY pytest and smoke_check — the model calls
# that used to happen inside it (via containerized OpenCode) now happen on
# the host, before any container starts (scripts/llm-call.sh). Nothing in
# here talks to an LLM, so there is no LLM host/port wiring and no config to
# mount — that entire class of failure (D-52's stale mapping, D-50's
# version-pin drift) no longer has a place to occur. Network is fully
# disabled: the frozen suite exercises the app in-process (TestClient/ASGI
# transport, no real sockets), so untrusted generated code gets no
# exfiltration path. A project whose tests genuinely need network is a
# reason to revisit this, not a reason to assume it quietly.
#
# Usage: sandbox-run.sh [--rw <relpath>]... [--] <command...>
#        sandbox-run.sh --image     print the image tag this repo uses, then exit
#   --rw src        mount $REPO/src read-write (created if missing)
#   --rw .cache     e.g. for the pytest JSON report
# Never mountable rw: scripts/, .git/, .githooks/, tests/ (the frozen oracle),
# .pipeline-state/ (run counters). Container pids are capped (SANDBOX_PIDS_LIMIT,
# default 1024) so generated code cannot fork-bomb the VM.
# No --rw flags = fully read-only repo (test runs, smoke checks).
# Exit status: the command's own. 125 means the container never ran it (Podman
# is down, the image cannot be built, or podman's own failure, which is 125 too),
# so nobody may read it as a verdict on the code (D-299). 2 = refused arguments.
set -euo pipefail
trap 'exit 125' ERR

# The immutable-plane caller executes this helper from the CHILD project while
# the helper's own bytes live in the plane snapshot.  `$0` therefore identifies
# the control plane, not the repository whose code/tests must be sandboxed.
# Prefer the caller's Git root; retain the script-relative fallback for direct
# use outside a checkout.
if REPO="$(git rev-parse --show-toplevel 2>/dev/null)"; then
  REPO="$(cd "$REPO" && pwd -P)"
else
  REPO="$(cd "$(dirname "$0")/.." && pwd -P)"
fi
# D-222: the builder owns the sandbox recipe. The canonical, pinned
# Containerfile lives next to this script in the plane (snapshot root, or the
# builder checkout when run directly); an app's own Containerfile is used ONLY
# as a deliberate override (e.g. a stack with no browser layer). Canonical
# builds get a context holding nothing but the app's requirements.txt, so no
# project tree ever reaches the image builder and apps need no .dockerignore.
PLANE_DIR="${SWBP_PLANE_SNAPSHOT:-$(cd "$(dirname "$0")/.." && pwd -P)}"
if [ -f "$REPO/Containerfile" ]; then
  RECIPE_MODE=override
  RECIPE="$REPO/Containerfile"
else
  RECIPE_MODE=canonical
  RECIPE="$PLANE_DIR/Containerfile"
  [ -f "$RECIPE" ] \
    || { echo "sandbox-run: no Containerfile in the app and none in the builder at $PLANE_DIR" >&2; exit 125; }
fi
# Image tag = content hash of what defines it (D-50): the recipe actually used,
# which mode used it, and requirements.txt. A change to any of them yields a
# new tag, forcing a rebuild automatically — the stale-image failure (TPM
# picks a new stack, sandbox still has the old one, pytest "collects no
# tests") stays structurally impossible, and a recipe change at a new builder
# pin rebuilds too.
# sha256sum (not the portable shasum fallback other scripts carry): this
# script is Linux-by-design — its whole job is podman inside the dev VM
# (D-30/D-114; BLUEPRINT.md platform note), where coreutils always exists.
STACK_HASH="$( { printf '%s\n' "$RECIPE_MODE"; cat "$RECIPE"; cat "$REPO/requirements.txt" 2>/dev/null || true; } | sha256sum | cut -c1-12)"
IMAGE="swbp-sandbox:$STACK_HASH"
TIMEOUT="${SANDBOX_TIMEOUT:-1800}"
# D-278: seconds one test may take before the run stops and names it (0 = off).
TEST_TIMEOUT="${SWBP_TEST_TIMEOUT:-300}"
case "$TEST_TIMEOUT" in
  ''|*[!0-9]*) echo "sandbox-run: SWBP_TEST_TIMEOUT must be whole seconds, got '$TEST_TIMEOUT'" >&2; exit 2 ;;
esac

RW_MOUNTS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --rw)
      rel="${2:?--rw needs a repo-relative path}"
      rel="${rel#./}"; rel="${rel%/}"
      case "$rel" in
        ""|.|/*) echo "sandbox-run: refusing --rw '$2' (must be a repo-relative subdir)" >&2; exit 2 ;;
      esac
      # Canonicalize before comparing, and decide BEFORE creating anything: a
      # refused lane must leave no directory behind. `..` segments are refused
      # outright; the deepest EXISTING ancestor is resolved with realpath (so a
      # symlink already in the repo cannot carry the lane outside), the not-yet-
      # existing remainder is appended lexically, and only then is it made.
      # bash case-globs match '/', so a literal `scripts|scripts/*` blocklist
      # accepts `tests/../scripts` — hence the `..` refusal above the blocklist.
      # This script is the load-bearing security wall.
      case "/$rel/" in
        */../*) echo "sandbox-run: refusing --rw '$2' (path traversal)" >&2; exit 2 ;;
      esac
      repo_canon="$(realpath -- "$REPO")"
      probe="$REPO/$rel"
      rest=""
      while [ ! -e "$probe" ]; do
        rest="/$(basename "$probe")$rest"
        probe="$(dirname "$probe")"
      done
      canon="$(realpath -- "$probe" 2>/dev/null || true)$rest"
      case "$canon" in
        "$repo_canon"/*) ;;
        *) echo "sandbox-run: refusing --rw '$2' (escapes repo root)" >&2; exit 2 ;;
      esac
      inner="${canon#"$repo_canon"/}"
      case "$inner" in
        scripts|scripts/*|.git|.git/*|.githooks|.githooks/*|tests|tests/*|.pipeline-state|.pipeline-state/*)
          echo "sandbox-run: refusing --rw '$2' (control plane is never agent-writable: $inner)" >&2; exit 2 ;;
      esac
      mkdir -p "$canon"
      RW_MOUNTS+=(-v "$canon:/work/$inner:Z")
      shift 2 ;;
    --image) echo "$IMAGE"; exit 0 ;;
    --) shift; break ;;
    *) break ;;
  esac
done

podman info >/dev/null 2>&1 \
  || { echo "sandbox-run: podman is not running — start it (podman machine start). The sandbox is mandatory (D-30); there is no unsandboxed fallback." >&2; exit 125; }
podman image exists "$IMAGE" || {
  echo "sandbox-run: building sandbox image $IMAGE ($RECIPE_MODE recipe; first run or stack changed)..." >&2
  if [ "$RECIPE_MODE" = override ]; then
    podman build -t "$IMAGE" -f "$RECIPE" "$REPO" >&2
  else
    ctx="$(mktemp -d "${TMPDIR:-/tmp}/swbp-sandbox-ctx.XXXXXX")"
    trap 'rm -rf "$ctx"' EXIT
    if [ -f "$REPO/requirements.txt" ]; then
      cp "$REPO/requirements.txt" "$ctx/requirements.txt"
    else
      : > "$ctx/requirements.txt"
    fi
    podman build -t "$IMAGE" -f "$RECIPE" "$ctx" >&2
  fi
}

# D-232: the builder's pytest plugins (observers only, e.g. browser page
# errors) are mounted READ-ONLY at /swbp-plugins and put on PYTHONPATH; the
# acceptance run loads them with `-p`. Nothing in the sandbox can write them.
PLUGIN_MOUNT=()
[ -d "$PLANE_DIR/scripts/pytest_plugins" ] \
  && PLUGIN_MOUNT=(-v "$PLANE_DIR/scripts/pytest_plugins:/swbp-plugins:ro,z")

trap - ERR      # from here the status is the command's own
# HOME on a tmpfs: pip/pytest need a writable home for cache/session data,
# and it must not be the (read-only) repo. Ephemeral by design.
podman run --rm --timeout "$TIMEOUT" \
  --userns=keep-id \
  -v "$REPO:/work:ro,Z" \
  ${PLUGIN_MOUNT[@]+"${PLUGIN_MOUNT[@]}"} \
  ${RW_MOUNTS[@]+"${RW_MOUNTS[@]}"} \
  --tmpfs /tmp:rw,size=256m \
  --env HOME=/tmp \
  -w /work \
  --network none \
  --env PYTHONPATH=/work:/swbp-plugins \
  --env PYTHONDONTWRITEBYTECODE=1 \
  --env SWBP_TEST_TIMEOUT="$TEST_TIMEOUT" \
  --memory=4g --cpus=2 --pids-limit="${SANDBOX_PIDS_LIMIT:-1024}" \
  --cap-drop=ALL --security-opt no-new-privileges \
  "$IMAGE" "$@"
