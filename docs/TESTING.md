# TESTING.md — Testing Strategy

> Strategy and conventions, not results.
> The frozen suite in `tests/` is TPM-authored and hash-pinned (INV-1) —
> it is not written or edited by any agent, ever. This file describes the
> STYLE the TPM works in when authoring that suite, plus how to run and
> read results.

---

## Who writes the tests

The TPM (the CEO-assigned spec seat, D-139 — web chat, scoped agent, or the
same LLM already on the job) authors the frozen suite alongside
the ERD/contracts, at spec time, **before the implementation exists**
(INV-1, D-31). They enter the repo only via `scripts/refreeze.sh` — which
auto-applies once every mechanical preflight is green (D-121) — and are
hash-pinned in
`scripts/.approved/frozen-manifest`. No agent — coder, EM, or conductor
— may create or modify a file under `tests/`. See `docs/TPM-ROLE.md`
for the top tier's job description and `docs/ESCALATION.md` for how
test-suite errors are corrected (spec delta round-trip, never a direct
edit).

---

## Philosophy

- Test behavior, not implementation
- Tests should read like documentation
- If it's hard to test, the design is wrong — fix the design (revised
  ERD, refreeze) rather than tolerate untestable code
- Coverage target: 80% on business logic, not on route boilerplate — the
  ratchet may drift per project (Rule 3)
- **Parsimony is a spec property.** One test per acceptance criterion is
  the default; a second test earns its place only by exercising a
  different surface (unit vs API vs UI) or a distinct failure class. When
  a unit test and an API test would assert the same fact, one is carrying
  the other — write the one that reads better as documentation.
- **Suite size is a review item at every freeze.** A diff that grows
  `tests/` without a corresponding PRD acceptance-criterion change is a
  smell, and it belongs in the freeze review. The suite is the oracle, but
  it is also collected, parsed, and diffed on every run — weight is debt
  with a hash.

## Test retirement (spec-delta only)

A test that has never failed is not evidence that it is useless — a good
regression test is SUPPOSED to stay green (D-209). Silence alone never makes
a retirement candidate. A frozen test becomes a candidate only on positive
evidence, judged by the TPM:

- **Relevance:** it no longer maps to a current acceptance criterion or
  locked surface (the requirement changed or was removed).
- **Redundancy:** another frozen test checks the same behavior at least as
  strictly.
- **Discrimination:** a mutation pass (`scripts/mutation-pass.sh`) shows it
  kills no mutant that the rest of the suite does not also kill.
- **Cost:** it is slow, flaky, or brittle enough that its upkeep outweighs
  what only it catches.

A candidate leaves through the same `refreeze.sh` delta path as any other
spec change — never by direct edit. This is advisory TPM guidance, not a
mechanical gate. The standing question at every freeze: if a test could not
fail under any plausible regression, it is ceremony, not coverage — and the
way to show that is a mutation pass, not a quiet history.

---

## Test Types (style guidance for the TPM)

Layout mirrors the project's file inventory; every frozen test file must
observe the system only through `contracts.entry_points` + `contracts.routes`
(INV-4, checked by `scripts/check-test-surface.py` at freeze time).

| Type | Typical location | Tool | Style note |
|------|------------------|------|------------|
| Unit | `tests/services/`, `tests/utils/` | pytest | One file per source file; every acceptance criterion in the ERD has at least one test |
| Integration | `tests/integration/` | pytest | For flows that touch DB or external services; externals require a captured probe (D-56) |
| API | `tests/api/` | pytest + httpx (`TestClient`, in-process) | Every locked route in `contracts.routes` gets tests; no real sockets (sandbox has `--network none`) |

---

## Running Tests

