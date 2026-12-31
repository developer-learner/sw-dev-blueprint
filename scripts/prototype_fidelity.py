#!/usr/bin/env python3
"""prototype_fidelity.py — how a source file uses a CEO-approved prototype file (D-235, extended).

contracts.prototype_refs maps a source file to what it must use. Three kinds of use:
  create  no entry: the coder writes the file from the brief (unchanged, the default).
  adapt   "prototype/x" (a plain string, as before) or {"from": "prototype/x", "use": "adapt"}:
          the coder is shown the reference and matches its look. With "rules": [".sel", ...]
          (CSS only) the coder is shown just those rules, and each rule in the built file must
          equal the prototype's rule, compared after whitespace is normalised.
  exact   {"from": "prototype/x", "use": "exact"}: the built file must equal the prototype file
          byte for byte. Meant for approved artwork kept as code (an inline-SVG module, a style sheet).

The TPM only names approved files and selectors; it writes no implementation code here. A compared
reference (exact, or adapt with rules) also needs the CEO's own approval of that file's exact contents:
`swbp approve-design` signs path and sha256 into .design-approvals.json with the CEO approval key
(the key that signs release approvals). A record the TPM writes without that key does not verify.
Where the key is absent (the VM), the freeze accepts the approval only as verified on the Mac by
Night Manager, for exactly the files it verified (SWBP_DESIGNS_VERIFIED); otherwise it refuses.
No entry in prototype_refs, and no staged prototype/, means every command below is a no-op.

  validate <contracts.json> <staging dir> <approved dir> [--budget N]   at freeze: names, files, rules, size; warns on unused staged files
  context  <src file> <approved dir> <contracts.json> [--budget N]      the coder-prompt addition; exit 3 if over budget
  check    <src file> <approved dir> <contracts.json>                   after a coder attempt: exit 1 with evidence on a mismatch
  check-all <approved dir> <contracts.json>                             every referenced file, before the verdict
  approve  --root APP --approved-by NAME --words TEXT [--from DIR] prototype/x...   the CEO signs the files' contents
  verify-approvals <contracts.json> <staging dir> <approved dir> [--root APP] [--emit]   signature required (Mac,
           release); --emit prints {path: sha256} of the verified files for SWBP_DESIGNS_VERIFIED
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

DEFAULT_BUDGET = 16000
USES = ("adapt", "exact")
KEYS = {"from", "use", "rules"}      # a reference names approved files and selectors, never code


def entries(refs, src):
    """The normalised references of one source file: [{"from", "use", "rules"}]."""
    out = []
    for item in refs.get(src) or []:
        if isinstance(item, str):
            out.append({"from": item, "use": "adapt", "rules": []})
        else:
            out.append({"from": item.get("from"), "use": item.get("use", "adapt"), "rules": list(item.get("rules") or [])})
    return out


def refs_of(contracts_path, strict=True):
    """prototype_refs of a contracts file. Outside the freeze (strict=False) an absent or unreadable
    contracts file, or one without prototype_refs, is no reference at all: ordinary work is untouched."""
    try:
        c = json.loads(Path(contracts_path).read_text())
    except (OSError, json.JSONDecodeError):
        if strict:   # the freeze reads only a usable contracts file
            raise
        return {}
    refs = (c.get("prototype_refs") or {}) if isinstance(c, dict) else {}
    if not isinstance(refs, dict):
        if strict:
            raise ValueError("contracts.prototype_refs must be an object of file -> [references]")
        return {}
    return refs


# ---- CSS rules: top-level and inside @media/@supports, selector text compared exactly ----
def _strip_comments(css):
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def css_rules(css):
    """[(context, selector, body)] with whitespace normalised. context is '' or the @media prelude."""
    css, out = _strip_comments(css), []
    def block_end(s, start):
        depth = 0
        for k in range(start, len(s)):
            if s[k] == "{":
                depth += 1
            elif s[k] == "}":
                depth -= 1
                if depth == 0:
                    return k
        return len(s) - 1
    def walk(s, ctx):
        pos = 0
        while True:
            o = s.find("{", pos)
            if o < 0:
                return
            prelude = " ".join(s[pos:o].split())
            e = block_end(s, o)
            body = s[o + 1:e]
            if prelude.startswith("@media") or prelude.startswith("@supports"):
                walk(body, prelude)
            elif not prelude.startswith("@"):
                out.append((ctx, prelude, norm(body)))
            pos = e + 1
    walk(css, "")
    return out


def norm(body):
    decls = [" ".join(d.split()) for d in body.split(";")]
    return ";".join(d.replace(" :", ":").replace(": ", ":") for d in decls if d)


def rule(css, selector):
    """The normalised body of the top-level rule whose selector text is `selector`, or None. Several -> joined."""
    want = " ".join(selector.split())
    hits = [b for ctx, sel, b in css_rules(css) if ctx == "" and sel == want]
    return " | ".join(hits) if hits else None


def raw_rule(css, selector):
    """The rule as written in the prototype, for the coder prompt."""
    body = rule(css, selector)
    return None if body is None else f"{' '.join(selector.split())}{{{body}}}"


# ---- the four commands ----
def validate(contracts, staging, approved, budget, root="."):
    refs, errs = refs_of(contracts), []
    def find(ref):
        for base in (staging, approved):
            p = Path(base, ref)
            if p.is_file():
                return p
        return None
    used = set()
    for src in sorted(refs):
        items = refs[src]
        if not isinstance(items, list) or not items:
            errs.append(f"prototype_refs[{src}] must be a non-empty list")
            continue
        size = 0
        for raw in items:
            if not (isinstance(raw, str) or isinstance(raw, dict)):
                errs.append(f"prototype_refs[{src}]: each reference is a path or an object")
                continue
            if isinstance(raw, dict) and set(raw) - KEYS:
                errs.append(f"prototype_refs[{src}]: a reference has only from, use and rules, not "
                            f"{', '.join(sorted(set(raw) - KEYS))} (the TPM names approved files; it writes no code here)")
                continue
            e = entries({src: [raw]}, src)[0]
            ref = e["from"]
            if not (isinstance(ref, str) and ref.startswith("prototype/") and ".." not in ref):
                errs.append(f"prototype_refs[{src}]: {ref!r} is not a prototype/ path")
                continue
            if e["use"] not in USES:
                errs.append(f"prototype_refs[{src}]: use must be adapt or exact, not {e['use']!r}")
                continue
            p = find(ref)
            if not p:
                errs.append(f"prototype_refs[{src}]: {ref} is not staged or frozen")
                continue
            used.add(ref)
            text = p.read_text(errors="replace")
            if e["rules"]:
                if e["use"] != "adapt" or not ref.endswith(".css"):
                    errs.append(f"prototype_refs[{src}]: rules apply to an adapt reference to a .css file")
                    continue
                for sel in e["rules"]:
                    if not isinstance(sel, str) or not sel.strip() or any(ch in sel for ch in "{};"):
                        errs.append(f"prototype_refs[{src}]: {sel!r} is not a selector (name a rule, never write one)")
                        continue
                    r = raw_rule(text, sel)
                    if r is None:
                        errs.append(f"prototype_refs[{src}]: {ref} has no top-level rule {sel!r}")
                    else:
                        size += len(r)
            else:
                size += len(text)
        if size > budget:
            errs.append(f"prototype_refs[{src}]: its references are {size} chars, over the {budget}-char coder budget; "
                        "name the rules it needs, or split the prototype file")
    if not errs:
        items = compared(refs, staging, approved)
        probs, verified = approval_problems(items, root, require_signature=False)
        errs += probs
        if items and not probs and not verified:
            errs += mac_verified(items)
    pinned = [f"{src} = {e['from']} ({'exact' if e['use'] == 'exact' else 'rules ' + ', '.join(e['rules'])})"
              for src in sorted(refs) if isinstance(refs[src], list)
              for e in entries(refs, src) if e["use"] == "exact" or e["rules"]]
    if pinned and not errs:   # shown in the freeze output, so the CEO sees what will be compared
        print("D-235 compared after every coder attempt: " + "; ".join(pinned), file=sys.stderr)
    staged = sorted(str(p.relative_to(staging)) for p in Path(staging, "prototype").rglob("*") if p.is_file()) \
        if Path(staging, "prototype").is_dir() else []
    orphans = [s for s in staged if s not in used]
    if orphans:   # a warning, not a refusal: a prototype page may be staged for the CEO's view only (v142)
        print("WARNING (D-235): staged prototype files that no prototype_refs entry uses, so no coder will see them: "
              + ", ".join(orphans), file=sys.stderr)
    return errs


def context(src, approved, contracts, budget):
    parts, size = [], 0
    for e in entries(refs_of(contracts, strict=False), src):
        p = Path(approved, e["from"])
        if not (e["from"].startswith("prototype/") and ".." not in e["from"] and p.is_file()):
            continue
        text = p.read_text(errors="replace")
        if e["use"] == "exact":
            head = (f"### prototype ({e['from']}) — CEO-approved, to be used EXACTLY for {src}: "
                    "your file must equal it byte for byte; reproduce it unchanged and add nothing")
            body = text
        elif e["rules"]:
            head = (f"### prototype ({e['from']}) — the CEO-approved rules {', '.join(e['rules'])} for {src}: "
                    "each of these rules in your file must keep these exact declarations")
            body = "\n".join(raw_rule(text, s) or f"/* {s}: not found */" for s in e["rules"])
        else:
            head = (f"### prototype ({e['from']}) — the CEO-approved reference for {src}: "
                    "match its look, structure and behavior; it is NOT the file you write")
            body = text
        size += len(body)
        parts.append(f"\n{head}\n```\n{body.rstrip(chr(10))}\n```")
    if budget < size:
        return None, size
    return "\n".join(parts), size


def check(src, approved, contracts):
    probs = []
    for e in entries(refs_of(contracts, strict=False), src):
        p = Path(approved, e["from"])
        if e["use"] == "adapt" and not e["rules"]:
            continue   # a look to match: no deterministic comparison
        if not p.is_file():
            probs.append(f"{e['from']} is not frozen")
            continue
        built = Path(src).read_bytes() if Path(src).is_file() else b""
        want = p.read_bytes()
        if e["use"] == "exact":
            if built != want:
                probs.append(f"{src} must equal {e['from']} byte for byte (D-235 exact): sha256 "
                             f"{hashlib.sha256(built).hexdigest()[:12]} vs {hashlib.sha256(want).hexdigest()[:12]}, "
                             f"{len(built)} vs {len(want)} bytes")
            continue
        got, ref = built.decode(errors="replace"), want.decode(errors="replace")
        for sel in e["rules"]:
            a, b = rule(got, sel), rule(ref, sel)
            if a != b:
                probs.append(f"{src} rule {sel} differs from {e['from']} (D-235 adapt rule): "
                             f"built {{{a if a is not None else 'missing'}}} vs approved {{{b}}}")
    return probs


# ---- the CEO's approval of a compared reference's contents (D-342) ----
APPROVALS = ".design-approvals.json"
NOT_A_CEO = ("agent", "coder", "em", "tpm", "bot", "auto", "unknown", "claude", "night-manager")


def compared(refs, staging, approved):
    """[(src, ref, file)] for every exact or rule reference whose file is staged or frozen."""
    out = []
    for src in sorted(refs):
        if not isinstance(refs[src], list):
            continue
        for e in entries(refs, src):
            if (e["use"] == "exact" or e["rules"]) and isinstance(e["from"], str):
                for base in (staging, approved):
                    p = Path(base, e["from"]) if base else None
                    if p and p.is_file():
                        out.append((src, e["from"], p))
                        break
    return out


def _key():
    """The CEO approval key, from the same place as release_eligibility.py's release approvals."""
    import os
    key = os.environ.get("SWBP_CEO_APPROVAL_KEY", "").strip()
    if key:
        return key
    f = Path(os.environ.get("SWBP_CEO_APPROVAL_KEY_FILE", "").strip() or "/nonexistent")
    try:
        return f.read_text(encoding="utf-8").strip() if f.is_file() and not f.is_symlink() else ""
    except OSError:
        return ""


