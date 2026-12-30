"""C7 before/after: drive the scheduling pass through a whole clean run
(each pass's NEXT is marked done, its .fp written as the loop does) and
time the passes. usage: time_run.py PLANE APP_DIR [repeats]"""
import shutil, subprocess, sys, tempfile, time, resource
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import importlib.util
spec = importlib.util.spec_from_file_location("ep", Path(__file__).parent / "equiv_pass.py")
plane, app = Path(sys.argv[1]), Path(sys.argv[2]); reps = int(sys.argv[3]) if len(sys.argv) > 3 else 1
src = (Path(__file__).parent / "equiv_pass.py").read_text()
HARNESS = src.split("HARNESS = r'''")[1].split("'''")[0]
s = (plane / "scripts/orchestrate.sh").read_text()
st = s.index('while :; do   # D-280'); st = s.index("while :; do\n", st + 10) + len("while :; do\n")
en = s.index('  [ -n "$NEXT" ] || break\n', st) + len('  [ -n "$NEXT" ] || break\n')
body = s[st:en]; decl = "declare -A PLAN_FP=() PLAN_DEPS=()\n" if "PLAN_FP" in body else ""
walls, cpus, passes = [], [], 0
for _ in range(reps):
    with tempfile.TemporaryDirectory() as td:
        td = Path(td); d = td / "app"; shutil.copytree(app, d, symlinks=True)
        ts = td / "ts"; ts.mkdir(); (ts / "briefs").mkdir()
        led = td / "l.py"; led.write_text("")
        sh = td / "h.sh"; sh.write_text(HARNESS % (decl, body))
        r0 = resource.getrusage(resource.RUSAGE_CHILDREN); t0 = time.perf_counter(); passes = 0
        while True:
            r = subprocess.run(["bash", str(sh), str(plane), str(ts), str(led)], cwd=d, capture_output=True, text=True, check=True)
            passes += 1
            nxt = [l for l in r.stdout.splitlines() if l.startswith("NEXT=")]
            if not nxt or nxt[0] == "NEXT=": break
            tid = nxt[0][5:]
            (ts / f"{tid}.status").write_text("done\n")
            fp = subprocess.run([sys.executable, str(plane / "scripts/validate-plan.py"), "--task", tid, "--field", "fingerprint"], cwd=d, capture_output=True, text=True, check=True).stdout
            (ts / f"{tid}.fp").write_text(fp)  # the loop's post-accept write (unchanged by C7, timed for both)
        r1 = resource.getrusage(resource.RUSAGE_CHILDREN)
        walls.append(time.perf_counter() - t0); cpus.append(r1.ru_utime + r1.ru_stime - r0.ru_utime - r0.ru_stime)
print(f"{plane.name}: passes={passes} wall={sorted(walls)} cpu={sorted(cpus)}")
