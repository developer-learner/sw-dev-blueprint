#!/usr/bin/env bash
# orchestrate.sh v3 — walks the EM's task DAG from a frozen TPM spec.
#
# Shell owns ALL procedure (D-05 applied uniformly, D-26): ordering, state,
# completion, escalation counters. LLM tiers only produce artifacts:
#   EM    -> tasks/plan.json (decomposition) and tasks/diagnosis.json (consults)
#   coder -> exactly one file per task, gate-enforced
# Tests are TPM-authored, frozen in scripts/.approved/ + tests/, and RUN by
# this script via pytest --json-report. There is no test-authoring agent.
#
# D-53: EM/coder are called over bare HTTP (scripts/llm-call.sh), one
# completion per call — no agent harness in the loop. The shell gathers
# context (reads the frozen files a call needs) into the prompt, sends it,
# and writes the model's answer to disk itself: a JSON artifact for the EM
# (schema-constrained), the one named file for the coder (sentinel-wrapped,
# same convention refreeze/tpm-unpack already use). This retires the
# `opencode serve` / `--attach` / agent-mode machinery (D-40..D-52), whose
# seams caused every failure of the first three supervised runs and caught
# none of them — the actual trust boundary was always the sandbox lanes and
# the gates below, never the harness.
#
# The TPM is a human-operated web chat: escalations are packaged as batched,
# copy-pasteable bundles under .pipeline-state/escalations/ (D-29), and its
# answers come back as a delta applied by scripts/refreeze.sh (D-31).
#
# Exit codes: 0 feature done (delta-mapped tests green) · 1 hard failure or
# gate violation · 2 halted awaiting TPM (escalation batch written).
#
# Verdict scope (D-112): milestone completion is judged by the delta's
# dependent set — the union of every test node-id the plan mapped — never by
# the carried-forward suite. The FULL frozen suite is an on-demand regression
# check: scripts/orchestrate.sh --full-suite.
set -euo pipefail

MAX_TASK_STRIKES="${MAX_TASK_STRIKES:-2}"      # coder attempts per brief (D-70: 2 arms the escalation ladder — consult/verdicts were dead code for ~23 milestones under 1; D-69's run budget bounds the thrash fail-fast guarded against)
MAX_BRIEF_REVISIONS="${MAX_BRIEF_REVISIONS:-1}" # EM brief_wrong rewrites per task
MAX_PLAN_REVISIONS="${MAX_PLAN_REVISIONS:-2}"   # EM plan re-emits per run (validation retries + decomposition_wrong); default 2: the validator's error feedback demonstrably fixes plans on the second emit (testchat M6)
AGENT_TIMEOUT="${AGENT_TIMEOUT:-1800}"
# die() lives here — BEFORE the D-168 entry guard: the guard's failure paths
# call it, and under `set -u` a call to a not-yet-defined function is itself
# a fatal unbound reference. (The first D-168 cut defined die() ~240 lines
# later; any preflight rejection would have died as "die: unbound variable"
# instead of its message.)
die() { DIE_MESSAGE="$*"; echo "FAIL: $*" >&2; exit 1; }
# PLANE_DIR must exist before ANY reference (set -u): initialized empty here,
# set by plane_entry_guard below — snapshot root inside a snapshot, and also
# under DRYRUN so a dry-run continuation can never build "/scripts/..." paths.
PLANE_DIR=""
unset RUN_TESTS_INITIAL_FULL_VERDICT

# --- D-168: pinned-plane immutable snapshot (BEGIN extract markers) ----------
# Ruling 2026-08-22: pinned ref = authority · immutable snapshot = execution.
# Since stage F (D-218) the ONLY entry is the builder: `swbp orchestrate --app
# <app>` resolves the app's `.swbp` pin, materializes that exact commit into a
# content-addressed snapshot ($XDG_CACHE_HOME/swbp-plane/<sha>), records the
# sha (the mid-milestone adoption guard lives in swbp), and execs this script
# from the snapshot with SWBP_PLANE_SNAPSHOT set and cwd = the app. Every
# helper resolves inside the snapshot ($PLANE_DIR). The hosted / linked-child
# entry (.template-version pin, installed-plane verification) was retired with
# the sync layer: a direct launch is refused, never guessed at.
_plane_self() {       # absolute path of this script, POSIX-only symlink walk
  # (no `readlink -f`: absent on stock macOS < 13)
  local t="$1" link
  while [ -L "$t" ]; do
    link="$(readlink "$t")"
    case $link in
      /*) t="$link" ;;
      *) t="$(dirname "$t")/$link" ;;
    esac
  done
  printf '%s\n' "$(cd "$(dirname "$t")" && pwd -P)/$(basename "$t")"
}
plane_entry_guard() { # runs BEFORE first mutation
  if [ -n "${SWBP_PLANE_SNAPSHOT:-}" ]; then
    PLANE_DIR="$(cd "$(dirname "$(_plane_self "${BASH_SOURCE[0]}")")/.." && pwd -P)"
    return 0
  fi
  die "orchestrate runs only through the builder: <blueprint>/scripts/swbp orchestrate --app <app> (D-186; the hosted/linked-child entry was retired at stage F, D-218)"
}
plane_entry_guard "$@"
# --- D-168 END ---------------------------------------------------------------
CONTEXT_BUDGET_TOOL="$PLANE_DIR/scripts/context-budget.py"
COMPLETION_LEDGER_TOOL="$PLANE_DIR/scripts/completion-ledger.py"

# D-180: resolve the endpoint from the same CEO-owned configuration as the
# seat calls BEFORE the reachability probe runs.  Explicit per-run environment
# values remain authoritative, independently for host and port.  Read the file
# in a subshell so loading endpoint defaults cannot overwrite model-seat
# overrides or any unrelated orchestrator setting in the parent shell.
resolve_llm_endpoint() {
  local cfg="$HOME/.config/sw-dev-blueprint/models.env"
  local explicit_host="${SANDBOX_LLM_HOST:-}"
  local explicit_port="${SANDBOX_LLM_PORT:-}"
  local configured="" file_host="" file_port=""
  if [ -f "$cfg" ]; then
    configured="$(
      unset SANDBOX_LLM_HOST SANDBOX_LLM_PORT
      # shellcheck disable=SC1090
      . "$cfg"
      printf '%s\t%s' "${SANDBOX_LLM_HOST:-}" "${SANDBOX_LLM_PORT:-}"
    )"
    file_host="${configured%%$'\t'*}"
    file_port="${configured#*$'\t'}"
  fi
  SANDBOX_LLM_HOST="${explicit_host:-${file_host:-localhost}}"
  SANDBOX_LLM_PORT="${explicit_port:-${file_port:-1234}}"
  # D-263: say where the port came from, for every model-call failure.
  if [ -n "$explicit_port" ]; then LLM_PORT_SOURCE="exported SANDBOX_LLM_PORT"
  elif [ -n "$file_port" ]; then LLM_PORT_SOURCE="$cfg"
  else LLM_PORT_SOURCE="default"; fi
  export SANDBOX_LLM_HOST SANDBOX_LLM_PORT
}

# seat_model <role> — the model a seat is mapped to: SWBP_<ROLE>_MODEL from
# the environment, else from models.env, read in a subshell (D-263). Sourcing
# models.env into this shell overwrote the run's exported SANDBOX_LLM_PORT,
# so the EM smoke probed a stale port while the coder used the live one
# (Everything M3.5, Vortex reloads moving Qwen4 between :8301 and :8302).
seat_model() {
  local var cfg="$HOME/.config/sw-dev-blueprint/models.env"
  var="SWBP_$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')_MODEL"
  if [ -n "${!var:-}" ]; then
    printf '%s\n' "${!var}"
  elif [ -f "$cfg" ]; then
    (
      # shellcheck disable=SC1090
      . "$cfg" >/dev/null 2>&1
      printf '%s\n' "${!var:-}"
    )
  fi
}

# Wave 1 (D-107-class): the required plan/task keys, named verbatim in every
# plan-emission prompt. The EM is stateless (D-53) and response_format is only
# advisory when the server ignores it; naming keys inline stops the model
# inventing key names (observed 2026-08-02 model-add: top-level "plan" for
# "tasks", per-task "test_nodes" for "tests").
EM_TASK_KEYS='SCHEMA — name these keys verbatim; the validator rejects any others. Top-level object: {"erd_version": N, "version": N, "tasks": [ ... ]} — the tasks array is under the key "tasks" (never "plan"). Each task object has EXACTLY these six keys: {"id": "...", "file": "...", "depends_on": [], "brief": "...", "contracts": [], "tests": ["<node-id>", ...]}. The names test_nodes, acceptance, regression, and status are NOT valid task keys and are rejected.'
# Phase 3: the never-invent-contract-id rule, stated verbatim at every
# plan-emission site next to EM_TASK_KEYS. The rule alone was inoperative —
# the EM still emitted dotted-path guesses like "src.api.models" for
# "src/api/models.py" (5 of 32 archived plan-gate rejections, all subtree
# re-plans) — so the shell also prints the flat verbatim id list (contract_ids)
# the validator accepts. Copying beats deriving.
EM_CONTRACT_ID_RULE='CONTRACT IDS — the task "contracts" array holds ONLY exact strings from the valid-id list the shell prints after this rule (or is empty). Copy ids VERBATIM: a registered id is its exact string — never convert a file path to dotted form (src/api/models.py is a path; "src.api.models" is not a registered id), never add or drop a file extension, never invent a prefix. The validator rejects any contracts entry not on the list.'
contract_ids() {
  # D-124: the verbatim id list is scoped to this milestone, not the
  # accumulated all-milestone dump. Entries whose owner file is in the plan
  # inventory are kept; unattributable ids (ui/external) are kept only when
  # the inventory is frontend or ERD-DELTA names them; entry_points are kept
  # by module match. The validator + contract-repair still reject/drop
  # anything the scope misses, and an empty contracts array is always legal.
  python3 - "$APPROVED/contracts.json" \
    "${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}" <<'PY'
import json, os, sys
c = json.load(open(sys.argv[1]))
try:
    erd = open(sys.argv[2]).read()
except OSError:
    erd = ""
active = os.environ.get("SWBP_CONTRACT_FILES")
files = set(active.splitlines()) if active is not None else set(c.get("files", []))
mods = {f[:-3].replace("/", ".") if f.endswith(".py") else f for f in files}
frontend = any(f.startswith("src/static/") for f in files)
ids = []
def add(x):
    if isinstance(x, str):
        ids.append(x)
    elif isinstance(x, dict) and "id" in x:
        if x.get("file") in files:
            ids.append(x["id"])
        elif not x.get("file") and (frontend or x["id"] in erd):
            ids.append(x["id"])
for key in ("files", "entry_points", "routes", "schemas", "errors", "externals", "ui", "smoke_checks"):
    for x in (c.get(key) or []):
        if isinstance(x, str) and key == "entry_points":
            base = x.split(":", 1)[0]
            if any(base == m or base.startswith(m + ":") for m in mods):
                ids.append(x)
        else:
            add(x)
print(", ".join(dict.fromkeys(ids)))
PY
}
# D-119: the delta-scoped node-id set for re-plan calls. The plan maps only
# node-ids that exercise delta files (carried coverage is shell-routed), so
# the plan's own union IS the delta scope — the same extraction as the
# D-112 verdict union. Re-plan calls print it as a flat list instead of
# shipping the full 198-id test-nodeids file; the EM keeps its safe-omit
# rule, and the validator names any node-id it must still map.
# required_milestone_ids — the frozen milestone tests every plan revision
# must keep mapped (the plan gate rejects a revision missing any, D-233),
# comma-joined for a re-plan prompt; "(none)" without an active delta range.
required_milestone_ids() {
  if [ "${ACTIVE_DELTA_FILES+set}" != "set" ] || [ "${#ACTIVE_DELTA_FILES[@]}" -eq 0 ]; then
    echo "(none)"
    return 0
  fi
  python3 "$PLANE_DIR/scripts/validate-plan.py" --milestone-scope "${ACTIVE_DELTA_FILES[@]}" \
    | paste -sd, - | sed 's/,/, /g' | grep . || echo "(none)"
}

plan_mapped_ids() {
  python3 -c "
import json
try:
    p = json.load(open('tasks/plan.json'))
except (OSError, ValueError):
    print('(none)')
    raise SystemExit(0)
ids = []
for t in p.get('tasks', []):
    for n in t.get('tests', []):
        if n not in ids:
            ids.append(n)
print(', '.join(ids) if ids else '(none)')"
}
# D-69: wall-clock budget for the WHOLE run, in seconds (0 disables). With
# D-60 atomic tasks and a non-thinking local coder, a healthy run finishes in
# minutes — a run that blows past this is thrashing (thinking drift, EM loops,
# misconfiguration), and fail-fast applies to time the same as to strikes.
# Checked BETWEEN phases only (never kills a call mid-flight); on breach the
# run halts and prints the phase-timing table. State persists (D-24): a
# re-run resumes from completed tasks, so a budget halt is cheap.
SWBP_RUN_BUDGET="${SWBP_RUN_BUDGET:-1200}"
# Edit-mode output allowance for the coder (D-59 anchored SEARCH/REPLACE
# blocks). Historically hardcoded to 4096 — half of create mode — because
# testchat M17 showed edit replies are small by design and a smaller budget
# halves the wall-clock cost of a runaway attempt. Made overridable after
# M33 v76 escalated with two attempts truncated mid-prose at the 4096-token
# limit; the seat had exhausted its budget on explanation and never reached
# an edit block. D-217 (2026-10-09, CEO directive): the default is 20480,
# the same allowance create mode gets from the seated profile — a 4096 cap
# truncated legitimate larger edits (M33 v76), and the CEO's standing rule is
# 20K+. 20480 also fits a 32K-context seat with a ~11K-token prompt (rich
# v1). Cost: a runaway attempt runs up to 5x longer before the applier can
# reject it (the run budget still bounds the milestone).
SWBP_CODER_EDIT_MAX_OUTPUT="${SWBP_CODER_EDIT_MAX_OUTPUT:-20480}"
# Parallel coder calls (2026-09-23): how many coder requests may be in flight
# at once. 1 = strictly sequential (the pre-2026-09-23 behavior). Only the
# model CALL overlaps: every reply is still applied, gated, tested and
# committed one task at a time in topological order, and a prefetched reply
# is used only when the prompt the loop builds at consume time is
# byte-identical to the one that produced it. Set >1 only against a server
# that batches concurrent requests (Splash, LM Studio --parallel, mtplx
# --max-batch); a non-batching server (oMLX) gets slower, not faster.
# Resolved when the task phase starts (resolve_parallel_coders): a value on the
# run wins, else the coder model's `parallel_coders` in model-profiles.toml,
# else 1. Hard cap SWBP_PARALLEL_CODERS_MAX (8).
SWBP_PARALLEL_CODERS="${SWBP_PARALLEL_CODERS:-}"
SWBP_PARALLEL_CODERS_MAX=8
RUN_T0=$(date +%s)

# Operate on the CHILD tree, not $0's directory. Under a D-168 plane snapshot
# $0 is the SNAPSHOT's orchestrate.sh, so "$0/.." would cd into the snapshot
# (the blueprint template — no app spec, and a tar extract with no .git),
# breaking every cwd-relative read (APPROVED, git). The re-exec preserved the
# child's cwd; resolve the child repo root from it (D-168 live-fire 2026-08-23).
_toplevel="$(git rev-parse --show-toplevel 2>/dev/null || true)"
[ -n "$_toplevel" ] || _toplevel="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$_toplevel"

# .pipeline-state/ layout (orchestrator-owned, gitignored; delete only as a
# whole — partial deletes desync counters). Documented because a conductor
# once guessed "task-state/" and burned 30 minutes (testchat M4):
#   phase                current phase (em|task|"") — crash checkpoint (D-24)
#   task_target          file the in-flight coder task writes
#   spec_version         frozen VERSION last seen (re-freeze detection)
#   plan_revisions       EM plan re-emit counter (cap: MAX_PLAN_REVISIONS)
#   tasks/<id>.status    pending|done|escalated|blocked (a recheck whose tests
#                        are still due reads "deferred", in memory only, D-280)
#   tasks/<id>.strikes|.revisions|.fp|.lastfail   per-task counters/fingerprint
#   repair-budget.json   failed coder calls by output across refreezes (D-260)
#   repair-history.json  exhausted mapped tests across refreezes (D-254)
#   mypy-green/<sha256>  successful mypy result for one exact source/config state
#   briefs/<id>          EM-revised brief overriding the plan's brief
#   logs/<id>-a<n>.raw|.log   coder attempt transcripts; em-last.raw|.err
#   escalations/<id>/bundle.md, escalations/BATCH.md   TPM bundles (D-29)
# Successful task definitions + output hashes live separately in the tracked
# .pipeline-completions.json ledger (D-108). Runtime state is still ephemeral.
# Accepted D-77 exceptions live in tracked .pipeline-flakes.json (D-111).
STATE_DIR=".pipeline-state"
TASK_STATE="$STATE_DIR/tasks"
BRIEF_DIR="$STATE_DIR/briefs"
LOG_DIR="$STATE_DIR/logs"
PREFETCH_DIR="$STATE_DIR/prefetch"
ESC_DIR="$STATE_DIR/escalations"
COMPLETION_LEDGER=".pipeline-completions.json"
COMPLETION_LEDGER_TOOL="$PLANE_DIR/scripts/completion-ledger.py"
FLAKE_LEDGER=".pipeline-flakes.json"
FLAKE_LEDGER_TOOL="$PLANE_DIR/scripts/flake-ledger.py"
METRICS_REPORT_TOOL="$PLANE_DIR/scripts/metrics-report.py"
ADHERENCE_RECORD=".pipeline-adherence.json"
FLAKE_ESCALATION_THRESHOLD="${SWBP_FLAKE_ESCALATION_THRESHOLD:-3}"
APPROVED="scripts/.approved"
mkdir -p "$STATE_DIR" "$TASK_STATE" "$BRIEF_DIR" "$LOG_DIR" "$ESC_DIR"

# Durable archive of every EM call (survives rm -rf .pipeline-state on success).
# Pure capture — nothing reads these during a run; they feed offline bench-testing
# (scripts/em-bench.sh, backlog item 6).
ARCHIVE_DIR=".em-archive"
mkdir -p "$ARCHIVE_DIR"
# Self-ignoring: the archive must never surface in the clean-tree pre-flight
# or the lane gates — including in children whose repo .gitignore predates
# this feature (.gitignore is not template-owned and never syncs, the same
# gap class as ci.yml). The directory carries its own ignore rule instead of
# depending on one. testchat 2026-07-19 needed a hand-applied ignore line;
# this removes that class.
[ -f "$ARCHIVE_DIR/.gitignore" ] || printf '*\n' > "$ARCHIVE_DIR/.gitignore"
LAST_ARCHIVE_ENTRY=""

# Durable archive of every coder attempt (survives rm -rf .pipeline-state on
# success) — the coder analog of .em-archive (P3-1): the transcripts were
# written under $LOG_DIR/archive and wiped at the success teardown, defeating
# the "Coder-evidence archive (Phase 6, D-115)" intent and foreclosing the
# coder analog of em-bench. Pure capture: nothing reads them during a run.
# Same self-ignoring pattern as .em-archive.
CODER_ARCHIVE_DIR=".coder-archive"
mkdir -p "$CODER_ARCHIVE_DIR"
[ -f "$CODER_ARCHIVE_DIR/.gitignore" ] || printf '*\n' > "$CODER_ARCHIVE_DIR/.gitignore"

# Durable run-measurement sink (Phase 5 instrumentation, 2026-08-06): one
# timestamped row per firing in .measurement/counters. Survives the success
# teardown's rm -rf .pipeline-state (timings.tsv is wiped with it). Pure
# capture — nothing reads it during a run, and a write can never fail the run.
# Same self-ignoring pattern as .em-archive so it never surfaces in the
# clean-tree pre-flight.
MEAS_DIR=".measurement"
mkdir -p "$MEAS_DIR" 2>/dev/null || true
[ -f "$MEAS_DIR/.gitignore" ] || printf '*\n' > "$MEAS_DIR/.gitignore" 2>/dev/null || true
meas() { printf '%s\t%s\n' "$(date -u +%FT%TZ)" "$1" >> "$MEAS_DIR/counters" 2>/dev/null || true; }
# record_catch <gate> — D-207: a run-time gate rejected the local model's
# output. One event per gate per spec version in .catch-ledger.json (the
# D-170 ledger refreeze.sh already writes for the freeze gates); gate-tiering
# reads it. Best-effort: the ledger is the witness, never the verdict.
record_catch() {
  python3 "$PLANE_DIR/scripts/catch-ledger.py" record --gate "$1" \
    --spec-version "${FROZEN_V:-0}" >/dev/null 2>&1 || true
}
# legacy_regression — D-212: at milestone success, run the project's pinned
# pre-existing suite (legacy-pin.json, D-165) in the sandbox and record what
# it shows in .measurement/legacy-v<N>.json. REPORT-ONLY: never gates, never
# fails the run; sets LEGACY_NOTE for the Results entry. No pin -> no-op.
legacy_regression() {
  LEGACY_RECORD="-"
  LEGACY_NOTE=""
  local tool="$PLANE_DIR/scripts/legacy-regression.py" files rc=0 line hung
  files=$(python3 "$tool" targets 2>/dev/null) || { LEGACY_NOTE=" Existing tests: NOT RUN — unreadable legacy pin."; return 0; }
  [ -n "$files" ] || return 0
  local -a targets=()
  while IFS= read -r line; do targets+=("$line"); done <<< "$files"
  mkdir -p .cache
  rm -f .cache/legacy-report.json .cache/running-test.json .cache/hung-trace.txt
  mark "existing-suite regression run (${#targets[@]} files, report-only)"
  "$PLANE_DIR/scripts/sandbox-run.sh" --rw .cache -- pytest -p no:cacheprovider -p swbp_hung_test --rootdir=. -q --json-report \
    --json-report-file=.cache/legacy-report.json "${targets[@]}" >/dev/null 2>&1 || rc=$?
  if line=$(python3 "$tool" report --report .cache/legacy-report.json --pytest-rc "$rc" \
    --spec "$FROZEN_V" --out "$MEAS_DIR/legacy-v$FROZEN_V.json" 2>&1); then
    LEGACY_RECORD="$MEAS_DIR/legacy-v$FROZEN_V.json"
  else
    line="Existing tests: NOT RUN — $line"
  fi
  if [ ! -f .cache/legacy-report.json ] && hung=$(python3 "$PLANE_DIR/scripts/test-verdict.py" interrupted) && [ -n "$hung" ]; then
    line="$line ($hung)"
  fi
  echo "  $line"
  meas "legacy spec=$FROZEN_V $line"
  LEGACY_NOTE=" $line."
}
# Terminal attribution for the exit row (Vortex backlog: fault_role): which
# seat does the operator look at after this run? Set at the terminal halt
# sites below; the default names the harness itself. Values:
#   none         success
#   coder        task failed its strike allowance (fail-fast halt)
#   em           EM output schema-invalid after its retry/revision budget
#   tpm          run halted at the TPM escalation rung (batch halt)
#   environment  EM verdict transient_or_environmental (D-169 operator review)
#   pipeline     budget halt, gate die, crash — the harness, not a seat
FAULT_ROLE="pipeline"

# D-112: verdict scope. Default: milestone done = the delta's mapped
# (dependent) tests green. --full-suite opts the verdict run into the whole
# frozen suite as an on-demand/periodic regression check, where the D-77
# flake triage and the DRIFT halt below apply unchanged.
FULL_SUITE_CHECK=0
for _arg in "$@"; do
  case "$_arg" in
    --full-suite) FULL_SUITE_CHECK=1 ;;
    *) die "unknown argument: $_arg (supported: --full-suite)" ;;
  esac
done

# Single-writer lock on the state dir. Every counter in .pipeline-state/
# (strikes, plan_revisions, phase, task_target, spec_version) is a plain
# file with a write-then-read pattern that assumes no concurrent runs.
# flock -n fails immediately if another orchestrate is already holding
# the lock, so a second run halts with a clear message instead of
# silently corrupting the state files of the run in progress.
# flock(1) ships with Linux/util-linux but not stock macOS. Where it exists,
# use it — the kernel releases the lock automatically when the process exits,
# even on a crash. Where it doesn't, fall back to an atomic mkdir lock keyed by
# owner pid: mkdir is a portable test-and-set, and a liveness check on the
# recorded pid reclaims a lock left by a crashed run (the release flock gets
# for free). Either path makes a second concurrent run halt with a clear
# message instead of corrupting the in-flight run's counter files.
if command -v flock >/dev/null 2>&1; then
  # Model calls close this descriptor and swbp's (9): a call left behind by a
  # killed run reads only its prompt, and kept the next run out (D-288).
  exec 200> "$STATE_DIR/.lock"
  flock -n 200 \
    || die "another scripts/orchestrate.sh is already running (holds $STATE_DIR/.lock) — wait for it to finish or kill it, then retry"
else
  _lockdir="$STATE_DIR/.lockdir"
  if ! mkdir "$_lockdir" 2>/dev/null; then
    _owner=$(cat "$_lockdir/pid" 2>/dev/null || true)
    if [ -z "$_owner" ]; then
      die "another scripts/orchestrate.sh is starting (holds $_lockdir, no pid yet) — wait a moment and retry"
    fi
    if kill -0 "$_owner" 2>/dev/null; then
      die "another scripts/orchestrate.sh is already running (pid $_owner, holds $_lockdir) — wait for it to finish or kill it, then retry"
    fi
    # stale lock from a dead run — reclaim it
    rm -f "$_lockdir/pid"; rmdir "$_lockdir" 2>/dev/null || true
    mkdir "$_lockdir" 2>/dev/null \
      || die "could not acquire state lock $_lockdir (stale-lock reclaim failed) — inspect and remove it manually, then retry"
  fi
  printf '%s\n' "$$" > "$_lockdir/pid"
fi

# --- state helpers (files, not shell vars: crash checkpoint per D-24) ---
read_state()  { [ -f "$STATE_DIR/$1" ] && cat "$STATE_DIR/$1" || true; }
write_state() { printf '%s\n' "$2" > "$STATE_DIR/$1"; }
# Defined with the state helpers, NOT down in the plan phase: the EXIT-trap
# metrics path (record_measurement) calls this on every termination, including
# preflight failures that die before the plan phase is ever reached — an
# undefined function there corrupted the metrics row and noised the log.
plan_revisions_used() { read_state plan_revisions | grep . || echo 0; }
tstat()       { case " ${DEFERRED:-} " in *" $1 "*) echo deferred; return ;; esac; [ -f "$TASK_STATE/$1.status" ] && cat "$TASK_STATE/$1.status" || echo pending; }
set_tstat()   { printf '%s\n' "$2" > "$TASK_STATE/$1.status"; }
counter()     { [ -f "$TASK_STATE/$1.$2" ] && cat "$TASK_STATE/$1.$2" || echo 0; }
set_counter() { printf '%s\n' "$3" > "$TASK_STATE/$1.$2"; }

# BEGIN brief-revision helpers (selftest extracts these functions)
# revise_task_brief <task> <revisions-so-far>: store the EM's revised brief
# from $DIAG_FILE as <task>'s override, stamped with the frozen version.
revise_task_brief() {
  local task="$1" revs="$2"
  set_counter "$task" revisions $((revs + 1))
  python3 -c "
import json, sys
d = json.load(open('$DIAG_FILE'))
sys.stdout.write(d['revised_brief'])" > "$BRIEF_DIR/$task"
  write_state "briefs/$task.spec_version" "$FROZEN_V"
}
# reopen_task <task>: a done task whose brief was revised runs again (D-234).
reopen_task() {
  local task="$1"
  set_tstat "$task" pending
  rm -f "$TASK_STATE/$task."{strikes,fp,lastfail,lastdiff,lastsig,lasthash,brief_attempts,progress}
}
# END brief-revision helpers

# BEGIN intermediate-group L1 recovery (selftest extracts this function)
# record_intermediate_coder_recovery <task-id> <file> <group-state-file> <strikes> <hier-stage>
# Persist an L1 coder self-recovery event before an intermediate hierarchical
# group resets strikes to 0. Routine first-try groups (strikes=0) and EM
# corrective steps (hier_stage=corrective) do not emit L1 events. Idempotent
# across resume/replay via --dedupe-key.
record_intermediate_coder_recovery() {
  local id="$1" file="$2" gstate="$3" gstrikes="$4" hstage="${5:-}"
  [ -f "${PLANE_DIR:-.}/scripts/role_failure_log.py" ] || return 0
  [ "${gstrikes:-0}" -gt 0 ] || return 0
  [ "$hstage" != "corrective" ] || return 0
  local meta_json gidx gregion cr_json dkey
  meta_json=$(python3 - "$gstate" <<'PYGM' 2>/dev/null || true
import json, sys
try:
    s = json.load(open(sys.argv[1]))
    idx = int(s.get("index", 0))
    groups = (s.get("reply") or {}).get("groups") or []
    obs = list(groups[idx]) if 0 <= idx < len(groups) else []
    changes = {
        c.get("id"): c.get("region", "")
        for c in (s.get("packet") or {}).get("changes") or []
        if isinstance(c, dict)
    }
    regions = list(dict.fromkeys(changes.get(o, "") for o in obs if changes.get(o)))
    print(json.dumps({"index": idx, "obligations": obs, "region": ",".join(regions)}))
except Exception:
    pass
PYGM
)
  gidx=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("index",""))' "$meta_json" 2>/dev/null || true)
  gregion=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("region",""))' "$meta_json" 2>/dev/null || true)
  local -a extra_args=()
  if [ -n "$gidx" ]; then
    extra_args+=(--group-index "$gidx")
  fi
  local -a obs_items=()
  local _ob
  while IFS= read -r _ob; do
    [ -n "$_ob" ] && obs_items+=("$_ob")
  done < <(python3 -c 'import json,sys; [print(x) for x in json.loads(sys.argv[1]).get("obligations",[])]' "$meta_json" 2>/dev/null || true)
  if [ "${#obs_items[@]}" -gt 0 ]; then
    extra_args+=(--obligations "${obs_items[@]}")
  fi
  cr_json=$(python3 -c 'import json,sys; d={"attempted":True,"strikes":int(sys.argv[1]),"outcome":"recovered","scope":"intermediate_group"}; idx,reg=sys.argv[2],sys.argv[3]; idx.isdigit() and d.__setitem__("group_index",int(idx)); reg and d.__setitem__("region",reg); print(json.dumps(d))' "$gstrikes" "$gidx" "$gregion" 2>/dev/null || echo '{"attempted":true,"outcome":"recovered"}')
  dkey="v${FROZEN_V:-0}:${id}:${file}:group:${gidx:-unknown}:L1:recovered"
  python3 "${PLANE_DIR:-.}/scripts/role_failure_log.py" record \
    --spec "${FROZEN_V:-0}" --run-id "${SWBP_RUN_ID:-}" --task-id "$id" --file "$file" \
    ${extra_args[@]+"${extra_args[@]}"} \
    --assignment-ref "group:${gidx:-unknown}${gregion:+:${gregion}}" \
    --dedupe-key "$dkey" \
    --role coder --origin CODER_LIMITATION \
    --explanation "Intermediate group ${gidx:-?}${gregion:+ (${gregion})} passed after bounded coder self-repair (${gstrikes} strike(s))" \
    --level L1 --verification "group_check_pass" --status recovered \
    --coder-recovery-json "$cr_json" >/dev/null 2>&1 || true
}
# END intermediate-group L1 recovery

# BEGIN stale-dependent-failure clear (selftest extracts this function)
# A task that passes has new output. Its transitive dependents that are not
# done failed, if they failed, against the OLD output: their .lastfail would
# be appended to their next brief as the current problem (everything v27:
# T12 was handed a failure from before T11's fix and answered SPEC PROBLEM),
# and their .lastsig/.lasthash would let the D-210 no-progress rule call an
# attempt "the same failure again". Clear those three; strikes stay.
clear_dependent_failures() {
  local id="$1" dep
  for dep in $(python3 - "$id" <<'PYDEPS'
import json, sys
tasks = json.load(open("tasks/plan.json"))["tasks"]
children = {}
for t in tasks:
    for d in t.get("depends_on", []):
        children.setdefault(d, []).append(t["id"])
seen, stack = set(), [sys.argv[1]]
while stack:
    for c in children.get(stack.pop(), []):
        if c not in seen:
            seen.add(c)
            stack.append(c)
print(" ".join(sorted(seen)))
PYDEPS
); do
    [ "$(tstat "$dep")" = "done" ] && continue
    if [ -f "$TASK_STATE/$dep.lastfail" ]; then
      echo "  $dep: cleared a failure recorded before $id changed"
    fi
    rm -f "$TASK_STATE/$dep.lastfail" "$TASK_STATE/$dep.lastdiff" "$TASK_STATE/$dep.lastsig" "$TASK_STATE/$dep.lasthash"
  done
}
# END stale-dependent-failure clear

# BEGIN D-227 rejected-plan set-aside (selftest extracts this function)
# A plan-budget halt must leave the tree as the next pre-flight requires it:
# clean. The rejected plan (never valid, so never committed as a [plan]) is
# copied into the run's log dir as evidence, and tasks/plan.json goes back to
# its committed version — or away, when no plan was ever committed. Leaving it
# dirty made the next run refuse with "working tree not clean" (masterlist,
# 2026-12-05). The halt itself is unchanged. A subtree re-plan's
# tasks/plan-subtree.json is the EM's rejected subtree: it is never committed,
# so it is kept beside the plan and removed (a frontend run, 2026-12-06: the
# SPEC-DEFECT halt left it behind and broke the next pre-flight).
set_aside_rejected_plan() {
  local stamp
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  if [ -f tasks/plan-subtree.json ]; then
    mkdir -p "$LOG_DIR"
    cp tasks/plan-subtree.json "$LOG_DIR/plan-subtree-rejected-$stamp.json" \
      || die "could not keep the rejected subtree at $LOG_DIR/plan-subtree-rejected-$stamp.json"
    rm -f tasks/plan-subtree.json
    echo "rejected subtree kept at $LOG_DIR/plan-subtree-rejected-$stamp.json; tasks/plan-subtree.json removed"
  fi
  [ -n "$(git status --porcelain -- tasks/plan.json 2>/dev/null)" ] || return 0
  local kept="$LOG_DIR/plan-rejected-$stamp.json"
  mkdir -p "$LOG_DIR"
  if [ -f tasks/plan.json ]; then
    cp tasks/plan.json "$kept" || die "could not keep the rejected plan at $kept"
  else
    kept="(none — tasks/plan.json was deleted)"
  fi
  if git cat-file -e HEAD:tasks/plan.json 2>/dev/null; then
    git checkout -q HEAD -- tasks/plan.json
  else
    git rm -q --cached --ignore-unmatch -- tasks/plan.json >/dev/null 2>&1 || true
    rm -f tasks/plan.json
  fi
  echo "rejected plan kept at $kept; tasks/plan.json restored to its committed version (the next run needs a clean tree)"
}
# END D-227 rejected-plan set-aside

# BEGIN D-113 prior-spec resolution (selftest extracts this function)
resolve_last_spec_version() {
  local last_v
  # A runtime version without any task checkpoint can survive partial state
  # loss. It is not authoritative: fall back to the last complete success so
  # every intervening delta is replayed before completions are trusted. An
  # explicit full rebuild likewise ignores the runtime checkpoint: it bypasses
  # completion RESTORE, not the successful-spec baseline that defines the
  # milestone's acceptance range.
  if [ "${SWBP_REBUILD_FROM_SCRATCH:-0}" != "1" ] \
     && [ -n "$(ls -A "$TASK_STATE" 2>/dev/null || true)" ]; then
    last_v=$(read_state spec_version)
  else
    last_v=""
  fi
  if [ -z "$last_v" ] && [ -f "$COMPLETION_LEDGER" ]; then
    last_v=$(python3 "$COMPLETION_LEDGER_TOOL" latest \
      --ledger "$COMPLETION_LEDGER") \
      || die "durable completion ledger could not supply the prior spec version"
    [ "$last_v" != "0" ] || last_v=""
  fi
  last_v=${last_v:-$FROZEN_V}
  case "$last_v" in
    ''|*[!0-9]*|0) die "invalid prior spec version '$last_v'" ;;
  esac
  [ "$last_v" -le "$FROZEN_V" ] \
    || die "prior successful spec v$last_v is newer than frozen spec v$FROZEN_V"
  printf '%s\n' "$last_v"
}
# END D-113 prior-spec resolution

# BEGIN D-226 delta baseline resolution (selftest extracts this function)
# The active milestone range is (baseline, FROZEN_V]. After a success the
# baseline is the last successful spec (LAST_V). Before an app's FIRST success
# there is no successful spec: the baseline is v0, so the range starts at v1
# and a re-freeze mid-milestone (or several freezes before the first run)
# keeps v1's inventory, briefs and test scope. Falling back to LAST_V here
# made the first run record v1 as its own baseline and dropped v1 from
# planning after any re-freeze (masterlist, 2026-12-05). v0 is valid only
# while the completion ledger holds no success.
resolve_delta_baseline() {
  local baseline="" prior_success=0
  if [ -f "$COMPLETION_LEDGER" ]; then
    prior_success=$(python3 "$COMPLETION_LEDGER_TOOL" latest \
      --ledger "$COMPLETION_LEDGER") \
      || die "durable completion ledger could not supply the prior spec version"
  fi
  if [ "${SWBP_REBUILD_FROM_SCRATCH:-0}" != "1" ]; then
    baseline=$(read_state delta_baseline_spec)
  fi
  if [ -z "$baseline" ]; then
    if [ "$prior_success" = "0" ]; then baseline=0; else baseline=$LAST_V; fi
  fi
  case "$baseline" in
    ''|*[!0-9]*|0?*) die "invalid delta baseline spec version '$baseline'" ;;
  esac
  [ "$baseline" != "0" ] || [ "$prior_success" = "0" ] \
    || die "delta baseline v0 contradicts the recorded success at v$prior_success"
  [ "$baseline" -le "$FROZEN_V" ] \
    || die "delta baseline v$baseline is newer than frozen spec v$FROZEN_V"
  printf '%s\n' "$baseline"
}
# END D-226 delta baseline resolution

# guard_task_state — distinguish intentional post-success cleanup from loss
# during an unfinished milestone. Both present as an empty gitignored state
# directory, but their git histories differ: after a completed run, the newest
# task commit is an ancestor of the newest [success] commit. If a task landed
# after the last success, state disappeared while work was in flight and the
# fail-closed halt still applies.
guard_task_state() {
  [ -z "$(ls -A "$TASK_STATE" 2>/dev/null || true)" ] || return 0
  local latest_task latest_success
  latest_task=$(git log --grep='^\[task ' -1 --format=%H 2>/dev/null || true)
  [ -n "$latest_task" ] || return 0
  latest_success=$(git log --grep='^\[success\]' -1 --format=%H 2>/dev/null || true)
  if [ -n "$latest_success" ] \
     && git merge-base --is-ancestor "$latest_task" "$latest_success" 2>/dev/null; then
    echo "  pipeline task-state: clean post-success state — durable completion restore is allowed"
    return 0
  fi
  if [ "${SWBP_REBUILD_FROM_SCRATCH:-0}" = "1" ]; then
    echo "  WARNING: empty task-state accepted by explicit SWBP_REBUILD_FROM_SCRATCH=1"
    return 0
  fi
  die "pipeline task-state is empty, but the newest [task] commit is not covered by a later [success] — .pipeline-state/tasks/ was LOST mid-milestone.
  Every unfinished task would read 'pending' and the coder could be handed files no delta touches.
  Recover the task status/fingerprint files from the run record before retrying.
  After 'swbp cancel', or if a full rebuild is genuinely intended, make that scope explicit.
  Files with acceptance evidence (last success or a cancelled checkpoint) are rechecked before any rewrite:
    SWBP_REBUILD_FROM_SCRATCH=1 scripts/orchestrate.sh"
}

# --- run clock (D-69): phase-timing log + wall-clock budget ------------------
# timings.tsv gets one row per phase boundary; the budget halt prints it, and
# post-run tuning reads it — no historical run had per-phase numbers, so every
# "where did 45 minutes go" was guesswork.
case "$SWBP_RUN_BUDGET" in
  ''|*[!0-9]*) die "SWBP_RUN_BUDGET must be a non-negative integer (seconds), got '$SWBP_RUN_BUDGET'" ;;
esac
case "$SWBP_CODER_EDIT_MAX_OUTPUT" in
  ''|*[!0-9]*|0) die "SWBP_CODER_EDIT_MAX_OUTPUT must be a positive integer (tokens), got '$SWBP_CODER_EDIT_MAX_OUTPUT'" ;;
esac
case "$FLAKE_ESCALATION_THRESHOLD" in
  ''|*[!0-9]*|0) die "SWBP_FLAKE_ESCALATION_THRESHOLD must be a positive integer, got '$FLAKE_ESCALATION_THRESHOLD'" ;;
esac
run_elapsed() { echo $(( $(date +%s) - RUN_T0 )); }
mark() {
  printf '%s\t%ss\t%s\n' "$(date '+%H:%M:%S')" "$(run_elapsed)" "$1" >> "$LOG_DIR/timings.tsv"
  dashboard_refresh
}
# D-237: the CEO dashboard (.measurement/dashboard.html) is rebuilt at every
# mark and at exit. A view only: it can never fail or slow-stop the run.
dashboard_refresh() {
  [ "${SWBP_DASHBOARD:-1}" = "1" ] || return 0
  python3 "${PLANE_DIR:-.}/scripts/dashboard.py" . >/dev/null 2>&1 || true
}

# --- exit trap: record how the run ended, always ------------------------------
# M33 v76 (2026-08-02): the run died mid-T1 with no HALT, no escalation, no
# final timing mark — orchestrate crashed under `set -euo pipefail` and every
# subsequent measurement was blind because no artifact recorded the exit.
#
# Persist one run's terminal measurement while its timing source still exists.
# The success path calls this before teardown; record_exit covers every other
# termination path. Measurement remains report-only and can never fail a run.
record_measurement() {  # record_measurement <rc> <phase> <task>
  local rc="$1" phase="$2" task="$3"
  mkdir -p "$MEAS_DIR" 2>/dev/null || true
  if [ -d "$MEAS_DIR" ]; then
    [ -f "$LOG_DIR/timings.tsv" ] \
      && cp "$LOG_DIR/timings.tsv" "$MEAS_DIR/timings-$(date -u +%FT%TZ).tsv" 2>/dev/null || true
    local spec="${FROZEN_V:-$(cat "$APPROVED/VERSION" 2>/dev/null || echo unknown)}" stop=""
    [ "$rc" = 0 ] || stop=" class=${FAILURE_CLASS:-unknown} reason=${STOP_REASON:-}"
    meas "exit rc=$rc phase=${phase:-<none>} task=${task:-<none>} spec=$spec plane=${SWBP_PLANE_SHA:-unpinned} revisions=$(plan_revisions_used) fault_role=${FAULT_ROLE:-pipeline} elapsed=$(run_elapsed)s run=${RUN_STAMP:-none}$stop"
    if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
      local _lh_run="${SWBP_RUN_ID:-${RUN_STAMP:-none}}"
      python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
        --event-type run_finished \
        --dedupe-key "v${spec}:${_lh_run}:run:finished" \
        --parent-event-id "${LOOP_RUN_EVENT_ID:-}" \
        --context-json "$(python3 -c 'import json,sys; s=sys.argv[1]; print(json.dumps({"spec_version":int(s) if s.isdigit() else 0,"run_id":sys.argv[2],"bp_rev":sys.argv[3],"task_id":sys.argv[4]}))' "$spec" "$_lh_run" "${SWBP_PLANE_SHA:-}" "$task" 2>/dev/null || echo '{}')" \
        --actor-json '{"role":"pipeline","stage":"exit"}' \
        --metrics-json "$(python3 -c 'import json,sys; print(json.dumps({"elapsed_s":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"plan_revisions":int(sys.argv[2]) if sys.argv[2].isdigit() else 0}))' "$(run_elapsed)" "$(plan_revisions_used)" 2>/dev/null || echo '{}')" \
        --observed-json "$(python3 -c 'import json,sys; rc=int(sys.argv[1]) if sys.argv[1].lstrip("-").isdigit() else 1; st="succeeded" if rc==0 else ("interrupted" if rc==130 else "failed"); print(json.dumps({"execution_status":st,"exit_code":rc,"phase":sys.argv[2],"fault_role":sys.argv[3],"failure_class":sys.argv[4],"stop_reason":sys.argv[5]}))' "$rc" "$phase" "${FAULT_ROLE:-pipeline}" "${FAILURE_CLASS:-}" "${STOP_REASON:-}" 2>/dev/null || echo '{}')" \
        >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record run_finished" >&2
    fi
  fi
}

# trap runs on EVERY exit path (success, die, uncaught error) and appends one
# row to run-exit.log: iso-timestamp, exit code, last recorded phase, current
# task target, last timings row. It does NOT invent an escalation for an
# unexpected crash — that would blur real defects with harness bugs. Its
# invariant is only: after this trap runs, the next feature-summary can
# distinguish "died silently" from "halted cleanly", and can bound the
# unaccounted wall-clock window.
record_exit() {  # record_exit [the command running when the shell left]
  local rc=$? last_command="${1:-}"
  prefetch_reap 2>/dev/null || true  # no parallel coder call outlives the run
  local phase task last_ts
  phase=$( [ -f "$STATE_DIR/phase" ] && cat "$STATE_DIR/phase" 2>/dev/null || echo "" )
  task=$( [ -f "$STATE_DIR/task_target" ] && cat "$STATE_DIR/task_target" 2>/dev/null || echo "" )
  last_ts=$( [ -f "$LOG_DIR/timings.tsv" ] && tail -1 "$LOG_DIR/timings.tsv" 2>/dev/null | tr '\t' ' ' || echo "" )
  # The success teardown removes .pipeline-state/ (LOG_DIR included) BEFORE this
  # EXIT trap fires, so an unguarded append failed and — under set -e — flipped
  # a green run's exit code to 1 (misleading any exit-code-keyed automation).
  # Recreate the dir so every exit (success included) is still recorded, and
  # guard the write so it can never itself fail the run.
  mkdir -p "$LOG_DIR" 2>/dev/null || true
  # D-288: why it stopped, in one line. An exit nothing announced is a crash
  # (the ERR trap saw it) or a signal. A signal leaves here the status of some
  # older command, often 0, and was recorded as a success.
  STOP_REASON=""
  local code="$rc"
  if [ "${SUCCESS_RECORDED:-0}" != 1 ] && [ -z "${DIE_MESSAGE:-}${CRASHED:-}" ]; then
    rc=130 DIE_MESSAGE="interrupted while running: $last_command" STOP_CLASS=infrastructure
  fi
  if [ "$rc" -ne 0 ]; then
    STOP_REASON="${DIE_MESSAGE:-crashed (exit $rc) while running: ${CRASHED:-}}"
    STOP_REASON=$(printf '%s' "$STOP_REASON" | LC_ALL=C tr -cs '[:print:]' ' ' | cut -c1-400)
  fi
  local failure_class="${STOP_CLASS:-}"
  if [ "$rc" -ne 0 ] && [ -z "$failure_class" ] && [ -f "${PLANE_DIR:-.}/scripts/failure_class.py" ]; then
    # The reason this run stopped, never an older run's: die's own message, and
    # the call's log when a model call was in progress.
    local last_err="${DIE_MESSAGE:-}" stop_kind="$phase"
    [ "$phase" != em ] || last_err="$last_err
$(tail -c 2000 "$LOG_DIR/em-last.err" 2>/dev/null || true)"
    [ "${FAULT_ROLE:-}" != environment ] || stop_kind=transient_or_environmental
    failure_class=$(python3 "${PLANE_DIR:-.}/scripts/failure_class.py" \
      --stop --category-only --kind "$stop_kind" --evidence "$last_err" 2>/dev/null || echo "unknown")
  fi
  if [ -d "$LOG_DIR" ]; then
    printf '%s\trc=%s\tphase=%s\ttask=%s\telapsed=%ss\tfailure_class=%s\tlast_mark=%s\treason=%s\n' \
      "$(date -u +%FT%TZ)" "$rc" "${phase:-<none>}" "${task:-<none>}" \
      "$(run_elapsed)" "${failure_class:-none}" "${last_ts:-<none>}" "$STOP_REASON" \
      >> "$LOG_DIR/run-exit.log"
  fi
  FAILURE_CLASS="$failure_class"
  # Success has already persisted the same terminal event before deleting its
  # timing source. Do not append a duplicate rc=0 row from this EXIT trap.
  if [ "${SUCCESS_RECORDED:-0}" != "1" ]; then
    record_measurement "$rc" "$phase" "$task"
  fi
  dashboard_refresh 2>/dev/null || true   # the exit trap must never change rc
  return $code
}
trap 'record_exit "$BASH_COMMAND"' EXIT
set -E
trap 'CRASHED="$BASH_COMMAND"' ERR
# D-288: a run killed outright writes no exit row. Its start row stays open, so
# the report still counts it.
RUN_STAMP="$(date -u +%Y%m%dT%H%M%SZ)-$$"
meas "start run=$RUN_STAMP spec=$(cat "$APPROVED/VERSION" 2>/dev/null || echo unknown) plane=${SWBP_PLANE_SHA:-unpinned}"

# D-268: this green verdict stands on its own, but an earlier run at this spec
# had tests that failed only under load. Count them toward the D-111 threshold.
record_load_only_history() {
  LOAD_ONLY_NOTE=""
  local log="$STATE_DIR/load-only.tsv" version node passes names=""
  [ -f "$log" ] || return 0
  while IFS=$'\t' read -r version node passes; do
    [ "$version" = "$FROZEN_V" ] || continue
    python3 "$FLAKE_LEDGER_TOOL" record --ledger "$FLAKE_LEDGER" --spec-version "$version" \
      --nodeid "$node" --isolation-passes "$passes" || return 1
    names="${names}${names:+, }$node"
  done < "$log"
  [ -z "$names" ] || LOAD_ONLY_NOTE="
NOTE (D-268): an earlier verdict at this spec failed only under full-run load ($names). This run passed in full; the occurrence is in the flake ledger."
}

# M2b criterion 4: finalize a validated milestone in a RECOVERABLE order —
# persist durable results, THEN commit the [success] evidence, THEN remove the
# runtime checkpoint. The prior code deleted $STATE_DIR and set SUCCESS_RECORDED
# before a `... || true`-swallowed commit, so a commit failure (signing under
# active provenance, git identity, a hook) still exited 0 with the checkpoint
# gone. Now a commit failure is surfaced (exit 3, checkpoint kept) while the
# already-persisted results stand. Validation truth is unchanged: the
# measurement row records fault_role=none — finalization is a separate axis and
# is never attributed as a feature fault. Reads globals COMPLETION_LEDGER,
# FLAKE_LEDGER, STATE_DIR, FROZEN_V, SWBP_PLANE_SHA, METRICS_REPORT_TOOL; calls
# exit (extracted verbatim by selftest_provenance_m2's finalize_success cases).
finalize_success() {
  FAULT_ROLE="none"
  record_measurement 0 "" ""
  git add tasks/CURRENT.md "$COMPLETION_LEDGER"
  [ ! -f "$FLAKE_LEDGER" ] || git add "$FLAKE_LEDGER"
  [ ! -f "${ADHERENCE_RECORD:-}" ] || git add "$ADHERENCE_RECORD"
  # bare (not local): the P3-5 span below is extracted and run at top level by
  # selftest_gates' metrics-guard test, where `local` outside a function errs.
  # P3-5: the metrics row must bind to THIS milestone's [success] commit —
  # a subject-only `git log -1` check would pass when the PREVIOUS milestone
  # already carries a `[success] spec vN` subject and today's commit did not
  # land. Capture the pre-commit SHA and require: HEAD advanced AND the new
  # subject is EXACTLY `[success] spec v$FROZEN_V`. Under M2b criterion 4 a
  # failed commit exits 3 below (never `|| true`-swallowed), so this guard runs
  # only on the success path; it stays report-only (D-126) — a metrics failure
  # must never fail a validated run.
  pre_success_sha=""
  pre_success_sha=$(git rev-parse HEAD 2>/dev/null || true)
  # D-168: the success evidence names the exact plane that produced it.
  success_subject="[success] spec v$FROZEN_V"
  if [ -n "${SWBP_PLANE_SHA:-}" ]; then
    success_subject="$success_subject (plane ${SWBP_PLANE_SHA:0:12})"
  fi
  # D-220: a run that passed only because a flake was accepted is not a clean
  # success, and its subject says so. The `[success] spec vN` prefix stays the
  # machine marker every reader keys on (metrics, completion, provenance).
  if [ -n "${FLAKE_RECORDS:-}" ]; then
    _flake_n=$(printf '%s\n' "$FLAKE_RECORDS" | grep -c .)
    _flake_s="s"; [ "$_flake_n" != 1 ] || _flake_s=""
    success_subject="$success_subject — WITH ACCEPTED FLAKE ($_flake_n test$_flake_s)"
  fi
  # M2b criterion 4: persist -> commit (checked, never swallowed) -> teardown.
  # A failed [success] commit surfaces (exit 3, checkpoint kept) instead of
  # exiting 0 with the runtime state already deleted.
  if ! git diff --cached --quiet; then
    # D-333: the closing report goes into the same commit, bound to the candidate that was
    # tested. Without it the build still counts, but nothing can be released.
    report_rc=0
    python3 "$(dirname "$METRICS_REPORT_TOOL")/adherence_audit.py" --propose-report "$success_subject" || report_rc=$?
    if [ "$report_rc" -le 1 ] && [ -f .pipeline-reports.json ]; then
      git add .pipeline-reports.json
    else
      echo "WARNING: the closing report was not recorded, so this milestone cannot be released yet. Run: scripts/swbp report --app <app>" >&2
    fi
    if ! swbp_commit pipeline "$success_subject"; then
      echo "orchestrate: validation PASSED for v$FROZEN_V but FINALIZATION FAILED — the [success] commit did not land (signing/identity/hook). Durable results were persisted (completion ledger, measurement, evidence); runtime state kept at $STATE_DIR for recovery. Re-run finalization or commit the staged changes manually." >&2
      SUCCESS_RECORDED=1
      exit 3
    fi
  fi
  SUCCESS_RECORDED=1
  if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
    python3 "${PLANE_DIR:-.}/scripts/loop_history.py" snapshot-hierarchy \
      --spec "${FROZEN_V:-0}" --run-id "${SWBP_RUN_ID:-}" >/dev/null 2>&1 \
      || echo "loop-history: WARNING [evidence-gap]: hierarchy recovery snapshot failed before teardown" >&2
  fi
  rm -rf "$STATE_DIR"
  post_success_sha=""
  post_success_sha=$(git rev-parse HEAD 2>/dev/null || true)
  recorded_subject=""
  recorded_subject=$(git log -1 --format=%s 2>/dev/null || true)
  if [ -n "$pre_success_sha" ] && [ -n "$post_success_sha" ] \
     && [ "$post_success_sha" != "$pre_success_sha" ] \
     && [ "$recorded_subject" = "$success_subject" ]; then
    if [ -n "${READINESS_KEY:-}" ]; then
      local accepted=0
      [ -z "${FLAKE_RECORDS:-}" ] || accepted=1
      python3 "$PLANE_DIR/scripts/readiness.py" finish "$READINESS_KEY" "$READINESS_TRIES" "$accepted" "${LEGACY_RECORD:--}" \
        || echo "WARNING: readiness could not be finalized" >&2
    fi
    if ! python3 "$METRICS_REPORT_TOOL" --milestone HEAD --feature "v$FROZEN_V"; then
      echo "orchestrate: metrics row NOT recorded for v$FROZEN_V (non-fatal report; see error above)" >&2
    fi
    # D-328: reads the history, and now the report above too. adherence_gate has
    # already judged the work; what is new here is whether the report is true.
    echo; python3 "$(dirname "$METRICS_REPORT_TOOL")/adherence_audit.py" --milestone HEAD \
      || echo "READ THIS: the audit above found a breach or did not finish. It is not a clean result (D-329)." >&2
  else
    echo "orchestrate: [success] commit produced no new HEAD for v$FROZEN_V (nothing staged) — metrics row SKIPPED (report-only, never fails a run)" >&2
  fi
  exit 0
}

# BEGIN role gate (selftest extracts this function)
# role_gate — D-319: in a milestone the coder writes the code. A commit that
# changed the app's code since the first freeze, and that the coder did not
# make, needs the CEO's recorded yes. Without it a hand-written file passed its
# tests and was reported as the pipeline's own work.
role_gate() {
  local found rc=0
  found=$(python3 "$PLANE_DIR/scripts/role_exceptions.py" direct --lanes "${BUILD_DIRS[*]}") || rc=$?
  [ "$rc" != 0 ] || return 0
  [ "$rc" = 1 ] || die "cannot read who changed the app's code in this milestone"
  FAULT_ROLE="tpm"
  STOP_CLASS="role"
  echo "Code of this milestone was not written by the coder:"
  printf '%s\n' "$found" | sed 's/^/  /'
  echo "Say this to the CEO, with why and the other choices. Only on their yes, record their words:"
  echo "  scripts/swbp exception --app <app> -- --kind direct-change --files <file>... --why <text> --by <role and model> --approved <their words>"
  die "code written outside the coder needs the CEO's approval (D-319): $(printf '%s' "$found" | cut -d' ' -f1 | tr '\n' ' ')"
}

# adherence_gate — D-329: green tests say what the code does, not how it came
# about. The two verdicts are recorded apart, before anything counts as
# accepted. A confirmed breach without the CEO's yes, or an audit that did not
# finish, ends here: no [success], no completion row, and a committed record.
adherence_gate() {  # adherence_gate <the tests' verdict>
  local rc=0 said proposed="$STATE_DIR/completions-proposed.json"
  rm -f "$proposed" "$ADHERENCE_RECORD.tmp"
  [ ! -f "$COMPLETION_LEDGER" ] || cp "$COMPLETION_LEDGER" "$proposed"
  python3 "$PLANE_DIR/scripts/validate-plan.py" --validated > "$STATE_DIR/plan-validated.json" \
    && python3 "$COMPLETION_LEDGER_TOOL" record --spec-version "$FROZEN_V" --ledger "$proposed" \
      --plan "$STATE_DIR/plan-validated.json" --task-state "$TASK_STATE" \
    || die "full suite passed, but durable completion history could not be recorded"
  echo ""
  python3 "$PLANE_DIR/scripts/adherence_audit.py" --gate --tests "$1" --ledger "$proposed" || rc=$?
  [ "$rc" != 0 ] || return 0
  if [ "$rc" = 1 ]; then said="Blueprint rules broken"; else said="Blueprint rules not audited"; fi
  if [ -f "$ADHERENCE_RECORD" ]; then
    git add "$ADHERENCE_RECORD"
    git diff --cached --quiet \
      || swbp_commit pipeline "[compliance] spec v$FROZEN_V — tests passed, $said" \
      || echo "WARNING: the verdict could not be committed; it stays in $ADHERENCE_RECORD" >&2
  fi
  STOP_CLASS="role"
  if [ "$rc" = 1 ]; then
    FAULT_ROLE="tpm"
    echo "The tests passed. The milestone is NOT accepted. Tell the CEO what is listed above, why, and the choices."
    echo "Either the coder does that work itself, or, only on the CEO's yes, record their words and run again:"
    echo "  scripts/swbp exception --app <app> -- --kind <supplied-code|direct-change|method> --files <file>... --why <text> --by <role and model> --approved <their words>"
    die "a confirmed role breach needs the CEO's approval (D-319, D-329); passing tests do not settle it"
  fi
  FAULT_ROLE="environment"
  STOP_CLASS="infrastructure"
  die "the adherence audit did not finish (exit $rc): not judged is not compliant (D-329)"
}
# END role gate

check_budget() {  # check_budget <checkpoint> — between-phase gate, fail-closed
  [ "$SWBP_RUN_BUDGET" -gt 0 ] || return 0
  local e; e=$(run_elapsed)
  [ "$e" -gt "$SWBP_RUN_BUDGET" ] || return 0
  mark "BUDGET-HALT at $1"
  echo ""
  echo "=========================================="
  echo "  HALT: run budget exceeded — ${e}s elapsed > SWBP_RUN_BUDGET=${SWBP_RUN_BUDGET}s"
  echo "  checkpoint: $1"
  echo "=========================================="
  echo "  Phase timings ($LOG_DIR/timings.tsv):"
  sed 's/^/    /' "$LOG_DIR/timings.tsv"
  die "run over budget at '$1' — state persists; a re-run resumes from completed tasks. Healthy-but-slow (cold model load, big suite): raise SWBP_RUN_BUDGET or set 0. Otherwise the timing table names the phase that ate the clock — fix that, don't raise the budget."
}

# check_ci_health — D-85: a red CI stops the line. The rules, and why, are in
# ci_health.py, which vm-sync also asks on the Mac: a run's copy in the VM has
# no remote, so this one cannot answer there (D-298).
check_ci_health() {
  local said rc=0
  said=$(python3 "$PLANE_DIR/scripts/ci_health.py") || rc=$?
  case "$rc" in
    0) printf '%s\n' "$said" ;;
    3) die "CI is RED ${said#CI is RED }" ;;
    *) echo "  WARNING: CI health INCONCLUSIVE — the check itself failed (exit $rc). Proceeding." ;;
  esac
}

# archive_em <out-file> [<outcome>] — persist prompt + reply for offline
# replay (em-bench.sh). Called after every em_call attempt, success AND
# failure — the failed attempts (outcome=invalid_json, or a later
# validation=schema_invalid append) are the corpus the diagnosis-brief work
# (backlog item 6) needs most. consult_em / ensure_plan append verdict and
# gate metadata afterwards.
# Guarded: no-ops when ARCHIVE_DIR is unset (selftest extracts em_call without this).
archive_em() {
  [ -n "${ARCHIVE_DIR:-}" ] || return 0
  local out="$1" outcome="${2:-ok}"
  local ts; ts=$(date '+%Y-%m-%d_%H%M%S')
  local tag; tag=$(basename "$out" .json)
  # Same-second entries must not share a directory (a collision overwrites
  # the earlier record silently) — suffix until unique.
  local entry="$ARCHIVE_DIR/${ts}_${tag}" n=2
  while [ -e "$entry" ]; do entry="$ARCHIVE_DIR/${ts}_${tag}_$n"; n=$((n + 1)); done
  mkdir -p "$entry" || return 0
  cp "$LOG_DIR/em-last.prompt" "$entry/prompt.txt" 2>/dev/null || true
  cp "$LOG_DIR/em-last.raw" "$entry/reply.json" 2>/dev/null || true
  cp "$LOG_DIR/em-last.err" "$entry/stderr.log" 2>/dev/null || true
  cp tasks/plan.json "$entry/plan.json" 2>/dev/null || true
  cp "$APPROVED/contracts.json" "$entry/contracts.json" 2>/dev/null || true
  printf 'spec_version=%s\nout=%s\ntimestamp=%s\noutcome=%s\nem_model=%s\n' \
    "${FROZEN_V:-unknown}" "$out" "$ts" "$outcome" "${SWBP_EM_MODEL:-unset}" > "$entry/meta.txt"
  LAST_ARCHIVE_ENTRY="$entry"
}

# --- Pre-flight ---
echo "=== Pre-flight ==="
mark "run start (budget ${SWBP_RUN_BUDGET}s)"

# Constraint 3: conductors live inside the VM; running on macOS is a structural error.
[ "$(uname -s)" != "Darwin" ] \
  || die "orchestrate.sh must run inside the Linux dev VM, not on the macOS host — see docs/DEV-VM-SETUP.md constraint 3"

python3 --version >/dev/null 2>&1 || die "python3 required"
git --version >/dev/null 2>&1    || die "git required"
[ -x "$PLANE_DIR/scripts/llm-call.sh" ]       || die "$PLANE_DIR/scripts/llm-call.sh missing or not executable"
[ -f "$CONTEXT_BUDGET_TOOL" ]     || die "$CONTEXT_BUDGET_TOOL missing"
[ -f "$COMPLETION_LEDGER_TOOL" ]    || die "$COMPLETION_LEDGER_TOOL missing"
[ -f "$FLAKE_LEDGER_TOOL" ]       || die "$FLAKE_LEDGER_TOOL missing"
[ -f .gate-paths ]               || die ".gate-paths not found"
# The build lane (D-213): the app's source directories from `.gate-paths`
# build= (space-separated), default src/. An adopted app keeps its own
# layout (rich-adoption: rich/), so nothing below may assume src/.
BUILD_DIRS=()
read -r -a BUILD_DIRS <<< "$(sed -n 's/^build=//p' .gate-paths | head -1)"
[ "${#BUILD_DIRS[@]}" -gt 0 ] || BUILD_DIRS=("src/")
for _bd in "${BUILD_DIRS[@]}"; do
  case "$_bd" in /*|*..*|"") die ".gate-paths build= entry '$_bd' must be a relative directory" ;; esac
done
python3 -c "import json, hashlib" 2>/dev/null || die "python3 json/hashlib required"
if [ "${SANDBOX:-1}" != "1" ]; then
  die "SANDBOX must be 1 (test/smoke execution runs untrusted generated code — containerization is mandatory, AC9)"
fi
# The run's commits are only gated if core.hooksPath points at the plane's
# hooks (swbp sets it for the run and for the app). The testchat M4 run proved this can be silently absent for an entire project
# lifetime — a conductor hand-committed src/ changes with no gate firing.
# Fail closed here, same as the manifest check below.
# Under a D-168 plane snapshot the re-exec points core.hooksPath at the
# snapshot's own .githooks (an ABSOLUTE path); accept that as well as the bare
# relative name. D-168 live-fire (2026-08-23): the re-exec failed its OWN next
# check because this only accepted ".githooks", and the whole-entrypoint test
# never caught it (DRYRUN exits before the re-exec).
_hp="$(git config core.hooksPath || true)"
{ [ "$_hp" = ".githooks" ] || [ "$_hp" = "${SWBP_PLANE_SNAPSHOT:-}/.githooks" ]; } \
  || die "core.hooksPath does not point at the plane's hooks — launch through scripts/swbp, which sets it (the pre-commit lane gate is mandatory, not optional)"
# The orchestrator's own [plan]/[task] commits guard on
# `git status --porcelain` — "nothing to commit" is skipped as a normal
# no-change case, but a real commit failure (missing git identity, a hook
# rejection) now fails the run instead of being swallowed (scratch-rung
# drill 2026-07-16: missing git identity silently no-op'd every pipeline
# commit in the dev VM; D-151 fixed the same class in refreeze.sh).
{ [ -n "$(git config user.email || true)" ] && [ -n "$(git config user.name || true)" ]; } \
  || die "git identity missing — [plan]/[task] commits would fail: git config --global user.email <addr> && git config --global user.name <name>"
# A dirty tree poisons the lane gate: phase-gate diffs the working tree
# against a phase-start ref, so pre-existing uncommitted changes get blamed
# on whichever tier runs first (testchat M2: the EM was accused of touching
# requirements.txt and src/ it never saw).
[ -z "$(git status --porcelain)" ] \
  || die "working tree not clean — commit or stash first (uncommitted changes would be misattributed to the first tier the lane gate checks): $(git status --porcelain | head -5 | tr '\n' ' ')"
# S6 (2026-08-06): fail closed on a staged-but-uninstalled spec delta.
# M34's EM plan calls ran against the STAGED spec — the [refreeze vN] commit
# landed after the calls, so plan and spec disagreed by one freeze (~5 h 42 m
# measured from the wrong basis). incoming/ is gitignored, so the clean-tree
# check above cannot see it; this check must be explicit. Install the staging
# dir (refreeze.sh) or clear it before running.
if [ -d scripts/.approved/incoming ] && [ -n "$(ls -A scripts/.approved/incoming 2>/dev/null || true)" ]; then
  die "scripts/.approved/incoming is populated — a staged-but-uninstalled delta would misalign this run against the frozen spec (S6, M34 class). Run scripts/refreeze.sh scripts/.approved/incoming to install it, or clear the staging dir, then retry."
fi
# Lost task-state reads identically to intentional success cleanup unless the
# git history is consulted. Fail closed only when the latest task is not
# covered by a later success; guard_task_state also provides an explicit,
# named full-rebuild override instead of the old ineffective "delete the
# already-empty directory" instruction.
guard_task_state
# Control-plane + frozen-artifact integrity (phase-gate verifies both, fail-closed)
bash "$PLANE_DIR/scripts/phase-gate.sh" manifest HEAD
# The frozen spec is admitted only through scripts/refreeze.sh, which
# auto-installs after every mechanical preflight passes (D-121). No
# honor-string or separate human approval step exists in this lane.
[ -f "$APPROVED/frozen-manifest" ] || die "no frozen TPM spec — install PRD/ERD/contracts/tests via scripts/refreeze.sh"
[ -f "$APPROVED/VERSION" ]         || die "$APPROVED/VERSION missing — run scripts/refreeze.sh"
FROZEN_V=$(cat "$APPROVED/VERSION")
# D-85: the external verdict. Placed after every free local check; a red CI
# costs one bounded API call instead of anything heavier. The LLM reachability
# probe sits here for the same reason (fail-faster reorder, vortex review
# 2026-08-22): a dirty tree or populated staging dir should die without
# waiting on a 5s network timeout first. The D-55 EM round-trip smoke is NOT
# here — it is lazy: it fires only inside em_call, just before the first real
# EM call of a run that actually needs the EM (P1e / board finding 6). A run
# whose plan is mechanically synthesized (B3) never calls the EM at all and
# therefore spends zero model calls on probing.
# Fail fast on an unreachable local LLM (Hard Rule 4) rather than deep inside
# the first EM call. Model calls happen directly against this endpoint now —
# no attach protocol, no harness in between (D-53).
resolve_llm_endpoint
curl -sf --max-time 5 -o /dev/null "http://$SANDBOX_LLM_HOST:$SANDBOX_LLM_PORT/v1/models" \
  || die "no LLM reachable at http://$SANDBOX_LLM_HOST:$SANDBOX_LLM_PORT/v1/models — start it and retry (in the VM, set SANDBOX_LLM_HOST=host.lima.internal)"
check_ci_health
echo "OK (frozen spec v$FROZEN_V)"
mark "pre-flight done (spec v$FROZEN_V)"

# T7 M1 (D-174): provenance broker — the pipeline's single commit path (the
# model never runs git, D-127). The run id is generated once per spec version
# and is stable across resumes; .pipeline-state/run-id dies with the success
# teardown, so its lifecycle is exactly one milestone attempt sequence.
# A plane without the broker is a broken plane: source fails closed.
source "$PLANE_DIR/scripts/git-provenance.sh"
SWBP_RUN_ID="$(swbp_run_id "$FROZEN_V")"
export SWBP_RUN_ID
LOOP_RUN_EVENT_ID=""
if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
  LOOP_RUN_EVENT_ID=$(python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
    --event-type run_started \
    --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID}:run:started" \
    --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"bp_rev":sys.argv[3],"run_stamp":sys.argv[4]}))' "${FROZEN_V:-0}" "$SWBP_RUN_ID" "${SWBP_PLANE_SHA:-}" "${RUN_STAMP:-}" 2>/dev/null || echo '{}')" \
    --actor-json '{"role":"pipeline","stage":"start"}' \
    --observed-json '{"execution_status":"started"}' 2>/dev/null) \
    || echo "loop-history: WARNING [evidence-gap]: could not record run_started" >&2
fi

# D-116: the EM's standing context is a generated minimal summary (standing
# rules + per-file map), never the accumulated standing ERD — the milestone
# slice is ERD-DELTA.md (D-107). A generation failure falls back to the full
# standing ERD; it never silently shrinks the EM's context.
STANDING_SUMMARY="$STATE_DIR/standing-summary.md"
if [ -f "$APPROVED/ERD.md" ] \
  && python3 "$PLANE_DIR/scripts/standing-summary.py" "$APPROVED/ERD.md" > "$STANDING_SUMMARY" 2>/dev/null; then
  python3 "$CONTEXT_BUDGET_TOOL" warn standing-summary "$STANDING_SUMMARY"
  echo "  standing context: generated summary ($(wc -l < "$STANDING_SUMMARY" | tr -d ' ') lines, vs $(wc -l < "$APPROVED/ERD.md" | tr -d ' ') in ERD.md)"
else
  STANDING_SUMMARY="$APPROVED/ERD.md"
  echo "  WARNING: standing summary generation failed — EM context falls back to the full standing ERD"
fi

# --- Re-freeze detection (the reset itself runs after the plan is fresh) ---
# Success intentionally deletes the runtime state, including spec_version.
# Recover that version from the validated durable ledger so a new freeze still
# arms its affected-task reset before any exact-match completion is trusted.
# An explicit from-scratch run still needs the last successful version to
# define the complete milestone acceptance range. It bypasses completion
# restore below; it must not collapse planning to the newest (possibly
# doc-only) freeze.
LAST_V=$(resolve_last_spec_version)
SPEC_ADVANCED=0
if [ "$FROZEN_V" != "$LAST_V" ]; then
  SPEC_ADVANCED=1
  echo "frozen spec advanced v$LAST_V -> v$FROZEN_V"
  rm -f "$STATE_DIR"/diagnosis-*.json
  rm -rf "$ESC_DIR"; mkdir -p "$ESC_DIR"   # bundles answered by this delta are consumed
  rm -rf "$STATE_DIR/tpm-responses"        # prior-spec TPM handoffs must be rebound for the new spec
fi

# Keep the last successful baseline for the whole in-progress milestone. After
# the first reset, spec_version advances to the current freeze; without this
# separate checkpoint a retry would narrow D-65 back to the newest delta and
# strand tasks hit only by an earlier skipped freeze (D-113).
DELTA_BASELINE_V=$(resolve_delta_baseline)
write_state delta_baseline_spec "$DELTA_BASELINE_V"

# The last successful run can be more than one freeze behind. Every retained
# delta in that range participates in task reset and D-65 edit scope; looking
# only at the newest delta can restore a task affected by an earlier skipped
# milestone. Missing history is not safe to guess through (D-113).
# BEGIN D-113 active-delta range (selftest extracts this block)
ACTIVE_DELTA_FILES=()
if [ "$DELTA_BASELINE_V" -lt "$FROZEN_V" ]; then
  for delta_v in $(seq $((DELTA_BASELINE_V + 1)) "$FROZEN_V"); do
    delta_file="$APPROVED/DELTA-v$delta_v.json"
    [ -f "$delta_file" ] \
      || die "cannot preserve delta scope across v$DELTA_BASELINE_V -> v$FROZEN_V: missing $delta_file"
    ACTIVE_DELTA_FILES+=("$delta_file")
  done
elif [ -f "$APPROVED/DELTA-v$FROZEN_V.json" ]; then
  ACTIVE_DELTA_FILES+=("$APPROVED/DELTA-v$FROZEN_V.json")
fi
# D-138: every validator invocation consumes this same exact D-113 range.
SWBP_ACTIVE_DELTA_FILES=""
if [ "${#ACTIVE_DELTA_FILES[@]}" -gt 0 ]; then
  printf -v SWBP_ACTIVE_DELTA_FILES '%s\n' "${ACTIVE_DELTA_FILES[@]}"
fi
export SWBP_ACTIVE_DELTA_FILES
# END D-113 active-delta range
# D-288: contracts.json keeps per-file rules only for the newest freeze's files.
# Everything that judges or protects a file reads this view, which also holds the
# rules of files an earlier freeze of this milestone left unfinished.
if [ -f "$APPROVED/contracts.json" ]; then
  python3 "$PLANE_DIR/scripts/validate-plan.py" --active-contracts > "$STATE_DIR/active-contracts.json" \
    || die "could not assemble the active milestone's contracts"
  export SWBP_ACTIVE_CONTRACTS="$STATE_DIR/active-contracts.json"
fi

# D-140/D-166: planning preserves every freeze's immutable instruction slice
# in the active D-113 range, never only the newest ERD-DELTA.md. The validator
# owns legacy Git recovery, semantic deduplication for the model-facing view,
# and the exact zero-work packet, so every EM surface receives one shared file.
ACTIVE_ERD_CONTEXT="$APPROVED/ERD-DELTA.md"
if [ "${#ACTIVE_DELTA_FILES[@]}" -gt 0 ]; then
  ACTIVE_ERD_CONTEXT="$STATE_DIR/active-erd-delta.md"
  python3 "$PLANE_DIR/scripts/validate-plan.py" --active-erd-context \
    "${ACTIVE_DELTA_FILES[@]}" > "$ACTIVE_ERD_CONTEXT" \
    || die "could not assemble complete active milestone instructions"
fi
python3 "$CONTEXT_BUDGET_TOOL" warn active-erd-context "$ACTIVE_ERD_CONTEXT"

ACTIVE_INVENTORY_LIST=""
if [ "${#ACTIVE_DELTA_FILES[@]}" -gt 0 ]; then
  ACTIVE_INVENTORY_LIST=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --active-inventory \
    "${ACTIVE_DELTA_FILES[@]}") \
    || die "could not assemble exact active milestone inventory"
else
  ACTIVE_INVENTORY_LIST=$(python3 -c \
    'import json; print("\n".join(json.load(open("scripts/.approved/contracts.json")).get("files", [])))')
fi
ACTIVE_INVENTORY_DISPLAY=$(printf '%s' "$ACTIVE_INVENTORY_LIST" \
  | paste -sd ',' - | sed 's/,/, /g')
ACTIVE_INVENTORY_DISPLAY=${ACTIVE_INVENTORY_DISPLAY:-"(none — zero build tasks)"}
SWBP_CONTRACT_FILES="$ACTIVE_INVENTORY_LIST"
export SWBP_CONTRACT_FILES

# D-120/D-140: slice contract bodies against the same exact active inventory
# the plan gate uses, including every skipped freeze and a legitimate empty
# inventory. DRIFT/SPEC-DEFECT consults still keep the full standing file.
CONTRACTS_DELTA="$STATE_DIR/contracts-delta.json"
if [ -f "$APPROVED/contracts.json" ] \
  && python3 "$PLANE_DIR/scripts/contracts-delta.py" "${SWBP_ACTIVE_CONTRACTS:-$APPROVED/contracts.json}" \
       > "$CONTRACTS_DELTA" 2>/dev/null; then
  echo "  contracts context: generated active-milestone slice ($(wc -c < "$CONTRACTS_DELTA" | tr -d ' ') bytes, vs $(wc -c < "$APPROVED/contracts.json" | tr -d ' ') in contracts.json)"
else
  CONTRACTS_DELTA="$APPROVED/contracts.json"
  echo "  WARNING: contracts slice generation failed — EM context falls back to the full contracts.json"
fi

# --- Plan-revision budget is per freeze: keyed to the spec version itself.
# NOT keyed to the spec-advance event above — spec_version is only written
# after a plan validates, so a pre-plan halt leaves it missing and the
# ${LAST_V:-$FROZEN_V} default masks the advance forever (testchat M7: two
# revisions burned against a validator bug blocked every later run, twice —
# the first fix keyed to the advance event and never fired). Same-spec
# re-runs keep their spent budget: refreshing it needs either a re-freeze
# or the CEO clearing .pipeline-state/plan_revisions* by hand.
if [ "$(read_state plan_revisions_spec)" != "$FROZEN_V" ]; then
  write_state plan_revisions 0
  write_state plan_revisions_spec "$FROZEN_V"
fi

# --- Agent runners (D-53) ----------------------------------------------------
# No harness, no filesystem tools for either tier: the shell reads whatever
# context a call needs, sends ONE completion via scripts/llm-call.sh, and
# writes the model's answer to disk itself. phase-gate.sh remains the
# mechanical backstop (D-26/D-15/D-22) even though the shell is now the sole
# writer — a bug in this script should still be caught the same way a rogue
# agent would have been.

# build_context "label:path" [...] -> labeled fenced blocks for the ones that
# exist (silently skips missing paths — e.g. no prior plan.json to show yet).
build_context() {
  for pair in "$@"; do
    local label="${pair%%:*}" path="${pair#*:}"
    [ -f "$path" ] || continue
    printf '\n### %s (%s)\n```\n' "$label" "$path"
    cat "$path"
    printf '\n```\n'
  done
}

# em_smoke_probe — D-55 round-trip smoke test, made LAZY (P1e / board finding 6).
# The D-55 property is unchanged: a bug in the model-call path is invisible to
# static review — only a real round-trip catches it (correction log 2026-07-03).
# What changed is WHEN the probe fires: em_call invokes it via a type-guard
# right before the first real EM call of the run, so a run that never needs the
# EM (e.g. a milestone whose plan is mechanically synthesized, B3) spends zero
# model calls on probing, and a red CI or a failing pre-flight costs nothing.
# Idempotent: probes at most once per run (EM_PROBED marker). The budget must
# absorb a COLD model start — LM Studio loads the mapped model on first request,
# and a large model takes minutes, not seconds (testchat M6: 30s budget, 122B
# EM, false pre-flight failure).
em_smoke_probe() {
  [ "${EM_PROBED:-0}" = "1" ] && return 0
  EM_PROBED=1
  local SMOKE_MAX_TIME="${SMOKE_MAX_TIME:-240}"
  echo "  LLM round-trip smoke test (budget ${SMOKE_MAX_TIME}s — cold model start counts)..."
  local _smoke_sys _smoke_err _em_model _url SMOKE_REPLY
  _smoke_sys=$(mktemp)
  _smoke_err=$(mktemp)
  printf 'You are a test probe. Reply with exactly the text the user sends.' > "$_smoke_sys"
  # D-55/P1e: the smoke is seat-specific — resolve the model the EM seat is
  # mapped to (same resolution path as llm-call.sh: env, else models.env) and
  # pass --expect-model so the probe fails closed when the server answers with
  # a DIFFERENT model than the seat's mapping (model-reload drift, D-62 class).
  # D-263: the endpoint is the run's one resolution (resolve_llm_endpoint),
  # shared with the coder; only the model name is read here.
  _em_model=$(seat_model em)
  _url="http://$SANDBOX_LLM_HOST:$SANDBOX_LLM_PORT/v1/chat/completions"
  # An unresolvable mapping is llm-call's own hard halt (D-52); no flag then.
  [ -n "$_em_model" ] && echo "  EM seat: expect model '$_em_model' at $_url"
  if ! SMOKE_REPLY=$(printf 'SMOKE_OK' | "$PLANE_DIR/scripts/llm-call.sh" em "$_smoke_sys" --max-time "$SMOKE_MAX_TIME" ${_em_model:+--expect-model "$_em_model"} 2>"$_smoke_err" 9>&- 200>&-); then
    rm -f "$_smoke_sys"
    tail -n 5 "$_smoke_err" >&2
    rm -f "$_smoke_err"
    die "LLM smoke test failed — llm-call.sh could not complete the trivial probe at $_url (port from ${LLM_PORT_SOURCE:-the environment}) for model '${_em_model:-unmapped}' within ${SMOKE_MAX_TIME}s (check the port the model server uses now, model mapping, model server; a cold large model may need SMOKE_MAX_TIME raised; a seat mismatch means the mapped model is not the one answering)"
  fi
  rm -f "$_smoke_sys" "$_smoke_err"
  [ -n "$SMOKE_REPLY" ] \
    || die "LLM smoke test failed — llm-call.sh returned empty output from $_url for a trivial prompt within ${SMOKE_MAX_TIME}s (check model mapping, model server; a cold large model may need SMOKE_MAX_TIME raised)"
  # D-62: LM Studio drift probe — any model reload resets instance config
  # (context window, thinking toggle, chat_template_kwargs). A thinking model
  # puts output in reasoning_content and leaves content empty, which breaks
  # every downstream parser. Check the smoke reply for the thinking-model
  # signature: content is empty or absent while reasoning tokens are present.
  # Also warn if the reply looks nothing like the echo (model misconfigured).
  case "$SMOKE_REPLY" in
    ""|THINKING_MODEL)
      die "LM Studio drift: model returned empty content (likely in thinking mode). Open LM Studio → model settings → disable Reasoning toggle → save as default, then retry." ;;
  esac
  if ! grep -q 'SMOKE_OK' <<< "$SMOKE_REPLY"; then
    echo "  WARNING: smoke reply did not echo 'SMOKE_OK' — got '$(printf '%s' "$SMOKE_REPLY" | head -c 80)'. Model may be misconfigured (thinking mode, wrong model, stale instance config). Proceeding, but verify behavior."
  fi
}

# em_call <out-file> <schema> <instruction> <context "label:path" ...>
# Calls the EM once, validates the reply is well-formed JSON (the *semantic*
# validation — schema, coverage, DAG — is validate-plan.py's job, unchanged),
# and writes it to <out-file>. The --schema constrains generation when the
# server supports it; either way validate-plan.py is the real gate.
em_call() {
  local out="$1" schema="$2" instr="$3"; shift 3
  case "$out" in tasks/plan*.json) PLAN_MECHANICAL=0 ;; esac  # an EM emission owns the plan now
  # D-55 lazy smoke: fires here (type-guarded so extracted selftest shells and
  # any consumer without em_smoke_probe defined skip it) just before the first
  # real EM call — the failure mode it guards is the model-call path itself.
  type em_smoke_probe &>/dev/null && em_smoke_probe || true
  local phase_start; phase_start=$(git rev-parse HEAD)
  # Plan emission ships em.md PLUS the em-plan.md block (the plan-emission
  # requirements live there since the prompt split); diagnosis calls ship
  # em.md alone. The combined file lands inside .pipeline-state, which the
  # run lifecycle owns. Missing em-plan.md fails the cat loudly (set -e) —
  # the split em.md must never reach the plan call without its block.
  local sys_prompt="$PLANE_DIR/.opencode/prompts/em.md"
  if [[ "$schema" == *plan.schema.json ]]; then
    sys_prompt="$LOG_DIR/em-plan.sys"
    cat "$PLANE_DIR/.opencode/prompts/em.md" "$PLANE_DIR/.opencode/prompts/em-plan.md" > "$sys_prompt"
  fi
  write_state phase em
  mark "em-call start -> $out"
  { printf '%s\n' "$instr"; build_context "$@"; } > "$LOG_DIR/em-last.prompt"
  : > "$LOG_DIR/em-last.err"
  local budget_tool="${CONTEXT_BUDGET_TOOL:-$PLANE_DIR/scripts/context-budget.py}"
  local budget_warning=""
  if [ -f "$budget_tool" ]; then
    if ! budget_warning=$(python3 "$budget_tool" warn em-context \
      "$sys_prompt" "$schema" "$LOG_DIR/em-last.prompt" 2>&1); then
      die "EM context budget measurement failed: $budget_warning"
    fi
    if [ -n "$budget_warning" ]; then
      printf '%s\n' "$budget_warning" | tee -a "$LOG_DIR/em-last.err" >&2
    fi
    # Opt-in (D-284): real builds pass over this budget, so the default only warns.
    if [ "${SWBP_STRICT_CONTEXT_BUDGET:-0}" = "1" ]; then
      local budget_enforce_err=""
      if ! budget_enforce_err=$(python3 "$budget_tool" enforce em-context --dedupe \
        "$sys_prompt" "$schema" "$LOG_DIR/em-last.prompt" 2>&1); then
        printf '%s\n' "$budget_enforce_err" | tee -a "$LOG_DIR/em-last.err" >&2
        die "EM context exceeded budget, and SWBP_STRICT_CONTEXT_BUDGET=1 asks to stop there"
      fi
    fi
  fi
  # T7 M1 (D-174): meta sidecar — the provider-returned model/call id the
  # [plan] broker commit prefers over the mapped env var (never fabricated).
  local em_stage="${EM_STAGE:-}"
  if [ -z "$em_stage" ]; then
    case "$schema" in
      *plan.schema.json) em_stage="em_plan" ;;
      *diagnosis.schema.json) em_stage="em_diagnosis" ;;
      *) em_stage="em" ;;
    esac
  fi
  local em_structured="${EM_STRUCTURED_OUTPUT:-}"
  if [ -z "$em_structured" ]; then
    case "$em_stage" in
      em_diagnosis|em_plan) em_structured="${SWBP_EM_STRUCTURED_OUTPUT:-auto}" ;;
      *) em_structured="backend" ;;
    esac
  fi
  SWBP_LLM_META_OUT="$LOG_DIR/em-last.meta" \
  SWBP_LLM_TELEMETRY_OUT="$PWD/.measurement/llm-telemetry.jsonl" \
  timeout "$AGENT_TIMEOUT" "$PLANE_DIR/scripts/llm-call.sh" em "$sys_prompt" \
        --schema "$schema" --stage "$em_stage" --structured-output "$em_structured" \
        --max-time "$AGENT_TIMEOUT" \
    < "$LOG_DIR/em-last.prompt" \
    > "$LOG_DIR/em-last.raw" 2>> "$LOG_DIR/em-last.err" 9>&- 200>&- \
    || { cat "$LOG_DIR/em-last.err" >&2
         # Archive the failed call too (outcome=call_failed): the prompt in
         # em-last.prompt dies with .pipeline-state/ on the next success, and
         # the archive exists precisely because that dir is ephemeral. Not
         # replayable by em-bench (no reply), but the prompt survives.
         type archive_em &>/dev/null && archive_em "$out" call_failed || true
         die "EM call failed (see $LOG_DIR/em-last.err)"; }
  if ! python3 -c "import json; json.load(open('$LOG_DIR/em-last.raw'))" 2>/dev/null; then
    # Archive the failed attempt before any exit path — the invalid replies
    # are the highest-value corpus entries for the brief-variant bench.
    type archive_em &>/dev/null && archive_em "$out" invalid_json || true
    # EM_JSON_SOFT=1 (consult_em's D-71 retry loop): report failure to the
    # caller instead of halting — a malformed reply there earns one retry.
    [ "${EM_JSON_SOFT:-0}" = "1" ] \
      || die "EM returned invalid JSON (see $LOG_DIR/em-last.raw)"
    echo "  EM reply was not valid JSON (see $LOG_DIR/em-last.raw)" >&2
    write_state phase ""
    mark "em-call invalid-json -> $out"
    return 1
  fi
  cp "$LOG_DIR/em-last.raw" "$out"
  # Explicit die: em_call may run inside an if-condition (D-71), where set -e
  # is suppressed for the whole function body — the lane gate must stay fatal.
  bash "$PLANE_DIR/scripts/phase-gate.sh" em "$phase_start" || die "EM lane/integrity gate failed"
  type archive_em &>/dev/null && archive_em "$out" || true
  write_state phase ""
  mark "em-call done -> $out"
}

# run_coder <task-id> <file> <brief> <attempt> — one completion, sentinel-
# wrapped reply (same "=== FILE: path ===" convention as the TPM shuttle,
# D-38), shell extracts and writes exactly the named file. A response that
# omits the block or names a different path is a coder FAILURE (evidence for
# retry/consult), never written to disk.
# task_attempt_brief <id> <file> [quiet] — the exact brief the DAG loop hands
# the coder for this task's NEXT attempt (S3 stale-brief rule + the one-file
# rider + the prior failure). Shared with prefetch_launch; see coder_instr.
task_attempt_brief() {
  local id="$1" file="$2" quiet="${3:-}" brief bv last_fail attempt_brief
  # S3 (2026-08-06): a brief revision outlives the spec version that shaped
  # it if a re-freeze lands between consult and re-attempt (M33: a stale v74
  # brief chased the v77 oracle — ~25 min + 4 coder calls for done work).
  # Briefs are stamped with the FROZEN_V at write time; a missing or stale
  # stamp means UNKNOWN, so the override is ignored and the brief is
  # re-derived from the current (plan-gated) spec instead.
  brief=$(cat "$BRIEF_DIR/$id" 2>/dev/null || true)
  if [ -n "$brief" ]; then
    bv=$(cat "$BRIEF_DIR/$id.spec_version" 2>/dev/null || true)
    if [ "$bv" != "$FROZEN_V" ]; then
      [ -n "$quiet" ] || echo "brief for $id is stale (spec v${bv:-<unknown>} vs frozen v$FROZEN_V) — re-deriving from the current plan" >&2
      brief=""
    fi
  fi
  [ -n "$brief" ] || brief=$(plan_field "$id" brief)
  if [ -n "${HIERARCHY:-}" ]; then
    local hstate="$STATE_DIR/hierarchy-$FROZEN_V/$id"
    local hstage
    hstage=$(python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" stage "$hstate" 2>/dev/null || echo coding)
    if [ "$hstage" = "corrective" ]; then
      brief=$(python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" brief "$hstate" "$file") || return 1
    else
      brief=$(python3 "$HIERARCHY" brief "$hstate" "$file") || return 1
    fi
  fi
  if [ -f "${PLANE_DIR:-.}/scripts/role_failure_log.py" ]; then
    local _tpm_handoff _tpm_fp _tpm_err_file _tpm_err
    _tpm_fp=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field fingerprint 2>/dev/null || cat "$TASK_STATE/$id.fp" 2>/dev/null || true)
    _tpm_err_file=$(mktemp)
    if ! _tpm_handoff=$(python3 "${PLANE_DIR:-.}/scripts/role_failure_log.py" render-active \
      --task-id "$id" --file "$file" --spec "${FROZEN_V:-0}" \
      ${_tpm_fp:+--fingerprint "$_tpm_fp"} 2>"$_tpm_err_file"); then
      _tpm_err=$(cat "$_tpm_err_file")
      rm -f "$_tpm_err_file"
      echo "FAIL: TPM assistance delivery blocked for $id ($file): $_tpm_err" >&2
      return 1
    fi
    rm -f "$_tpm_err_file"
    if [ -n "$_tpm_handoff" ]; then
      brief="$brief

$_tpm_handoff"
    fi
  fi
  attempt_brief="$brief

Write EXACTLY one file: $file — the gate rejects any other change, including new files. Before answering, check your change against the file content already in this message and confirm it satisfies every acceptance condition in this brief. You have no tools — do not emit tool calls."
  last_fail=$(cat "$TASK_STATE/$id.lastfail" 2>/dev/null || true)
  # D-232: the previous attempt's own diff, so a retry sees what it already
  # tried instead of re-deriving it (bounded; the current file is pasted too).
  local last_diff=""
  if [ -n "$last_fail" ] && [ -s "$TASK_STATE/$id.lastdiff" ]; then
    last_diff=$(head -c "${SWBP_RETRY_DIFF_CHARS:-4000}" "$TASK_STATE/$id.lastdiff")
  fi
  [ -n "$last_fail" ] && attempt_brief="$attempt_brief

The previous attempt failed with: $last_fail.${last_diff:+

That attempt changed the file like this (unified diff) — do not repeat a change that did not fix the failure:
$last_diff} Fix the cause, do not just retry the same content. NOTE: the file may already contain a previous attempt's partial work — its CURRENT content is the file block already in this message (you have no tools; do not try to read or open anything), so find the SMALLEST remaining delta that satisfies the brief, and emit only that; if the file already satisfies the brief, reply === NO CHANGES ===. Do not re-describe or re-apply work that is already present."
  printf '%s' "$attempt_brief"
}

# task_no_edit <id> <file> — prints "1 <reason>" when the coder must never
# be invoked for this task (D-65 frozen no_edit_files, or the inverted
# delta-scoped default), else "0". Shared with prefetch_launch.
task_no_edit() {
  local id="$1" file="$2" no_edit
  # D-65: files the frozen spec declares unchanged never reach the coder.
  # "Change nothing" is a negative constraint a local model cannot reliably
  # obey (testchat M16: one no-edit coder call damaged index.html, another
  # added redundant code — both briefs said NO EDIT NEEDED). The declaration
  # lives in frozen contracts.no_edit_files (human-approved at refreeze), so
  # the skipped file's provenance is the spec, not luck. Acceptance
  # (mapped tests + smoke_check) still runs in full.
  no_edit=$(python3 -c "import json,sys; c=json.load(open(sys.argv[2])); print(1 if sys.argv[1] in c.get('no_edit_files', []) else 0)" "$file" "${SWBP_ACTIVE_CONTRACTS:-scripts/.approved/contracts.json}")
  if [ "$no_edit" = "1" ]; then
    printf '1 frozen contracts.no_edit_files'
    return 0
  fi
  # Inverted default (see the delta-scoped block above): an EXISTING file the
  # current delta does not touch never reaches the coder, whatever the
  # hand-maintained list says. A file that does not exist yet stays editable
  # so it can be created.
  if [ "$DELTA_SCOPED" = "1" ] && [ -e "$file" ]; then
    case "$AFFECTED_IDS" in
      *" $id "*) ;;
      *) printf '1 not touched by delta v%s' "$FROZEN_V"; return 0 ;;
    esac
  fi
  printf '0'
}

# resolve_parallel_coders — prints the run's coder fan-out ceiling (D-187
# amend). Precedence: an explicit SWBP_PARALLEL_CODERS on the run; else the
# coder model's `parallel_coders` in model-profiles.toml (the same profile
# file llm-call.sh reads, looked up by the same model id: SWBP_CODER_MODEL
# from the environment, else from models.env); else 1. Any value outside
# 1..SWBP_PARALLEL_CODERS_MAX fails the run with a named message rather than
# being clamped silently.
resolve_parallel_coders() {
  local value="${SWBP_PARALLEL_CODERS:-}" source="SWBP_PARALLEL_CODERS"
  if [ -z "$value" ]; then
    value=$(python3 - <<'PY'
import os, re
try:
    import tomllib
except ImportError:  # Python < 3.11: no profile lookup, the default applies
    raise SystemExit(0)
cfg = os.path.expanduser("~/.config/sw-dev-blueprint")
model = os.environ.get("SWBP_CODER_MODEL", "")
if not model:
    try:
        for line in open(os.path.join(cfg, "models.env")):
            m = re.match(r"\s*(?:export\s+)?SWBP_CODER_MODEL=(.*)$", line)
            if m:
                model = m.group(1).strip().strip("'\"")
    except OSError:
        pass
profiles_file = os.environ.get("SWBP_MODEL_PROFILES") or os.path.join(cfg, "model-profiles.toml")
try:
    with open(profiles_file, "rb") as fh:
        profile = tomllib.load(fh).get(model, {})
except (OSError, tomllib.TOMLDecodeError):
    profile = {}
print(profile.get("parallel_coders", ""))
PY
)
    source="model-profiles.toml parallel_coders"
    [ -n "$value" ] || { printf '1\n'; return 0; }
  fi
  case "$value" in
    ''|*[!0-9]*|0)
      echo "FAIL: $source must be a whole number from 1 to $SWBP_PARALLEL_CODERS_MAX, got '$value'" >&2
      return 1 ;;
  esac
  if [ "$value" -gt "$SWBP_PARALLEL_CODERS_MAX" ]; then
    echo "FAIL: $source is $value — the maximum is $SWBP_PARALLEL_CODERS_MAX parallel coder calls" >&2
    return 1
  fi
  printf '%s\n' "$value"
}

# prefetch_launch <next-id> — parallel coder calls (2026-09-23). Start the
# model call for every OTHER task that is ready now (pending, all deps done,
# first attempt, coder needed), up to SWBP_PARALLEL_CODERS in flight counting
# the sequential call about to run. Each call runs in the background into
# $PREFETCH_DIR/<id>/ and touches nothing else: no working-tree write, no
# state change, no commit. The DAG loop still processes tasks one at a time;
# run_coder consumes a prefetched reply only when its own freshly built prompt
# is byte-identical (prefetch_take) — otherwise the reply is discarded and the
# call is made normally, so a prefetch can save time but never change what a
# task is judged on.
prefetch_launch() {
  [ "$SWBP_PARALLEL_CODERS" -gt 1 ] || return 0
  mkdir -p "$PREFETCH_DIR"
  local next="$1" inflight=0 slots d cand cfile deps_ok dep ne ob
  for d in "$PREFETCH_DIR"/*/; do
    [ -d "$d" ] && [ ! -f "$d/rc" ] && inflight=$((inflight + 1))
  done
  slots=$((SWBP_PARALLEL_CODERS - 1 - inflight))
  for cand in $TOPO; do
    [ "$slots" -gt 0 ] || break
    [ "$cand" = "$next" ] && continue
    [ "$(tstat "$cand")" = "pending" ] || continue
    [ ! -f "$TASK_STATE/$cand.recheck" ] && [ ! -f "$TASK_STATE/$cand.untested" ] || continue
    [ "$(counter "$cand" strikes)" = "0" ] || continue
    [ -d "$PREFETCH_DIR/$cand" ] && continue
    deps_ok=1
    for dep in $(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$cand" --field depends_on); do
      [ "$(tstat "$dep")" = "done" ] || { deps_ok=0; break; }
    done
    [ "$deps_ok" = "1" ] || continue
    cfile=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$cand" --field file)
    if [ -e "$STATE_DIR/repair-history.json" ] || [ -e "$STATE_DIR/repair-budget.json" ] || [ -L "$STATE_DIR/repair-budget.json" ]; then
      # Only the foreground loop may authorize a new repair strategy.
      python3 "$PLANE_DIR/scripts/repair_history.py" prefetch "$cfile" "$FROZEN_V" || continue
    fi
    ne=$(task_no_edit "$cand" "$cfile")
    [ "${ne%% *}" = "1" ] && continue
    d="$PREFETCH_DIR/$cand"
    mkdir -p "$d"
    ob=""
    [ -f "$cfile" ] && ob="$SWBP_CODER_EDIT_MAX_OUTPUT"
    local candidate_brief candidate_instr
    candidate_brief=$(task_attempt_brief "$cand" "$cfile" quiet) || die "cannot build brief for $cfile"
    candidate_instr=$(coder_instr "$cfile" "$candidate_brief") || die "cannot build instructions for $cfile"
    coder_prompt "$cfile" "$candidate_instr" > "$d/prompt" || die "cannot build prompt for $cfile"
    printf '%s\0%s' "$candidate_instr" "$candidate_brief" | python3 "$PLANE_DIR/scripts/repair_history.py" verify "$cfile" "$FROZEN_V" "$d/prompt" \
      || die "unverified prefetch instructions for $cfile"
    (
      trap - EXIT
      rc=0
      SWBP_MAX_OUTPUT="$ob" SWBP_LLM_META_OUT="$d/meta" \
        SWBP_LLM_TELEMETRY_OUT="$PWD/.measurement/llm-telemetry.jsonl" \
        timeout "$AGENT_TIMEOUT" "$PLANE_DIR/scripts/llm-call.sh" coder "$PLANE_DIR/.opencode/prompts/coder.md" \
          --max-time "$AGENT_TIMEOUT" < "$d/prompt" > "$d/raw" 2> "$d/log" || rc=$?
      printf '%s\n' "$rc" > "$d/rc"
    ) 9>&- 200>&- &
    printf '%s\n' "$!" > "$d/pid"
    mark "coder $cand prefetch start ($cfile)"
    echo "  parallel: coder call for $cand ($cfile) started alongside"
    slots=$((slots - 1))
  done
}

# prefetch_take <id> <attempt> — move a finished, successful prefetched reply
# into the attempt's log slot when its prompt is byte-identical to the one
# run_coder just wrote. Waits for an in-flight prefetch of the same task
# (bounded by the call's own timeout). Any mismatch or failure discards it.
prefetch_take() {
  local id="$1" attempt="$2" d="$PREFETCH_DIR/$1" pid
  [ "$attempt" = "1" ] && [ -d "$d" ] || return 1
  pid=$(cat "$d/pid" 2>/dev/null || true)
  while [ ! -f "$d/rc" ] && [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; do
    sleep 1
  done
  if [ "$(cat "$d/rc" 2>/dev/null || echo x)" = "0" ] \
     && cmp -s "$d/prompt" "$LOG_DIR/$id-a$attempt.prompt"; then
    cp "$d/raw" "$LOG_DIR/$id-a$attempt.raw"
    cp "$d/log" "$LOG_DIR/$id-a$attempt.log"
    cp "$d/meta" "$LOG_DIR/$id-a$attempt.meta" 2>/dev/null || : > "$LOG_DIR/$id-a$attempt.meta"
    rm -rf "$d"
    return 0
  fi
  rm -rf "$d"
  return 1
}

# prefetch_reap — at run exit, stop any prefetch still in flight so no
# orphaned model call outlives the run. The recorded pid is only the
# background subshell; the call itself runs below it (timeout -> llm-call.sh
# -> python). Killing the subshell alone re-parents those to init and they
# keep a model-server slot busy for up to AGENT_TIMEOUT. So the whole tree is
# collected FIRST (once the subshell dies its children can no longer be found
# from it), then TERM, then KILL for anything still alive after ~2 s.
prefetch_reap() {
  local d pid all="" frontier next p survivors="" st
  for d in "$PREFETCH_DIR"/*/; do
    [ -d "$d" ] || continue
    pid=$(cat "$d/pid" 2>/dev/null || true)
    [ -n "$pid" ] || continue
    frontier="$pid"
    while [ -n "$frontier" ]; do
      all="$all $frontier"
      next=""
      for p in $frontier; do
        next="$next $( { pgrep -P "$p" 2>/dev/null || true; } | tr '\n' ' ')"
      done
      frontier=$(echo $next)
    done
  done
  if [ -n "$all" ]; then
    kill $all 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      survivors=""
      for p in $all; do
        # A killed direct child stays a zombie until waited on; it is dead.
        st=$(ps -o stat= -p "$p" 2>/dev/null || true)
        case "$st" in ""|Z*) ;; *) survivors="$survivors $p" ;; esac
      done
      [ -z "$survivors" ] && break
      sleep 0.2
    done
    [ -z "$survivors" ] || kill -KILL $survivors 2>/dev/null || true
  fi
  rm -rf "$PREFETCH_DIR"
}

# coder_prompt <file> <instr> — the coder's user message: the file block FIRST,
# the brief + reply rules LAST (D-216). With the instructions first and a large
# existing file last (rich/table.py, 40 KB), the coder lost the task: in 6
# reproductions of rich v1's attempt-1 prompt it answered with a bare Read tool
# call 4 times and prose about the code twice, never edits. File first: 6/6
# edit blocks. Shared by run_coder and prefetch_launch so a prefetched reply
# is reused only for a byte-identical prompt.
coder_prompt() {
  [ -f "$1" ] && build_context "existing:$1"
  interface_context "$1" "$2"
  shape_context "$1" "$2"
  prototype_context "$1" || return 1
  if [ -f scripts/.approved/ERD-DELTA.md ]; then
    python3 "$PLANE_DIR/scripts/repair_history.py" render "$1" "$FROZEN_V" || return 1
  fi
  printf '%s\n' "$2"
}

# BEGIN coder conventions (selftest extracts this function)
# D-236 (item 3): the code conventions for the task file's LANGUAGE. coder.md
# used to state Python rules (type hints, pydantic, logging) for every task,
# though 10 of Everything's 12 milestone files were JS, HTML or CSS.
coder_conventions() {
  case "$1" in
    *.py) printf '%s' "Conventions for this Python file: type hints on every signature, never Any; stdlib logging for diagnostics (never print() as application logging; deliberate stdout/stderr at a CLI boundary is fine); pydantic for data shapes; domain errors get their own exception types, mapped to a transport error (e.g. HTTPException) only at the boundary; never a bare except; configuration from the environment, never a hardcoded secret." ;;
    *.js|*.mjs) printf '%s' "Conventions for this JavaScript file: ES modules — import only names the source file really exports and export what other files use; const/let, never var; no new dependencies or CDN scripts; no global variables beyond what the brief names; query each element by the exact id or data-* value the page and brief use, and handle a missing element instead of throwing at load (a load-time error breaks the whole page); never an empty catch or a swallowed promise rejection — show or rethrow the failure; no console.log left as application output." ;;
    *.html|*.htm) printf '%s' "Conventions for this HTML file: keep every id, data-* attribute and element the scripts and tests rely on unless the brief changes it; semantic elements and accessible names (labels, aria-label for icon buttons); load scripts as ES modules; no inline event handlers (onclick=...) and no inline scripts unless the brief says so." ;;
    *.css) printf '%s' "Conventions for this CSS file: change only the selectors the brief names; keep existing class and id selectors working; no !important unless the brief asks; use the custom properties (CSS variables) the file already defines rather than new hardcoded colors." ;;
    *) printf '' ;;
  esac
}
# END coder conventions

# BEGIN interface context (selftest extracts this function)
# D-236: the files this task depends on (plan depends_on), as the coder must
# call them. A small file (<= SWBP_INTERFACE_FULL_LINES, default 150) is
# pasted whole; a larger one as its surface (code_surface.py interface:
# exports and call shapes, signatures, element ids and data-* values). All
# within SWBP_INTERFACE_CHARS (default 12000). Everything M2's stops were at
# seams: app.js called moveDayToPast, which store.js did not export.
# D-314: then, from what is left, the surface of each module a Python brief
# uses without a dependency (code_surface.py brief_modules). D-311 lets a brief
# do that; the coder then knew where `Commit` lives and guessed its fields. A
# file this plan still changes, with no path to it in the DAG, is left out:
# its interface is not final yet.
interface_context() {
  local file="$1" brief="${2:-}" rider=$'\n\nWrite EXACTLY one file: '
  [ -f tasks/plan.json ] || return 0
  python3 - "$file" "${PLANE_DIR:-.}/scripts/code_surface.py" \
    "${SWBP_INTERFACE_FULL_LINES:-150}" "${SWBP_INTERFACE_CHARS:-12000}" \
    "${SWBP_ACTIVE_CONTRACTS:-${APPROVED:-scripts/.approved}/contracts.json}" "${brief%%"$rider"*}" <<'PYIFACE'
import json, subprocess, sys
from pathlib import Path
file, tool, full_lines, budget = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
contracts, brief = Path(sys.argv[5]), sys.argv[6]
try:
    tasks = json.load(open("tasks/plan.json")).get("tasks", [])
except (OSError, ValueError):
    sys.exit(0)
by_id = {t.get("id"): t for t in tasks}
me = next((t for t in tasks if t.get("file") == file), None)
if me is None:
    sys.exit(0)


def show(path, body, what, why):
    global budget
    if not body.strip():
        return
    if len(body) > budget:
        print(f"\n(interface of {path} omitted: SWBP_INTERFACE_CHARS budget used up)")
        return
    budget -= len(body)
    print(f"\n### interface ({path}) — {what}; your {why}: call, import "
          f"and reference it exactly as defined here, and do not edit it\n```\n{body}\n```")


def surface(path):
    return subprocess.run([sys.executable, tool, "interface", path],
                          capture_output=True, text=True).stdout.strip()


direct = [(by_id.get(dep) or {}).get("file") for dep in me.get("depends_on", [])]
for dep_file in direct:
    if not dep_file or not Path(dep_file).is_file():
        continue
    text = Path(dep_file).read_text(errors="replace")
    if len(text.splitlines()) <= full_lines:
        show(dep_file, text, "the whole file", "file depends on it")
    else:
        show(dep_file, surface(dep_file), "its interface", "file depends on it")
if not contracts.is_file():
    sys.exit(0)
built, queue = set(), list(me.get("depends_on", []))
while queue:
    dep = queue.pop()
    if dep in by_id and dep not in built:
        built.add(dep)
        queue += by_id[dep].get("depends_on", [])
unfinished = {t.get("file") for t in tasks if t.get("id") not in built}
sys.path.insert(0, str(Path(tool).parent))
from code_surface import brief_modules
for path in brief_modules(file, brief, json.loads(contracts.read_text())):
    if path not in unfinished and path not in direct:
        show(path, surface(path), "its interface", "brief uses it")
PYIFACE
}
# END interface context

# BEGIN shape context (selftest extracts this function)
# D-312: the frozen fields of the data this task's brief uses, from
# contracts.schemas. A brief that says "the edition" without its fields made
# the coder guess them in three parts of gazette. Matched on the brief alone
# (what comes before the one-file rider), so a retry's test output adds none.
shape_context() {
  local file="$1" rider=$'\n\nWrite EXACTLY one file: ' shapes
  local contracts="${SWBP_ACTIVE_CONTRACTS:-${APPROVED:-scripts/.approved}/contracts.json}"
  [ -f "$contracts" ] || return 0
  shapes=$(printf '%s' "${2%%"$rider"*}" | python3 "${PLANE_DIR:-.}/scripts/code_surface.py" \
    shapes "$file" "$contracts") || return 1
  [ -n "$shapes" ] || return 0
  if [ "${#shapes}" -gt "${SWBP_SHAPE_CHARS:-6000}" ]; then
    printf '\n(data shapes omitted: over the SWBP_SHAPE_CHARS budget)\n'
    return 0
  fi
  printf '\n### data shapes (contracts.schemas) — the frozen fields of the data your brief uses; read and write exactly these names and types; where the brief says more, follow the brief\n```\n%s\n```\n' "$shapes"
}
# END shape context

# BEGIN prototype context (selftest extracts this function)
# D-235: the CEO-approved design prototype is a frozen spec artifact
# (scripts/.approved/prototype/). contracts.prototype_refs maps a source file
# to the prototype files it must match; those are pasted into that file's
# coder prompt, within SWBP_PROTOTYPE_CHARS (default 16000) in all. Everything
# M2 passed 141 tests yet looked different from the prototype, which the
# coder had never seen.
prototype_context() {
  local file="$1" approved="${APPROVED:-scripts/.approved}" rc=0
  local contracts="${SWBP_ACTIVE_CONTRACTS:-$approved/contracts.json}"
  [ -f "$approved/contracts.json" ] || return 0
  # Every reference names a prototype/ path: without one, skip the interpreter (ordinary work).
  grep -q 'prototype/' "$contracts" 2>/dev/null || return 0
  python3 "$PLANE_DIR/scripts/prototype_fidelity.py" context "$file" "$approved" \
    "$contracts" --budget "${SWBP_PROTOTYPE_CHARS:-16000}" || rc=$?
  [ "$rc" = 0 ] || { echo "prototype references for $file do not fit the coder prompt (D-235)" >&2; return 1; }
}
# END prototype context

# coder_instr <file> <brief> — the coder instruction text for one call. Shared
# by run_coder and prefetch_launch so a prefetched prompt is byte-identical to
# the one the sequential loop would build for the same task state.
# BEGIN retry-evidence check (selftest extracts this function)
# D-232: a retry is worth a coder call only when it carries information the
# failed attempt did not have. evidence_is_informative <task_catch> <evidence>
# succeeds when the evidence names a cause the coder can act on: any gate
# other than the test verdict (lint, mypy, smoke, edit-apply and reply-format
# errors quote the problem), or a test failure whose detail carries an error
# message, a source frame or a browser page error. It fails for a verdict
# with no detail, "no verdict", and failures that are only timeouts or bare
# outcomes: re-sending those is retrying without changing anything, so the
# shell goes straight to the EM consult instead.
evidence_is_informative() {
  local catch="$1" evidence="$2"
  case "$catch" in
    test-verdict) ;;
    "") return 1 ;;      # a failed model call: re-sending it is a blind re-run
    *) return 0 ;;
  esac
  python3 - "$evidence" <<'PYINFO'
import re, sys
ev = sys.argv[1]
if "no verdict" in ev or " — " not in ev:
    sys.exit(1)
detail = ev.split(" — ", 1)[1]
for item in detail.split(" || "):
    if item.strip().startswith("run stopped after"):
        continue                     # the D-229 cap note, not a cause
    text = item.split(": ", 1)[1] if ": " in item else item
    if "page errors:" in text or "[at " in text:
        sys.exit(0)
    if re.fullmatch(r"\s*outcome=\w+ \(not an ordinary complete pass\)\s*", text):
        continue
    if re.search(r"timeout|timed out", text, re.I) and not re.search(
            r"assert", text, re.I):
        continue
    if text.strip():
        sys.exit(0)
sys.exit(1)
PYINFO
}
# END retry-evidence check

# fail_attempt <id> <evidence> <catch-gate> [<signature> <file>] — bookkeeping
# for one failed task attempt: keep the evidence for the retry brief, record
# which gate caught the local model (D-207), count the strike, and apply the
# repair-loop rules (D-210). More attempts follow NEW evidence, never a repeat:
#   - spec report (D-207): straight to the EM consult;
#   - no progress — the same failure signature as the previous attempt AND an
#     unchanged file: retrying the same request cannot help, straight to the
#     EM consult;
#   - progress — the failing tests are a strict subset of the previous
#     attempt's, or every earlier failure now passes (D-302): one more attempt
#     even at the strike cap, the file's third in the milestone. Later ones
#     would be refused by the attempt limit (D-260), so they go to the EM.
fail_attempt() {
  local id="$1" evidence="$2" gate="$3" sig="${4:-}" file="${5:-}"
  local strikes prev_sig prev_hash cur_hash brief_attempts cap
  printf '%s\n' "$evidence" > "$TASK_STATE/$id.lastfail"
  [ -z "$gate" ] || record_catch "$gate"
  strikes=$(( $(counter "$id" strikes) + 1 ))
  brief_attempts=$(( $(counter "$id" brief_attempts) + 1 ))
  cap="${SWBP_REPAIR_ATTEMPTS:-4}"
  prev_sig=$(cat "$TASK_STATE/$id.lastsig" 2>/dev/null || true)
  prev_hash=$(cat "$TASK_STATE/$id.lasthash" 2>/dev/null || true)
  rm -f "$TASK_STATE/$id.progress"
  if [ -n "$file" ] && [ -f "$file" ]; then
    cur_hash=$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$file")
  else
    cur_hash="absent"
  fi
  if [ "${CODER_SPEC_REPORT:-0}" = "1" ] && [ "$strikes" -lt "$MAX_TASK_STRIKES" ]; then
    echo "coder reported a spec problem for $id — skipping the retry, consulting the EM"
    strikes=$MAX_TASK_STRIKES
  elif [ -n "$sig" ] && [ "$sig" = "$prev_sig" ] && [ "$cur_hash" = "$prev_hash" ] \
       && [ "$strikes" -lt "$MAX_TASK_STRIKES" ]; then
    echo "no progress on $id (same failure, file unchanged) — consulting the EM instead of repeating"
    meas "repair-stuck $id"
    strikes=$MAX_TASK_STRIKES
  elif [ "$strikes" -lt "$MAX_TASK_STRIKES" ] && ! evidence_is_informative "$gate" "$evidence"; then
    # D-232: no error message, only timeouts, or no verdict — a retry would
    # re-send the same brief with nothing new to act on.
    echo "no actionable evidence for $id — consulting the EM instead of retrying"
    meas "retry-skipped $id"
    strikes=$MAX_TASK_STRIKES
  elif [ "$strikes" -ge "$MAX_TASK_STRIKES" ] && [ "$brief_attempts" -lt "$cap" ] \
       && python3 "$PLANE_DIR/scripts/repair_history.py" room "$file" "$FROZEN_V" \
       && python3 - "$prev_sig" "$sig" .cache/test-report.json <<'PYPROGRESS'
import json, sys
prev, cur = sys.argv[1], sys.argv[2]
if not (prev.startswith("tests:") and cur.startswith("tests:")):
    sys.exit(1)
before = {t for t in prev[6:].split("|") if t}
after = {t for t in cur[6:].split("|") if t}
# D-229: a MAXFAIL:<n> token marks a failing set cut off at n failures.
capped_before = any(t.startswith("MAXFAIL:") for t in before)
capped_after = any(t.startswith("MAXFAIL:") for t in after)
named = {t for t in before if not t.startswith("MAXFAIL:")}
if capped_after:
    # D-302: the count is hidden, but this run says what became of each test
    # that failed last time. All of them passing now is progress.
    try:
        ran = json.load(open(sys.argv[3]))["tests"]
        passed = {t["nodeid"] for t in ran if t["outcome"] == "passed"}
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit(1)
    sys.exit(0 if named and named <= passed else 1)
if capped_before:
    sys.exit(0 if after else 1)   # under the cap now: fewer than before
sys.exit(0 if after and after < before else 1)
PYPROGRESS
  then
    echo "progress on $id (fewer failing tests) — one more repair attempt ($brief_attempts/$cap this brief)"
    meas "repair-progress $id"
    strikes=$((MAX_TASK_STRIKES - 1))
    : > "$TASK_STATE/$id.progress"   # D-302: admits exactly the next attempt
  fi
  set_counter "$id" strikes "$strikes"
  set_counter "$id" brief_attempts "$brief_attempts"
  printf '%s\n' "$sig" > "$TASK_STATE/$id.lastsig"
  printf '%s\n' "$cur_hash" > "$TASK_STATE/$id.lasthash"
}

# BEGIN D-299 machine faults (selftests extract this block)
# A fault of the machine says nothing about the coder's work. The build stops
# and names it; no attempt, strike or repair budget is spent.
machine_stop() {  # $1 model|infrastructure  $2 what happened
  FAULT_ROLE="environment"
  STOP_CLASS="$1"
  write_state phase ""
  die "$2 — a machine fault, not counted as a coder attempt. Fix it and run the build again; it goes on from here"
}
# untested_stamp <id> <file> — what must be unchanged for a file whose checks a
# container fault cut off to be tested in the next run, not written again.
untested_stamp() {
  printf '%s %s %s %s\n' "$FROZEN_V" "$(counter "$1" revisions)" \
    "$(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$1" --field fingerprint)" \
    "$(python3 "$COMPLETION_LEDGER_TOOL" digest --output "$2")"
}
# keep_marks — the file being checked got no verdict; say so for the next look
# at its task. NEXT (the task), under_test (its file, once written) and
# recheck_stamp are the task loop's; a gate's own `file` may be another one.
keep_marks() {
  if [ -n "${recheck_stamp:-}" ]; then
    printf '%s\n' "$recheck_stamp" > "$TASK_STATE/$NEXT.recheck"
  elif [ -n "${under_test:-}" ]; then
    { untested_stamp "$NEXT" "$under_test"; printf '%s\n' "${CODER_RECEIPT:-}"; } > "$TASK_STATE/$NEXT.untested"
  fi
}
# container_stop <what> <output> — sandbox-run.sh said 125: nothing ran.
container_stop() {
  keep_marks
  machine_stop infrastructure "the test container could not run $1: $(printf '%s' "$2" | tail -n 3 | tr '\n' ' ' | head -c 500)"
}
# END D-299 machine faults

# smoke_gate <smoke-cmd> — the TPM-authored smoke_check for a task, run in
# the sandbox after the mapped tests pass. On failure it sets the task loop's
# pass/evidence/task_catch (D-207 catch label). A function so the gate can be
# tested on its own (D-208 mutation pass: inline in the loop it was untested).
smoke_gate() {
  [ -n "$1" ] || return 0
  local out="" rc=0
  out=$("$PLANE_DIR/scripts/sandbox-run.sh" -- sh -c "$1" 2>&1) || rc=$?
  [ "$rc" != 0 ] || return 0
  [ "$rc" != 125 ] || container_stop "the smoke check" "$out"
  local detail
  detail=$(printf '%s' "$out" | tr '\n' ' ' | head -c 900)
  pass=0; evidence="smoke_check failed: $1${detail:+ — $detail}"; task_catch="smoke-check"
}

# BEGIN module gate (selftest extracts this function)
# module_gate <file> — D-238: the architecture froze each module's exported
# names in contracts.modules; after the coder writes a module, check it
# really exports every one before its tests run. A missing name fails the
# attempt with the name stated (catch: module-contract), so the retry knows
# the exact seam to fix; extra exports only warn. Everything M2: app.js
# called moveDayToPast, which store.js never exported, and the slip surfaced
# as dozens of browser failures at the last task.
module_gate() {
  local file="$1" contracted actual rc
  contracted=$(python3 -c '
import json, os, sys
modules = json.load(open(os.environ.get("SWBP_ACTIVE_CONTRACTS") or "scripts/.approved/contracts.json")).get("modules", {})
if not isinstance(modules, dict):
    raise ValueError("invalid modules")
if sys.argv[1] in modules:
    names = modules[sys.argv[1]]["exports"]
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
        raise ValueError("invalid exports")
    print("\n".join(names))
' "$file") || {
    pass=0; task_catch="module-contract"
    evidence="module contract (D-238): cannot read frozen contract for $file"
    return 0
  }
  [ -n "$contracted" ] || return 0
  actual=$(python3 "$PLANE_DIR/scripts/code_surface.py" exports "$file" 2>/dev/null) && rc=0 || rc=$?
  if [ "$rc" -ne 0 ]; then
    pass=0; task_catch="module-contract"
    evidence="module contract (D-238): cannot read the exports of $file — it does not parse; it must export: $(printf '%s' "$contracted" | tr '\n' ' ')"
    return 0
  fi
  local missing extra
  missing=$(comm -23 <(printf '%s\n' "$contracted" | sort -u) <(printf '%s\n' "$actual" | sort -u) | tr '\n' ' ' | sed 's/ $//')
  extra=$(comm -13 <(printf '%s\n' "$contracted" | sort -u) <(printf '%s\n' "$actual" | grep -vx '\*' | sort -u) | tr '\n' ' ' | sed 's/ $//')
  if [ -n "$extra" ]; then
    echo "WARNING (D-238): $file exports names the architecture does not list: $extra" >&2
  fi
  [ -n "$missing" ] || return 0
  if grep -qx '\*' <<< "$actual"; then
    pass=0; task_catch="module-contract"
    evidence="module contract (D-238): cannot verify $missing in $file through export *; explicitly export the required names from their defining module"
    return 0
  fi
  pass=0; task_catch="module-contract"
  evidence="module contract (D-238): $file does not export $missing, which the architecture (contracts.modules) promises"
}
# js_gate <file> — D-290: a JavaScript file must parse, import only what
# exists and name only what is declared (pytest_plugins/swbp_js_check.py). Its
# smoke check is usually a text search, which sees none of these.
# A problem older than this milestone is not reported. JS_PENDING names the
# files it still has to write.
js_gate() {
  local file base out rc=0
  local -a pending=() older=()
  base=$(git log -1 --format=%H -E --grep='^\[success\] spec v')
  [ -n "$base" ] || base=$(git log --format=%H -E --grep='^\[refreeze v' | tail -1)
  while IFS= read -r file; do
    case "$file" in *.js|*.mjs|*.html|*.htm) older+=("$file") ;; esac
  done < <([ -z "$base" ] || git ls-tree -r --name-only "$base" -- "${BUILD_DIRS[@]}")
  rm -rf .cache/js-base; mkdir -p .cache/js-base
  [ "${#older[@]}" -eq 0 ] || git archive "$base" -- "${older[@]}" | tar -x -C .cache/js-base
  for file in ${JS_PENDING:-}; do pending+=(--pending "$file"); done
  out=$("$PLANE_DIR/scripts/sandbox-run.sh" -- python3 -m swbp_js_check --base .cache/js-base \
    ${pending[@]+"${pending[@]}"} --roots "${BUILD_DIRS[@]}" -- "$1" 2>&1) || rc=$?
  case "$rc" in
    0) ;;
    1) pass=0; task_catch="js-check"
       evidence="JavaScript check (D-290): $(printf '%s' "$out" | tr '\n' ';' | head -c 900) — if another script provides a name on the page, say so in a /* global name */ comment" ;;
    3) echo "WARNING (D-290): JavaScript not checked: $out" >&2 ;;
    125) container_stop "the JavaScript check" "$out" ;;
    *) die "the JavaScript check tooling error: $(printf '%s' "$out" | tr '\n' ' ' | head -c 300)" ;;
  esac
}
# js_pending_files <file> — the other files a coder still has to write. What
# they lack is reported at their own task, which also checks who imports them.
js_pending_files() {
  local task file no_edit
  while read -r task file; do
    [ "$file" != "$1" ] && [ "$(tstat "$task")" != done ] || continue
    no_edit=$(task_no_edit "$task" "$file")
    [ "${no_edit%% *}" = 1 ] || echo "$file"
  done < <(python3 -c 'import json; [print(t["id"], t["file"]) for t in json.load(open("tasks/plan.json"))["tasks"]]')
}
# prototype_gate <file> — D-235: a file with an exact prototype reference must equal
# it byte for byte; named adapt rules must keep the approved declarations. A file
# with no reference, or a plain adapt reference, is not compared (no-op).
prototype_gate() {
  local out rc=0 contracts="${SWBP_ACTIVE_CONTRACTS:-scripts/.approved/contracts.json}"
  grep -q 'prototype/' "$contracts" 2>/dev/null || return 0
  out=$(python3 "$PLANE_DIR/scripts/prototype_fidelity.py" check "$1" scripts/.approved "$contracts" 2>&1) || rc=$?
  case "$rc" in
    0) ;;
    1) pass=0; task_catch="prototype-fidelity"; evidence="prototype fidelity (D-342): $(printf '%s' "$out" | head -c 900)" ;;
    *) die "the prototype fidelity check tooling error: $(printf '%s' "$out" | tr '\n' ' ' | head -c 300)" ;;
  esac
}
# Restored tasks skip the task loop. Recheck the frozen interfaces together
# before the verdict, including modules whose dependencies changed later.
verify_frozen_modules() {
  local files file pass=1 evidence="" task_catch=""
  files=$(python3 -c '
import json, os
modules = json.load(open(os.environ.get("SWBP_ACTIVE_CONTRACTS") or "scripts/.approved/contracts.json")).get("modules", {})
if not isinstance(modules, dict):
    raise ValueError("invalid modules")
print("\n".join(modules))
') || die "Cannot read frozen module contracts"
  while IFS= read -r file; do
    [ -n "$file" ] || continue
    module_gate "$file"
    [ "$pass" = "1" ] || die "Frozen module requires TPM review: $evidence"
  done <<< "$files"
}
# END module gate

coder_instr() {
  local file="$1" brief="$2"
  # D-59: existing files are EDITED via anchored blocks, never retyped —
  # full-file regeneration made local coders silently delete working logic
  # (testchat M5..M7). New files still arrive as one sentinel-wrapped file.
  local keep conventions
  conventions=$(coder_conventions "$file")
  if [ -f "$file" ]; then
    # D-236: what the file already defines and wires. Everything v24: a step
    # rewrote app.js from its brief and dropped step 2b's frog wiring.
    keep=$(python3 "${PLANE_DIR:-.}/scripts/code_surface.py" keep "$file" 2>/dev/null \
      | head -c "${SWBP_KEEP_CHARS:-3000}" | paste -sd ';' - | sed 's/;/; /g' || true)
    printf '%s' "$brief${conventions:+

$conventions}${keep:+

This file already defines and wires: $keep. Keep every one of them working unless the brief says to remove or change it.}

Reply with ONLY edit blocks in this exact format, nothing else:
<<<<<<< SEARCH
(an EXACT, character-for-character copy of a short existing section — 3 to 10 lines)
=======
(that same section with the change applied)
>>>>>>> REPLACE
Rules:
- Each SEARCH must appear EXACTLY ONCE in the file. Copy it verbatim — same spaces, same quotes.
- Several small blocks, not one big one. Do not touch code outside your blocks. Do not reformat or reorder anything.
- Never include any line containing a think tag in a SEARCH section — anchor on nearby tag-free lines instead.
- In new code, never write the think tag as one literal string — construct it by concatenation, e.g. '<' + 'think>'.
- If the file already satisfies the brief, reply with exactly this line and nothing else: === NO CHANGES ===
- If the brief cannot be done as written (it contradicts the file or itself, names something that does not exist, or could only pass by faking a result), reply with exactly one line and nothing else: === SPEC PROBLEM: <one sentence naming the problem> === — reporting is always better than working around the brief, and is never counted against you.
- Verify each SEARCH against the file one more time before answering.
- Your reply's VERY FIRST line must be '<<<<<<< SEARCH' (or the NO CHANGES or SPEC PROBLEM line). Do not analyze, plan, or explain anything in the reply — the brief says what must change; how the code does it is yours to write. Prose before the blocks burns your output budget and truncates the edit mid-block.
- Every block must be COMPLETE working code — never a stub, placeholder, or '...' body. If the brief needs a new function, write its full body in the block."
  else
    printf '%s' "$brief${conventions:+

$conventions}

Reply with ONLY this, nothing before or after it:
=== FILE: $file ===
<the complete file content>
=== END FILE ===
Your reply's VERY FIRST line must be the === FILE: line — unless the brief
cannot be done as written: then reply with exactly one line and nothing else,
=== SPEC PROBLEM: <one sentence naming the problem> ===, which is always
better than working around the brief and is never counted against you.
Do not analyze,
plan, or explain anything in the reply — the brief says what the file must do;
how the code does it is yours to write."
  fi
}

# BEGIN D-308 new-file test (selftest extracts this function)
# new_this_milestone <file> — true when a coder of this milestone created it:
# the last success did not hold it, and a [task] commit added it.
new_this_milestone() {
  local success added
  success=$(git log -1 --format=%H --grep='^\[success\] spec v') || return 1
  if [ -n "$success" ] && git cat-file -e "$success:$1" 2>/dev/null; then return 1; fi
  added=$(git log --diff-filter=A --format=%s -- "$1" | tail -n 1) || return 1
  case "$added" in '[task '*) return 0 ;; *) return 1 ;; esac
}
# END D-308 new-file test

run_coder() {
  local id="$1" file="$2" brief="$3" attempt="$4"
  CODER_CATCH=""        # D-207: which gate rejected this attempt, if any
  CODER_SPEC_REPORT=0   # D-207: the coder reported the brief as undoable
  python3 "$PLANE_DIR/scripts/source_paths.py" "$file" \
    || { record_catch source-paths
         die "unsafe coder destination ($file) — hard halt before any model call or write"; }
  local phase_start; phase_start=$(git rev-parse HEAD)
  write_state phase task
  write_state task_target "$file"
  CODER_BLOCK=""
  CODER_RECEIPT=""
  local instr existing=""
  [ -f "$file" ] && existing="existing:$file"
  instr=$(coder_instr "$file" "$brief") || die "cannot build instructions for $file"
  # Edit-mode replies are small by design (a few anchored blocks); cap them
  # at half the create-mode budget so a runaway attempt fails in half the
  # wall-clock time (testchat M17). Create mode keeps the full default.
  local out_budget=""
  [ -n "$existing" ] && out_budget="$SWBP_CODER_EDIT_MAX_OUTPUT"
  # D-116: context minimalism — the coder's brief is self-contained (Rule 8:
  # exact path, signatures, inputs/outputs, acceptance), so the frozen
  # contracts are not pasted per call; the coder gets the brief + the file.
  # T7 M1 (D-174): the coder prompt was never byte-archived before — tee it
  # alongside the reply so the [task] trailer's Prompt-SHA256 is computable
  # and re-verifiable against the durable archive.
  coder_prompt "$file" "$instr" > "$LOG_DIR/$id-a$attempt.prompt" || die "cannot build prompt for $file"
  # Admit only the exact prompt about to be dispatched, including overrides.
  local progressed=0
  [ -f "$TASK_STATE/$id.progress" ] && progressed=1
  CODER_RECEIPT=$(printf '%s\0%s' "$instr" "$brief" | SWBP_REPAIR_PROGRESS="$progressed" python3 "$PLANE_DIR/scripts/repair_history.py" \
    admit "$file" "$FROZEN_V" "$LOG_DIR/$id-a$attempt.prompt") || die "unverified coder instructions for $file"
  case "$CODER_RECEIPT" in
    '{'*) ;;
    '') die "missing repair receipt for $file" ;;
    *) CODER_BLOCK="$CODER_RECEIPT"; CODER_RECEIPT=""
       write_state phase ""   # D-306: no model phase began; the next freeze must not see one
       return 1 ;;
  esac
  set_counter "$id" attempts "$attempt"
  mark "coder $id attempt $attempt start ($file)"
  if prefetch_take "$id" "$attempt"; then
    mark "coder $id attempt $attempt: prefetched reply reused (identical prompt)"
    echo "  coder reply for $id arrived from a parallel prefetch (identical prompt)"
  else
    local call_rc=0
    SWBP_MAX_OUTPUT="$out_budget" SWBP_LLM_META_OUT="$LOG_DIR/$id-a$attempt.meta" \
      SWBP_LLM_TELEMETRY_OUT="$PWD/.measurement/llm-telemetry.jsonl" \
      timeout "$AGENT_TIMEOUT" "$PLANE_DIR/scripts/llm-call.sh" coder "$PLANE_DIR/.opencode/prompts/coder.md" \
        --stage "${CODER_STAGE:-coder_routine}" --max-time "$AGENT_TIMEOUT" \
      < "$LOG_DIR/$id-a$attempt.prompt" \
      > "$LOG_DIR/$id-a$attempt.raw" 2> "$LOG_DIR/$id-a$attempt.log" 9>&- 200>&- || call_rc=$?
    if [ "$call_rc" != 0 ]; then
      CODER_EVIDENCE="coder call failed: $(tail -3 "$LOG_DIR/$id-a$attempt.log" | tr '\n' ' ')"
      if [ "$call_rc" != 65 ]; then      # D-299: 65 = a reply came, and is unusable
        set_counter "$id" attempts $((attempt - 1))
        [ "$call_rc" != 124 ] || CODER_EVIDENCE="coder call failed: no reply within ${AGENT_TIMEOUT}s"
        machine_stop model "$CODER_EVIDENCE"
      fi
      write_state phase ""
      return 1
    fi
  fi
  # Coder-evidence archive (Phase 6, D-115; P3-1): the flat log name above is a
  # per-run scratchpad — a brief_wrong revision resets the strike counter, so
  # a same-slot retry would silently overwrite the prior brief's only
  # transcript. Archive every attempt verbatim under a version/task/revision/
  # attempt name, best-effort (a full scratch dir must never gate the run),
  # into the DURABLE .coder-archive/ — the success teardown's rm -rf wipes
  # .pipeline-state, and the pre-P3-1 location ($LOG_DIR/archive) erased the
  # evidence at the exact moment the milestone succeeded.
  # No sequencing, metadata, or pruning: the name is the ordering.
  {
    local coder_revs; coder_revs=$(counter "$id" revisions)
    mkdir -p "$CODER_ARCHIVE_DIR"
    cp "$LOG_DIR/$id-a$attempt.raw" \
       "$CODER_ARCHIVE_DIR/$FROZEN_V.$id.$coder_revs.$attempt.raw" || true
    cp "$LOG_DIR/$id-a$attempt.log" \
       "$CODER_ARCHIVE_DIR/$FROZEN_V.$id.$coder_revs.$attempt.log" || true
    cp "$LOG_DIR/$id-a$attempt.prompt" \
       "$CODER_ARCHIVE_DIR/$FROZEN_V.$id.$coder_revs.$attempt.prompt" || true
    cp "$LOG_DIR/$id-a$attempt.meta" \
       "$CODER_ARCHIVE_DIR/$FROZEN_V.$id.$coder_revs.$attempt.meta" || true
  }
  # D-207: the coder's sanctioned report that the brief cannot be done as
  # written. The reply must be that one line and nothing else; it never
  # touches the file and goes straight to the EM consult (task loop).
  local spec_report
  spec_report=$(python3 - "$LOG_DIR/$id-a$attempt.raw" <<'PYSPEC'
import re
import sys

LINE = re.compile(r"\s*=== SPEC PROBLEM: (.+?) ===\s*")
lines = [ln for ln in open(sys.argv[1]).read().splitlines() if ln.strip()]
if any(LINE.fullmatch(ln) for ln in lines):
    if len(lines) != 1:
        print("MIXED")
    else:
        print(LINE.fullmatch(lines[0]).group(1).strip()[:500] or "MIXED")
PYSPEC
)
  if [ "$spec_report" = "MIXED" ]; then
    CODER_EVIDENCE="reply mixed a SPEC PROBLEM report with other content — send the report line alone, or the change alone"
    CODER_CATCH="coder-reply-format"
    write_state phase ""
    return 1
  elif [ -n "$spec_report" ]; then
    CODER_EVIDENCE="coder reported a spec problem: $spec_report"
    CODER_CATCH="coder-spec-report"
    CODER_SPEC_REPORT=1
    write_state phase ""
    return 1
  fi
  if [ -n "$existing" ]; then
    # D-59 edit-block path: fail-closed applier; target untouched on any error
    local apply=("$file" "$LOG_DIR/$id-a$attempt.raw")
    ! new_this_milestone "$file" || apply+=(--new-this-milestone)
    if ! CODER_EVIDENCE=$(python3 "$PLANE_DIR/scripts/apply-edit-blocks.py" "${apply[@]}" 2>&1); then
      CODER_CATCH="apply-edit-blocks"
      write_state phase ""
      return 1
    fi
  elif ! CODER_EVIDENCE=$(python3 - "$file" "$LOG_DIR/$id-a$attempt.raw" "$LOG_DIR/$id-a$attempt.log" "$PLANE_DIR/scripts" 2>&1 <<'PYEOF'
import re, sys
path, raw_path, log_path = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, sys.argv[4])
from source_paths import write_source
text = open(raw_path).read()
m = re.search(r"^=== FILE: (.+?) ===\n(.*)\n=== END FILE ===$", text, re.M | re.S)
if not m:
    # Tolerant pass (testchat M7): a local coder glued the opening sentinel to
    # the tail of its own prose ('- "hello === FILE: ... ===') and a complete,
    # well-formed file followed. Accept an opening sentinel anywhere on a line
    # — the distinctive token cannot occur in generated file content by
    # accident without the closing pair also parsing. Content rules unchanged.
    m = re.search(r"=== FILE: (.+?) ===\n(.*)\n=== END FILE ===$", text, re.M | re.S)
    if m:
        print("warning: opening sentinel was mid-line — accepted by tolerant pass", file=sys.stderr)
if not m:
    # Missing closing sentinel (testchat M7 T3: the coder writes the whole
    # file then stops at end-of-code without '=== END FILE ==='). Accept an
    # EOF-terminated block ONLY when llm-call's log proves the model stopped
    # naturally (finish_reason=stop) — a 'length' stop means real truncation
    # and must stay a failure. Never guess completeness from the content.
    try:
        log = open(log_path).read()
    except OSError:
        log = ""
    if "finish_reason=stop" in log:
        m = re.search(r"=== FILE: (.+?) ===\n(.*)\Z", text, re.S)
        if m:
            print("warning: no closing sentinel — accepted EOF-terminated block "
                  "(finish_reason=stop proves natural completion)", file=sys.stderr)
if not m:
    sys.exit("coder reply had no '=== FILE: ... ===' block")
got_path, content = m.group(1).strip(), m.group(2)
if got_path != path:
    sys.exit(f"coder wrote to '{got_path}', task named '{path}'")
if not content.strip():
    sys.exit("coder reply block was empty")
try:
    write_source(path, content)
except (OSError, ValueError) as exc:
    sys.exit(f"unsafe coder destination: {exc}")
PYEOF
  ); then
    CODER_CATCH="coder-reply-format"
    write_state phase ""
    CODER_EVIDENCE="$CODER_EVIDENCE"
    return 1
  fi
  # D-68 swallowed-error gate, both apply modes: a silent error swallow is a
  # task failure (strike + retry brief), not a hard halt — the finding names
  # the line and the fix (handle it, or justify the swallow in a comment).
  if ! SWALLOW_FINDINGS=$(python3 "$PLANE_DIR/scripts/check-swallowed-errors.py" "$file" 2>&1); then
    CODER_EVIDENCE="swallowed-error gate (D-68): $SWALLOW_FINDINGS"
    CODER_CATCH="check-swallowed-errors"
    # Reset the file to HEAD — apply-edit-blocks (or create-mode write)
    # succeeded before D-68 rejected the result, so the working tree
    # carries the failed attempt. Without this, a downstream EM consult
    # runs phase-gate.sh em against a dirty non-tasks/ file and gets
    # mis-blamed for the coder's diff (testchat M25 T7 hit this).
    if git ls-files --error-unmatch "$file" >/dev/null 2>&1; then
      git checkout HEAD -- "$file"
    else
      rm -f "$file"
    fi
    write_state phase ""
    return 1
  fi
  # Explicit die: run_coder always runs inside an if-condition, where set -e
  # is suppressed for the whole function body — without this the gate's exit
  # code was silently discarded and the task committed anyway (same class as
  # em_call's D-71 fix). Violation = hard halt (D-15/D-22), never a strike.
  bash "$PLANE_DIR/scripts/phase-gate.sh" task "$phase_start" "$file" \
    || { record_catch phase-gate
         die "task lane/integrity gate failed ($file) — hard halt (D-15/D-22)"; }
  write_state phase ""
  write_state task_target ""
  return 0
}

# run_tests [nodeid...] — full frozen suite when no args.
# Sets TESTS_RC (0 pass · 1 fail · 3 no verdict), FAILING (ids, |-joined) and
# FAIL_DETAIL (D-73: crash message / longrepr tail per failure, bounded — the
# report always carried this text; only the node-ids ever reached the evidence
# string, and an EM diagnosing from bare ids misdiagnosed twice in the
# 2026-07-16 drill).
# RUN_TESTS_TYPES_ONLY=1 stops after the type check (see types_only).
# RUN_TESTS_AFTER_TYPES=1 runs the tests even when the type check is red, and
# reports both (D-323).
run_tests() {
  if [ "${RUN_TESTS_TYPES_ONLY:-0}" != 1 ]; then
    LAST_PYTEST_RC=-1
    if [ -n "${READINESS_KEY:-}" ]; then READINESS_TRIES=$((READINESS_TRIES + 1)); fi
    local prepare_out
    if ! prepare_out=$(python3 "$PLANE_DIR/scripts/test-verdict.py" prepare); then
      die "unsafe pytest cache — $prepare_out"
    fi
    mark "tests start ($# node-id(s); 0 = full suite)"
  fi
  local test_args=("$@")
  [ "${#test_args[@]}" -gt 0 ] || test_args=(tests/)
  # A sandbox launch/build/timeout failure may produce no report. Remove the
  # prior invocation's report first so that failure cannot replay a stale green
  # verdict; a missing new report is classified NO_REPORT below.
  # test-verdict.py prepare removed the old report without following links.
  # Type gate (D-129): mypy was CI-only (post-M29 "a gate that lives only in
  # CI does not exist until a remote does" — testchat shipped 40 spec versions
  # with its type gate dark and went red on first push). Every acceptance
  # type-checks first; a type error fails the verdict with its own
  # classification, never NO_REPORT. --cache-dir=/tmp: the repo mount is
  # read-only and mypy insists on writing its cache. Fail-closed: a missing
  # mypy in the sandbox stack is a hard halt (the next line's `|| true` must
  # not swallow a non-mypy exit — mypy failure rc≠0 short-circuits below).
  #
  # Scoped per-change (audit 2026-08-11 item 2): the whole-tree `src/` check
  # let a type error in a file the task never touched block its verdict. A
  # targeted task acceptance checks the current task file when the shell sets
  # MYPY_TASK_FILE (one path per line for a group of rechecks, D-280); mypy follows imports, so errors in its dependency closure
  # still surface, while a later DAG task's not-yet-edited file cannot block
  # the current task. Other targeted verdict runs check the active delta's
  # changed source files. The full-suite regression check (no
  # node-ids) keeps the whole-tree `src/` check (fail-closed default). A
  # targeted run whose active delta changed no src/*.py has nothing new to
  # type-check: the gate is skipped (mypy:none) instead of paying whole-app
  # mypy (review 2026-08-13 P2). Unknown delta state (unset/empty
  # ACTIVE_DELTA_FILES) still falls back to the whole tree — absence of
  # state reads as unknown, never as nothing-to-do. The FAILING label names
  # the checked set.
  MYPY_OUT=""
  MYPY_RC=0
  local types_failing="" types_detail=""
  # Extracted on its own (selftest harnesses) the lane may be unset: src/.
  [ "${BUILD_DIRS+set}" = set ] || BUILD_DIRS=("src/")
  local mypy_targets=() _bd _in_lane _mt no_types=0
  if [ "$#" -gt 0 ] && [ -n "${MYPY_TASK_FILE:-}" ]; then
    while IFS= read -r _mt; do
      _in_lane=0
      for _bd in "${BUILD_DIRS[@]}"; do
        case "$_mt" in "${_bd%/}"/*.py) _in_lane=1 ;; esac
      done
      [ "$_in_lane" = 1 ] || die "invalid task-scoped mypy target: $_mt"
      [ -f "$_mt" ] || die "task-scoped mypy target missing: $_mt"
      mypy_targets+=("$_mt")
    done <<< "$MYPY_TASK_FILE"
  elif [ "$#" -gt 0 ] && [ "${MYPY_TASK_FILE+set}" = set ]; then
    no_types=1   # D-305: set but empty — no Python file is under acceptance
  elif [ "$#" -gt 0 ] && [ "${ACTIVE_DELTA_FILES+set}" = "set" ] \
     && [ "${#ACTIVE_DELTA_FILES[@]}" -gt 0 ]; then
    while IFS= read -r _mf; do
      [ -n "$_mf" ] && mypy_targets+=("$_mf")
    done < <(SWBP_BUILD_DIRS="${BUILD_DIRS[*]}" python3 - "${ACTIVE_DELTA_FILES[@]}" <<'PYSCOPE'
import json, os, sys
from pathlib import Path
lanes = tuple(d.rstrip("/") + "/" for d in os.environ["SWBP_BUILD_DIRS"].split())
seen = []
for p in sys.argv[1:]:
    try:
        d = json.loads(Path(p).read_text())
    except (OSError, ValueError):
        continue
    for f in d.get("changed_files", []):
        if (f.startswith(lanes) and f.endswith(".py")
                and Path(f).exists() and f not in seen):
            seen.append(f)
print("\n".join(seen))
PYSCOPE
)
  fi
  local mypy_label
  if [ "$no_types" = 1 ]; then
    mypy_label="mypy:none"
  elif [ "${#mypy_targets[@]}" -gt 0 ]; then
    mypy_label="mypy:$(IFS=,; printf '%s' "${mypy_targets[*]}")"
  elif [ "$#" -eq 0 ] || [ "${ACTIVE_DELTA_FILES+set}" != "set" ] \
     || [ "${#ACTIVE_DELTA_FILES[@]}" -eq 0 ]; then
    mypy_targets=("${BUILD_DIRS[@]}")
    mypy_label="mypy:$(IFS=,; printf '%s' "${BUILD_DIRS[*]%/}")"
  else
    mypy_label="mypy:none"
  fi
  local mypy_fingerprint="" mypy_green_dir mypy_green_marker=""
  if [ "$mypy_label" != "mypy:none" ]; then
    # D-142: a green type verdict is reusable only for byte-identical typing
    # inputs.  Hash the exact target set, every Python source mypy may follow,
    # and the config/dependency/sandbox inputs that determine its environment.
    # The cache lives in ephemeral pipeline state and stores successes only:
    # unknown/failing checks always execute and any relevant edit selects a
    # new marker rather than trusting stale green state.
    mypy_fingerprint=$(SWBP_FP_SANDBOX="$PLANE_DIR/scripts/sandbox-run.sh" SWBP_BUILD_DIRS="${BUILD_DIRS[*]}" \
      python3 - "${mypy_targets[@]}" <<'PYMYPYHASH'
import hashlib
import os
import sys
from pathlib import Path

digest = hashlib.sha256()


def add(label: str, data: bytes) -> None:
    digest.update(label.encode())
    digest.update(b"\0")
    digest.update(data)
    digest.update(b"\0")


for target in sys.argv[1:]:
    add("target", target.encode())

# D-292: the app's own source folders; an adopted app has no src/.
inputs = {path for lane in os.environ["SWBP_BUILD_DIRS"].split() for path in Path(lane).rglob("*.py*")
          if path.suffix in (".py", ".pyi") and path.is_file()}
for name in (
    ".mypy.ini", "mypy.ini", "pyproject.toml", "setup.cfg", "tox.ini",
    "requirements.txt", "requirements-dev.txt", "requirements.lock",
    "uv.lock", "poetry.lock", "Pipfile", "Pipfile.lock", "Containerfile",
):
    path = Path(name)
    if path.is_file():
        inputs.add(path)
# The sandbox helper is a typing-environment input, but it lives outside the
# workdir: the quoted heredoc cannot expand $PLANE_DIR, so the path arrives
# via the environment (a missing var fails the fingerprint, never skips it).
sandbox = Path(os.environ["SWBP_FP_SANDBOX"])
if sandbox.is_file():
    inputs.add(sandbox)
# D-222: with no app Containerfile the image is built from the plane's
# canonical recipe beside the helper, so that recipe is an input too.
recipe = sandbox.parent.parent / "Containerfile"
if recipe.is_file():
    inputs.add(recipe)
for pattern in ("requirements*.txt", "requirements*.lock"):
    inputs.update(path for path in Path(".").glob(pattern) if path.is_file())

for path in sorted(inputs, key=lambda item: item.as_posix()):
    add(path.as_posix(), path.read_bytes())
for name in ("MYPYPATH", "MYPY_CONFIG_FILE"):
    add(f"env:{name}", os.environ.get(name, "").encode())
print(digest.hexdigest())
PYMYPYHASH
    ) || die "could not fingerprint mypy inputs — refusing stale-cache risk"
    mypy_green_dir="${STATE_DIR:-.pipeline-state}/mypy-green"
    mypy_green_marker="$mypy_green_dir/$mypy_fingerprint"
    if [ -f "$mypy_green_marker" ]; then
      mark "mypy gate cached green ($mypy_label)"
    else
      MYPY_OUT=$("$PLANE_DIR/scripts/sandbox-run.sh" -- mypy --explicit-package-bases \
        --cache-dir=/tmp/mypy-cache "${mypy_targets[@]}" 2>&1) || MYPY_RC=$?
    fi
  fi
  # D-299: mypy itself exits 0 to 2. From 125 up it never ran, or was cut off.
  # A types-only check returns red instead: it runs beside a verdict that must
  # not be lost.
  if [ "$MYPY_RC" -ge 125 ] && [ "${RUN_TESTS_TYPES_ONLY:-0}" != 1 ]; then
    container_stop "the type check (exit $MYPY_RC)" "$MYPY_OUT"
  fi
  if [ "$MYPY_RC" -ne 0 ]; then
    mark "mypy gate FAILED (rc=$MYPY_RC)"
    FAILING="$mypy_label"
    FAIL_DETAIL="$(printf '%s' "$MYPY_OUT" | grep -E '^[^ :]+:[0-9]+:.*error|^error' | head -c 900 | tr '\n' ' ')" \
      || true
    [ -n "$FAIL_DETAIL" ] || FAIL_DETAIL="mypy exited $MYPY_RC — see run output"
    TESTS_RC=1
    if [ "${RUN_TESTS_AFTER_TYPES:-0}" != 1 ] || [ "${RUN_TESTS_TYPES_ONLY:-0}" = 1 ]; then
      return 0
    fi
    types_failing="$FAILING"
    types_detail="$FAIL_DETAIL"
  elif [ -n "$mypy_green_marker" ] && [ ! -f "$mypy_green_marker" ]; then
    mkdir -p "$mypy_green_dir"
    local mypy_green_tmp="$mypy_green_marker.tmp.$$"
    printf 'green\n' > "$mypy_green_tmp"
    mv "$mypy_green_tmp" "$mypy_green_marker"
  fi
  if [ "${RUN_TESTS_TYPES_ONLY:-0}" = 1 ]; then TESTS_RC=0; return 0; fi
  local pytest_rc=0
  # D-229: per-task acceptance sets RUN_TESTS_MAXFAIL (others leave it
  # unset), so a red task run stops after that many failures instead of
  # waiting out every browser timeout (everything v26: app.js crashed at
  # load and 49 Playwright tests ran to their 30s timeouts, 14+ minutes).
  # test-verdict.py reads the same cap to accept the shortened red report.
  local maxfail_args=() maxfail="${RUN_TESTS_MAXFAIL:-0}"
  case "$maxfail" in ''|*[!0-9]*) die "RUN_TESTS_MAXFAIL must be a non-negative integer, got '$maxfail'" ;; esac
  [ "$maxfail" -gt 0 ] && maxfail_args=(--maxfail="$maxfail")
  local test_workers="${SWBP_TEST_WORKERS:-9}"
  case "$test_workers" in [1-9]) ;; *) die "SWBP_TEST_WORKERS must be a positive integer from 1 to 9, got '$test_workers'" ;; esac
  # D-232: -p swbp_page_errors records browser page/console errors per test
  # (observer only; mounted read-only by sandbox-run.sh).
  # D-278: -p swbp_hung_test stops the run at a hung test and names it.
  # D-324: -p swbp_compare shows both values of a failed comparison.
  local pytest_err=""
  if [ "${RUN_TESTS_INITIAL_FULL_VERDICT:-0}" = "1" ] \
     && [ "$test_workers" -gt 1 ] \
     && [ "${RUN_TESTS_TYPES_ONLY:-0}" != "1" ] \
     && [ "$maxfail" -eq 0 ] \
     && [ "${#test_args[@]}" -eq 1 ] && [ "${test_args[0]}" = "tests/" ]; then
    mark "tests parallel initial full verdict (workers=$test_workers)"
    pytest_err=$(python3 "$PLANE_DIR/scripts/parallel-tests.py" --plane "$PLANE_DIR" --workers "$test_workers" 2>&1 >/dev/null) || pytest_rc=$?
  else
    pytest_err=$("$PLANE_DIR/scripts/sandbox-run.sh" --rw .cache -- pytest -p no:cacheprovider -p swbp_page_errors -p swbp_hung_test -p swbp_compare --rootdir=. --json-report \
      --json-report-file=.cache/test-report.json ${maxfail_args[@]+"${maxfail_args[@]}"} "${test_args[@]}" 2>&1 >/dev/null) || pytest_rc=$?
  fi
  LAST_PYTEST_RC=$pytest_rc
  # D-299: pytest itself exits 0 to 5; these three mean it never started. 137
  # (killed: time or memory) may be the generated code, so it stays "no verdict".
  case "$pytest_rc" in 125|126|127) container_stop "the tests (exit $pytest_rc)" "$pytest_err" ;; esac
  local out
  if out=$(SWBP_MAXFAIL="$maxfail" python3 "$PLANE_DIR/scripts/test-verdict.py" "$pytest_rc" "${test_args[@]}"); then
    TESTS_RC=0; FAILING=""; FAIL_DETAIL=""
  else
    TESTS_RC=$?
    FAILING="${out%%$'\n'*}"
    FAIL_DETAIL=""
    [[ "$out" == *$'\n'* ]] && FAIL_DETAIL="${out#*$'\n'}"
  fi
  # D-323: the type error stays first; red tests are added to it. Without a
  # test verdict the type error is the whole report.
  if [ -n "$types_failing" ]; then
    if [ "$TESTS_RC" -eq 1 ]; then
      FAIL_DETAIL="$types_detail Tests failing too: $FAILING${FAIL_DETAIL:+ — $FAIL_DETAIL}"
      FAILING="$types_failing|$FAILING"
    else
      FAILING="$types_failing"
      FAIL_DETAIL="$types_detail"
    fi
    TESTS_RC=1
  fi
  mark "tests done (rc=$TESTS_RC)"
}
# types_only [nodeid...] — only the type check run_tests would start with. The
# verdict variables and the last test report stay as they are.
types_only() {
  local TESTS_RC=0 FAILING="" FAIL_DETAIL=""
  RUN_TESTS_TYPES_ONLY=1 run_tests "$@"
  [ "$TESTS_RC" -eq 0 ] || echo "  type check failed: $FAILING — $FAIL_DETAIL"
  return "$TESTS_RC"
}

# --- Plan phase: EM emits/revises, validator gates, bounded retries ----------
# plan_revisions_used is defined with the state helpers (top of file): the
# EXIT trap consumes it on early preflight failures too.

# Subtree re-plan (proportionality Fix A): on a re-freeze, the EM re-plans
# ONLY what the delta invalidated. The prior VALIDATED plan is carried
# forward verbatim by the shell; the EM emits tasks only for the affected
# files (plus genuinely new inventory files); the merge is mechanical
# (validate-plan.py --merge-subtree, id discipline rejected-not-repaired);
# and the EXISTING full validate() runs unchanged on the merged artifact —
# the D-64 bijection is a property of the validated artifact, not of who
# authored which part. Plan cost follows delta size instead of inventory
# size (testchat M31: 282s = 68% of the run re-emitting a 19,572-char plan
# for a 3-task delta), and a subtree revision fits the mtplx 32k window
# that a full-plan revision overflows. Greenfield, malformed prior plans,
# inventory removals, missing intermediate deltas, and mappings that cannot
# land on subtree tasks all fall back to full emission — the scope
# computation refuses them, loudly (Rule 4).
plan_subtree_prepare() {
  SUBTREE_MODE=0
  SUBTREE_ATTEMPTS=0
  local prior_v v deltas=()
  [ -f tasks/plan.json ] || return 0
  prior_v=$(python3 -c 'import json;v=json.load(open("tasks/plan.json")).get("erd_version");print(v if isinstance(v,int) else "")' 2>/dev/null) || return 0
  { [ -n "$prior_v" ] && [ "$prior_v" -ge 1 ] && [ "$prior_v" -lt "$FROZEN_V" ]; } || return 0
  for v in $(seq $((prior_v + 1)) "$FROZEN_V"); do
    if [ ! -f "$APPROVED/DELTA-v$v.json" ]; then
      echo "subtree re-plan unavailable: $APPROVED/DELTA-v$v.json missing — full emission"
      return 0
    fi
    deltas+=("$APPROVED/DELTA-v$v.json")
  done
  cp tasks/plan.json "$STATE_DIR/plan-prior.json"
  if ! python3 "$PLANE_DIR/scripts/validate-plan.py" --subtree-scope "$STATE_DIR/plan-prior.json" "${deltas[@]}" \
       > "$STATE_DIR/subtree-scope.json" 2> "$STATE_DIR/subtree-scope.err"; then
    echo "subtree re-plan unavailable ($(tr '\n' ' ' < "$STATE_DIR/subtree-scope.err")) — full emission"
    rm -f "$STATE_DIR/plan-prior.json" "$STATE_DIR/subtree-scope.json" "$STATE_DIR/subtree-scope.err"
    return 0
  fi
  rm -f "$STATE_DIR/subtree-scope.err" tasks/plan-subtree.json
  python3 -c "import json;print(json.dumps(json.load(open('$STATE_DIR/subtree-scope.json'))['carried'], indent=1))" \
    > "$STATE_DIR/carried-summary.json"
  SUBTREE_MODE=1
  echo "subtree re-plan armed: spec v$prior_v -> v$FROZEN_V ($(python3 -c "
import json
s = json.load(open('$STATE_DIR/subtree-scope.json'))
print(f\"{len(s['reemit'])} re-plan + {len(s['new_files'])} new file(s), {len(s['map_nodeids'])} node-id(s) to map, {len(s['carried'])} carried\")"))"
}

ensure_plan() {
  local verrs revs subtree_feedback="" PLAN_MECHANICAL=0
  local scope_instruction=""
  plan_subtree_prepare
  # D-130: the full-emission EM call ships the milestone-sliced node-id
  # set, not the raw file-granular changed_tests union. The slice is
  # produced once by validate-plan.py (--milestone-scope) — the exact
  # same producer the subtree path uses for map_ids — so the milestone's
  # scope cannot diverge between the two surfaces (audit 2026-08-08 v87:
  # a 2-line diff staged 58 ids, only 6 pinned; the EM saw 58). Greenfield
  # runs with no active delta range fall back to the whole test-nodeids
  # file; the EM keeps its safe-omit rule either way. Pinned node-ids ride
  # the slice for a pinned freeze, so nothing mapped can be missing from
  # the shipped set — and the D-124 completeness repair (a testid pinned
  # to any file the delta staged rides even if refreeze_delta's
  # changed_tests dropped it) lives inside the producer.
  NODEIDS_SCOPE=""
  if [ "${ACTIVE_DELTA_FILES+set}" = "set" ] && [ "${#ACTIVE_DELTA_FILES[@]}" -gt 0 ]; then
    NODEIDS_SCOPE="$STATE_DIR/nodeids-scope.txt"
    scope_instruction="The test-nodeids block is the required frozen milestone scope. Map every listed node-id."
    python3 "$PLANE_DIR/scripts/validate-plan.py" --milestone-scope "${ACTIVE_DELTA_FILES[@]}" \
      > "$NODEIDS_SCOPE"
  fi
  while :; do
    # Closure auto-repair (D-64/import/route): a best-effort PRE-PASS that adds
    # the depends_on edges the closure checks would otherwise reject on (only
    # when acyclic). Monotone and bounded — validate() runs next and is the
    # authority, so this can only turn a rejectable plan into a passing one it
    # was one edge away from, never mask a real defect. Prints each edge added.
    # D-275: first put back approved wording the EM changed. A committed plan
    # was accepted as it stands; rewording it would reopen finished tasks.
    [ -f tasks/plan.json ] && [ -n "$(git status --porcelain -- tasks/plan.json)" ] && python3 "$PLANE_DIR/scripts/validate-plan.py" --repair-briefs tasks/plan.json || true
    [ -f tasks/plan.json ] && python3 "$PLANE_DIR/scripts/validate-plan.py" --repair-closures tasks/plan.json || true
    [ -f tasks/plan.json ] && python3 "$PLANE_DIR/scripts/validate-plan.py" --repair-contracts tasks/plan.json || true
    if [ -f tasks/plan.json ] && verrs=$(python3 "$PLANE_DIR/scripts/validate-plan.py" 2>&1); then
      echo "plan ok (v$(python3 -c 'import json;print(json.load(open("tasks/plan.json"))["version"])'))"
      if [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -d "$LAST_ARCHIVE_ENTRY" ]; then
        printf 'plan_gate=ok\n' >> "$LAST_ARCHIVE_ENTRY/meta.txt"
      fi
      rm -f "$STATE_DIR/plan-prior.json" "$STATE_DIR/subtree-scope.json" \
        "$STATE_DIR/carried-summary.json" tasks/plan-subtree.json
      if [ -z "$(git status --porcelain -- tasks/plan.json 2>/dev/null)" ]; then
        echo "plan unchanged — no [plan] commit needed"
      else
        # T7 M1 (D-174): broker commit — author is the observed EM model,
        # trailers bind the archived prompt/reply bytes by sha256. B3 runs
        # (mechanical plan, no EM call) have no archive entry: the broker
        # omits the hash trailers when the files are absent.
        # T7 M2 (D-184): Swbp-Call-Id from the sidecar (the provider's own
        # receipt, never fabricated) + durable evidence committed atomically
        # (entry: plan-<emit>, the EM emit number that produced this plan).
        if [ "${PLAN_MECHANICAL:-0}" = "1" ]; then
          # D-257: carried and one-file merges share B3 attribution.
          # A B3 plan is transcribed by the shell from the frozen TPM
          # ERD-DELTA — no model wrote it, so it is committed as `pipeline`
          # with no evidence entry. Committing it as `em` declared an
          # evidence capture that cannot exist, and the M2b fail-closed
          # capture rule (criterion 3) refused the commit (vortex v37,
          # 2026-09-23: B3 plan valid first time, run halted at [plan]).
          swbp_commit pipeline "[plan] constructed mechanically, validated against spec v$FROZEN_V" tasks/plan.json
        else
        SWBP_PROV_MODEL="$(sed -n 's/^model=//p' "$LOG_DIR/em-last.meta" 2>/dev/null | head -1)" \
        SWBP_PROV_CALL_ID="$(sed -n 's/^call_id=//p' "$LOG_DIR/em-last.meta" 2>/dev/null | head -1)" \
        SWBP_PROV_META_FILE="$LOG_DIR/em-last.meta" \
        SWBP_PROV_ENTRY="plan-$(( $(plan_revisions_used) + 1 ))" \
        SWBP_PROV_PROMPT_FILE="${LAST_ARCHIVE_ENTRY:-}/prompt.txt" \
        SWBP_PROV_REPLY_FILE="${LAST_ARCHIVE_ENTRY:-}/reply.json" \
          swbp_commit em "[plan] validated against spec v$FROZEN_V" tasks/plan.json
        fi
      fi
      return 0
    fi
    verrs=$(python3 "$PLANE_DIR/scripts/validate-plan.py" 2>&1 || true)
    # D-207: a rejection of a plan the EM emitted in this run is a catch (a
    # stale prior plan failing on the first pass is not).
    [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -f tasks/plan.json ] && record_catch validate-plan
    if [ -n "$subtree_feedback" ]; then
      # a rejected merge is the actionable feedback; the on-disk plan is
      # still the stale prior, whose errors would only mislead the EM
      verrs="$subtree_feedback"
      subtree_feedback=""
    fi
    # Phase 4 re-check instrument (2026-08-06): identical plan-gate rejection
    # across consecutive revisions — hash the feedback string; equal hash =
    # the EM was handed the same rejection again. Model-free, deterministic;
    # lands in the durable .measurement counter log, which survives the
    # success teardown that wipes .pipeline-state. Phase 4 closed as
    # evidence-ruled-out on archive replay; this is the live post-Phase-5
    # population for the re-check.
    local fb_hash prior_hash
    fb_hash=$(printf '%s' "$verrs" | shasum -a 256 | cut -c1-16)
    prior_hash=$(read_state plan-feedback-hash)
    write_state plan-feedback-hash "$fb_hash"
    if [ -n "$prior_hash" ] && [ "$prior_hash" = "$fb_hash" ]; then
      meas "identical_retry"
    fi
    if [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -d "$LAST_ARCHIVE_ENTRY" ]; then
      printf 'plan_gate=rejected\nplan_gate_errors=%s\n' \
        "$(printf '%s' "$verrs" | tr '\n' ' ')" >> "$LAST_ARCHIVE_ENTRY/meta.txt"
    fi
    revs=$(plan_revisions_used)
    [ "$revs" -lt "$MAX_PLAN_REVISIONS" ] || {
      echo "$verrs"
      # D-227: both halts below exit (finalize_batch on a spec defect, die on
      # the actor path), so the tree is cleaned here, before either can run.
      # Nothing below reads the rejected plan: the SPEC-DEFECT bundle carries
      # $verrs and the audit, not tasks/plan.json.
      set_aside_rejected_plan
      # --- D-79: audit the puzzle before blaming the solver ------------------
      # Exhausting the plan budget is as much evidence about the SPEC as about
      # the EM: testchat M28 saw two different EM models fail identically at
      # this gate because v51/v52 were unimplementable by ANY EM — and the
      # ladder, which only knows how to escalate the ACTOR, burned ~75 minutes
      # of model swaps and a seat escalation against an impossible spec. Before
      # halting toward the actor path, re-run the D-78 satisfiability audit on
      # the frozen spec against the current tree (old={} form: everything
      # already registered/on disk passes; what remains must be buildable by
      # the inventory). If the spec is the defect, route straight to the TPM
      # bundle — no further EM strikes, no model swaps.
      local audit
      if ! audit=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --spec-preflight /dev/null "$APPROVED/contracts.json" 2>&1); then
        echo ""
        echo "SPEC DEFECT (D-79): the frozen spec is unimplementable — the plan"
        echo "gate would reject EVERY decomposition. Swapping or escalating the"
        echo "EM cannot fix this; the delta below belongs to the TPM."
        echo "$audit"
        meas "spec_defect"
        package_escalation "spec-defect" "SPEC-DEFECT" "plan gate rejected $revs consecutive EM plans; last validator output:
$verrs

D-78/D-79 satisfiability audit of frozen spec v$FROZEN_V (mechanical, spec-only):
$audit" "-"
        finalize_batch
      fi
      FAULT_ROLE="em"
  die "plan invalid after $revs EM revisions — halting for the human (Rule 4).
  The D-79 spec audit found no unsatisfiable contract, so the spec is not
  provably at fault — the ladder's actor path (EM model quality, prompt, or a
  spec problem the audit cannot see) applies.
  If the halt's cause was fixed OUTSIDE the spec (e.g. a gate defect), the CEO
  may refresh the budget: rm .pipeline-state/plan_revisions*   — otherwise the
  fix belongs in a re-freeze, which refreshes it automatically."
    }
    # P2-1 (amends D-91): subtree mode is abandoned after the FIRST rejected
    # merge, not the second. revs and SUBTREE_ATTEMPTS increment in lockstep
    # (both written before the merge below), so the old >= 2 threshold could
    # only ever fire after the revision cap: at the default MAX_PLAN_REVISIONS
    # of 2, the budget die above always ran first and the fallback was dead
    # code. With >= 1 the next EM revision is a FULL-plan call — the EM sees
    # the whole inventory, and the rejections it earned are still appended.
    if [ "${SUBTREE_MODE:-0}" = "1" ] && [ "${SUBTREE_ATTEMPTS:-0}" -ge 1 ]; then
      SUBTREE_MODE=0
      echo "subtree re-plan abandoned after $SUBTREE_ATTEMPTS rejected merge(s) — full plan emission (the delta may need mapping beyond the affected subtree)"
    fi
    if [ "${SUBTREE_MODE:-0}" = "1" ] && \
       [ "$(python3 -c "import json;print(int(json.load(open('$STATE_DIR/subtree-scope.json'))['em_needed']))")" = "0" ]; then
      # docs-only / test-retirement delta: nothing to decompose, so nothing
      # for the EM to decide — merge the carried plan mechanically, consume
      # no plan-revision budget, and let the full gate judge the artifact.
      echo "=== delta needs no re-decomposition — carried plan merged mechanically (no EM call) ==="
      SUBTREE_MODE=0   # one shot; if the merged plan fails the gate, full emission takes over
      if python3 "$PLANE_DIR/scripts/validate-plan.py" --merge-subtree "$STATE_DIR/plan-prior.json" - "$STATE_DIR/subtree-scope.json"; then
        PLAN_MECHANICAL=1
      else
        echo "mechanical merge failed — falling back to full emission"
      fi
      continue
    fi
    # --- Cut 2: trivial one-file re-plan — construct mechanically, no EM ---
    # Fires when the delta re-plans exactly one existing file with no contract
    # changes across the delta range (--subtree-scope's trivial_construct).
    # The carried task's brief and contracts still describe what the file
    # does; the coder receives the file's current content anyway (D-59); the
    # only thing that shifts is which node-ids gate acceptance. If the new
    # tests demand behavior the carried brief doesn't cover, mapped tests go
    # red and the escalation ladder (D-70) summons the EM at its consult
    # rung — where its judgment is real, unlike the happy-path emission this
    # replaces. Consumes no plan-revision budget; on merge failure, falls
    # through to the EM subtree branch below (SUBTREE_MODE stays 1).
    if [ "${SUBTREE_MODE:-0}" = "1" ] && \
       [ "$(python3 -c "import json;print(int(json.load(open('$STATE_DIR/subtree-scope.json'))['trivial_construct']))")" = "1" ]; then
      echo "=== delta is one-file re-plan, no contract changes — subtree constructed mechanically (no EM call) ==="
      if python3 "$PLANE_DIR/scripts/validate-plan.py" --construct-one-file "$STATE_DIR/plan-prior.json" "$STATE_DIR/subtree-scope.json" "${ACTIVE_DELTA_FILES[@]}" > tasks/plan-subtree.json 2> "$LOG_DIR/construct-one-file.err" \
         && merge_out=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --merge-subtree "$STATE_DIR/plan-prior.json" tasks/plan-subtree.json "$STATE_DIR/subtree-scope.json" 2>&1); then
        echo "$merge_out"
        PLAN_MECHANICAL=1
        SUBTREE_MODE=0                  # merged plan will validate on next loop iter
        continue
      else
        echo "mechanical construction rejected — falling through to EM subtree emission"
        [ -s "$LOG_DIR/construct-one-file.err" ] && sed 's/^/  /' "$LOG_DIR/construct-one-file.err"
        [ -n "${merge_out:-}" ] && printf '%s\n' "$merge_out" | sed 's/^/  /'
        rm -f tasks/plan-subtree.json "$LOG_DIR/construct-one-file.err"
        # Fall through with SUBTREE_MODE=1 so the EM branch below fires.
      fi
    fi
    # --- B3: mechanical plan synthesis — the TPM-authored briefs fast path ---
    # When ERD-DELTA carries a verbatim coder brief for every inventory file,
    # a DAG statement, and an ownership pin for every milestone node-id, the
    # plan is fully determined and the EM's full emission is redundant — the
    # plan is transcribed, never judged. Fires once per run (the producer is
    # deterministic, so a retry after its own gate rejection is pointless —
    # but the synthesized draft then feeds the EM's revision loop as
    # plan-being-revised, which gives the EM a concrete draft to fix instead
    # of a blank slate). If the TPM materials are incomplete the command
    # refuses (exit 1, reasons on stderr) and the EM emission continues
    # below — the EM is exception-only in the mechanical lane.
    if [ -z "${synthesis_tried:-}" ] \
       && [ "${ACTIVE_DELTA_FILES+set}" = "set" ] && [ "${#ACTIVE_DELTA_FILES[@]}" -gt 0 ]; then
      synthesis_tried=1
      # D-150: synthesize into a temp file, never straight into tasks/plan.json.
      # A refused synthesis must leave the prior plan intact (it feeds the EM's
      # revision loop as plan-being-revised) and its reason readable — the old
      # `> tasks/plan.json 2>&1` clobbered the plan with the error text AND made
      # synth_err capture nothing (both fds went to the file).
      synth_tmp="$STATE_DIR/synthesize-plan.$$"
      local synth_args=(--synthesize-plan)
      if [ "${SUBTREE_MODE:-0}" = "1" ]; then
        synth_args+=(--repair "$STATE_DIR/plan-prior.json" "$STATE_DIR/subtree-scope.json")
      fi
      local synth_rc=0
      python3 "$PLANE_DIR/scripts/validate-plan.py" "${synth_args[@]}" "${ACTIVE_DELTA_FILES[@]}" > "$synth_tmp" 2>&1 || synth_rc=$?
      if [ "$synth_rc" -eq 0 ]; then
        mv "$synth_tmp" tasks/plan.json
        PLAN_MECHANICAL=1  # no EM produced this plan: its commit carries no model evidence
        echo "=== B3: plan synthesized mechanically from the TPM's ERD-DELTA briefs/DAG/pins (no EM call); full gate judges it next ==="
        continue
      fi
      synth_err=$(cat "$synth_tmp" 2>/dev/null || true)
      rm -f "$synth_tmp"
      # D-261: an over-long verbatim brief is a spec defect for the TPM. The
      # EM fallback would paraphrase every brief to fit (Everything v92).
      if [ "$synth_rc" -eq 3 ]; then
        printf '%s\n' "$synth_err" >&2
        die "a TPM verbatim brief exceeds MAX_BRIEF_CHARS (D-261) — tighten or split it, mark a restated brief '(replaces)', and refreeze; EM planning was not attempted"
      fi
      echo "mechanical synthesis refused — falling back to EM planning (reason: $(printf '%s' "$synth_err" | tr '\n' ' '))"
    fi
    [ -z "${HIERARCHY:-}" ] || die "hierarchy needs a complete mechanical plan. Check the TPM DAG, briefs and test pins. ${verrs:-}"
    check_budget "plan revision $((revs + 1))"
    write_state plan_revisions $((revs + 1))
    if [ "${SUBTREE_MODE:-0}" = "1" ]; then
      SUBTREE_ATTEMPTS=$((${SUBTREE_ATTEMPTS:-0} + 1))
      local scope_files map_ids
      scope_files=$(python3 -c "
import json
s = json.load(open('$STATE_DIR/subtree-scope.json'))
parts = [f\"{r['file']} (keep id {r['keep_id']})\" for r in s['reemit']]
parts += [f'{f} (new file)' for f in s['new_files']]
print('; '.join(parts))")
      map_ids=$(python3 -c "import json;print(', '.join(json.load(open('$STATE_DIR/subtree-scope.json'))['map_nodeids']) or '(none)')")
      echo "=== EM: re-plan delta subtree (revision $((revs + 1))/$MAX_PLAN_REVISIONS, subtree attempt $SUBTREE_ATTEMPTS) ==="
      em_call tasks/plan-subtree.json "$PLANE_DIR/scripts/schemas/plan.schema.json" \
        "Delta re-plan. The validated plan for the previous spec version is carried forward by the shell; its tasks are immutable and keep their ids (see the carried-plan context: id, file, depends_on only — briefs omitted deliberately). ERD-DELTA is the authoritative current-change slice when present; follow its explicit supersessions over standing ERD prose. The spec has advanced; you re-plan ONLY the delta. $EM_TASK_KEYS $EM_CONTRACT_ID_RULE Valid contract ids (copy verbatim): $(contract_ids) Reply with ONLY a plan JSON matching the schema whose tasks array contains EXACTLY one task per file in this list and NO others: $scope_files. A task for a re-planned file MUST reuse the stated keep id; tasks for new files use fresh T-ids not present in the carried plan. depends_on may reference carried task ids. Map ONLY node-ids from this list, each to exactly one of your tasks: $map_ids. If a listed node-id is not exercised by any file you are planning, OMIT it — the shell routes carried coverage itself; do NOT emit a 'regression' key (the validator rejects it), NO status fields. Placement is gate-owned, never yours: a node-id pinned by contracts.json's test_mapping is auto-placed by the gate at the task owning its pinned file; a node-id from a Playwright-importing test file with no mapping entry is auto-placed at the DAG's final task (D-64) — map every node-id where natural and add NO depends_on edges for this. Every brief self-contained per BLUEPRINT.md Rule 8 (exact path, signatures, inputs/outputs, acceptance; constraints first) — the coder sees only the brief. For a re-planned EXISTING file the brief describes ONLY the change from current behavior (the coder gets the file content and emits anchored edits per D-59 — carried behavior is structurally untouched, so do NOT restate what the file already does; the plan gate rejects an existing-file brief that backticks a symbol the file already defines but the ERD-DELTA never names as changed — D-133); for a NEW file the brief describes the whole file (target under ~220 lines). Every contract id must already exist in contracts.json; when no registered id covers a file, use an empty contracts array and never invent one. Do NOT include a smoke_check field. Set erd_version to $FROZEN_V and version to any integer >= 1 — the shell renumbers the merged plan.${verrs:+ The previous attempt failed validation with these errors — fix all of them: $verrs}" \
        "standing:${STANDING_SUMMARY:-$APPROVED/ERD.md}" "ERD-delta:${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}" "contracts:${CONTRACTS_DELTA:-$APPROVED/contracts.json}" "carried-plan:$STATE_DIR/carried-summary.json" "subtree-being-revised:tasks/plan-subtree.json"
      if ! subtree_feedback=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --merge-subtree "$STATE_DIR/plan-prior.json" tasks/plan-subtree.json "$STATE_DIR/subtree-scope.json" 2>&1); then
        echo "$subtree_feedback"
        continue
      fi
      echo "$subtree_feedback"
      subtree_feedback=""
    else
      echo "=== EM: emit/revise plan (revision $((revs + 1))/$MAX_PLAN_REVISIONS) ==="
      em_call tasks/plan.json "$PLANE_DIR/scripts/schemas/plan.schema.json" \
        "Decompose the frozen ERD into atomic ONE-FILE tasks and reply with ONLY the plan as JSON matching the schema you were given — no prose, no markdown fence. $EM_TASK_KEYS $EM_CONTRACT_ID_RULE Valid contract ids (copy verbatim): $(contract_ids) ERD-DELTA active packet is the authoritative current-change slice; it includes every skipped freeze since the last successful milestone. ${scope_instruction:-} Requirements: exactly one task per file in this exact active inventory and no others: ${ACTIVE_INVENTORY_DISPLAY:-contracts.json files array}. Every test node-id in test-nodeids that exercises an active-inventory file maps to exactly one task (the task after which it should pass, given its depends_on) — node-ids testing only carried-forward files are handled by the shell: do NOT map them and do NOT emit a 'regression' key (the validator rejects it); the full-suite fallback may contain carried tests; the frozen milestone scope requires every listed test. Placement is gate-owned, never yours: a node-id pinned by contracts.json's test_mapping is auto-placed by the gate at the task owning its pinned file; a node-id from a Playwright-importing test file with no mapping entry is auto-placed at the DAG's final task (D-64) — map every node-id where natural and add NO depends_on edges for this. Every task's contracts list uses ids that exist in contracts.json; when no registered id covers a file, use an empty contracts array and never invent one. Every brief self-contained per BLUEPRINT.md Rule 8 (exact path, signatures, inputs/outputs, acceptance) — the coder sees only the brief. For an EXISTING file (D-59 edit mode: the coder gets the file content and emits anchored SEARCH/REPLACE blocks; carried behavior is structurally untouched) the brief describes ONLY the change from current behavior — do NOT restate what the file already does (the plan gate rejects an existing-file brief that backticks a symbol the file already defines but the active ERD-delta packet never names as changed — restated carried behavior, D-133); for a NEW file the brief describes the whole file (target under ~220 lines). Do NOT include a smoke_check field — smoke checks are TPM-authored and live in contracts.json. Set erd_version to $FROZEN_V. Set the top-level version key to an integer >= 1 (1 for a fresh plan; bump it on every re-emit). NO status fields.${verrs:+ The previous plan failed validation with these errors — fix all of them: $verrs}" \
        "standing:${STANDING_SUMMARY:-$APPROVED/ERD.md}" "ERD-delta:${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}" "contracts:${CONTRACTS_DELTA:-$APPROVED/contracts.json}" "test-nodeids:${NODEIDS_SCOPE:-$APPROVED/test-nodeids}" "plan-being-revised:tasks/plan.json"
    fi
  done
}

# --- EM consult: schema-bound diagnosis (D-29, hardened D-71) ----------------
# $1 task-id (or DRIFT)  $2 evidence text  $3 the file, when tests or checks
# judged code the coder delivered. Sets DIAG_VERDICT, DIAG_FILE.
# D-71: the model's reply surface is verdict+reason(+revised_brief) only —
# task_id is the shell's own knowledge, stamped into the artifact below (the
# one production consult ever attempted died on an empty task_id echo,
# testchat M23). An invalid reply — unparseable JSON or failed validation —
# earns exactly ONE retry carrying the validator's errors, the same feedback
# loop that demonstrably fixes plans on the second emit (ensure_plan,
# testchat M6). A second invalid reply halts (Rule 4), as before.
consult_em() {
  local id="$1" evidence="$2" judged="${3:-}"
  rm -f tasks/diagnosis.json
  # D-116: context minimalism. A task consult is about ONE task: ship its
  # plan entry (and the failing test sources appended below), never the full
  # plan + standing ERD + contracts. DRIFT/SPEC-DEFECT consults judge the
  # whole decomposition, so they keep the full plan + contracts + delta.
  local task_entry=""
  if [ "$id" != "DRIFT" ] && [ "$id" != "SPEC-DEFECT" ]; then
    task_entry="$STATE_DIR/consult-task-$id.json"
    if ! python3 -c "
import json, sys
plan = json.load(open('tasks/plan.json'))
entry = next((t for t in plan.get('tasks', []) if t.get('id') == sys.argv[1]), None)
if entry is None:
    sys.exit(1)
# D-256: consult on the same frozen-version override the coder actually used.
from pathlib import Path
brief = Path(sys.argv[3]) / sys.argv[1]
stamp = brief.with_suffix('.spec_version')
if (sys.argv[4] and not brief.is_symlink() and not stamp.is_symlink()
        and brief.is_file() and stamp.is_file()
        and stamp.read_text().strip() == sys.argv[4] and brief.read_text().strip()):
    entry['brief'] = brief.read_text()
    entry['brief_source'] = 'EM revision already attempted without success'
json.dump(entry, open(sys.argv[2], 'w'), indent=2)
" "$id" "$task_entry" "$BRIEF_DIR" "${FROZEN_V:-}" 2>/dev/null; then
      task_entry=""
    fi
  fi
  local ctx=()
  if [ -n "$task_entry" ]; then
    ctx=("task-entry:$task_entry" "standing:${STANDING_SUMMARY:-$APPROVED/ERD.md}" "ERD-delta:${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}")
    # D-234: the entries of the tasks this one depends on, so the EM can
    # name an earlier task's brief as the cause (brief_task).
    local upstream="$STATE_DIR/consult-upstream-$id.json"
    if python3 -c "
import json, sys
tasks = json.load(open('tasks/plan.json')).get('tasks', [])
deps = {t['id']: t.get('depends_on', []) for t in tasks}
seen, stack = [], list(deps.get(sys.argv[1], []))
while stack:
    t = stack.pop()
    if t not in seen:
        seen.append(t)
        stack.extend(deps.get(t, []))
entries = [t for t in tasks if t['id'] in seen]
if not entries:
    sys.exit(1)
json.dump(entries, open(sys.argv[2], 'w'), indent=2)
" "$id" "$upstream" 2>/dev/null; then
      ctx+=("upstream-tasks:$upstream")
    fi
  else
    ctx=("plan:tasks/plan.json" "standing:${STANDING_SUMMARY:-$APPROVED/ERD.md}" "ERD-delta:${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}" "contracts:$APPROVED/contracts.json")
  fi
  # D-332: the code that failed. Without it the EM guessed what the coder
  # "likely" wrote and blamed the brief every time (testchat v165). Blame now
  # needs a line of this text; the validator looks it up.
  local work=""
  if [ -n "$judged" ]; then
    work="$STATE_DIR/consult-work-$id"
    python3 "$PLANE_DIR/scripts/code_surface.py" work "$judged" > "$work" \
      || die "cannot read what the coder wrote in $judged"
    if [ -s "$work" ]; then ctx+=("coder-work:$work"); else work=""; fi
    # The agreed data, as the coder's own prompt shows it (D-331).
    local shapes="$STATE_DIR/consult-shapes-$id"
    if [ -n "$task_entry" ] && declare -F shape_context >/dev/null; then
      shape_context "$judged" "$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("brief", ""))' "$task_entry")" > "$shapes" \
        || die "cannot read the data shapes for $judged"
      [ ! -s "$shapes" ] || ctx+=("agreed-data:$shapes")
    fi
  fi
  # D-116: a failing test contributes only the source of the functions the
  # evidence actually names, not the whole file (test_ui.py alone is 1133
  # lines). extract-test-functions.py pulls the named node-ids' functions plus
  # any module-level helpers they call; any failure (no node-ids in the
  # evidence, extraction error, empty output) falls back to the full file, so
  # the excerpt only ever shrinks context, never drops it.
  local f
  for f in $(printf '%s' "$evidence" | grep -oE 'tests/[A-Za-z0-9_/]+\.py' | sort -u || true); do
    local nids=() _nid
    while IFS= read -r _nid; do
      [ -n "$_nid" ] && nids+=("$_nid")
    done < <(printf '%s' "$evidence" \
      | grep -oE "${f}::[A-Za-z0-9_]+(\[[^]]*\])?" | sort -u || true)
    if [ "${#nids[@]}" -gt 0 ]; then
      local excerpt="$STATE_DIR/consult-excerpt-${id}-${f##*/}"
      if python3 "$PLANE_DIR/scripts/extract-test-functions.py" "$f" "${nids[@]}" \
           > "$excerpt" 2>/dev/null && [ -s "$excerpt" ]; then
        ctx+=("failing-test-excerpt:$excerpt")
        continue
      fi
    fi
    ctx+=("failing-test:$f")
  done
  local instr="Task consult. Task '$id' — $evidence. Decide ONE verdict. Read coder-work first when it is supplied: it is the code that failed (+ added, - removed, with line numbers). Find the line that causes the failure and copy it exactly into code_quote; say in reason what that line does and what the brief or test asks instead; only then choose. The verdicts: coder_error (the brief states what is needed, or the error is plain programming, and that line does not do it — the coder tries again with the same brief), brief_wrong (the brief leaves out or misstates something the coder could not know, so careful work would still fail — include a full revised_brief, Rule 8 discipline), decomposition_wrong (the task split/dependencies are wrong), contract_or_test_wrong (the frozen contract or test itself is wrong — your reason becomes the evidence a human carries to the TPM, so be specific: name the contract id or test node-id and what about it is wrong), transient_or_environmental (positive evidence identifies an external service, resource, timing, infrastructure, or non-reproducible condition and no brief/decomposition/spec defect; never use merely because the cause is uncertain — this halts for operator review with no automatic retry or re-probe), or insufficient_evidence (what you were given does not show the cause — a good answer, always better than a guess; say in reason what is missing). A code_quote that is not in coder-work is refused. Reply with ONLY the diagnosis JSON matching the schema you were given, shaped exactly like one of these examples: {\"code_quote\": \"total = price\", \"reason\": \"The line leaves out the tax, which the brief asks for.\", \"verdict\": \"coder_error\"} or {\"reason\": \"T2 imports the parser T4 creates but does not depend on T4\", \"verdict\": \"decomposition_wrong\"}. The verdict brief_wrong always carries the new brief as well, and in brief_task the id of the task it is for: {\"code_quote\": \"row = item.name\", \"reason\": \"the brief never names the fields\", \"verdict\": \"brief_wrong\", \"brief_task\": \"T3\", \"revised_brief\": \"<the whole new brief of T3, ready for its coder>\"}; without revised_brief the reply is refused. Do NOT include a task_id field — the orchestrator records it itself. If the failure is caused by an EARLIER task in this task's dependency chain (see upstream-tasks: its file, not this one, lacks or breaks the behavior), use brief_wrong with \"brief_task\": \"<that task id>\" and give THAT task's full revised_brief; the shell reopens that task (D-234)."
  # D-323: the coder is held to these rules too, so a brief may not break them.
  local rules=""
  if [ -n "$task_entry" ]; then
    rules=$(coder_conventions "$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("file", ""))' "$task_entry")")
  fi
  [ -z "$rules" ] || instr="$instr The coder of '$id' must also keep these rules, so a revised brief for it asks for nothing they forbid: $rules"
  local attempt verrs=""
  for attempt in 1 2; do
    [ -z "$verrs" ] \
      || echo "=== EM diagnosis for $id rejected (attempt $((attempt - 1))) — one retry with the validator's errors (D-71) ==="
    if EM_JSON_SOFT=1 em_call tasks/diagnosis.json "$PLANE_DIR/scripts/schemas/diagnosis.schema.json" \
         "$instr${verrs:+ Your previous reply was rejected — fix exactly these errors and reply again with ONLY the corrected JSON: $verrs}" \
         "${ctx[@]}"; then
      python3 -c 'import json, sys
p = "tasks/diagnosis.json"
d = json.load(open(p))
if isinstance(d, dict):
    d["task_id"] = sys.argv[1]
    json.dump(d, open(p, "w"), indent=2)
' "$id"
      if DIAG_VERDICT=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --diagnosis tasks/diagnosis.json ${work:+"$work"} 2> "$LOG_DIR/diag-last.err"); then
        DIAG_FILE="$STATE_DIR/diagnosis-$id.json"
        mv tasks/diagnosis.json "$DIAG_FILE"
        if [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -d "$LAST_ARCHIVE_ENTRY" ]; then
          printf 'verdict=%s\ntask_id=%s\n' "$DIAG_VERDICT" "$id" >> "$LAST_ARCHIVE_ENTRY/meta.txt"
        fi
        return 0
      fi
      verrs=$(tr '\n' ' ' < "$LOG_DIR/diag-last.err")
      if [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -d "$LAST_ARCHIVE_ENTRY" ]; then
        printf 'validation=schema_invalid\ntask_id=%s\nvalidator_errors=%s\n' \
          "$id" "$verrs" >> "$LAST_ARCHIVE_ENTRY/meta.txt"
      fi
    else
      verrs="the reply was not parseable JSON at all"
      if [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -d "$LAST_ARCHIVE_ENTRY" ]; then
        printf 'task_id=%s\n' "$id" >> "$LAST_ARCHIVE_ENTRY/meta.txt"
      fi
    fi
  done
  if [ "$id" != DRIFT ] && declare -F package_escalation >/dev/null; then
    package_escalation "invalid-diagnosis" "$id" "$evidence. EM validation: $verrs" "-"
    # D-303: hand over this file only. Files that do not depend on it go on.
    echo "EM diagnosis for $id still invalid after one retry -> escalate to TPM: $verrs"
    DIAG_VERDICT=invalid_diagnosis
    return 0
  fi
  FAULT_ROLE="em"
  die "EM diagnosis for $id still invalid after one retry — halting (Rule 4): $verrs"
}

# Hierarchical EM escalation: invoked once ordinary hierarchical coder repair is
# exhausted. Builds fresh context from frozen obligations, shared contracts,
# current accumulated source, approved region bounds, and failure evidence.
# Validates the entire corrective plan mechanically before any brief executes.
consult_em_hierarchy() {
  local id="$1" file="$2" evidence="$3" group_state="$4"
  rm -f tasks/diagnosis.json
  local ev_file="$STATE_DIR/hier-em-evidence-$id.txt"
  printf '%s\n' "$evidence" > "$ev_file"
  local diff_file="$TASK_STATE/$id.lastdiff"
  [ -f "$diff_file" ] || diff_file="-"
  local excerpts_file="$STATE_DIR/hier-em-tests-$id.txt"
  : > "$excerpts_file"
  local f
  for f in $(printf '%s' "$evidence" | grep -oE 'tests/[A-Za-z0-9_/]+\.py' | sort -u || true); do
    [ -f "$f" ] || continue
    local nids=() _nid
    while IFS= read -r _nid; do
      [ -n "$_nid" ] && nids+=("$_nid")
    done < <(printf '%s' "$evidence" \
      | grep -oE "${f}::[A-Za-z0-9_]+(\[[^]]*\])?" | sort -u || true)
    if [ "${#nids[@]}" -gt 0 ]; then
      python3 "$PLANE_DIR/scripts/extract-test-functions.py" "$f" "${nids[@]}" >> "$excerpts_file" 2>/dev/null || true
    fi
  done
  [ -s "$excerpts_file" ] || excerpts_file="-"
  local attempt verrs="" verrs_file="$STATE_DIR/hier-em-verrs-$id.txt"
  rm -f "$verrs_file"
  for attempt in 1 2; do
    if [ -n "$verrs" ]; then
      echo "=== Hierarchical EM diagnosis for $id rejected (attempt $((attempt - 1))) — one retry with validator errors ==="
      printf '%s\n' "$verrs" > "$verrs_file"
    fi
    local prompt_text
    prompt_text=$(python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" build-prompt \
      "$group_state" "$file" "$ev_file" "$diff_file" "$excerpts_file" \
      "$([ -f "$verrs_file" ] && printf '%s' "$verrs_file" || printf '-')") \
      || die "cannot build hierarchical EM escalation prompt for $id"
    if EM_JSON_SOFT=1 EM_STAGE=em_diagnosis EM_STRUCTURED_OUTPUT="${SWBP_EM_STRUCTURED_OUTPUT:-auto}" \
         em_call tasks/diagnosis.json "$PLANE_DIR/scripts/schemas/hierarchy-diagnosis.schema.json" "$prompt_text"; then
      if DIAG_VERDICT=$(python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" validate \
           tasks/diagnosis.json "$group_state" "$file" 2> "$LOG_DIR/diag-last.err"); then
        DIAG_FILE="$STATE_DIR/diagnosis-$id.json"
        mv tasks/diagnosis.json "$DIAG_FILE"
        if [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -d "$LAST_ARCHIVE_ENTRY" ]; then
          printf 'verdict=%s\ntask_id=%s\nhierarchy_escalation=1\n' "$DIAG_VERDICT" "$id" >> "$LAST_ARCHIVE_ENTRY/meta.txt"
        fi
        return 0
      fi
      verrs=$(tr '\n' ' ' < "$LOG_DIR/diag-last.err")
      if [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -d "$LAST_ARCHIVE_ENTRY" ]; then
        printf 'validation=schema_invalid\ntask_id=%s\nhierarchy_escalation=1\nvalidator_errors=%s\n' \
          "$id" "$verrs" >> "$LAST_ARCHIVE_ENTRY/meta.txt"
      fi
    else
      verrs="the reply was not parseable JSON at all"
      if [ -n "${LAST_ARCHIVE_ENTRY:-}" ] && [ -d "$LAST_ARCHIVE_ENTRY" ]; then
        printf 'task_id=%s\nhierarchy_escalation=1\n' "$id" >> "$LAST_ARCHIVE_ENTRY/meta.txt"
      fi
    fi
  done
  python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" mark-escalated "$group_state" "invalid-diagnosis" "-" "1" || true
  package_escalation "invalid-diagnosis" "$id" "$evidence. Hierarchical EM validation: $verrs" "-"
  echo "Hierarchical EM diagnosis for $id still invalid after one retry -> escalate to TPM: $verrs"
  DIAG_VERDICT=invalid_diagnosis
  return 0
}

# --- Escalation bundle for the web-chat TPM (D-29) ---------------------------
package_escalation() {  # $1 kind  $2 id  $3 evidence  $4 diagnosis-file
  local kind="$1" id="$2" evidence="$3" diag="$4"
  local dir="$ESC_DIR/$id"
  if [ "$kind" = caps-exhausted ] && [ "$diag" = "-" ] &&
     [ -f "${STATE_DIR:-.pipeline-state}/diagnosis-$id.json" ] &&
     [ ! -L "${STATE_DIR:-.pipeline-state}/diagnosis-$id.json" ]; then
    diag="${STATE_DIR:-.pipeline-state}/diagnosis-$id.json"
  fi
  mkdir -p "$dir"
  # The bundle ships to the external web-chat TPM: copy the report WITHOUT
  # following symlinks (a sandbox-planted link would read a read-only mount
  # and exfiltrate its target's bytes). Refusal is controlled: the bundle
  # ships without the report rather than with a foreign file. `:-.` keeps the
  # extracted-function selftest (no PLANE_DIR) alive under set -u.
  python3 "${PLANE_DIR:-.}/scripts/test-verdict.py" copy "$dir/test-report.json" || true
  local esc_class="unknown — insufficient evidence to classify failure"
  if [ -f "${PLANE_DIR:-.}/scripts/failure_class.py" ]; then
    local diag_verdict=""
    if [ "$diag" != "-" ] && [ -f "$diag" ]; then
      diag_verdict=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('verdict',''))" "$diag" 2>/dev/null || true)
    fi
    esc_class=$(python3 "${PLANE_DIR:-.}/scripts/failure_class.py" \
      --kind "$kind" --verdict "$diag_verdict" --evidence "$evidence" 2>/dev/null || echo "unknown")
  fi
  {
    echo "## Escalation: $kind — $id (spec v$FROZEN_V)"
    echo "**Failure class:** $esc_class"
    echo
    if [ "$id" != "DRIFT" ] && [ "$id" != "SPEC-DEFECT" ]; then
      echo "**Already tried:** $(counter "$id" attempts) attempt(s), $(counter "$id" revisions) brief revision(s), coder ${SWBP_CODER_MODEL:-as set in models.env}. The failed replies are in .coder-archive/ of this copy."
      echo
    fi
    if [ "$id" != "DRIFT" ] && [ "$id" != "SPEC-DEFECT" ]; then
      echo "### Task entry (tasks/plan.json)"
      echo '```json'
      python3 -c "
import json
plan = json.load(open('tasks/plan.json'))
t = next(t for t in plan['tasks'] if t['id'] == '$id')
print(json.dumps(t, indent=2))"
      echo '```'
      echo
    fi
    echo "### Evidence"
    echo '```'
    echo "$evidence"
    echo '```'
    echo
    if [ "$diag" = "-" ]; then
      echo "### EM diagnosis"
      echo "(no EM consult attached for $kind. Determine ownership from the evidence.)"
    else
      echo "### EM diagnosis (schema-validated)"
      echo '```json'
      cat "$diag"
      echo '```'
    fi
    echo
    if [ -n "${HIERARCHY:-}" ] && [ -n "${FROZEN_V:-}" ] && [ -f "${STATE_DIR:-.pipeline-state}/hierarchy-$FROZEN_V/$id" ]; then
      python3 "${PLANE_DIR:-.}/scripts/hierarchy_recovery.py" summary "${STATE_DIR:-.pipeline-state}/hierarchy-$FROZEN_V/$id" 2>/dev/null || true
      echo
    fi
    # Finding-7: the milestone slice (standing summary + ERD-DELTA, D-118) is
    # shared by every item, so it is emitted ONCE at the batch top in
    # finalize_batch — never re-copied per item, where batching duplicated it N
    # times.
    echo "### Frozen artifacts involved"
    python3 - "$id" <<'PYEOF'
import json, sys
tid = sys.argv[1]
# contract entries referenced by the task
try:
    contracts = json.load(open("scripts/.approved/contracts.json"))
    if tid not in ("DRIFT", "SPEC-DEFECT"):
        # Task items only: a SPEC-DEFECT halt has already set the rejected
        # plan aside (D-227), so tasks/plan.json may be gone by now.
        plan = json.load(open("tasks/plan.json"))
        t = next(t for t in plan["tasks"] if t["id"] == tid)
        refs = set(t["contracts"])
        print("Referenced contract entries:")
        for key in ("routes", "schemas", "errors"):
            for e in contracts.get(key, []):
                if e.get("id") in refs:
                    print("```json"); print(json.dumps(e, indent=2)); print("```")
        for ep in contracts.get("entry_points", []):
            if ep in refs:
                print(f"- entry_point: `{ep}`")
except Exception as e:
    print(f"(could not extract contract entries: {e})")
PYEOF
    echo
    # Finding-7: failing-test evidence is the EXTRACTED failing function(s) plus
    # the module-level helpers they call (scripts/extract-test-functions.py) —
    # never head -200, which can splice in unrelated tests or omit a failing
    # function that sits below line 200. Node-ids come from the evidence, the
    # same grep pattern run_task_consult uses (D-116). Any failure to extract
    # (no node-id in the evidence, extraction error, empty output) falls back to
    # a bounded 200-line excerpt behind an explicit WARNING line — evidence only
    # ever narrows, it is never silently dropped.
    local ef
    for ef in $(printf '%s' "$evidence" | grep -oE 'tests/[A-Za-z0-9_/]+\.py' | sort -u || true); do
      [ -f "$ef" ] || continue
      local enids=() _enid
      while IFS= read -r _enid; do
        [ -n "$_enid" ] && enids+=("$_enid")
      done < <(printf '%s' "$evidence" \
        | grep -oE "${ef}::[A-Za-z0-9_]+(\[[^]]*\])?" | sort -u || true)
      local xf="$STATE_DIR/esc-excerpt-${id}-${ef##*/}"
      if [ "${#enids[@]}" -gt 0 ] \
         && python3 "$PLANE_DIR/scripts/extract-test-functions.py" "$ef" "${enids[@]}" \
              > "$xf" 2>/dev/null && [ -s "$xf" ]; then
        echo "Failing test function(s) from \`$ef\` — extracted: ${enids[*]}"
        echo '```python'
        cat "$xf"
        echo '```'
      else
        echo "Frozen test source \`$ef\` — WARNING: focused extraction found no"
        echo "named function (no node-id in the evidence, or extraction failed);"
        echo "showing a bounded 200-line excerpt, which may include unrelated"
        echo "tests or omit a failing function below line 200:"
        echo '```python'
        head -200 "$ef"
        echo '```'
      fi
      echo
    done
    if [ -f "${PLANE_DIR:-.}/scripts/role_failure_log.py" ]; then
      local _esc_file="" _esc_fp="" _em_int=0 _em_verdict="" _esc_id=""
      if [ "$id" != "DRIFT" ] && [ "$id" != "SPEC-DEFECT" ] && [ -f tasks/plan.json ]; then
        _esc_file=$(python3 -c "import json,sys; t=next((x for x in json.load(open('tasks/plan.json')).get('tasks',[]) if x.get('id')==sys.argv[1]),{}); print(t.get('file',''))" "$id" 2>/dev/null || true)
        _esc_fp=$(python3 "${PLANE_DIR:-.}/scripts/validate-plan.py" --task "$id" --field fingerprint 2>/dev/null || true)
      fi
      if [ "$diag" != "-" ] && [ -f "$diag" ]; then
        _em_verdict=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('verdict',''))" "$diag" 2>/dev/null || true)
      fi
      if [ -n "${HIERARCHY:-}" ] && [ -n "${FROZEN_V:-}" ] && [ -f "${STATE_DIR:-.pipeline-state}/hierarchy-$FROZEN_V/$id" ]; then
        _em_int=$(python3 -c "import json,sys; print(int(json.load(open(sys.argv[1])).get('em_interventions') or 0))" "${STATE_DIR:-.pipeline-state}/hierarchy-$FROZEN_V/$id" 2>/dev/null || echo 0)
      fi
      _esc_id=$(python3 "${PLANE_DIR:-.}/scripts/role_failure_log.py" write-escalation \
        --esc-dir "$dir" --kind "$kind" --task-id "$id" --spec "${FROZEN_V:-0}" \
        --file "$_esc_file" --run-id "${SWBP_RUN_ID:-}" --fingerprint "$_esc_fp" \
        --evidence-ref "$dir/bundle.md" --em-verdict "$_em_verdict" \
        --em-interventions "$_em_int" $([ "$_em_int" -gt 0 ] || [ "$diag" != "-" ] && printf '%s' '--em-attempted') 2>/dev/null || true)
      if [ -n "$_esc_id" ]; then
        echo "### TPM escalation handoff (progressive intervention)"
        echo "- Escalation ID: \`$_esc_id\` (metadata: \`$dir/escalation.json\`)"
        echo "- Assignment fingerprint: \`${_esc_fp:-none}\`"
        echo "- Classify failure origin before intervening: \`TPM_DEFECT\`, \`EM_LIMITATION\`, \`CODER_LIMITATION\`, \`BP_LIMITATION\`, \`ENVIRONMENT_FAILURE\`, or \`UNRESOLVED\` (plus optional \`contributing_factors\`)."
        echo "- Choose assistance level: \`L3\` (TPM handoff correction), \`L4\` (enhanced engineering guidance, no implementation code), or \`L5\` (supplied implementation code, strictly requiring prior CEO D-319 approval via \`scripts/swbp exception --kind supplied-code\`)."
        echo "- Validate & record response: \`scripts/swbp tpm-response --app <app> -- validate <response.json> $dir/escalation.json\` then \`scripts/swbp tpm-response --app <app> -- apply <response.json> $dir/escalation.json\`"
        echo
        python3 "${PLANE_DIR:-.}/scripts/role_failure_log.py" record \
          --spec "${FROZEN_V:-0}" --run-id "${SWBP_RUN_ID:-}" --task-id "$id" --file "$_esc_file" \
          --assignment-ref "$_esc_id" --fingerprint "$_esc_fp" --evidence-ref "$dir/bundle.md" \
          --role pipeline --origin UNRESOLVED --explanation "Escalated ($kind): ${evidence:0:240}" \
          --level "$([ "$_em_int" -gt 0 ] || [ "$diag" != "-" ] && printf 'L2' || printf 'L1')" \
          --status escalated_to_tpm --escalation-id "$_esc_id" \
          $([ "$_em_int" -gt 0 ] && printf '%s' '--em-intervention-json {"attempted":true,"outcome":"escalated_to_tpm"}') \
          >/dev/null 2>&1 || true
      fi
    fi
  } > "$dir/bundle.md"
  echo "escalation packaged: $dir/bundle.md"
}

halt_transient_or_environmental() {  # $1 id  $2 file  $3 evidence  $4 diagnosis-file
  local id="$1" file="$2" evidence="$3" diag="$4"
  local review_dir="$STATE_DIR/operator-review"
  local review="$review_dir/$id.md"
  mkdir -p "$review_dir"
  {
    echo "# Operator review — transient/environmental diagnosis"
    echo
    echo "Task: $id"
    echo "File: $file"
    echo "Frozen spec: v$FROZEN_V"
    echo
    echo "## Evidence"
    echo '```'
    echo "$evidence"
    echo '```'
    echo
    echo "## Schema-validated EM diagnosis"
    echo '```json'
    cat "$diag"
    echo '```'
    echo
    echo "The shell did not retry, re-probe, revise the plan, or escalate to the TPM."
    echo "Inspect and repair the named environment/resource condition, then explicitly"
    echo "re-run scripts/orchestrate.sh. The task's prior failure remains appended to"
    echo "the next attempt brief; its strike allowance resets only for that operator-run."
  } > "$review"
  # The current process halts below. Resetting the counter only makes a later,
  # operator-initiated run possible; it does not schedule an automatic retry.
  set_counter "$id" strikes 0
  echo "operator review record: $review"
  FAULT_ROLE="environment"
  die "task $id diagnosed transient/environmental — no automatic retry or re-probe; inspect $review"
}

finalize_batch() {  # writes the single copy-pasteable batch and halts
  local batch="$ESC_DIR/BATCH.md"
  local shared="$STATE_DIR/escalation-shared.md"
  local n
  n=$(find "$ESC_DIR" -name bundle.md | wc -l | tr -d ' ')
  [ "$n" -gt 0 ] || return 0
  {
    echo "## Shared milestone context (applies to every item below — D-118)"
    echo
    echo "### Standing summary"
    echo '```markdown'
    if [ -f "${STANDING_SUMMARY:-$APPROVED/ERD.md}" ]; then
      cat "${STANDING_SUMMARY:-$APPROVED/ERD.md}"
    else
      echo "(standing summary unavailable)"
    fi
    echo '```'
    echo
    echo "### ERD-DELTA.md (spec v$FROZEN_V) — the authoritative current-change slice"
    echo '```markdown'
    if [ -f "${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}" ]; then
      cat "${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}"
    else
      echo "(no ERD-DELTA.md — consolidation freeze; the standing ERD is the current reference)"
    fi
    echo '```'
    echo
    echo "---"
  } > "$shared"
  local budget_tool="${CONTEXT_BUDGET_TOOL:-scripts/context-budget.py}"
  if [ -f "$budget_tool" ]; then
    python3 "$budget_tool" warn escalation-shared "$shared" \
      || die "escalation shared-context budget measurement failed"
  fi
  {
    echo "# TPM escalation batch — $n item(s) — spec v$FROZEN_V"
    echo
    echo "> Operator: paste everything below this line into the TPM web chat in one message."
    echo "> The TPM must reply with a DELTA: the full new content of ONLY the changed"
    echo "> frozen files (contracts.json and/or files under tests/, plus ERD.md/PRD.md if"
    echo "> affected). Save the reply files under scripts/.approved/incoming/ preserving"
    echo "> paths (tests go in scripts/.approved/incoming/tests/), then run:"
    echo ">     scripts/refreeze.sh scripts/.approved/incoming"
    echo "> and re-run scripts/orchestrate.sh. Only the affected subtree resumes."
    echo
    echo "## Before you answer (D-321)"
    echo
    echo "Name the cause of each item from its evidence, not from the class above, which is a guess:"
    echo "the specification, a test, missing context, a milestone too large, the coder model's ability,"
    echo "the way edits are applied, or Blueprint itself. If you cannot tell, say so."
    echo
    echo "Correct what is yours: requirements, tests, boundaries, context. Do not put the finished"
    echo "code in the brief and do not write the file yourself; the freeze and the build refuse both."
    echo "If the same task fails again after a correction, stop and tell the CEO: what failed and how"
    echo "often, the likely cause, the choices (a smaller milestone, another coder model, another"
    echo "design, supplied code, waiting) and your recommendation. Another role doing the coder's work"
    echo "is one of those choices only with the CEO's yes, recorded with scripts/swbp exception."
    echo
    echo "---"
    echo
    # Finding-7: the milestone slice is shared by every item, so it is emitted
    # ONCE here at the batch top instead of being re-copied inside each bundle
    # (which batching then duplicated N times).
    cat "$shared"
    find "$ESC_DIR" -name bundle.md | sort | while read -r b; do
      cat "$b"; echo; echo "---"
    done
  } > "$batch"
  echo ""
  echo "=========================================="
  echo "  HALT: $n escalation(s) need the TPM"
  echo "  -> $batch"
  echo "=========================================="
  FAULT_ROLE="tpm"
  # D-288: the exit row names what was escalated and the first item's class.
  DIE_MESSAGE="needs the supervisor: $(find "$ESC_DIR" -name bundle.md | sort | while read -r b; do
    sed -n 's/^## Escalation: \(.*\) (spec v.*/\1;/p' "$b" | head -1; done | tr '\n' ' ')"
  STOP_CLASS=$(find "$ESC_DIR" -name bundle.md | sort | while read -r b; do
    sed -n 's/^\*\*Failure class:\*\* \([a-z]*\).*/\1/p' "$b" | head -1; done | grep -v unknown | head -1 || true)
  exit 2
}

# ==============================================================================
echo "=== Phase: plan ==="
role_gate
# The opt-in travels with the frozen spec. Never let an unbounded planner
# substitute prose for an inventory when mechanical plan synthesis fails.
HIERARCHY=""
if grep -q '^SWBP-HIERARCHY-V1 ' "$APPROVED/ERD-DELTA.md" 2>/dev/null; then
  HIERARCHY="$PLANE_DIR/scripts/hierarchy.py"
fi
ensure_plan

# Compute once per validated plan, fail closed, then share the exact result
# between state reset and D-65 edit permission. Plan revisions call both
# helpers again before continuing the DAG (D-113).
# D-254: use the existing escalation path. Only count mapped pytest failures
# after the ordinary retry and progress rules exhaust a brief's strikes.
repair_history() {
  REPAIR_MESSAGE=$(python3 "$PLANE_DIR/scripts/repair_history.py" "$1" "$file" "$FROZEN_V") \
    || die "cannot verify cross-spec repair history for $file"
  if [ -n "$REPAIR_MESSAGE" ]; then
    repair_stop "$REPAIR_MESSAGE ${2:-}"
    return 1
  fi
}

repair_stop() {
  echo "$1"
  package_escalation "repair-strategy" "$id" "$1" "-"
  set_tstat "$id" escalated
}

# BEGIN D-113 affected helpers (selftest extracts this block)
compute_active_delta_scope() {
  ACTIVE_AFFECTED=""
  DELTA_SCOPED=0
  AFFECTED_IDS=""
  if [ "${#ACTIVE_DELTA_FILES[@]}" -gt 0 ]; then
    ACTIVE_AFFECTED=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --affected \
      "${ACTIVE_DELTA_FILES[@]}") \
      || die "could not compute affected tasks across the active delta range"
    AFFECTED_IDS=" $(printf '%s' "$ACTIVE_AFFECTED" | tr '\n' ' ') "
    DELTA_SCOPED=1
    echo "active delta range touches:${AFFECTED_IDS%% } — every other existing file is no-edit"
  fi
}

# unrevised_tasks <since> — of the task ids on stdin, those that no freeze
# after spec <since> names directly or gives new instructions (D-266).
unrevised_tasks() {
  local since="$1" v new_deltas=() direct
  for v in $(seq $((since + 1)) "$FROZEN_V"); do
    [ -f "$APPROVED/DELTA-v$v.json" ] && new_deltas+=("$APPROVED/DELTA-v$v.json")
  done
  if [ "${#new_deltas[@]}" -eq 0 ]; then cat; return 0; fi
  direct=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --direct-hits "${new_deltas[@]}") || return 1
  grep -Fxv -f <(printf '%s\n' "$direct" | grep .) || true
}

# lock_candidates — D-264: done tasks whose accepted bytes are unchanged and
# that no freeze newer than the run's last spec (LAST_V) names or re-instructs.
# A repair freeze or a re-plan may reword their plan entries; their files still
# pass their pins, so they get a free recheck before any coder call
# (Everything v92 regressed passing sync files this way).
lock_candidates() {
  local reusable
  case "${LAST_V:-}" in ''|*[!0-9]*) return 0 ;; esac
  [ "$LAST_V" -lt "$FROZEN_V" ] || return 0
  reusable=$(python3 "$COMPLETION_LEDGER_TOOL" reusable --any-entry \
    --task-state "$TASK_STATE" --plan "$STATE_DIR/plan-validated.json") || return 1
  [ -n "$reusable" ] || return 0
  unrevised_tasks "$LAST_V" <<< "$reusable"
}

revised_instruction_files() {
  local v new_deltas=()
  case "${LAST_V:-}" in ''|*[!0-9]*) return 0 ;; esac
  for v in $(seq $((LAST_V + 1)) "$FROZEN_V"); do
    [ -f "$APPROVED/DELTA-v$v.json" ] && new_deltas+=("$APPROVED/DELTA-v$v.json")
  done
  [ "${#new_deltas[@]}" -gt 0 ] || return 0
  python3 "$PLANE_DIR/scripts/validate-plan.py" --revised-instructions "${new_deltas[@]}"
}

# accepted_before_rebuild — D-267: "<task> <sha256>" for files a rebuild need
# not recode: their bytes were accepted by the last success, this checkpoint or
# one archived by `swbp cancel`, and no later freeze names or re-instructs them.
# A rebuild of a spec that already succeeded has no such files.
accepted_before_rebuild() {
  local success gitdir state rows version kept checkpoints=(--checkpoint "$STATE_DIR")
  success=$(python3 "$COMPLETION_LEDGER_TOOL" latest --ledger "$COMPLETION_LEDGER") || return 1
  [ "$success" -lt "$FROZEN_V" ] || return 0
  gitdir=$(git rev-parse --absolute-git-dir) || return 1
  for state in "$gitdir"/swbp-cancelled-*/.pipeline-state; do
    [ -d "$state" ] && checkpoints+=(--checkpoint "$state")
  done
  rows=$(python3 "$COMPLETION_LEDGER_TOOL" evidence --spec-version "$FROZEN_V" \
    --ledger "$COMPLETION_LEDGER" --plan "$1" "${checkpoints[@]}") || return 1
  for version in $(printf '%s\n' "$rows" | cut -f1 | sort -un); do
    kept=$(printf '%s\n' "$rows" | awk -F'\t' -v v="$version" '$1 == v {print $2}' \
      | unrevised_tasks "$version") || return 1
    printf '%s\n' "$rows" | awk -F'\t' -v v="$version" -v kept=" $(printf '%s' "$kept" | tr '\n' ' ') " \
      '$1 == v && index(kept, " " $2 " ") {print $2, $3}'
  done
}

# D-266: the coder may edit only files the milestone declares, so a changed
# brief for any other existing file is not delivered. Name it, never widen scope.
warn_undelivered_instructions() {
  local revised
  revised=$(revised_instruction_files) || return 1
  [ -n "$revised" ] || return 0
  AFFECTED_IDS="${AFFECTED_IDS:-}" python3 - "${SWBP_ACTIVE_CONTRACTS:-$APPROVED/contracts.json}" "$STATE_DIR/plan-validated.json" $revised <<'PYWARN'
import json, os, sys
contracts, plan, *revised = sys.argv[1:]
affected = os.environ["AFFECTED_IDS"].split()
editable = {t["file"] for t in json.load(open(plan))["tasks"] if t["id"] in affected}
locked = set(json.load(open(contracts)).get("no_edit_files", []))
for path in sorted(set(revised) - editable - locked):
    if os.path.exists(path):
        print(f"WARNING (D-266): new instructions for {path} will NOT reach the coder — "
              "this milestone does not declare the file. Add it to contracts.files and "
              "contracts.changed_files and refreeze if it must change.")
PYWARN
}

# recheck_candidates — D-249: accepted tasks whose plan entry is unchanged. A
# new repair note is not part of the plan entry, so it is checked here (D-266).
recheck_candidates() {
  local reusable revised id file
  reusable=$(python3 "$COMPLETION_LEDGER_TOOL" reusable --task-state "$TASK_STATE" \
    --plan "$STATE_DIR/plan-validated.json") || return 1
  [ -n "$reusable" ] || return 0
  revised=$(revised_instruction_files) || return 1
  for id in $reusable; do
    file=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field file) || return 1
    grep -Fxq -- "$file" <<< "$revised" || printf '%s\n' "$id"
  done
}

reset_active_delta_tasks() {
  if [ "${#ACTIVE_DELTA_FILES[@]}" -gt 0 ]; then
    echo "=== Resetting active delta scope (baseline v$DELTA_BASELINE_V, frozen v$FROZEN_V) ==="
    for id in $ACTIVE_AFFECTED; do
      rm -f "$TASK_STATE/$id.recheck"
      if grep -Fxq -- "$id" <<< "${RECHECK_TASKS:-}"; then
        cp "$TASK_STATE/$id.fp" "$TASK_STATE/$id.recheck"
      fi
      echo "  reset: $id"
      set_tstat "$id" pending
      rm -f "$TASK_STATE/$id."{accepted,strikes,revisions,fp,lastfail,lastdiff,lastsig,lasthash,brief_attempts,progress} "$BRIEF_DIR/$id" "$BRIEF_DIR/$id.spec_version" 2>/dev/null || true
      if grep -Fxq -- "$id" <<< "${LOCK_TASKS:-}"; then
        # D-264: accepted bytes, untouched by the new freeze: keep the file
        # unless its current acceptance fails, even when the re-plan changed
        # its plan entry.
        printf 'lock\n' > "$TASK_STATE/$id.recheck"
        echo "  locked until rechecked: $id"
      fi
    done
  fi
  # escalated/blocked tasks get a fresh chance under the revised spec/plan
  for f in "$TASK_STATE"/*.status; do
    [ -f "$f" ] || continue
    case "$(cat "$f")" in
      escalated|blocked) printf 'pending\n' > "$f" ;;
    esac
  done
}
# END D-113 affected helpers
compute_active_delta_scope

# D-108: a successful run intentionally removes its runtime checkpoint, but
# the next milestone should not pay to rebuild outputs whose task definitions
# and bytes are unchanged. Restore happens only into an entirely empty task
# state; completion-ledger.py refuses partial/live checkpoints. The explicit
# full-rebuild override bypasses history by definition. This runs BEFORE the
# re-freeze delta reset below, so changed test content still invalidates every
# affected task even when its plan entry and output bytes happen to match.
REBUILD_KEEP=""
if [ "${SWBP_REBUILD_FROM_SCRATCH:-0}" = "1" ]; then
  echo "completion ledger: restore bypassed by SWBP_REBUILD_FROM_SCRATCH=1"
  # Read the old checkpoint's evidence before the reset and the new plan
  # snapshot replace it.
  python3 "$PLANE_DIR/scripts/validate-plan.py" --validated > "$STATE_DIR/plan-rebuild.json" \
    || die "could not snapshot the validated plan for the rebuild"
  REBUILD_KEEP=$(accepted_before_rebuild "$STATE_DIR/plan-rebuild.json") \
    || die "cannot inspect outputs accepted before this rebuild"
  mv "$STATE_DIR/plan-rebuild.json" "$STATE_DIR/plan-validated.json"
  # Before the first success there is no prior spec to advance from (D-226),
  # so a rebuild over live tasks would skip the reset and keep them done.
  [ "$DELTA_BASELINE_V" != 0 ] || SPEC_ADVANCED=1
else
  python3 "$PLANE_DIR/scripts/validate-plan.py" --validated > "$STATE_DIR/plan-validated.json" \
    || die "could not snapshot the validated plan for the completion ledger"
  python3 "$COMPLETION_LEDGER_TOOL" restore \
    --spec-version "$FROZEN_V" \
    --ledger "$COMPLETION_LEDGER" \
    --plan "$STATE_DIR/plan-validated.json" \
    --task-state "$TASK_STATE" \
    || die "durable completion ledger could not be restored safely"
fi

# --- Re-freeze delta: reset the affected subtree, now that the plan is fresh
# and validated against the new spec (D-31). Tasks whose ENTRIES changed are
# also caught by the fingerprint pass below; this catches the remaining case:
# unchanged entries whose mapped TEST CONTENT changed in the delta.
if [ "$SPEC_ADVANCED" = "1" ]; then
  RECHECK_TASKS=""
  if [ -f "$STATE_DIR/plan-validated.json" ] && [ "${SWBP_REBUILD_FROM_SCRATCH:-0}" != 1 ]; then
    RECHECK_TASKS=$(recheck_candidates) || die "cannot inspect live task stamps"
    LOCK_TASKS=$(lock_candidates) || die "cannot compute passing files to keep across the re-plan"
    warn_undelivered_instructions || die "cannot compare this freeze's instructions with the last run"
  fi
  reset_active_delta_tasks
  RECHECK_TASKS=""
  LOCK_TASKS=""
fi
# D-267: "from scratch" rebuilds task state, not files that were accepted.
# Each runs its full current acceptance first and is recoded only if that fails.
while read -r id digest; do
  [ -n "$id" ] && [ "$(tstat "$id")" = pending ] || continue
  printf '%s\n' "$digest" > "$TASK_STATE/$id.sha256"
  printf 'lock\n' > "$TASK_STATE/$id.recheck"
  echo "  accepted before this rebuild, rechecking first: $id"
done <<< "$REBUILD_KEEP"
# D-325: a row without a record of its checks proves only that these bytes once
# finished. Their checks run now, before any coder call; until then the file is
# not accepted.
for f in "$TASK_STATE"/*.unverified; do
  [ -f "$f" ] || continue
  id=$(basename "$f" .unverified)
  rm -f "$f"
  [ "$(tstat "$id")" = done ] || continue
  cp "$TASK_STATE/$id.fp" "$TASK_STATE/$id.recheck"
  set_tstat "$id" pending
  echo "  no record that its checks ran, running them now: $id"
done
write_state spec_version "$FROZEN_V"

if [ -n "$HIERARCHY" ]; then
  _hier_sched=$(printf '%s' "${SWBP_HIERARCHY_SCHEDULER:-}" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | tr '[:upper:]' '[:lower:]')
  [ -n "$_hier_sched" ] || _hier_sched="deterministic"
  if [ "$_hier_sched" = "em" ]; then
    check_budget "bounded EM"
    em_smoke_probe
  fi
  python3 "$PLANE_DIR/scripts/validate-plan.py" --validated |
    python3 "$HIERARCHY" prepare "$APPROVED/ERD-DELTA.md" "$FROZEN_V" "$AGENT_TIMEOUT" 9>&- 200>&- \
      || die "hierarchy planning failed — review frozen inventory and .em-archive/hierarchy-$FROZEN_V"
  SWBP_PARALLEL_CODERS=1
elif grep -q 'SWBP-HIERARCHY-V1 ' tasks/plan.json; then
  die "hierarchical parent without current inventory — provide a complete freeze"
fi

# --- Delta-scoped edit permission (inverts D-65's default) -------------------
# D-65 kept the coder away from files the spec DECLARED unchanged, via a
# hand-maintained contracts.no_edit_files. Hand-maintained is the flaw: at
# testchat M29 that list held 3 of 12 files, so when .pipeline-state/tasks/
# lost its `done` markers every task read `pending` and the coder was one
# call away from rewriting app.js, chat.py, threads.py, index.html and
# websearch.py — none of which the delta touched. Nothing mechanical would
# have stopped it.
#
# So the default is inverted: a file the current delta does not touch is
# no-edit, rather than fair game. The permitted set is derived from the
# frozen delta (never hand-listed, so it cannot drift), using the same
# --affected computation the re-freeze reset uses — direct hits plus
# transitive dependents, which is precisely the pipeline's own notion of
# "invalidated by this delta".
#
# A file that does NOT yet exist is always editable: that is how greenfield
# and genuinely new files get written, and it keeps an initial build (whose
# delta touches nothing on disk) working unchanged.
# --- D-280: rechecks of accepted files share one test run --------------------
# BEGIN D-280 shared rechecks (selftest_efficiency.py extracts this block)
# A recheck re-runs a file's own tests although its bytes, its plan entry or its
# brief did not change. Each one used to start its own container, and the
# milestone verdict then ran the same tests again. Now the per-file gates still
# run in place, and the tests of all waiting rechecks run together:
#   - before any coder call or stricter recheck, so no model builds on, or is
#     blamed for, a file that no longer passes; or
#   - in the milestone verdict, when nothing is left to build.
# Red, or not covered: every one of them is rechecked alone, exactly as before.
# A waiting task keeps its pending status and .recheck stamp on disk, so a
# killed run resumes as if the recheck had not started.
DEFERRED=""
DEFERRED_DIGESTS=""
# plan_field <id> <field>: what `validate-plan.py --task ID --field F` prints
# for file, tests, smoke_check or brief, read from the view this pass's
# --schedule wrote (C9), while tasks/plan.json is byte-identical to the plan
# that view was built from. Any other case, a re-plan included, asks live.
plan_field() {
  local view="${STATE_DIR:-.pipeline-state}/schedule-view"
  if [ -f "$view/$1.$2" ] && cmp -s tasks/plan.json "$view/plan.json"; then
    cat "$view/$1.$2"
    return
  fi
  python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$1" --field "$2"
}
DEFER_RECHECKS=1
deferred_digest() {
  local entry
  for entry in ${DEFERRED_DIGESTS:-}; do
    case "$entry" in "$1":*) printf '%s\n' "${entry#*:}"; return 0 ;; esac
  done
  cat "$TASK_STATE/$1.sha256"
}
# no_editable_tasks_left <id> — true when every other pending or stale task in
# $TOPO is also no-edit, so no coder work remains before the verdict.
no_editable_tasks_left() {
  local other ofile one
  for other in $TOPO; do
    [ "$other" = "$1" ] && continue
    if [ "$(tstat "$other")" != "pending" ] &&
       { [ -z "${stale_ids:-}" ] || ! grep -Fxq -- "$other" <<< "$stale_ids"; }; then
      continue
    fi
    ofile=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$other" --field file) || return 1
    one=$(task_no_edit "$other" "$ofile")
    [ "$one" = "1 frozen contracts.no_edit_files" ] || return 1
  done
  return 0
}
# Changed tests from any active freeze must run before deferral (D-113).
recheck_can_wait() {
  [ "$DEFER_RECHECKS" = 1 ] && [ -z "$ceiling" ] && [ "${#mapped[@]}" -gt 0 ] && [ "$strikes" = 0 ] || return 1
  python3 - "${SWBP_ACTIVE_DELTA_FILES:-$APPROVED/DELTA-v$FROZEN_V.json}" "${mapped[@]}" <<'PYWAIT'
import json, sys
def family(node):
    module, _, name = node.rpartition("::")
    return module + "::" + name.split("[", 1)[0]
try:
    changed = set()
    for path in sys.argv[1].splitlines():
        with open(path) as delta:
            tests = json.load(delta)["changed_tests"]
        if not isinstance(tests, list) or not all(isinstance(t, str) for t in tests):
            sys.exit(1)
        changed.update(tests)
except (OSError, ValueError, TypeError, KeyError):
    sys.exit(1)
files = {c for c in changed if "::" not in c}
names = {family(c) for c in changed if "::" in c}
sys.exit(any(family(n) in names or n.split("::")[0] in files for n in sys.argv[2:]))
PYWAIT
}
deferred_field() {  # one field of every waiting task, without repeats
  local d
  for d in $DEFERRED; do
    python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$d" --field "$1" || return 1
  done | awk 'NF && !seen[$0]++'
}
# tests_passed <nodeid...> — how many of them the last run's report shows as
# passed. Fails unless all of them did (D-325).
tests_passed() { python3 "$PLANE_DIR/scripts/test-verdict.py" passed "$@"; }
# note_acceptance <id> <file digest> <tests that passed> <1 if its smoke check passed>
# — what accepted these bytes, now. The completion ledger refuses a success
# without it (D-321), and nothing else may write it (D-325).
note_acceptance() {
  printf '{"file_sha256": "%s", "how": "ran", "smoke": %s, "spec": %s, "tests": %s}\n' \
    "$2" "$([ "$4" = 1 ] && echo true || echo false)" "$FROZEN_V" "$3" > "$TASK_STATE/$1.accepted"
  rm -f "$TASK_STATE/$1.smoked"
}
# record_task_verified_pass <id> <file> — close L1/L2 recovery records only
# once whole-file/deferred acceptance actually passes.
record_task_verified_pass() {
  local _tid="$1" _tfile="$2" _rf_em_int=0 _rf_em_verdict="" _rf_strikes=0 _rf_origin="" _rf_em_json="" _rf_final_idx="" _rf_cr_json=""
  if [ -n "${HIERARCHY:-}" ] && [ -f "$STATE_DIR/hierarchy-$FROZEN_V/$_tid" ]; then
    python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" mark-succeeded "$STATE_DIR/hierarchy-$FROZEN_V/$_tid" 2>/dev/null || true
  fi
  if [ -f "$PLANE_DIR/scripts/role_failure_log.py" ]; then
    python3 "$PLANE_DIR/scripts/role_failure_log.py" record-verification \
      --task-id "$_tid" --file "$_tfile" --spec "${FROZEN_V:-0}" --run-id "${SWBP_RUN_ID:-}" \
      --status verified_pass --verification "acceptance_pass" >/dev/null 2>&1 || true
    if [ -n "${HIERARCHY:-}" ] && [ -f "$STATE_DIR/hierarchy-$FROZEN_V/$_tid" ]; then
      _rf_em_int=$(python3 -c "import json,sys; print(int(json.load(open(sys.argv[1])).get('em_interventions') or 0))" "$STATE_DIR/hierarchy-$FROZEN_V/$_tid" 2>/dev/null || echo 0)
      _rf_em_verdict=$(python3 -c "import json,sys; d=json.load(open(sys.argv[1])); h=d.get('recovery_history') or []; print((d.get('corrective_plan') or {}).get('verdict') or (h[-1].get('verdict') if h else ''))" "$STATE_DIR/hierarchy-$FROZEN_V/$_tid" 2>/dev/null || true)
    fi
    _rf_strikes=$(counter "$_tid" strikes)
    if [ "$_rf_em_int" -gt 0 ]; then
      _rf_origin=$(python3 "$PLANE_DIR/scripts/role_failure_log.py" origin-for-verdict "$_rf_em_verdict" 2>/dev/null || echo UNRESOLVED)
      _rf_em_json=$(python3 -c "import json,sys; print(json.dumps({'attempted': True, 'outcome': 'recovered', 'verdict': sys.argv[1]}))" "$_rf_em_verdict" 2>/dev/null || echo '{"attempted":true,"outcome":"recovered"}')
      python3 "$PLANE_DIR/scripts/role_failure_log.py" record \
        --spec "${FROZEN_V:-0}" --run-id "${SWBP_RUN_ID:-}" --task-id "$_tid" --file "$_tfile" \
        --dedupe-key "v${FROZEN_V:-0}:${_tid}:${_tfile}:acceptance:L2:verified_pass" \
        --role em --origin "$_rf_origin" --explanation "Task passed after bounded EM corrective recovery (${_rf_em_verdict:-unknown})" \
        --level L2 --verification "acceptance_pass" --status verified_pass \
        --em-intervention-json "$_rf_em_json" >/dev/null 2>&1 || true
    elif [ "$_rf_strikes" -gt 0 ]; then
      if [ -n "${HIERARCHY:-}" ] && [ -f "$STATE_DIR/hierarchy-$FROZEN_V/$_tid" ]; then
        _rf_final_idx=$(python3 -c "import json,sys; print(int(json.load(open(sys.argv[1])).get('index',0)))" "$STATE_DIR/hierarchy-$FROZEN_V/$_tid" 2>/dev/null || true)
      fi
      _rf_cr_json=$(python3 -c "import json,sys; d={'attempted':True,'strikes':int(sys.argv[1]),'outcome':'recovered','scope':'final_acceptance'}; idx=sys.argv[2]; idx.isdigit() and d.__setitem__('group_index',int(idx)); print(json.dumps(d))" "$_rf_strikes" "$_rf_final_idx" 2>/dev/null || echo '{"attempted":true,"outcome":"recovered"}')
      python3 "$PLANE_DIR/scripts/role_failure_log.py" record \
        --spec "${FROZEN_V:-0}" --run-id "${SWBP_RUN_ID:-}" --task-id "$_tid" --file "$_tfile" \
        ${_rf_final_idx:+--group-index "$_rf_final_idx"} \
        --dedupe-key "v${FROZEN_V:-0}:${_tid}:${_tfile}:${_rf_final_idx:+group:${_rf_final_idx}:}acceptance:L1:verified_pass" \
        --role coder --origin CODER_LIMITATION --explanation "Task passed after bounded coder self-repair (${_rf_strikes} strike(s))" \
        --level L1 --verification "acceptance_pass" --status verified_pass \
        --coder-recovery-json "$_rf_cr_json" >/dev/null 2>&1 || true
    fi
  fi
  if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
    python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
      --event-type task_verification_finished \
      --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${_tid}:verified_pass" \
      --parent-event-id "${_lh_attempt_eid:-${LOOP_RUN_EVENT_ID:-}}" \
      --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4]}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$_tid" "$_tfile" 2>/dev/null || echo '{}')" \
      --actor-json '{"role":"pipeline","stage":"acceptance"}' \
      --observed-json '{"execution_status":"succeeded","verification":{"status":"verified_pass"},"task_progress":{"task_completed":true}}' \
      --recovery-json "$(python3 -c 'import json,sys; em=int(sys.argv[1] or 0); st=int(sys.argv[2] or 0); layer="L2_em_corrective" if em>0 else ("L1_coder_repair" if st>0 else "none"); print(json.dumps({"recovery_layer":layer,"attempted":bool(em>0 or st>0),"verified_recovered":bool(em>0 or st>0)}))' "$_rf_em_int" "$_rf_strikes" 2>/dev/null || echo '{"recovery_layer":"none","attempted":false,"verified_recovered":false}')" \
      >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record verified_pass for $_tid" >&2
  fi
}
_lh_parse_meta() {
  python3 - "$1" <<'PYLM' 2>/dev/null || echo '{"model":"","metrics":{}}'
import json, sys
meta = {}
try:
    for ln in open(sys.argv[1], encoding="utf-8", errors="replace"):
        if "=" in ln:
            k, v = ln.strip().split("=", 1)
            meta[k] = v
except OSError:
    pass
metrics = {}
for k in ("call_id",):
    if meta.get(k): metrics[k] = meta[k]
for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
    if meta.get(k, "").isdigit(): metrics[k] = int(meta[k])
print(json.dumps({"model": meta.get("model", ""), "metrics": metrics}))
PYLM
}
accept_deferred() {
  accept_untested_deferred
  local id file waiting="$DEFERRED" line ids ran
  DEFERRED=""
  for id in $waiting; do
    file=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field file)
    local digest
    digest=$(deferred_digest "$id") || die "task $id output changed during acceptance"
    [ "$(python3 "$COMPLETION_LEDGER_TOOL" digest --output "$file")" = "$digest" ] \
      || die "task $id output changed during acceptance"
    python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field fingerprint > "$TASK_STATE/$id.fp"
    ids=()
    while IFS= read -r line; do [ -z "$line" ] || ids+=("$line"); done \
      < <(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field tests)
    ran=$(tests_passed ${ids[@]+"${ids[@]}"}) || die "task $id has no proof that its tests ran — needs TPM review (D-325)"
    if [ -f "$STATE_DIR/repair-history.json" ]; then
      repair_history green || die "unexpected blocked green check"
    fi
    printf '%s\n' "$digest" > "$TASK_STATE/$id.sha256"
    note_acceptance "$id" "$digest" "$ran" "$(cat "$TASK_STATE/$id.smoked" 2>/dev/null || echo 0)"
    record_task_verified_pass "$id" "$file"
    set_tstat "$id" done
    echo "task $id: PASS"
    mark "task $id PASS"
    rm -f "$TASK_STATE/$id.recheck"
    clear_dependent_failures "$id"
  done
  DEFERRED_DIGESTS=""
}
recheck_alone() {
  local id
  echo "  not all accepted files pass together — rechecking each on its own"
  for id in $DEFERRED; do rm -f "$TASK_STATE/$id.smoked"; done
  DEFERRED=""
  DEFERRED_DIGESTS=""
  DEFER_RECHECKS=0
}
# settle_deferred — run the waiting tests now. Returns 1 when they must be
# rechecked one by one.
settle_deferred() {
  [ -n "$DEFERRED" ] || return 0
  local out files line tests=()
  out=$(deferred_field tests) || die "cannot read the tests of rechecked tasks"
  while IFS= read -r line; do tests+=("$line"); done <<< "$out"
  files=$(deferred_field file) || die "cannot read the files of rechecked tasks"
  echo "--- Rechecking together:$DEFERRED (${#tests[@]} test(s)) ---"
  MYPY_TASK_FILE=$(grep '\.py$' <<< "$files" || true) \
    RUN_TESTS_MAXFAIL="${SWBP_ACCEPTANCE_MAXFAIL:-3}" run_tests "${tests[@]}"
  if [ "$TESTS_RC" -ne 0 ]; then recheck_alone; return 1; fi
  accept_deferred
}
# deferred_types — the verdict type-checks only files this milestone changed.
deferred_types() {
  local files
  files=$(deferred_field file) || die "cannot read the files of rechecked tasks"
  files=$(grep '\.py$' <<< "$files") || return 0
  MYPY_TASK_FILE="$files" types_only waiting-rechecks
}
# verdict_covers_deferred — was every waiting test in the run just made?
verdict_covers_deferred() {
  [ "$LAST_PYTEST_RC" -eq 0 ] || return 1
  [ "${#VERDICT_RUN_ARGS[@]}" -gt 0 ] || return 0
  [ "${VERDICT_RUN_ARGS[*]}" != "tests/" ] || return 0
  local out
  out=$(deferred_field tests) || return 1
  ! grep -Fvxq -f <(printf '%s\n' "${VERDICT_RUN_ARGS[@]}") <<< "$out"
}
# accept_untested_deferred — accept any C1b-deferred task in $DEFERRED whose
# checked digest lives in .untested (leaving .sha256 untouched until pass).
accept_untested_deferred() {
  local id file keep="" line ids ran digest
  for id in $DEFERRED; do
    if [ ! -f "$TASK_STATE/$id.untested" ]; then
      keep="$keep $id"
      continue
    fi
    file=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field file)
    digest=$(awk 'NR==1 {print $4}' "$TASK_STATE/$id.untested")
    [ -n "$digest" ] && [ "$(python3 "$COMPLETION_LEDGER_TOOL" digest --output "$file")" = "$digest" ] \
      || die "task $id output changed during acceptance"
    python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field fingerprint > "$TASK_STATE/$id.fp"
    ids=()
    while IFS= read -r line; do [ -z "$line" ] || ids+=("$line"); done \
      < <(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field tests)
    ran=$(tests_passed ${ids[@]+"${ids[@]}"}) || die "task $id has no proof that its tests ran — needs TPM review (D-325)"
    if [ -f "$STATE_DIR/repair-history.json" ]; then
      repair_history green || die "unexpected blocked green check"
    fi
    printf '%s\n' "$digest" > "$TASK_STATE/$id.sha256"
    note_acceptance "$id" "$digest" "$ran" "$(cat "$TASK_STATE/$id.smoked" 2>/dev/null || echo 0)"
    record_task_verified_pass "$id" "$file"
    set_tstat "$id" done
    echo "task $id: PASS"
    mark "task $id PASS"
    rm -f "$TASK_STATE/$id.untested" "$TASK_STATE/$id.lastfail" \
      "$TASK_STATE/$id.lastdiff" "$TASK_STATE/$id.lastsig" "$TASK_STATE/$id.lasthash" \
      "$TASK_STATE/$id.brief_attempts" "$TASK_STATE/$id.progress"
    clear_dependent_failures "$id"
  done
  DEFERRED="$keep"
}
# task_is_final <id> — true when no other task in $TOPO is pending or stale.
task_is_final() {
  local other
  for other in $TOPO; do
    [ "$other" = "$1" ] && continue
    [ "$(tstat "$other")" = "pending" ] && return 1
    if [ -n "${stale_ids:-}" ] && grep -Fxq -- "$other" <<< "$stale_ids"; then
      return 1
    fi
  done
  return 0
}
# final_changed_tests <nodeid...> — print the subset touched by active delta(s).
# Exits 0 only when at least one mapped test is unchanged (so deferring the
# unchanged remainder saves work), and fails closed (exit 1) if any delta
# cannot be read.
final_changed_tests() {
  # D-113 exports the complete active range, one path per line.
  python3 - "${SWBP_ACTIVE_DELTA_FILES:-$APPROVED/DELTA-v$FROZEN_V.json}" "$@" <<'PYFINAL'
import json, sys
def family(node):
    module, _, name = node.rpartition("::")
    return module + "::" + name.split("[", 1)[0]
delta_paths, mapped = sys.argv[1].splitlines(), sys.argv[2:]
if not delta_paths or not mapped:
    sys.exit(1)
files, names = set(), set()
for path in delta_paths:
    try:
        with open(path) as delta:
            changed = json.load(delta)["changed_tests"]
        if not isinstance(changed, list) or not all(isinstance(t, str) for t in changed):
            sys.exit(1)
    except (OSError, ValueError, TypeError, KeyError):
        sys.exit(1)
    files.update(c for c in changed if "::" not in c)
    names.update(family(c) for c in changed if "::" in c)
hit = [t for t in mapped if family(t) in names or t.split("::")[0] in files]
if len(hit) >= len(mapped):
    sys.exit(1)
for t in hit:
    print(t)
PYFINAL
}
# END D-280 shared rechecks

echo "=== Phase: task DAG ==="
SWBP_PARALLEL_CODERS=$(resolve_parallel_coders) || die "coder fan-out setting rejected (see above)"
if [ "$SWBP_PARALLEL_CODERS" -gt 1 ]; then
  echo "  parallel coder calls: up to $SWBP_PARALLEL_CODERS at once (D-187)"
fi
RED_VERDICT_HEAD=""
while :; do   # D-280: again only when a verdict with waiting rechecks is not green
while :; do
  TOPO=""
  # C7: one validation per scheduling pass. --schedule prints, per task in
  # topological order, the same fingerprint and depends_on that a --task
  # query of this unchanged plan prints; nothing in this pass writes the
  # plan before those values are read, and the next pass validates afresh.
  SCHEDULE=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --schedule --details "${STATE_DIR:-.pipeline-state}/schedule-view") || die "plan invalidated mid-run"
  # Rows are read in-shell (no associative arrays: the selftests that cut
  # this loop out also run under macOS's stock Bash 3.2).
  while IFS=$'\t' read -r _sid _sfp _sdeps; do
    if [ -n "$_sid" ]; then TOPO="${TOPO:+$TOPO$'\n'}$_sid"; fi
  done <<< "$SCHEDULE"

  # fingerprint check: plan entries changed since a task completed -> redo it
  for id in $TOPO; do
    if [ "$(tstat "$id")" = "done" ]; then
      fp_now=""
      while IFS=$'\t' read -r _sid _sfp _sdeps; do
        if [ "$_sid" = "$id" ]; then fp_now=$_sfp; break; fi
      done <<< "$SCHEDULE"
      fp_then=$(cat "$TASK_STATE/$id.fp" 2>/dev/null || true)
      if [ "$fp_now" != "$fp_then" ]; then
        echo "task $id changed in plan — resetting"
        set_tstat "$id" pending
        rm -f "$TASK_STATE/$id."{accepted,strikes,revisions,fp,lastfail,lastdiff,lastsig,lasthash,brief_attempts,progress} "$BRIEF_DIR/$id" "$BRIEF_DIR/$id.spec_version" 2>/dev/null || true
      fi
    fi
  done

  # D-245: a direct repair can leave the plan intact while changing the
  # accepted bytes. Reuse the normal task checks without a new model call.
  # Keep the old stamp until acceptance succeeds, including across crashes.
  stale_ids=$(python3 "$COMPLETION_LEDGER_TOOL" stale --task-state "$TASK_STATE") \
    || die "cannot verify completed task outputs"
  NEXT=""
  for id in $TOPO; do
    recheck=0
    if [ "$(tstat "$id")" != "pending" ]; then
      if [ -n "$stale_ids" ] && grep -Fxq -- "$id" <<< "$stale_ids"; then
        recheck=1
      else
        continue
      fi
    fi
    deps_ok=1
    task_deps=""
    while IFS=$'\t' read -r _sid _sfp _sdeps; do
      if [ "$_sid" = "$id" ]; then task_deps=$_sdeps; break; fi
    done <<< "$SCHEDULE"
    for d in $task_deps; do
      case "$(tstat "$d")" in
        done|deferred) ;;
        escalated|blocked) set_tstat "$id" blocked; deps_ok=0; break ;;
        *) deps_ok=0; break ;;
      esac
    done
    [ "$(tstat "$id")" = "blocked" ] && continue
    [ "$deps_ok" = "1" ] && { NEXT="$id"; break; }
  done
  under_test=""; recheck_stamp=""; untested_receipt=""   # D-299: of the task being checked
  [ -n "$NEXT" ] || break

  id="$NEXT"
  check_budget "task $id"
  file=$(plan_field "$id" file)
  # Read into an array so parametrized node-ids (containing spaces or '['..']')
  # aren't word-split or glob-expanded by an unquoted expansion.
  mapped_out=$(plan_field "$id" tests)
  mapped=()
  while IFS= read -r line; do
    [ -n "$line" ] && mapped+=("$line")
  done <<< "$mapped_out"
  smoke=$(plan_field "$id" smoke_check)
  strikes=$(counter "$id" strikes)
  if [ -f "$TASK_STATE/$id.untested" ]; then   # D-299: written, but never tested
    if [ "$recheck" = 0 ] && [ -f "$file" ] &&
       [ "$(head -n 1 "$TASK_STATE/$id.untested")" = "$(untested_stamp "$id" "$file")" ]; then
      echo "  $file was written before the test container failed — testing it now"
      recheck=1
      under_test="$file"
      untested_receipt=$(tail -n +2 "$TASK_STATE/$id.untested")
      CODER_RECEIPT="$untested_receipt"
    fi
    rm -f "$TASK_STATE/$id.untested"
  fi
  if [ -f "$TASK_STATE/$id.recheck" ]; then
    fp_now=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field fingerprint)
    if { [ "$fp_now" = "$(cat "$TASK_STATE/$id.recheck")" ] ||
         [ "$(cat "$TASK_STATE/$id.recheck")" = lock ]; } && [ -f "$file" ] &&
       [ "$(python3 "$COMPLETION_LEDGER_TOOL" digest --output "$file")" = "$(cat "$TASK_STATE/$id.sha256")" ]; then
      recheck=1
      recheck_stamp=$(cat "$TASK_STATE/$id.recheck")
    fi
    rm -f "$TASK_STATE/$id.recheck"
  fi
  # A new spec may correct an upstream dependency or a TPM test. At the
  # ceiling accept only an existing, committed output through the usual gates.
  ceiling=""
  if [ -f "$STATE_DIR/repair-budget.json" ]; then
    ceiling=$(python3 "$PLANE_DIR/scripts/repair_history.py" ceiling "$file" "$FROZEN_V") \
      || die "cannot read coder failure budget for $file"
    if [ -n "$ceiling" ]; then
      if [ ! -f "$file" ] || [ "${#mapped[@]}" -eq 0 ] || ! git ls-files --error-unmatch -- "$file" >/dev/null; then
        repair_stop "$ceiling"
        continue
      fi
      recheck=1
    fi
  fi
  ne=$(task_no_edit "$id" "$file")
  no_edit="${ne%% *}"
  no_edit_reason="${ne#* }"
  wait_for_group=0
  if [ -n "$recheck_stamp" ] && recheck_can_wait; then
    wait_for_group=1
  elif [ "$recheck" != 1 ] && [ "$no_edit" = "1" ] && [ "$no_edit_reason" = "frozen contracts.no_edit_files" ] && [ -f "$file" ] && no_editable_tasks_left "$id" && recheck_can_wait; then
    wait_for_group=1
  elif ! settle_deferred; then
    keep_marks
    continue
  fi
  if [ "$recheck" = 1 ]; then
    if [ -n "${HIERARCHY:-}" ]; then
      python3 "$HIERARCHY" accepted "$STATE_DIR/hierarchy-$FROZEN_V/$id" "$file" || die "cannot recheck incomplete groups"
    fi
    echo "--- Rechecking $id -> $file against current acceptance ---"
    attempt=$(counter "$id" attempts)
    [ -z "$(git status --porcelain -- "$file")" ] || die "uncommitted repair for $file"
  else
    # D-210: attempt numbers are monotonic per task (logs, archive, evidence
    # entries); strikes are the retry budget, which a repair extension can
    # hold below the cap — so the two can no longer share a number.
    attempt=$(( $(counter "$id" attempts) + 1 ))
    echo "--- Task $id -> $file (attempt $attempt, strike $((strikes + 1))/$MAX_TASK_STRIKES) ---"

    # D-74 diff-scoped lint baseline: the file's pre-task state (HEAD before the
    # FIRST attempt) is the legacy line set the coder inherits and — under D-59
    # anchored edits — is not briefed to touch. Capture it ONCE at strike 0 and
    # reuse it across strikes, so a later strike's diff cannot smuggle an earlier
    # strike's new violation past the gate as "unchanged". An empty capture
    # (greenfield, no commits yet) reads as NONE at the gate → whole-file lint.
    if [ "$strikes" = "0" ] && [ ! -f "$TASK_STATE/$id.lintbase" ]; then
      git rev-parse HEAD > "$TASK_STATE/$id.lintbase" 2>/dev/null || : > "$TASK_STATE/$id.lintbase"
    fi

    if [ -z "${HIERARCHY:-}" ]; then
      attempt_brief=$(task_attempt_brief "$id" "$file")
      prefetch_launch "$id"
    elif [ "$no_edit" != 1 ]; then
      attempt_brief=$(task_attempt_brief "$id" "$file") || die "cannot assemble brief for $id"
    else
      die "hierarchical edits conflict with acceptance-only file $file ($no_edit_reason)"
    fi
  fi

  # acceptance = projection of the frozen oracle (D-28) + optional smoke.
  # A coder call can now fail before any file exists (bad/missing sentinel
  # block, wrong path) — that's evidence like any other test failure, not a
  # script abort, so it's captured rather than left to `set -e`.
  pass=1
  CODER_EVIDENCE=""
  CODER_CATCH=""
  CODER_SPEC_REPORT=0
  CODER_RECEIPT="$untested_receipt"
  CODER_BLOCK=""
  task_catch=""   # D-207: the gate that rejected this attempt, if any
  tests_ran=0     # D-321: how many of its tests ran and passed
  smoke_ran=0
  hier_stage=""
  if [ -n "${HIERARCHY:-}" ] && [ -f "$STATE_DIR/hierarchy-$FROZEN_V/$id" ]; then
    hier_stage=$(python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" stage "$STATE_DIR/hierarchy-$FROZEN_V/$id" 2>/dev/null || echo coding)
  fi
  CODER_STAGE="coder_routine"
  if [ "$hier_stage" = "corrective" ]; then
    CODER_STAGE="coder_corrective"
  elif [ "$hier_stage" = "repair" ] || [ "$strikes" -gt 0 ] || [ -f "$TASK_STATE/$id.lastfail" ]; then
    CODER_STAGE="coder_repair"
  fi
  _lh_attempt_eid=""
  _lh_rejected_ref=""
  _lh_attempt_committed=""
  _lh_attempt_diff_stat=""
  _lh_attempt_status=""
  if [ "$recheck" != 1 ] && [ "$no_edit" != "1" ] && [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
    _lh_attempt_eid=$(python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
      --event-type coder_attempt_started \
      --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:a${attempt}:started" \
      --parent-event-id "${LOOP_RUN_EVENT_ID:-}" \
      --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"attempt":int(sys.argv[5]) if sys.argv[5].isdigit() else 0,"hier_stage":sys.argv[6]}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$attempt" "$hier_stage" 2>/dev/null || echo '{}')" \
      --actor-json "$(python3 -c 'import json,sys; print(json.dumps({"role":"coder","stage":sys.argv[1]}))' "$CODER_STAGE" 2>/dev/null || echo '{}')" \
      --observed-json '{"execution_status":"started","verification":{"status":"not_run"},"task_progress":{"task_completed":false}}' 2>/dev/null) \
      || echo "loop-history: WARNING [evidence-gap]: could not record coder_attempt_started for $id a$attempt" >&2
  fi
  if [ "$recheck" = 1 ]; then
    coder_ok=1
  elif [ "$no_edit" = "1" ]; then
    echo "  no-edit file ($no_edit_reason) — coder not invoked; running acceptance only"
    coder_ok=1
  elif run_coder "$id" "$file" "$attempt_brief" "$attempt"; then
    coder_ok=1
  else
    coder_ok=0
    if [ -n "$CODER_BLOCK" ]; then
      if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
        _lh_meta_py=$(_lh_parse_meta "$LOG_DIR/$id-a$attempt.meta")
        python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
          --event-type coder_attempt_finished \
          --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:a${attempt}:finished" \
          --parent-event-id "${_lh_attempt_eid:-${LOOP_RUN_EVENT_ID:-}}" \
          --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"attempt":int(sys.argv[5]) if sys.argv[5].isdigit() else 0,"hier_stage":sys.argv[6]}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$attempt" "$hier_stage" 2>/dev/null || echo '{}')" \
          --actor-json "$(python3 -c 'import json,sys; m=json.loads(sys.argv[1]); print(json.dumps({"role":"coder","model":m.get("model",""),"stage":sys.argv[2]}))' "$_lh_meta_py" "$CODER_STAGE" 2>/dev/null || echo '{}')" \
          --metrics-json "$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1]).get("metrics",{})))' "$_lh_meta_py" 2>/dev/null || echo '{}')" \
          --observed-json "$(python3 -c 'import json,sys; print(json.dumps({"execution_status":"refused","file_changed":False,"failure_evidence":sys.argv[1],"verification":{"status":"not_run"},"task_progress":{"task_completed":False}}))' "${CODER_BLOCK:0:800}" 2>/dev/null || echo '{}')" \
          >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record refused coder_attempt_finished for $id a$attempt" >&2
      fi
      repair_stop "$CODER_BLOCK"
      continue
    fi
  fi
  group_result=""
  if [ -n "${HIERARCHY:-}" ] && [ "$coder_ok" = 1 ] && [ "$no_edit" != 1 ] && [ "$recheck" != 1 ]; then
    group_state="$STATE_DIR/hierarchy-$FROZEN_V/$id"
    if [ "$hier_stage" = "corrective" ]; then
      if ! group_result=$(python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" check "$group_state" "$file" "$attempt" 2>&1); then
        if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
          _lh_rej_tmp=$(mktemp)
          git diff -- "$file" > "$_lh_rej_tmp" 2>/dev/null || true
          if [ -s "$_lh_rej_tmp" ]; then
            _lh_rejected_ref=$(python3 "${PLANE_DIR:-.}/scripts/loop_history.py" preserve-artifact "$_lh_rej_tmp" --run-id "${SWBP_RUN_ID:-v${FROZEN_V:-0}}" --label "rejected-${id}-a${attempt}.diff" 2>/dev/null || true)
          fi
          rm -f "$_lh_rej_tmp"
        fi
        git restore --source=HEAD --worktree -- "$file" || die "cannot undo rejected corrective edit for $id"
        CODER_EVIDENCE="$group_result"
        CODER_CATCH="apply-edit-blocks"
        coder_ok=0
      fi
    elif ! group_result=$(python3 "$HIERARCHY" check "$group_state" "$file" 2>&1); then
      if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
        _lh_rej_tmp=$(mktemp)
        git diff -- "$file" > "$_lh_rej_tmp" 2>/dev/null || true
        if [ -s "$_lh_rej_tmp" ]; then
          _lh_rejected_ref=$(python3 "${PLANE_DIR:-.}/scripts/loop_history.py" preserve-artifact "$_lh_rej_tmp" --run-id "${SWBP_RUN_ID:-v${FROZEN_V:-0}}" --label "rejected-${id}-a${attempt}.diff" 2>/dev/null || true)
        fi
        rm -f "$_lh_rej_tmp"
      fi
      git restore --source=HEAD --worktree -- "$file" || die "cannot undo rejected edit for $id"
      CODER_EVIDENCE="$group_result"
      CODER_CATCH="apply-edit-blocks"
      coder_ok=0
    fi
  fi
  if [ "$coder_ok" = "1" ]; then
    # D-304 tidy can rewrite a different region. Bounded edits retain
    # the lint gate without automatic rewrites outside the assigned span.
    if [ "$recheck" != 1 ] && [ "$no_edit" != 1 ] && [ -z "$group_result" ]; then
      case "$file" in *.py)
        command -v ruff >/dev/null 2>&1 || die "ruff not found — the coder-output lint gate (D-74) requires it: pip install ruff"
        lintbase=$(cat "$TASK_STATE/$id.lintbase" 2>/dev/null || true)
        TIDIED=$(python3 "$PLANE_DIR/scripts/lint-changed.py" --tidy "$file" "${lintbase:-NONE}") \
          || die "coder-output lint gate (D-304) tooling error: could not tidy $file"
        if [ -n "$TIDIED" ]; then
          printf '  tidied by the shell (D-304), no attempt spent:\n%s\n' "$TIDIED"
          mark "task $id tidied: $(printf '%s\n' "$TIDIED" | wc -l | tr -d ' ') finding(s)"
        fi ;;
      esac
    fi
    checked_digest=$(python3 "$COMPLETION_LEDGER_TOOL" digest --output "$file") \
      || die "cannot fingerprint task output $file"
    [ "$recheck" = 1 ] || [ "$no_edit" = 1 ] || under_test="$file"
    if [ "$recheck" = 1 ]; then
      :  # No model output to commit.
    elif [ -z "$(git status --porcelain -- "$file" 2>/dev/null)" ]; then
      echo "no change in $file — no [task] commit needed"
      _lh_attempt_status="no_changes"
    else
      # T7 M1 (D-174): broker commit — author is the observed coder model,
      # trailers bind the prompt/reply bytes (scratch copies; the durable
      # archive holds identical bytes) by sha256.
      # T7 M2 (D-184): Swbp-Call-Id from the sidecar + durable evidence
      # committed atomically (entry: <task>-a<attempt>).
      SWBP_PROV_MODEL="$(sed -n 's/^model=//p' "$LOG_DIR/$id-a$attempt.meta" 2>/dev/null | head -1)" \
      SWBP_PROV_CALL_ID="$(sed -n 's/^call_id=//p' "$LOG_DIR/$id-a$attempt.meta" 2>/dev/null | head -1)" \
      SWBP_PROV_META_FILE="$LOG_DIR/$id-a$attempt.meta" \
      SWBP_PROV_ENTRY="$id-a$attempt" \
      SWBP_PROV_TASK="$id" \
      SWBP_PROV_PROMPT_FILE="$LOG_DIR/$id-a$attempt.prompt" \
      SWBP_PROV_REPLY_FILE="$LOG_DIR/$id-a$attempt.raw" \
        swbp_commit coder "[task $id] attempt $attempt" "$file"
      _lh_attempt_status="succeeded"
      _lh_attempt_committed=$(git rev-parse HEAD 2>/dev/null || true)
      _lh_attempt_diff_stat=$(git show --stat --format= HEAD -- "$file" 2>/dev/null | tail -n 1 || true)
      # D-232: what this attempt changed, for the next attempt's brief.
      git show --format= HEAD -- "$file" > "$TASK_STATE/$id.lastdiff" 2>/dev/null || true
    fi
    if [ "$recheck" != 1 ] && [ "$no_edit" != "1" ] && [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
      _lh_meta_py=$(_lh_parse_meta "$LOG_DIR/$id-a$attempt.meta")
      _lh_more=false; [ "$group_result" = more ] && _lh_more=true
      python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
        --event-type coder_attempt_finished \
        --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:a${attempt}:finished" \
        --parent-event-id "${_lh_attempt_eid:-${LOOP_RUN_EVENT_ID:-}}" \
        --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"attempt":int(sys.argv[5]) if sys.argv[5].isdigit() else 0,"hier_stage":sys.argv[6]}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$attempt" "$hier_stage" 2>/dev/null || echo '{}')" \
        --actor-json "$(python3 -c 'import json,sys; m=json.loads(sys.argv[1]); print(json.dumps({"role":"coder","model":m.get("model",""),"stage":sys.argv[2]}))' "$_lh_meta_py" "$CODER_STAGE" 2>/dev/null || echo '{}')" \
        --metrics-json "$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1]).get("metrics",{})))' "$_lh_meta_py" 2>/dev/null || echo '{}')" \
        --observed-json "$(python3 -c 'import json,sys; st=sys.argv[1] or "succeeded"; print(json.dumps({"execution_status":st,"file_changed":st=="succeeded","commit_sha":sys.argv[2],"diff_stat":sys.argv[3],"verification":{"status":"not_yet_verified"},"task_progress":{"task_completed":False,"more_groups_remaining":sys.argv[4]=="true"}}))' "$_lh_attempt_status" "$_lh_attempt_committed" "$_lh_attempt_diff_stat" "$_lh_more" 2>/dev/null || echo '{}')" \
        >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record coder_attempt_finished for $id a$attempt" >&2
    fi
    if [ -n "$group_result" ]; then
      _rf_group_strikes=$(counter "$id" strikes)
      if [ "$group_result" = more ] && [ "$_rf_group_strikes" -gt 0 ] && [ "$hier_stage" != "corrective" ]; then
        cp "$group_state" "$group_state.prev" 2>/dev/null || true
      fi
      mv "$group_state.next" "$group_state" || die "cannot checkpoint group $id"
      if [ "$group_result" = more ]; then
        if [ -f "$group_state.prev" ]; then
          record_intermediate_coder_recovery "$id" "$file" "$group_state.prev" "$_rf_group_strikes" "$hier_stage"
          rm -f "$group_state.prev"
        fi
        # A commit preserves each call's provenance. Only the final group
        # reaches acceptance, the completion ledger and downstream tasks.
        rm -f "$TASK_STATE/$id."{lastfail,lastdiff,lastsig,lasthash,progress}
        set_counter "$id" strikes 0
        under_test=""
        mark "task $id group committed"
        continue
      fi
    fi
    # D-74: lint the one file the coder wrote, BEFORE the mapped tests — lint
    # findings are exact-location retry feedback (the D-71 validator-fed
    # pattern) and cheaper than a sandbox pytest run. CI's src/ lint is dark
    # in any child without a remote (2026-07-14 meta-rule); this gate runs
    # where the pipeline runs. Only .py (ruff's domain) and only files the
    # coder actually touched; staged tests get D-67 at the freeze door.
    # Fail-closed on a missing ruff by design: a gate that skips silently is
    # not a gate.
    #
    # DIFF-SCOPED (amend 2026-09-03): lint-changed.py runs the SAME ruff (same
    # rule set / child config) but reports only findings on lines THIS task
    # changed vs its strike-0 baseline — a pre-existing violation on a line the
    # coder was never briefed to touch (and under D-59 cannot touch) no longer
    # burns a strike. Syntax/IO errors still gate regardless of scope; a genuine
    # ruff tooling error (rc>=2) still dies (fail-closed).
    if [ "$no_edit" != "1" ] || [ "$recheck" = 1 ]; then
      case "$file" in
        *.py)
          command -v ruff >/dev/null 2>&1 \
            || die "ruff not found — the coder-output lint gate (D-74) requires it: pip install ruff"
          lintbase=$(cat "$TASK_STATE/$id.lintbase" 2>/dev/null || true)
          [ -n "$lintbase" ] || lintbase=NONE
          LINT_OUT=$(python3 "$PLANE_DIR/scripts/lint-changed.py" "$file" "$lintbase" 2>&1) \
            && lint_rc=0 || lint_rc=$?
          if [ "${lint_rc:-0}" -ge 2 ]; then
            die "coder-output lint gate (D-74) tooling error: $(printf '%s' "$LINT_OUT" | tr '\n' ' ' | head -c 300)"
          elif [ "${lint_rc:-0}" -ne 0 ]; then
            pass=0
            task_catch="lint-changed"
            evidence="lint failed (D-74): $(printf '%s' "$LINT_OUT" | tr '\n' ' ' | head -c 600)"
          fi
          ;;
        *.js|*.mjs)
          JS_PENDING="$(js_pending_files "$file")" js_gate "$file" ;;
      esac
    fi
    # D-238: the module's frozen interface, before its tests (cheap, and a
    # missing export names the seam instead of failing every caller's test).
    [ "$pass" = "1" ] && module_gate "$file"
    # D-235: an exact reference, or named adapt rules, compared deterministically.
    [ "$pass" = "1" ] && prototype_gate "$file"
    if [ "$pass" != "1" ] && [ "$no_edit" = "1" ]; then
      die "No-edit task $id requires TPM review: $evidence"
    fi
    smoke_failed=0; smoke_fail_evidence=""; smoke_fail_catch=""
    if [ "$pass" = 1 ] && [ "$wait_for_group" = 1 ]; then
      smoke_gate "$smoke"
      if [ "$pass" = 1 ]; then
        [ -n "$recheck_stamp" ] || DEFERRED_DIGESTS="$DEFERRED_DIGESTS $id:$checked_digest"
        if [ -n "$recheck_stamp" ]; then
        printf '%s\n' "$recheck_stamp" > "$TASK_STATE/$id.recheck"
        fi
        if [ -n "$smoke" ]; then echo 1; else echo 0; fi > "$TASK_STATE/$id.smoked"
        DEFERRED="$DEFERRED $id"
        echo "  file checks pass; its ${#mapped[@]} test(s) run with the other rechecks"
        continue
      fi
      if [ "$no_edit" != "1" ]; then
        smoke_failed=1; smoke_fail_evidence="$evidence"; smoke_fail_catch="$task_catch"
        pass=1; evidence=""; task_catch=""   # run mapped tests first, then report original smoke failure
      fi
    fi
    final_defer=0
    all_mapped_count="${#mapped[@]}"
    if [ "$pass" = "1" ] && [ "$DEFER_RECHECKS" = 1 ] && [ "$recheck" != 1 ] && \
       [ "$no_edit" != "1" ] && [ -z "$ceiling" ] && [ "${#mapped[@]}" -gt 0 ] && \
       [ -z "$(find "$ESC_DIR" -name bundle.md 2>/dev/null)" ] && \
       task_is_final "$id"; then
      changed_out=""
      if changed_out=$(final_changed_tests "${mapped[@]}"); then
        mapped=()
        while IFS= read -r line; do
          [ -n "$line" ] && mapped+=("$line")
        done <<< "$changed_out"
        final_defer=1
      fi
    fi
    if [ "$pass" != "1" ]; then
      :  # lint/module evidence set above; skip tests — the retry re-runs them
    elif [ "${#mapped[@]}" -gt 0 ]; then
      # Task-scoped mypy applies only to a Python task file; a JS/HTML/CSS
      # coder file has no mypy target, so run its mapped tests with
      # an EMPTY MYPY_TASK_FILE (D-305: the type gate then skips mypy instead of dying on a
      # non-.py target). Polyglot projects — a Python API + a JS frontend —
      # otherwise halt the moment the DAG's final task is a frontend file.
      # D-229: stop a red acceptance run after SWBP_ACCEPTANCE_MAXFAIL
      # failures (default 3; 0 runs every mapped test).
      case "$file" in
        *.py) MYPY_TASK_FILE="$file" RUN_TESTS_AFTER_TYPES=1 RUN_TESTS_MAXFAIL="${SWBP_ACCEPTANCE_MAXFAIL:-3}" run_tests "${mapped[@]}" ;;
        *)    MYPY_TASK_FILE="" RUN_TESTS_MAXFAIL="${SWBP_ACCEPTANCE_MAXFAIL:-3}" run_tests "${mapped[@]}" ;;
      esac
      if [ "$TESTS_RC" -ne 0 ]; then pass=0
      else tests_ran=$(tests_passed "${mapped[@]}") || die "task $id has no proof that its tests ran — needs TPM review (D-325)"; fi
      if [ "$TESTS_RC" -eq 1 ]; then
        case "$FAILING" in mypy:*) task_catch="mypy" ;; *) task_catch="test-verdict" ;; esac
      fi
      evidence="mapped tests failing: ${FAILING:-no verdict (rc=$TESTS_RC)}${FAIL_DETAIL:+ — $FAIL_DETAIL}"
    else
      evidence=""
    fi
    if [ "$pass" = "1" ]; then
      if [ "$smoke_failed" = "1" ]; then
        pass=0; evidence="$smoke_fail_evidence"; task_catch="$smoke_fail_catch"
      else
        smoke_gate "$smoke"
      fi
    fi
    [ "$pass" != "1" ] || [ -z "$smoke" ] || smoke_ran=1
  else
    pass=0; evidence="$CODER_EVIDENCE"; task_catch="$CODER_CATCH"
    if [ "$recheck" != 1 ] && [ "$no_edit" != "1" ] && [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
      _lh_meta_py=$(_lh_parse_meta "$LOG_DIR/$id-a$attempt.meta")
      python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
        --event-type coder_attempt_finished \
        --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:a${attempt}:finished" \
        --parent-event-id "${_lh_attempt_eid:-${LOOP_RUN_EVENT_ID:-}}" \
        --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"attempt":int(sys.argv[5]) if sys.argv[5].isdigit() else 0,"hier_stage":sys.argv[6]}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$attempt" "$hier_stage" 2>/dev/null || echo '{}')" \
        --actor-json "$(python3 -c 'import json,sys; m=json.loads(sys.argv[1]); print(json.dumps({"role":"coder","model":m.get("model",""),"stage":sys.argv[2]}))' "$_lh_meta_py" "$CODER_STAGE" 2>/dev/null || echo '{}')" \
        --metrics-json "$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1]).get("metrics",{})))' "$_lh_meta_py" 2>/dev/null || echo '{}')" \
        --observed-json "$(python3 -c 'import json,sys; print(json.dumps({"execution_status":"failed","file_changed":False,"catch_gate":sys.argv[1],"failure_evidence":sys.argv[2],"verification":{"status":"not_run"},"task_progress":{"task_completed":False}}))' "$CODER_CATCH" "${CODER_EVIDENCE:0:800}" 2>/dev/null || echo '{}')" \
        --artifacts-json "$(python3 -c 'import json,sys; print(json.dumps({"rejected_diff_ref":sys.argv[1]} if sys.argv[1] else {}))' "${_lh_rejected_ref:-}" 2>/dev/null || echo '{}')" \
        >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record failed coder_attempt_finished for $id a$attempt" >&2
    fi
  fi

  if [ "$pass" = "1" ]; then
    after_digest=$(python3 "$COMPLETION_LEDGER_TOOL" digest --output "$file") \
      || die "cannot verify task output $file"
    [ "$after_digest" = "$checked_digest" ] || die "task $id output changed during acceptance"
    if [ "$final_defer" = 1 ]; then
      { untested_stamp "$id" "$file"; printf '%s\n' "${CODER_RECEIPT:-}"; } > "$TASK_STATE/$id.untested"
      printf '%s\n' "$smoke_ran" > "$TASK_STATE/$id.smoked"
      DEFERRED="$DEFERRED $id"
      echo "  changed test(s) pass (${#mapped[@]}/$all_mapped_count); remaining unchanged test(s) run once in the verdict"
      continue
    fi
    python3 "$PLANE_DIR/scripts/validate-plan.py" --task "$id" --field fingerprint > "$TASK_STATE/$id.fp"
    printf '%s\n' "$checked_digest" > "$TASK_STATE/$id.sha256"
    [ "$tests_ran" -gt 0 ] || { [ "${#mapped[@]}" = 0 ] && [ "$smoke_ran" = 1 ]; } \
      || die "task $id has nothing that accepts it: $tests_ran of ${#mapped[@]} test(s) ran and it has no smoke check — needs TPM review (D-321)"
    note_acceptance "$id" "$checked_digest" "$tests_ran" "$smoke_ran"
    if [ -f "$STATE_DIR/repair-history.json" ] && [ "${#mapped[@]}" -gt 0 ]; then
      repair_history green || die "unexpected blocked green check"
    fi
    record_task_verified_pass "$id" "$file"
    set_tstat "$id" done
    echo "task $id: PASS"
    mark "task $id PASS"
    # Retain the original lint baseline for a later repair in this run.
    rm -f "$TASK_STATE/$id.lastfail" "$TASK_STATE/$id.lastdiff" \
      "$TASK_STATE/$id.lastsig" "$TASK_STATE/$id.lasthash" "$TASK_STATE/$id.brief_attempts" "$TASK_STATE/$id.progress"
    clear_dependent_failures "$id"
    continue
  fi

  if [ "$recheck" = 1 ]; then set_tstat "$id" pending; fi
  echo "task $id: FAIL — $evidence"
  mark "task $id FAIL (strike $((strikes + 1)))"
  if [ -f "$PLANE_DIR/scripts/role_failure_log.py" ]; then
    python3 "$PLANE_DIR/scripts/role_failure_log.py" record-verification \
      --task-id "$id" --file "$file" --spec "${FROZEN_V:-0}" --run-id "${SWBP_RUN_ID:-}" \
      --status verified_fail --verification "${evidence:0:240}" >/dev/null 2>&1 || true
  fi
  if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
    python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
      --event-type task_verification_finished \
      --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:a${attempt}:verified_fail" \
      --parent-event-id "${_lh_attempt_eid:-${LOOP_RUN_EVENT_ID:-}}" \
      --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"attempt":int(sys.argv[5]) if sys.argv[5].isdigit() else 0}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$attempt" 2>/dev/null || echo '{}')" \
      --actor-json '{"role":"pipeline","stage":"acceptance"}' \
      --observed-json "$(python3 -c 'import json,sys; print(json.dumps({"execution_status":"failed","catch_gate":sys.argv[1],"failure_evidence":sys.argv[2],"verification":{"status":"verified_fail"},"task_progress":{"task_completed":False}}))' "$task_catch" "${evidence:0:800}" 2>/dev/null || echo '{}')" \
      --recovery-json '{"recovery_layer":"none","attempted":false,"verified_recovered":false}' \
      >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record verified_fail for $id a$attempt" >&2
  fi
  # D-210: what this failure looks like, for the no-repeat / progress rules.
  if [ "$task_catch" = "test-verdict" ]; then
    fail_sig="tests:$FAILING"
  else
    fail_sig="${task_catch:-other}:$(printf '%s' "$evidence" | head -c 300)"
  fi
  previous_evidence=$(cat "$TASK_STATE/$id.lastfail" 2>/dev/null || true)
  previous_sig=$(cat "$TASK_STATE/$id.lastsig" 2>/dev/null || true)
  fail_attempt "$id" "$evidence" "$task_catch" "$fail_sig" "$file"
  if [ -n "$ceiling" ]; then
    repair_stop "$ceiling $evidence"
    continue
  fi
  # Acceptance-only rechecks and no-edit tasks never spend coder budget.
  if [ -n "$CODER_RECEIPT" ]; then
    limit=$(python3 "$PLANE_DIR/scripts/repair_history.py" failed "$file" "$FROZEN_V" <<< "$CODER_RECEIPT") \
      || die "cannot record failed coder attempt on $file"
    if [ -n "$limit" ]; then
      repair_stop "$limit $evidence"
      continue
    fi
  fi
  strikes=$(counter "$id" strikes)
  if [ -n "${HIERARCHY:-}" ]; then
    group_state="$STATE_DIR/hierarchy-$FROZEN_V/$id"
    if [ "$hier_stage" = "corrective" ]; then
      python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" record-failure "$group_state" "$evidence" "$attempt" 2>/dev/null || true
      corr_cap="${SWBP_HIERARCHY_CORRECTIVE_MAX_STRIKES:-2}"
      if [ "$strikes" -ge "$corr_cap" ] && [ "$strikes" -lt "$MAX_TASK_STRIKES" ]; then
        strikes=$MAX_TASK_STRIKES
        set_counter "$id" strikes "$strikes"
      fi
    fi
    file_ceiling_hit=0
    file_retry_ceiling="${SWBP_HIERARCHY_MAX_RETRIES:-6}"
    file_retries=$(counter "$id" brief_attempts)
    if [ "$file_retries" -ge "$file_retry_ceiling" ]; then
      file_ceiling_hit=1
      if [ "$strikes" -lt "$MAX_TASK_STRIKES" ]; then
        echo "task $id reached hierarchical file retry ceiling ($file_retries/$file_retry_ceiling) — escalating"
        strikes=$MAX_TASK_STRIKES
        set_counter "$id" strikes "$strikes"
      fi
    fi
  fi
  if [ "$task_catch" = test-verdict ] && [ "$MAX_TASK_STRIKES" -gt 1 ]; then
    if [ "$strikes" -ge "$MAX_TASK_STRIKES" ]; then
      repair_history exhausted "$evidence" || continue
    elif [ -f "$STATE_DIR/repair-history.json" ]; then
      repair_history red "$evidence" || continue
    fi
  fi
  [ "$strikes" -lt "$MAX_TASK_STRIKES" ] && continue   # plain retry with failure appended

  # --- Fail-fast (MAX_TASK_STRIKES=1, opt-in since D-70) ---
  # Halt and lay out the failure for human review. Since D-70 the default is
  # MAX_TASK_STRIKES=2, so the EM consult + escalation ladder below is the
  # DEFAULT path; setting MAX_TASK_STRIKES=1 opts back into this bare halt.
  if [ "$MAX_TASK_STRIKES" -le 1 ]; then
    echo ""
    echo "=========================================="
    echo "  HALT: task $id failed"
    echo "=========================================="
    echo "  File:     $file"
    echo "  Evidence: $evidence"
    echo ""
    echo "  Logs:"
    for _lf in "$LOG_DIR/$id"-a*.raw "$LOG_DIR/$id"-a*.log; do
      [ -f "$_lf" ] && echo "    $_lf"
    done
    FAULT_ROLE="coder"
    STOP_CLASS=$(python3 "$PLANE_DIR/scripts/failure_class.py" --category-only --evidence "$evidence" || true)
    die "task $id failed on first attempt — review the logs, fix the plan or spec, and re-run. $evidence"
  fi

  if [ -n "${HIERARCHY:-}" ]; then
    group_state="$STATE_DIR/hierarchy-$FROZEN_V/$id"
    if [ "${file_ceiling_hit:-0}" != "1" ] && [ -f "$group_state" ] && python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" can-intervene "$group_state" 2>/dev/null; then
      echo "=== Hierarchical task $id exhausted ordinary repair ($strikes strikes) -> LLM EM escalation ==="
      _lh_em_n=$(python3 -c "import json,sys; print(int(json.load(open(sys.argv[1])).get('em_interventions') or 0) + 1)" "$group_state" 2>/dev/null || echo 1)
      _lh_em_eid=""
      if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
        _lh_em_eid=$(python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
          --event-type em_intervention_started \
          --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:em:${_lh_em_n}:started" \
          --parent-event-id "${_lh_attempt_eid:-${LOOP_RUN_EVENT_ID:-}}" \
          --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"em_intervention":int(sys.argv[5]) if sys.argv[5].isdigit() else 1}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$_lh_em_n" 2>/dev/null || echo '{}')" \
          --actor-json '{"role":"em","stage":"em_diagnosis"}' \
          --observed-json '{"execution_status":"started","verification":{"status":"not_yet_verified"}}' 2>/dev/null) \
          || echo "loop-history: WARNING [evidence-gap]: could not record em_intervention_started for $id" >&2
      fi
      consult_em_hierarchy "$id" "$file" "$evidence" "$group_state"
      _lh_diag_ref=""
      if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ] && [ -n "${DIAG_FILE:-}" ] && [ -f "$DIAG_FILE" ]; then
        _lh_diag_ref=$(python3 "${PLANE_DIR:-.}/scripts/loop_history.py" preserve-artifact \
          "$DIAG_FILE" --run-id "${SWBP_RUN_ID:-v${FROZEN_V:-0}}" --label "diagnosis-${id}-em${_lh_em_n}.json" 2>/dev/null || true)
      fi
      case "$DIAG_VERDICT" in
        coder_error|brief_wrong|decomposition_wrong)
          esc_flag=$(python3 -c "import json,sys; print('1' if json.load(open(sys.argv[1])).get('escalate_to_tpm') else '0')" "$DIAG_FILE" 2>/dev/null || echo 0)
          if [ "$esc_flag" = "1" ]; then
            python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" mark-escalated "$group_state" "$DIAG_VERDICT" "$DIAG_FILE" "1" || true
            if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
              python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
                --event-type em_intervention_finished \
                --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:em:${_lh_em_n}:finished" \
                --parent-event-id "${_lh_em_eid:-${LOOP_RUN_EVENT_ID:-}}" \
                --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"em_intervention":int(sys.argv[5]) if sys.argv[5].isdigit() else 1}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$_lh_em_n" 2>/dev/null || echo '{}')" \
                --actor-json '{"role":"em","stage":"em_diagnosis"}' \
                --observed-json '{"execution_status":"escalated","verification":{"status":"not_yet_verified"}}' \
                --diagnosis-json "$(python3 -c 'import json,sys; print(json.dumps({"source":"model_em","verdict":sys.argv[1],"escalate_to_tpm":True}))' "$DIAG_VERDICT" 2>/dev/null || echo '{}')" \
                --recovery-json '{"recovery_layer":"L2_em_corrective","attempted":false,"verified_recovered":false,"escalated_to_tpm":true}' \
                --artifacts-json "$(python3 -c 'import json,sys; print(json.dumps({"diagnosis_ref":sys.argv[1]} if sys.argv[1] else {}))' "${_lh_diag_ref:-${DIAG_FILE:-}}" 2>/dev/null || echo '{}')" \
                >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record em_intervention_finished for $id" >&2
            fi
            package_escalation "$DIAG_VERDICT" "$id" "$evidence" "$DIAG_FILE"
            set_tstat "$id" escalated
          else
            python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" start "$group_state" "$DIAG_FILE" \
              || die "cannot checkpoint EM corrective plan for $id"
            _rf_ev_ref="${_lh_diag_ref:-$DIAG_FILE}"
            if [ -f "$PLANE_DIR/scripts/role_failure_log.py" ]; then
              _rf_origin=$(python3 "$PLANE_DIR/scripts/role_failure_log.py" origin-for-verdict "$DIAG_VERDICT" 2>/dev/null || echo UNRESOLVED)
              _rf_em_n=$(python3 -c "import json,sys; print(int(json.load(open(sys.argv[1])).get('em_interventions') or 1))" "$group_state" 2>/dev/null || echo 1)
              _rf_em_json=$(python3 -c "import json,sys; print(json.dumps({'attempted': True, 'outcome': 'in_progress', 'verdict': sys.argv[1]}))" "$DIAG_VERDICT" 2>/dev/null || echo '{"attempted":true,"outcome":"in_progress"}')
              python3 "$PLANE_DIR/scripts/role_failure_log.py" record \
                --spec "${FROZEN_V:-0}" --run-id "${SWBP_RUN_ID:-}" --task-id "$id" --file "$file" \
                --dedupe-key "v${FROZEN_V:-0}:${id}:${file}:em-start:${_rf_em_n}:L2:in_progress" \
                --evidence-ref "$_rf_ev_ref" --role em --origin "$_rf_origin" \
                --explanation "EM corrective recovery started ($DIAG_VERDICT)" \
                --level L2 --status in_progress \
                --coder-recovery-json '{"attempted":true,"outcome":"failed"}' \
                --em-intervention-json "$_rf_em_json" >/dev/null 2>&1 || true
            fi
            if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
              python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
                --event-type em_intervention_finished \
                --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:em:${_lh_em_n}:finished" \
                --parent-event-id "${_lh_em_eid:-${LOOP_RUN_EVENT_ID:-}}" \
                --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"em_intervention":int(sys.argv[5]) if sys.argv[5].isdigit() else 1}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$_lh_em_n" 2>/dev/null || echo '{}')" \
                --actor-json '{"role":"em","stage":"em_diagnosis"}' \
                --observed-json '{"execution_status":"succeeded","verification":{"status":"not_yet_verified"}}' \
                --diagnosis-json "$(python3 -c 'import json,sys; print(json.dumps({"source":"model_em","verdict":sys.argv[1],"escalate_to_tpm":False}))' "$DIAG_VERDICT" 2>/dev/null || echo '{}')" \
                --recovery-json '{"recovery_layer":"L2_em_corrective","attempted":true,"verified_recovered":false}' \
                --artifacts-json "$(python3 -c 'import json,sys; print(json.dumps({"diagnosis_ref":sys.argv[1]} if sys.argv[1] else {}))' "$_rf_ev_ref" 2>/dev/null || echo '{}')" \
                >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record em_intervention_finished for $id" >&2
            fi
            set_counter "$id" strikes 0
            rm -f "$TASK_STATE/$id."{lastfail,lastdiff,lastsig,lasthash,progress}
            echo "EM escalation for $id ($DIAG_VERDICT) -> starting bounded corrective briefs"
            mark "task $id EM corrective recovery started ($DIAG_VERDICT)"
          fi
          ;;
        transient_or_environmental)
          if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
            python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
              --event-type em_intervention_finished \
              --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:em:${_lh_em_n}:finished" \
              --parent-event-id "${_lh_em_eid:-${LOOP_RUN_EVENT_ID:-}}" \
              --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"em_intervention":int(sys.argv[5]) if sys.argv[5].isdigit() else 1}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$_lh_em_n" 2>/dev/null || echo '{}')" \
              --actor-json '{"role":"em","stage":"em_diagnosis"}' \
              --observed-json '{"execution_status":"halted","verification":{"status":"not_yet_verified"}}' \
              --diagnosis-json '{"source":"model_em","verdict":"transient_or_environmental","escalate_to_tpm":false}' \
              --recovery-json '{"recovery_layer":"L2_em_corrective","attempted":false,"verified_recovered":false}' \
              --artifacts-json "$(python3 -c 'import json,sys; print(json.dumps({"diagnosis_ref":sys.argv[1]} if sys.argv[1] else {}))' "${_lh_diag_ref:-${DIAG_FILE:-}}" 2>/dev/null || echo '{}')" \
              >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record em_intervention_finished for $id" >&2
          fi
          halt_transient_or_environmental "$id" "$file" "$evidence" "$DIAG_FILE"
          ;;
        invalid_diagnosis)
          if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
            python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
              --event-type em_intervention_finished \
              --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:em:${_lh_em_n}:finished" \
              --parent-event-id "${_lh_em_eid:-${LOOP_RUN_EVENT_ID:-}}" \
              --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"em_intervention":int(sys.argv[5]) if sys.argv[5].isdigit() else 1}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$_lh_em_n" 2>/dev/null || echo '{}')" \
              --actor-json '{"role":"em","stage":"em_diagnosis"}' \
              --observed-json '{"execution_status":"failed","verification":{"status":"not_yet_verified"}}' \
              --diagnosis-json '{"source":"model_em","verdict":"invalid_diagnosis","escalate_to_tpm":true}' \
              --recovery-json '{"recovery_layer":"L2_em_corrective","attempted":false,"verified_recovered":false,"escalated_to_tpm":true}' \
              --artifacts-json "$(python3 -c 'import json,sys; print(json.dumps({"diagnosis_ref":sys.argv[1]} if sys.argv[1] else {}))' "${_lh_diag_ref:-${DIAG_FILE:-}}" 2>/dev/null || echo '{}')" \
              >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record em_intervention_finished for $id" >&2
          fi
          set_tstat "$id" escalated
          ;;
        *)
          python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" mark-escalated "$group_state" "$DIAG_VERDICT" "${DIAG_FILE:--}" "1" || true
          if [ -f "${PLANE_DIR:-.}/scripts/loop_history.py" ]; then
            python3 "${PLANE_DIR:-.}/scripts/loop_history.py" record \
              --event-type em_intervention_finished \
              --dedupe-key "v${FROZEN_V:-0}:${SWBP_RUN_ID:-}:task:${id}:em:${_lh_em_n}:finished" \
              --parent-event-id "${_lh_em_eid:-${LOOP_RUN_EVENT_ID:-}}" \
              --context-json "$(python3 -c 'import json,sys; print(json.dumps({"spec_version":int(sys.argv[1]) if sys.argv[1].isdigit() else 0,"run_id":sys.argv[2],"task_id":sys.argv[3],"target_file":sys.argv[4],"em_intervention":int(sys.argv[5]) if sys.argv[5].isdigit() else 1}))' "${FROZEN_V:-0}" "${SWBP_RUN_ID:-}" "$id" "$file" "$_lh_em_n" 2>/dev/null || echo '{}')" \
              --actor-json '{"role":"em","stage":"em_diagnosis"}' \
              --observed-json '{"execution_status":"escalated","verification":{"status":"not_yet_verified"}}' \
              --diagnosis-json "$(python3 -c 'import json,sys; print(json.dumps({"source":"model_em","verdict":sys.argv[1],"escalate_to_tpm":True}))' "$DIAG_VERDICT" 2>/dev/null || echo '{}')" \
              --recovery-json '{"recovery_layer":"L2_em_corrective","attempted":false,"verified_recovered":false,"escalated_to_tpm":true}' \
              --artifacts-json "$(python3 -c 'import json,sys; print(json.dumps({"diagnosis_ref":sys.argv[1]} if sys.argv[1] else {}))' "${_lh_diag_ref:-${DIAG_FILE:-}}" 2>/dev/null || echo '{}')" \
              >/dev/null 2>&1 || echo "loop-history: WARNING [evidence-gap]: could not record em_intervention_finished for $id" >&2
          fi
          package_escalation "$DIAG_VERDICT" "$id" "$evidence" "${DIAG_FILE:--}"
          set_tstat "$id" escalated
          ;;
      esac
      continue
    fi
    if [ -f "$group_state" ]; then
      python3 "$PLANE_DIR/scripts/hierarchy_recovery.py" mark-escalated "$group_state" "caps-exhausted" "-" "0" 2>/dev/null || true
    fi
    package_escalation "caps-exhausted" "$id" "$evidence" "-"
    set_tstat "$id" escalated
    continue
  fi
  # EM consult (only when MAX_TASK_STRIKES > 1)
  echo "=== Task $id failed $strikes times -> EM consult ==="
  revs=$(counter "$id" revisions)
  if [ "$revs" -ge "$MAX_BRIEF_REVISIONS" ]; then
    echo "brief revisions already exhausted for $id -> escalate to TPM without another EM consult"
    package_escalation "caps-exhausted" "$id" "$evidence" "-"
    set_tstat "$id" escalated
    continue
  fi
  consult_em "$id" "failed $strikes attempts on $file. $evidence. Coder log tail: $(tail -5 "$LOG_DIR/$id-a$attempt.log" 2>/dev/null | tr '\n' ' ')" \
    "$([ "$coder_ok" != 1 ] || printf '%s' "$file")"
  # Repeated deterministic failures still need an actionable diagnosis.
  if [ "$DIAG_VERDICT" = transient_or_environmental ] && [ "$previous_sig" = "$fail_sig" ] &&
     [ -n "$previous_evidence" ] && [ "$previous_evidence" = "$evidence" ]; then
    case "$task_catch:$evidence" in
      lint-changed:*|js-check:*|mypy:*|test-verdict:*AssertionError*)
        package_escalation "repeated-failure" "$id" "$evidence" "$DIAG_FILE"
        set_tstat "$id" escalated
        continue ;;
    esac
  fi
  case "$DIAG_VERDICT" in
    coder_error)
      # D-332: the brief stays as it is. This spends the task's one consult, so
      # the coder gets the same number of tries as after a revised brief.
      set_counter "$id" revisions $((revs + 1))
      set_counter "$id" strikes 0
      # The next try gets the line and what it does wrong with its evidence.
      python3 - "$DIAG_FILE" >> "$TASK_STATE/$id.lastfail" <<'PYFAULT' || die "cannot record the diagnosis of $id"
import json, sys
found = json.load(open(sys.argv[1]))
line = " ".join((found.get("code_quote") or "").split())
print("The line found at fault: " + line + " —" if line else "The fault found:", found["reason"][:700])
PYFAULT
      echo "EM: the code is at fault, not the brief — $id tries again with the same brief"
      ;;
    insufficient_evidence)
      package_escalation "insufficient-evidence" "$id" "$evidence" "$DIAG_FILE"
      set_tstat "$id" escalated
      ;;
    brief_wrong)
      # D-234: the brief to revise may be an EARLIER task's (brief_task).
      target=$(python3 -c "import json;print(json.load(open('$DIAG_FILE')).get('brief_task') or '$id')")
      if [ "$target" != "$id" ]; then
        trevs=$(counter "$target" revisions)
        if [ "$trevs" -ge "$MAX_BRIEF_REVISIONS" ]; then
          echo "brief revisions exhausted for $target (named by the $id consult) -> escalate to TPM"
          package_escalation "caps-exhausted" "$id" "$evidence" "$DIAG_FILE"
          set_tstat "$id" escalated
          continue
        fi
        revise_task_brief "$target" "$trevs"
        reopen_task "$target"
        set_counter "$id" strikes 0
        rm -f "$TASK_STATE/$id."{lastfail,lastdiff,lastsig,lasthash,brief_attempts,progress}
        echo "brief revised for $target, the cause of $id's failure (revision $((trevs + 1))/$MAX_BRIEF_REVISIONS) — $target reopened (D-234)"
      else
        revise_task_brief "$id" "$revs"
        set_counter "$id" strikes 0
        rm -f "$TASK_STATE/$id.lastfail" "$TASK_STATE/$id.lastsig" "$TASK_STATE/$id.lasthash" "$TASK_STATE/$id.brief_attempts" "$TASK_STATE/$id.progress"
        echo "brief revised for $id (revision $((revs + 1))/$MAX_BRIEF_REVISIONS)"
      fi
      ;;
    decomposition_wrong)
      revs=$(plan_revisions_used)
      if [ "$revs" -ge "$MAX_PLAN_REVISIONS" ]; then
        echo "plan revisions exhausted -> escalate to TPM"
        package_escalation "caps-exhausted" "$id" "$evidence" "$DIAG_FILE"
        set_tstat "$id" escalated
      else
        write_state plan_revisions $((revs + 1))
        echo "=== EM: revise decomposition (revision $((revs + 1))/$MAX_PLAN_REVISIONS) ==="
        em_call tasks/plan.json "$PLANE_DIR/scripts/schemas/plan.schema.json" \
          "The decomposition is wrong around task $id: $(python3 -c "import json;print(json.load(open('$DIAG_FILE'))['reason'])"). Rewrite the plan fixing it and reply with ONLY the JSON (same requirements as before: one file per task, every inventory-exercising test node-id mapped exactly once, no 'regression' key, erd_version $FROZEN_V, bump plan version, NO status fields). Map ONLY node-ids from this list, each to exactly one of your tasks: $(plan_mapped_ids). These are REQUIRED and must stay mapped (the plan gate rejects a plan missing any, D-233): $(required_milestone_ids). Any other listed node-id not exercised by a file you are planning may be omitted — the shell routes carried coverage itself (D-119). $EM_TASK_KEYS $EM_CONTRACT_ID_RULE Valid contract ids (copy verbatim): $(contract_ids) Keep entries for unrelated tasks byte-identical — completed work is preserved only where entries are unchanged." \
          "standing:${STANDING_SUMMARY:-$APPROVED/ERD.md}" "ERD-delta:${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}" "contracts:${CONTRACTS_DELTA:-$APPROVED/contracts.json}" "plan-being-revised:tasks/plan.json"
        ensure_plan
        compute_active_delta_scope
        reset_active_delta_tasks
        set_counter "$id" strikes 0
        rm -f "$TASK_STATE/$id.lastfail" "$TASK_STATE/$id.lastsig" "$TASK_STATE/$id.lasthash" "$TASK_STATE/$id.brief_attempts" "$TASK_STATE/$id.progress"
      fi
      ;;
    contract_or_test_wrong)
      package_escalation "spec-wrong" "$id" "$evidence" "$DIAG_FILE"
      set_tstat "$id" escalated
      ;;
    invalid_diagnosis)
      set_tstat "$id" escalated
      ;;
    transient_or_environmental)
      halt_transient_or_environmental "$id" "$file" "$evidence" "$DIAG_FILE"
      ;;
  esac
done

# An escalation ends the run here, so waiting rechecks are settled first: the
# next run must know which files are still accepted.
if [ -n "$DEFERRED" ] && [ -n "$(find "$ESC_DIR" -name bundle.md)" ]; then
  settle_deferred || continue
fi
# --- batch halt if anything escalated (batching goal: one operator round-trip) ---
finalize_batch
verify_frozen_modules
if grep -q 'prototype/' "${SWBP_ACTIVE_CONTRACTS:-scripts/.approved/contracts.json}" 2>/dev/null; then
  python3 "$PLANE_DIR/scripts/prototype_fidelity.py" check-all scripts/.approved \
    "${SWBP_ACTIVE_CONTRACTS:-scripts/.approved/contracts.json}" \
    || die "Built files differ from their CEO-approved prototype (D-342)"
fi
if [ -n "$RED_VERDICT_HEAD" ]; then
  if [ "$RED_VERDICT_HEAD" = "$(git rev-parse HEAD)" ]; then
    # Every recheck passes alone and nothing was rebuilt: the first verdict
    # stands and is judged below. A second try must not hide it.
    TESTS_RC=$RED_VERDICT_RC; FAILING=$RED_VERDICT_FAILING; FAIL_DETAIL=$RED_VERDICT_DETAIL
    break
  fi
  RED_VERDICT_HEAD=""
fi
if [ -n "$DEFERRED" ]; then
  echo "=== $(wc -w <<< "$DEFERRED" | tr -d ' ') recheck(s) left and nothing to build — the verdict runs their tests (D-280) ==="
  if ! deferred_types; then recheck_alone; continue; fi
fi

READINESS_KEY=""
# D-247 is advisory. A lost report cannot mark a candidate ready.
readiness_begin() {
  READINESS_TRIES=0
  LAST_PYTEST_RC=-1
  READINESS_KEY=$(python3 "$PLANE_DIR/scripts/readiness.py" begin "$1") || {
    READINESS_KEY=""
    echo "WARNING: candidate verification unavailable" >&2
  }
}

# --- all tasks done -> feature verdict is the DELTA's mapped set (D-112) ---
# A feature is judged by what it can touch: the verdict run re-executes the
# union of every node-id the plan mapped (the per-task projections, re-run
# together once as the final signal). Carried-forward tests are NOT part of
# milestone completion (CEO ruling 2026-08-06; see DECISIONS.md D-112); the
# full frozen suite is an on-demand regression check via --full-suite, where
# the D-77 triage and the DRIFT halt below apply unchanged. A failure here in
# mapped scope is real drift by definition — every node was accepted
# per-task, so a red verdict is an inter-task coupling break.
#
# The block between the BEGIN/END markers below is extracted verbatim by
# scripts/selftest/drive-verdict.sh — keep the markers on their own lines.
# BEGIN D-112 verdict scope (drive-verdict.sh extracts this block)
check_budget "feature verdict"
VERDICT_IDS=()
# D-219: the scope the verdict ran with, so the flake triage can re-run it in
# the same order. Empty args = the full frozen suite.
VERDICT_RUN_ARGS=()
VERDICT_SKIP_TOLERATED=""
WHOLE_SUITE=0
if [ "$FULL_SUITE_CHECK" = "1" ]; then
  readiness_begin full
  echo "=== Full frozen suite (on-demand regression check, D-112) ==="
  RUN_TESTS_INITIAL_FULL_VERDICT=1 run_tests
else
  VERDICT_IDS=()
  while IFS= read -r _vid; do
    [ -n "$_vid" ] && VERDICT_IDS+=("$_vid")
  done < <(python3 -c "
import json, sys
p = json.load(open('tasks/plan.json'))
ids = []
for t in p.get('tasks', []):
    for n in t.get('tests', []):
        if n not in ids:
            ids.append(n)
print('\n'.join(ids))")
  # Dependent tests (D-112 amend 2026-09-30, D-191 2026-10-01): frozen tests
  # NOT mapped to a task but whose file reaches — directly, TRANSITIVELY
  # through the module graph, or via a modified conftest.py's directory
  # subtree — a module this milestone created or MODIFIED (src/-layout
  # aware). "A feature is judged by what it can touch" — the mapped union
  # alone missed these (vortex v43 reached [success] with the full suite 3
  # red). They ride the run as carried nodes, so the D-77 flake triage and
  # the DRIFT routing below apply to them. An UNCERTAIN lookup (missing or
  # unparseable input, exit 1 from --dependent-ids) must not silently narrow
  # the verdict to the mapped union — it falls back to the full frozen suite
  # (D-191). No plane path (selftest harness) still skips the lookup.
  DEP_IDS=()
  DEP_LOOKUP="ok"
  if [ -n "${PLANE_DIR:-}" ] && [ -f "${PLANE_DIR:-}/scripts/validate-plan.py" ]; then
    if widened=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --verdict-only-ids); then
      while IFS= read -r _wid; do
        [ -n "$_wid" ] && VERDICT_IDS+=("$_wid")
      done <<< "$widened"
    else
      DEP_LOOKUP="uncertain"
    fi
    if dep_out=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --dependent-ids 2>&1); then
      while IFS= read -r _did; do
        [ -n "$_did" ] && DEP_IDS+=("$_did")
      done <<< "$dep_out"
    else
      DEP_LOOKUP="uncertain"
      echo "WARNING: dependent-test lookup uncertain — $dep_out"
      echo "         verdict falls back to the full frozen suite (D-191)"
    fi
  fi
  if [ "$DEP_LOOKUP" = "uncertain" ]; then
    readiness_begin fallback
    echo "=== Verdict: full frozen suite (dependent lookup uncertain, D-191) ==="
    RUN_TESTS_INITIAL_FULL_VERDICT=1 run_tests
  elif [ "${#VERDICT_IDS[@]}" -gt 0 ] || [ "${#DEP_IDS[@]}" -gt 0 ]; then
    readiness_begin scoped
    echo "=== Verdict: ${#VERDICT_IDS[@]} delta-mapped + ${#DEP_IDS[@]} dependent test(s) (D-112) ==="
    VERDICT_RUN_ARGS=(${VERDICT_IDS[@]+"${VERDICT_IDS[@]}"} ${DEP_IDS[@]+"${DEP_IDS[@]}"})
    # D-279: a scope that selects every frozen test runs exactly as --full-suite
    # does, and can count as the full run it is.
    if python3 - "${VERDICT_RUN_ARGS[@]}" <<'PYWHOLE'
import sys
from pathlib import Path
path, args = Path("scripts/.approved/test-nodeids"), set(sys.argv[1:])
frozen = path.read_text().split("\n") if path.is_file() else []
frozen = [n.strip() for n in frozen if n.strip()]
sys.exit(not frozen or not all(
    n.startswith("tests/") and (n in args or n.split("[", 1)[0] in args) for n in frozen))
PYWHOLE
    then
      echo "  that is every frozen test: running the whole suite (D-279)"
      WHOLE_SUITE=1
      VERDICT_RUN_ARGS=(tests/)
    fi
    # D-215: a dependent test's SKIP is tolerated (it shows no breakage); a
    # mapped test's skip still fails. Scoped to this one verdict call.
    mkdir -p "${STATE_DIR:-.pipeline-state}"
    printf '%s\n' ${DEP_IDS[@]+"${DEP_IDS[@]}"} > "${STATE_DIR:-.pipeline-state}/skip-tolerated"
    export SWBP_SKIP_TOLERATED_FILE="${STATE_DIR:-.pipeline-state}/skip-tolerated"
    VERDICT_SKIP_TOLERATED="$SWBP_SKIP_TOLERATED_FILE"
    RUN_TESTS_INITIAL_FULL_VERDICT="$WHOLE_SUITE" run_tests ${VERDICT_RUN_ARGS[@]+"${VERDICT_RUN_ARGS[@]}"}
    unset SWBP_SKIP_TOLERATED_FILE
  else
    readiness_begin scoped
    echo "=== Verdict: no mapped tests — per-task acceptance is the verdict (D-112) ==="
    TESTS_RC=0
  fi
fi
# END D-112 verdict scope
if [ -n "$READINESS_KEY" ]; then
  # D-279: --full-suite also type-checks the whole app; do the same here
  # before the run may count as full. The milestone verdict does not depend on it.
  whole=""
  if [ "$WHOLE_SUITE" = 1 ] && [ "$TESTS_RC" -eq 0 ] && types_only; then whole=whole-suite; fi
  python3 "$PLANE_DIR/scripts/readiness.py" observe "$READINESS_KEY" "$TESTS_RC" "$LAST_PYTEST_RC" $whole \
    || echo "WARNING: initial verification evidence incomplete" >&2
fi
# --- D-280: rechecks that waited for this verdict ---------------------------
[ -n "$DEFERRED" ] || break
if [ "$TESTS_RC" -eq 0 ]; then
  if verdict_covers_deferred; then accept_deferred; break; fi
  recheck_alone
  continue
fi
RED_VERDICT_HEAD=$(git rev-parse HEAD)
RED_VERDICT_RC=$TESTS_RC RED_VERDICT_FAILING=$FAILING RED_VERDICT_DETAIL=$FAIL_DETAIL
recheck_alone
done

# --- D-77: flake triage before declaring drift -------------------------------
# A failing node that is unmapped in the plan is carried-forward (D-57), but
# that alone does not prove it is flaky: a delta can transitively break carried
# behavior. Every failing carried node is therefore re-run twice in isolation.
# Auto-green requires at least one isolated pass PER node. A node that
# reproduces 0/2, or whose isolation runs cannot execute within budget, keeps
# the original verdict failure red. Any mapped node or collection error also
# keeps the DRIFT path exactly as before. Accepted occurrences persist by spec;
# the recurring threshold closes the bypass and routes a TPM bundle (D-111).
# D-268: a mapped node gets the same re-runs, stricter (2/2 alone), but only to
# tell a load-only failure from drift. It is never turned green here.
# In mapped verdict scope (D-112) a failing MAPPED node sends all_carried to 0
# and the DRIFT path stands; a failing DEPENDENT node (unmapped, see the
# verdict block) is carried and gets the isolation re-runs like any other.
#
# The block between the BEGIN/END markers below is extracted verbatim by
# scripts/selftest/drive-drift.sh — keep the markers on their own lines.
# BEGIN D-77 flake triage (drive-drift.sh extracts this block)
FLAKE_NOTE=""
FLAKE_RECORDS=""
RECURRING_FLAKE=0
LOAD_ONLY_FAILURE=0
if [ "$TESTS_RC" -eq 1 ] && [ -n "$FAILING" ] \
  && [[ "$FAILING" != *COLLECTION_ERROR* ]]; then
  all_carried=1
  isolation_supports_flake=1
  saved_failing="$FAILING" saved_detail="$FAIL_DETAIL"
  IFS='|' read -r -a _fail_ids <<< "$FAILING"
  for fid in "${_fail_ids[@]}"; do
    mapped=$(python3 -c "import json,sys
p = json.load(open('tasks/plan.json'))
print(1 if any(sys.argv[1] in t['tests'] for t in p['tasks']) else 0)" "$fid")
    if [ "$mapped" != "0" ]; then
      all_carried=0; break   # a delta-mapped node is never flake-green
    fi
  done
  iso_evidence=""
  isolation_records=""
  for fid in "${_fail_ids[@]}"; do
    # Isolation is corroborating evidence only (never gating), so it is the
    # one phase safe to skip over budget — each re-run is a full sandbox
    # pytest start, and this loop runs after the last check_budget call.
    # A budget die here would fail a run whose suite is flake-green; skip
    # the evidence instead.
    if [ "$SWBP_RUN_BUDGET" -gt 0 ] && [ "$(run_elapsed)" -gt "$SWBP_RUN_BUDGET" ]; then
      iso_evidence="${iso_evidence:+$iso_evidence; }isolation runs skipped — over SWBP_RUN_BUDGET"
      isolation_supports_flake=0
      break
    fi
    iso_pass=0
    for _try in 1 2; do
      run_tests "$fid"
      if [ "$TESTS_RC" -eq 0 ]; then iso_pass=$((iso_pass + 1))
      elif [ "$all_carried" -eq 0 ]; then break; fi
    done
    iso_evidence="${iso_evidence:+$iso_evidence; }$fid: $iso_pass/2 isolated passes"
    isolation_records="${isolation_records}${isolation_records:+$'\n'}${fid}"$'\t'"${iso_pass}"
    [ "$iso_pass" -gt 0 ] || isolation_supports_flake=0
    if [ "$all_carried" -eq 0 ] && [ "$iso_pass" -lt 2 ]; then
      isolation_supports_flake=0; break   # reproduced alone: real drift
    fi
  done
  # D-219: an isolated pass shows a node CAN pass alone, not that its suite
  # failure was chance — an earlier test may leave state that breaks it. Re-run
  # the verdict scope once, in the same order. This is evidence, not proof,
  # either way: a red re-run may be an interaction defect or a flake that
  # failed twice, and a green one does not prove the first failure harmless.
  # Red keeps the suite red (fail-closed); green lets the flake be accepted,
  # and the success is then labelled as such (D-220). If the re-run cannot
  # run within budget there is no flake evidence either.
  if [ "$isolation_supports_flake" -eq 1 ]; then
    if [ "$SWBP_RUN_BUDGET" -gt 0 ] && [ "$(run_elapsed)" -gt "$SWBP_RUN_BUDGET" ]; then
      iso_evidence="${iso_evidence:+$iso_evidence; }suite-order re-run skipped — over SWBP_RUN_BUDGET"
      isolation_supports_flake=0
    else
      [ -z "${VERDICT_SKIP_TOLERATED:-}" ] || export SWBP_SKIP_TOLERATED_FILE="$VERDICT_SKIP_TOLERATED"
      run_tests ${VERDICT_RUN_ARGS[@]+"${VERDICT_RUN_ARGS[@]}"}
      unset SWBP_SKIP_TOLERATED_FILE
      if [ "$TESTS_RC" -eq 0 ]; then
        iso_evidence="${iso_evidence:+$iso_evidence; }suite-order re-run green"
      else
        repeated=""
        for fid in "${_fail_ids[@]}"; do
          case "|$FAILING|" in *"|$fid|"*) repeated="${repeated}${repeated:+, }$fid" ;; esac
        done
        if [ -n "$repeated" ]; then repeated="repeated: $repeated"; else repeated="the same nodes did not repeat"; fi
        iso_evidence="${iso_evidence:+$iso_evidence; }suite-order re-run red again ($repeated) — not accepted as a flake (interaction defect, or a flake that failed twice)"
        isolation_supports_flake=0
      fi
    fi
  fi
  FAILING="$saved_failing"; FAIL_DETAIL="$saved_detail"; TESTS_RC=1
  if [ "$isolation_supports_flake" -eq 1 ]; then
    [ "$all_carried" -eq 1 ] || LOAD_ONLY_FAILURE=1
    load_only_log="${STATE_DIR:-.pipeline-state}/load-only.tsv"
    recurring_evidence=""
    while IFS=$'\t' read -r flake_id flake_passes; do
      projected_count=$(python3 "$FLAKE_LEDGER_TOOL" projected-count \
        --ledger "$FLAKE_LEDGER" --nodeid "$flake_id" \
        --spec-version "$FROZEN_V") \
        || die "recurring-flake ledger could not be read safely"
      case "$projected_count" in
        ''|*[!0-9]*) die "recurring-flake ledger returned invalid projected count '$projected_count' for $flake_id" ;;
      esac
      if [ "$projected_count" -ge "$FLAKE_ESCALATION_THRESHOLD" ]; then
        RECURRING_FLAKE=1
        recurring_evidence="${recurring_evidence}${recurring_evidence:+; }$flake_id: occurrence $projected_count (threshold $FLAKE_ESCALATION_THRESHOLD)"
      fi
      if [ "$LOAD_ONLY_FAILURE" = 1 ]; then
        # Kept beside the task state: a tracked ledger edit would leave the
        # tree dirty at this halt. The next green run moves it to the ledger.
        load_only_row="$FROZEN_V"$'\t'"$flake_id"$'\t'"$flake_passes"
        if grep -Fxq -- "$load_only_row" "$load_only_log" 2>/dev/null; then
          RECURRING_FLAKE=1
          recurring_evidence="${recurring_evidence}${recurring_evidence:+; }$flake_id: failed only in the full run twice at spec v$FROZEN_V"
        else
          mkdir -p "$(dirname "$load_only_log")"
          printf '%s\n' "$load_only_row" >> "$load_only_log"
        fi
      fi
    done <<< "$isolation_records"
    if [ "$RECURRING_FLAKE" = "1" ]; then
      echo "D-111: recurring flake threshold reached — keeping the suite red"
      echo "  $recurring_evidence"
      FAIL_DETAIL="${FAIL_DETAIL}${FAIL_DETAIL:+; }recurring flake threshold reached: $recurring_evidence; isolation evidence: $iso_evidence"
    elif [ "$LOAD_ONLY_FAILURE" = 1 ]; then
      echo "D-268: every failing test passes alone and the same run repeated is green — the verdict stays red."
      echo "  $iso_evidence"
      FAIL_DETAIL="${FAIL_DETAIL}${FAIL_DETAIL:+; }load-only evidence: $iso_evidence"
    else
      echo "WARNING (D-77): every full-suite failure is a carried-forward node,"
      echo "  unmapped in the plan, with an isolated pass and a green same-order re-run — accepted as a flake (evidence, not proof). Isolation evidence: $iso_evidence"
      FLAKE_NOTE="
WARNING (D-77): carried-forward node(s) failed in the full run — accepted as a flake on re-run evidence, not proven harmless ($iso_evidence). Occurrences are tracked; the threshold routes a recurring test defect to the TPM."
      FLAKE_RECORDS="$isolation_records"
      TESTS_RC=0
    fi
  elif [ "$all_carried" -eq 1 ]; then
    echo "D-77: carried-forward failure reproduced, failed again in suite order, or could not be isolated;"
    echo "  keeping the frozen suite red. Isolation evidence: $iso_evidence"
  elif [ -n "$iso_evidence" ]; then
    echo "D-268: a mapped failure reproduced or could not be isolated — spec drift. $iso_evidence"
  fi
fi
# END D-77 flake triage

if [ "$TESTS_RC" -eq 0 ]; then
  if [ -n "$FLAKE_RECORDS" ]; then adherence_gate "passed, after a test failed once and was accepted as a flake"
  else adherence_gate "passed"; fi
  role_gate
  echo ""
  echo "=========================================="
  if [ -n "$FLAKE_RECORDS" ]; then
    echo "  PASSED WITH ACCEPTED FLAKE — feature done, NOT a clean run (D-220)"
  elif [ "$FULL_SUITE_CHECK" = "1" ]; then
    echo "  ALL FROZEN TESTS PASS — feature done"
  elif [ "${#VERDICT_IDS[@]}" -gt 0 ]; then
    echo "  ALL DELTA-MAPPED TESTS PASS — feature done"
  else
    echo "  PER-TASK ACCEPTANCE PASSED — feature done"
  fi
  echo "  total run time: $(run_elapsed)s (timings were in $LOG_DIR/timings.tsv)"
  echo "=========================================="
  echo ""
  echo "--- Maintenance Contract reminder (BLUEPRINT.md §Maintenance) ---"
  echo "  Before you close this session, update:"
  echo "    1. CLAUDE.md  → LLM Correction Log (every mistake this run)"
  echo "    2. docs/DECISIONS.md → non-obvious decisions made"
  echo "    3. BACKLOG.md → mark this milestone done, add new items"
  echo "  These are NOT mechanically enforced. You must write them now."
  echo "-----------------------------------------------------------------"
  if [ -n "$FLAKE_RECORDS" ]; then
    while IFS=$'\t' read -r flake_id flake_passes; do
      python3 "$FLAKE_LEDGER_TOOL" record \
        --ledger "$FLAKE_LEDGER" \
        --spec-version "$FROZEN_V" \
        --nodeid "$flake_id" \
        --isolation-passes "$flake_passes" \
        || die "full suite passed, but recurring-flake history could not be recorded"
    done <<< "$FLAKE_RECORDS"
  fi
  record_load_only_history || die "verdict passed, but load-only failure history could not be recorded"
  # The ledger fingerprints the VALIDATED plan, the view every .fp was
  # written from by the task loop (`--task --field fingerprint`); the raw
  # tasks/plan.json can lack gate-owned placement (everything v24, T6).
  python3 "$PLANE_DIR/scripts/validate-plan.py" --validated > "$STATE_DIR/plan-validated.json" \
    || die "full suite passed, but the validated plan could not be snapshotted for the completion ledger"
  python3 "$COMPLETION_LEDGER_TOOL" record \
    --spec-version "$FROZEN_V" \
    --ledger "$COMPLETION_LEDGER" \
    --plan "$STATE_DIR/plan-validated.json" \
    --task-state "$TASK_STATE" \
    || die "full suite passed, but durable completion history could not be recorded"
  if [ "$FULL_SUITE_CHECK" = "1" ]; then
    _verdict_note="Full frozen TPM suite green against spec v$FROZEN_V (on-demand regression check, D-112)"
  elif [ "${#VERDICT_IDS[@]}" -gt 0 ]; then
    _verdict_note="Delta-mapped frozen tests green against spec v$FROZEN_V — feature done (verdict scope: mapped tests only, D-112)"
  else
    _verdict_note="Per-task acceptance green against spec v$FROZEN_V — feature done (no mapped tests; verdict scope, D-112)"
  fi
  if [ -n "$FLAKE_RECORDS" ]; then
    _flake_ids=$(printf '%s\n' "$FLAKE_RECORDS" | cut -f1 | paste -sd, - | sed 's/,/, /g')
    _verdict_note="SUCCESS WITH ACCEPTED FLAKE — not a clean run: $_flake_ids failed in the verdict run and passed on the re-runs, which is evidence of a flake, not proof (D-220). $_verdict_note"
  fi
  legacy_regression || true
  cat >> tasks/CURRENT.md <<EOF

## Results

  $_verdict_note. Feature built; the CEO has not yet checked the product (D-44).${LOAD_ONLY_NOTE}${FLAKE_NOTE}${LEGACY_NOTE:-}
EOF
  # D-126 ordering + M2b criterion 4: persist -> commit -> teardown, so a
  # failed [success] commit surfaces (nonzero exit, checkpoint kept) instead of
  # being swallowed. The completion ledger and CURRENT.md are already written
  # above; finalize_success records the measurement row, commits the [success]
  # evidence, then removes $STATE_DIR (see its definition near the EXIT trap).
  finalize_success
fi

# D-268: a load-only failure points at no brief, plan or spec, so no model is
# consulted and nothing is changed. The run still halts red: a mapped test is
# accepted only by a complete green verdict in a later run. The second such
# failure at one spec, or the D-111 threshold, goes to the TPM below.
if [ "$LOAD_ONLY_FAILURE" = 1 ] && [ "$RECURRING_FLAKE" != 1 ]; then
  echo ""
  echo "=========================================="
  echo "  HALT: verdict red only under full-run load — not spec drift (D-268)"
  echo "=========================================="
  echo "  $FAILING"
  echo "  $FAIL_DETAIL"
  mark "HALT load-only verdict failure"
  FAULT_ROLE="environment"
  die "tests failed only in the full run. No fix or refreeze is indicated: check machine load, then re-run scripts/orchestrate.sh once. Finished tasks stay done and the whole verdict runs again; a repeat goes to the TPM as an unstable test."
fi

# tasks green but the verdict red = SPEC DRIFT: routes EM -> TPM, never coder retries (D-28/D-112)
if [ "$FULL_SUITE_CHECK" = "1" ]; then
  echo "=== SPEC DRIFT: every task passed its projection but the full-suite regression check is red ==="
  drift_evidence="all tasks done and individually green; full-suite regression check failing: ${FAILING:-no verdict (rc=$TESTS_RC)}${FAIL_DETAIL:+ — $FAIL_DETAIL}"
else
  echo "=== SPEC DRIFT: every task passed its projection but the delta-mapped verdict run is red ==="
  drift_evidence="all tasks done and individually green; delta-mapped verdict run failing: ${FAILING:-no verdict (rc=$TESTS_RC)}${FAIL_DETAIL:+ — $FAIL_DETAIL}"
fi

# D-111: a carried node that has repeatedly produced isolated-pass flake
# evidence is now a known frozen-test defect, not an implementation puzzle.
# Route it straight to the TPM bundle; an EM decomposition diagnosis cannot
# repair a flaky frozen oracle and would add a model round-trip without signal.
if [ "$RECURRING_FLAKE" = "1" ]; then
  package_escalation "recurring-flake" "DRIFT" "$drift_evidence" "-"
  finalize_batch
fi

if [ "$MAX_TASK_STRIKES" -le 1 ]; then
  echo ""
  echo "=========================================="
  echo "  HALT: spec drift — verdict run red"
  echo "=========================================="
  echo "  $drift_evidence"
  die "spec drift detected — review failing tests, fix the plan or spec, and re-run"
fi

if [ -n "${HIERARCHY:-}" ]; then
  package_escalation "caps-exhausted" "DRIFT" "$drift_evidence" "-"
  finalize_batch
fi
consult_em "DRIFT" "$drift_evidence"
if [ "$DIAG_VERDICT" = "decomposition_wrong" ] && [ "$(plan_revisions_used)" -lt "$MAX_PLAN_REVISIONS" ]; then
  write_state plan_revisions $(( $(plan_revisions_used) + 1 ))
  em_call tasks/plan.json "$PLANE_DIR/scripts/schemas/plan.schema.json" \
    "Spec drift: $(python3 -c "import json;print(json.load(open('$DIAG_FILE'))['reason'])"). Rewrite the plan to fix the decomposition and reply with ONLY the JSON (same requirements as before; keep unrelated entries byte-identical). Map ONLY node-ids from this list, each to exactly one of your tasks: $(plan_mapped_ids). These are REQUIRED and must stay mapped (the plan gate rejects a plan missing any, D-233): $(required_milestone_ids). Any other listed node-id not exercised by a file you are planning may be omitted — the shell routes carried coverage itself (D-119). $EM_TASK_KEYS $EM_CONTRACT_ID_RULE Valid contract ids (copy verbatim): $(contract_ids)" \
    "standing:${STANDING_SUMMARY:-$APPROVED/ERD.md}" "ERD-delta:${ACTIVE_ERD_CONTEXT:-$APPROVED/ERD-DELTA.md}" "contracts:${CONTRACTS_DELTA:-$APPROVED/contracts.json}" "plan-being-revised:tasks/plan.json"
  ensure_plan
  compute_active_delta_scope
  reset_active_delta_tasks
  echo "plan revised for drift — re-run scripts/orchestrate.sh to resume"
  DIE_MESSAGE="plan revised for drift; re-run to resume" STOP_CLASS=specification
  exit 1
fi
# D-234: a drift caused by one task's brief is fixed in the plane: revise that
# brief, reopen the task, and resume — no TPM round-trip, no refreeze.
drift_target=""
[ "$DIAG_VERDICT" = "brief_wrong" ] \
  && drift_target=$(python3 -c "import json;print(json.load(open('$DIAG_FILE')).get('brief_task') or '')")
if [ -n "$drift_target" ] && [ "$(counter "$drift_target" revisions)" -lt "$MAX_BRIEF_REVISIONS" ]; then
  revise_task_brief "$drift_target" "$(counter "$drift_target" revisions)"
  reopen_task "$drift_target"
  echo "drift traced to $drift_target's brief — brief revised and $drift_target reopened (D-234); re-run scripts/orchestrate.sh to resume"
  DIE_MESSAGE="drift traced to $drift_target's brief, which was revised; re-run to resume" STOP_CLASS=specification
  exit 1
fi
package_escalation "spec-drift" "DRIFT" "$drift_evidence" "$DIAG_FILE"
finalize_batch
