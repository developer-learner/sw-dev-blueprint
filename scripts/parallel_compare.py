#!/usr/bin/env python3
"""Compare parallel regression workers with a finished milestone (D-295). Trial only.

  parallel_compare.py run     --app <path> [--vm NAME] [--workers N]
  parallel_compare.py summary --app <path>

Nothing in the pipeline calls this file or reads its result, and it cannot turn
a result green or red: `run` starts only after a milestone was accepted with a
full test run on record (readiness, D-247), and works on throwaway clones.

On the host, `run` sends the tested commit and the milestone's own builder to a
VM. There the whole suite runs once in one sandbox and once spread over N, each
sandbox being the unchanged scripts/sandbox-run.sh on its own clone. Whole test
files go to a worker, never parts of one. A comparison agrees only when both
runs executed exactly the frozen tests the milestone executed, once each, with
the same outcome per test.

Records go to <git dir>/swbp-speed/parallel-compare.jsonl, shared by all of an
app's worktrees. Turning parallel tests on is a separate decision for the CEO,
after TRIAL_MILESTONES comparisons at DEFAULT_WORKERS workers.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_WORKERS = 9
CPUS_FOR_DEFAULT = 16           # measured 2026-12-23: nine workers need sixteen processors
TRIAL_MILESTONES = 5
REPORT = ".cache/test-report.json"
PROBLEMS = ("missing", "unexpected", "duplicated", "not_passed", "stopped", "bad_exit")


class Refused(Exception):
    """The comparison cannot be made; the message says why."""


# --- in the VM -------------------------------------------------------------
def partition(seconds: dict[str, float], workers: int) -> list[list[str]]:
    """Whole files, longest first, each to the least loaded worker. No empty worker:
    one without files would run the whole suite."""
    loads: list[float] = [0.0] * workers
    parts: list[list[str]] = [[] for _ in range(workers)]
    for file in sorted(seconds, key=lambda f: (-seconds[f], f)):
        i = loads.index(min(loads))
        loads[i] += seconds[file]
        parts[i].append(file)
    return [sorted(p) for p in parts if p]


def pipeline_active() -> bool:
    # [^ ] and not \S: the pgrep of macOS does not know \S.
    found = subprocess.run(["pgrep", "-f", r"^(/[^ ]*/)?(ba)?sh [^ ]*scripts/(orchestrate|refreeze)\.sh"],
                           capture_output=True, text=True)
    return bool(found.stdout.strip())


class Watch:
    """CPU and memory of the VM while a suite runs. Stops the comparison, and only
    its own containers, when memory or disk runs short or a real build starts."""

    def __init__(self, work: Path) -> None:
        self.work, self.stopped = work, ""
        self.on = Path("/proc/stat").is_file()
        self.peak = 0.0
        self.done = threading.Event()

    @staticmethod
    def cpu() -> tuple[int, int]:
        v = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
        return sum(v), v[3] + v[4]

    @staticmethod
    def memory() -> tuple[float, float]:
        rows = (line.split() for line in Path("/proc/meminfo").read_text().splitlines())
        kb = {row[0].rstrip(":"): int(row[1]) for row in rows}
        return (kb["MemTotal"] - kb["MemAvailable"]) / 2**20, kb["MemTotal"] / 2**20

    def reason_to_stop(self) -> str:
        used, total = self.memory()
        self.peak = max(self.peak, used)
        if total - used < 0.08 * total:
            return f"only {total - used:.1f} GiB of VM memory left"
        if shutil.disk_usage(self.work).free < 1.5 * 2**30:
            return "less than 1.5 GiB of VM disk left"
        return "a pipeline run started" if pipeline_active() else ""

    def stop_own_containers(self) -> None:
        ids = subprocess.run(["podman", "ps", "-q"], capture_output=True, text=True).stdout.split()
        if not ids:
            return
        shown = subprocess.run(["podman", "inspect", "--format", "{{.ID}}{{range .Mounts}}\t{{.Source}}{{end}}", *ids],
                               capture_output=True, text=True).stdout
        mine = [row.split("\t")[0] for row in shown.splitlines()
                if any(self.work in Path(source).parents for source in row.split("\t")[1:])]
        if mine:
            subprocess.run(["podman", "kill", *mine], capture_output=True)

    def watch(self) -> None:
        while not self.done.wait(1.0):
            if not self.stopped and (why := self.reason_to_stop()):
                self.stopped = why
            if self.stopped:
                self.stop_own_containers()

    def __enter__(self) -> "Watch":
        if self.on:
            self.first = self.cpu()
            self.thread = threading.Thread(target=self.watch, daemon=True)
            self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.done.set()
        if self.on:
            self.thread.join()
            total, idle = self.cpu()
            self.average = round(100 * (1 - (idle - self.first[1]) / max(1, total - self.first[0])), 1)

    def summary(self) -> dict[str, float | None]:
        return {"cpu_avg_pct": self.average, "mem_peak_gib": round(self.peak, 2)} if self.on else {}


def sandbox(builder: Path, clone: Path, files: list[str]) -> dict:
    """The milestone verdict's own command, on one clone."""
    verdict = [sys.executable, str(builder / "scripts/test-verdict.py")]
    (clone / ".cache").mkdir(exist_ok=True)
    subprocess.run([*verdict, "prepare"], cwd=clone, check=True, capture_output=True)
    begun = time.monotonic()
    rc = subprocess.run(
        [str(builder / "scripts/sandbox-run.sh"), "--rw", ".cache", "--", "pytest", "-p", "no:cacheprovider",
         "-p", "swbp_page_errors", "-p", "swbp_hung_test", "--rootdir=.", "--json-report",
         f"--json-report-file={REPORT}", *files], cwd=clone, capture_output=True).returncode
    result = {"rc": rc, "seconds": time.monotonic() - begun, "tests": [], "stopped": ""}
    if (clone / REPORT).is_file():
        rows = json.loads((clone / REPORT).read_text())["tests"]
        result["tests"] = [(t["nodeid"], t["outcome"],
                            sum(t.get(p, {}).get("duration", 0) for p in ("setup", "call", "teardown"))) for t in rows]
    else:
        why = subprocess.run([*verdict, "interrupted"], cwd=clone, capture_output=True, text=True).stdout.strip()
        result["stopped"] = why or f"no report (exit {rc})"
    return result


