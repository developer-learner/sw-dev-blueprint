"""D-235: the CEO-approved design prototype is a frozen spec artifact.

Everything M2 passed 141 frozen tests yet looked noticeably different from
the prototype the CEO approved: the coder never saw it. The prototype now
freezes under scripts/.approved/prototype/ (hash-pinned like captures/), and
contracts.prototype_refs maps a source file to the prototype files its coder
prompt carries.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ORCHESTRATE = SCRIPTS / "orchestrate.sh"


def test_policy_allows_prototype_paths_only_inside_prototype():
    ok = subprocess.run([sys.executable, str(SCRIPTS / "spec_artifacts.py"), "check",
                         "prototype/index.html", "prototype/css/app.css"],
                        capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    bad = subprocess.run([sys.executable, str(SCRIPTS / "spec_artifacts.py"), "check",
                          "prototype/../src/app.js"], capture_output=True, text=True)
    assert bad.returncode != 0


def _prototype_context(tmp_path, refs, budget="16000"):
    body = ORCHESTRATE.read_text()
    start = body.index("# BEGIN prototype context")
    fn = body[start:body.index("# END prototype context")]
    approved = tmp_path / "scripts" / ".approved"
    (approved / "prototype").mkdir(parents=True)
    (approved / "prototype" / "index.html").write_text("<main id='day'>Day</main>\n")
    (approved / "prototype" / "big.js").write_text("x" * 100)
    (approved / "contracts.json").write_text(json.dumps({"prototype_refs": refs}))
    script = f"set -euo pipefail\n{fn}\nprototype_context src/static/app.js\n"
    return subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                                          "SWBP_PROTOTYPE_CHARS": budget, "PLANE_DIR": str(SCRIPTS.parent)})


def test_coder_prompt_carries_the_referenced_prototype(tmp_path):
    r = _prototype_context(tmp_path, {
        "src/static/app.js": ["prototype/index.html"],
        "src/static/other.js": ["prototype/big.js"]})
    assert r.returncode == 0, r.stderr
    assert "### prototype (prototype/index.html)" in r.stdout
    assert "<main id='day'>Day</main>" in r.stdout
    assert "it is NOT the file you write" in r.stdout
    assert "big.js" not in r.stdout          # another file's reference


def test_prototype_context_stops_instead_of_truncating(tmp_path):
    # Everything v237: a 34,938-char style sheet was cut at 16,000 chars, before the rules that broke.
    r = _prototype_context(tmp_path, {
        "src/static/app.js": ["prototype/big.js", "prototype/index.html"]}, budget="40")
    assert r.returncode != 0
    assert "over the 40-char budget" in r.stderr and "do not fit the coder prompt" in r.stderr
    assert "big.js" not in r.stdout


def test_prototype_refs_merge_by_key_and_follow_the_inventory(tmp_path):
    standing = {"erd_version": 1, "files": ["src/a.js", "src/b.js"], "entry_points": [],
                "prototype_refs": {"src/a.js": ["prototype/a.html"],
                                   "src/b.js": ["prototype/b.html"]}}
    staged = {"erd_version": 2, "files": ["src/a.js", "src/b.js"], "entry_points": [],
              "prototype_refs": {"src/b.js": ["prototype/b2.html"]}}
    (tmp_path / "s.json").write_text(json.dumps(standing))
    (tmp_path / "g.json").write_text(json.dumps(staged))
    r = subprocess.run([sys.executable, str(SCRIPTS / "contracts-merge.py"),
                        str(tmp_path / "s.json"), str(tmp_path / "g.json")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["prototype_refs"] == {
        "src/a.js": ["prototype/a.html"], "src/b.js": ["prototype/b2.html"]}


def test_refreeze_installs_pins_and_checks_the_prototype():
    src = (SCRIPTS / "refreeze.sh").read_text()
    assert "CHANGED_PROTOTYPE=$(cd \"$IN\" && find prototype -type f" in src
    assert 'for f in $CHANGED_CAPTURES $CHANGED_PROTOTYPE; do\n  mkdir -p' in src
    assert 'find "$APPROVED/prototype" -type f | sort | while read -r f; do sha256sum "$f"; done' in src
    assert 'for f in $CHANGED_CAPTURES $CHANGED_PROTOTYPE; do git add "$APPROVED/$f"; done' in src
    assert 'prototype_fidelity.py" validate "$EXT_CONTRACTS" "$IN" "$APPROVED"' in src
    assert "REFREEZE FAIL (D-235)" in (SCRIPTS / "prototype_fidelity.py").read_text()
    assert 'cp -R "$APPROVED/prototype" "$VIEW/prototype"' in (SCRIPTS / "tpm-view.sh").read_text()
    assert "prototype_context \"$1\"" in ORCHESTRATE.read_text()


# ---- D-235 extended: create / adapt / exact, deterministic fidelity, no silent truncation ----
PF = SCRIPTS / "prototype_fidelity.py"
CSS = ".a{color:red}\n.by-dock{flex:none;display:flex}\n@media(min-width:9px){.by-dock{display:none}}\n"
ART = "export const FULL = 5;\n// approved art\n"


CEO_KEY = "the-ceo-approval-key"
NO_KEY = {k: v for k, v in os.environ.items() if not k.startswith("SWBP_CEO_APPROVAL_KEY")}


def _pf(*args, key=None, cwd=None, verified=None):
    env = NO_KEY | ({"SWBP_CEO_APPROVAL_KEY": key} if key else {}) | (
        {"SWBP_DESIGNS_VERIFIED": verified} if verified is not None else {})
    return subprocess.run([sys.executable, str(PF), *map(str, args)], capture_output=True, text=True, env=env, cwd=cwd)


def _approve(root, source, *files, key=CEO_KEY, by="Yusuf"):
    return _pf("approve", *files, "--root", root, "--from", source, "--approved-by", by,
               "--words", "Approved as it is", key=key)


def _setup(tmp_path, refs, staged=("ui.css", "you.js")):
    approved, staging = tmp_path / "approved", tmp_path / "staging"
    (staging / "prototype").mkdir(parents=True)
    approved.mkdir()
    files = {"ui.css": CSS, "you.js": ART}
    for name in staged:
        (staging / "prototype" / name).write_text(files[name])
    contracts = tmp_path / "contracts.json"
    contracts.write_text(json.dumps({"prototype_refs": refs}))
    return contracts, staging, approved


REFS = {"src/static/ui.css": [{"from": "prototype/ui.css", "use": "adapt", "rules": [".by-dock"]}],
        "src/static/you.js": [{"from": "prototype/you.js", "use": "exact"}]}


def test_freeze_accepts_exact_and_rule_references_the_ceo_approved(tmp_path):
    c, s, a = _setup(tmp_path, REFS)
    assert _approve(tmp_path, s, "prototype/ui.css", "prototype/you.js").returncode == 0
    signed = _pf("validate", c, s, a, "--root", tmp_path, key=CEO_KEY)
    assert signed.returncode == 0 and "not checked" not in signed.stderr, signed.stderr
    assert _pf("verify-approvals", c, s, a, "--root", tmp_path, key=CEO_KEY).returncode == 0


def test_freeze_warns_on_an_unused_staged_prototype_and_refuses_a_missing_rule(tmp_path):
    c, s, a = _setup(tmp_path, {})                       # prototype staged, prototype_refs empty
    r = _pf("validate", c, s, a)
    assert r.returncode == 0 and "no prototype_refs entry uses, so no coder will see them: prototype/ui.css, prototype/you.js" in r.stderr
    c, s, a = _setup(tmp_path / "b", {"src/static/ui.css": [{"from": "prototype/ui.css", "rules": [".nope"]}]}, staged=("ui.css",))
    assert "has no top-level rule '.nope'" in _pf("validate", c, s, a).stderr


def test_freeze_refuses_references_over_the_coder_budget(tmp_path):
    c, s, a = _setup(tmp_path, {"src/static/ui.css": ["prototype/ui.css"]}, staged=("ui.css",))
    r = _pf("validate", c, s, a, "--budget", "20")
    assert r.returncode != 0 and "over the 20-char coder budget" in r.stderr


def test_context_shows_only_the_named_rules_and_the_exact_file(tmp_path):
    c, s, a = _setup(tmp_path, REFS)
    (a / "prototype").mkdir()
    for f in (s / "prototype").iterdir():
        (a / "prototype" / f.name).write_text(f.read_text())
    css = _pf("context", "src/static/ui.css", a, c).stdout
    assert ".by-dock{flex:none;display:flex}" in css and "color:red" not in css and "display:none" not in css
    art = _pf("context", "src/static/you.js", a, c).stdout
    assert "byte for byte" in art and "// approved art" in art


def test_check_catches_a_redrawn_file_and_a_moved_rule(tmp_path, monkeypatch):
    c, s, a = _setup(tmp_path, REFS)
    (a / "prototype").mkdir()
    for f in (s / "prototype").iterdir():
        (a / "prototype" / f.name).write_text(f.read_text())
    src = tmp_path / "src" / "static"
    src.mkdir(parents=True)
    (src / "ui.css").write_text(".by-dock{position:absolute;top:58%}\n")
    (src / "you.js").write_text("export const FULL = 5;\n// redrawn\n")
    monkeypatch.chdir(tmp_path)
    bad = _pf("check-all", a, c)
    assert bad.returncode == 1 and "byte for byte" in bad.stdout and "rule .by-dock differs" in bad.stdout
    (src / "ui.css").write_text("/* kept */\n.by-dock { flex: none; display: flex }\n.b{x:1}\n")
    (src / "you.js").write_text(ART)
    assert _pf("check-all", a, c).returncode == 0


def test_ordinary_work_without_a_prototype_is_untouched(tmp_path):
    c = tmp_path / "contracts.json"
    c.write_text(json.dumps({"files": ["src/app.py"]}))   # no prototype_refs, no prototype/
    (tmp_path / "staging").mkdir()
    (tmp_path / "approved").mkdir()
    assert _pf("validate", c, tmp_path / "staging", tmp_path / "approved").returncode == 0
    r = _pf("context", "src/app.py", tmp_path / "approved", c)
    assert r.returncode == 0 and r.stdout == ""
    assert _pf("check", "src/app.py", tmp_path / "approved", c).returncode == 0
    assert _pf("check-all", tmp_path / "approved", c).returncode == 0


def test_plain_string_references_keep_their_old_meaning(tmp_path):
    c, s, a = _setup(tmp_path, {"src/static/ui.css": ["prototype/ui.css"], "src/static/you.js": ["prototype/you.js"]})
    assert _pf("validate", c, s, a).returncode == 0       # adapt: shown, not compared
    (a / "prototype").mkdir()
    (a / "prototype" / "ui.css").write_text(CSS)
    (a / "prototype" / "you.js").write_text(ART)
    assert "it is NOT the file you write" in _pf("context", "src/static/ui.css", a, c).stdout
    assert _pf("check-all", a, c).returncode == 0
    (a / "prototype" / "ui.css").unlink()                 # a look to match is never a build failure
    assert _pf("check-all", a, c).returncode == 0


def test_a_prompt_whose_prototype_does_not_fit_is_not_built(tmp_path):
    # coder_prompt runs under `|| die`, where a failing step in the middle is ignored unless it returns.
    body = ORCHESTRATE.read_text()
    proto = body[body.index("# BEGIN prototype context"):body.index("# END prototype context")]
    start = body.index("coder_prompt() {")
    prompt = body[start:body.index("\n}\n", start) + 3]
    approved = tmp_path / "scripts" / ".approved"
    (approved / "prototype").mkdir(parents=True)
    (approved / "prototype" / "big.css").write_text(".a{color:red}\n" * 10)
    (approved / "contracts.json").write_text(json.dumps({"prototype_refs": {"src/ui.css": ["prototype/big.css"]}}))
    stubs = "build_context() { :; }\ninterface_context() { :; }\nshape_context() { :; }\n"
    script = f"set -uo pipefail\n{stubs}{proto}\n{prompt}\ncoder_prompt src/ui.css 'the brief' > out || echo REFUSED\n"
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "PLANE_DIR": str(SCRIPTS.parent)}
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True,
                       env=env | {"SWBP_PROTOTYPE_CHARS": "40"})
    assert "REFUSED" in r.stdout, r.stderr
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, env=env)
    assert "REFUSED" not in r.stdout and ".a{color:red}" in (tmp_path / "out").read_text()


def test_a_reference_names_files_and_selectors_and_carries_no_code(tmp_path):
    c, s, a = _setup(tmp_path, {"src/static/you.js": [{"from": "prototype/you.js", "use": "exact", "text": "export const X = 1;"}]},
                     staged=("you.js",))
    r = _pf("validate", c, s, a)
    assert r.returncode != 0 and "only from, use and rules, not text" in r.stderr
    c, s, a = _setup(tmp_path / "b", {"src/static/ui.css": [{"from": "prototype/ui.css", "rules": [".by-dock{top:0}"]}]},
                     staged=("ui.css",))
    assert "is not a selector" in _pf("validate", c, s, a).stderr


def test_the_freeze_names_what_will_be_compared(tmp_path):
    c, s, a = _setup(tmp_path, REFS)
    _approve(tmp_path, s, "prototype/ui.css", "prototype/you.js")
    err = _pf("validate", c, s, a, "--root", tmp_path, key=CEO_KEY).stderr
    assert "src/static/you.js = prototype/you.js (exact)" in err and "src/static/ui.css = prototype/ui.css (rules .by-dock)" in err


def test_runtime_checks_without_contracts_change_nothing(tmp_path):
    # An app with no contracts.json, or an unreadable one, is not a prototype failure.
    missing, broken = tmp_path / "none.json", tmp_path / "broken.json"
    broken.write_text("{not json")
    for c in (missing, broken):
        for args in (("context", "src/a.py", tmp_path, c), ("check", "src/a.py", tmp_path, c), ("check-all", tmp_path, c)):
            r = _pf(*args)
            assert r.returncode == 0 and r.stdout == "", (args, r.stderr)


def test_deliberately_reintroduced_v237_defects_are_each_caught(tmp_path, monkeypatch):
    # Each way the award rule or the artwork could drift back, alone.
    c, s, a = _setup(tmp_path, REFS)
    (a / "prototype").mkdir()
    for f in (s / "prototype").iterdir():
        (a / "prototype" / f.name).write_text(f.read_text())
    src = tmp_path / "src" / "static"
    src.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    good_css = ".x{a:b}\n.by-dock{flex:none;display:flex}\n"
    bad_css = {"moved back": ".by-dock{position:absolute;top:58%}\n",
               "one value changed": ".by-dock{flex:none;display:block}\n",
               "one declaration added": ".by-dock{flex:none;display:flex;top:58%}\n",
               "rule removed": ".x{a:b}\n",
               "only inside a media query": "@media(min-width:1px){.by-dock{flex:none;display:flex}}\n",
               "a second rule overrides it": good_css + ".by-dock{position:absolute}\n"}
    for why, css in bad_css.items():
        (src / "ui.css").write_text(css)
        (src / "you.js").write_text(ART)
        assert _pf("check", "src/static/ui.css", a, c).returncode == 1, why
    (src / "ui.css").write_text(good_css)
    for why, art in {"one byte changed": ART.replace("5", "6"), "line ending added": ART + "\n",
                     "file emptied": "", "file deleted": None}.items():
        if art is None:
            (src / "you.js").unlink()
        else:
            (src / "you.js").write_text(art)
        assert _pf("check", "src/static/you.js", a, c).returncode == 1, why
    (src / "you.js").write_text(ART)
    assert _pf("check-all", a, c).returncode == 0


def _prototype_gate(tmp_path, built):
    body = ORCHESTRATE.read_text()
    start = body.index("prototype_gate() {")
    fn = body[start:body.index("\n}\n", start) + 3]
    approved = tmp_path / "scripts" / ".approved"
    (approved / "prototype").mkdir(parents=True, exist_ok=True)
    (approved / "prototype" / "you.js").write_text(ART)
    (approved / "contracts.json").write_text(json.dumps({"prototype_refs": REFS}))
    (tmp_path / "src" / "static").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "static" / "you.js").write_text(built)
    script = (f"die() {{ echo \"DIED: $*\"; exit 9; }}\n{fn}\npass=1; task_catch=; evidence=\n"
              "prototype_gate src/static/you.js\necho \"pass=$pass catch=$task_catch\"\necho \"$evidence\"\n")
    return subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "PLANE_DIR": str(SCRIPTS.parent)})


def test_the_task_gate_fails_an_attempt_that_redraws_approved_art(tmp_path):
    r = _prototype_gate(tmp_path, "export const FULL = 5;\n// redrawn\n")
    assert "pass=0 catch=prototype-fidelity" in r.stdout and "byte for byte" in r.stdout, r.stdout + r.stderr
    r = _prototype_gate(tmp_path, ART)
    assert "pass=1 catch=" in r.stdout and "DIED" not in r.stdout


def test_a_prototype_failure_is_classed_as_coding():
    sys.path.insert(0, str(SCRIPTS))
    import failure_class
    assert failure_class.classify(evidence="prototype fidelity (D-342): src/a.js must equal")["category"] == "coding"



# ---- D-342 role integrity: a compared reference needs the CEO's signed approval of its exact contents ----
TPM_CODE = "export function award(n) { return n > 3; }   // written by the TPM\n"


def test_an_unapproved_artifact_is_refused(tmp_path):
    c, s, a = _setup(tmp_path, REFS)
    for key in (None, CEO_KEY):
        r = _pf("validate", c, s, a, "--root", tmp_path, key=key)
        assert r.returncode != 0 and "has not approved its contents" in r.stderr and "prototype/you.js" in r.stderr
    assert "has not approved" in _pf("verify-approvals", c, s, a, "--root", tmp_path, key=CEO_KEY).stderr


def test_an_approved_artifact_modified_afterwards_is_refused(tmp_path):
    c, s, a = _setup(tmp_path, REFS)
    assert _approve(tmp_path, s, "prototype/ui.css", "prototype/you.js").returncode == 0
    (s / "prototype" / "you.js").write_text(ART + "// one line more\n")
    for key in (None, CEO_KEY):
        r = _pf("validate", c, s, a, "--root", tmp_path, key=key)
        assert r.returncode != 0 and "prototype/you.js changed after the CEO approved it" in r.stderr, r.stderr
    assert "changed after" in _pf("verify-approvals", c, s, a, "--root", tmp_path, key=CEO_KEY).stderr
    assert _approve(tmp_path, s, "prototype/you.js").returncode == 0   # approved again, as it now is
    assert _pf("validate", c, s, a, "--root", tmp_path, key=CEO_KEY).returncode == 0


def test_the_tpm_cannot_approve_its_own_implementation_for_exact_reuse(tmp_path):
    # The TPM stages its own code as a "prototype", references it as exact, and declares it approved.
    c, s, a = _setup(tmp_path, {"src/static/award.js": [{"from": "prototype/award.js", "use": "exact"}]}, staged=())
    (s / "prototype" / "award.js").write_text(TPM_CODE)
    # 1. an approval written by hand, with no key at all
    import hashlib
    sha = hashlib.sha256(TPM_CODE.encode()).hexdigest()
    record = {"version": 1, "designs": [{"path": "prototype/award.js", "sha256": sha, "approved_by": "Yusuf", "words": "approved"}]}
    (tmp_path / ".design-approvals.json").write_text(json.dumps({"record": record, "checksum": "x", "hmac": "y"}))
    # 2. one signed with a key the TPM made up
    forged = tmp_path / "forged"
    forged.mkdir()
    (forged / "prototype").mkdir()
    (forged / "prototype" / "award.js").write_text(TPM_CODE)
    assert _approve(forged, forged, "prototype/award.js", key="a-key-the-tpm-made-up").returncode == 0
    for root in (tmp_path, forged):
        signed = _pf("validate", c, s, a, "--root", root, key=CEO_KEY)
        assert signed.returncode != 0 and "not signed with the CEO approval key" in signed.stderr, signed.stderr
        mac = _pf("verify-approvals", c, s, a, "--root", root, key=CEO_KEY)
        assert mac.returncode != 0 and "not signed with the CEO approval key" in mac.stderr
        nokey = _pf("verify-approvals", c, s, a, "--root", root)
        assert nokey.returncode != 0 and "cannot be verified" in nokey.stderr
    # 3. the TPM cannot sign as itself, and cannot sign at all without the key
    assert "the CEO's name" in _approve(tmp_path, s, "prototype/award.js", by="tpm").stderr
    assert "key is required" in _approve(tmp_path, s, "prototype/award.js", key=None).stderr


def test_references_that_only_ask_for_the_look_need_no_approval(tmp_path):
    c, s, a = _setup(tmp_path, {"src/static/ui.css": ["prototype/ui.css"]}, staged=("ui.css",))
    r = _pf("validate", c, s, a, "--root", tmp_path)
    assert r.returncode == 0 and "approv" not in r.stderr
    assert _pf("verify-approvals", c, s, a, "--root", tmp_path).returncode == 0


def test_the_release_check_verifies_the_ceo_signature(tmp_path, monkeypatch):
    sys.path.insert(0, str(SCRIPTS))
    import release_eligibility as rel
    approved = tmp_path / "scripts" / ".approved"
    (approved / "prototype").mkdir(parents=True)
    (approved / "prototype" / "you.js").write_text(ART)
    (approved / "contracts.json").write_text(json.dumps({"prototype_refs": {"src/static/you.js": [{"from": "prototype/you.js", "use": "exact"}]}}))
    for k in ("SWBP_CEO_APPROVAL_KEY", "SWBP_CEO_APPROVAL_KEY_FILE"):
        monkeypatch.delenv(k, raising=False)
    assert rel._check_design_approvals(tmp_path)[0] is False                 # nothing approved
    assert _approve(tmp_path, approved, "prototype/you.js").returncode == 0
    assert rel._check_design_approvals(tmp_path)[0] is False                 # no key here: cannot verify, so no
    monkeypatch.setenv("SWBP_CEO_APPROVAL_KEY", CEO_KEY)
    assert rel._check_design_approvals(tmp_path)[0] is True
    (approved / "prototype" / "you.js").write_text(ART.replace("5", "6"))
    ok, why = rel._check_design_approvals(tmp_path)
    assert not ok and "changed after the CEO approved it" in why
    (approved / "contracts.json").write_text(json.dumps({"files": ["src/a.py"]}))  # ordinary work
    assert rel._check_design_approvals(tmp_path) == (True, "")



# ---- a freeze without the key (the VM) never takes an unverifiable approval as verified ----
def test_a_keyless_freeze_refuses_unless_night_manager_verified_these_exact_files(tmp_path):
    c, s, a = _setup(tmp_path, REFS)
    assert _approve(tmp_path, s, "prototype/ui.css", "prototype/you.js").returncode == 0
    alone = _pf("validate", c, s, a, "--root", tmp_path)                       # a standalone VM run
    assert alone.returncode != 0 and "cannot be verified" in alone.stderr
    emitted = _pf("verify-approvals", c, s, a, "--root", tmp_path, "--emit", key=CEO_KEY)   # on the Mac
    assert emitted.returncode == 0, emitted.stderr
    seen = json.loads(emitted.stdout)
    assert set(seen) == {"prototype/ui.css", "prototype/you.js"}
    vm = _pf("validate", c, s, a, "--root", tmp_path, verified=emitted.stdout)  # the same files reach the VM
    assert vm.returncode == 0 and "the files here are the files it verified" in vm.stderr, vm.stderr
    (s / "prototype" / "you.js").write_text(ART.replace("5", "6"))             # swapped after the Mac checked
    swapped = _pf("validate", c, s, a, "--root", tmp_path, verified=emitted.stdout)
    assert swapped.returncode != 0 and "changed after the CEO approved it" in swapped.stderr
    # ...and the record edited to match it, as a TPM in the VM could (no key there to see the broken signature)
    import hashlib
    rec = json.loads((tmp_path / ".design-approvals.json").read_text())
    for d in rec["record"]["designs"]:
        if d["path"] == "prototype/you.js":
            d["sha256"] = hashlib.sha256((s / "prototype" / "you.js").read_bytes()).hexdigest()
    (tmp_path / ".design-approvals.json").write_text(json.dumps(rec))
    edited = _pf("validate", c, s, a, "--root", tmp_path, verified=emitted.stdout)
    assert edited.returncode != 0 and "is not the file Night Manager verified on the Mac" in edited.stderr, edited.stderr
    assert _pf("validate", c, s, a, "--root", tmp_path, verified="not json").returncode != 0
    assert _pf("validate", c, s, a, "--root", tmp_path, verified="{}").returncode != 0


def test_a_keyless_freeze_of_ordinary_work_needs_nothing(tmp_path):
    c, s, a = _setup(tmp_path, {"src/static/ui.css": ["prototype/ui.css"]}, staged=("ui.css",))
    r = _pf("validate", c, s, a, "--root", tmp_path)
    assert r.returncode == 0 and "D-342" not in r.stderr
