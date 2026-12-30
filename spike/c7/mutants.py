"""Planted faults for C7b. usage: mutants.py PLANE APP_DIR BASE_PLANE"""
import shutil, subprocess, sys, tempfile
from pathlib import Path
plane, app, base = (Path(a) for a in sys.argv[1:4])
M = {
 "M1 schedule prints id as fingerprint": ("scripts/validate-plan.py",
    "print(f\"{tid}\\t{fingerprint(task)}\\t", "print(f\"{tid}\\t{tid}\\t"),
 "M2 schedule drops depends_on": ("scripts/validate-plan.py",
    "{' '.join(task['depends_on'])}\")", "\")"),
 "M3 broken plan no longer stops the run": ("scripts/orchestrate.sh",
    '--schedule) || die "plan invalidated mid-run"', '--schedule) || true'),
 "M4 view reused across passes": ("scripts/orchestrate.sh",
    '  SCHEDULE=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --schedule) || die "plan invalidated mid-run"',
    '  if [ -z "${SCHEDULE:-}" ]; then SCHEDULE=$(python3 "$PLANE_DIR/scripts/validate-plan.py" --schedule) || die "plan invalidated mid-run"; fi'),
 "M5 done task read against its deps": ("scripts/orchestrate.sh",
    '      fp_now=${PLAN_FP[$id]}\n', '      fp_now=${PLAN_DEPS[$id]}\n'),
 "M6 schedule in file order, not topological": ("scripts/validate-plan.py",
    "        for tid in order:\n            task = by_id[tid]\n",
    "        for task in plan['tasks']:\n            tid = task['id']\n"),
}
for name, (f, old, new) in M.items():
    with tempfile.TemporaryDirectory() as td:
        mp = Path(td) / "plane"; shutil.copytree(plane / "scripts", mp / "scripts")
        p = mp / f; s = p.read_text(); assert s.count(old) == 1, name; p.write_text(s.replace(old, new))
        st = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                             str(mp / "scripts/selftest/selftest_schedule_view.py")], capture_output=True, text=True)
        eq = subprocess.run([sys.executable, str(Path(__file__).parent / "equiv_pass.py"), str(base), str(mp), str(app)],
                            capture_output=True, text=True)
        fails = [l.split("::")[1].split()[0] for l in st.stdout.splitlines() if l.startswith("FAILED")]
        print(f"{name:42} selftest: {'KILLED ' + str(len(fails)) + ' failing' if st.returncode else 'survived'}"
              f" | real-plan pass harness: {'KILLED' if eq.returncode else 'survived'}")
        if fails: print("    ", ", ".join(fails)[:200])
