#!/usr/bin/env bash
# refreeze.sh — the ONLY path by which frozen TPM artifacts change (D-31).
#
# The TPM (frontier LLM in a human-operated web chat) authors the spec: PRD,
# ERD prose, machine-readable contracts, and the test suite. The operator
# saves the TPM's output (initial spec or an escalation delta) under a staging
# directory and runs this script, which:
#
#   1. runs every mechanical preflight (D-56 externals, D-78 satisfiability,
#      D-87 static-asset reachability, D-88 smoke-check quotes, INV-4 test
#      surface, staged-test parse+lint+determinism),
#   2. shows the full diff and its DIFF-SHA,
#   3. applies automatically when every preflight is green (D-95, then
#      D-121): the y/N and hash-bound approvals were ceremonial once every
#      material check already ran — a verdict nobody consumes is not a gate.
#      The CEO ruling (2026-08-06): "remove ceo approval for refreeze run —
#      the business ceo or human can't add any value there." There is NO
#      human approval step in this lane; halts on any preflight failure
#      with the specific finding. --diff remains as a read-only dry-run
#      preview (prints the diff and DIFF-SHA, applies nothing).
#   4. applies the files, re-collects test node-ids, records the delta,
#   5. re-freezes: bumps VERSION, regenerates the hash manifest,
#      commits [refreeze vN].
#
# Wrongness gets a protocol instead of a workaround: frozen artifacts can be
# legitimately revised (bounded, versioned, gate-approved) and can NEVER be
# silently mutated — every gate run verifies the frozen-manifest, fail-closed.
#
# Usage:
#   refreeze.sh [<staging-dir>]             auto: preflight-green → apply
#                                           (D-95/D-121; halts on any
#                                           preflight failure)
#   refreeze.sh [--diff] [<staging-dir>]   validate + print full diff and its
#                                           DIFF-SHA, apply nothing (read-only
#                                           preview; the install is the same
#                                           command without the flag). The flag
#                                           is recognized at any argv position.
# Default staging dir: scripts/.approved/incoming
# Staging layout — ONLY the changed files, full new content, paths preserved:
#   PRD.md  ERD.md  ERD-DELTA.md  contracts.json
#                                           -> installed to scripts/.approved/
#                                              (ERD-DELTA.md is required for
#                                              every behavioral re-freeze;
#                                              apply also preserves its exact
#                                              ERD-DELTA-vN.md snapshot.)
#   tests/<file>.py ...                     -> installed to tests/
#   REMOVED                                 -> repo paths to retire (one per
#                                              line, tests/*.py only), deleted
#                                              on apply as part of the delta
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
# T7 M1 (D-174): provenance broker — the freeze commit carries
# Swbp-Role: tpm (model = SWBP_TPM_MODEL when set, else "human").
source "$PLANE_DIR/scripts/git-provenance.sh"
APPROVED="scripts/.approved"

MODE="auto"
IN=""
# The flag is recognized at ANY argv position: `refreeze.sh <staging-dir>
# --diff` must be a read-only preview exactly like `refreeze.sh --diff
# <staging-dir>` — a first-argument-only check let the flag-last form fall
# through to a full apply (the "preview" mutated the frozen lane).
for _arg in "$@"; do
  case "$_arg" in
    --diff) MODE="diff" ;;
    *) [ -z "$IN" ] && IN="$_arg" ;;
  esac
done
IN="${IN:-$APPROVED/incoming}"

die() { echo "REFREEZE FAIL: $*" >&2; exit 1; }

# D-269: every preflight reports before the freeze stops. A gate that used to
# end the run on its own finding hid the findings of every gate after it, so
# one staging could cost a failed freeze per mistake. `reject` records a
# finding, `rejected` one whose checker already printed it; finish_preflights
# ends the run if there were any. Nothing is applied before that line.
REJECTED=0
rejected() { REJECTED=$((REJECTED + 1)); }
reject() { echo "REFREEZE FAIL: $*" >&2; rejected; }
finish_preflights() {
  [ "$REJECTED" -eq 0 ] \
    || die "$REJECTED check(s) rejected this staging; every finding is listed above. Nothing was applied. Fix them together and restage"
}

# D-151: refreeze MUTATES the tree (installs docs/tests, deletes REMOVED
# files, bumps VERSION) before committing; a commit failure on a missing git
# identity would leave the tree half-applied with no recovery. orchestrate.sh
# pre-flights identity for the same reason (its commits deliberately swallow
# failures); refreeze is the destructive one, so it fails closed BEFORE any
# mutation. --diff is read-only and skips this.
if [ "$MODE" != "diff" ]; then
  { [ -n "$(git config user.email || true)" ] && [ -n "$(git config user.name || true)" ]; } \
    || die "git identity missing — the freeze commit would fail after the tree was already mutated: git config --global user.email <addr> && git config --global user.name <name>"
fi

# D-152: fail fast on stock macOS. Operational freezes belong in the Linux
# dev VM (orchestrate.sh hard-dies on Darwin for the same constraint), and
# stock macOS lacks sha256sum — the old failure was a confusing "command not
# found" mid-flow. macOS hosts with GNU coreutils can run the fixture-level
# apply path (the selftest suite does exactly that), so those proceed with a
# loud warning instead of a blanket die.
if [ "$(uname -s)" = "Darwin" ]; then
  if ! command -v sha256sum >/dev/null 2>&1; then
    die "sha256sum not found — refreeze needs GNU coreutils (macOS ships shasum -a 256 instead); run operational freezes inside the Linux dev VM (docs/DEV-VM-SETUP.md) or install coreutils"
  fi
  echo "WARNING: running refreeze on macOS — operational freezes belong inside the Linux dev VM (docs/DEV-VM-SETUP.md)" >&2
fi

case "${1:-}" in
  --approve|--interactive)
    die "the ${1} approval path was removed (D-121) — refreeze installs by gate verdict once every preflight is green; use --diff for a read-only preview" ;;
esac

case "${SWBP_REFREEZE_KIND:-}" in
  ""|planned_progression|correction|scope_change|clarification) ;;
  *) die "invalid SWBP_REFREEZE_KIND='$SWBP_REFREEZE_KIND' (expected planned_progression|correction|scope_change|clarification)" ;;
esac

[ -d "$IN" ] || die "staging dir not found: $IN (see docs/ESCALATION.md for the layout)"

# --- Controlled import of external staging directories (#28) ----------------
# If staging sits outside the repository (e.g. /tmp/...), copy only regular
# files (rejecting symlinks) into an isolated directory under the gitignored
# scripts/.approved/incoming/ tree, so every existing validation gate runs
# unchanged and nothing outside the repo is trusted in place.
EXT_STAGE_TMP=""
STAGED_FROM="$IN"
if python3 - "$IN" "$(pwd)" <<'PYEXT'
import sys
from pathlib import Path
src = Path(sys.argv[1]).resolve()
repo = Path(sys.argv[2]).resolve()
try:
    src.relative_to(repo)
    sys.exit(1)  # inside repo
except ValueError:
    sys.exit(0)  # outside repo
PYEXT
then
  if [ -L "$IN" ]; then
    die "external staging dir must not be a symlink: $IN"
  fi
  EXT_STAGE_TMP="$APPROVED/incoming/_ext-$$"
  # The copy never outlives the run: left in incoming/, it would get the next
  # staging refused as unexpected files. The original is never touched.
  trap 'rm -rf "$EXT_STAGE_TMP"' EXIT
  mkdir -p "$EXT_STAGE_TMP"
  python3 - "$IN" "$EXT_STAGE_TMP" <<'PYCOPY' || die "external staging import failed (symlinks or unreadable entries rejected)"
import shutil, sys
from pathlib import Path
src = Path(sys.argv[1])
dst = Path(sys.argv[2])
for item in sorted(src.rglob("*")):
    if item.is_symlink():
        print(f"refreeze: refusing symlink in external staging: {item}", file=sys.stderr)
        sys.exit(1)
    rel = item.relative_to(src)
    if item.is_dir():
        (dst / rel).mkdir(parents=True, exist_ok=True)
    elif item.is_file():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dst / rel)
PYCOPY
  echo "refreeze: imported external staging $IN -> $EXT_STAGE_TMP" >&2
  IN="$EXT_STAGE_TMP"
fi

V=$(cat "$APPROVED/VERSION" 2>/dev/null || echo 0)
NEW=$((V + 1))
mkdir -p "$APPROVED" tests

# --- In-the-wild catch ledger (D-170) --------------------------------------
# A gate that rejects a real delta is evidence of utility. Each hard gate
# below records its catch before dying; tiering + cost accounting reads the
# ledger. The record is best-effort and must never mask the gate's verdict —
# the die is the gate, the ledger is the witness.
record_catch() {
  python3 "$PLANE_DIR/scripts/catch-ledger.py" record --gate "$1" --spec-version "$NEW" \
    >/dev/null 2>&1 || true
}

# --- Staging exclusion is structural, not conventional (vortex 2026-08-22) --
# Every lane check downstream scopes itself with ':(exclude)<staging>' and
# trusts that exclusion; if the staging dir is NOT gitignored, staged
# artifacts ride `git add -A` into a [refreeze] commit — they did exactly
# that in vortex's first freeze — and orchestrate's clean-tree preflight
# misfires on leftover staging. Verify with git itself instead of trusting
# each child's .gitignore to be right.
if [ -d "$IN" ] && ! git check-ignore -q "$IN"; then
  die "$IN is not gitignored — add '$IN/' to .gitignore. The frozen lane excludes this path by name everywhere; an unignored staging dir leaks staged artifacts into freeze commits and dirties every clean-tree preflight."
