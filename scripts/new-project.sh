#!/usr/bin/env bash
# new-project.sh — create a new builder-targeted app (D-186)
#
#   scripts/new-project.sh [--targeted] <project-name> [--from <blueprint>] [--skip-bootstrap]
#
# Creates <project-name> as a sibling of the blueprint checkout with NO control
# plane: child-owned files, app CI + swbp-guard workflows, and a `.swbp` link to
# the blueprint's main. The pipeline runs from the builder:
# `scripts/swbp <cmd> --app <project>`. --skip-bootstrap skips only the LLM
# preflight. (`--targeted` is accepted for compatibility; it is the only mode.
# The copy-seed and born-linked modes were retired with the sync layer at
# stage F, D-218.)
set -euo pipefail

SKIP_BOOTSTRAP=0
BLUEPRINT_OVERRIDE=""
[ "${1:-}" = "--targeted" ] && shift
case "${1:-}" in
  --linked) echo "ERROR: --linked was retired at stage F (D-218) — apps are builder-targeted; run without it" >&2; exit 1 ;;
  ""|-*) echo "usage: scripts/new-project.sh [--targeted] <project-name> [--from <blueprint>] [--skip-bootstrap]" >&2; exit 1 ;;
esac
PROJECT_NAME="$1"; shift
while [ $# -gt 0 ]; do
  case "$1" in
    --from) BLUEPRINT_OVERRIDE="${2:?--from needs a path}"; shift 2 ;;
    --skip-bootstrap) SKIP_BOOTSTRAP=1; shift ;;
    *) echo "ERROR: unknown option: $1" >&2; exit 1 ;;
  esac
done

LLM_PORT="${SANDBOX_LLM_PORT:-1234}"
LLM_HOST="${LLM_HOST:-localhost}"
LLM_URL="http://$LLM_HOST:$LLM_PORT/v1/chat/completions"

die() { echo "ERROR: $*" >&2; exit 1; }
step() { echo "--- $* ---"; }

# Cross-platform sed in-place (macOS/BSD needs '' arg; GNU/Linux does not)
if sed --version >/dev/null 2>&1; then
  SED_INPLACE=(sed -i)        # GNU sed (Linux, CI)
else
  SED_INPLACE=(sed -i '')     # BSD sed (macOS)
fi

# Step 0: Pre-flight check (Rules 1 & 4). Model-agnostic: never hardcode one.
# A model is loaded (Rule 4: halt on an unreachable LLM), and every seat
# already mapped passes the Rule 1 admission test, seat-check.sh, which runs
# it through the real llm-call.sh (D-209). The old 5-token probe of the first
# listed model refused any reply that put text in reasoning_content, which
# Rule 1 allows when the artifact still arrives in content (review
# 2026-12-06). A seat not mapped yet is reported, never claimed as admitted.
seat_mapped() {
  local var
  var="SWBP_$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')_MODEL"
  [ -n "${!var:-}" ] && return 0
  [ -f "$HOME/.config/sw-dev-blueprint/models.env" ] \
    && grep -qE "^[[:space:]]*(export[[:space:]]+)?$var=[^[:space:]]" \
       "$HOME/.config/sw-dev-blueprint/models.env"
}

llm_preflight() {
  local blueprint="$1" role
  step "Pre-flight: checking local LLM at $LLM_HOST:$LLM_PORT ..."
  LOADED_MODELS="$(curl -s --max-time 10 "http://$LLM_HOST:$LLM_PORT/v1/models" \
    | python3 -c 'import sys,json
try:
    for m in json.load(sys.stdin)["data"]:
        print(m["id"])
except Exception:
    pass' || true)"
  [ -n "$LOADED_MODELS" ] || die "no model loaded in LM Studio. Load one and retry."
  echo "  loaded:"
  printf '%s\n' "$LOADED_MODELS" | sed 's/^/    /'
  for role in coder em; do
    if seat_mapped "$role"; then
      "$blueprint/scripts/seat-check.sh" "$role" \
        || die "the $role seat failed the Rule 1 admission test (seat-check.sh, D-209) — fix its profile or map another model, then retry"
    else
      echo "  $role seat not mapped yet — after mapping it, run $blueprint/scripts/seat-check.sh $role (Rule 1)"
    fi
  done
}