def _signed(record, key):
    import hmac
    checksum = hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf-8")).hexdigest()
    return checksum, hmac.new(key.encode("utf-8"), checksum.encode("utf-8"), hashlib.sha256).hexdigest()


def approval_problems(items, root, require_signature):
    """What stops these compared references: no approval of their contents, changed contents, or a record
    that the CEO approval key did not sign. Without the key, the signature is checked only if required."""
    if not items:
        return [], True
    path = Path(root, APPROVALS)
    try:
        env = json.loads(path.read_text()) if path.is_file() and not path.is_symlink() else {}
    except (OSError, ValueError):
        env = {}
    record = env.get("record") if isinstance(env, dict) else None
    designs = record.get("designs") if isinstance(record, dict) else None
    designs = [d for d in designs if isinstance(d, dict)] if isinstance(designs, list) else []
    probs, verified = [], False
    key = _key()
    if designs and key:
        import hmac
        checksum, mac = _signed(record, key)
        if env.get("checksum") != checksum or not hmac.compare_digest(str(env.get("hmac", "")), mac):
            probs.append(f"{APPROVALS} is not signed with the CEO approval key: its approvals count for nothing")
            designs = []
        else:
            verified = True
    elif designs and require_signature:
        probs.append(f"the CEO approval key is not available here, so {APPROVALS} cannot be verified "
                     "(set SWBP_CEO_APPROVAL_KEY or SWBP_CEO_APPROVAL_KEY_FILE)")
        designs = []
    for src, ref, f in items:
        sha = hashlib.sha256(f.read_bytes()).hexdigest()
        mine = [d for d in designs if d.get("path") == ref]
        if any(d.get("sha256") == sha for d in mine):
            continue
        if mine:
            probs.append(f"prototype_refs[{src}]: {ref} changed after the CEO approved it (approved sha256 "
                         f"{str(mine[-1].get('sha256'))[:12]}, now {sha[:12]}); the CEO approves it again with swbp approve-design")
        else:
            probs.append(f"prototype_refs[{src}]: {ref} is compared but the CEO has not approved its contents "
                         "(swbp approve-design); a reference alone is not an approval")
    return probs, verified


