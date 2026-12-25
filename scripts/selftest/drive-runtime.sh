#!/usr/bin/env bash
# drive-runtime.sh — selftest harness for orchestrate.sh runtime safeguards.
#
# Extracts the real functions from orchestrate.sh at runtime so the harness
# cannot drift from production behavior. Two modes:
#   tests  — exercise run_tests with a stub sandbox runner
#   state  — exercise guard_task_state against a throwaway git history
#
# Usage: drive-runtime.sh <tests|state> <workdir>
set -euo pipefail

MODE="${1:?usage: drive-runtime.sh <tests|state> <workdir>}"
WORK="${2:?workdir required}"
REPO=$(cd "$(dirname "$0")/../.." && pwd -P)

cd "$WORK"
PLANE_DIR=$(pwd -P)

extract() {
  local body
  body=$(sed -n "/^$1() {/,/^}/p" "$REPO/scripts/orchestrate.sh")
  grep -q '^}' <<< "$body" \
    || { echo "drive-runtime: could not extract $1() from orchestrate.sh" >&2; exit 65; }
  printf '%s\n' "$body"
}

die() { echo "FAIL: $*" >&2; exit 1; }

case "$MODE" in
  tests)
    mkdir -p scripts
    cp "$REPO/scripts/test-verdict.py" scripts/
    cat > scripts/sandbox-run.sh <<'STUB'
#!/usr/bin/env bash
# D-129: the sandbox stub must distinguish the mypy invocation from the
# pytest invocation — run_tests now type-checks src/ first. A mypy call
# answers SANDBOX_MYPY_RC (default: green); the pytest call answers
# SANDBOX_STUB_RC as before.
[ -z "${SANDBOX_ARG_LOG:-}" ] || printf '%s\n' "$@" > "$SANDBOX_ARG_LOG"
case " $* " in
  *" -- mypy "*) exit "${SANDBOX_MYPY_RC:-0}" ;;
esac
[ -z "${SANDBOX_REPORT_SOURCE:-}" ] \
  || cp "$SANDBOX_REPORT_SOURCE" .cache/test-report.json
exit "${SANDBOX_STUB_RC:-125}"
STUB
    chmod +x scripts/sandbox-run.sh
    mark() { :; }
    write_state() { :; }
    for fn in machine_stop keep_marks container_stop run_tests; do eval "$(extract "$fn")"; done
    shift 2
    run_tests "$@"
    echo "FINAL_TESTS_RC=$TESTS_RC"
    echo "FINAL_FAILING=$FAILING"
    if [ -n "${SANDBOX_ARG_LOG:-}" ] && [ -f "$SANDBOX_ARG_LOG" ]; then
      echo "SANDBOX_ARGS:"
      cat "$SANDBOX_ARG_LOG"
    fi
    ;;
  state)
    STATE_DIR=".pipeline-state"
    TASK_STATE="$STATE_DIR/tasks"
    mkdir -p "$TASK_STATE"
    eval "$(extract guard_task_state)"
    guard_task_state
    echo "STATE_GUARD=pass"
    ;;
  *)
    echo "drive-runtime: unknown mode: $MODE" >&2
    exit 64
    ;;
esac