# --- D-186: builder-targeted birth -------------------------------------------
# The app is born with no control plane. One seed commit, made through the
# provenance broker (`swbp commit`), so the app guard sees a clean history.
born_targeted() {
  local name="$1" blueprint="$2" skip_bootstrap="$3"
  local target birth_sha f wf

  [ -x "$blueprint/scripts/swbp" ] || die "not a builder checkout (no scripts/swbp): $blueprint"
  [ -d "$blueprint/app-template" ] || die "builder missing app-template/: $blueprint"
  [ -f "$blueprint/CLAUDE.md" ] || die "blueprint missing CLAUDE.md — cannot seed: $blueprint"
  git var GIT_AUTHOR_IDENT >/dev/null 2>&1 \
    || die "git identity missing — set user.name/user.email (or GIT_AUTHOR_*/GIT_COMMITTER_* env)"
  target="$(cd "$blueprint/.." && pwd -P)/$name"
  [ -e "$target" ] && die "target already exists: $target"
  birth_sha="$(python3 "$blueprint/scripts/milestone_plane.py" latest)"
  git -C "$blueprint" cat-file -e "$birth_sha:scripts/swbp" 2>/dev/null \
    || die "builder main $birth_sha has no committed scripts/swbp — commit it first"

  echo "🧬 Builder-targeted seeding: $name"
  echo "   builder: $blueprint @ ${birth_sha:0:12}"
  echo "   target:  $target"
  echo ""
  if [ "$skip_bootstrap" = 0 ]; then llm_preflight "$blueprint"; echo ""; fi

  mkdir -p "$target/.github/workflows" "$target/docs" "$target/tasks"
  # D-222: no Containerfile/.dockerignore/container-build workflow — the
  # builder owns the sandbox recipe and builds it at first pipeline use.
  for f in CLAUDE.md CONVENTIONS.md README.md .gitignore .gate-paths opencode.json \
           requirements.txt .env.example; do
    if git -C "$blueprint" cat-file -e "$birth_sha:$f" 2>/dev/null; then
      git -C "$blueprint" show "$birth_sha:$f" > "$target/$f"
    fi
  done
  git -C "$blueprint" archive "$birth_sha:app-template" .github/workflows | tar -x -C "$target"
  ln -s CLAUDE.md "$target/AGENTS.md"
  printf 'repo=developer-learner/sw-dev-blueprint\nref=%s\ntrack=main\n' "$birth_sha" > "$target/.swbp"

  find "$target" -type f \( -name "*.md" -o -name "*.yml" -o -name "*.yaml" \) \
    -exec "${SED_INPLACE[@]}" "s/\[PROJECT_NAME\]/$name/g" {} +
  python3 - "$target/CLAUDE.md" "$blueprint" "$target" <<'PY'
import sys
from pathlib import Path
path, builder, app = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
note = f"""> **D-186 — builder-targeted app.** This repo carries no control plane.
> Every `scripts/<name>.sh` named below means
> `{builder}/scripts/swbp <name> --app {app} [-- args]`. The builder version
> follows main at freeze and stays fixed for the milestone. A person's change
> to tests, the frozen spec, or pipeline adaptations goes through
> `swbp commit --app {app} -- "<subject>" <files>`.

"""
head, _, rest = path.read_text().partition("\n")
path.write_text(head + "\n\n" + note + rest)
PY

  cat > "$target/docs/DECISIONS.md" <<'DOC'
# DECISIONS.md — Architectural Decision Log

> Every non-obvious technical decision goes here with the reasoning.
> Format: date, decision, why, what not to suggest.

---
DOC
  cat > "$target/tasks/CURRENT.md" <<DOC
# CURRENT — $name

No active milestone yet. First milestone: author the frozen spec
(PRD/ERD/contracts/tests) with your TPM, stage it under
scripts/.approved/incoming/, then from the builder:
  $blueprint/scripts/swbp refreeze --app $target -- scripts/.approved/incoming
  $blueprint/scripts/swbp orchestrate --app $target
DOC
  printf '# BACKLOG\n\n(quiet — nothing queued)\n' > "$target/tasks/BACKLOG.md"

  git init -q -b main "$target"
  "$blueprint/scripts/swbp" commit --app "$target" --ref "$birth_sha" -- \
    "chore: seed $name (builder-targeted, sw-dev-blueprint @ ${birth_sha:0:12})" -A \
    || die "seed commit failed"

  echo ""
  echo "✅ $name is born builder-targeted at $target (no control plane)"
  echo "   builder main at birth: ${birth_sha:0:12} (.swbp)"
  echo "   next: map the model seats in ~/.config/sw-dev-blueprint/models.env"
  echo "         (SWBP_EM_MODEL=<name>, SWBP_CODER_MODEL=<name>) and check each with"
  echo "         $blueprint/scripts/seat-check.sh em|coder (Rule 1, D-209);"
  echo "         create a venv, author the spec, then $blueprint/scripts/swbp refreeze --app $target"
}

BLUEPRINT_DIR="${BLUEPRINT_OVERRIDE:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)}"
BLUEPRINT_DIR="$(cd "$BLUEPRINT_DIR" && pwd -P)"
born_targeted "$PROJECT_NAME" "$BLUEPRINT_DIR" "$SKIP_BOOTSTRAP"