VERIFIED_ENV = "SWBP_DESIGNS_VERIFIED"


def mac_verified(items):
    """Where the key is absent (the VM), the signature counts as checked only if Night Manager checked it on the Mac
    and passed the exact files it checked, as {path: sha256} in SWBP_DESIGNS_VERIFIED. Each file here must be that file.
    Without it the approval cannot be verified here, so the freeze refuses: it never takes an unverified one as verified."""
    import os
    raw = os.environ.get(VERIFIED_ENV, "").strip()
    if not raw:
        return [f"the CEO approval key is not here and Night Manager did not verify the approvals on the Mac "
                f"({VERIFIED_ENV} is unset), so the CEO's approval of {', '.join(sorted({r for _, r, _ in items}))} "
                "cannot be verified; freeze through Night Manager, or where the key is"]
    try:
        seen = json.loads(raw)
        assert isinstance(seen, dict)
    except (ValueError, AssertionError):
        return [f"{VERIFIED_ENV} is not a JSON object of path -> sha256"]
    probs = []
    for src, ref, f in items:
        sha = hashlib.sha256(f.read_bytes()).hexdigest()
        if seen.get(ref) != sha:
            probs.append(f"prototype_refs[{src}]: {ref} here (sha256 {sha[:12]}) is not the file Night Manager verified on the Mac "
                         f"({str(seen.get(ref) or 'not verified')[:12]})")
    if not probs:
        print("D-342: the CEO's approvals were verified on the Mac by Night Manager; the files here are the files it verified: "
              + ", ".join(f"{r} {seen[r][:12]}" for _, r, _ in items), file=sys.stderr)
    return probs


