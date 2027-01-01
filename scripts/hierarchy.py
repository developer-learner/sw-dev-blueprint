"""Compile frozen, file-scoped TPM inventories into bounded coder calls."""

from difflib import SequenceMatcher
import graphlib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from source_paths import read_source

MARK = "SWBP-HIERARCHY-V1"
CONTRACT_MARK = "SWBP-SHARED-V1"
# Reserve space for line numbers recalculated after earlier edits.
BODY_LIMIT = 2499 - 60
CONTRACT_BUDGET = 1500
REPAIR_BRIEF_LIMIT = 4000
PLANE = Path(__file__).resolve().parent
STATE = Path(".pipeline-state")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def parse(text):
    return json.loads(text, object_pairs_hook=unique)


def label(packet):
    return f"{MARK} {digest(encode(packet).encode())}"


def header(packet):
    return f"Edit only {packet['file']}. Keep edits inside the assigned region. Preserve surrounding code.\n"


def _summarize_contract_entry(entry):
    if isinstance(entry, str):
        return entry.strip()
    if not isinstance(entry, dict):
        return ""
    preferred = (
        "method",
        "path",
        "status",
        "code",
        "testid",
        "description",
        "fields",
        "shape",
        "notes",
    )
    keys = [k for k in preferred if k in entry] + sorted(
        k for k in entry if k not in preferred and k not in ("id", "file")
    )
    parts = []
    for field in keys:
        val = entry.get(field)
        if val is None or val == "" or val == [] or val == {}:
            continue
        if isinstance(val, (dict, list)):
            parts.append(f"{field}={json.dumps(val, sort_keys=True, separators=(',', ':'))}")
        else:
            parts.append(f"{field}={str(val).strip()}")
    return "; ".join(parts)


def parse_frozen_contracts(raw):
    """Extract a flat {id: summary} contract map from a contracts.json document."""
    if not raw:
        return {}
    if isinstance(raw, str):
        try:
            doc = json.loads(raw)
        except ValueError:
            return {}
    elif isinstance(raw, dict):
        doc = raw
    else:
        return {}
    if not isinstance(doc, dict):
        return {}
    out = {}
    for family in ("schemas", "routes", "errors", "ui", "externals"):
        for item in doc.get(family) or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                summary = _summarize_contract_entry(item)
                if summary:
                    out[item["id"].strip()] = summary
    modules = doc.get("modules") or {}
    boundaries = doc.get("module_boundaries") or {}
    if isinstance(modules, dict) or isinstance(boundaries, dict):
        mod_map = modules if isinstance(modules, dict) else {}
        bnd_map = boundaries if isinstance(boundaries, dict) else {}
        for mod_file in sorted(set(mod_map) | set(bnd_map)):
            pieces = []
            mod_def = mod_map.get(mod_file)
            if isinstance(mod_def, dict):
                exports = mod_def.get("exports") or []
                if exports:
                    pieces.append(f"exports: {', '.join(str(e) for e in exports)}")
            bnd = bnd_map.get(mod_file)
            if isinstance(bnd, dict):
                for key in ("responsibility", "owns", "compatibility", "failure"):
                    if bnd.get(key):
                        pieces.append(f"{key}: {str(bnd[key]).strip()}")
            if pieces:
                out[f"module:{mod_file}"] = " | ".join(pieces)
    return out


def load_frozen_contracts(path=None, staged_dir=None):
    """Load active, explicit, or staged+approved contracts.json."""
    if path is not None:
        explicit = Path(path)
        require(explicit.is_file(), f"contracts file not found: {explicit}")
        return parse_frozen_contracts(explicit.read_text(errors="replace"))
    active = os.environ.get("SWBP_ACTIVE_CONTRACTS")
    if active:
        cand = Path(active)
        return parse_frozen_contracts(cand.read_text(errors="replace")) if cand.is_file() else {}
    approved = Path("scripts/.approved/contracts.json")
    out = parse_frozen_contracts(approved.read_text(errors="replace")) if approved.is_file() else {}
    if staged_dir is not None:
        staged_contracts = Path(staged_dir) / "contracts.json"
        if staged_contracts.is_file():
            out = {**out, **parse_frozen_contracts(staged_contracts.read_text(errors="replace"))}
    return out


def resolve(packet, contracts, frozen=None):
    """Bind referenced contracts (local or frozen) and target module exports into packet."""
    require("shared" not in packet, "define shared contracts at milestone level")
    frozen = frozen or {}
    overlap = sorted(set(contracts) & set(frozen))
    require(
        not overlap,
        f"shared contract overrides frozen contract: {', '.join(overlap)}",
    )
    names = set()
    for item in packet["changes"]:
        uses = item.get("uses", [])
        require(
            isinstance(uses, list)
            and all(isinstance(k, str) and (k in contracts or k in frozen) for k in uses),
            f"{item['id']}: unknown contract reference",
        )
        names.update(uses)
    mod_key = f"module:{packet['file']}"
    if mod_key in frozen:
        names.add(mod_key)
    if not names:
        return packet
    bound = {
        k: contracts[k] if k in contracts else frozen[k]
        for k in sorted(names)
    }
    return {**packet, "shared": bound}