```bash
# All tests
pytest

# With coverage report
pytest --cov=src --cov-report=term-missing

# Specific file
pytest tests/services/test_project_service.py

# Specific test
pytest tests/services/test_project_service.py::test_create_project_returns_id

# Verbose
pytest -v

# Stop on first failure
pytest -x

# Template control-plane validation (runs even before src/ exists)
ruff check --isolated --select E4,E7,E9,F scripts/
pytest scripts/selftest/selftest_gates.py -q
pytest scripts/selftest/selftest_plane_snapshot.py -q
pytest scripts/selftest/selftest_mutation_pass.py -q

# Standalone harness form (same checks, no pytest required)
python3 scripts/selftest/selftest_plane_snapshot.py

# Full control-plane selftest suite (requires pytest, repo deps, and ruff on PATH)
pytest scripts/selftest/selftest_*.py -q
```

> **Control-plane selftest environment.** Always run `scripts/selftest/selftest_*.py`
> with BOTH the Python venv holding `pytest` + project dependencies (e.g. `pydantic`)
> **and** `ruff` on `PATH` (for example on macOS with Homebrew:
> `PATH="/opt/homebrew/bin:<venv>/bin:$PATH" pytest scripts/selftest/selftest_*.py -q`).
> Running with bare `/usr/bin/python3` or without `ruff` on `PATH` produces misleading
> failures across `refreeze.sh` (D-67) and coder lint-gate (D-74) selftests.
> Note: default `pytest` discovery ignores `selftest_*.py`, so pass the glob explicitly.

> **Collect vs standalone.** Every selftest module must expose at least one
> pytest-collectable `test_*` entry point, even if its scenarios live behind a
> `main()` harness. A module that only runs under `if __name__ == "__main__"`
> is invisible to CI collection — the D-168 snapshot suite shipped that way and
> a launch-breaking regression passed locally while 47 of 469 suite checks
> failed against real source. Slice-level extraction tests prove the slice;
> only whole-file execution from the real entry point proves the composition.

> **Oracle-strength measurement (D-161).** At freeze cadence—not on every
> run—curate a small TSV of plausible one-line defects and run
> `scripts/mutation-pass.sh --repo <child> --mutants <file> --out <report>`.
> The runner clones the exact child HEAD and never edits its checkout. A
> survivor is evidence that the frozen suite does not discriminate that defect;
> record it for the TPM, but do not fail the build or weaken D-44's live check.

---

## When the full suite runs

Prove a change before its pull request, not on GitHub (D-316):

| Where | What runs |
|---|---|
| Milestone | the full suite once on the build, then the iPhone run where the app has one |
| Direct fix | on the Mac, the tests of the files it touches and of what imports them, before the pull request |
| GitHub, every commit | the same core check: lint, types, all test files load, the first page is served |

A green GitHub check does not mean the suite passed. Say which tests you ran.

Every plan revision must map every runnable test in the frozen milestone scope. The validator reports missing collected node IDs before accepting the plan. A revision may move a test to another task. The current frozen collection determines which parameter cases still exist.

Steady-state cadence (D-28, D-75, D-112): each task's mapped frozen tests
run right after that task; the delta's verdict run closes the milestone at
run end — the mapped tests plus every DEPENDENT frozen test (its file
reaches, directly or transitively through the import graph, a module the
milestone created or modified, or sits under a modified conftest.py's
directory, D-188/D-191) (the full frozen suite is an on-demand `--full-suite`
regression check); the freeze itself verifies only the delta (the D-75
red-before-green check, which is confined to the Linux sandbox and halts
if it cannot obtain a readable report). A full-suite run
at freeze time is **catch-up only** — for freezes where `src/` changed
outside the pipeline (the testchat v65 case). A steady-state freeze that
re-runs the whole suite is duplicating the run's own closing gate, not
adding safety.

D-244 reports incomplete pre-implementation evidence as INCONCLUSIVE.
Check the failure reason before relying on a red result. Only a file whose
selected, pinned tests all passed can explain its own early smoke pass.

D-245 rechecks live completed tasks when the file changes or the task
lacks an output hash. Rechecking spends no model attempt. It includes
module checks, applicable lint, mapped tests and smoke checks. An edit
during acceptance or before ledger recording invalidates that evidence.

