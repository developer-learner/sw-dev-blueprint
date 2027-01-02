# ESCALATION.md — The TPM Round-Trip

> The TPM seat (CEO-assigned per session, D-139) may run in a **web chat
> operated by a human** — it is not necessarily a callable service. The
> filesystem is the only integration between the web chat and this repo.
> Every escalation is therefore a manual browser
> round-trip, and minimizing round-trips is an explicit design goal (D-29):
> the orchestrator **batches** escalations and halts once, at a stopping
> point, after every runnable subtree has been driven as far as it can go.

For a repair freeze, the shell first tries the existing no-work and single-file
constructors. Before requesting an EM plan it also tries the frozen TPM briefs,
dependencies and test pins. A mechanical repair must preserve carried task
entries, task IDs and required tests. Incomplete or incompatible inputs fall
back to the bounded EM planning path. Every candidate goes through the plan
validator before it can run.

## Cross-spec repair limits (D-259 and D-260)

These limits apply before dispatch, including when an EM revision or
progress rule would otherwise permit another attempt. Count failed coder
attempts by output path across the active milestone. Passing checks, blocked
calls, acceptance-only rechecks and machine faults (D-299) do not consume the budget. Preserve
`.pipeline-state/repair-budget.json` on resume. It stores hashes and spec
numbers. As with D-254, a fresh clone lacks this runtime history.

* A single retry within the same spec may use new failure feedback. After
  two failures, revise the actual brief or the owner-specific strategy.
  Rewording the spec title or changing the task ID does not help.
* After four failures, trace the whole lifecycle. Refreeze a new strategy
  and a diagnosis with three fields separated by ` | `. For example, put
  both lines in the active ERD-DELTA.md outside the task briefs. A bullet,
  bold or a wrapped line is fine (D-272).

      Repair diagnosis for `src/session.js`: Approval fails after reveal | The requester clears session state too early | Exercise reveal, approval and restore
      Repair strategy for `src/session.js`: Retain the pending session through reveal and clear it only on a terminal result.

* After six failed coder attempts, the TPM receives a hard stop for that
  file. Arrange an independent correction or address the upstream dependency.
  On a subsequent repair freeze, an existing clean committed output with
  mapped tests can be rechecked without calling the coder. A failed recheck
  returns to the TPM. Never discard state to bypass the ceiling.

The guard compares normalized text. The TPM still assesses whether the
diagnosis is sound and the proposed approach is materially different.
Only the active file's directions go into its prompt. Conflicting duplicate
directions, unreadable history or a mismatched prompt stop dispatch.

## The ladder (all counters shell-owned, in `.pipeline-state/`)

