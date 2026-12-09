#!/usr/bin/env bash
# tpm-agent.sh — launch the TPM as a scoped repo agent (D-39).
#
# D-139: the TPM is a CEO-assigned seat — run this only after the CEO names
# this agent as the TPM holder for the session. D-38 kept the TPM chat-side
# with an air gap; D-39 promotes it to a repo agent on the CEO's explicit
# decision, with the containment D-38(b) recorded:
#
#   WRITE lane   .tpm/outbox/ only (harness-allowed; everything protected is
#                harness-denied; anything else prompts the operator). Nothing
#                installs from the outbox except through the automatic
#                preflight-green apply in scripts/refreeze.sh (D-121 — the
#                old human y/N approval is retired); hash-pinned after.
#   READ wall    src/ is harness-denied and Bash is denied entirely (no
#                `cat src/...` bypass). Oracle independence (INV-1): the TPM
#                authors tests without ever seeing the implementation.
#   NO PROCEDURE the TPM triggers nothing — orchestrate.sh, refreeze.sh, EM
#                and coder runs are all operator- or shell-initiated.
#
# Honest layer statement: the read wall is harness-enforced (softer than the
# chat air gap — that fallback remains: tpm-pack.sh/tpm-unpack.sh, D-38).
# The write wall is layered and hard: harness deny + operator ask-prompts +
# hash-pinned manifests failing closed + the automatic preflight-green
# apply in scripts/refreeze.sh (D-121, no interactive approval step).
#
# Usage: tpm-agent.sh [--view]   (from the project root; requires the `claude` CLI)
#   default:  agent rooted at the repo root, read wall harness-enforced (D-39)
#   --view:   build the materialized TPM view (tpm-view.sh, D-162) and root the
#             agent there — src/ is physically absent, INV-1 read side is
#             structural rather than a settings promise
set -euo pipefail
# D-186 stage A: plane files resolve from the plane root (where this script
# really lives, symlinks walked), app files from the working directory. In
# every current mode both roots hold identical bytes; the split is what lets
# the builder run against an app that carries no plane.
_plane_self="$0"
while [ -L "$_plane_self" ]; do
  _plane_link="$(readlink "$_plane_self")"
  case $_plane_link in
    /*) _plane_self="$_plane_link" ;;
    *) _plane_self="$(dirname "$_plane_self")/$_plane_link" ;;
  esac
done
PLANE_DIR="${SWBP_PLANE_SNAPSHOT:-$(cd "$(dirname "$_plane_self")/.." && pwd -P)}"
cd "${SWBP_APP_ROOT:-$(cd "$(dirname "$0")/.." && pwd -P)}"  # D-186: swbp sets the app root

command -v claude >/dev/null 2>&1 \
  || { echo "tpm-agent: 'claude' CLI not found — install Claude Code, or use the chat-side TPM (scripts/tpm-pack.sh)" >&2; exit 1; }

MODE=repo
case "${1:-}" in
  --view) MODE=view ;;
  "") ;;
  *) echo "tpm-agent: unknown option ${1} (usage: tpm-agent.sh [--view])" >&2; exit 1 ;;
esac

mkdir -p .tpm/outbox
# TPM-ROLE.md is a PLANE file (D-186): a builder-targeted app has no docs/,
# so the repo-mode prompt pointed the agent at a file that was not there
# (review 2026-12-06). Copy it from the plane into .tpm/ (git-ignored, inside
# the agent's read allowance) on every launch, as tpm-pack and tpm-view do.
[ -f "$PLANE_DIR/docs/TPM-ROLE.md" ] || {
  echo "tpm-agent: no TPM-ROLE.md at $PLANE_DIR/docs/ — the plane is incomplete" >&2
  exit 1
}
cp "$PLANE_DIR/docs/TPM-ROLE.md" .tpm/TPM-ROLE.md
ALLOWED_ARTIFACTS=$(python3 "$PLANE_DIR/scripts/spec_artifacts.py" describe) || {
  echo "tpm-agent: shared spec-artifact policy unavailable" >&2
  exit 1
}

if [ "$MODE" = view ]; then
  bash "$PLANE_DIR/scripts/tpm-view.sh"
  cd .tpm/view
  exec claude --settings "$PLANE_DIR/scripts/tpm-view-settings.json" \
    "You are the TPM for this project, running in AGENT MODE with a MATERIALIZED VIEW (D-162). You are rooted at .tpm/view/ — a directory holding only the spec artifacts, the frozen tests, and the sanitized escalation evidence; src/ is NOT present, by construction (oracle independence, INV-1, is structural here, not a policy promise). Before anything else, read TPM-ROLE.md in full — it is your job description and its Agent mode section governs where you write. Read the spec artifacts here; escalations are at escalations/ (BATCH.md plus per-item bundles). Write only these spec artifacts ($ALLOWED_ARTIFACTS) under outbox/ with paths preserved; outbox is a symlink to .tpm/outbox for refreeze's pickup. You run nothing: the operator installs your outbox via scripts/refreeze.sh and drives the pipeline. When ready, tell the CEO you are and ask for the business intent."
fi

exec claude --settings "$PLANE_DIR/scripts/tpm-agent-settings.json" \
  "You are the TPM for this project, running in AGENT MODE. Before anything else, read .tpm/TPM-ROLE.md in full (a copy of the builder's role document, refreshed on every launch) — it is your job description and its Agent mode section governs where you write. Summary of your lane: read the repo freely EXCEPT src/ (never attempt it — oracle independence is the point of your role); write only these spec artifacts ($ALLOWED_ARTIFACTS) under .tpm/outbox/ with paths preserved; escalation bundles are at .pipeline-state/escalations/BATCH.md — read them yourself, no one will paste them. You run nothing: the operator installs your outbox via scripts/refreeze.sh and drives the pipeline. When ready, tell the CEO you are and ask for the business intent."