def suite(work: Path, clones: list[Path], plan: list[list[str]]) -> dict:
    """One full suite over len(plan) sandboxes, judged on what ran, not on exit codes alone."""
    begun = time.monotonic()
    with Watch(work) as watch, ThreadPoolExecutor(len(plan)) as pool:
        parts = list(pool.map(lambda job: sandbox(work / "builder", *job), zip(clones, plan, strict=True)))
        wall = time.monotonic() - begun
    if watch.stopped:
        raise Refused(f"stopped safely: {watch.stopped}. Nothing was recorded; run it again later")
    ran = [t for p in parts for t in p["tests"]]
    count = Counter(n for n, _, _ in ran)
    frozen = {n.strip() for n in (clones[0] / "scripts/.approved/test-nodeids").read_text().split("\n") if n.strip()}
    return {"workers": len(plan), "seconds": round(wall, 1), "load": watch.summary(),
            "missing": sorted(frozen - set(count)), "unexpected": sorted(set(count) - frozen),
            "duplicated": sorted(n for n, times in count.items() if times > 1),
            "not_passed": {n: o for n, o, _ in ran if o != "passed"},
            "stopped": [p["stopped"] for p in parts if p["stopped"]],
            "bad_exit": [p["rc"] for p in parts if p["rc"] not in (0, 1)],
            "ids": sorted(count), "times": {n: s for n, _, s in ran}}


