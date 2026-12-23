#!/usr/bin/env python3
"""dashboard.py — the CEO dashboard for one app (D-237).

Writes <app>/.measurement/dashboard.html: one self-refreshing page that
answers, in plain language and in this order:

  1. Where are we?            stage, milestone, step progress
  2. Is it on track?          on track / slower than usual / stuck
  3. What is happening now?   one sentence
  4. Why is it slow?          only when it is
  5. Do you need to do anything?
  6. What has happened?       a short timeline

It only reads what the pipeline already writes: git history ([refreeze],
[plan], [task], [success] commits), .pipeline-state (task status, the
timings log, the exit log, escalations), scripts/.approved/VERSION and
tasks/plan.json. It never writes anywhere else, never gates anything, and a
missing source shows as "not known yet", never as an error.

Usage: dashboard.py [APP_ROOT]   (prints the page path)
"""

from __future__ import annotations

import html
import json
import os
import re
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

REFRESH_SECONDS = 15
STUCK_SECONDS = 10 * 60


@dataclass
class Event:
    when: int
    kind: str            # freeze | plan | attempt | success | other
    text: str
    version: int | None = None
    task: str | None = None
    attempt: int | None = None


@dataclass
class State:
    root: Path
    app: str
    version: int | None = None
    tasks: list[dict] = field(default_factory=list)
    status: dict[str, str] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    running: bool = False
    marks: list[tuple[str, int, str]] = field(default_factory=list)
    marks_age: float | None = None
    exit_line: dict[str, str] = field(default_factory=dict)
    escalation: Path | None = None
    lastfail: dict[str, str] = field(default_factory=dict)


# --- reading ---------------------------------------------------------------

def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def git_events(root: Path, limit: int = 600) -> list[Event]:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "log", f"-{limit}", "--format=%ct%x09%s"],
            capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    events = []
    for line in out.splitlines():
        when, _, subject = line.partition("\t")
        try:
            ts = int(when)
        except ValueError:
            continue
        if m := re.match(r"\[refreeze v(\d+)\]", subject):
            events.append(Event(ts, "freeze", subject, version=int(m[1])))
        elif m := re.match(r"\[success\] spec v(\d+)", subject):
            events.append(Event(ts, "success", subject, version=int(m[1])))
        elif m := re.match(r"\[task (T\d+)\] attempt (\d+)", subject):
            events.append(Event(ts, "attempt", subject, task=m[1], attempt=int(m[2])))
        elif subject.startswith("[plan]"):
            events.append(Event(ts, "plan", subject))
    return list(reversed(events))     # oldest first


