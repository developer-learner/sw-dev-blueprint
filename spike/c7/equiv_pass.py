"""C7: run the scheduling pass of the task loop (extracted verbatim from each
orchestrate.sh) against stub task state; compare decisions old vs new.
usage: equiv_pass.py BASE_PLANE NEW_PLANE APP_DIR"""
import json, re, shutil, subprocess, sys, tempfile
from pathlib import Path
base, new, app = (Path(a) for a in sys.argv[1:4])

def section(plane):
    s = (plane / "scripts/orchestrate.sh").read_text()
    start = s.index('while :; do   # D-280')
    start = s.index("while :; do\n", start + 10) + len("while :; do\n")
    end = s.index('  [ -n "$NEXT" ] || break\n', start) + len('  [ -n "$NEXT" ] || break\n')
    body = s[start:end]
    decl = "declare -A PLAN_FP=() PLAN_DEPS=()\n" if "PLAN_FP" in body else ""
    return decl, body

HARNESS = r'''
set -euo pipefail
PLANE_DIR="$1"; TASK_STATE="$2"; BRIEF_DIR="$2/briefs"; COMPLETION_LEDGER_TOOL="$3"
die() { echo "DIE: $*"; exit 3; }
tstat() { cat "$TASK_STATE/$1.status" 2>/dev/null || echo pending; }
set_tstat() { echo "$2" > "$TASK_STATE/$1.status"; echo "SET $1 $2"; }
%s
while :; do
%s
  echo "NEXT=$NEXT"; break
done
for f in "$TASK_STATE"/*.status; do [ -e "$f" ] && echo "STATE $(basename "$f" .status)=$(cat "$f")"; done
for f in "$TASK_STATE"/*.fp; do [ -e "$f" ] && echo "FPFILE $(basename "$f")"; done
exit 0
'''

def scenario(name, d, ts, ids, fps):
    stale = ""
    def done(i, fp=True):
        (ts / f"{i}.status").write_text("done\n")
        if fp: (ts / f"{i}.fp").write_text(fps[i] + "\n")
    if name == "fresh": pass
    elif name == "half-done":
        for i in ids[:8]: done(i)
    elif name == "fp-changed":
        for i in ids[:8]: done(i)
        (ts / f"{ids[3]}.fp").write_text("0" * 64 + "\n")
    elif name == "fp-missing":
        for i in ids[:5]: done(i, fp=i != ids[2])
    elif name == "dep-escalated":
        for i in ids[:4]: done(i)
        (ts / f"{ids[4]}.status").write_text("escalated\n")
    elif name == "stale-recheck":
        for i in ids[:6]: done(i)
        stale = ids[1] + "\n"
    elif name == "all-done":
        for i in ids: done(i)
    elif name == "plan-broken":
        (d / "tasks/plan.json").write_text("{")
    return stale

ids = subprocess.run([sys.executable, str(new / "scripts/validate-plan.py"), "--schedule"], cwd=app,
                     capture_output=True, text=True, check=True).stdout.splitlines()
fps = {l.split("\t")[0]: l.split("\t")[1] for l in ids}; ids = list(fps)
ok = True
for name in ["fresh", "half-done", "fp-changed", "fp-missing", "dep-escalated", "stale-recheck", "all-done", "plan-broken"]:
    outs = []
    for plane in (base, new):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td); d = td / "app"; shutil.copytree(app, d, symlinks=True)
            ts = td / "ts"; ts.mkdir(); (ts / "briefs").mkdir()
            stale = scenario(name, d, ts, ids, fps)
            led = td / "ledger.py"; led.write_text(f"import sys\nsys.stdout.write({stale!r})\n")
            decl, body = section(plane)
            sh = td / "h.sh"; sh.write_text(HARNESS % (decl, body))
            r = subprocess.run(["bash", str(sh), str(plane), str(ts), str(led)], cwd=d, capture_output=True, text=True)
            outs.append((r.returncode, r.stdout, r.stderr.strip().splitlines()[-1:] if r.returncode else []))
    same = outs[0] == outs[1]; ok &= same
    nxt = [l for l in outs[1][1].splitlines() if l.startswith(("NEXT", "SET", "DIE", "task "))]
    print(f"{name:14} rc={outs[0][0]}/{outs[1][0]} {'SAME' if same else 'DIFF'}  {' | '.join(nxt)[:140]}")
    if not same: print(outs[0]); print(outs[1])
sys.exit(0 if ok else 1)