D-264 extends that recheck to a refreeze that re-plans. A completed task
whose accepted bytes are unchanged, and whose file, mapped tests and
contracts no newer freeze names, is rechecked even when its plan entry
changed. The coder runs only if the recheck fails. A failed recheck is
counted against the task's strike budget, as under D-249.
D-266: a changed brief or repair note counts as naming the file, declared or
not, so a correction is never skipped because the old file still passes.

D-280 runs the tests of waiting rechecks together, once, before any coder call,
or leaves them to the milestone verdict when nothing is left to build. A red
shared run rechecks each file alone. Tests the freeze changed never wait.

One test, with its setup and teardown, may take 300 seconds (D-278). After that
the run stops and names the test and the line it was on. Set
`SWBP_TEST_TIMEOUT` to other whole seconds, or 0 to turn it off. In a task's
own run it counts as a failed test. In a milestone verdict it is `HUNG_TEST`,
never a flake. The limit for a whole run is still 30 minutes.

D-246 resolves Uvicorn module targets in argument lists, literal subprocess
commands and uvicorn.run calls. Native C/C++ source references must match a
literal filename in reachable Python code. Unresolved native sources, native
headers and ambiguous recognized server launches trigger full coverage.

The dependent set is computed by `validate-plan.py --dependent-ids` from the
plan, the frozen node-ids, and the actual tree. When that selection is
UNCERTAIN — a frozen test file missing from the tree, a plan task file
missing, or an unparseable file in the import graph — the command exits 1
and the verdict block falls back to the full frozen suite (D-191). It never
silently narrows to the mapped union: the silent exclusion of unparseable
inputs is exactly how vortex v43 reached [success] with the full suite red.

A non-Python inventory file (`app.js`, `index.html`, a stylesheet) has no
import edge, so the import graph cannot see its tests. When the milestone
touches one, the selector checks browser fixtures, Playwright imports
through helpers, and asset basenames in tests, ancestor conftests and
imported Python helpers.
For Python changes, it follows relative imports, absolute imports and
aliases under configured build roots. It checks all matching files if
roots share an import name. Dynamic loading can still hide dependencies.
Use `--full-suite` for broader regression coverage.

At freeze time, `refreeze.sh` prints advisory warnings (D-293) for the `.js`,
`.mjs` and `.py` files in `changed_files`, and repeats them after the freeze:
- no test was ever pinned to the file, now or in an earlier freeze. A smoke check
  or parse check cannot see that it does the wrong thing, so the fault shows up
  in another file's tests or in review;
- one file owns seven or more and most of the pinned tests while another has none;
- only tests of earlier freezes cover a JavaScript file, so nothing new checks
  this change. Often fine.
They never block the freeze. Fix the first two before building: pin a test to
each named file in `contracts.test_mapping` or the ERD-DELTA mapping.

Acceptance runs load a read-only builder plugin, `swbp_page_errors`
(D-232). For every test that uses Playwright's `page`, it records the
browser's uncaught page errors and console errors in the report. It only
observes and never changes an outcome. The failure evidence then quotes the
real cause, such as a load-time `ReferenceError`, instead of only the
timeout it caused.

Every collected frozen test must finish with an ordinary `passed` outcome.
Skipped, xfailed, xpassed, and xfail-marked passes are red acceptance results
(D-103): pytest's process-level success policy does not override the frozen
suite's role as the behavioral oracle.

---

## Test Database

```bash
# Tests use a separate test database
# Set in .env.test:
DATABASE_URL=postgresql://localhost/myapp_test

# Fixtures handle setup/teardown — never test against production DB
```

---

## Fixtures

```python
# conftest.py at tests/ root
# Standard fixtures available in all tests:

@pytest.fixture
def db_session():
    """Rolls back after each test."""
    ...

@pytest.fixture
def test_user():
    """A standard user for auth tests."""
    ...

@pytest.fixture
def auth_headers(test_user):
    """Authorization headers for API tests."""
    ...
```

---

## What We Don't Test

- FastAPI route boilerplate (the framework is already tested)
- Database migration scripts (tested by running them)
- Third-party library internals