fi

# --- Validate staging contents: only known artifact paths ---
# D-104: refreeze and both TPM shuttle directions consume one policy; adding
# an artifact at one boundary cannot silently leave another boundary stale.
if ! ALLOWED_ARTIFACTS=$(python3 "$PLANE_DIR/scripts/spec_artifacts.py" describe); then
  die "shared spec-artifact policy could not be read"
fi
# D-301: the readers below open every staged .py. One "._test_x.py" from a Mac
# archive made four gates crash without naming it, so stop here and name them.
if ! CLUTTER=$(python3 "$PLANE_DIR/scripts/spec_artifacts.py" clutter-under "$IN"); then
  die "shared spec-artifact policy could not validate staging"
fi
if [ -n "$CLUTTER" ]; then
  die "staging holds macOS side files, not spec artifacts. Delete them and restage (COPYFILE_DISABLE=1 tar ... keeps them out):
$CLUTTER"
fi
if ! BAD=$(python3 "$PLANE_DIR/scripts/spec_artifacts.py" invalid-under "$IN"); then
  die "shared spec-artifact policy could not validate staging"
fi
if [ -n "$BAD" ]; then
  reject "staging contains unexpected files (allowed: $ALLOWED_ARTIFACTS):
$BAD"
fi

# D-315: a staged test that checks the browser tab gets the builder's own check.
if [ ! -f tests/tab_identity.py ] \
   && grep -rqE --include='*.py' '^[[:space:]]*from (tests\.)?tab_identity import' "$IN/tests" 2>/dev/null; then
  cp "$PLANE_DIR/scripts/tab_identity.py" "$IN/tests/tab_identity.py" \
    || die "could not stage tests/tab_identity.py (D-315)"
fi

CHANGED_DOCS=""
for f in $(python3 "$PLANE_DIR/scripts/spec_artifacts.py" documents); do
  [ -f "$IN/$f" ] && CHANGED_DOCS="$CHANGED_DOCS $f"
done
# Whole-suite TPM returns are common. Presence in staging does not make a
# test changed: only new or byte-different files may widen the delta, trigger
# staged-test gates, or be reinstalled.
CHANGED_TEST_FILES=""
while IFS= read -r f; do
  [ -n "$f" ] || continue
  if [ ! -f "$f" ] || ! cmp -s "$IN/$f" "$f"; then
    CHANGED_TEST_FILES="${CHANGED_TEST_FILES}${CHANGED_TEST_FILES:+
}$f"
  fi
done < <(cd "$IN" && find tests -type f 2>/dev/null | sed 's|^\./||' | sort || true)
CHANGED_CAPTURES=$(cd "$IN" && find captures -type f 2>/dev/null | sed 's|^\./||' || true)
# D-235: the CEO-approved design prototype rides the freeze like captures.
CHANGED_PROTOTYPE=$(cd "$IN" && find prototype -type f 2>/dev/null | sed 's|^\./||' | sort || true)