def approve(root, files, approved_by, words, source):
    """Sign the CEO's approval of these files' exact contents. Needs the CEO approval key."""
    key = _key()
    if not key:
        raise ValueError("the CEO approval key is required (SWBP_CEO_APPROVAL_KEY or SWBP_CEO_APPROVAL_KEY_FILE)")
    if not approved_by.strip() or not words.strip() or approved_by.strip().lower() in NOT_A_CEO:
        raise ValueError("an approval needs the CEO's name and words")
    path = Path(root, APPROVALS)
    designs = []
    if path.is_file():
        old = json.loads(path.read_text())
        checksum, mac = _signed(old.get("record"), key)
        if old.get("checksum") != checksum or old.get("hmac") != mac:
            raise ValueError(f"{APPROVALS} is not signed with this key: restore it before adding to it")
        designs = list(old["record"].get("designs") or [])
    for ref in files:
        if not (ref.startswith("prototype/") and ".." not in ref and Path(source, ref).is_file()):
            raise ValueError(f"{ref} is not a prototype file under {source}")
        sha = hashlib.sha256(Path(source, ref).read_bytes()).hexdigest()
        designs = [d for d in designs if d.get("path") != ref]
        designs.append({"path": ref, "sha256": sha, "approved_by": approved_by.strip(), "words": words.strip()})
    record = {"version": 1, "designs": sorted(designs, key=lambda d: d["path"])}
    checksum, mac = _signed(record, key)
    path.write_text(json.dumps({"checksum": checksum, "hmac": mac, "record": record}, sort_keys=True, indent=2) + "\n")
    return path


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    w = sub.add_parser("verify-approvals")
    for p in (v, w):
        p.add_argument("contracts")
        p.add_argument("staging")
        p.add_argument("approved")
        p.add_argument("--root", default=".")
    w.add_argument("--emit", action="store_true")
    c = sub.add_parser("context")
    c.add_argument("src")
    c.add_argument("approved")
    c.add_argument("contracts")
    k = sub.add_parser("check")
    k.add_argument("src")
    k.add_argument("approved")
    k.add_argument("contracts")
    a = sub.add_parser("check-all")
    a.add_argument("approved")
    a.add_argument("contracts")
    g = sub.add_parser("approve")
    g.add_argument("files", nargs="+")
    g.add_argument("--root", default=".")
    g.add_argument("--approved-by", required=True)
    g.add_argument("--words", required=True)
    g.add_argument("--from", dest="source")
    for p in (v, c):
        p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    o = ap.parse_args()
    if o.cmd == "validate":
        errs = validate(o.contracts, o.staging, o.approved, o.budget, o.root)
        if errs:
            sys.exit("REFREEZE FAIL (D-235): " + "; ".join(errs))
    elif o.cmd == "verify-approvals":
        items = compared(refs_of(o.contracts, strict=False), o.staging, o.approved)
        probs, _ = approval_problems(items, o.root, True)
        if probs:
            sys.exit("PROTOTYPE APPROVAL FAIL (D-342): " + "; ".join(probs))
        if o.emit:   # what Night Manager hands to the VM's freeze: exactly the files it verified
            print(json.dumps({r: hashlib.sha256(f.read_bytes()).hexdigest() for _, r, f in items}, sort_keys=True))
    elif o.cmd == "approve":
        try:
            out = approve(o.root, o.files, o.approved_by, o.words, o.source or str(Path(o.root, "scripts/.approved")))
        except (ValueError, OSError) as err:
            sys.exit(f"approve-design: {err}")
        print(f"approve-design: the CEO's approval of {', '.join(o.files)} signed into {out}")
    elif o.cmd == "context":
        text, size = context(o.src, o.approved, o.contracts, o.budget)
        if text is None:
            print(f"prototype references for {o.src} are {size} chars, over the {o.budget}-char budget "
                  "(D-235: never truncated silently; the freeze should have refused this)", file=sys.stderr)
            sys.exit(3)
        if text:
            print(text)
    elif o.cmd == "check":
        probs = check(o.src, o.approved, o.contracts)
        if probs:
            print("; ".join(probs))
            sys.exit(1)
    else:
        probs = []
        for src in sorted(refs_of(o.contracts, strict=False)):
            probs += check(src, o.approved, o.contracts)
        if probs:
            print("; ".join(probs))
            sys.exit(1)


if __name__ == "__main__":
    main()
