#!/usr/bin/env bash
# tpm-view.sh — build the materialized TPM view (D-162).
#
# INV-1's read side goes structural: instead of a settings allowlist binding
# only as long as the harness has no gap (the softness tpm-agent.sh admits),
# this materializes a directory the agent is rooted in where the
# implementation physically is not present — no src/, no .git/, no
# project-trail/, no .pipeline-state/. "A tighter policy is not a boundary";
# this is the boundary.
#
# View contents (only what the TPM legitimately reads):
#   spec artifacts   PRD.md, ERD.md, ERD-DELTA.md, contracts.json, captures/
#                    from scripts/.approved/ (the spec_artifacts.py policy set)
#   tests/           copied for delta authoring — never edited in place;
#                    deltas land in outbox/tests/ and refreeze installs them
#   escalations/     BATCH.md + per-item bundle.md — the air-gap-sanctioned
#                    TPM surface (D-29/D-38), minus src/ path lines
#   TPM-ROLE.md      the seat's job description
#   outbox -> ../outbox   symlink: writes land in .tpm/outbox for refreeze
#
# Every absent app artifact warns to stderr and is skipped — never a silent
# context loss (the template repo ships no frozen spec of its own). The
# exception is TPM-ROLE.md, a plane file: without it the build fails.
#
# Usage: tpm-view.sh           (from the project root; then launch with
#     cd .tpm/view && claude --settings ../../scripts/tpm-view-settings.json)
#   or one step: scripts/tpm-agent.sh --view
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

APPROVED="scripts/.approved"
VIEW=".tpm/view"
ESC=".pipeline-state/escalations"

mkdir -p .tpm/outbox
rm -rf "$VIEW"
mkdir -p "$VIEW/escalations"

# 1. Spec artifacts — the spec_artifacts.py policy set, absent ones warned.
for doc in PRD.md ERD.md ERD-DELTA.md contracts.json; do
  if [ -f "$APPROVED/$doc" ]; then
    cp "$APPROVED/$doc" "$VIEW/$doc"
  else
    echo "tpm-view: WARNING — no $APPROVED/$doc to materialize (skipped)" >&2
  fi
done
# D-235: the frozen design prototype is spec material the TPM authored.
[ -d "$APPROVED/prototype" ] && cp -R "$APPROVED/prototype" "$VIEW/prototype"
if [ -d "$APPROVED/captures" ]; then
  cp -R "$APPROVED/captures" "$VIEW/captures"
else
  echo "tpm-view: WARNING — no $APPROVED/captures to materialize (skipped)" >&2
fi

# 2. Frozen tests (copy; prune caches).
if [ -d tests ]; then
  cp -R tests "$VIEW/tests"
  find "$VIEW/tests" -type d \( -name __pycache__ -o -name .pytest_cache \) -prune -exec rm -rf {} +
else
  echo "tpm-view: WARNING — no tests/ to materialize (skipped)" >&2
fi

# 3. Escalation evidence — the sanctioned TPM surface (D-29/D-38), minus
#    src/ path lines (implementation references are not oracle material).
if [ -f "$ESC/BATCH.md" ]; then
  grep -vE '^[[:space:]]*(src|\./src)/' "$ESC/BATCH.md" > "$VIEW/escalations/BATCH.md"
fi
for b in "$ESC"/*/bundle.md; do
  [ -f "$b" ] || continue
  local_n="$(basename "$(dirname "$b")")-bundle.md"
  grep -vE '^[[:space:]]*(src|\./src)/' "$b" > "$VIEW/escalations/$local_n"
done

# 4. The seat's job description. TPM-ROLE.md is a PLANE file (D-186): a
#    builder-targeted app carries no docs/, so reading it from the app root
#    built a view without it and still exited 0 (review 2026-12-06). It is
#    the one artifact the agent is told to read first, so its absence fails.
if [ -f "$PLANE_DIR/docs/TPM-ROLE.md" ]; then
  cp "$PLANE_DIR/docs/TPM-ROLE.md" "$VIEW/TPM-ROLE.md"
else
  echo "tpm-view: no TPM-ROLE.md at $PLANE_DIR/docs/ — the plane is incomplete; refusing to build a view without the seat's job description" >&2
  exit 1
fi

# 5. The write lane: outbox symlink -> .tpm/outbox (refreeze's pickup).
ln -s ../outbox "$VIEW/outbox"

ALLOWED=$(python3 "$PLANE_DIR/scripts/spec_artifacts.py" describe) || {
  echo "tpm-view: shared spec-artifact policy unavailable" >&2
  exit 1
}
echo "tpm-view: materialized view at .tpm/view/ — src/ absent by construction"
echo "  spec artifacts (policy): $ALLOWED"
echo "  frozen tests: $(find "$VIEW/tests" -type f 2>/dev/null | wc -l | tr -d ' ') file(s)"
echo "  escalations: $(ls "$VIEW/escalations" 2>/dev/null | wc -l | tr -d ' ') file(s)"
echo "  launch: cd .tpm/view && claude --settings $PLANE_DIR/scripts/tpm-view-settings.json"