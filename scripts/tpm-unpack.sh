#!/usr/bin/env bash
# tpm-unpack.sh — split a TPM chat reply into refreeze staging (D-38).
#
# Reads the TPM's reply (file argument, else the clipboard, else stdin),
# extracts every "=== FILE: <path> ===" ... "=== END FILE ===" block, and
# writes the files under scripts/.approved/incoming/ for refreeze.sh.
#
# This script only STAGES. The trust model: nothing is installed until
# refreeze.sh's mechanical preflights pass — apply is then automatic
# (D-95/D-121; there is no human approval step in the refreeze lane).
# Paths are validated against the refreeze whitelist, fail-closed — one bad
# path (traversal, src/, anything unexpected) rejects the whole reply.
#
# Usage: tpm-unpack.sh [--force] [reply-file]
#   --force   replace a non-empty staging dir (previous milestone leftovers);
#             the old staging is removed only after the new reply validates
set -euo pipefail
cd "${SWBP_APP_ROOT:-$(cd "$(dirname "$0")/.." && pwd -P)}"  # D-186: swbp sets the app root

IN_DIR="scripts/.approved/incoming"
die() { echo "TPM-UNPACK FAIL: $*" >&2; exit 1; }

FORCE=0 SRC=""
for a in "$@"; do
  case "$a" in
    --force) FORCE=1 ;;
    -*) die "unknown flag: $a (usage: tpm-unpack.sh [--force] [reply-file])" ;;
    *) SRC="$a" ;;
  esac
done

if [ -n "$SRC" ]; then
  [ -f "$SRC" ] || die "reply file not found: $SRC"
  INPUT=$(cat "$SRC")
elif [ ! -t 0 ]; then
  INPUT=$(cat)
elif command -v pbpaste >/dev/null 2>&1; then
  INPUT=$(pbpaste)
elif command -v wl-paste >/dev/null 2>&1; then
  INPUT=$(wl-paste)
elif command -v xclip >/dev/null 2>&1; then
  INPUT=$(xclip -selection clipboard -o)
else
  die "no reply source: pass a file, pipe stdin, or install a clipboard tool"
fi
[ -n "$INPUT" ] || die "reply is empty"

REPLACING=0
if [ -d "$IN_DIR" ] && [ -n "$(find "$IN_DIR" -type f 2>/dev/null | head -1)" ]; then
  [ "$FORCE" -eq 1 ] \
    || die "staging dir not empty: $IN_DIR (leftovers from a previous freeze?) — rerun with --force to replace"
  REPLACING=1
fi

# The reply goes through a temp file: python3 - takes its PROGRAM from stdin,
# so the heredoc below owns stdin and a pipe would be silently clobbered.
# The files are written to a fresh temp dir and replace $IN_DIR only after the
# WHOLE reply validates: a malformed --force reply must never cost the CEO a
# valid staged spec (review 2026-12-06: the old order deleted first).
REPLY_TMP=$(mktemp)
NEW_DIR=$(mktemp -d)
trap 'rm -f "$REPLY_TMP"; rm -rf "$NEW_DIR"' EXIT
printf '%s\n' "$INPUT" > "$REPLY_TMP"

# D-186: spec_artifacts.py is a plane file; resolve it from the plane root
# (the builder snapshot swbp exports, else this script's own checkout).
PLANE_SCRIPTS="${SWBP_PLANE_SNAPSHOT:+$SWBP_PLANE_SNAPSHOT/scripts}"
PLANE_SCRIPTS="${PLANE_SCRIPTS:-$(cd "$(dirname "$0")" && pwd -P)}"

python3 - "$NEW_DIR" "$REPLY_TMP" "$PLANE_SCRIPTS" "$IN_DIR" <<'PYEOF'
import re
import sys
from pathlib import Path

new_dir = Path(sys.argv[1])
text = Path(sys.argv[2]).read_text()
in_dir = Path(sys.argv[4])

sys.path.insert(0, sys.argv[3])
from spec_artifacts import allowed_description, is_allowed

# The same policy module is consumed by refreeze and tpm-pack. Validate here
# too so a bad reply fails with a named culprit before anything is staged.
BLOCK = re.compile(
    r"^=== FILE: (.+?) ===\n(.*?)^=== END FILE ===$", re.M | re.S
)

blocks = BLOCK.findall(text)
if not blocks:
    sys.exit(
        "TPM-UNPACK FAIL: no '=== FILE: <path> ===' blocks found in the reply — "
        "ask the TPM to resend using the mandatory reply format"
    )

# An opener outside every complete block has no closing marker: the reply was
# cut off (a chat length limit) or garbled. Staging the complete blocks alone
# would silently drop that file's change (review 2026-12-06: a full PRD plus
# an ERD with no END marker exited 0 and staged only the PRD). An opener
# INSIDE a block is that file's content and stays legal.
OPENER = re.compile(r"^=== FILE: (.+?) ===$", re.M)
spans = [m.span() for m in BLOCK.finditer(text)]
unclosed = [
    m.group(1).strip() for m in OPENER.finditer(text)
    if not any(start <= m.start() < end for start, end in spans)
]
if unclosed:
    sys.exit(
        "TPM-UNPACK FAIL: reply is incomplete — no '=== END FILE ===' for: "
        + ", ".join(unclosed)
        + " (truncated reply?) — nothing staged; ask the TPM to resend the "
        "whole reply"
    )

errs, files = [], {}
for raw_path, content in blocks:
    path = raw_path.strip()
    if not is_allowed(path):
        errs.append(
            f"disallowed path: {path!r} "
            f"(allowed: {allowed_description()}; no traversal)"
        )
        continue
    if not content.strip():
        errs.append(f"empty content for {path}")
        continue
    if path in files:
        errs.append(f"duplicate block for {path}")
        continue
    files[path] = content

if errs:
    for e in errs:
        print(f"TPM-UNPACK FAIL: {e}", file=sys.stderr)
    sys.exit(1)

for path, content in files.items():
    dest = new_dir / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content)
    print(f"staged: {in_dir / path} ({len(content.splitlines())} lines)")
PYEOF

# The reply is valid and fully written: only now does it replace the staging.
if [ "$REPLACING" -eq 1 ]; then
  rm -rf "$IN_DIR"
fi
mkdir -p "$IN_DIR"
if ! cp -R "$NEW_DIR"/. "$IN_DIR"/; then
  trap 'rm -f "$REPLY_TMP"' EXIT   # keep the validated copy for the operator
  die "could not install the validated reply into $IN_DIR — it is kept at $NEW_DIR"
fi

echo
echo "tpm-unpack: staged under $IN_DIR — review and install with: scripts/refreeze.sh"
