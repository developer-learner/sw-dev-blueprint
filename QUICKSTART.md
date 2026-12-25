# QUICKSTART.md — zero to a green frozen suite, one Linux box

> Prove the pipeline on your machine before you learn its theory: build the
> bundled example spec — a real bookmarks API, 21 frozen tests, built by this
> exact pipeline on 2026-07-16 — end to end. Roughly 30 minutes of commands
> plus a ~10-minute one-time container build. No GitHub account, no spec
> authoring, no VM split.
>
> **macOS:** the build step hard-requires Linux; set up the Lima VM first
> (`docs/DEV-VM-SETUP.md`), copy the project in with `scripts/vm-sync start
> <project>`, run the steps below inside the VM path it prints, and bring the
> result back with `scripts/vm-sync land` (D-205). On a bare Linux box
> everything runs in one place — this page assumes that.

## Step 0 — what you need

| Need | Verify | Notes |
|------|--------|-------|
| git with identity | `git config user.name && git config user.email` | both non-empty, else `git config --global` them — the pipeline's own commits silently no-op without an identity, so pre-flight fails closed on it |
| Python 3.12+ | `python3 --version` | — |
| Podman | `podman info` | the frozen suite runs sandboxed (`--network none`, repo read-only); there is no unsandboxed fallback (D-30) |
| ruff | `ruff --version` | the freeze gate lints staged tests and fails closed without it (D-67) |
| A local LLM server | `curl -sf http://localhost:1234/v1/models` | LM Studio, llama.cpp server, vLLM — anything OpenAI-compatible. Port 1234 assumed below; override with `SANDBOX_LLM_PORT` |
| `gh` CLI (optional) | `gh auth status` | only used on the Mac for the pre-run CI health check (D-85, D-298); without it the check reports inconclusive and the run proceeds |

The model matters more than the server: a **~27B-class dense model with
32K context** is the proven floor here — smaller or heavily-MoE models failed
real task work in this repo's own history (D-12/D-14/D-66). It must return
its answer in `content`, not only as reasoning (Rule 1). Quick check in 20
seconds (the full admission test is `scripts/seat-check.sh coder` and
`scripts/seat-check.sh em`):

```bash
MODEL=$(curl -s http://localhost:1234/v1/models | python3 -c \
  'import sys,json; print(json.load(sys.stdin)["data"][0]["id"])')
curl -s http://localhost:1234/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"Reply with just OK\"}],\"max_tokens\":5}"
```

PASS: `content` says OK. If `content` is empty and `reasoning_content` holds
the answer, the backend returns reasoning only — fix the model's profile or
load another model before going on.

## Step 1 — create a project

With the blueprint checked out locally, create the app next to it:

```bash
cd sw-dev-blueprint
./scripts/new-project.sh myproj
```

`../myproj` gets product scaffolding, its own CI plus the `swbp-guard`
workflow, a `.swbp` pin to this checkout's HEAD, and one seed commit made
through the provenance broker — no scripts, hooks, or manifests (D-186). Fill
the bracketed placeholders in its `CLAUDE.md` / `README.md` (project
description, stack, contacts) and commit them with
`./scripts/swbp commit --app ../myproj -- "docs: fill project details" -A`.
Every pipeline step is `./scripts/swbp <step> --app ../myproj`; the builder
version changes only when you edit `.swbp` between milestones.

## Step 2 — map the model seats

```bash
mkdir -p ~/.config/sw-dev-blueprint
cat > ~/.config/sw-dev-blueprint/models.env <<'EOF'
SWBP_EM_MODEL=your-model-id-as-served
SWBP_CODER_MODEL=your-model-id-as-served
# Optional when the server is not at localhost:1234:
# SANDBOX_LLM_HOST=host.lima.internal
# SANDBOX_LLM_PORT=1234
EOF
```

Use the exact id `/v1/models` returned; the same model in both seats is fine
to start. No mapping is a hard halt, never a silent substitution (D-53).
The orchestrator resolves the endpoint here before its reachability probe;
an explicitly exported host or port overrides the corresponding file value
for that run (D-180).

All commands from here run in the blueprint checkout (`cd sw-dev-blueprint`)
and target the app with `--app ../myproj`. On macOS, run Steps 3, 5 and 6
inside the Linux dev VM through `scripts/vm-sync` (the orchestrator refuses
Darwin, D-152 — see `docs/DEV-VM-SETUP.md`).

## Step 3 — pre-warm the sandbox (one-time, ~10 min)

