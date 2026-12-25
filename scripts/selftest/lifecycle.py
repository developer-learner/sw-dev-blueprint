"""A whole milestone on this machine, through the shipped launcher (D-288).

`scripts/swbp` freezes and builds an app set up like Everything: a three-line
`.swbp`, JavaScript files, a service worker and one Python file. Only three
things are stood in for: the container (commands run directly), the models (a
scripted server) and, on a Mac, the operating-system name the VM check reads.
With SWBP_LIFECYCLE_SANDBOX=real (in the dev VM) the container is the real one;
scripts/selftest/e2e-sim.sh runs the milestones that way.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
REAL = os.environ.get("SWBP_LIFECYCLE_SANDBOX") == "real"
MAIN, PAGE, STORE, APP, SW = ("src/main.py", "src/static/index.html", "src/static/store.js",
                              "src/static/app.js", "src/static/sw.js")

SANDBOX = """#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd -P)"
while [ "$#" -gt 0 ]; do
  case "$1" in --rw) mkdir -p "$2"; shift 2 ;; --image) echo sim; exit 0 ;; --) shift; break ;; *) break ;; esac
done
[ ! -e "$SIM_PODMAN_DOWN" ] || { echo "sandbox-run: podman is not running" >&2; exit 125; }
export PYTHONPATH="$PWD:$here/pytest_plugins" PYTHONDONTWRITEBYTECODE=1 SWBP_TEST_TIMEOUT=60
[ "$1" != mypy ] || exit "${SIM_MYPY_RC:-0}"
if [ "$1" = pytest ]; then shift; set -- "$SIM_PYTHON" -m pytest "$@"; fi
exec "$@"
"""


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def commit_all(repo, message):
    git(repo, "add", "-A")
    git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def identity(repo):
    git(repo, "config", "user.email", "sim@example.invalid")
    git(repo, "config", "user.name", "sim")


def make_builder(root: Path, source: Path = REPO) -> Path:
    """This checkout as a committed builder whose sandbox runs commands directly."""
    builder = root / "builder"
    for name in git(source, "ls-files", "--cached", "--others", "--exclude-standard").splitlines():
        if name.startswith(("docs/", "project-trail/", "spike/", "tasks/")) or not (source / name).is_file():
            continue
        (builder / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, builder / name)
    if not REAL:
        (builder / "scripts/sandbox-run.sh").write_text(SANDBOX)
    git(builder, "init", "-q", "-b", "main")
    identity(builder)
    commit_all(builder, "builder")
    return builder


class Models:
    """The coder's replies per file, and the planner's, in order. A reply may be
    a function: what it does happens while that model is working. A number is an
    HTTP error, and None a connection the server drops."""

    def __init__(self):
        self.coder, self.em, self.log = {}, [], []
        self.block, self.blocked, self.over = None, threading.Event(), threading.Event()  # a reply that never comes
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def send(self, payload):
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.send({"object": "list", "data": [{"id": "sim-em"}, {"id": "sim-coder"}]})

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                user = req["messages"][1]["content"]
                target = re.search(r"Write EXACTLY one file: (\S+)", user)
                if target:
                    if target.group(1) == outer.block:
                        outer.log.append((outer.block, user))
                        outer.blocked.set()
                        outer.over.wait()
                        return
                    role, queue = target.group(1), outer.coder.get(target.group(1), [])
                    reply = queue.pop(0) if queue else "=== NO CHANGES ==="
                elif user.strip() == "SMOKE_OK":
                    role, reply = "smoke", "SMOKE_OK"
                else:
                    role, reply = "em", outer.em.pop(0) if outer.em else "{}"
                outer.log.append((role, user))
                reply = reply() if callable(reply) else reply
                if reply is None:
                    return
                if isinstance(reply, int):
                    return self.send_error(reply)
                self.send({"id": "sim", "model": req.get("model", ""), "object": "chat.completion",
                           "choices": [{"index": 0, "finish_reason": "stop",
                                        "message": {"role": "assistant", "content": reply}}],
                           "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def calls(self):
        return [role for role, _ in self.log]


def new_file(path, text):
    return f"=== FILE: {path} ===\n{text}\n=== END FILE ==="


def edit(old, new):
    return f"<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE"


class App:
    """One app with its builder and models. `swbp` runs the shipped launcher."""

    def __init__(self, root: Path, builder: Path):
        self.root, self.builder, self.repo, self.models = root, builder, root / "everything-sim", Models()
        shim = root / "bin"
        shim.mkdir(parents=True)
        (shim / "uname").write_text("#!/bin/sh\necho Linux\n")
        (shim / "uname").chmod(0o755)
        self.env = {**os.environ, "PATH": f"{shim}:{Path(sys.executable).parent}:{os.environ['PATH']}",
                    "HOME": str(root), "XDG_CACHE_HOME": str(builder.parent / "cache"),
                    "SIM_PYTHON": sys.executable, "SANDBOX_LLM_HOST": "127.0.0.1",
                    "SANDBOX_LLM_PORT": str(self.models.port), "SWBP_EM_MODEL": "sim-em",
                    "SWBP_CODER_MODEL": "sim-coder", "SWBP_DASHBOARD": "0"}
        self.podman_down = root / "podman-down"      # while it exists, no container runs
        self.env["SIM_PODMAN_DOWN"] = str(self.podman_down)
        if REAL:
            (shim / "podman").write_text(f'#!/bin/sh\n[ ! -e "{self.podman_down}" ] || exit 125\n'
                                         f'exec {shutil.which("podman")} "$@"\n')
            (shim / "podman").chmod(0o755)
        if REAL:        # Podman keeps its images under the real home, also when a test sets another
            self.env.update(HOME=os.environ["HOME"], XDG_DATA_HOME=f"{os.environ['HOME']}/.local/share")
        for name in [k for k in self.env if k.startswith("GIT_")]:
            del self.env[name]

    def create(self, build="src/"):
        repo = self.repo
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        identity(repo)
        (repo / ".swbp").write_text("repo=developer-learner/sw-dev-blueprint\n"
                                    f"ref={git(self.builder, 'rev-parse', 'HEAD')}\ntrack=main\n")
        (repo / ".gate-paths").write_text(f"build={build}\ntest=tests/\n")
        (repo / ".gitignore").write_text(
            ".pipeline-state/\n.measurement/\n.catch-ledger.json\n.cache/\n.em-archive/\n"
            ".coder-archive/\n__pycache__/\nscripts/.approved/incoming/\n")
        (repo / "requirements.txt").write_text("")
        (repo / "tasks").mkdir()
        (repo / "tasks/CURRENT.md").write_text("# Status\n")
        commit_all(repo, "app")
        return self

    def swbp(self, command, *args, **env):
        return subprocess.run([str(self.builder / "scripts/swbp"), command, "--app", str(self.repo),
                               *(["--", *args] if args else [])],
                              capture_output=True, text=True, env={**self.env, **env}, timeout=300)

    def stage(self, files, briefs, dag="", pins=None, tests=None, criteria="", prd=None, erd=None, **contracts):
        incoming = self.repo / "scripts/.approved/incoming"
        shutil.rmtree(incoming, ignore_errors=True)
        (incoming / "tests").mkdir(parents=True)
        version = self.version() + 1
        body = [f"# ERD-DELTA v{version}", "", "## Changed acceptance criteria", "", criteria or "None.", "",
                "## Superseded acceptance criteria", "", "None.", "", "## Changed files", "",
                *(f"- `{f}`" for f in files), "", "## Test-to-file mapping", ""]
        body += [f"* `{node}` -> `{owner}`" for node, owner in (pins or {}).items()]
        body += ["", "## Task DAG", "", dag, "", "## Coder briefs (verbatim)", ""]
        for i, (path, brief) in enumerate(briefs.items(), 1):
            body += [f"### T{i} — {path} (replaces)", brief, ""]
        (incoming / "ERD-DELTA.md").write_text("\n".join(body))
        staged = {"erd_version": version, "files": list(files), "changed_files": list(files),
                  "entry_points": [], **({"test_mapping": pins} if pins else {}), **contracts}
        (incoming / "contracts.json").write_text(json.dumps(staged, indent=2))
        for name, text in (tests or {}).items():
            (incoming / "tests" / name).write_text(text)
        for name, text in (("PRD.md", prd), ("ERD.md", erd)):
            if text:
                (incoming / name).write_text(text)

    def version(self):
        path = self.repo / "scripts/.approved/VERSION"
        return int(path.read_text()) if path.exists() else 0

    def freeze(self, **env):
        return self.swbp("refreeze", "scripts/.approved/incoming", **env)

    def build(self, **env):
        return self.swbp("orchestrate", **env)

    def start_build(self):
        """The build in its own process group, as a terminal or an SSH session runs it."""
        return subprocess.Popen([str(self.builder / "scripts/swbp"), "orchestrate", "--app", str(self.repo)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env,
                                start_new_session=True)

    def subjects(self):
        return git(self.repo, "log", "--format=%s").splitlines()

    def close(self):
        self.models.over.set()
        self.models.server.shutdown()