| Rung | Trigger | Actor | Bounded by |
|------|---------|-------|-----------|
| retry | task fails once, with evidence the coder can act on (D-232: a gate's quoted problem, an error message, a source frame or a browser page error) | coder (same brief + the failure + the previous attempt's diff; a failure recorded before an upstream task passed again, or before a reset, is dropped as stale) | `MAX_TASK_STRIKES` (2) |
| machine fault (D-299) | the model server gave no reply, or the test container never ran | the build stops and names the fault; no strike, no attempt, no EM consult | fix it, then run the build again |
| no new evidence (D-232) | the failure is only timeouts, bare outcomes, no verdict, or an empty model reply (a mapped test that cannot load is evidence, not "no verdict": its ImportError or SyntaxError and its test file reach the retry, D-344) | skips the retry: straight to the EM consult | — |
| repair progress (D-210, D-302) | a retry fails on a strict subset of the previous attempt's failing tests, or every test that failed before now passes | one more attempt even at the strike cap — progress is new evidence | once per file and milestone: its third attempt. After that the EM is asked |
| fast fail (D-229) | a task's mapped tests reach `SWBP_ACCEPTANCE_MAXFAIL` failures | pytest stops; the verdict is red, its failing set ends in `MAXFAIL:<n>`, and repair progress needs a drop below the cap or a pass of every earlier failure (D-302) | `SWBP_ACCEPTANCE_MAXFAIL` (default 3; 0 runs every mapped test) |
| hung test (D-278) | one test runs longer than `SWBP_TEST_TIMEOUT` | the run stops and names it; a task's own run counts it as a failed test, a milestone verdict halts with `HUNG_TEST` | `SWBP_TEST_TIMEOUT` (default 300 seconds; 0 turns it off) |
| no progress (D-210) | the same failure again with the file unchanged | skips the remaining retries: straight to the EM consult (matters when `MAX_TASK_STRIKES` > 2) | — |
| spec report (D-207) | coder replies `=== SPEC PROBLEM: <reason> ===` — the brief cannot be done as written | skips the retry: straight to the EM consult with the coder's reason as evidence (the EM judges brief vs frozen spec) | the consult's own caps |
| consult | task fails twice | EM writes schema-bound diagnosis (verdict+reason only — the shell stamps `task_id`); an invalid reply earns one retry carrying the validator's errors (D-71) | 1 retry, then halt |
| `brief_wrong` | EM verdict | revised brief, strikes reset; with `brief_task` (D-234) the revised brief is an EARLIER task's (or any task's, after a drift consult) and that task is reopened, no refreeze | `MAX_BRIEF_REVISIONS` (default 1) per task |
| `coder_error` (D-332) | EM verdict that quotes the faulty line of the coder's file | the coder tries again with the same brief, the failure and the fault the EM found | spends the task's one consult; then the TPM |
| `insufficient_evidence` (D-332) | EM verdict: what it was given does not show the cause | **batched TPM bundle**; the brief stays as it is and nobody is blamed | human round-trip |
| blame without proof (D-332) | `brief_wrong` or `coder_error` without a line that is really in the code that failed | the reply is refused with that reason | 1 retry, then the TPM |
| `decomposition_wrong` | EM verdict | EM re-emits plan, re-validated | `MAX_PLAN_REVISIONS` (2) |
| Repeated deterministic failure | Same failure signature and identical lint, mypy or assertion evidence twice, with a transient EM verdict | Package both the failure and EM diagnosis for TPM review (D-249) | No blind retry |
| `transient_or_environmental` | Other EM verdicts backed by positive external/resource/non-reproduction evidence | **operator-review halt**; evidence preserved; no automatic retry, re-probe, plan change, or TPM escalation (D-169). In a hierarchical milestone a second such verdict for the same task and spec is packaged for the TPM as `repeated-failure` instead (D2) | explicit operator re-run after inspection/repair; hierarchical: one halt per task and spec |
| spec defect (D-79) | plan budget exhausted AND the D-78 satisfiability audit of the frozen spec fails | **batched TPM bundle** — no further EM strikes, no model swaps | human round-trip |
| `contract_or_test_wrong` / caps exhausted / spec drift | EM verdict or shell signal | **batched TPM bundle** | human round-trip |
| hierarchical EM escalation | hierarchical task exhausts `MAX_TASK_STRIKES` before `SWBP_HIERARCHY_MAX_RETRIES` | LLM EM (`--stage em_diagnosis`) diagnoses incomplete obligations and issues mechanically validated behavioural `corrective_briefs` (no supplied code); coder executes sequentially (`--stage coder_corrective`), then normal whole-file acceptance runs | `SWBP_HIERARCHY_MAX_EM_INTERVENTIONS` (default `1`), `SWBP_HIERARCHY_CORRECTIVE_MAX_STRIKES` (default `2`), and D-260 `repair-budget.json` (`6` failed attempts) |
| PRD ambiguous | TPM (in chat) | CEO decides | human |

"Spec drift" is the mechanically detected case: every task passed its mapped
tests but the final verdict run is red (in mapped scope the failures are, by
definition, delta-dependent nodes — an inter-task coupling break). It routes
EM→TPM and never to coder retries (D-28/D-112).

"Transient/environmental" is not a fourth blame bucket for unexplained
failures. It requires affirmative evidence of a named condition outside the
brief, decomposition, contract, and test. The orchestrator writes
`.pipeline-state/operator-review/<task-id>.md` and exits 1. It does not create
a TPM batch. A later run occurs only because the operator inspected or repaired
the condition and explicitly launched it; the task then receives the preserved
failure context and a fresh bounded strike allowance.

"Spec defect" (D-79) is the other mechanically detected case, one phase
earlier: when the plan gate has rejected `MAX_PLAN_REVISIONS` consecutive
plans, the orchestrator audits the puzzle before the ladder blames the
solver — it re-runs the D-78 satisfiability check on the frozen spec against
the current tree. Two identical rejections are as much evidence about the
spec as about the EM (testchat M28: two different EM models failed
identically against v51/v52, which were unimplementable by ANY EM — the
ladder burned ~75 minutes of model swaps against an impossible spec, a
capability-independent failure no better model can fix). If the audit fails,
the halt is a SPEC DEFECT routed straight to the TPM bundle; swapping EM
models or refreshing the plan budget is explicitly the wrong move. If the
audit passes, the normal actor-path halt applies unchanged.

## When a correction did not help (D-321)