---

## Known Issues / Flaky Tests

The flake ledger — `.pipeline-flakes.json` (D-111), local to each project —
is the machine-readable record of accepted flakes; it is never populated by
hand. `orchestrate.sh` reads it for D-77 triage and the D-111 recurring
threshold. A flaky test belongs in the ledger via the pipeline's own triage
or goes back to the TPM as a spec defect (D-58) — never in a prose table
that nothing reads.

---

## Machine-readable results

Tests produce a JSON report at `.cache/test-report.json` (via `pytest-json-report`).
The report is untrusted input: it is written by the pytest process, which runs
application code inside a sandbox whose `.cache` is writable. The only consumer
is `scripts/test-verdict.py`, a host-side tool that never runs in the sandbox:

- `prepare` — refuses a symlinked `.cache` and unlinks the previous report
  without following links.
- `<runner-status> [selector...]` — opens the report without following
  symlinks (regular file, single link, ≤ 64 MiB), then checks consistency:
  the report's `exitcode` must equal the runner status the host observed;
  summary counts must equal the per-record counts; the reported node IDs must
  cover exactly the frozen `scripts/.approved/test-nodeids` set (or the
  selected subset); every phase must be an ordinary pass. Exit 0 = pass,
  1 = failed acceptance (failing IDs + bounded detail on stdout),
  3 = unavailable or inconsistent evidence. 3 is never a green.
- `copy <dest>` — copies the report to a host-owned destination (the
  escalation bundle) without following symlinks.
- `prepare-redcheck` / `redcheck` — use the same safe cache access for the
  freeze preflight's advisory report. Its marker is written only under
  host-owned `.pipeline-state`, never into the sandbox's writable cache.

(Post-D-53 there is no "orchestrator agent" — orchestrate is a shell script
and consumes the verdict, never the human terminal output.)

The control-plane suite generates reports with the real plugin and passes them
through the production parser (D-110); synthetic reports remain for malformed
and rare outcome shapes. Accepted D-77 flakes are stored by node and successful
spec version in `.pipeline-flakes.json`. The third occurrence by default keeps
the suite red and creates a TPM bundle instead of granting another bypass
(D-111; threshold override: `SWBP_FLAKE_ESCALATION_THRESHOLD`). Before a
flake is accepted, the verdict scope is re-run once in the same order (D-219).
A red re-run keeps the suite red: it may be an interaction defect (a test that
fails after its neighbours but passes alone) or a flake that failed twice, and
the rule is fail-closed. A green re-run lets the flake be accepted, but that is
evidence, not proof, so the milestone lands labelled `[success] spec vN — WITH
ACCEPTED FLAKE`, never as a plain success (D-220).

A mapped test is never accepted this way. When mapped tests fail in the
verdict, the same re-runs only decide the name of the halt (D-268): drift if
any failure repeats, load-only if every test passes alone twice and the
repeated verdict is green. A load-only halt consults no model. Check machine
load and re-run the build once. A repeat at the same spec goes to the TPM.