def shared_text(packet, changes):
    shared = packet.get("shared") or {}
    names = []
    mod_key = f"module:{packet['file']}"
    if mod_key in shared:
        names.append(mod_key)
    for k in sorted({k for x in changes for k in x.get("uses", [])}):
        if k not in names and k in shared:
            names.append(k)
    return "".join(f"Contract {k}: {shared[k]}\n" for k in names)


def contract_budget():
    return int(os.environ.get("SWBP_CONTRACT_CHARS") or CONTRACT_BUDGET)


def fits_group_budget(packet, changes):
    contracts_block = shared_text(packet, changes)
    if len(contracts_block) > contract_budget():
        return False
    return (
        len(header(packet) + contracts_block + "\n".join(x["instruction"] for x in changes))
        <= BODY_LIMIT
    )


def group_text(packet, changes):
    contracts_block = shared_text(packet, changes)
    require(len(contracts_block) <= contract_budget(), "shared contracts exceed contract budget")
    return (
        header(packet)
        + contracts_block
        + "\n".join(x["instruction"] for x in changes)
    )


def inventories(delta, frozen=None):
    lines = delta.splitlines()
    definitions = [
        parse(line[len(CONTRACT_MARK) + 1 :])
        for line in lines
        if line.startswith(CONTRACT_MARK + " ")
    ]
    require(len(definitions) <= 1, "multiple shared contract registries")
    contracts = definitions[0] if definitions else {}
    require(isinstance(contracts, dict), "expected shared contract object")
    if frozen is None:
        frozen = load_frozen_contracts()
    for line in lines:
        if line.startswith(MARK + " {"):
            yield resolve(parse(line[len(MARK) + 1 :]), contracts, frozen=frozen)


def authorship_details(packet, known=""):
    """Yield (severity, category, reason) via centralized finished_code rules."""
    from finished_code import hierarchical_findings

    entries = [(f"change {x['id']}", x["instruction"]) for x in packet["changes"]]
    entries.extend((f"contract {k}", v) for k, v in packet.get("shared", {}).items())
    yield from hierarchical_findings(entries, known=known)


def authorship_findings(packet, known=""):
    """Yield (severity, reason) pairs for callers expecting the 2-tuple form."""
    for severity, _, reason in authorship_details(packet, known=known):
        yield severity, reason


def check_authorship(packet, known=""):
    errors = []
    for severity, _, why in authorship_details(packet, known=known):
        if severity == "warn":
            print(f"TPM review {packet['file']}: {why}", file=sys.stderr)
        else:
            errors.append(why)
    if errors:
        from role_exceptions import approved_files

        if packet["file"] not in approved_files(Path("."), "supplied-code"):
            raise ValueError(
                f"{packet['file']}: "
                + "; ".join(errors)
                + ". Give behavior, constraints and interfaces. Leave statements to the coder."
            )


def validate(packet):
    require(
        set(packet) - {"shared"}
        == {"file", "chunk", "sha256", "regions", "ac", "changes"},
        "wrong inventory fields",
    )
    require(
        isinstance(packet["chunk"], str) and packet["chunk"].strip(), "missing chunk"
    )
    for key, value in packet.get("shared", {}).items():
        require(
            re.fullmatch(r"[A-Za-z0-9_.:/{} -]+", key)
            and isinstance(value, str)
            and value.strip()
            and "\0" not in value,
            "invalid shared contract",
        )
    regions = packet["regions"]
    require(isinstance(regions, dict) and regions, "missing regions")
    end = 0
    for start, stop in sorted(regions.values()):
        require(
            type(start) is int and type(stop) is int and end < start <= stop,
            "invalid or overlapping regions",
        )
        end = stop
    items = packet["changes"]
    require(isinstance(items, list) and items, "missing changes")
    phases = {}
    coverage = set()
    for x in items:
        require(
            set(x) - {"uses"}
            == {"id", "region", "phase", "ac", "after", "instruction"},
            "wrong change fields",
        )
        key = x["id"]
        require(
            isinstance(key, str) and key.strip() and key not in phases,
            "duplicate or empty ID",
        )
        require(
            type(x["phase"]) is int and x["phase"] > 0 and x["region"] in regions,
            f"invalid phase/region for {key}",
        )
        phases[key] = x["phase"]
        require(
            isinstance(x["after"], list)
            and isinstance(x["ac"], list)
            and x["ac"]
            and all(type(a) is int and a > 0 for a in x["ac"]),
            f"invalid dependencies or ACs for {key}",
        )
        coverage.update(x["ac"])
        instruction = x["instruction"]
        require(
            isinstance(instruction, str)
            and instruction.strip()
            and "\0" not in instruction
            and len(group_text(packet, [x])) <= BODY_LIMIT,
            f"invalid or oversized instruction for {key}",
        )
    require(
        isinstance(packet["ac"], list) and coverage == set(packet["ac"]),
        "AC coverage mismatch",
    )
    graph = {x["id"]: x["after"] for x in items}
    for key, deps in graph.items():
        require(
            all(dep in phases and phases[dep] <= phases[key] for dep in deps),
            f"missing or later dependency for {key}",
        )
    graphlib.TopologicalSorter(graph).prepare()