```bash
(cd ../myproj && ../sw-dev-blueprint/scripts/sandbox-run.sh -- true)
```

Builds the container image the frozen tests run in. Do it now so the freeze
and the build don't eat the image build inside their own timeouts.

## Step 4 — stage the example spec

```bash
IN=../myproj/scripts/.approved/incoming
mkdir -p $IN/tests
cp examples/minimal-spec/PRD.md examples/minimal-spec/ERD.md \
   examples/minimal-spec/contracts.json $IN/
cp examples/minimal-spec/tests/storage_tests.py $IN/tests/test_storage.py
cp examples/minimal-spec/tests/api_tests.py     $IN/tests/test_api.py
```

These four artifacts — PRD, ERD, contracts, frozen tests — are what the TPM
(a frontier chat you operate) authors for every real milestone. Today they
are pre-written; `examples/minimal-spec/README.md` explains each one.

## Step 5 — freeze it

```bash
./scripts/swbp refreeze --app ../myproj -- scripts/.approved/incoming
```

The mechanical preflights ARE the verdict (D-121) — once every gate is green
the freeze auto-applies and commits itself (`refreeze vN` message tag); use
`./scripts/swbp refreeze --app ../myproj -- --diff scripts/.approved/incoming` for a read-only preview first. The spec is now
version-stamped and hash-pinned under `scripts/.approved/` + `tests/` —
from here on, no agent can change what "done" means.

## Step 6 — build it

```bash
./scripts/swbp orchestrate --app ../myproj
```

What you'll watch: pre-flight (including an LLM round-trip smoke test) → the
EM decomposes the ERD into a validated 2-task plan → the coder writes
`src/storage.py` and its mapped tests run sandboxed → same for `src/api.py` →
delta-mapped verdict → `21 passed` → a `[success]` commit (D-112; the full
frozen suite is an on-demand `--full-suite` regression check). Most of the elapsed
time is model inference.

The green suite is the proof, but the app is real: serve it with
`.venv/bin/uvicorn src.api:app` and exercise the routes the frozen ERD in
`scripts/.approved/` names.

## If it halts

| Symptom | Meaning | Move |
|---------|---------|------|
| pre-flight: no LLM reachable | server down or wrong port | start it, or `SANDBOX_LLM_PORT=8000 ./scripts/swbp orchestrate --app ../myproj` |
| empty smoke reply / JSON parse errors | the seat returns reasoning but no content | Rule 1 — run `scripts/seat-check.sh`; fix the profile or seat another model |
| pre-flight: working tree not clean | uncommitted changes | commit or stash, re-run |
| hard halt: role has no model mapping | models.env missing or typo'd | Step 2 — the id must match `/v1/models` exactly |
| exit 2 + `.pipeline-state/escalations/BATCH.md` | the pipeline says the SPEC is wrong | the TPM escalation loop — `docs/ESCALATION.md`. You won't hit it on the example spec. |

Two retries on the same error and still stuck: stop and read the matching
doc — that discipline (Rule 2) is the system, not a suggestion.

## What you just proved, and where depth lives

You ran the entire trust chain: a human-approved frozen spec, a shell that
owns all procedure, model seats with no filesystem access, and a sandboxed
frozen suite as the oracle — the delta-mapped verdict is the definition of
done (D-112; the full suite is an on-demand `--full-suite` check).

Go deeper strictly on demand:

- **Your own project (milestone 1):** name your TPM seat — a frontier web
  chat, `scripts/tpm-agent.sh`, or the LLM already on the job (D-139) — and
  have it author the four
  artifacts — read `docs/TPM-ROLE.md` (the seat's job description) and
  `docs/CEO-PLAYBOOK.md` (the operator rhythm), then repeat Steps 4–6 with
  its output. Note: a real project also completes the full onboarding
  (BLUEPRINT.md Steps 3–7 — real description, adapted stack, all placeholders
  filled); this walkthrough project skipped that because it is throwaway.
- **The first time a run exits 2:** read `docs/ESCALATION.md` — the failure
  ladder and the TPM bundle round-trip. Not before.
- **Several projects:** each app pins its own builder version in `.swbp`.
  Adopt a newer builder by changing that ref between milestones
  (`./scripts/swbp commit --app <app> -- "<subject>" .swbp`); there is
  nothing to copy or sync (D-186, stage F D-218).
- **Why it is built this way:** `docs/DECISIONS.md` — 80+ dated decisions,
  each traceable to a failure. Read entries as you hit their subject, not
  front to back.