The TPM names the cause from the evidence: the specification, a test, missing
context, a milestone too large, the coder model's ability, the way edits are
applied, or Blueprint itself. A task that fails again after that goes to the CEO
with what failed, how often, the cause, the choices and a recommendation. The
choices include a smaller milestone, another coder model, another design and
waiting. Another role writing the code is a choice too, but only with a yes that
is recorded first (`scripts/swbp exception`, D-319). A build that finds such work
without it stops with class `role`.

## Outbound: the escalation bundle

When the DAG can make no further progress, the orchestrator writes one bundle
per escalated item under `.pipeline-state/escalations/<task-id>/bundle.md` and
aggregates them into a single copy-pasteable file:

```
.pipeline-state/escalations/BATCH.md
```

Each bundle contains, self-contained (the TPM has no repo access):

1. **Header** — kind (`spec-wrong` | `caps-exhausted` | `spec-drift` |
   `spec-defect` | `repeated-failure` | `recurring-flake` | `invalid-diagnosis`), task id (`DRIFT` and `SPEC-DEFECT` are run-level, not
   task-level), frozen spec version.
2. **Task entry** — the full `plan.json` entry, verbatim JSON (task-level
   bundles only).
3. **Evidence** — failing test node-ids / smoke command, plus the pytest JSON
   report copied alongside the bundle; for `spec-defect`, the validator's
   rejections and the D-78 audit output naming the unsatisfiable contracts.
4. **EM diagnosis** — the schema-validated verdict and reason, verbatim
   (`spec-defect` bundles carry none: the defect is proved mechanically,
   no EM consult involved).
5. **Frozen artifacts involved** — the referenced `contracts.json` entries and
   the full source of each failing frozen test file (capped at 200 lines).

The operator pastes `BATCH.md` into the TPM chat **in one message**.

## Inbound: the delta

The TPM replies with a **delta**: the complete new content of only the changed
frozen files. The operator saves them under `scripts/.approved/incoming/`,
preserving paths:

```
scripts/.approved/incoming/
├── contracts.json        # only if contracts changed
├── ERD.md                # only if the ERD prose changed
├── ERD-DELTA.md          # required for every behavioral delta (D-107)
├── PRD.md                # only if the PRD changed
├── REMOVED               # optional tests/*.py removals, one path per line
├── captures/             # only captures declared by contracts.externals
│   └── provider.json
└── tests/
    └── test_items.py     # only the changed test files
```

then runs:

```bash
scripts/refreeze.sh scripts/.approved/incoming    # or a folder outside the repository (D-286)
```

`ERD-DELTA.md` uses the four required sections from `docs/TPM-ROLE.md`;
refreeze checks that newly introduced AC ids and `contracts.changed_files`
are represented there. Refreeze then runs every mechanical preflight
(D-56/D-78/D-87/D-88/D-107/INV-4
plus staged-test parse+lint+determinism, and the D-270 to D-272 and D-276
instruction checks), reports every finding before it stops (D-269), prints the diff and DIFF-SHA for
review, and — on preflight-green — applies automatically (D-95/D-121):
`--approve` and `--interactive` no longer exist — there is no human
approval flag on the refreeze lane; `--diff` stays a read-only preview.
Re-freezes as version N+1 and records
`DELTA-vN.json`. On the next
`scripts/orchestrate.sh` run, only the affected subtree (tasks whose mapped
tests, contracts, or file were touched by the delta, plus transitive
dependents) is reset and re-run (D-31).

## Rules

- No agent can write anything under `scripts/.approved/` or `tests/` — frozen
  artifacts change **only** through `refreeze.sh` (hash-pinned by
  `scripts/.approved/frozen-manifest`, verified by every gate run,
  fail-closed).
- The orchestrator exits with code **2** when a batch is waiting — distinct
  from failure (1) and success (0) — so wrappers can detect "awaiting TPM".
- Bundles are runtime diagnostics (`.pipeline-state/` is gitignored); the
  durable record of the round-trip is the freeze commit (`refreeze vN`
  message tag, written by `scripts/refreeze.sh`).


## Corrective freeze after a rejected downstream task

Check whether later failed edits interfere with earlier tests. To restore
a rejected existing file in the run checkout before preparing new anchors,
use `scripts/swbp restore-rejected --app APP -- T7` with its actual task ID.
This requires an escalated task with the exact rejected bytes, a clean
tracked tree, and only commits from that task since the saved baseline.
It refuses to discard intervening work, delete new files or roll back past
a later acceptance. Failed attempts remain in Git. Reuse unchanged task
entries for finished work so the new freeze reruns their checks without a
model call. A changed task fingerprint requires fresh processing.

## Progressive intervention (`L0`–`L5`) and closed-loop TPM handoff

Each tier must attempt its own assigned work before a higher tier intervenes:

| Level | Actor | Meaning | Gate / Record |
|------|-------|---------|---------------|
| `L0` | Coder | Routine independent execution (zero extra calls) | Default path |
| `L1` | Coder | Self-repair from validation/test failure evidence | `MAX_TASK_STRIKES` |
| `L2` | EM | Bounded diagnosis + behavioural corrective briefs (no code) | `SWBP_HIERARCHY_MAX_EM_INTERVENTIONS`, `finished_code.py` |
| `L3` | TPM | Specification, contract, test, or decomposition correction | `escalation.json` + `scripts/swbp tpm-response` + `refreeze.sh` |
| `L4` | TPM | Enhanced engineering guidance after demonstrated downstream failure | Requires failure evidence, prior EM recovery (or explicit bypass reason), and no implementation code (`finished_code.py`) |
| `L5` | TPM | Supplied implementation code | Strictly requires prior CEO D-319 `supplied-code` approval in `.pipeline-exceptions.jsonl`; never self-approved |

### Structured escalation metadata and response validation

Alongside `.pipeline-state/escalations/<task-id>/bundle.md`, the orchestrator
writes a machine-readable `escalation.json` containing the exact
`escalation_id`, `spec_version`, `task_id`, `file`, `assignment_fingerprint`,
`evidence_ref`, EM recovery state, and current D-319 approval status.

Before resuming work after a TPM escalation, validate and record the TPM's
structured response (matching `scripts/schemas/tpm-escalation-response.schema.json`):

```bash
scripts/swbp tpm-response --app APP -- validate path/to/response.json .pipeline-state/escalations/<task-id>/escalation.json
scripts/swbp tpm-response --app APP -- apply path/to/response.json .pipeline-state/escalations/<task-id>/escalation.json
```

Mechanical validation enforces one consolidated authorship and binding
boundary at both submission (`validate` / `apply`) and independently at
delivery (`render-active` immediately before any downstream model prompt):

- Rejects duplicate or stale responses (including escalations superseded by a
  newer spec, missing/reassigned tasks, or already completed tasks) and
  verifies that `evidence_ref` points to an existing non-empty file on disk.
- Requires a valid `failure_origin` (`TPM_DEFECT`, `EM_LIMITATION`,
  `CODER_LIMITATION`, `BP_LIMITATION`, `ENVIRONMENT_FAILURE`, or `UNRESOLVED`).
- Evaluates the complete rendered TPM assistance block (and all TPM-authored
  fields in aggregate) with the shared `finished_code.py` evaluator while
  preserving legitimate architecture, interface contracts, behavioural
  requirements, and existing source anchors: `L3` and `L4` must never deliver
  supplied implementation code through any field or cross-field combination.
- Strictly requires a valid, matching, existing CEO D-319 `supplied-code`
  approval in `.pipeline-exceptions.jsonl` for `L5` (never self-approved),
  revalidated live at delivery time.
- At delivery time, independently verifies exact active `spec_version`,
  `task_id`, `file`, originating `escalation_id`, and `assignment_fingerprint`,
  failing closed with actionable evidence on any mismatch or invalidated
  approval rather than silently omitting or carrying stale assistance forward.
- Legitimate TPM specification corrections continue through `refreeze.sh`;
  advancing the frozen spec retires prior-spec runtime handoffs so any
  assistance needed after refreeze must be explicitly rebound and revalidated.

Applying a TPM response persists a bounded active handoff under
`.pipeline-state/tpm-responses/<task-id>.json` so downstream corrective
execution automatically receives the TPM response, and links subsequent
acceptance verification (`verified_pass` / `verified_fail`) back to the
originating `escalation_id` and `tpm_response_event_id` in
`.measurement/role-failures.jsonl`.

All intervention and failure-origin events are appended to durable
`.measurement/role-failures.jsonl` (which survives success teardown). Earlier
classifications may be updated only by appending an evidence-backed
reclassification (`scripts/swbp role-failures --app APP -- reclassify ...`),
preserving history. Inspect milestone summaries with
`scripts/swbp role-failures --app APP -- summary`.

### Minimal Night Manager follow-up (deferred to H-NM)

Night Manager is not modified by this Blueprint change. When Night Manager
later integrates closed-loop TPM escalation, only minimal orchestration wiring
is needed: surface `.pipeline-state/escalations/<task-id>/escalation.json`
alongside `bundle.md` on exit code 2, accept an external TPM response artifact
for that escalation, run `scripts/swbp tpm-response ... apply` before
refreeze/resume, and display the `role_failures` block from
`assessment-v<N>.json` in job summaries. Blueprint remains the sole
validation and enforcement authority.