# --- Test-file removals: staging may carry a REMOVED file listing repo
# paths (one per line, tests/*.py only) to retire as part of this delta.
# Retiring a test is a spec change like any other — it goes through the
# same human-approved diff, never a hand-delete in the frozen lane
# (testchat M2: stale echo tests had to be hand-deleted, a conductor
# lane-cross forced by the tool).
REMOVED_FILES=""
if [ -f "$IN/REMOVED" ]; then
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    # Bash case-globs match '/', so a literal `tests/*.py` accepts
    # `tests/../scripts/foo.py` — a whitelist the TPM could bypass to
    # rm -f arbitrary paths at apply. Reject traversal before the pattern.
    # A rejected entry never joins REMOVED_FILES, so no later step sees it.
    case "$f" in
      /*|*/../*|../*|*/..|..) reject "REMOVED entries must be repo-relative tests/*.py paths (no traversal), got: $f"; continue ;;
      tests/*.py) ;;
      *) reject "REMOVED entries must be tests/*.py paths, got: $f"; continue ;;
    esac
    [ -f "$f" ] || { reject "REMOVED lists a file that does not exist in the repo: $f"; continue; }
    [ ! -f "$IN/$f" ] || { reject "REMOVED lists a file also present in staging (conflict — pick one): $f"; continue; }
    REMOVED_FILES="${REMOVED_FILES}${REMOVED_FILES:+
}$f"
  done < <(grep -vE '^\s*(#|$)' "$IN/REMOVED" || true)
fi
[ -n "$CHANGED_DOCS$CHANGED_TEST_FILES$CHANGED_CAPTURES$CHANGED_PROTOTYPE$REMOVED_FILES" ] || {
  finish_preflights
  die "staging dir is empty — nothing to freeze"
}

# --- Staged tests must at least parse (testchat M4: TPM shipped tests with
# broken indentation and bare `---` lines; discovering it post-freeze cost a
# full refreeze cycle v4->v5). ast.parse is the cheapest possible gate and
# needs none of the suite's imports to exist.
# Files that do not parse skip the gates that read their syntax (lint, pins):
# those would only restate the same error.
READABLE_TEST_FILES=""
for f in $CHANGED_TEST_FILES; do
  case "$f" in
    *.py)
      SWBP_STAGED="$IN/$f" python3 - <<'PYEOF' || { rejected; continue; }
import ast, os, sys
p = os.environ["SWBP_STAGED"]
try:
    ast.parse(open(p).read(), filename=p)
except SyntaxError as e:
    sys.exit(f"REFREEZE FAIL: staged test does not parse: {p}:{e.lineno}: {e.msg} — fix the TPM output and restage")
PYEOF
      ;;
  esac
  READABLE_TEST_FILES="${READABLE_TEST_FILES}${READABLE_TEST_FILES:+
}$f"
done

# --- Lint gate for staged tests (D-67): frozen files cannot be lint-fixed
# without a full refreeze ceremony, so lint debt must be rejected at the
# door — testchat carried 7 unused imports across 30+ freezes because CI
# lints only src/ and nothing linted the incoming suite. Fail-closed on a
# missing ruff by design: a gate that skips silently is not a gate.
if [ -n "$CHANGED_TEST_FILES" ]; then
  command -v ruff >/dev/null 2>&1 \
    || die "ruff not found — the staged-test lint gate (D-67) requires it: pip install ruff"
  # D-208: the project's own ruff config governs; without one, the pinned
  # core rule set — never ruff's version-dependent defaults (0.16 enabled 413).
  # shellcheck disable=SC2086  # intentional word splitting of the rule args
  RUFF_RULE_ARGS=$(python3 "$PLANE_DIR/scripts/lint-changed.py" --rule-args) \
    || die "could not resolve the staged-test lint rules (D-208)"
  for f in $READABLE_TEST_FILES; do
    case "$f" in
      *.py)
        LINT_OUT=$(ruff check --no-cache $RUFF_RULE_ARGS "$IN/$f" 2>&1) \
          || reject "staged test $f fails lint (D-67 gate):
$LINT_OUT
  -> fix the TPM output and restage; frozen lint debt outlives the freeze"
        ;;
    esac
  done
fi

# --- Determinism gate for staged UI tests (D-58): a flaky frozen test is a
# spec defect, zero retries. Sleeps and timeout-tuned waits are the flake
# factory — reject them at the door; Playwright auto-waiting is the law.
for f in $CHANGED_TEST_FILES; do
  case "$f" in
    *.py)
      if grep -qE '^\s*(import playwright|from playwright)' "$IN/$f"; then
        # Any sleep CALL, under any alias (time.sleep, t.sleep after
        # `import time as t`, bare sleep after `from time import sleep`,
        # asyncio.sleep) — the literal 'time\.sleep' string missed every
        # aliased form (audit find, 2026-07-11). Crude and strict on
        # purpose: a false positive blocks a freeze loudly; a false
        # negative freezes a flake factory silently.
        BAD=$(grep -nE '(^|[^a-zA-Z_])sleep[[:space:]]*\(|wait_for_timeout' "$IN/$f" || true)
        [ -z "$BAD" ] || reject "staged UI test $f uses sleep/timeout waits (D-58 determinism gate):
$BAD
  -> rely on Playwright auto-waiting (expect(), locator actions); fix the TPM output and restage"
      fi
      ;;
  esac
done

# --- First freeze must be a complete spec ---
# ERD-DELTA.md is deliberately NOT required at v1: a child project's initial
# freeze is a whole-project spec, not a delta. The split becomes valuable
# once a project accumulates enough standing content that per-milestone diffs
# would otherwise be un-reviewable — an opportunistic upgrade at the next
# spec cycle, not a machinery requirement.
if [ "$V" -eq 0 ]; then
  for f in PRD.md ERD.md contracts.json; do
    [ -f "$IN/$f" ] || reject "initial freeze (v1) requires $f in $IN"
  done
  [ -n "$CHANGED_TEST_FILES" ] || reject "initial freeze (v1) requires the TPM test suite under $IN/tests/"
fi

# --- D-107: current-milestone spec consistency ------------------------------
# A long-lived project cannot ask the EM to infer the current change from a
# standing ERD that has accumulated dozens of prior milestones. Every
# behavioral re-freeze therefore carries a fresh ERD-DELTA.md with four
# mechanically recognizable sections. The checker also proves that newly
# introduced AC ids and contracts.changed_files occur in that delta.
# A non-behavioral standing-ERD refresh retires the prior delta automatically:
# folding the completed milestone into standing architecture is the explicit
# consolidation point, and the next EM cannot mistake the old slice for new.
# --- D-136: staged contracts merge (PRODUCER, never authority) ---------------
# contracts.json enters as a STAGED MERGE ARTIFACT, not a full-file
# replacement: the TPM stages only changed/new id-array entries (each
# `file`-pinned) plus D-137's explicit family-scoped `remove` tombstones;
# contracts-merge.py reconstructs the full contracts.json by overlaying them
# onto the standing file, proving mechanically that it touched nothing it did
# not name (byte-identical carried remainder; a staged entry identical to
# standing fails closed; omission never deletes). The merge runs BEFORE every
# contracts-consuming gate so each sees the MERGED file, never the raw partial:
# check-spec-delta (D-107/D-122 — a partial would read every omitted id-array
# as changed and defeat the invisible-change guard), D-56, INV-4, the D-78
# preflight, the DELTA, the apply, the manifest. The merge is transparent — the
# gates see the same full contracts a return would have produced. At v1 (no
# standing) the staged file IS the full spec, so no merge runs. Runs in --diff
# too, so the CEO never previews a merge the pipeline will reject.
# --- Sanity-check incoming contracts against the schema's structural core ---
CONTRACTS_USABLE=1
if [ -f "$IN/contracts.json" ]; then
  # Exit 2: unreadable or misshapen, so no gate that reads contracts can run.
  contracts_rc=0
  python3 - "$IN/contracts.json" "$NEW" <<'PYEOF' || contracts_rc=$?
import json, sys
p, new_v = sys.argv[1], int(sys.argv[2])
try:
    c = json.load(open(p))
except json.JSONDecodeError as e:
    print(f"REFREEZE FAIL: contracts.json is not valid JSON: {e}", file=sys.stderr)
    sys.exit(2)
if not isinstance(c, dict):
    print("REFREEZE FAIL: contracts.json must be a JSON object", file=sys.stderr)
    sys.exit(2)
errs = []
if not isinstance(c.get("files"), list):
    errs.append("contracts.files must be an array (empty means no behavioral build work)")
if not isinstance(c.get("entry_points"), list):
    errs.append("contracts.entry_points must be an array")
misshapen = bool(errs)
if c.get("erd_version") != new_v:
    errs.append(f"contracts.erd_version must be {new_v} (the version being frozen), got {c.get('erd_version')!r}")
for key in ("routes", "schemas", "errors"):
    if not isinstance(c.get(key, []), list):
        errs.append(f"contracts.{key} must be an array")
        misshapen = True
        continue
    for e in c.get(key, []):
        if not isinstance(e, dict) or not e.get("id"):
            errs.append(f"every entry in contracts.{key} needs an 'id'")
            misshapen = misshapen or not isinstance(e, dict)
            break
if errs:
    for err in errs:
        print(f"REFREEZE FAIL: {err}", file=sys.stderr)
    sys.exit(2 if misshapen else 1)
PYEOF
  [ "$contracts_rc" -eq 0 ] || rejected
  [ "$contracts_rc" -le 1 ] || CONTRACTS_USABLE=0
fi

MERGED_CONTRACTS="$IN/contracts.json"
if [ "$CONTRACTS_USABLE" = 1 ] && [ -f "$IN/contracts.json" ] && [ "$V" -gt 0 ] && [ -f "$APPROVED/contracts.json" ]; then
  mkdir -p .pipeline-state
  MERGED_CONTRACTS=".pipeline-state/refreeze-merged-contracts.json"
  python3 "$PLANE_DIR/scripts/contracts-merge.py" "$APPROVED/contracts.json" "$IN/contracts.json" \
    > "$MERGED_CONTRACTS" \
    || reject "staged contracts merge rejected (D-136/D-137) — see the id named above; the TPM stages only changed/new entries or explicit removals onto the standing contracts.json"
  # A recoverable mistake still leaves a merged file for the gates below.
  [ -s "$MERGED_CONTRACTS" ] || CONTRACTS_USABLE=0
fi
[ -f "$IN/contracts.json" ] || [ -f "$APPROVED/contracts.json" ] || CONTRACTS_USABLE=0
if [ "$CONTRACTS_USABLE" = 0 ]; then
  echo "NOT CHECKED: contracts.json cannot be read, so the checks that use it (spec delta, externals, prototype, test surface, inventory, instructions, test owners) did not run. Expect them on the next attempt." >&2
fi

SPEC_DELTA_KIND=""
if [ "$CONTRACTS_USABLE" = 1 ] && ! SPEC_DELTA_KIND=$(python3 "$PLANE_DIR/scripts/check-spec-delta.py" \
  --staging "$IN" --approved "$APPROVED" --repo . --current-version "$V" \
  --contracts "$MERGED_CONTRACTS"); then
  record_catch check-spec-delta
  reject "current-milestone ERD delta rejected (D-107)"
fi
RETIRE_ERD_DELTA=0
if [ "$SPEC_DELTA_KIND" = "nonbehavioral" ] \
   && [ -f "$APPROVED/ERD-DELTA.md" ] \
   && [ -f "$IN/ERD.md" ] \
   && [ ! -f "$IN/ERD-DELTA.md" ]; then
  RETIRE_ERD_DELTA=1
fi

# --- S5: state-changing ACs must carry post-condition clauses -----------
# The M29 defect class: ACs specifying mechanisms ("SIGINT the process")
# without observable postconditions ("such that the health endpoint returns
# 503") produce tests that cannot fail and implementations that can fail
# silently (5 of 8 process-lifecycle ACs; correction log 2026-07-25). Any
# staged PRD or ERD-DELTA carrying a state-changing AC without a "such that"
# clause is rejected before it enters the frozen spec.
S5_FILES=""
for _s5f in PRD.md ERD-DELTA.md; do
  [ -f "$IN/$_s5f" ] && S5_FILES="$S5_FILES $IN/$_s5f"
done
if [ -n "$S5_FILES" ]; then
  python3 "$PLANE_DIR/scripts/check-ac-postconditions.py" $S5_FILES \
    || { record_catch check-ac-postconditions; reject "S5 rejected: state-changing AC(s) without 'such that' post-condition clause — every AC that spawns/terminates/kills/unloads/evicts/deletes/releases/clears/cancels MUST name an observable check"; }
fi

# --- D-136: PRD additive-only guard ------------------------------------------
# The PRD is the standing product record; a milestone adds to it, never
# silently drops from it. A staged PRD must carry the standing product capsule
# unchanged and retain every historical AC id — a vanished criterion is either
# an accident or an unrecorded supersession, and supersessions go through the
# ERD-DELTA (D-107), which keeps the id. Runs only over an existing PRD (v>1);
# fires in --diff too, so the CEO never previews a lossy PRD.
if [ -f "$IN/PRD.md" ] && [ -f "$APPROVED/PRD.md" ]; then
  python3 "$PLANE_DIR/scripts/check-prd-additive.py" "$APPROVED/PRD.md" "$IN/PRD.md" \
    || { record_catch check-prd-additive; reject "PRD additive guard rejected the delta (D-136) — a staged PRD must carry the standing product capsule and every historical AC id; record supersessions in ERD-DELTA.md, do not delete the criterion"; }
fi

# --- D-56: declared externals must carry captured reality ---
# Every contracts.externals entry names a capture (raw probe output recorded
# from the REAL dependency). A freeze that declares an external without its
# capture is the v6/M5 failure mode — mocks built from the TPM's imagination
# — and is rejected here. Staged captures nobody references are also
# rejected (dead weight in the frozen spec).
EXT_CONTRACTS="$APPROVED/contracts.json"
[ -f "$IN/contracts.json" ] && EXT_CONTRACTS="$MERGED_CONTRACTS"
if [ "$CONTRACTS_USABLE" = 1 ] && [ -f "$EXT_CONTRACTS" ]; then
  SWBP_IN="$IN" SWBP_APPROVED="$APPROVED" python3 - "$EXT_CONTRACTS" <<'PYD56' || rejected
import json, os, sys
from pathlib import Path
c = json.load(open(sys.argv[1]))
staging, approved = os.environ["SWBP_IN"], os.environ["SWBP_APPROVED"]
errs, referenced = [], set()
for e in c.get("externals", []):
    if not (isinstance(e, dict) and e.get("id") and e.get("probe") and e.get("capture")):
        errs.append("every contracts.externals entry needs id, probe and capture"); break
    cap = e["capture"]
    if not cap.startswith("captures/") or ".." in cap:
        errs.append(f"{e['id']}: capture must be a captures/ path, got {cap!r}"); continue
    referenced.add(cap)
    src = Path(staging, cap) if Path(staging, cap).is_file() else Path(approved, cap)
    if not src.is_file():
        errs.append(f"{e['id']}: capture not found in staging or {approved}: {cap} "
                    f"(run the probe against the real dependency and stage its raw output)")
    elif cap.endswith(".json"):
        try:
            json.load(open(src))
        except json.JSONDecodeError as ex:
            errs.append(f"{e['id']}: capture is not valid JSON: {cap}: {ex}")
cap_dir = Path(staging, "captures")
staged = {str(p.relative_to(staging)) for p in cap_dir.rglob("*") if p.is_file()} if cap_dir.is_dir() else set()
orphans = sorted(staged - referenced)
if orphans:
    errs.append("staged captures not referenced by any contracts.externals entry: " + ", ".join(orphans))
if errs:
    sys.exit("REFREEZE FAIL (D-56): " + "; ".join(errs))
PYD56
elif [ -n "$CHANGED_CAPTURES" ] && [ ! -f "$EXT_CONTRACTS" ]; then
  reject "staging has captures/ but no contracts.json declares them (D-56: captures enter only via contracts.externals)"
fi

# --- D-235: every contracts.prototype_refs path names a frozen prototype file ---
if [ "$CONTRACTS_USABLE" = 1 ] && [ -f "$EXT_CONTRACTS" ]; then
  SWBP_IN="$IN" SWBP_APPROVED="$APPROVED" python3 - "$EXT_CONTRACTS" <<'PYD235' || rejected
import json, os, sys
from pathlib import Path
c = json.load(open(sys.argv[1]))
staging, approved = os.environ["SWBP_IN"], os.environ["SWBP_APPROVED"]
refs = c.get("prototype_refs") or {}
errs = []
if not isinstance(refs, dict):
    errs.append("contracts.prototype_refs must be an object of file -> [prototype paths]")
else:
    for src, paths in sorted(refs.items()):
        if not isinstance(paths, list) or not paths:
            errs.append(f"prototype_refs[{src}] must be a non-empty list"); continue
        for ref in paths:
            if not (isinstance(ref, str) and ref.startswith("prototype/") and ".." not in ref):
                errs.append(f"prototype_refs[{src}]: {ref!r} is not a prototype/ path"); continue
            if not (Path(staging, ref).is_file() or Path(approved, ref).is_file()):
                errs.append(f"prototype_refs[{src}]: {ref} is not staged or frozen")
if errs:
    sys.exit("REFREEZE FAIL (D-235): " + "; ".join(errs))
PYD235
fi

# --- INV-4: test-visible surface ⊆ locked surface, checked on the MERGED
# preview (current frozen state + incoming overlay) BEFORE the human sees the
# approval prompt. A TPM test that reaches past the contracts is rejected
# here — it never gets frozen (D-32).
PREVIEW="$(mktemp -d)"
trap 'rm -rf "$PREVIEW" ${EXT_STAGE_TMP:+"$EXT_STAGE_TMP"}' EXIT
mkdir -p "$PREVIEW/tests"
[ -d tests ] && cp -R tests/. "$PREVIEW/tests/" 2>/dev/null || true
[ -d "$IN/tests" ] && cp -R "$IN/tests/." "$PREVIEW/tests/"
while IFS= read -r f; do [ -n "$f" ] || continue; rm -f "$PREVIEW/$f"; done <<< "$REMOVED_FILES"   # preview reflects the post-delta suite
INV4_CONTRACTS="$APPROVED/contracts.json"
[ -f "$IN/contracts.json" ] && INV4_CONTRACTS="$MERGED_CONTRACTS"
[ "$CONTRACTS_USABLE" = 0 ] \
  || python3 "$PLANE_DIR/scripts/check-test-surface.py" --tests-dir "$PREVIEW/tests" --contracts "$INV4_CONTRACTS" \
  || { record_catch check-test-surface; reject "INV-4 rejected the delta — fix the tests or lock the surface in contracts.json, then restage"; }

# --- D-300: a control or page this freeze adds is used by a browser test --------
# D-315, same script: a new web app's browser tab has its own name and icon.
# The CEO judges look and feel; whether a flow works is the suite's to prove. The
# comparison with the standing spec and tests keeps older gaps out of the way.
UI_TEST_ARGS=(--old-contracts "$APPROVED/contracts.json" --new-contracts "$INV4_CONTRACTS"
              --old-tests tests --new-tests "$PREVIEW/tests")
[ -f "$IN/ERD-DELTA.md" ] && UI_TEST_ARGS+=(--erd-delta "$IN/ERD-DELTA.md")
[ "$CONTRACTS_USABLE" = 0 ] \
  || python3 "$PLANE_DIR/scripts/check-ui-tests.py" "${UI_TEST_ARGS[@]}" \
  || { record_catch check-ui-tests; reject "the UI test gate rejected the delta (D-300/D-315): each item above would be left for a person to check"; }

# --- S6: reverse-direction test lint (live tests vs NEW ACs) ------------
# The v58 defect class (correction log 2026-07-25): the forward lints check
# STAGED tests against live ACs, but a carried-forward test that mocked every
# URL silently coupled with a new AC the other way — the AC's guard never ran
# and an unsatisfiable assertion shipped. Runs on the merged preview (current
# frozen suite + incoming overlay), scoped to the tests this delta touches
# (D-128 amend): any whole-world mock the delta introduces, and any
# carried-forward test citing an AC this delta adds, is rejected at freeze.
# A legacy whole-world mock in an UNtouched carried test is grandfathered —
# a hard halt on old content would freeze the pipeline (9 such patterns
# exist in testchat's live suite as of this writing).
python3 "$PLANE_DIR/scripts/check-test-direction.py" --tests-dir "$PREVIEW/tests" \
  --staging "$IN" --approved "$APPROVED" --repo-tests tests \
  || { record_catch check-test-direction; reject "S6 rejected the delta (reverse-direction lint) — see findings above; restage a URL-scoped test or re-attribute the AC"; }

# --- D-78/D-179: freeze-time satisfiability + inventory preflight ---
# The plan gate's exact plan↔inventory bijection means a new route or
# entry_point whose implementing file is outside contracts.files is
# unimplementable by ANY EM — every plan gets rejected, and the ladder burns
# EM strikes and model swaps against an impossible spec (testchat v51/M28:
# ~75 minutes, two EM swaps, one seat escalation). The unsatisfiability is
# provable from the spec alone, so it is proved HERE, before the freeze applies
# — and in --diff mode too, so a preview never presents a doomed delta as valid.
# D-179 applies the plan gate's existing membership rule at the same door:
# after D-136 merges carried scalar metadata, every smoke_checks/no_edit_files
# entry must still name a member of the new contracts.files inventory. Vortex
# v27 passed the freeze with stale manager.py entries and failed only after the
# first plan call; this check rejects that merged state before the cycle starts.
if [ "$CONTRACTS_USABLE" = 1 ] && [ -f "$IN/contracts.json" ]; then
  python3 "$PLANE_DIR/scripts/validate-plan.py" --spec-preflight "$APPROVED/contracts.json" "$MERGED_CONTRACTS" \
    || { record_catch validate-plan; reject "spec preflight rejected the delta (D-78/D-179) — repair the named inventory mismatch or implementing-file gap and restage"; }
fi

# --- D-261: every verbatim coder brief fits the plan gate's MAX_BRIEF_CHARS ---
# Everything v92: a 2591-char brief passed the freeze, mechanical synthesis
# produced a plan the gate rejected, and the EM fallback paraphrased every
# brief. Reject it here, in --diff mode too, naming the brief and its length.
if [ -f "$IN/ERD-DELTA.md" ]; then
  python3 "$PLANE_DIR/scripts/validate-plan.py" --check-brief-lengths "$IN/ERD-DELTA.md" \
    || { record_catch validate-plan; reject "a verbatim coder brief exceeds MAX_BRIEF_CHARS (D-261) — tighten or split the named brief and restage"; }
fi

# --- D-270..D-272, D-276: every staged instruction must be one the build can use
# A brief under a near-miss heading, an unreadable dependency line and a
# mistyped repair note used to be skipped in silence and surface at planning
# or mid-build. Names shared between parts (test ids, table columns) are
# compared here too. At v1 the briefs live in ERD.md. Runs in --diff mode.
INSTRUCTIONS="$IN/ERD-DELTA.md"
if [ "$V" -eq 0 ] && [ ! -f "$INSTRUCTIONS" ]; then INSTRUCTIONS="$IN/ERD.md"; fi
if [ "$CONTRACTS_USABLE" = 1 ] && [ -f "$INSTRUCTIONS" ]; then
  python3 "$PLANE_DIR/scripts/validate-plan.py" --check-instructions \
    "$INSTRUCTIONS" "$INV4_CONTRACTS" "$PREVIEW/tests" \
    || { record_catch instruction-checks; reject "staged instructions would be ignored or cannot be satisfied (D-270/D-271/D-272/D-276) — each line above names the text and the accepted form"; }
fi

# --- D-319: the coder writes the code -----------------------------------------
# Most briefs of 2026-09 to 2026-12 held the finished code, so the build measured
# copying. PRD, ERD, delta, contracts and every brief are read. Runs in --diff mode.
python3 "$PLANE_DIR/scripts/validate-plan.py" --check-finished-code "$IN" \
  || { record_catch finished-code; reject "staged instructions carry finished code (D-319) — each line above names the text"; }

# --- D-327: no lesson the next supervisor loads may tell it to supply the code --
# Testchat v146 and Vortex v75 were built that way by another model, on advice
# in their own correction logs. Reads the app's guidance. Runs in --diff mode.
python3 "$PLANE_DIR/scripts/guidance_audit.py" . \
  || { record_catch guidance; reject "the app's guidance contradicts a role rule (D-327) — each line above names the place"; }

# --- Item 1: every changed test function must carry an owning-file pin ---
# testchat v99: the AC-161 oracle was a genuinely NEW test riding no
# test_mapping pin — the file-granular milestone slice emptied its task and
# the default verdict could pass without running it. The function-level delta
# (finding-1) names exactly which test functions this freeze adds or modifies;
# each must pin its owner file in contracts.test_mapping or the ERD-DELTA
# "## Test-to-file mapping" section AT FREEZE TIME. Infra-level changes
# (fixtures/helpers/imports) and carried tests stay grandfathered — only the
# function-granular term is gated (S6/D-128 lesson: a whole-file pin demand
# would halt every freeze on a 50-test file whose fixture changed). Runs in
# --diff mode too, so the CEO never reviews a delta the pipeline will reject.
# Pins come from the MERGED contracts (D-136 carries standing pins), or from
# the standing file when nothing is staged: reading only the staged delta
# reported a carried pin's modified test as unpinned (vortex v49 review).
PIN_GATE_ARGS=(--old-root . --new-root "$IN")
if [ -f "$MERGED_CONTRACTS" ]; then
  PIN_GATE_ARGS+=(--test-mapping "$MERGED_CONTRACTS")
elif [ -f "$APPROVED/contracts.json" ]; then
  PIN_GATE_ARGS+=(--test-mapping "$APPROVED/contracts.json")
fi
[ -f "$IN/ERD-DELTA.md" ] && PIN_GATE_ARGS+=(--erd-delta "$IN/ERD-DELTA.md")
if [ "$CONTRACTS_USABLE" = 1 ] && ! python3 "$PLANE_DIR/scripts/refreeze_delta.py" pin-gate "${PIN_GATE_ARGS[@]}" \
    $READABLE_TEST_FILES; then
  record_catch refreeze_delta-pin-gate
  reject "owning-file pin gate rejected the delta — every added or modified test function must name its owner file in contracts.test_mapping (or the ERD-DELTA '## Test-to-file mapping' section); see the listing above and restage"
fi

# --- Checks that can only be settled after the apply, previewed (D-269) -------
# The smoke red-check (M35) depends on which new tests already pass, and the
# boundary check (D-248) on the collected node-ids. When this staging is going
# back anyway, or is a preview, say now what they are likely to reject. These
# lines are warnings: the real checks below still decide.
changed_smoke_checks() {  # $1 frozen contracts  $2 merged contracts
  python3 - "$1" "$2" <<'PYEOF'
import json, sys

def load(path):
    # First freeze (v0->v1): no standing contracts.json exists yet. Treat
    # missing prior contracts as {} — every staged smoke check is then
    # new/red-checked, the correct semantics for a greenfield freeze.
    try:
        with open(path) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}

old = load(sys.argv[1]).get("smoke_checks", {})
new = load(sys.argv[2]).get("smoke_checks", {})
no_edit = set(load(sys.argv[2]).get("no_edit_files", []))
for f, cmd in sorted(new.items()):
    if f in no_edit:
        continue
    if old.get(f) != cmd:
        print(f + "\t" + cmd)
PYEOF
}
preview_late_checks() {
  if [ "$READABLE_TEST_FILES" = "$CHANGED_TEST_FILES" ]; then
    python3 "$PLANE_DIR/scripts/validate-plan.py" --preview-boundaries "$PREVIEW" "$INV4_CONTRACTS" \
      || echo "WARNING: could not preview the module boundary check" >&2
  fi
  [ -f "$IN/contracts.json" ] || return 0
  local smoke file cmd
  smoke=$(changed_smoke_checks "$APPROVED/contracts.json" "$MERGED_CONTRACTS") || return 0
  [ -n "$smoke" ] || return 0
  if ! "$PLANE_DIR/scripts/sandbox-run.sh" -- true >/dev/null 2>&1; then
    echo "NOT CHECKED: the sandbox is unavailable here, so new smoke checks were not previewed. The apply runs them." >&2
    return 0
  fi
  while IFS=$'\t' read -r file cmd; do
    if [ -n "$cmd" ] && "$PLANE_DIR/scripts/sandbox-run.sh" -- sh -c "$cmd" >/dev/null 2>&1 </dev/null; then
      echo "WARNING: the smoke check for $file already passes, so the apply will reject it unless tests pinned to $file already pass too (M35): $cmd" >&2
    fi
  done <<< "$smoke"
}
if [ "$CONTRACTS_USABLE" = 1 ] && { [ "$REJECTED" -gt 0 ] || [ "$MODE" = diff ]; }; then
  preview_late_checks
fi
finish_preflights

# --- Build the full diff (deterministic — its hash is the approval token) ---
# Advisory on both preview and apply, using the post-overlay suite.
SYNTH_ERD="$IN/ERD-DELTA.md"
if [ "$V" -eq 0 ] && [ ! -f "$SYNTH_ERD" ]; then SYNTH_ERD="$IN/ERD.md"; fi
python3 "$PLANE_DIR/scripts/validate-plan.py" --preview-synthesis-pins \
  "$PREVIEW" "$INV4_CONTRACTS" "$SYNTH_ERD" $CHANGED_TEST_FILES \
  || echo "WARNING: could not finish the synthesis ownership preview" >&2
# D-293, advisory (never blocks): files this freeze builds that no test watches.
# Repeated after the freeze, because among the preflight output it was overlooked.
TEST_GAPS=$(python3 "$PLANE_DIR/scripts/refreeze_delta.py" test-gaps \
  "$INV4_CONTRACTS" "$SYNTH_ERD" "$APPROVED" "$PREVIEW") \
  || echo "WARNING: could not finish the test-gap advisory" >&2
[ -z "$TEST_GAPS" ] || printf '%s\n' "$TEST_GAPS"

DIFF_FILE=".pipeline-state/refreeze-pending.diff"
mkdir -p .pipeline-state
show_diff() {  # $1 current-path  $2 incoming-path
  if [ -f "$1" ]; then
    diff -u "$1" "$2" || true   # rc 1 = differences; that is the point
  else
    echo "(new file)"
    cat "$2"
  fi
}
{
  for f in $CHANGED_DOCS; do
    echo ""
    echo "--- $APPROVED/$f ---"
    if [ "$f" = "contracts.json" ]; then
      show_diff "$APPROVED/$f" "$MERGED_CONTRACTS"   # D-136: preview the merged result, not the delta
    else
      show_diff "$APPROVED/$f" "$IN/$f"
    fi
  done
  for f in $CHANGED_TEST_FILES; do
    echo ""
    echo "--- $f ---"
    show_diff "$f" "$IN/$f"
  done
  for f in $CHANGED_CAPTURES $CHANGED_PROTOTYPE; do
    echo ""
    echo "--- $APPROVED/$f ---"
    show_diff "$APPROVED/$f" "$IN/$f"
  done
  if [ "$RETIRE_ERD_DELTA" -eq 1 ]; then
    echo ""
    echo "--- $APPROVED/ERD-DELTA.md (RETIRED — no behavioral delta) ---"
    # Labels suppress diff's file timestamps. /dev/null's timestamp changes
    # between --diff and --approve, which otherwise changes DIFF-SHA even
    # though staging is byte-identical (D-109).
    diff -u --label "$APPROVED/ERD-DELTA.md" --label /dev/null \
      "$APPROVED/ERD-DELTA.md" /dev/null || true
  fi
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    echo ""
    echo "--- $f (REMOVED) ---"
    diff -u --label "$f" --label /dev/null "$f" /dev/null || true
  done <<< "$REMOVED_FILES"
} > "$DIFF_FILE"
DIFF_SHA=$(sha256sum "$DIFF_FILE" | awk '{print $1}')

echo "=============================================="
echo "  Re-freeze: spec v$V -> v$NEW"
echo "=============================================="
cat "$DIFF_FILE"

# --- D-56 visibility: the capture gate only fires on DECLARED externals, and
# nothing mechanical can prove a spec touches no external interface. The only
# non-gate action is a heuristic: when a spec declares ZERO externals but the
# staged artifacts reference URLs, surface a focused warning — declaring
# externals is the one actor the human knows about, and testchat froze v8 and
# v9 with externals undeclared (the capture gate could never fire). Zero
# externals with no URL evidence is silent by design — it is the common case
# and the unconditional note was retired 2026-08-02 (repeated warnings
# desensitize; the plan gate and the freeze-time human review remain).
EXT_COUNT=$(SWBP_C="$EXT_CONTRACTS" python3 -c \
  "import json,os; print(len(json.load(open(os.environ['SWBP_C'])).get('externals') or []))" \
  2>/dev/null || echo 0)
if [ "$EXT_COUNT" -eq 0 ]; then
  _http_hits=$( { grep -rlE 'https?://' "$IN/tests" "$MERGED_CONTRACTS" 2>/dev/null || true; } | head -5)
  if [ -n "$_http_hits" ]; then
    echo ""
    echo "  WARNING (D-56): staged artifacts reference http(s):// URLs but the"
    echo "  spec declares ZERO external interfaces — likely undeclared externals"
    echo "  (the v8/v9 class). HALT and demand probes+captures from the TPM"
    echo "  before running the pipeline:"
    echo "$_http_hits" | sed 's/^/    /'
  fi
else
  echo ""
  echo "  D-56: $EXT_COUNT declared external interface(s); captures verified above."
fi

# --- D-80: D-68 debt sweep on the delta's inventory (advisory) ---------------
# The D-68 gate fires on a file's FIRST post-D-68 pipeline edit, so
# pre-existing unjustified handlers in a legacy inventory file fail the gate
# mid-run regardless of the new work. Fired twice: app.js (2026-07-17,
# cleared by live-fix) and models.py T11 (M28 — forced the v54 recut, and
# both local EMs revised the WRONG handler during the escalation). The
# 07-17 template-debt note recorded the class; recording is not mechanizing.
# Surface the debt HERE, at spec time, so remediation directives (M28c
# style) enter the spec on day one. Advisory by design: the right response
# may be a justification comment, a remediation directive, or acceptance —
# a TPM/CEO call, not a freeze blocker.
SWEEP_FILES=$(SWBP_C="$INV4_CONTRACTS" python3 -c "
import json, os, pathlib
c = json.load(open(os.environ['SWBP_C']))
print('\n'.join(f for f in c.get('files', []) if pathlib.Path(f).is_file()))" 2>/dev/null || true)
if [ -n "$SWEEP_FILES" ]; then
  SWEEP_ARGS=()
  while IFS= read -r _f; do [ -n "$_f" ] && SWEEP_ARGS+=("$_f"); done <<< "$SWEEP_FILES"
  if ! SWEEP_OUT=$(python3 "$PLANE_DIR/scripts/check-swallowed-errors.py" "${SWEEP_ARGS[@]}"); then
    echo ""
    echo "  WARNING (D-80): pre-existing D-68 debt in this delta's inventory —"
    echo "  each file's first pipeline edit will FAIL the swallowed-error gate"
    echo "  on these OLD handlers regardless of the new work (M28 v54 recut"
    echo "  class). Get remediation directives into THIS spec, or bounce it:"
    echo "$SWEEP_OUT" | sed 's/^/    /'
  fi
fi

if [ "$MODE" = "diff" ]; then
  # Repeat-preview detector (verify-loop guard): a --diff that reprints an
  # identical DIFF-SHA with no apply between is the signature of an agent
  # (or operator) re-confirming green instead of applying. Record this
  # preview's SHA in the .pipeline-state scratch the --diff path already
  # writes to (refreeze-pending.diff / the contracts-merge preview land
  # there too — read-only w.r.t. the tree and frozen lane; the marker is
  # gitignored ephemeral scratch, wiped by teardown), and escalate the
  # message when the previous preview matched. Single-slot by design: only
  # an immediately repeated identical preview nags — alternating previews of
  # two distinct deltas each carry a different SHA and never false-trigger.
  mkdir -p .pipeline-state
  _prev_preview_sha=$(cat .pipeline-state/last-preview-sha 2>/dev/null || true)
  printf '%s\n' "$DIFF_SHA" > .pipeline-state/last-preview-sha
  echo ""
  echo "DIFF-SHA: $DIFF_SHA"
  echo "PREVIEW ONLY — nothing was applied; all preflights above are GREEN"
  echo "  (D-121: these ARE the verdict — apply is cleared)."
  if [ "$_prev_preview_sha" = "$DIFF_SHA" ]; then
    echo "  NOTE: you already previewed this exact diff and did not apply it."
    echo "  A --diff changes nothing and will keep printing this; the only"
    echo "  remaining step is the apply below."
  else
    echo "  Re-running with --diff prints this same preview and changes nothing."
  fi
  echo ""
  echo ">>> TO APPLY, run the SAME command without --diff:"
  echo ">>>     scripts/refreeze.sh $STAGED_FROM"
  exit 0
fi

# --- Record what changes BEFORE applying (drives the affected-subtree reset) ---
OLD_NODEIDS=$(cat "$APPROVED/test-nodeids" 2>/dev/null || true)
DELTA_CONTRACTS=""
if [ -f "$IN/contracts.json" ]; then
  DELTA_CONTRACTS=$(python3 - "$APPROVED/contracts.json" "$MERGED_CONTRACTS" <<'PYEOF'
import json, sys
from pathlib import Path
old_p, new_p = sys.argv[1], sys.argv[2]
def entries(path):
    if not Path(path).exists():
        return {}
    c = json.load(open(path))
    out = {}
    for ep in c.get("entry_points", []):
        out[ep] = ("entry_point", ep)
    # "ui" walks with the id-bearing families: pre-fix it was omitted, so a
    # ui-only freeze produced an empty delta — silently pre-D-86, then as a
    # false D-86 halt (testchat M31 break-log finding #5; D-86 alt (b)).
    for key in ("routes", "schemas", "errors", "ui"):
        for e in c.get(key, []):
            out[e["id"]] = (key, json.dumps(e, sort_keys=True))
    return out
old, new = entries(old_p), entries(new_p)
changed = sorted(
    set(k for k in old if k not in new)            # removed
    | set(k for k in new if k not in old)          # added
    | set(k for k in new if k in old and old[k] != new[k])  # modified
)
print("\n".join(changed))
PYEOF
  )
fi

# Pre-apply snapshot of the frozen contracts: the M35 smoke red-check
# compares against THIS, not against the installed copy (which by the time
# the check runs has already been overwritten by the apply).
mkdir -p .pipeline-state
cp "$APPROVED/contracts.json" .pipeline-state/refreeze-old-contracts.json 2>/dev/null || true

# --- Apply decision ---
# D-95 (auto default) then D-121 (2026-08-06): every mechanical preflight
# above already died on hard failure — reaching this line means the artifact
# IS approved by the gates the pipeline actually enforces. The old y/N
# prompted the CEO after that point, on artifacts the gates had already
# cleared, on a diff the CEO could not judge (~62KB re-touched ERDs turned
# it into a rubber-stamp for five straight testchat refreezes v60–v64).
# D-121 removes the remaining approval paths (--approve hash-bound apply,
# --interactive y/N) entirely, per the CEO ruling that a human verdict adds
# no value on a machine-authored diff whose gates already ran. The DIFF-SHA
# above is the audit trail.
echo ""
echo "auto-approved (D-121): all mechanical preflights green; DIFF-SHA $DIFF_SHA"

# --- Snapshot the pre-apply test sources (function-level delta, finding-1) ---
# refreeze_delta.py diffs each staged test file's OLD bytes (this snapshot)
# against the NEW bytes (the applied tree) at FUNCTION granularity, so the
# DELTA's changed_tests names exactly the test functions this freeze changed
# instead of every test in a touched file. A brand-new test file has no old
# source: refreeze_delta.py treats it as fully changed, which is correct.
mkdir -p .pipeline-state/old-tests
for f in $CHANGED_TEST_FILES; do
  [ -f "$f" ] || continue
  mkdir -p ".pipeline-state/old-tests/$(dirname "$f")"
  cp "$f" ".pipeline-state/old-tests/$f"
done

# --- Transactional guard (D-151) ---
# The apply below mutates the frozen lane; a failed commit rolls back to HEAD
# (git restore --source=HEAD), which is only sound if the lane had no
# pre-existing uncommitted edits to clobber. The frozen lane is committed by
# every prior refreeze, so dirt here is a real anomaly, not a normal state.
# The incoming/ staging dir is excluded from the lane by construction: it is
# untracked in real repos (gitignored), consumed on success, and preserved
# on failure for retry — the rollback must never touch it.
LANE_DIRT=$(git status --porcelain --untracked-files=all -- tests/ scripts/.approved/ ':(exclude)scripts/.approved/incoming')
if [ -n "$LANE_DIRT" ]; then
  die "frozen lane is dirty before apply (uncommitted changes in tests/ or scripts/.approved/ outside the incoming/ staging dir) — commit or stash them first; a failed freeze commit must roll back to HEAD safely. Files:
$LANE_DIRT"
fi

# --- Apply ---
# Transactional apply (extends D-151): from the first mutation below until
# the freeze commit succeeds, ANY failure — not only a failed commit — must
# leave the frozen lane exactly as HEAD had it (the Vortex first-freeze run:
# the M35 smoke red-check died after the apply and left tests/spec
# half-applied). The handler chains the PREVIEW cleanup the earlier trap
# owned, restores tracked lane files, and git-cleans files this apply
# CREATED (new DELTA-vN.json / ERD-DELTA-vN.md are untracked if the failure
# precedes git add). incoming/ staging is never touched: it survives a
# failed freeze for retry.
MIGRATE_PIN=0
if [ "${SWBP_MIGRATE_PIN:-0}" = 1 ]; then
  [ -f .swbp ] && [ ! -L .swbp ] && git ls-files --error-unmatch .swbp >/dev/null \
    && [ -z "$(git status --porcelain -- .swbp)" ] || die "cannot migrate an uncommitted builder pin"
  MIGRATE_PIN=1
fi
REFREEZE_APPLIED=0
on_refreeze_exit() {
  rc=$?
  rm -rf "$PREVIEW" ${EXT_STAGE_TMP:+"$EXT_STAGE_TMP"}
  [ "$rc" -eq 0 ] && return 0
  [ "$REFREEZE_APPLIED" = "1" ] || return 0
  echo "REFREEZE FAIL: failure after apply (rc=$rc) — rolling back the applied freeze to HEAD" >&2
  # Restore only lanes HEAD has: before an app's first freeze there is no
  # scripts/.approved/ (or tests/) in HEAD, the pathspec cannot match, and the
  # clean below alone undoes the apply (rich-adoption v1, 2026-10-08).
  rb_paths=() rb_new=()
  if [ "$MIGRATE_PIN" = 1 ]; then rb_paths+=(.swbp); fi
  for rb_p in tests scripts/.approved; do
    if git cat-file -e "HEAD:$rb_p" 2>/dev/null; then rb_paths+=("$rb_p/"); else rb_new+=("$rb_p/"); fi
  done
  if [ "${#rb_paths[@]}" -gt 0 ]; then
    git restore --source=HEAD --staged --worktree -- "${rb_paths[@]}" ':(exclude)scripts/.approved/incoming' \
      || echo "REFREEZE WARNING: rollback restore failed — inspect tests/ and scripts/.approved/ manually before retrying" >&2
  fi
  # A lane absent from HEAD: unstage anything the apply staged there, so the
  # clean below can remove it. Never applied to a lane HEAD tracks.
  if [ "${#rb_new[@]}" -gt 0 ]; then
    git reset -q -- "${rb_new[@]}" 2>/dev/null \
      || echo "REFREEZE WARNING: rollback unstage failed — inspect ${rb_new[*]} manually before retrying" >&2
  fi
  git clean -f -- tests/ scripts/.approved/ ':(exclude)scripts/.approved/incoming' \
    || echo "REFREEZE WARNING: rollback clean failed — inspect tests/ and scripts/.approved/ manually before retrying" >&2
}
trap on_refreeze_exit EXIT
REFREEZE_APPLIED=1
VERSIONED_ERD_DELTA=""
for f in $CHANGED_DOCS; do
  if [ "$f" = "contracts.json" ]; then
    cp "$MERGED_CONTRACTS" "$APPROVED/$f"   # D-136: install the merged full file
  else
    cp "$IN/$f" "$APPROVED/$f"
  fi
done
if [ -f "$IN/ERD-DELTA.md" ]; then
  VERSIONED_ERD_DELTA="$APPROVED/ERD-DELTA-v$NEW.md"
  cp "$IN/ERD-DELTA.md" "$VERSIONED_ERD_DELTA"
elif [ "$V" -eq 0 ]; then
  # The first freeze is a whole-project instruction slice, so its complete
  # ERD is also the immutable v1 delta snapshot. v1 deliberately does not
  # require the TPM to duplicate that content in ERD-DELTA.md, but D-140's
  # active-range planner still requires a versioned snapshot for every
  # meaningful modern freeze.
  VERSIONED_ERD_DELTA="$APPROVED/ERD-DELTA-v$NEW.md"
  cp "$APPROVED/ERD.md" "$VERSIONED_ERD_DELTA"
fi
if [ "$RETIRE_ERD_DELTA" -eq 1 ]; then
  rm -f "$APPROVED/ERD-DELTA.md"
fi
for f in $CHANGED_TEST_FILES; do
  mkdir -p "$(dirname "$f")"
  cp "$IN/$f" "$f"
done
while IFS= read -r f; do
  [ -n "$f" ] || continue
  rm -f "$f"    # `git add tests/` below stages the deletion
done <<< "$REMOVED_FILES"
for f in $CHANGED_CAPTURES $CHANGED_PROTOTYPE; do
  mkdir -p "$APPROVED/$(dirname "$f")"
  cp "$IN/$f" "$APPROVED/$f"
done

# --- Re-collect the frozen test node-ids ---
# D-51 revised: AST extraction is the PRIMARY method, not a fallback.
# INV-1 means tests are written before the code they import — pytest
# --collect-only can fail partially (symbols not yet created) or fully
# (modules not yet created), producing incomplete node-id sets that corrupt
# the manifest. AST extraction finds every def test_* without importing
# anything. pytest is tried second as a SUPPLEMENT: if it succeeds and
# finds MORE node-ids (parametrized tests expand at collect time), its set
# replaces the AST set. If it fails or finds fewer, AST wins.
#
# pytest runs only in the sandbox (the canonical Linux environment). Static
# AST collection remains the non-executing fallback when imports are not yet
# buildable; generated tests never execute on the operator's host.
echo "collecting test node-ids..."
AST_NODEIDS=$(python3 "$PLANE_DIR/scripts/refreeze_delta.py" static-nodeids)
AST_COUNT=$(printf '%s\n' "$AST_NODEIDS" | grep -c '::' || true)
if [ "$AST_COUNT" -eq 0 ]; then
  die "AST found no test functions in tests/ — a frozen spec without a suite cannot gate anything"
fi
echo "  AST: $AST_COUNT node-ids"

COLLECT_OUT=".pipeline-state/refreeze-collect.out"
COLLECT_ERR=".pipeline-state/refreeze-collect.err"
# A failed collector can emit a long partial list. Count alone cannot
# establish which parameter cases survived in an edited file.
collect_ids() {
  "$PLANE_DIR/scripts/sandbox-run.sh" -- pytest "$1" --rootdir=. --collect-only -q -p no:cacheprovider \
    >"$COLLECT_OUT" 2>"$COLLECT_ERR" || return 1
  grep '^tests/.*::' "$COLLECT_OUT"
}
COLLECTED_FILES=".pipeline-state/refreeze-collected-files"
: > "$COLLECTED_FILES"
if PYTEST_NODEIDS=$(collect_ids tests/); then
  PYTEST_COUNT=$(printf '%s\n' "$PYTEST_NODEIDS" | wc -l)
else
  PYTEST_COUNT=0
fi
if [ "$PYTEST_COUNT" -ge "$AST_COUNT" ]; then
  echo "  pytest: collected $PYTEST_COUNT node-ids via sandbox"
  NODEIDS="$PYTEST_NODEIDS"
  printf '%s\n' "$NODEIDS" | cut -d: -f1 | sort -u > "$COLLECTED_FILES"
else
  echo "  using static collection with sandbox verification of changed parameter cases"
  NODEIDS="$AST_NODEIDS"
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    # Retry only a file for which the static fallback loses recorded cases.
    if printf '%s\n' "$OLD_NODEIDS" | awk -F '::' -v f="$f" '$1 == f && /\[/ {seen=1} END {exit !seen}'; then
      if case_ids=$(collect_ids "$f"); then
        remaining=$(printf '%s\n' "$NODEIDS" | awk -F '::' -v f="$f" '$1 != f && NF > 1')
        NODEIDS=$(printf '%s\n' "$remaining" "$case_ids" | sed '/^$/d' | sort -u)
        printf '%s\n' "$f" >> "$COLLECTED_FILES"
      fi
    fi
  done <<< "$CHANGED_TEST_FILES"
fi
rm -f "$COLLECT_OUT" "$COLLECT_ERR"
printf '%s\n' "$NODEIDS" > "$APPROVED/test-nodeids"

# --- Record the delta for the orchestrator's affected-subtree reset (D-31) ---
TMP=".pipeline-state"
mkdir -p "$TMP"
printf '%s\n' "$OLD_NODEIDS"        > "$TMP/refreeze-old-nodeids"
printf '%s\n' "$CHANGED_TEST_FILES" > "$TMP/refreeze-changed-files"
printf '%s\n' "$REMOVED_FILES"      > "$TMP/refreeze-removed-files"
printf '%s\n' "$DELTA_CONTRACTS"    > "$TMP/refreeze-changed-contracts"
# D-86: changed_files is a PER-DELTA declaration. A freeze that does not stage
# contracts.json declares no scope of its own — inheriting the previous
# version's list would silently widen this delta.
CONTRACTS_STAGED=0
case " $CHANGED_DOCS " in *" contracts.json "*) CONTRACTS_STAGED=1 ;; esac
# Delta computation (incl. the D-116 relabel guard) lives in refreeze_delta.py
# so it has a real producer test; the state files above are its inputs.
python3 "$PLANE_DIR/scripts/refreeze_delta.py" "$NEW" "$APPROVED/test-nodeids" "$CONTRACTS_STAGED"
rm -rf "$TMP/old-tests"
rm -f "$COLLECTED_FILES" "$TMP/refreeze-old-nodeids" "$TMP/refreeze-changed-files" "$TMP/refreeze-removed-files" "$TMP/refreeze-changed-contracts"

# D-248: check carried references too, including a tests-only removal.
if [ -f "$APPROVED/contracts.json" ]; then
  # Report beside the smoke red-check below rather than instead of it (D-269).
  python3 "$PLANE_DIR/scripts/validate-plan.py" --check-boundaries || rejected
  python3 "$PLANE_DIR/scripts/validate-plan.py" --preview-collected-pins "$NEW" \
    || echo "WARNING: could not preview runtime test ownership" >&2
fi

# --- D-75: red-before-green check on the delta (warn-only) -------------------
# INV-1 means a newly frozen test is written before the code it gates. Run the
# delta's tests NOW, against the pre-implementation tree: any that already
# PASS will never observe the milestone being built and gate nothing — the
# green-suite/broken-app family (v6/M5 imagined mocks; M16's hit-counter
# counting hidden DOM text). Legitimate early passes exist (no_edit_files
# acceptance per D-65, carried-forward behavior), so this surfaces a claim
# for the human, never a halt. changed_tests is the runnable channel; the
# frozen-set filter remains a defensive backstop for legacy artifacts.
# The marker lives in .pipeline-state, NOT .cache: host-owned diagnostics
# must not sit in sandbox-writable storage (a symlink planted there would
# turn the host marker write below into a write through the link).
rm -f .pipeline-state/redcheck-already-green
RED_IDS=$(python3 - "$NEW" "$APPROVED/test-nodeids" <<'PYEOF'
import json, sys
from pathlib import Path
new_v, nodeids_path = sys.argv[1], sys.argv[2]
current = set(Path(nodeids_path).read_text().splitlines())
delta = json.load(open(f"scripts/.approved/DELTA-v{new_v}.json"))
print("\n".join(t for t in delta.get("changed_tests", []) if t in current))
PYEOF
)
if [ -n "$RED_IDS" ]; then
  echo "red-before-green check (D-75): running $(printf '%s\n' "$RED_IDS" | grep -c '::') delta test(s) against the pre-implementation tree..."
  python3 "$PLANE_DIR/scripts/test-verdict.py" prepare-redcheck \
    || die "red-before-green cache is unsafe"
  RED_ARGS=()
  while IFS= read -r _t; do [ -n "$_t" ] && RED_ARGS+=("$_t"); done <<< "$RED_IDS"
  red_rc=0
  "$PLANE_DIR/scripts/sandbox-run.sh" --rw .cache -- pytest -p no:cacheprovider -p swbp_hung_test --rootdir=. --json-report \
    --json-report-file=.cache/redcheck-report.json "${RED_ARGS[@]}" >/dev/null 2>&1 || red_rc=$?
  SWBP_REDCHECK_ERD="$VERSIONED_ERD_DELTA" python3 "$PLANE_DIR/scripts/test-verdict.py" redcheck "$red_rc" "${RED_ARGS[@]}" \
    || die "red-before-green sandbox produced no safe readable report (a hung test is named above) — run refreeze inside the Linux dev VM; staged tests are never executed on the host"
  python3 "$PLANE_DIR/scripts/test-verdict.py" prepare-redcheck \
    || die "red-before-green cache cleanup is unsafe"
else
  echo "red-before-green check (D-75): delta carries no runnable test changes — nothing to check"
fi

# --- M35: smoke checks must be RED on the pre-implementation tree ------------
# A smoke check that passes on the tree BEFORE the milestone runs gates
# nothing: the task can be accepted with zero implementation. testchat M35:
# the app.js smoke check grepped three pre-existing symbols
# (webToggle/pollStatus/queueRender) and T1 sailed through with no real
# acceptance — the milestone's new behavior was never probed. So a NEW or
# CHANGED smoke check must fail on the current tree. Exemptions: D-65
# no_edit_files (their acceptance is green-on-unchanged BY CONTRACT), and a
# re-freeze over a tree that already carries an earlier run's implementation
# (the D-75 evidence must name this file, D-244 — then the
# warning is the verdict, not a halt).
if [ "$CONTRACTS_STAGED" = "1" ] && [ -f "$IN/contracts.json" ]; then
  NEW_SMOKE=$(changed_smoke_checks ".pipeline-state/refreeze-old-contracts.json" "$MERGED_CONTRACTS")
  if [ -n "$NEW_SMOKE" ]; then
    echo "smoke red-check (M35): running new/changed smoke check(s) against the current tree..."
    SMOKE_RED_FAIL=0
    while IFS=$'\t' read -r _f _cmd; do
      [ -n "$_f" ] || continue
      if [ -n "$_cmd" ] && "$PLANE_DIR/scripts/sandbox-run.sh" -- sh -c "$_cmd" >/dev/null 2>&1; then
        echo "  NOT RED: smoke check for $_f PASSES on the current tree — it gates nothing:"
        echo "    $_cmd"
        if [ -f .pipeline-state/redcheck-already-green ] && grep -Fxq -- "$_f" .pipeline-state/redcheck-already-green; then
          echo "  WARNING: tests pinned to $_f already pass. Re-verify after the run."
        else
          SMOKE_RED_FAIL=1
        fi
      else
        echo "  red as expected: $_f"
      fi
    done <<< "$NEW_SMOKE"
    if [ "$SMOKE_RED_FAIL" = "1" ]; then
      reject "a staged smoke check passes on the pre-implementation tree — it gates nothing (M35: a vacuous app.js smoke check accepted T1 with zero evidence). Reauthor the check to probe the delta's new behavior so it is red before the milestone runs, or pin real tests."
    fi
    rm -f .pipeline-state/redcheck-already-green
  fi
fi
[ "$REJECTED" -eq 0 ] || die "$REJECTED check(s) rejected the applied freeze, listed above. It is being rolled back"

# --- Re-freeze: hash-pin every frozen artifact, bump VERSION ---
{
  for f in $(python3 "$PLANE_DIR/scripts/spec_artifacts.py" documents) test-nodeids; do
    [ -f "$APPROVED/$f" ] && sha256sum "$APPROVED/$f"
  done
  # D-140: an active milestone may span skipped freezes. Keep every immutable
  # per-freeze instruction slice hash-pinned so later planning never receives
  # only the newest ERD-DELTA.md and silently loses earlier work.
  find "$APPROVED" -maxdepth 1 -type f -name 'ERD-DELTA-v*.md' \
    | sort | while read -r f; do sha256sum "$f"; done
  # Pin every file under tests/ (not only .py): non-.py fixtures a TPM
  # could stage would otherwise install unpinned, and the phase-gate
  # cross-check (INV-1 addition coverage) requires the disk set and
  # pinned set to be equal. Bytecode caches (__pycache__, .pytest_cache)
  # are runtime artifacts a pytest run creates — hashing them
  # into the manifest guarantees a "spec tampered" halt on the next
  # test run (testchat M25 hit this three times in one session).
  find tests -type f \
    -not -path '*/__pycache__/*' \
    -not -path '*/.pytest_cache/*' \
    | sort | while read -r f; do sha256sum "$f"; done
  if [ -d "$APPROVED/captures" ]; then
    find "$APPROVED/captures" -type f | sort | while read -r f; do sha256sum "$f"; done
  fi
  if [ -d "$APPROVED/prototype" ]; then
    find "$APPROVED/prototype" -type f | sort | while read -r f; do sha256sum "$f"; done
  fi
  if [ -f ".swbp-release.json" ]; then
    sha256sum ".swbp-release.json"
  fi
} > "$APPROVED/frozen-manifest"
echo "$NEW" > "$APPROVED/VERSION"

# --- Commit the durable record; consume the staging dir ---
git add tests/ "$APPROVED/frozen-manifest" "$APPROVED/VERSION" \
  "$APPROVED/test-nodeids" "$APPROVED/DELTA-v$NEW.json"
for f in $CHANGED_DOCS; do git add "$APPROVED/$f"; done
[ -n "$VERSIONED_ERD_DELTA" ] && git add "$VERSIONED_ERD_DELTA"
if [ "$RETIRE_ERD_DELTA" -eq 1 ]; then git add "$APPROVED/ERD-DELTA.md"; fi
for f in $CHANGED_CAPTURES $CHANGED_PROTOTYPE; do git add "$APPROVED/$f"; done
if [ "$MIGRATE_PIN" = 1 ]; then
  python3 - "$SWBP_PLANE_SHA" <<'PYPIN'
import sys
from pathlib import Path
import re
p = Path(".swbp")
updated, n = re.subn(r"(?m)^ref=(?:[0-9a-f]{40}|main)$", "ref=" + sys.argv[1], p.read_text())
if "track=main" not in updated.splitlines():
    updated = updated.rstrip("\n") + "\ntrack=main\n"
if n != 1:
    raise SystemExit("expected exactly one legacy builder pin")
p.write_text(updated)
PYPIN
  git add .swbp
fi
if [ -n "${SWBP_REFREEZE_KIND:-}" ]; then   # its value was checked before anything changed
  SWBP_EXTRA_TRAILERS="${SWBP_EXTRA_TRAILERS:+$SWBP_EXTRA_TRAILERS
}Swbp-Refreeze-Kind: $SWBP_REFREEZE_KIND"
  export SWBP_EXTRA_TRAILERS
fi
swbp_commit tpm "[refreeze v$NEW]" || {
  # D-151, extended: the on_refreeze_exit trap owns the rollback for EVERY
  # post-apply failure now; this block just reports and exits non-zero.
  commit_rc=$?
  echo "REFREEZE FAIL: freeze commit failed (rc=$commit_rc)" >&2
  exit "$commit_rc"
}
REFREEZE_APPLIED=0   # committed — the exit trap must never roll back a frozen freeze
rm -rf "$IN"
# D-237: show the new spec version on the CEO dashboard (a view; never fails the freeze).
[ "${SWBP_DASHBOARD:-1}" = "1" ] && { python3 "$PLANE_DIR/scripts/dashboard.py" . >/dev/null 2>&1 || true; }

echo ""
echo "=============================================="
echo "  Frozen as v$NEW"
echo "  Next: run scripts/orchestrate.sh — only the"
echo "  affected subtree is reset and re-run."
echo "=============================================="
if [ -n "$TEST_GAPS" ]; then
  echo ""
  echo "Before building:"
  printf '%s\n' "$TEST_GAPS"
fi