def worker(a: argparse.Namespace) -> int:
    """VM side: prints one JSON line."""
    work = a.work.resolve()
    try:
        if a.workers == DEFAULT_WORKERS and (os.cpu_count() or 1) < CPUS_FOR_DEFAULT and not a.any_cpus:
            raise Refused(f"{a.workers} workers need {CPUS_FOR_DEFAULT} processors; this VM has {os.cpu_count()}")
        if pipeline_active():
            raise Refused("a pipeline run is active in this VM; it goes first")
        # The one-worker run has a clone of its own: files it leaves behind (.cache is
        # writable) must not reach a worker, or they hide a test that needs them.
        single, clones = work / "one", [work / f"w{i + 1}" for i in range(a.workers)]
        for clone in (single, *clones):
            subprocess.run(["git", "clone", "-q", "--no-checkout", str(work / "app.bundle"), str(clone)], check=True)
            subprocess.run(["git", "checkout", "-q", "--detach", a.rev], cwd=clone, check=True)
        # Build the image first if this VM lacks it; that is not test time.
        subprocess.run([str(work / "builder/scripts/sandbox-run.sh"), "--", "true"], cwd=single,
                       check=True, capture_output=True)
        one = suite(work, [single], [["tests/"]])
        seconds: dict[str, float] = {}
        for node, took in one["times"].items():
            seconds[node.split("::")[0]] = seconds.get(node.split("::")[0], 0.0) + took
        if not seconds:
            raise Refused(f"the one-worker run produced no results: {one['stopped']}")
        plan = partition(seconds, a.workers)
        many = suite(work, clones[:len(plan)], plan)
    except Refused as why:
        print(json.dumps({"refused": str(why)}))
        return 0
    for run in (one, many):
        run.pop("times")
    print(json.dumps({"one": one, "many": many, "cpus": os.cpu_count()}))
    return 0


