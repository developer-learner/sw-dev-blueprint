#!/usr/bin/env bash
# doc-consistency.sh — warning-only scan for retired-decision prose (2026-08-07).
#
# NOT a gate. Every D-entry that retires a flag/criterion (D-121 removed the
# refreeze approval path; D-112 replaced the full-suite completion criterion)
# leaves a doc ripple: state-describing docs keep instructing the removed
# behavior until someone sweeps them, and grep-based sweeps keep missing
# phrasings (four passes, six instances, 2026-08-07). This script is the
# regression insurance: it greps the ENUMERATED state-describing docs for
# the ENUMERATED retired tokens and WARNS on a reintroducing commit.
#
# Why warning-only: doc prose has zero runtime impact (nothing reads it),
# so per D-115 (gate strength ∝ blast radius) a blocking gate over prose is
# disproportionate. The pre-commit hook calls this and never fails on it.
#
# Maintenance rule (the only way it stays honest): when a future decision
# retires a flag, criterion, or default, add its distinctive stale phrase to
# TOKENS in the same commit. Historical records (DECISIONS.md, project-trail,
# correction log) are deliberately NOT in DOCS — they stay verbatim.
#
# Usage: doc-consistency.sh [--root DIR | --staged]   (default: CWD)
#   --staged  (the pre-commit hook) scan only when the commit stages one of
#             DOCS or this script; a commit of code alone prints nothing.
# Exit: 0 always (warning). Silent when clean.
set -euo pipefail

ROOT="${PWD}"
STAGED=0
if [ "${1:-}" = "--root" ]; then
  ROOT="${2:?--root needs a dir}"
elif [ "${1:-}" = "--staged" ]; then
  STAGED=1
elif [ -n "${1:-}" ]; then
  echo "doc-consistency: unknown argument: $1" >&2
  exit 2
fi
[ -d "$ROOT" ] || { echo "doc-consistency: not a dir: $ROOT" >&2; exit 2; }

# State-describing docs only. Historical records stay verbatim and excluded:
# DECISIONS.md, project-trail/, correction-log tables, HANDOFF files.
DOCS=(
  "INTRO.md"
  "BLUEPRINT.md"
  "CLAUDE.md"
  "README.md"
  "QUICKSTART.md"
  "CONVENTIONS.md"
  "docs/CEO-PLAYBOOK.md"
  "docs/TPM-ROLE.md"
  "docs/CONDUCTOR-ROLE.md"
  "docs/ESCALATION.md"
  "docs/ARCHITECTURE.md"
  "docs/TESTING.md"
  "docs/BROWSER-ORACLE-DESIGN.md"
  "tasks/CURRENT.md"
  "examples/minimal-spec/README.md"
)

# C9: the hook used to scan on every commit, so each pipeline task commit (code
# only) re-printed the same warning: 19 times in one 17-task Testchat run. A
# commit that stages none of DOCS and not this script (its TOKENS) cannot
# change the verdict. Unknown staging (git failed) still scans. --no-renames:
# with rename detection a doc moved out of DOCS is listed only by its new name,
# yet removing it changes the verdict, so both names must be listed.
if [ "$STAGED" = 1 ] && staged=$(git -C "$ROOT" diff --cached --name-only --no-renames 2>/dev/null); then
  wanted=()
  for doc in "${DOCS[@]}" scripts/doc-consistency.sh; do wanted+=(-e "$doc"); done
  printf '%s\n' "$staged" | grep -qxF "${wanted[@]}" || exit 0
fi

# Retired-decision tokens, regex, case-insensitive. Add one line per future
# decision that retires a flag/criterion/default. Tokens must match ONLY the
# stale instruction — the canonical replacement wording often embeds the old
# phrase in negative/qualified form ("no human approval step", "the full
# frozen suite is an on-demand regression check") and must NOT warn.
TOKENS=(
  "frozen suite is green"                    # D-112: full-suite completion criterion
  "frozen suite green"                       # D-112: same, = done / bare form
  "full suite green"                         # D-112: example-doc variant
  "only definition of done"                  # D-112: claim wording
  "ONE full-suite run closes the milestone"  # D-112: TESTING.md cadence
  "interactive y/N"                          # D-121/D-96: y/N as the refreeze/update flow
  "through your y/N"                         # D-121: escalation routing
  "CEO approval"                             # D-121: removed approval step
  "approve.*the freeze"                      # D-121: removed approval step
  "approval[- ]required by default"          # D-194: D-193's stop-by-default reversed
  "swap to non-thinking"                     # D-209: Rule 1 is an admission test, not a model ban
  "must be non-thinking"                     # D-209: same, rule wording
  "not failed for five consecutive"          # D-209: silence is not a retirement signal
  "./scripts/bootstrap.sh"                   # D-218: stage F retired the copy-seed bootstrap
  "--template developer-learner"             # D-218: apps are not created from the GitHub template
  "scripts/update-template.sh --"            # D-218: no template pulls; bump the .swbp pin
  "scripts/link-template.sh --"              # D-218: no linked children
)

# CLAUDE.md embeds the correction log (historical table rows, verbatim).
# Filter rows that start with "| 20..." so they never warn.
claude_filter() {
  grep -vE '^[0-9]+:\| *20'
}

found=0
for doc in "${DOCS[@]}"; do
  [ -f "$ROOT/$doc" ] || continue
  for tok in "${TOKENS[@]}"; do
    if [ "$doc" = "CLAUDE.md" ]; then
      hits=$(grep -inE -e "$tok" "$ROOT/$doc" | claude_filter || true)
    else
      hits=$(grep -inE -e "$tok" "$ROOT/$doc" || true)
    fi
    if [ -n "$hits" ]; then
      [ "$found" -eq 0 ] && {
        echo ""
        echo "DOC-CONSISTENCY WARNING (non-blocking, 2026-08-07): stale retired-decision prose"
        echo "  These lines still instruct a removed flag/criterion. Fix them before this"
        echo "  commit merges, or the next reader gets the pre-decision mental model."
        echo ""
      }
      found=1
      echo "$hits" | while IFS= read -r line; do
        echo "  $doc: $line"
      done
    fi
  done
done

if [ "$found" -eq 1 ]; then
  echo ""
  echo "  (warning only — commit proceeds. Historical records are exempt by design.)"
fi
exit 0