def compile_groups(packet, reply):
    validate(packet)
    require(
        isinstance(reply, dict)
        and set(reply) == {"groups"}
        and isinstance(reply["groups"], list),
        f"invalid or blocked EM response {str(reply)[:180]}",
    )
    items = {x["id"]: x for x in packet["changes"]}
    seen = set()
    result = []
    phase = 0
    for ids in reply["groups"]:
        require(
            isinstance(ids, list) and ids and all(isinstance(k, str) for k in ids),
            "invalid group",
        )
        require(
            len(set(ids)) == len(ids) and set(ids) <= items.keys() - seen,
            "duplicate or invented change",
        )
        changes = [items[k] for k in ids]
        first = changes[0]
        require(phase <= first["phase"], "phase order")
        phase = first["phase"]
        require(
            all(
                x["region"] == first["region"]
                and x["phase"] == phase
                and set(x["after"]) <= seen
                for x in changes
            ),
            "incompatible group or missing prerequisite",
        )
        brief = group_text(packet, changes)
        require(len(brief) <= BODY_LIMIT, "group exceeds brief budget")
        result.append((first["region"], brief))
        seen.update(ids)
    require(seen == items.keys(), f"missing changes {items.keys() - seen}")
    return result


def check_source(packet):
    path = packet["file"]
    read_source(path)
    raw = Path(path).read_bytes()
    require(digest(raw) == packet["sha256"], f"stale source for {path}")
    require(
        max(r[1] for r in packet["regions"].values()) <= len(raw.splitlines()),
        f"region outside {path}",
    )


def render(packets, frozen=None):
    contracts = {}
    if isinstance(packets, dict):
        require(
            set(packets) == {"contracts", "packets"}
            and isinstance(packets["contracts"], dict),
            "expected contracts and packets",
        )
        contracts, packets = packets["contracts"], packets["packets"]
    if frozen is None:
        frozen = load_frozen_contracts()
    overlap = sorted(set(contracts) & set(frozen))
    require(
        not overlap,
        f"shared contract overrides frozen contract: {', '.join(overlap)}",
    )
    used_local = set()
    require(
        isinstance(packets, list)
        and packets
        and len({p["file"] for p in packets}) == len(packets),
        "provide one inventory per file",
    )
    lines = ["## Coder briefs (verbatim)", ""]
    for i, p in enumerate(packets, 1):
        if "sha256" not in p:
            read_source(p["file"])
            p["sha256"] = digest(Path(p["file"]).read_bytes())
        resolved = resolve(p, contracts, frozen=frozen)
        used_local.update(k for k in resolved.get("shared", {}) if k in contracts)
        validate(resolved)
        check_source(resolved)
        known = Path(p["file"]).read_text(errors="replace")
        check_authorship(resolved, known=known)
        lines.extend([f"### T{i} — {p['file']} (replaces)", label(resolved), ""])
    lines.extend(["## Hierarchical inventories", ""])
    require(used_local == set(contracts), "unused shared contract")
    if contracts:
        lines.append(f"{CONTRACT_MARK} {encode(contracts)}")
    lines.extend(f"{MARK} {encode(p)}" for p in packets)
    return "\n".join(lines)


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(encode(data))
    tmp.replace(path)


def deterministic_schedule(packet):
    """Group compatible same-phase, same-region changes in topological order within budget."""
    validate(packet)
    items = {c["id"]: c for c in packet["changes"]}
    remaining = [c["id"] for c in packet["changes"]]
    done = set()
    groups = []
    while remaining:
        ready = [cid for cid in remaining if set(items[cid]["after"]) <= done]
        require(ready, "cyclic or unsatisfiable dependencies")
        min_phase = min(items[cid]["phase"] for cid in ready)
        seed = next(cid for cid in ready if items[cid]["phase"] == min_phase)
        target_region = items[seed]["region"]
        group = []
        for cid in ready:
            item = items[cid]
            if item["phase"] != min_phase or item["region"] != target_region:
                continue
            if fits_group_budget(packet, [items[k] for k in group] + [item]):
                group.append(cid)
        groups.append(group)
        done.update(group)
        grouped = set(group)
        remaining = [cid for cid in remaining if cid not in grouped]
    return {"groups": groups}


def schedule(packet, base, timeout):
    request = {**packet, "instruction_budget": BODY_LIMIT - len(header(packet))}
    prompt = base.with_suffix(".prompt")
    reply = base.with_suffix(".raw")
    prompt.write_text(encode(request))
    with (
        prompt.open() as inp,
        reply.open("w") as out,
        base.with_suffix(".log").open("w") as log,
    ):
        subprocess.run(
            [
                str(PLANE / "llm-call.sh"),
                "em",
                str(PLANE.parent / ".opencode/prompts/group.md"),
                "--max-time",
                timeout,
            ],
            stdin=inp,
            stdout=out,
            stderr=log,
            check=True,
            timeout=int(timeout) + 5,
            env={
                **os.environ,
                "SWBP_LLM_META_OUT": str(base.with_suffix(".meta")),
                "SWBP_LLM_TELEMETRY_OUT": str(
                    Path.cwd() / ".measurement/llm-telemetry.jsonl"
                ),
            },
        )
    return parse(reply.read_text())


def _task_fingerprint(task):
    return digest(json.dumps(task, sort_keys=True).encode())