# --- on the host -----------------------------------------------------------
def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def records_dir(app: Path) -> Path:
    """Outside the working tree and shared by every worktree of the app."""
    return Path(git(app, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "swbp-speed"


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def accepted_run(app: Path) -> dict:
    """The milestone's own full-run record, or a refusal."""
    path = app / ".measurement/readiness.json"
    try:
        envelope = json.loads(path.read_text())
        record = envelope["record"]
        intact = envelope["checksum"] == digest(record)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Refused(f"no readable full-run record in {app} ({type(exc).__name__})") from exc
    if not intact:
        raise Refused("the full-run record is damaged")
    if record.get("phase") != "final" or record.get("scope") not in ("full", "fallback"):
        raise Refused("the last milestone has no finished full test run to compare with "
                      f"(scope {record.get('scope')}, phase {record.get('phase')})")
    return record


def judge(official: dict, result: dict) -> tuple[bool, list[str]]:
    """Agree only when the parallel run proves the same thing about the same tests."""
    one, many = result["one"], result["many"]
    differences = [f"{key}: one worker {one[key]}, {many['workers']} workers {many[key]}"
                   for key in PROBLEMS if one[key] != many[key]]
    differences += [f"{many['workers']} workers: {key} {many[key]}" for key in ("missing", "unexpected", "duplicated", "stopped", "bad_exit")
                    if many[key] and one[key] == many[key]]
    for name, run in (("one worker", one), (f"{many['workers']} workers", many)):
        if digest(run["ids"]) != official["cases"]:
            differences.append(f"{name}: not the set of tests the milestone ran")
        if (not run["not_passed"]) != bool(official["clean"]):
            differences.append(f"{name}: {len(run['not_passed'])} test(s) not passed, the milestone's run was "
                               f"{'clean' if official['clean'] else 'not clean'}")
    return not differences, differences


def vm_sh(vm: str, script: str) -> subprocess.CompletedProcess[str]:
    if home := os.environ.get("SWBP_VM_FAKE_HOME"):       # self-tests: the "VM" is a local folder
        return subprocess.run(["bash", "-c", script], cwd=home, env={**os.environ, "HOME": home},
                              capture_output=True, text=True)
    return subprocess.run(["limactl", "shell", "--workdir", "/", vm, "bash", "-lc", script],
                          capture_output=True, text=True)


def vm_put(vm: str, source: Path, target: str) -> None:
    if os.environ.get("SWBP_VM_FAKE_HOME"):
        shutil.copy(source, target)
    else:
        subprocess.run(["limactl", "copy", str(source), f"{vm}:{target}"], check=True, capture_output=True)


def compare(a: argparse.Namespace) -> int:
    app = a.app.resolve()
    official = accepted_run(app)
    tested, builder, spec = official["tested"], official["identity"]["builder"], official["identity"]["spec"]
    made = vm_sh(a.vm, 'mkdir -p "$HOME/swbp-compare" && mktemp -d "$HOME/swbp-compare/run.XXXXXX"')
    if made.returncode:
        raise Refused(f"VM {a.vm} is not reachable: {made.stderr.strip()[-200:]}")
    remote = made.stdout.strip().splitlines()[-1]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            git(app, "merge-base", "--is-ancestor", tested, "HEAD")
            git(app, "bundle", "create", "-q", f"{tmp}/app.bundle", "HEAD")
            git(HERE.parent, "archive", "-o", f"{tmp}/builder.tar", builder)
            for name in ("app.bundle", "builder.tar"):
                vm_put(a.vm, Path(tmp) / name, f"{remote}/{name}")
            vm_put(a.vm, Path(__file__).resolve(), f"{remote}/parallel_compare.py")
        where = shlex.quote(remote)
        ran = vm_sh(a.vm, f"set -e; cd {where}; mkdir builder; tar -xf builder.tar -C builder; "
                          f"python3 parallel_compare.py worker --work {where} --rev {tested} --workers {a.workers}"
                          + (" --any-cpus" if a.any_cpus else ""))
    finally:
        vm_sh(a.vm, f"rm -rf {shlex.quote(remote)}")
    if ran.returncode:
        raise Refused(f"the comparison did not finish: {(ran.stderr or ran.stdout).strip()[-400:]}")
    result = json.loads(ran.stdout.strip().splitlines()[-1])
    if "refused" in result:
        raise Refused(result["refused"])
    agrees, differences = judge(official, result)
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "spec": spec, "tested": tested, "builder": builder,
           "vm": a.vm, "cpus": result["cpus"], "asked_workers": a.workers, "agrees": agrees, "differences": differences,
           "tests": len(result["one"]["ids"]),
           **{name: {k: v for k, v in result[name].items() if k != "ids"} for name in ("one", "many")}}
    target = records_dir(app) / "parallel-compare.jsonl"
    target.parent.mkdir(exist_ok=True)
    with target.open("a", encoding="utf-8") as out:
        out.write(json.dumps(row, sort_keys=True) + "\n")
    print(f"v{spec}: {'agrees' if agrees else 'DISAGREES'}. {row['tests']} tests, one worker "
          f"{row['one']['seconds']} s, {row['many']['workers']} workers {row['many']['seconds']} s. "
          "The milestone's own result is unchanged.")
    for line in differences:
        print(f"  {line[:600]}")
    return 0


def summary(a: argparse.Namespace) -> int:
    path = records_dir(a.app.resolve()) / "parallel-compare.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []
    trial = [r for r in rows if r["asked_workers"] == DEFAULT_WORKERS and r["cpus"] >= CPUS_FOR_DEFAULT]
    specs = {r["spec"] for r in trial}
    for r in rows:
        print(f"v{r['spec']}  {r['at']}  one {r['one']['seconds']} s  {r['many']['workers']} workers "
              f"{r['many']['seconds']} s  {'agrees' if r['agrees'] else 'DISAGREES'}"
              f"{'' if r in trial else '  (not counted: other setup)'}")
    bad = sorted({r["spec"] for r in trial if not r["agrees"]})
    print(f"{len(specs)} of {TRIAL_MILESTONES} milestones compared at {DEFAULT_WORKERS} workers; "
          f"disagreements: {', '.join('v' + s for s in bad) or 'none'}. Production tests stay on one worker.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare parallel regression workers with a finished milestone (trial only).")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--app", type=Path, required=True)
    p.add_argument("--vm", default=os.environ.get("SWBP_COMPARE_VM") or os.environ.get("SWBP_VM_NAME") or "dev-vm")
    p.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p.add_argument("--any-cpus", action="store_true", help="run nine workers on a smaller VM; not counted in the trial")
    p.set_defaults(run=compare)
    p = sub.add_parser("summary")
    p.add_argument("--app", type=Path, required=True)
    p.set_defaults(run=summary)
    p = sub.add_parser("worker")
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--rev", required=True)
    p.add_argument("--workers", type=int, required=True)
    p.add_argument("--any-cpus", action="store_true")
    p.set_defaults(run=worker)
    a = parser.parse_args()
    try:
        return a.run(a)
    except Refused as why:
        print(f"parallel-compare: {why}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        print(f"parallel-compare: {' '.join(map(str, exc.cmd))[:200]} failed: {str(exc.stderr)[-300:]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
