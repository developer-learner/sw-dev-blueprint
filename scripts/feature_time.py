#!/usr/bin/env python3
"""Time a feature from the business request to its acceptance (D-296). Report only.

  feature_time.py start  --app <path> --name <feature> [--at ISO] [--large] [--session ID]...
  feature_time.py accept --app <path> --name <feature> [--at ISO] [--rev REV] [--session ID]... [--spec N]...
  feature_time.py report --app <path> [--json]

One feature is one request, however many specs it takes. It stays open until the
CEO accepts it, so a spec that corrects it after a [success] still counts as
part of it. `start` is given the time of the request, `accept` the time of the
acceptance; both default to now.

Every moment between them is put in exactly one of these, first match wins:
  pipeline            a run was going (.measurement/counters, D-288)
  supervisor_tests    the supervisor ran tests outside the pipeline
  supervisor_other    the supervisor's other commands (reading, editing, copying)
  supervisor_thinking the supervisor was writing
  waiting_background  the supervisor waited for something else to finish
  waiting_user        the supervisor waited for the user
  not_recorded        no session covers it
`active` is all but the last two. Two measures cut across those:
  rework              active time that went into corrective specs
  duplicate_tests     tests repeated although the pipeline already had a clean
                      full run of the same code
Model usage (D-297) is counted apart: the supervisor's tokens from its session,
subagents included, and each pipeline role's calls from .measurement/llm-telemetry.jsonl.

A supervisor without a readable session (another tool, another machine) leaves
its time in not_recorded. It is never reported as zero effort.

Records go to <git dir>/swbp-speed/features.jsonl, shared by all worktrees of the
app. Sessions are read for times and command names; no text of them is stored.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
KINDS = ("pipeline", "supervisor_tests", "supervisor_other", "supervisor_thinking",
         "waiting_background", "waiting_user", "not_recorded")
IDLE = ("waiting_user", "not_recorded")
Span = tuple[float, float]


def _metrics():
    spec = importlib.util.spec_from_file_location("metrics_report", HERE / "metrics-report.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HERE))
    spec.loader.exec_module(module)
    return module


metrics = _metrics()


def stamp(text: str) -> float:
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (moment if moment.tzinfo else moment.astimezone()).timestamp()


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(app: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(app), *args], check=True, capture_output=True, text=True).stdout.strip()


def ledger(app: Path) -> Path:
    return Path(git(app, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "swbp-speed/features.jsonl"


def worktrees(app: Path) -> list[Path]:
    rows = git(app, "worktree", "list", "--porcelain").splitlines()
    return [p for row in rows if row.startswith("worktree ") and (p := Path(row[9:])).is_dir()]


# --- what the pipeline recorded ---------------------------------------------
def specs_between(app: Path, rev: str, begin: float, end: float, only: list[int]) -> list[dict]:
    """The freezes of this feature, oldest first, each with its first success."""
    log = git(app, "log", "--reverse", "--topo-order", "--no-merges",
              "--format=%ct%x1f%s%x1f%(trailers:key=Swbp-Refreeze-Kind,valueonly,separator=%x2c)%x1f%b%x1e", rev)
    specs: dict[int, dict] = {}
    for record in log.split("\x1e"):
        # str.strip() also removes these separators, so the last commit can lack fields.
        fields = [*record.strip("\n").split("\x1f"), "", "", ""]
        if not fields[0] or not begin <= int(fields[0]) <= end:
            continue
        at, subject, trailer, body = float(fields[0]), fields[1], fields[2], fields[3]
        found = re.match(r"\[(refreeze v|success\] spec v)(\d+)", subject)
        if not found or (only and int(found[2]) not in only):
            continue
        version = int(found[2])
        if found[1].startswith("refreeze"):
            kind, source = metrics.classify_refreeze(subject, body, trailer, index=len(specs))
            specs[version] = {"spec": version, "frozen": at, "accepted": None, "kind": kind, "kind_from": source}
        elif version in specs and specs[version]["accepted"] is None:
            specs[version]["accepted"] = at
    return sorted(specs.values(), key=lambda s: s["frozen"])


def recorded_runs(app: Path, versions: set[int], begin: float, end: float) -> list[dict]:
    """Every ended run of these specs, from all worktrees, once each."""
    rows = {row for tree in worktrees(app) if (path := tree / ".measurement/counters").is_file()
            for row in metrics.run_rows(path.read_text())}
    runs = []
    for row in sorted(rows):
        when, body = row.split("\t", 1)
        spec, took, rc = (re.search(p, body) for p in (r"\bspec=(\d+)", r"\belapsed=(\d+)s", r"^exit rc=(\d+)"))
        if spec and took and rc and int(spec[1]) in versions and begin <= stamp(when) <= end:
            runs.append({"spec": int(spec[1]), "from": stamp(when) - int(took[1]), "to": stamp(when), "ok": rc[1] == "0"})
    return runs


def full_runs(app: Path) -> list[dict]:
    """Clean full test runs on record: when, and of which commit."""
    found = {}
    for tree in worktrees(app):
        path = tree / ".measurement/readiness-history.jsonl"
        for line in path.read_text().splitlines() if path.is_file() else []:
            try:
                row = json.loads(line)
                if row["clean"] and row["scope"] in ("full", "fallback"):
                    found[(row["tested"], row["at"])] = {"tested": row["tested"], "at": row["at"] / 1e9}
            except (ValueError, KeyError, TypeError):
                continue
    return sorted(found.values(), key=lambda r: r["at"])


def already_proven(app: Path, at: float, runs: list[dict]) -> bool:
    """A clean full run existed and no commit has changed anything but documents since.
    Changes that were not committed at that moment cannot be seen."""
    earlier = [r for r in runs if r["at"] < at]
    if not earlier:
        return False
    since = git(app, "log", "--all", "--no-merges", "--format=", "--name-only", f"--since={iso(earlier[-1]['at'])}",
                f"--until={iso(at)}")
    return not any(name.startswith(("src/", "tests/")) for name in since.splitlines())


# --- what the supervisor's session recorded ---------------------------------
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\b", re.S)
RUNNER = re.compile(r"(?:^|[\s'\"(])(?:\S*/)?(?:pytest|playwright test|node --test)(?=[\s'\")]|$)(.*)", re.S)
# The word appears, but no test runs.
NOT_A_RUN = re.compile(r"\bimport\s+pytest|^\W*(?:grep|rg|which|cat|sed|ls|git|echo|command)\b|\bpip3? install\b|--version|--help|--collect-only")
PIPELINE = re.compile(r"(?:^|[\s'\"(])(?:\S*/)?(?:swbp orchestrate|orchestrate\.sh)(?=[\s'\")]|$)")


def runs_pipeline(command: str) -> bool:
    return any(PIPELINE.search(part) and not NOT_A_RUN.search(part)
               for part in re.split(r"[;&|\n]+", HEREDOC.sub("\n", command)))


def test_command(command: str) -> str:
    """'' (no tests), 'some' (named tests) or 'full' (the whole suite)."""
    scope = ""
    for part in re.split(r"[;&|\n]+", HEREDOC.sub("\n", command)):
        found = RUNNER.search(part)
        if not found or NOT_A_RUN.search(part):
            continue
        if not re.search(r"\.(py|js|mjs|ts)\b|::|(?:^|\s)-k\b", found[1]):
            return "full"
        scope = "some"
    return scope


def session_files(ids: list[str]) -> tuple[list[Path], list[str]]:
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    found, missing = [], []
    for name in ids:
        match = sorted(root.glob(f"*/{name}*.jsonl")) if re.fullmatch(r"[0-9a-f-]{8,36}", name) else []
        found += match[:1]
        missing += [] if match else [name]
    return found, missing


def session_spans(path: Path, begin: float, end: float) -> tuple[dict[str, list[Span]], list[dict]]:
    """What the session was doing, and the commands whose length is worth knowing."""
    spans: dict[str, list[Span]] = {kind: [] for kind in KINDS}
    commands: dict[str, dict] = {}
    finished: list[dict] = []
    last: float | None = None
    for line in path.open(errors="replace"):
        try:
            row = json.loads(line)
            at = stamp(row["timestamp"])
        except (ValueError, KeyError, TypeError):
            continue
        if row.get("type") in ("queue-operation", "user"):
            # The end of a background command: queued while the supervisor works, else a message.
            told = row.get("content") or (row.get("message") or {}).get("content")
            for ref in re.findall(r"<tool-use-id>(\w+)</tool-use-id>", json.dumps(told)):
                if (job := commands.get(ref)) and job["background"] and job["to"] is None:
                    job["to"] = at
                    finished.append(job)
        if row.get("type") == "queue-operation":
            continue
        if row.get("type") not in ("user", "assistant") or row.get("isSidechain"):
            continue
        content = (row.get("message") or {}).get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        kind = "supervisor_thinking"
        if row["type"] == "assistant":
            for block in blocks:
                if block.get("type") == "tool_use":
                    call = block.get("input") or {}
                    text = str(call.get("command", "")) if block.get("name") == "Bash" else ""
                    commands[block["id"]] = {"from": at, "to": None, "tests": test_command(text),
                                             "pipeline": runs_pipeline(text),
                                             "background": bool(call.get("run_in_background"))}
        else:
            results = [b.get("tool_use_id") for b in blocks if b.get("type") == "tool_result"]
            if results:
                kind = "supervisor_other"
                for ref in results:
                    job = commands.get(str(ref))
                    if job and not job["background"] and job["to"] is None:
                        job["to"] = at
                        finished.append(job)
            else:
                text = content if isinstance(content, str) else " ".join(str(b.get("text", "")) for b in blocks)
                automatic = row.get("isMeta") or (row.get("origin") or {}).get("kind", "human") != "human" or \
                    text.lstrip().startswith(("<task-notification", "<side-sessions-event", "<ci-monitor-event", "This session is being continued"))
                kind = "waiting_background" if automatic else "waiting_user"
        if last is not None and at > begin and last < end:
            spans[kind].append((max(last, begin), min(at, end)))
        last = at if last is None else max(last, at)
    jobs = [j for j in finished if j["to"] > begin and j["from"] < end]
    spans["supervisor_tests"] = [(j["from"], j["to"]) for j in jobs if j["tests"] and not j["pipeline"]]
    return spans, jobs


# --- model usage -------------------------------------------------------------
def supervisor_usage(paths: list[Path], begin: float, end: float) -> list[dict]:
    """Tokens per model. A reply is stored in several rows; its last one counts."""
    replies: dict[str, tuple[str, dict]] = {}
    for path in [p for main in paths for p in (main, *sorted(main.with_suffix("").glob("subagents/**/*.jsonl")))]:
        for line in path.open(errors="replace"):
            try:
                row = json.loads(line)
                if row["type"] == "assistant" and begin <= stamp(row["timestamp"]) <= end and row["message"].get("usage"):
                    replies[row["message"]["id"]] = (row["message"]["model"], row["message"]["usage"])
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    totals: dict[str, Counter] = {}
    for model, used in replies.values():
        if model != "<synthetic>":            # written by the tool itself, no model involved
            totals.setdefault(model, Counter()).update(
                calls=1, input=(used.get("input_tokens") or 0) + (used.get("cache_creation_input_tokens") or 0),
                cached=used.get("cache_read_input_tokens") or 0, output=used.get("output_tokens") or 0)
    return [{"role": "supervisor", "model": model, "calls": t["calls"], "input": t["input"], "cached": t["cached"],
             "output": t["output"]} for model, t in sorted(totals.items())]


def pipeline_usage(app: Path, runs: list[dict], begin: float, end: float) -> list[dict]:
    """Calls, tokens and minutes per role and model. With recorded runs, only
    calls made during them: another feature may be built in the same hours."""
    rows = {row for tree in worktrees(app) if (path := tree / ".measurement/llm-telemetry.jsonl").is_file()
            for row in metrics.call_rows(path.read_text())}
    totals: dict[tuple[str, str], Counter] = {}
    for call in map(json.loads, sorted(rows)):
        at = stamp(call["ts"])
        # Run rows carry whole seconds.
        if not begin <= at <= end or (runs and not any(r["from"] - 2 <= at <= r["to"] + 2 for r in runs)):
            continue
        model = call.get("model") or call.get("requested_model") or "unknown"
        totals.setdefault((call["role"], model), Counter()).update(
            calls=1, failed=call["outcome"] != "ok", no_tokens="total_tokens" not in call, ms=call.get("latency_ms", 0),
            input=call.get("prompt_tokens", 0), output=call.get("completion_tokens", 0))
    return [{"role": role, "model": model, "calls": t["calls"], "failed": t["failed"], "calls_without_token_count": t["no_tokens"],
             "input": t["input"], "output": t["output"], "minutes": minutes(t["ms"] / 1000)}
            for (role, model), t in sorted(totals.items())]


# --- putting it together ----------------------------------------------------
def inside(spans: list[Span], a: float, b: float) -> bool:
    return any(x <= a and b <= y for x, y in spans)


def divide(spans: dict[str, list[Span]], begin: float, end: float, also: list[Span]) -> list[tuple[float, float, str]]:
    """Cut the window at every start and end, also those of `also`; each piece
    gets the first kind that covers it."""
    cuts = sorted({begin, end, *(min(max(t, begin), end) for pairs in [*spans.values(), also] for pair in pairs for t in pair)})
    return [(a, b, next((kind for kind in KINDS if inside(spans[kind], a, b)), "not_recorded"))
            for a, b in zip(cuts, cuts[1:])]


def rework_spans(specs: list[dict], runs: list[dict], end: float) -> list[Span]:
    """From the end of the work a correction corrects until the correction is done."""
    spans = []
    for before, spec, after in zip([None, *specs], specs, [*specs[1:], None]):
        if before is None or spec["kind"] == "planned_progression":
            continue
        stops = [r["to"] for r in runs if r["to"] <= spec["frozen"]] + [before["accepted"] or before["frozen"]]
        begin = max(t for t in stops if t <= spec["frozen"])
        spans.append((begin, spec["accepted"] or (after["frozen"] if after else end)))
    return spans


def measure(app: Path, begin: float, end: float, rev: str, sessions: list[str], only: list[int]) -> dict:
    specs = specs_between(app, rev, begin, end, only)
    runs = recorded_runs(app, {s["spec"] for s in specs}, begin, end)
    files, unread = session_files(sessions)
    spans: dict[str, list[Span]] = {kind: [] for kind in KINDS}
    jobs: list[dict] = []
    for path in files:
        found, more = session_spans(path, begin, end)
        jobs += more
        for kind in KINDS:
            spans[kind] += found[kind]
    # A spec whose runs are not on record: the session's commands, else its commits.
    pipeline_from = "counters"
    spans["pipeline"] = [(r["from"], r["to"]) for r in runs]
    if {s["spec"] for s in specs} - {r["spec"] for r in runs}:
        pipeline_from = "commands and commits" if not runs else "counters, commands and commits"
        spans["pipeline"] += [(j["from"], j["to"]) for j in jobs if j["pipeline"]]
        spans["pipeline"] += [(s["frozen"], s["accepted"]) for s in specs if s["accepted"]]
    rework = rework_spans(specs, runs, end)
    pieces = divide(spans, begin, end, rework)
    seconds = Counter({kind: 0.0 for kind in KINDS})
    for a, b, kind in pieces:
        seconds[kind] += b - a
    proven = full_runs(app)
    repeats = [(j["from"], j["to"]) for j in jobs
               if j["tests"] == "full" and not j["pipeline"] and already_proven(app, j["from"], proven)]
    passed: set[int] = set()
    for run in runs:                    # a second green run of one spec proves nothing new
        if run["ok"] and run["spec"] in passed:
            repeats.append((run["from"], run["to"]))
        if run["ok"]:
            passed.add(run["spec"])
    active = [(a, b) for a, b, kind in pieces if kind not in IDLE]
    return {
        "from": iso(begin), "to": iso(end), "elapsed_min": minutes(end - begin),
        "active_min": minutes(sum(b - a for a, b in active)),
        **{f"{kind}_min": minutes(seconds[kind]) for kind in KINDS},
        "supervisor_min": minutes(sum(seconds[k] for k in KINDS if k.startswith("supervisor"))) if files else None,
        "rework_min": minutes(sum(b - a for a, b in active if inside(rework, a, b))),
        # Without any full run or ended run on record, a repeat cannot be recognised.
        "duplicate_tests_min": minutes(_length(repeats)) if proven or runs else None, "duplicate_test_runs": len(repeats),
        "specs": [{"spec": s["spec"], "kind": s["kind"], "kind_from": s["kind_from"], "accepted": bool(s["accepted"])} for s in specs],
        "freezes": len(specs), "corrective": sum(s["kind"] != "planned_progression" for s in specs),
        # Empty means no call was recorded, which is not proof that none was made.
        "model_usage": supervisor_usage(files, begin, end) + pipeline_usage(app, runs, begin, end),
        "pipeline_from": pipeline_from, "sessions_read": len(files), "sessions_not_found": unread,
    }


def _length(spans: list[Span]) -> float:
    total, reach = 0.0, float("-inf")
    for a, b in sorted(spans):
        total += max(0.0, b - max(a, reach))
        reach = max(reach, b)
    return total


def minutes(seconds: float) -> float:
    return round(seconds / 60, 1)


# --- the record -------------------------------------------------------------
def events(app: Path) -> list[dict]:
    path = ledger(app)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


def append(app: Path, event: dict) -> None:
    path = ledger(app)
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(event, sort_keys=True) + "\n")


def open_features(rows: list[dict]) -> dict[str, dict]:
    opened: dict[str, dict] = {}
    for row in rows:
        if row["event"] == "start":
            opened[row["name"]] = row
        else:
            opened.pop(row["name"], None)
    return opened


def start(a: argparse.Namespace) -> int:
    if a.name in open_features(events(a.app)):
        sys.exit(f"feature-time: '{a.name}' is already open; accept it first")
    at = stamp(a.at) if a.at else datetime.now(timezone.utc).timestamp()
    append(a.app, {"event": "start", "name": a.name, "at": iso(at), "large": a.large, "sessions": own_session(a.session)})
    print(f"'{a.name}' requested {iso(at)}")
    return 0


def own_session(given: list[str]) -> list[str]:
    current = os.environ.get("CLAUDE_CODE_SESSION_ID")
    return list(dict.fromkeys(given or ([current] if current else [])))


def accept(a: argparse.Namespace) -> int:
    opened = open_features(events(a.app)).get(a.name)
    if opened is None:
        sys.exit(f"feature-time: '{a.name}' is not open")
    at = stamp(a.at) if a.at else datetime.now(timezone.utc).timestamp()
    if at <= stamp(opened["at"]):
        sys.exit("feature-time: the acceptance must come after the request")
    sessions = list(dict.fromkeys(opened["sessions"] + own_session(a.session)))
    result = measure(a.app, stamp(opened["at"]), at, a.rev, sessions, a.spec)
    if not result["specs"]:
        sys.exit(f"feature-time: no spec was frozen on {a.rev} in that time; give --rev, or --at")
    append(a.app, {"event": "accept", "name": a.name, "at": iso(at), "rev": git(a.app, "rev-parse", a.rev),
                   "large": opened["large"], "sessions": sessions, "result": result})
    print(table([{"name": a.name, "large": opened["large"], "result": result}]))
    return 0


def table(rows: list[dict]) -> str:
    head = ("Feature", "Specs", "Corrective", "Elapsed", "Active", "Supervisor", "Pipeline", "Background", "Rework", "Duplicate tests", "Not recorded")
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for row in rows:
        r = row["result"]
        cells = [row["name"] + (" (large)" if row["large"] else ""), r["freezes"], r["corrective"], r["elapsed_min"], r["active_min"],
                 "unknown" if r["supervisor_min"] is None else r["supervisor_min"], r["pipeline_min"], r["waiting_background_min"],
                 r["rework_min"], "unknown" if r["duplicate_tests_min"] is None else f"{r['duplicate_tests_min']} ({r['duplicate_test_runs']} runs)", r["not_recorded_min"]]
        lines.append("| " + " | ".join(map(str, cells)) + " |")
    lines += ["", "Minutes. Rework and duplicate tests are part of the other columns, not extra.", ""]
    head = ("Feature", "Role", "Model", "Calls", "Failed", "New input tokens", "Cached input tokens", "Output tokens", "Model minutes")
    lines += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for row in rows:
        # Features accepted before D-297 have no usage on record.
        used = {u["role"]: u for u in row["result"].get("model_usage", [])}
        for u in row["result"].get("model_usage", []):
            cells = [row["name"], u["role"], u["model"], u["calls"], u.get("failed", "-"), u["input"], u.get("cached", "-"),
                     u["output"], u.get("minutes", "-")]
            lines.append("| " + " | ".join(map(str, cells)) + " |")
        lines += [f"| {row['name']} | {who} | not recorded |" + " - |" * (len(head) - 3)
                  for who, there in (("supervisor", "supervisor" in used), ("pipeline", bool(set(used) - {"supervisor"}))) if not there]
    return "\n".join(lines)


def report(a: argparse.Namespace) -> int:
    rows = events(a.app)
    done = [r for r in rows if r["event"] == "accept"]
    if a.json:
        print(json.dumps({"accepted": done, "open": list(open_features(rows).values())}, indent=2))
        return 0
    print(table(done) if done else "No accepted feature yet.")
    for name, row in open_features(rows).items():
        print(f"Open: '{name}', requested {row['at']}")
    print(f"{len(done)} accepted, {sum(bool(r['large']) for r in done)} large.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Time a feature from the business request to its acceptance.")
    sub = parser.add_subparsers(required=True)
    for name, run in (("start", start), ("accept", accept), ("report", report)):
        p = sub.add_parser(name)
        p.add_argument("--app", type=lambda s: Path(s).resolve(), required=True)
        p.set_defaults(run=run)
        if name == "report":
            p.add_argument("--json", action="store_true")
            continue
        p.add_argument("--name", required=True)
        p.add_argument("--at", help="ISO time; default now")
        p.add_argument("--session", action="append", default=[], help="supervisor session id; default the current one")
        if name == "start":
            p.add_argument("--large", action="store_true", help="count it as the large feature of the trial")
        else:
            p.add_argument("--rev", default="HEAD", help="where the feature's commits are")
            p.add_argument("--spec", type=int, action="append", default=[], help="only these specs, if others were built at the same time")
    a = parser.parse_args()
    return a.run(a)


if __name__ == "__main__":
    sys.exit(main())