The sandbox image is built by the builder at first use: `sandbox-run.sh`
builds the canonical `Containerfile` (or an app's override) when its content
tag is missing, at the start of the next pipeline run (D-222, superseding
D-123's CI build). No workflow builds it and nothing runs on a schedule; a
broken recipe surfaces as a build failure before any test runs. Static tests
pin the recipe (exact tool versions, no `COPY .`) and the recipe choice.

### Remaining limits (in-process pytest)

The verdict is a consistency check, **not** an attestation. Application code
runs inside the same pytest process that writes the report, and `.cache` is
writable from inside the sandbox. A sufficiently hostile in-process actor can,
after `pytest-json-report` has written the honest report at session end,
overwrite `.cache/test-report.json` with a fully consistent forged green
report (all-pass records, matching summary, `exitcode: 0`) and force
`session.exitstatus = 0` so the runner exits 0 — indistinguishable from a
genuine green run. The `exitcode`-equality check defeats the naive forgery
(a forged all-pass report while pytest actually exited non-zero is rejected);
closing the residual requires separating application execution from the
trusted test oracle and its observations. Moving only the JSON writer to the
host or another process does not establish that isolation: an untrusted
pytest process could still send fabricated results. That boundary redesign
is future work, not a claimed guarantee (D-189).

The constrained actors are the tool-free coder's reply and application code
executing inside the sandbox. They do not have write access to the host's
control plane, frozen node IDs, or `.pipeline-state`; the sandbox-writable
cache and all pytest process state remain untrusted. A compromised host,
container runtime, or human with checkout write access is outside this boundary.

**Accepted residuals (security plan, 2026-10-01).** The working threat model is
a *buggy* local model, not a hostile one. Under it, two known gaps are accepted
on purpose rather than fixed:

- the in-process report forgery above (closing it needs the isolation
  redesign, not more consistency checks);
- forged `Swbp-Role:` trailers: the app guard (D-192) reads the role from an
  unsigned commit trailer, so a commit can claim `tpm`. Signature-checked
  roles (`check-provenance.py --gate`) are deferred until an untrusted model
  or an outside contributor appears.

Both are listed so nobody reads the gates as stronger than they are.

### Source destination containment

The plan validator and coder appliers share `scripts/source_paths.py`
(D-190). Task paths must be canonical relative descendants of the configured
build lane: absolute paths, `.`/`..`, empty segments, and symlinked files or
ancestors are refused. The coder checks before calling the model and again
when applying its reply. Reads and writes walk directory descriptors without
following links; writes replace a temporary file atomically, preserving an
existing file's permissions while avoiding writes through hard links.

Control-plane regressions exercise rejected plans, direct edits, create
tasks, late symlink insertion, hard links, and normal nested custom lanes.
These are local filesystem and stubbed-runner checks, not a live VM milestone.

Completion-ledger coverage includes the success-cleanup boundary (D-113): with
runtime `spec_version` gone and newer freezes installed, the exact resolver,
range builder, restore, and reset blocks from `orchestrate.sh` must recover the
prior successful spec, include every intervening delta, restore exact matches,
and return delta-hit tasks to pending. Malformed/noncanonical history and a
missing intervening delta must halt; neither can be treated as empty history.
The same regression leaves a stale runtime version beside an empty task
checkpoint and proves the ledger remains authoritative; reset and edit scope
reuse one affected-task result so a second computation cannot fail open. The
baseline persists across same-spec retries, and both in-process decomposition
revision sites recompute and reapply scope before work continues.

---

## Mocking Policy

- Mock external HTTP calls (use `respx` for httpx)
- Mock email sending
- **Do not mock the database** — use a real test DB with transactions
- **Do not mock your own services** — if you need to mock it, split the dependency

## Existing-suite regression evidence (D-212)

An adopted project (D-165) keeps its pre-existing tests as a hash-pinned
snapshot, `legacy-pin.json` (at `scripts/.approved/` or the project root;
optional `known_failing` nodeid list). Those tests are not an oracle and
never gate acceptance — they were written with the implementation in view.
But a test of existing behavior that turns red is real evidence, so when a
milestone succeeds `orchestrate.sh` runs the pinned test files once in the
sandbox (`scripts/legacy-regression.py`) and records results. A clean claim
requires consistent runner, collection and outcome counts, coverage of each
pinned test file and any explicitly pinned `nodeids`. Old file-only pins
cannot establish individual case coverage. The report includes

- the result in `.measurement/legacy-v<N>.json` — counts, `regressions`
  (failing tests not in `known_failing`), pinned files whose bytes changed
  since adoption other than through refreeze, or why the suite could not run;
- one line in the milestone's `## Results` entry in `tasks/CURRENT.md`
  (committed with `[success]`), naming up to five regressions;
- the regression count in the `legacy_regressions` metrics column (blank
  when the suite could not run — unknown is never 0, D-219).

It is report-only: a regression never fails or blocks the milestone. A
suite that could not run says `NOT RUN`, never "no regressions". Projects
without a pin skip it entirely. Rich's 956-test suite takes about 4 seconds.

## End-to-end simulation and gate teeth (D-208)

- `scripts/selftest/lifecycle.py` runs whole milestones on one machine through
  the shipped launcher: only the container and the models are stood in for. Use
  it to test a normal, corrected, stopped, killed, interrupted, cancelled or
  discarded build (D-291), or one whose model server or container fails (D-299).
- `scripts/selftest/e2e-sim.sh` runs one full milestone through the real
  pipeline in the dev VM with scripted models (`e2e_fake_llm.py`) and checks
  that the gates fire, the catch ledger comes home, and a coder spec report
  reaches the EM. It then repeats the milestones above in the real container.
  Run it after changing orchestrate, refreeze, vm-sync or the gates: it needs
  the VM running and takes several minutes. It proves the plumbing, not model
  quality.
- `docs/mutation/<gate>.tsv` holds the curated mutants that prove each
  run-time gate's tests catch a planted defect. Re-run one with
  `scripts/mutation-pass.sh --repo . --mutants docs/mutation/<gate>.tsv --suite "<pytest command>"`.
  Each entry must match the code exactly once, which a self-test checks (D-291).
  Planting a fault by hand? Set `SWBP_MUTATION_PASS=1`, or that self-test fails on
  every fault and looks like a catch.
- `docs/mutation/catches.json` names, for faults caught before, the test that
  caught them. Add `--catches docs/mutation/catches.json` to a re-run and those
  tests go first: they must pass on the unchanged clone, and only an assertion
  that fails in a test's own body counts. A pass, any other exception (such as a
  timeout), an error or a fault not in the ledger runs the suite as usual (C11a). Refresh the ledger from a campaign's results with
  `scripts/mutation_catches.py ledger`.


## Checking a candidate for product review (D-247)

To add a check discovered after a clean full build, run
`scripts/swbp readiness --app <app> -- --require-host browser`.
This adds a local requirement to that verification record without changing
the frozen spec. A new build or VM import replaces the record. Declare
standing requirements in `contracts.host_checks` for future builds.

Run `scripts/swbp readiness --app <app> -- --require-ready` before offering
the build. Stop on nonzero exit. Add `--json` for automation. Without
`--require-ready`, the exit code only indicates whether inspection ran. A scoped run reports `full-run-needed` even if many tests ran.
The exception is a scoped verdict that ran every frozen test, all passing, with
a clean type check of the whole app. It counts as a full run (D-279).
Both an explicit full run and D-191 fallback can qualify. Starting a later
verdict replaces the previous receipt. A failed initial verdict stays visible
even if triage accepts a flake. A missing or interrupted record, an unmatched
success commit or a dirty working tree cannot yield ready.

**Reuse the recorded full run (D-294).** `vm-sync land` prints whether the
pipeline's full run covers the landed commit; the command above says the same at
any time.
- `ready`: do not run the whole suite again, before the next freeze or after a
  landing. Before a freeze, run only the new tests and those of files you touch.
- anything else: get a new full run through the pipeline (`--full-suite`), so
  that the result is recorded. A bare `pytest` proves it to nobody.
Reuse replaces a repeated suite only. Host checks, device checks, critical
tests and the freeze's own red check stay as they are. GitHub runs only the core
check (D-316).

After a required host check actually runs, engineering records its result
with `scripts/swbp readiness --app <app> -- --host browser pass` (or `fail`).
Use the ID from the frozen `host_checks` list. This records a human report,
never executes a command from the spec. On new legacy failures, skips or
modified pinned files, inspect the legacy report and document the disposition.
Use `-- --review-legacy <full-commit-sha> --disposition "<reason>"` where
`<full-commit-sha>` matches the verified candidate (`tested` or `finalized`);
the review binds to that candidate and the legacy report's SHA-256 digest. An
incomplete legacy run requires fresh verification.

**The iPhone run (D-300).** `scripts/swbp iphone-check --app <app>` runs the frozen
browser tests on the Mac in WebKit with an iPhone's screen, touch and text size,
then the app's own `uichecks/test_*.py`. Create that folder for an app people use
on a phone: from then on readiness needs a pass, which the command records itself.
- Put only what this engine cannot take from the frozen suite in `uichecks/`. It is
  outside the pipeline, which still tests in Chromium.
- `uichecks/not-on-iphone.txt` lists the frozen tests it cannot run, each with a
  reason (`tests/test_x.py::test_y  reason`). Give each a version in `uichecks/`.
- WebKit cannot go offline while a service worker runs. Stop the server instead.
- A test that needs the service worker and does not name `serviceWorker` itself
  carries `@pytest.mark.service_worker`.

The ignored `.measurement/readiness.json` stores one checksummed record, and
`.measurement/readiness-history.jsonl` retains full/fallback verdict history
across runs for milestone effectiveness reporting. On land, `vm-sync` transfers
`readiness.json`, merges valid entries from `.measurement/readiness-history.jsonl`
(preserving earlier specs and interrupted runs without blocking current
readiness transfer), transfers the corresponding `.measurement/legacy-v<N>.json`
report (verified against its digest and spec version), and transfers
`.measurement/assessment-v<N>.json` (verified against both the landed tip's
`milestone_sha` and its actual spec version), while clearing supplemental host
results and any VM-side legacy disposition. When inputs change after a
verified build, `readiness` reports `stale` along with the changed files,
still-valid evidence (including actual mutation detection counts), and what
needs rerunning. Commits that change only Markdown (under `docs/`, at the top
level or in `tasks/`) keep the result, and the ready message lists the files.
Any other file type in those folders needs a new full run. So does Markdown that
code may reach: named by another tracked file, linked, found by a recursive
folder search, or part of a built docs site (D-279). When in doubt the answer is
`stale`. A path that comes from outside the repository, such as a setting on one
machine, is not detected, so run the full suite after editing a document your
app loads that way.
Keep `.measurement/` ignored. The identity covers the pinned
builder, tracked files and modes except `tasks/CURRENT.md` and the two pipeline
ledgers, frozen manifest, and sandbox recipe tag. It does not attest to ignored
data, live services, the image binary or the honesty of host reports.
Engineering milestone exit codes remain unchanged.

### Protected app pushes and critical tests (D-251)

The local app pre-push hook requires the protected branch candidate to
equal the checked-out HEAD and pass the strict readiness command along
with existing guard and static checks. Keep engineering work on feature
branches. A server-side merge, a bypassed hook or an external distribution
system falls outside this local check. Run the strict command on the host
with the current receipt before handing over a build.

The TPM lists critical test cases in the frozen contracts. For example,

```json
{
  "critical_mutations": [
    {"file":"src/cart.py", "find":"return subtotal + tax", "replace":"return subtotal", "test":"tests/test_cart.py::test_tax_in_total"}
  ]
}
```

Each entry selects one exact collected test ID and one unique source
substring in the build lane. A clean full verdict automatically runs three
independent sandboxed phases in fresh isolated clones (with separate writable
`.cache` directories) of the tested commit: baseline, mutated probe, and
restored original. The baseline must pass, the mutated probe must fail with an
assertion in the named test file, and restoring the original implementation
must pass again. A survivor, stale anchor, missing case, restore failure,
runner error or inconclusive result blocks readiness. See `--json` under
`evidence.mutations` in declaration order. Refresh outdated probes via
refreeze. Omission carries the prior list. Explicit `[]` clears it. Existing
apps without declarations have no probes. The separate D-161 exploratory TSV
tool remains advisory.

### Ownership preview (D-252)

The static diff reads ownership pins and inventory from earlier freezes
since the last successful spec and overlays the incoming declaration.
When apply collects runtime-generated families, Blueprint additionally
checks their ownership before the freeze completes. A static-only preview
cannot discover generated tests. Failed sandbox collection retains the
existing static fallback. Both ownership checks are advisory.

## Module compatibility (D-248)

Use the TPM role example for each opted-in boundary. List bare pytest
families without parameter suffixes. The freeze checks the collected set,
including tests removed in a tests-only freeze. A file must be in the
inventory or already present under the configured build root. Plans touching
the owner or any listed consumer run the whole boundary in the final
verdict, including all parameter variants. Already mapped tests run once.
Task ownership and retries stay unchanged. For a format migration, exercise
old and new persisted inputs, malformed data and the actual consumer output.
A declaration alone cannot establish compatibility.

## Repair and test review after Everything M2.1 (D-254 through D-256)

In the preserved split run, 19 mapped failures listed the restore test first.
It also failed alongside other tests. Replay of the recorded failing sets at
EM consult boundaries found the first repeat at v42, attempt three of that
spec, following v41. The original run continued through v46. This replay
does not measure time saved or the success of an alternative repair.
The modular run reached 180 passes at v45 in a separate workspace. Its
integration task took five attempts. A split alone does not ensure success.

### Recovery procedure

During a normal retry-enabled run, the shell tracks exhausted pytest
failures in `.pipeline-state/repair-history.json`. One spec counts once
per owner file and exact node ID, including parameters. A failing node
may cover multiple assertions. Do not infer an identical root cause.
The second distinct exhausted spec goes to the TPM before another EM
consult. A pass clears the observation. Tests omitted by maxfail do not.
The record is local to that active checkpoint. Success clears it. Fresh
VM clones do not share history. Fail-fast mode keeps its existing behavior.

For a blocked owner, refreeze a new focused test mapped to that file, add
a new upstream responsibility to its dependencies, or put a changed line
like this in the active ERD-DELTA.md, outside the coder briefs.

    Repair strategy for `src/store.js`: First create loses text before any edit. Check initial projection separately from later merge.

A leading bullet, bold or a wrapped line still counts as the note (D-272).
Refreeze rejects one it cannot read. The guard checks the change in test,
dependency or note. The TPM must
evaluate whether it addresses the failure. A version bump or rewording
the coder brief alone cannot unlock the same blocked test. A new owner
has independent history. Keep all existing failing cases.

D-259 verifies the final prompt before unlocking that history. D-260
also applies the per-file limits in docs/ESCALATION.md. Test or dependency
changes alone cannot buy additional identical coder calls. Regression
coverage lives in selftest_repair_history.py and the DAG recheck harness.

### Basic cases

Within a D-248 module boundary, the optional field below names two distinct
members of that same boundary's producer_tests.

    "baseline_tests": {
      "initial task contains its text": "tests/test_store.py::test_create",
      "edit advances its timestamp": "tests/test_store.py::test_update"
    }

Pin each test to the producer file in test_mapping. Consumer checks must
remain separate. The validator checks names, independent families and
ownership. It cannot infer a missing requirement or prove an assertion is
strong enough. Use critical mutations for the actual failure modes.
The D-255 review advisory counts distinct changed test families, independent
of parameter combinations, and never rejects a file on size alone.

## Milestone speed trial (D-296, D-297)

Five Everything features, at least one large. Report only: nothing here can
accept or stop a milestone. Run from the builder on the host.

1. When the CEO asks for the feature:
   `python3 scripts/feature_time.py start --app <app> --name "<feature>" --at <time of the request>`.
   Add `--large` for the large one. The current Claude session is noted; name
   others with `--session`.
2. Build as usual. A planned second part is frozen with
   `SWBP_REFREEZE_KIND=planned_progression`; any other later freeze counts as corrective.
3. When the CEO accepts the feature, not at `[success]`:
   `python3 scripts/feature_time.py accept --app <app> --name "<feature>"`.
   Use `--spec` when other work was built on the same branch meanwhile.
4. `python3 scripts/feature_time.py report --app <app>` shows all features:
   supervisor time, corrective work, pipeline time, and model usage per role.

The records are in the app's git folder (`swbp-speed/`), shared by its
worktrees and never committed.