def _completed_task_state(task, packet):
    """Return (kind, current_sha) when task already has a verified intact output.

    Checks live task state (done with matching .fp/.sha256, or pending with a
    valid .recheck stamp and matching .sha256) and falls back to the durable
    .pipeline-completions.json ledger when no live .status file exists.
    Returns None if the output is missing, drifted, or the task was invalidated.
    """
    file_path = packet["file"]
    read_source(file_path)
    target = Path(file_path)
    if not target.is_file():
        return None
    current_sha = digest(target.read_bytes())
    tid = task["id"]
    fp = _task_fingerprint(task)
    tasks_dir = STATE / "tasks"
    status_file = tasks_dir / f"{tid}.status"
    if status_file.is_file():
        status = status_file.read_text().strip()
        sha_file = tasks_dir / f"{tid}.sha256"
        recorded_sha = sha_file.read_text().strip() if sha_file.is_file() else ""
        if status == "done":
            fp_file = tasks_dir / f"{tid}.fp"
            recorded_fp = fp_file.read_text().strip() if fp_file.is_file() else ""
            if recorded_sha == current_sha and recorded_fp == fp:
                return ("done", current_sha)
            return None
        if status == "pending":
            recheck_file = tasks_dir / f"{tid}.recheck"
            if recheck_file.is_file():
                recheck_val = recheck_file.read_text().strip()
                if recorded_sha == current_sha and (
                    recheck_val == "lock" or recheck_val == fp
                ):
                    return ("recheck", current_sha)
            return None
        return None

    ledger_path = Path(".pipeline-completions.json")
    if not ledger_path.is_file():
        return None
    try:
        ledger = json.loads(ledger_path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(ledger, dict) or ledger.get("schema_version") != 1:
        return None
    specs = ledger.get("specs")
    if not isinstance(specs, dict):
        return None
    for spec_ver in sorted(
        (k for k in specs if isinstance(k, str) and k.isdigit()),
        key=int,
        reverse=True,
    ):
        tasks_map = (specs[spec_ver] or {}).get("tasks")
        if not isinstance(tasks_map, dict):
            continue
        rec = tasks_map.get(tid)
        if (
            isinstance(rec, dict)
            and rec.get("file") == file_path
            and rec.get("fingerprint") == fp
            and rec.get("file_sha256") == current_sha
        ):
            return ("ledger", current_sha)
    return None


def _carry_completed_state(directory, task, packet, current_sha):
    """Persist a completed hierarchy state for a recheck task so `accepted` passes."""
    tid = task["id"]
    prior_dirs = []
    if STATE.is_dir():
        for cand in STATE.glob("hierarchy-*"):
            if cand == directory or not cand.is_dir():
                continue
            suffix = cand.name[len("hierarchy-") :]
            if suffix.isdigit():
                prior_dirs.append((int(suffix), cand))
    for _, prior_dir in sorted(prior_dirs, reverse=True):
        prior_path = prior_dir / tid
        if not prior_path.is_file():
            continue
        try:
            prior = parse(prior_path.read_text())
        except (OSError, ValueError):
            continue
        if (
            isinstance(prior, dict)
            and prior.get("packet") == packet
            and prior.get("sha") == current_sha
            and prior.get("attempted")
        ):
            carried = dict(prior)
            carried["stage"] = "succeeded"
            save(directory / tid, carried)
            return
    reply = deterministic_schedule(packet)
    groups = compile_groups(packet, reply)
    save(
        directory / tid,
        dict(
            packet=packet,
            reply=reply,
            index=len(groups) - 1,
            attempted=True,
            sha=current_sha,
            baseline_sha=packet["sha256"],
            regions={k: list(v) for k, v in packet["regions"].items()},
            original_regions={k: list(v) for k, v in packet["regions"].items()},
            stage="succeeded",
            em_interventions=0,
            corrective_touched_regions=[],
        ),
    )


def prepare(delta, plan, version, timeout):
    mode = (
        os.environ.get("SWBP_HIERARCHY_SCHEDULER") or ""
    ).strip().lower() or "deterministic"
    require(mode in ("deterministic", "em"), f"unknown scheduler mode {mode!r}")
    packets = {}
    for packet in inventories(delta):
        validate(packet)
        known = (
            Path(packet["file"]).read_text(errors="replace")
            if Path(packet["file"]).is_file()
            else ""
        )
        check_authorship(packet, known=known)
        require(packet["file"] not in packets, "duplicate file inventory")
        packets[packet["file"]] = packet
    require(
        packets and set(packets) == {t["file"] for t in plan["tasks"]},
        "inventory must cover each planned file once",
    )
    directory = STATE / f"hierarchy-{version}"
    directory.mkdir(exist_ok=True)
    archive = Path(".em-archive") / f"hierarchy-{version}"
    archive.mkdir(parents=True, exist_ok=True)
    completed = {}
    for task in plan["tasks"]:
        packet = packets[task["file"]]
        require(
            task["brief"] == label(packet),
            "frozen inventory does not match parent brief",
        )
        path = directory / task["id"]
        if path.exists():
            state = parse(path.read_text())
            require(state["packet"] == packet, "stale plan state")
            compile_groups(packet, state["reply"])
        else:
            done_info = _completed_task_state(task, packet)
            if done_info is not None:
                completed[task["id"]] = done_info
            else:
                check_source(packet)
    for task in plan["tasks"]:
        path = directory / task["id"]
        packet = packets[task["file"]]
        if path.exists():
            continue
        if task["id"] in completed:
            kind, current_sha = completed[task["id"]]
            if kind == "recheck":
                _carry_completed_state(directory, task, packet, current_sha)
            print(
                f"{packet['chunk']} {path.name} — already complete ({kind}), skipped scheduling"
            )
            continue
        base = archive / task["id"]
        if mode == "em":
            require(
                not base.with_suffix(".raw").exists(),
                f"prior EM call needs review at {base}",
            )
            reply = schedule(packet, base, timeout)
        else:
            reply = deterministic_schedule(packet)
        groups = compile_groups(packet, reply)
        if mode == "deterministic":
            base.with_suffix(".json").write_text(encode(reply))
        save(
            path,
            dict(
                packet=packet,
                reply=reply,
                index=0,
                sha=packet["sha256"],
                baseline_sha=packet["sha256"],
                regions={k: list(v) for k, v in packet["regions"].items()},
                original_regions={k: list(v) for k, v in packet["regions"].items()},
                stage="coding",
                em_interventions=0,
                corrective_touched_regions=[],
            ),
        )
        print(f"{packet['chunk']} {path.name} — {len(groups)} coder groups ({mode})")


def repair_bounds(before, after, regions):
    """Validate byte lines against the old spans, then move each boundary once."""
    spans = sorted(regions.values())
    delta = [0] * len(spans)
    for tag, lo, hi, a, b in SequenceMatcher(
        None, before, after, autojunk=False
    ).get_opcodes():
        if tag == "equal":
            continue
        # A pure insertion belongs to one adjacent region. A replacement
        # can touch several adjacent regions, but cannot cross a gap.
        cursor = lo
        remaining = b - a
        for i, (start, end) in enumerate(spans):
            if start - 1 <= cursor <= end:
                count = min(hi, end) - cursor
                cursor += count
                if cursor == hi:
                    delta[i] += remaining - count
                    break
                kept = min(remaining, count)
                delta[i] += kept - count
                remaining -= kept
        else:
            raise ValueError(f"edit outside repair regions at line {cursor + 1}")
    offset = 0
    for bounds, shift in zip(spans, delta):
        bounds[0] += offset
        offset += shift
        bounds[1] += offset
    return regions


def apply_region_bounds(before, after, regions):
    """Return a fresh deep-copied regions dict with shifted bounds; never mutates input."""
    updated = {name: [int(bounds[0]), int(bounds[1])] for name, bounds in regions.items()}
    repair_bounds(before, after, updated)
    return updated


def _matches_file(candidate, target):
    norm_target = target.replace("\\", "/")
    norm_cand = candidate.replace("\\", "/")
    base = Path(norm_target).name
    if "/" in norm_cand:
        return norm_cand == norm_target or norm_cand.endswith("/" + norm_target)
    return norm_cand == base


def failure_lines(failure, file, line_count):
    """Extract 1-based line numbers referencing `file` from validation output."""
    found = []
    for m in re.finditer(
        r"""(?:^|[\s;,(\['"])([A-Za-z0-9_./\\-]+):(\d+)(?::\d+)?(?=$|[\s;,:)\]'"])""",
        failure,
    ):
        cand, raw_line = m.group(1), int(m.group(2))
        if (
            _matches_file(cand, file)
            and 1 <= raw_line <= line_count
            and raw_line not in found
        ):
            found.append(raw_line)
    for m in re.finditer(r'File\s+["\']([^"\']+)["\'],\s+line\s+(\d+)', failure):
        cand, raw_line = m.group(1), int(m.group(2))
        if (
            _matches_file(cand, file)
            and 1 <= raw_line <= line_count
            and raw_line not in found
        ):
            found.append(raw_line)
    return found


def failure_identifiers(failure):
    """Extract undeclared or missing symbol names from validation errors."""
    patterns = (
        r"\buses\s+([A-Za-z_$][\w$]*),\s+which is not declared\b",
        r"""['"`]([A-Za-z_][A-Za-z0-9_]*)['"`]\s+is not defined""",
        r"ReferenceError:\s+([A-Za-z_][A-Za-z0-9_]*)\s+is not defined",
        r"""cannot import name\s+['"]([A-Za-z_][A-Za-z0-9_]*)['"]""",
        r"does not export\s+([A-Za-z_][A-Za-z0-9_]*)",
    )
    found = []
    for pat in patterns:
        for m in re.finditer(pat, failure):
            ident = m.group(1)
            if ident not in found:
                found.append(ident)
    return found


def format_span(lo, hi):
    return f"insert before line {lo}" if hi < lo else f"{lo}-{hi}"


def repair_brief(packet, assigned, source_text, failure=""):
    """Build a targeted repair brief with failing lines, regions, TPM instructions, and errors."""
    file = packet["file"]
    spans = ", ".join(
        f"{name}: {format_span(lo, hi)}" for name, (lo, hi) in assigned.items()
    )
    parts = [
        f"All groups for {file} have applied. Fix only the reported acceptance failure. "
        f"Edit only these current line ranges (inclusive): {spans}. "
        "Preserve everything else."
    ]
    matched_regions = []
    failure = (failure or "").strip()
    if failure:
        err_text = failure if len(failure) <= 700 else failure[:697] + "..."
        parts.append(f"Reported validation error:\n{err_text}")
        src_lines = source_text.splitlines()
        hit_lines = failure_lines(failure, file, len(src_lines))
        snippets = []
        for line_no in hit_lines:
            owner = next(
                (name for name, (lo, hi) in assigned.items() if lo <= line_no <= hi),
                None,
            )
            if owner and owner not in matched_regions:
                matched_regions.append(owner)
            lo_ctx = max(1, line_no - 2)
            hi_ctx = min(len(src_lines), line_no + 2)
            label_txt = owner or "outside assigned regions"
            ctx_lines = [
                f"{'>' if n == line_no else ' '} {n}: {src_lines[n - 1]}"
                for n in range(lo_ctx, hi_ctx + 1)
            ]
            snippets.append(f"Line {line_no} ({label_txt}):\n" + "\n".join(ctx_lines))
        identifiers = failure_identifiers(failure)
        patterns = [
            re.compile(rf"(?<![\w$]){re.escape(i)}(?![\w$])") for i in identifiers
        ]
        for pat in patterns:
            for change in packet["changes"]:
                reg = change["region"]
                if (
                    reg in assigned
                    and reg not in matched_regions
                    and pat.search(change["instruction"])
                ):
                    matched_regions.append(reg)
        if snippets:
            parts.append("Failing lines:\n" + "\n".join(snippets))
        if matched_regions:
            inst_blocks = []
            # Put the relevant contract ahead of other work sharing the region.
            # An undeclared name can be used far away from its declaration.
            for reg in matched_regions:
                lo, hi = assigned[reg]
                reg_insts = [
                    c["instruction"] for c in packet["changes"] if c["region"] == reg
                ]
                if patterns:
                    relevant = [
                        ins for ins in reg_insts if any(p.search(ins) for p in patterns)
                    ]
                    if relevant:
                        reg_insts = relevant
                if reg_insts:
                    span_label = f"lines {lo}-{hi}" if lo <= hi else format_span(lo, hi)
                    inst_blocks.append(
                        f"[{reg} ({span_label})]\n"
                        + "\n".join(f"- {ins}" for ins in reg_insts)
                    )
            if inst_blocks:
                parts.insert(
                    2,
                    "Original TPM instructions for affected regions:\n"
                    + "\n".join(inst_blocks),
                )
    relevant_changes = [
        x for x in packet["changes"] if x["region"] in (matched_regions or assigned)
    ]
    contracts = shared_text(packet, relevant_changes)
    if contracts:
        require(
            len(parts[0]) + len(contracts) + 4 <= REPAIR_BRIEF_LIMIT,
            "repair contracts exceed context budget",
        )
        parts.insert(1, contracts.rstrip())
    message = "\n\n".join(parts)
    if len(message) > REPAIR_BRIEF_LIMIT:
        message = message[: REPAIR_BRIEF_LIMIT - 3] + "..."
    return message


def step(action, path, file, failure_path=None):
    state = parse(path.read_text())
    packet = state["packet"]
    require(packet["file"] == file, "task file mismatch")
    groups = compile_groups(packet, state["reply"])
    index = state["index"]
    region, brief = groups[index]
    read_source(file)
    current = Path(file).read_bytes()
    if action == "accepted":
        require(
            state.get("attempted") and index == len(groups) - 1,
            "incomplete file cannot enter acceptance",
        )
        return
    repair = state.get("attempted") and index == len(groups) - 1
    assigned = {name: state["regions"][name] for name, _ in groups}
    if action == "brief":
        require(digest(current) == state["sha"], "source changed since last group")
        if repair and len(groups) > 1:
            lastfail = (
                Path(failure_path)
                if failure_path is not None
                else path.parent.parent / "tasks" / f"{path.name}.lastfail"
            )
            failure = lastfail.read_text(errors="replace") if lastfail.is_file() else ""
            print(
                repair_brief(
                    packet,
                    assigned,
                    current.decode("utf-8", errors="replace"),
                    failure,
                )
            )
            return
        start, end = state["regions"][region]
        span_text = (
            format_span(start, end) if end < start else f"lines {start} through {end}"
        )
        print(f"{brief}\nAssigned region: {span_text}.")
        return
    before = subprocess.check_output(["git", "show", f"HEAD:{file}"])
    require(digest(before) == state["sha"], "committed source changed since last group")
    lines = before.splitlines(keepends=True)
    if repair:
        updated_assigned = apply_region_bounds(lines, current.splitlines(keepends=True), assigned)
        state["regions"] = {k: list(v) for k, v in state["regions"].items()}
        for name, bounds in updated_assigned.items():
            state["regions"][name] = bounds
    else:
        start, end = state["regions"][region]
        prefix, suffix = b"".join(lines[: start - 1]), b"".join(lines[end:])
        require(
            len(current) >= len(prefix) + len(suffix)
            and current.startswith(prefix)
            and current.endswith(suffix),
            f"edit outside {region}",
        )
        middle = current[len(prefix) : len(current) - len(suffix)]
        require(
            not suffix or not middle or middle.endswith(b"\n"),
            f"edit outside {region}: missing trailing newline before line {end + 1}",
        )
        touched = set(state.get("corrective_touched_regions") or [])
        allow_recovery_no_changes = (
            int(state.get("em_interventions") or 0) > 0 and region in touched
        )
        require(current != before or allow_recovery_no_changes, "missing edit")
        shift = len(current.splitlines()) - len(lines)
        state["regions"] = {k: list(v) for k, v in state["regions"].items()}
        if shift:
            for bounds in state["regions"].values():
                if bounds[0] > end:
                    bounds[0] += shift
                if bounds[1] >= end:
                    bounds[1] += shift
        if region in touched and not any(r == region for r, _ in groups[index + 1 :]):
            state["corrective_touched_regions"] = sorted(touched - {region})
    state["sha"] = digest(current)
    final = index == len(groups) - 1
    if not final:
        state["index"] += 1
    state["attempted"] = final
    state["stage"] = "repair" if repair else ("acceptance" if final else "coding")
    save(path.with_suffix(".next"), state)
    print("final" if final else "more")


def _strip_js_comments_and_strings(text):
    """Lightweight masker for bracket balance checks in preflight."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
        elif ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n and text[i] != quote:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _bracket_balance(text):
    cleaned = _strip_js_comments_and_strings(text)
    return (
        cleaned.count("{") - cleaned.count("}"),
        cleaned.count("(") - cleaned.count(")"),
        cleaned.count("[") - cleaned.count("]"),
    )


def _extract_csp_policies(app_root):
    """Extract Content-Security-Policy header/meta directive strings from app source."""
    root = Path(app_root)
    scan_root = root / "src" if (root / "src").is_dir() else root
    policies = []
    skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}
    for dirpath, dirnames, filenames in os.walk(scan_root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fname in filenames:
            if not fname.endswith((".py", ".js", ".ts", ".mjs", ".cjs", ".html", ".htm")):
                continue
            fpath = Path(dirpath) / fname
            try:
                text = fpath.read_text(errors="replace")
            except OSError:
                continue
            if "Content-Security-Policy" not in text:
                continue
            # Match Python/JS assignments like headers["Content-Security-Policy"] = ("..." "...")
            for m in re.finditer(
                r"""Content-Security-Policy['"]\s*\]?\s*[:=,]\s*(?:\(([^)]+)\)|(['"])([^'"]+)\2)""",
                text,
                re.DOTALL,
            ):
                if m.group(1) is not None:
                    literals = re.findall(r"""(['"])((?:\\.|(?!\1).)*)\1""", m.group(1))
                    joined = "".join(val for _, val in literals)
                    if joined:
                        policies.append(joined)
                elif m.group(3):
                    policies.append(m.group(3))
            # Match HTML <meta http-equiv="Content-Security-Policy" content="...">
            for m in re.finditer(
                r"""<meta[^>]+http-equiv\s*=\s*['"]Content-Security-Policy['"][^>]+content\s*=\s*(['"])([^'"]+)\1""",
                text,
                re.IGNORECASE,
            ):
                policies.append(m.group(2))
    return policies


def _csp_blocks_inline_styles(policies):
    """Return the first strict directive string if app CSP forbids inline styles, else None."""
    if not policies:
        return None
    strict = []
    for raw in policies:
        directives = {}
        for part in raw.split(";"):
            tokens = part.strip().split()
            if tokens:
                directives[tokens[0].lower()] = [t.lower() for t in tokens[1:]]
        effective_key = None
        for key in ("style-src-attr", "style-src", "default-src"):
            if key in directives:
                effective_key = key
                break
        if effective_key is None:
            continue
        vals = directives[effective_key]
        if "'unsafe-inline'" not in vals:
            strict.append(f"{effective_key} {' '.join(vals)}".strip())
    # Prefer reporting explicit style-src / style-src-attr over fallback default-src.
    explicit = [d for d in strict if d.startswith("style-src")]
    return explicit[0] if explicit else (strict[0] if strict else None)


def _preflight_inventory_packets(handoff_dir):
    """Load packets from inventory.json (preferred) or ERD-DELTA.md in handoff_dir."""
    inv_path = handoff_dir / "inventory.json"
    if inv_path.is_file():
        raw = parse(inv_path.read_text(errors="replace"))
        if isinstance(raw, dict) and "packets" in raw:
            return raw.get("packets") or []
        if isinstance(raw, list):
            return raw
        return []
    delta_path = handoff_dir / "ERD-DELTA.md"
    if delta_path.is_file():
        frozen = load_frozen_contracts(staged_dir=handoff_dir)
        return list(inventories(delta_path.read_text(errors="replace"), frozen=frozen))
    return []


def preflight_handoff(handoff_dir, app_root=None):
    """Run lightweight local TPM handoff checks before expensive VM execution.

    Returns a list of human-readable finding strings (empty list means clean).
    """
    handoff_dir = Path(handoff_dir)
    app_root = Path(app_root) if app_root is not None else Path(".")
    findings = []

    # 1. Inventory region-bound and EOF-omission checks.
    try:
        packets = _preflight_inventory_packets(handoff_dir)
    except ValueError as exc:
        findings.append(f"PREFLIGHT inventory: {exc}")
        packets = []

    for pkt in packets:
        if not isinstance(pkt, dict) or not pkt.get("file"):
            continue
        rel_file = pkt["file"]
        src_path = app_root / rel_file
        if not src_path.is_file():
            findings.append(f"PREFLIGHT region ({rel_file}): source file not found")
            continue
        src_text = src_path.read_text(errors="replace")
        src_lines = src_text.splitlines()
        total_lines = len(src_lines)
        regions = pkt.get("regions") or {}
        if not isinstance(regions, dict) or not regions:
            findings.append(f"PREFLIGHT region ({rel_file}): missing regions")
            continue

        # Validate region bounds and ordering against actual source line count.
        ordered = []
        for name, bounds in regions.items():
            if (
                not isinstance(bounds, list)
                or len(bounds) != 2
                or type(bounds[0]) is not int
                or type(bounds[1]) is not int
                or bounds[0] < 1
                or bounds[0] > bounds[1]
            ):
                findings.append(
                    f"PREFLIGHT region ({rel_file} / {name}): invalid bounds {bounds!r}"
                )
                continue
            start, stop = bounds
            if stop > total_lines:
                findings.append(
                    f"PREFLIGHT region ({rel_file} / {name}): end line {stop} exceeds file length {total_lines}"
                )
                continue
            ordered.append((start, stop, name))

        ordered.sort()
        for prev, curr in zip(ordered, ordered[1:]):
            if curr[0] <= prev[1]:
                findings.append(
                    f"PREFLIGHT region ({rel_file}): overlapping regions {prev[2]} [{prev[0]}, {prev[1]}] and {curr[2]} [{curr[0]}, {curr[1]}]"
                )

        # Detect unintended omission of final source lines without flagging
        # legitimate partial regions.
        if ordered:
            last_start, last_stop, last_name = ordered[-1]
            if last_stop < total_lines:
                tail_lines = src_lines[last_stop:]
                tail_text = "\n".join(tail_lines)
                tail_stripped = tail_text.strip()
                gap = total_lines - last_stop
                pure_closers = bool(tail_stripped) and bool(
                    re.fullmatch(r"[\s\}\)\];,]+", tail_stripped)
                )
                reg_bal = _bracket_balance("\n".join(src_lines[last_start - 1 : last_stop]))
                tail_bal = _bracket_balance(tail_text)
                closes_open_block = any(
                    rb > 0 and tb < 0 for rb, tb in zip(reg_bal, tail_bal)
                )
                if pure_closers or (gap <= 3 and closes_open_block):
                    findings.append(
                        f"PREFLIGHT region ({rel_file} / {last_name}): ends at line {last_stop} of {total_lines}, "
                        f"omitting final closing lines ({last_stop + 1}-{total_lines})"
                    )

    # 2. Browser test inline-style vs. actual app CSP check.
    strict_directive = _csp_blocks_inline_styles(_extract_csp_policies(app_root))
    tests_dir = handoff_dir / "tests"
    if strict_directive and tests_dir.is_dir():
        browser_marker = re.compile(
            r"\b(?:page|playwright|document|innerHTML|insertAdjacentHTML|setAttribute|locator|evaluate)\b"
        )
        inline_attr = re.compile(r"<[A-Za-z][^>]*\sstyle\s*=\s*\\?['\"]", re.IGNORECASE)
        set_attr_style = re.compile(r"""setAttribute\s*\(\s*\\?['"]style\\?['"]""")
        for test_file in sorted(tests_dir.glob("*.py")):
            try:
                content = test_file.read_text(errors="replace")
            except OSError:
                continue
            if not browser_marker.search(content):
                continue
            for lineno, line in enumerate(content.splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                if inline_attr.search(line) or set_attr_style.search(line):
                    findings.append(
                        f"PREFLIGHT csp (tests/{test_file.name}:{lineno}): inline style attribute in browser test "
                        f"conflicts with app CSP ({strict_directive})"
                    )

    return findings


def _parse_render_args(args):
    contracts_path = None
    positional = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--contracts":
            require(i + 1 < len(args), "--contracts requires a path")
            contracts_path = args[i + 1]
            i += 2
        elif arg.startswith("--contracts="):
            contracts_path = arg.split("=", 1)[1]
            require(bool(contracts_path), "--contracts requires a path")
            i += 1
        else:
            positional.append(arg)
            i += 1
    require(len(positional) == 1, "render expects [--contracts PATH] <inventory.json>")
    return Path(positional[0]), contracts_path


def _parse_preflight_args(args):
    app_root = None
    positional = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--app-root":
            require(i + 1 < len(args), "--app-root requires a path")
            app_root = args[i + 1]
            i += 2
        elif arg.startswith("--app-root="):
            app_root = arg.split("=", 1)[1]
            require(bool(app_root), "--app-root requires a path")
            i += 1
        else:
            positional.append(arg)
            i += 1
    require(len(positional) == 1, "preflight expects [--app-root PATH] <handoff_dir>")
    return Path(positional[0]), Path(app_root) if app_root is not None else Path(".")


def main(action, *args):
    if action == "render":
        inv_path, contracts_path = _parse_render_args(args)
        frozen = (
            load_frozen_contracts(contracts_path)
            if contracts_path is not None
            else load_frozen_contracts(staged_dir=inv_path.parent)
        )
        print(render(parse(inv_path.read_text()), frozen=frozen))
    elif action == "preflight":
        handoff_dir, app_root = _parse_preflight_args(args)
        issues = preflight_handoff(handoff_dir, app_root=app_root)
        if issues:
            for issue in issues:
                print(issue, file=sys.stderr)
            sys.exit(1)
    elif action == "prepare":
        prepare(Path(args[0]).read_text(), parse(sys.stdin.read()), *args[1:])
    elif action in ("brief", "check", "accepted"):
        step(action, Path(args[0]), args[1], args[2] if len(args) > 2 else None)
    else:
        raise ValueError("expected render, preflight, prepare, brief, check or accepted")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(f"hierarchy rejected: {exc}")
