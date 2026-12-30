"""Build the C7 workload: Nightshift's saved testchat app (job 0039, 17 tasks,
spec v163), with each task brief stripped of code so the plan passes the
current plan gate (the saved briefs predate D-319). Timing depends on the
plan's size and the frozen tests, not on brief wording.
usage: make_workload.py NIGHTSHIFT_CHECKOUT OUT_DIR BLUEPRINT_CHECKOUT"""
import json, re, shutil, subprocess, sys
from pathlib import Path
ns, out, bp = (Path(a) for a in sys.argv[1:4])
shutil.copytree(ns / "saved-work/jobs/0039/work/testchat", out)
subprocess.run(["git", "init", "-q"], cwd=out, check=True)
plan_path = out / "tasks/plan.json"
p = json.loads(plan_path.read_text())
for t in p["tasks"]:
    b = re.sub(r"(?m)^(<<<<<<< SEARCH|=======|>>>>>>> REPLACE|```.*)$", "", t["brief"])
    t["brief"] = b.replace("Reply with exactly these", "The file needs these").replace("SEARCH/REPLACE blocks", "changes")
plan_path.write_text(json.dumps(p, indent=2))
vp = [sys.executable, str(bp / "scripts/validate-plan.py")]
for _ in range(4):
    err = subprocess.run(vp, cwd=out, capture_output=True, text=True).stderr
    bad = set(re.findall(r"task (T\d+): brief", err))
    if not bad:
        break
    p = json.loads(plan_path.read_text())
    for t in p["tasks"]:
        if t["id"] in bad:
            t["brief"] = "\n".join(l for l in t["brief"].splitlines() if not re.search(
                r"[=(){}\[\]:;]\s*$|^\s{2,}\S|\bdef |\breturn\b|\bimport\b|^\s*[#@]|^_[A-Z_]+:", l))
    plan_path.write_text(json.dumps(p, indent=2))
r = subprocess.run(vp, cwd=out, capture_output=True, text=True)
print(r.stdout.strip(), r.stderr.strip()[:300])
subprocess.run(["git", "add", "-A"], cwd=out, check=True)
subprocess.run(["git", "-c", "user.email=c7@local", "-c", "user.name=c7", "commit", "-qm", "workload"], cwd=out, check=True)
