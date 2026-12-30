"""C7 equivalence: --schedule == --topo + per-task --field fingerprint/depends_on.
usage: equiv_schedule.py BASE_PLANE NEW_PLANE APP_DIR  (runs scenarios on copies)"""
import json, shutil, subprocess, sys, tempfile, time
from pathlib import Path
base, new, app = (Path(a) for a in sys.argv[1:4])

def run(plane, cwd, *args):
    return subprocess.run([sys.executable, str(plane / "scripts/validate-plan.py"), *args],
                          cwd=cwd, capture_output=True, text=True)

def old_view(cwd):
    t = run(base, cwd, "--topo")
    if t.returncode:
        return t.returncode, t.stderr, None, 1
    lines, calls = [], 1
    for tid in t.stdout.split():
        fp = run(base, cwd, "--task", tid, "--field", "fingerprint")
        dp = run(base, cwd, "--task", tid, "--field", "depends_on")
        calls += 2
        assert fp.returncode == 0 and dp.returncode == 0
        lines.append(f"{tid}\t{fp.stdout.strip()}\t{' '.join(dp.stdout.split())}")
    return 0, t.stderr, "\n".join(lines), calls

def new_view(cwd):
    r = run(new, cwd, "--schedule")
    if r.returncode:
        return r.returncode, r.stderr, None
    return 0, r.stderr, r.stdout.rstrip("\n")

def mutate(name, d):
    plan = d / "tasks/plan.json"
    p = json.loads(plan.read_text())
    if name == "unchanged":
        pass
    elif name == "changed-brief":
        p["tasks"][2]["brief"] += "\nAlso keep the public names stable."
    elif name == "changed-deps":
        t = p["tasks"][-1]; t["depends_on"] = sorted(set(t["depends_on"]) | {p["tasks"][0]["id"]})
    elif name == "reordered-tasks":
        p["tasks"].reverse()
    elif name == "stale-erd-version":
        p["erd_version"] = p.get("erd_version", 1) + 1
    elif name == "cycle":
        a, b = p["tasks"][0], p["tasks"][1]
        a["depends_on"] = [b["id"]]; b["depends_on"] = [a["id"]]
    elif name == "unknown-dep":
        p["tasks"][0]["depends_on"] = ["T999"]
    elif name == "bad-id":
        p["tasks"][0]["id"] = "X1"
    elif name == "malformed-json":
        plan.write_text("{not json"); return
    elif name == "missing-plan":
        plan.unlink(); return
    elif name == "missing-nodeids":
        (d / "scripts/.approved/test-nodeids").unlink()
    plan.write_text(json.dumps(p, indent=2))

ok = True
for name in ["unchanged", "changed-brief", "changed-deps", "reordered-tasks", "stale-erd-version",
             "cycle", "unknown-dep", "bad-id", "malformed-json", "missing-plan", "missing-nodeids"]:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "app"; shutil.copytree(app, d, symlinks=True)
        mutate(name, d)
        t0 = time.perf_counter(); orc, oerr, oout, calls = old_view(d); t1 = time.perf_counter()
        nrc, nerr, nout = new_view(d); t2 = time.perf_counter()
        same = (orc == 0) == (nrc == 0) and oout == nout and oerr == nerr
        ok &= same
        print(f"{name:18} old rc={orc} calls={calls:3} {1000*(t1-t0):7.0f} ms | new rc={nrc} 1 call {1000*(t2-t1):5.0f} ms | {'SAME' if same else 'DIFF'}")
        if not same:
            print("  old:", (oout or oerr)[:300]); print("  new:", (nout or nerr)[:300])
sys.exit(0 if ok else 1)
