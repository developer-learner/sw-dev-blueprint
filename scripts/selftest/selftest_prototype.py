"""D-235: the CEO-approved design prototype is a frozen spec artifact.

Everything M2 passed 141 frozen tests yet looked noticeably different from
the prototype the CEO approved: the coder never saw it. The prototype now
freezes under scripts/.approved/prototype/ (hash-pinned like captures/), and
contracts.prototype_refs maps a source file to the prototype files its coder
prompt carries.
"""

import json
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
                                          "SWBP_PROTOTYPE_CHARS": budget})


def test_coder_prompt_carries_the_referenced_prototype(tmp_path):
    r = _prototype_context(tmp_path, {
        "src/static/app.js": ["prototype/index.html"],
        "src/static/other.js": ["prototype/big.js"]})
    assert r.returncode == 0, r.stderr
    assert "### prototype (prototype/index.html)" in r.stdout
    assert "<main id='day'>Day</main>" in r.stdout
    assert "it is NOT the file you write" in r.stdout
    assert "big.js" not in r.stdout          # another file's reference


def test_prototype_context_respects_its_budget(tmp_path):
    r = _prototype_context(tmp_path, {
        "src/static/app.js": ["prototype/big.js", "prototype/index.html"]}, budget="40")
    assert r.returncode == 0, r.stderr
    assert "truncated at the prompt budget; 60 more chars" in r.stdout
    assert "prototype/index.html omitted" in r.stdout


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
    assert "REFREEZE FAIL (D-235)" in src
    assert 'cp -R "$APPROVED/prototype" "$VIEW/prototype"' in (SCRIPTS / "tpm-view.sh").read_text()
    assert "prototype_context \"$1\"" in ORCHESTRATE.read_text()