def pid_alive(pid_file: Path) -> bool:
    try:
        pid = int(pid_file.read_text().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def load(root: Path) -> State:
    st = State(root=root, app=root.name)
    try:
        st.version = int(_read(root / "scripts/.approved/VERSION").strip())
    except ValueError:
        pass
    try:
        st.tasks = json.loads(_read(root / "tasks/plan.json")).get("tasks", [])
    except (ValueError, AttributeError):
        st.tasks = []
    state = root / ".pipeline-state"
    for f in (state / "tasks").glob("*.status"):
        st.status[f.stem] = _read(f).strip()
    for f in (state / "tasks").glob("*.lastfail"):
        st.lastfail[f.stem] = _read(f).strip()
    st.events = git_events(root)
    st.running = pid_alive(state / ".lockdir" / "pid")
    timings = state / "logs" / "timings.tsv"
    for line in _read(timings).splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            try:
                st.marks.append((parts[0], int(parts[1].rstrip("s")), parts[2]))
            except ValueError:
                pass
    if timings.is_file():
        st.marks_age = time.time() - timings.stat().st_mtime
    exits = _read(state / "logs" / "run-exit.log").splitlines()
    if exits:
        stamp, *parts = exits[-1].split("\t")
        st.exit_line["when"] = stamp
        for part in parts:
            key, _, value = part.partition("=")
            st.exit_line[key] = value
    batch = state / "escalations" / "BATCH.md"
    st.escalation = batch if batch.is_file() else None
    return st


# --- plain language --------------------------------------------------------

def file_name(st: State, task_id: str | None) -> str:
    for t in st.tasks:
        if t.get("id") == task_id:
            return Path(t.get("file", "")).name or task_id or "a step"
    return task_id or "a step"


def plain_mark(st: State, text: str) -> str:
    rules = [
        (r"coder (T\d+) attempt (\d+) start", lambda m: f"Writing {file_name(st, m[1])} (try {m[2]})"),
        (r"coder (T\d+) attempt (\d+): prefetched", lambda m: f"Writing {file_name(st, m[1])} (try {m[2]}, prepared in advance)"),
        (r"coder (T\d+) prefetch start", lambda m: f"Preparing {file_name(st, m[1])} in advance"),
        (r"task (T\d+) PASS", lambda m: f"Finished {file_name(st, m[1])}: its tests pass"),
        (r"task (T\d+) FAIL", lambda m: f"{file_name(st, m[1])} failed its tests; trying again or asking the engineering manager"),
        (r"tests start \(0 node", lambda m: "Running the full test suite"),
        (r"tests start", lambda m: "Checking the work against its tests"),
        (r"tests done \(rc=0\)", lambda m: "Tests passed"),
        (r"tests done", lambda m: "Tests found problems"),
        (r"mypy gate FAILED", lambda m: "The type check found errors"),
        (r"mypy gate", lambda m: "Type check passed"),
        (r"em-call start", lambda m: "The engineering manager is planning or diagnosing"),
        (r"em-call done", lambda m: "The engineering manager answered"),
        (r"em-call invalid", lambda m: "The engineering manager's answer was unusable; asking once more"),
        (r"pre-flight done", lambda m: "Checks before the build passed"),
        (r"run start", lambda m: "The build started"),
        (r"BUDGET-HALT", lambda m: "The build hit its time limit and stopped"),
        (r"existing-suite regression", lambda m: "Re-checking older features"),
    ]
    for pattern, render in rules:
        if m := re.search(pattern, text):
            return render(m)
    return text


def ago(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 90 * 60:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


def clock(ts: int) -> str:
    return time.strftime("%d %b %H:%M", time.localtime(ts))


# --- assessment ------------------------------------------------------------

def milestone_events(st: State) -> list[Event]:
    """Events since the last success before the newest freeze."""
    last_success = max((i for i, e in enumerate(st.events) if e.kind == "success"
                        and any(f.kind == "freeze" for f in st.events[i + 1:])),
                       default=-1)
    return st.events[last_success + 1:]


# D-287: which evidence still applies. The newest freeze or success is the state
# of the milestone. An escalation or a failed run from before it is history. When
# it cannot be dated, it counts as current, so a real request is never hidden.

def milestone_state(st: State) -> Event | None:
    return next((e for e in reversed(st.events) if e.kind in ("freeze", "success")), None)


def escalation_outstanding(st: State) -> bool:
    """The batch names its spec, and a newer frozen spec answers it, as in
    orchestrate.sh. For the same spec only a later success closes it."""
    if not st.escalation:
        return False
    named = re.match(r"# TPM escalation batch\b.*\bspec v(\d+)\s*$", _read(st.escalation).partition("\n")[0])
    version = int(named[1]) if named else None
    if version is not None and st.version is not None and version != st.version:
        return version > st.version
    state = milestone_state(st)
    if state is None or (version is not None and state.kind == "freeze"):
        return True
    try:
        return st.escalation.stat().st_mtime >= state.when
    except OSError:
        return True


def failure_current(st: State) -> bool:
    if st.exit_line.get("rc") in (None, "0"):
        return False
    state = milestone_state(st)
    try:
        ended = datetime.strptime(st.exit_line["when"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        ran = int(st.exit_line.get("elapsed", "0s").rstrip("s"))
    except ValueError:
        return True
    if state is None:
        return True
    # The run that landed the success can still exit with an error afterwards.
    return ended >= state.when if state.kind == "freeze" else ended - ran > state.when


def typical_run_seconds(st: State) -> float | None:
    durations, start = [], None
    for e in st.events:
        if e.kind == "plan":
            start = start or e.when
        elif e.kind == "success" and start:
            durations.append(e.when - start)
            start = None
        elif e.kind == "freeze":
            start = None
    return statistics.median(durations) if durations else None


def assess(st: State) -> dict:
    ms = milestone_events(st)
    freezes = [e for e in ms if e.kind == "freeze"]
    newest = st.events[-1] if st.events else None
    failed = failure_current(st)
    done = sum(1 for t in st.tasks if st.status.get(t.get("id")) == "done")
    total = len(st.tasks)
    a: dict = {"freezes": len(freezes), "done": done, "total": total, "why": [], "action": None}

    attempts: dict[str, int] = {}
    for e in ms:
        if e.kind == "attempt" and e.task:
            attempts[e.task] = max(attempts.get(e.task, 0), e.attempt or 0)

    if st.running:
        a["stage"] = "Building"
        a["stage_note"] = f"step {min(done + 1, total)} of {total}" if total else ""
        last = st.marks[-1][2] if st.marks else ""
        a["now"] = plain_mark(st, last) if last else "Starting up"
        elapsed = (st.marks[-1][1] if st.marks else 0) + (st.marks_age or 0)
        typical = typical_run_seconds(st)
        if st.marks_age is not None and st.marks_age > STUCK_SECONDS:
            a["track"], a["track_note"] = "stuck", f"nothing new for {ago(st.marks_age)}"
        elif typical and elapsed > 2 * typical:
            a["track"], a["track_note"] = "slower than usual", f"running {ago(elapsed)}; a typical build takes {ago(typical)}"
        elif typical:
            a["track"], a["track_note"] = "on track", f"running {ago(elapsed)}; a typical build takes {ago(typical)}"
        else:
            a["track"], a["track_note"] = "on track", f"running {ago(elapsed)}; no earlier builds to compare with yet"
    elif escalation_outstanding(st):
        a["stage"], a["stage_note"] = "Waiting for the TPM", "the build stopped on a question about the spec"
        a["now"] = "Nothing is running. The build is paused until the TPM answers."
        a["track"], a["track_note"] = "waiting", "the TPM has to answer first"
        a["action"] = ("No decision is needed from you. The TPM answers the batch at "
                       f"{st.escalation.relative_to(st.root)}, then re-freezes the spec. "
                       "If the TPM is not working on it yet, start it.")
    elif newest and newest.kind == "success" and not failed:
        a["done"] = a["total"]          # the success teardown clears task state
        a["stage"], a["stage_note"] = "Built", f"spec v{newest.version} passed its tests"
        a["now"] = "Nothing is running. The milestone is built."
        a["track"], a["track_note"] = "done", f"finished {clock(newest.when)}"
        a["action"] = "Yes. Check the app yourself against what you approved (prototype and PRD), then accept it or list the differences."
    elif failed:
        where = file_name(st, None)
        task = st.exit_line.get("task", "")
        if task and task != "<none>":
            where = Path(task).name
        a["stage"], a["stage_note"] = "Stopped", f"the build stopped while working on {where}"
        a["now"] = "Nothing is running."
        a["track"], a["track_note"] = "stuck", "stopped and waiting for a person"
        a["action"] = "Yes. The operator needs to look at why the build stopped (the run log says), then fix it and restart."
    elif newest and newest.kind == "freeze":
        a["stage"], a["stage_note"] = "Spec ready", f"spec v{newest.version} is frozen; the build has not started"
        a["now"] = "Nothing is running."
        a["track"], a["track_note"] = "waiting", "the build has not been started"
        a["action"] = "Yes, if you want it built now: start the build."
    elif milestone_state(st):
        a["stage"], a["stage_note"] = "Status unknown", "a build started, but nothing here records how it ended"
        a["now"] = "Nothing is running here."
        a["track"], a["track_note"] = "waiting", "the build may have been cut off, or be running on another machine"
    else:
        a["stage"], a["stage_note"] = "Not started", "no frozen spec yet"
        a["now"] = "Nothing is running."
        a["track"], a["track_note"] = "waiting", "no spec has been frozen yet"

    if len(freezes) > 2:
        a["why"].append(f"This milestone has needed {len(freezes)} versions of the spec "
                        f"(each repair after a stop costs a round with the TPM).")
    for task, n in sorted(attempts.items(), key=lambda kv: -kv[1]):
        if n >= 3:
            a["why"].append(f"{file_name(st, task)} has taken {n} tries.")
    for task, fail in st.lastfail.items():
        if st.status.get(task) != "done" and fail and a["stage"] != "Built":
            reason = re.sub(r"\s+", " ", fail)
            a["why"].append(f"The last try at {file_name(st, task)} failed: {reason[:220]}"
                            + ("…" if len(reason) > 220 else ""))
    return a


def timeline(st: State, limit: int = 20) -> list[tuple[str, str]]:
    rows = []
    for e in reversed(st.events):
        if e.kind == "freeze":
            text = f"Spec version {e.version} frozen"
        elif e.kind == "plan":
            text = "Build plan ready"
        elif e.kind == "attempt":
            text = f"{file_name(st, e.task)}: try {e.attempt} written"
        elif e.kind == "success":
            text = f"Built: all checks passed on spec v{e.version}"
        else:
            continue
        rows.append((clock(e.when), text))
        if len(rows) >= limit:
            break
    return rows


# --- rendering -------------------------------------------------------------

STYLE = """
:root { --bg:#f7f7f5; --card:#fff; --ink:#1d1d1f; --muted:#6e6e73; --line:#e5e5e2;
        --ok:#1f7a4d; --warn:#a15c00; --bad:#b3261e; --idle:#4b5563; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#161617; --card:#1f1f21; --ink:#f2f2f2; --muted:#a1a1a6; --line:#2e2e31;
          --ok:#4cc38a; --warn:#f0a43a; --bad:#ff6b5e; --idle:#9ca3af; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--ink);
       font:16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
main { max-width:760px; margin:0 auto; padding:28px 20px 60px; }
header { display:flex; justify-content:space-between; align-items:baseline; gap:12px; }
h1 { font-size:22px; margin:0; }
.updated { color:var(--muted); font-size:13px; }
section { background:var(--card); border:1px solid var(--line); border-radius:12px;
          padding:16px 18px; margin-top:14px; }
h2 { font-size:13px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted);
     margin:0 0 6px; font-weight:600; }
.big { font-size:20px; font-weight:600; }
.note { color:var(--muted); }
.pill { display:inline-block; padding:2px 10px; border-radius:999px; font-weight:600;
        font-size:15px; color:#fff; }
.on-track, .done { background:var(--ok); } .slower { background:var(--warn); }
.stuck { background:var(--bad); } .waiting { background:var(--idle); }
.bar { height:8px; background:var(--line); border-radius:4px; margin-top:8px; overflow:hidden; }
.bar > div { height:100%; background:var(--ok); }
ul { margin:6px 0 0; padding-left:20px; } li { margin:3px 0; }
table { width:100%; border-collapse:collapse; }
td { padding:5px 0; border-top:1px solid var(--line); vertical-align:top; }
td.t { color:var(--muted); white-space:nowrap; width:110px; font-size:14px; }
details { margin-top:8px; color:var(--muted); font-size:13px; }
pre { white-space:pre-wrap; word-break:break-word; }
"""


def render(st: State) -> str:
    a = assess(st)
    e = html.escape
    track_class = {"on track": "on-track", "slower than usual": "slower", "stuck": "stuck",
                   "done": "done"}.get(a["track"], "waiting")
    pct = int(100 * a["done"] / a["total"]) if a["total"] else 0
    progress = (f'<div class="note">{a["done"]} of {a["total"]} steps done</div>'
                f'<div class="bar"><div style="width:{pct}%"></div></div>') if a["total"] else ""
    why = ("<ul>" + "".join(f"<li>{e(w)}</li>" for w in a["why"]) + "</ul>") if a["why"] else \
        '<div class="note">Nothing is holding it up.</div>'
    action = (f'<div class="big">{e(a["action"])}</div>' if a["action"]
              else '<div class="big">No. Nothing needs you right now.</div>')
    rows = "".join(f'<tr><td class="t">{e(t)}</td><td>{e(x)}</td></tr>' for t, x in timeline(st))
    details_now = "\n".join(f"{t}  {s}s  {m}" for t, s, m in st.marks[-8:])
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="{REFRESH_SECONDS}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(st.app)}: {e(a["stage"])}</title>
<style>{STYLE}</style></head>
<body><main>
<header><h1>{e(st.app)}</h1><span class="updated">Updated {e(time.strftime("%H:%M:%S"))}; refreshes every {REFRESH_SECONDS} s</span></header>
<section><h2>Where are we?</h2>
<div class="big">{e(a["stage"])}</div><div class="note">{e(a.get("stage_note", ""))}</div>
{progress}</section>
<section><h2>Is it on track?</h2>
<span class="pill {track_class}">{e(a["track"])}</span> <span class="note">{e(a.get("track_note", ""))}</span></section>
<section><h2>What is happening now?</h2><div class="big">{e(a["now"])}</div>
<details><summary>Details</summary><pre>{e(details_now) or "no run log"}</pre></details></section>
<section><h2>Why is it slow?</h2>{why}</section>
<section><h2>Do you need to do anything?</h2>{action}</section>
<section><h2>What has happened</h2><table>{rows or '<tr><td>No history yet.</td></tr>'}</table></section>
</main></body></html>
"""


def write(root: Path, out: Path | None = None) -> Path:
    """Write atomically, so a refreshing browser never sees half a page."""
    out = out or root / ".measurement" / "dashboard.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / f".dashboard.{os.getpid()}.tmp"
    tmp.write_text(render(load(root)))
    os.replace(tmp, out)
    return out


def main(argv: list[str]) -> int:
    out = None
    if "--out" in argv:
        i = argv.index("--out")
        out = Path(argv[i + 1]).resolve()
        argv = argv[:i] + argv[i + 2:]
    root = Path(argv[0] if argv else ".").resolve()
    print(write(root, out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
