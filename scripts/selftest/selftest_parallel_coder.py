"""Parallel coder calls (2026-09-23) — prefetch_launch / prefetch_take.

When several plan tasks are ready at once, the orchestrator starts their
coder calls together so a batching server (Splash, LM Studio --parallel)
serves them concurrently. Only the model CALL overlaps: replies are applied,
gated, tested and committed one task at a time, and a prefetched reply is
used only when the prompt run_coder builds at consume time is byte-identical
to the one that produced it.

These tests drive the REAL functions (extracted from orchestrate.sh at run
time, never copied) against a fake coder that records how many calls were in
flight at once. They prove: calls truly overlap; a reused reply means no
second call; any prompt change discards the prefetch and calls fresh;
SWBP_PARALLEL_CODERS=1 (the default) never prefetches; no-edit files and
retried tasks are never prefetched.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

HARNESS = r'''
set -euo pipefail
REPO="$1"; PAR="$2"; SCENARIO="$3"
mkdir -p scripts/.approved .opencode/prompts calls running
cp "$REPO/scripts/repair_history.py" "$REPO/scripts/source_paths.py" "$REPO/scripts/apply-edit-blocks.py" "$REPO/scripts/check-swallowed-errors.py" scripts/
: > .opencode/prompts/coder.md

# Fake coder: 1 s per call; records peak concurrency and the target file.
cat > scripts/llm-call.sh <<'STUB'
#!/usr/bin/env bash
prompt=$(cat)
# reap scenario: a call that never returns on its own, with a uniquely named
# child process the test can look for after cancellation.
[ -f hang ] && sleep "$HANG_MARK"
target=$(printf '%s\n' "$prompt" | sed -n 's/^Write EXACTLY one file: \([^ ]*\) .*/\1/p' | head -1)
touch "running/$$"
ls running | wc -l | tr -d ' ' >> calls/concurrency
printf '%s\n' "$target" >> calls/targets
sleep 1
rm -f "running/$$"
printf '=== FILE: %s ===\nVALUE = 1\n=== END FILE ===\n' "$target"
STUB
chmod +x scripts/llm-call.sh
cat > scripts/phase-gate.sh <<'STUB'
#!/usr/bin/env bash
exit 0
STUB
chmod +x scripts/phase-gate.sh

# Plan: T1, T2, T3 independent; T3's file is declared no-edit.
cat > plan.json <<'JSON'
{"tasks": [
  {"id": "T1", "file": "src/a.py", "depends_on": [], "brief": "make a"},
  {"id": "T2", "file": "src/b.py", "depends_on": [], "brief": "make b"},
  {"id": "T3", "file": "src/c.py", "depends_on": [], "brief": "make c"}
]}
JSON
echo '{"no_edit_files": ["src/c.py"]}' > scripts/.approved/contracts.json
cat > scripts/validate-plan.py <<'PY'
import json, sys
a = sys.argv[1:]
t = {x["id"]: x for x in json.load(open("plan.json"))["tasks"]}[a[a.index("--task") + 1]]
v = t[a[a.index("--field") + 1]]
print("\n".join(v) if isinstance(v, list) else v)
PY

git init -q .
git -c user.email=t@t -c user.name=t add -A
git -c user.email=t@t -c user.name=t commit -qm fixture

PLANE_DIR=$(pwd -P); STATE_DIR=".pipeline-state"; TASK_STATE="$STATE_DIR/tasks"
LOG_DIR="$STATE_DIR/logs"; BRIEF_DIR="$STATE_DIR/briefs"; PREFETCH_DIR="$STATE_DIR/prefetch"
APPROVED="scripts/.approved"; AGENT_TIMEOUT=60; FROZEN_V="7"; CODER_ARCHIVE_DIR=".coder-archive"
SWBP_CODER_EDIT_MAX_OUTPUT=4096; SWBP_PARALLEL_CODERS="$PAR"; DELTA_SCOPED=0; AFFECTED_IDS=""
TOPO="T1 T2 T3"
mkdir -p "$TASK_STATE" "$LOG_DIR" "$BRIEF_DIR"
die() { echo "FAIL: $*" >&2; exit 1; }
read_state()  { [ -f "$STATE_DIR/$1" ] && cat "$STATE_DIR/$1" || true; }
write_state() { printf '%s\n' "$2" > "$STATE_DIR/$1"; }
tstat()     { [ -f "$TASK_STATE/$1.status" ] && cat "$TASK_STATE/$1.status" || echo pending; }
set_counter() { printf "%s\n" "$3" > "$TASK_STATE/$1.$2"; }
counter()   { [ -f "$TASK_STATE/$1.$2" ] && cat "$TASK_STATE/$1.$2" || echo 0; }
set_tstat() { printf '%s\n' "$2" > "$TASK_STATE/$1.status"; }
mark() { printf '%s\n' "$1" >> marks; }
extract() {
  local body
  body=$(sed -n "/^$1() {/,/^}/p" "$REPO/scripts/orchestrate.sh")
  printf '%s\n' "$body" | grep -q '^}' || { echo "cannot extract $1" >&2; exit 65; }
  printf '%s\n' "$body"
}
for f in build_context interface_context shape_context prototype_context coder_conventions coder_prompt coder_instr task_attempt_brief task_no_edit prefetch_launch prefetch_take prefetch_reap run_coder; do
  eval "$(extract "$f")"
done

take() {  # the DAG loop's sequence for one task: brief, launch others, code
  local id="$1" file="$2"
  local brief; brief=$(task_attempt_brief "$id" "$file")
  prefetch_launch "$id"
  run_coder "$id" "$file" "$brief" 1 || echo "CODER_FAIL $id: $CODER_EVIDENCE"
  set_tstat "$id" done   # as the DAG loop does after acceptance
}

case "$SCENARIO" in
  overlap)
    take T1 src/a.py
    take T2 src/b.py ;;
  mismatch)
    brief=$(task_attempt_brief T1 src/a.py); prefetch_launch T1
    # T2's brief is revised after its prefetch started: the prompt differs.
    printf 'make b differently\n' > "$BRIEF_DIR/T2"; printf '7\n' > "$BRIEF_DIR/T2.spec_version"
    run_coder T1 src/a.py "$brief" 1; set_tstat T1 done
    take T2 src/b.py ;;
  retry)
    printf '1\n' > "$TASK_STATE/T2.strikes"
    take T1 src/a.py ;;
  reap)
    : > hang
    prefetch_launch T1          # starts T2's call in the background
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      pgrep -f "sleep $HANG_MARK" >/dev/null && break; sleep 0.3
    done
    echo "STARTED=$( { pgrep -f "sleep $HANG_MARK" || true; } | wc -l | tr -d ' ')"
    prefetch_reap
    survivors=0
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      survivors=$( { pgrep -f "sleep $HANG_MARK" || true; } | wc -l | tr -d ' ')
      [ "$survivors" = 0 ] && break; sleep 0.3
    done
    echo "SURVIVORS=$survivors"
    pkill -f "sleep $HANG_MARK" 2>/dev/null || true
    exit 0 ;;
esac
prefetch_reap
echo "CALLS=$(wc -l < calls/targets | tr -d ' ')"
echo "PEAK=$(sort -n calls/concurrency | tail -1)"
echo "TARGETS=$(tr '\n' ',' < calls/targets)"
echo "REUSED=$(grep -c 'prefetched reply reused' marks 2>/dev/null || echo 0)"
echo "FILES=$(ls src/a.py src/b.py src/c.py 2>/dev/null | tr '\n' ',')"
'''


def _run(tmp_path: Path, par: int, scenario: str, env: dict | None = None,
         dirname: str = "") -> dict:
    work = tmp_path / (dirname or f"w-{par}-{scenario}")
    work.mkdir()
    script = work / "harness.sh"
    script.write_text(HARNESS)
    r = subprocess.run(["bash", str(script), str(REPO), str(par), scenario],
                       cwd=work, capture_output=True, text=True, timeout=120,
                       env={**os.environ, **(env or {})})
    assert r.returncode == 0, (r.stdout, r.stderr)
    out = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    return out


def test_ready_tasks_are_coded_concurrently_and_the_reply_is_reused(tmp_path):
    out = _run(tmp_path, 4, "overlap")
    # T1 (sequential) and T2 (prefetched) ran at the same time; T2 was not
    # called a second time; T3 (no-edit) was never sent to the coder.
    assert out["PEAK"] == "2"
    assert out["CALLS"] == "2"
    assert sorted(out["TARGETS"].strip(",").split(",")) == ["src/a.py", "src/b.py"]
    assert out["REUSED"] == "1"
    assert out["FILES"] == "src/a.py,src/b.py,"


def test_a_changed_prompt_discards_the_prefetch_and_calls_fresh(tmp_path):
    out = _run(tmp_path, 4, "mismatch")
    # Prefetch for src/b.py was made with the OLD brief; run_coder built a
    # different prompt, so the reply was discarded and src/b.py called again.
    assert out["CALLS"] == "3"
    assert out["REUSED"] == "0"
    assert out["FILES"] == "src/a.py,src/b.py,"


def test_default_setting_never_prefetches(tmp_path):
    out = _run(tmp_path, 1, "overlap")
    assert out["PEAK"] == "1"
    assert out["CALLS"] == "2"
    assert out["REUSED"] == "0"


def test_retried_tasks_are_not_prefetched(tmp_path):
    out = _run(tmp_path, 4, "retry")
    # T2 already has a strike: its next prompt carries the failure feedback,
    # so it is left to the sequential path.
    assert out["TARGETS"] == "src/a.py,"
    assert out["PEAK"] == "1"


def test_orchestrate_wires_prefetch_into_the_dag_loop_and_exit():
    src = (REPO / "scripts" / "orchestrate.sh").read_text()
    loop = src[src.index('echo "=== Phase: task DAG ==="'):]
    lines = [line.strip() for line in loop.splitlines()]
    brief = lines.index('attempt_brief=$(task_attempt_brief "$id" "$file")')
    assert lines[brief + 1] == 'prefetch_launch "$id"'
    assert 'SWBP_PARALLEL_CODERS="${SWBP_PARALLEL_CODERS:-}"' in src
    assert "SWBP_PARALLEL_CODERS_MAX=8" in src
    exit_fn = src[src.index("record_exit() {"):]
    assert "prefetch_reap" in exit_fn[:400]


# ---------------------------------------------------------------------------
# D-187 amend — the fan-out ceiling: a value on the run wins, else the coder
# model's `parallel_coders` in model-profiles.toml, else 1; 1..8 only.
# ---------------------------------------------------------------------------

RESOLVE = r'''
set -euo pipefail
REPO="$1"
SWBP_PARALLEL_CODERS_MAX=8
body=$(sed -n "/^resolve_parallel_coders() {/,/^}/p" "$REPO/scripts/orchestrate.sh")
printf '%s\n' "$body" | grep -q '^}' || { echo "cannot extract" >&2; exit 65; }
eval "$body"
resolve_parallel_coders
'''


def _resolve(tmp_path: Path, env_value=None, coder_env=None,
             models_env_model="splash", profile_value=None):
    home = tmp_path / "home"
    cfg = home / ".config" / "sw-dev-blueprint"
    cfg.mkdir(parents=True, exist_ok=True)
    if models_env_model:
        (cfg / "models.env").write_text(f"SWBP_CODER_MODEL={models_env_model}\n")
    prof = '["splash"]\nmax_output_tokens = 20480\n'
    if profile_value is not None:
        prof += f"parallel_coders = {profile_value}\n"
    prof += '\n["other"]\nparallel_coders = 2\n'
    (cfg / "model-profiles.toml").write_text(prof)
    script = tmp_path / "resolve.sh"
    script.write_text(RESOLVE)
    env = {"HOME": str(home),
           "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"]}
    if env_value is not None:
        env["SWBP_PARALLEL_CODERS"] = env_value
    if coder_env is not None:
        env["SWBP_CODER_MODEL"] = coder_env
    return subprocess.run(["bash", str(script), str(REPO)], capture_output=True,
                          text=True, env=env)


def test_fanout_value_on_the_run_wins_over_the_model_default(tmp_path):
    r = _resolve(tmp_path, env_value="3", profile_value=4)
    assert (r.returncode, r.stdout.strip()) == (0, "3"), r.stderr


def test_fanout_defaults_to_the_coder_models_profile(tmp_path):
    r = _resolve(tmp_path, profile_value=4)
    assert (r.returncode, r.stdout.strip()) == (0, "4"), r.stderr


def test_fanout_follows_a_per_run_coder_model_override(tmp_path):
    r = _resolve(tmp_path, coder_env="other", profile_value=4)
    assert (r.returncode, r.stdout.strip()) == (0, "2"), r.stderr


def test_fanout_is_one_without_any_setting(tmp_path):
    r = _resolve(tmp_path)
    assert (r.returncode, r.stdout.strip()) == (0, "1"), r.stderr


def test_fanout_above_eight_is_refused_from_either_source(tmp_path):
    on_run = _resolve(tmp_path, env_value="9")
    assert on_run.returncode != 0 and "maximum is 8" in on_run.stderr
    in_profile = _resolve(tmp_path, profile_value=12)
    assert in_profile.returncode != 0 and "maximum is 8" in in_profile.stderr


def test_fanout_must_be_a_whole_number(tmp_path):
    for bad in ("0", "abc", "2.5"):
        r = _resolve(tmp_path, env_value=bad)
        assert r.returncode != 0 and "whole number from 1 to 8" in r.stderr, bad


def test_fanout_is_resolved_before_the_task_loop():
    src = (REPO / "scripts" / "orchestrate.sh").read_text()
    call = src.index('SWBP_PARALLEL_CODERS=$(resolve_parallel_coders)')
    assert src.index("resolve_parallel_coders() {") < call
    assert call < src.index("while :; do", src.index('echo "=== Phase: task DAG ==="'))


def test_reap_kills_the_whole_call_tree(tmp_path):
    """Cancelling a prefetch must stop the model call itself, not just the
    background subshell that launched it. Killing only the subshell left the
    `timeout` wrapper and the llm-call client running for up to
    AGENT_TIMEOUT after the run ended, still holding a model-server slot."""
    mark = f"{4000 + os.getpid() % 1000}.{os.getpid() % 997 + 1}"
    out = _run(tmp_path, 4, "reap", env={"HANG_MARK": mark})
    assert out["STARTED"] == "1", out
    assert out["SURVIVORS"] == "0", out


def test_plane_paths_with_a_space_still_work(tmp_path):
    """Helper paths are built from PLANE_DIR, which is a cache or checkout
    path the operator does not control (e.g. a home directory with a space).
    Every expansion must be quoted, or the coder call and the lane gate are
    invoked with a split path."""
    out = _run(tmp_path, 4, "overlap", dirname="plane dir with space")
    assert out["CALLS"] == "2", out
    assert out["FILES"] == "src/a.py,src/b.py,", out
