# ARCHITECTURE.md — System Design

> Living document. Update when structure changes.
> LLMs read this to understand how the system fits together.

---

## System Overview

[One paragraph describing the overall system — what it does, how it's structured at a high level.]

---

## Data Models

> Define every entity, its fields, and relationships.
> Keep this updated — the LLM uses this to avoid inventing schema.

### [ModelName]

| Field | Type | Notes |
|-------|------|-------|
| id | int | primary key, auto-increment |
| created_at | datetime | set on insert |
| updated_at | datetime | set on update |

**Relationships:**
- has many [OtherModel]
- belongs to [AnotherModel]

---

## API Structure

```
GET    /api/v1/[resource]           list
POST   /api/v1/[resource]           create
GET    /api/v1/[resource]/:id       get one
PUT    /api/v1/[resource]/:id       update
DELETE /api/v1/[resource]/:id       delete
```

---

## Key Flows

> Describe the important user journeys as numbered steps.
> These prevent the LLM from misunderstanding how pieces connect.

### [Flow Name]

1. User does X
2. System checks Y
3. If Y passes → Z happens
4. Response returned

---

## External Services

| Service | Purpose | Notes |
|---------|---------|-------|
| [Service] | [What it does] | [Auth method, rate limits, etc.] |

---

## Infrastructure

```
[Environment]
├── App server:    [e.g. Railway, single instance]
├── Database:      [e.g. Postgres 15, managed]
├── Cache:         [e.g. Redis, optional]
├── File storage:  [e.g. S3 / Cloudflare R2]
└── CDN:           [e.g. Cloudflare]
```

---

## Known Constraints

> Things the LLM should know to avoid bad suggestions.

- [e.g. "Database is read-heavy — optimize for reads over writes"]
- [e.g. "No background job queue yet — everything is synchronous"]
- [e.g. "Single-tenant for now — no multi-tenancy logic needed"]

---

## Pipeline Decisions Index (template)

> **Not for child projects to edit.** This is a *curated* map of the
> architecturally load-bearing pipeline decisions, grouped by concern — a
> reading aid, deliberately NOT an exhaustive mirror of the ledger.
> `docs/DECISIONS.md` is the complete, authoritative record (D-001 → the
> latest, with reasons, alternatives, and "do not suggest"); when this map and
> the ledger disagree, the ledger wins. INV-3 used to require every
> non-documentation-only D-entry here and enforce it via the `architect`-phase
> gate in `scripts/phase-gate.sh`; that phase was retired 2026-07-22 (see D-25
> amendment) because post-D-53 nothing invokes it. Since then this has been a
> selective index, not a maintained-complete one — consult the ledger for any
> decision not listed here.
>
> If your child project has never touched the pipeline, you can leave this
> section alone. The sections *above* this line are the template skeleton
> for describing YOUR project's architecture.

### Capability ladder & tiering

- **D-05**: Code-driven orchestration loop (the shell owns procedure)
- **D-07**: Four-role PRD→Plan→Build→Test pipeline
- **D-11**: Agent permission model, no catch-all deny
- **D-12**: Local model tier chosen for coder/test at that time
- **D-14**: Context-window ceiling measurement and fix
- **D-16**: Local coder model pinned as the default
- **D-18**: 32K context as pinned default for the local model
- **D-27**: Capability ladder — TPM (frontier chat) / EM (mid-tier) / coder (local); test-runner agent deleted
- **D-40**: OpenCode Build agent as conductor; em/coder become subagents
- **D-41**: Model identity leaves the repo — the blueprint is model-agnostic
- **D-43**: Flat hierarchy under the shell; `em`/`coder` denied the task tool
- **D-46**: Milestone sizing is TPM judgment against a fixed balance; no formula
- **D-48**: Conductor denied the task tool — no agent in this repo can spawn another
- **D-52**: em/coder back to primary mode; no silent agent/model substitution
- **D-53**: Retire the agent harness — EM/coder called over bare HTTP, shell writes every artifact
- **D-55**: Linux dev VM boundary; D-53 partial reversal for cross-boundary model access
- **D-60**: Task sizing governed by the coder's measured bare-completion capability
- **D-66**: The EM seat is precision-transcription work; dense models preferred
- **D-105**: Onboarding uses the exact `SWBP_<ROLE>_MODEL` runtime contract
- **D-180**: Preflight resolves and exports the configured seat endpoint before probing

### Sandbox & untrusted-code execution

- **D-08**: AC9 compliance — mandatory sandbox + freeze-trap closure
- **D-09**: Sandbox wiring in the orchestrator
- **D-10**: macOS compatibility fixes for sandbox scripts
- **D-13**: Pipeline robustness — container deps, PYTHONPATH, gate recovery
- **D-17**: Template deps baked into `Containerfile`
- **D-30**: Sandbox flip — read-only repo + per-lane rw mounts; pre-commit hook for the human path
- **D-50**: Stack drift killed mechanically — content-hashed sandbox image, podman preflight
- **D-62**: LM Studio drift probe in orchestrate.sh pre-flight
- **D-102**: Sandbox image copies only dependency manifests; project state and secrets never enter image layers
- **D-123**: Clean image builds run on packaging changes and weekly, then verify no project tree is present *(superseded by D-222: no CI build, no schedule — built at first pipeline use)*

### Frozen spec & TPM shuttle

- **D-06**: EARS format for acceptance criteria
- **D-26**: Schema-validated artifact handoffs; plan.json validation gate
- **D-31**: Versioned re-freeze — frozen spec changes only via delta (human approval removed by D-121)
- **D-32**: INV-4 — test-visible surface ⊆ ERD-locked surface
- **D-38**: TPM shuttle scripts (`tpm-pack.sh`/`tpm-unpack.sh`)
- **D-39**: Agent-mode TPM — scoped repo access via `tpm-agent.sh`
- **D-42**: Refreeze approval without a terminal — `--diff`/`--approve <hash>` (both superseded by D-121: no approval flag exists, `--diff` remains)
- **D-49**: `tpm-pack.sh` defaults to stdout; conductor relays the bundle verbatim
- **D-51**: Initial freeze collects node-ids statically
- **D-54**: Spec-drift policy — test surface is binding; ERD prose is advisory
- **D-56**: External interfaces enter the spec only as captured reality
- **D-58**: Browser oracle — locked surface extends to the DOM (`contracts.ui`)
- **D-61**: Template updates gain hash-bound approval
- **D-63**: Ratify milestones — catching up the spec after outside-band work
- **D-64**: Browser-test mapping enforced mechanically in `validate-plan.py`
- **D-67**: `refreeze` lints staged tests
- **D-75**: Red-before-green — a refreeze runs the delta's tests pre-implementation, warns on early passes
- **D-104**: One executable artifact-path policy governs TPM pack, unpack, agent mode, and refreeze
- **D-107**: Behavioral freezes require a fresh, coverage-checked `ERD-DELTA.md`
- **D-109**: Refreeze approval hashes use timestamp-free deletion labels
- **D-179**: Freeze preflight rejects carried smoke/no-edit metadata outside the new inventory

### Escalation ladder & failure paths

- **D-15**: INV-2 gate — halt, not cleanup
- **D-22**: INV-2 gate — halt, not auto-clean (reaffirmed)
- **D-24**: File-based pipeline state persistence
- **D-28**: Oracle projection — EM schedules frozen TPM tests, authors nothing
- **D-29**: Escalation ladder with batched, filesystem-only TPM round-trips
- **D-44**: The CEO gate is outcome acceptance, not diff review
- **D-57**: Carried-forward regression bucket computed by the shell
- **D-65**: `no_edit_files` — spec-declared no-op tasks never reach the coder
- **D-68**: Silent error swallows are a task failure; failure paths are spec surface
- **D-69**: Run wall-clock budget + phase-timing log
- **D-70**: The escalation ladder is armed — `MAX_TASK_STRIKES` defaults to 2
- **D-71**: EM diagnosis hardened — shrunken reply surface + one validator-fed retry
- **D-73**: Failure detail from the test report reaches retry briefs and consults
- **D-74**: Coder output linted per task, fail-closed, before acceptance
- **D-98**: Test verdicts require a freshly generated JSON report; stale reports are invalidated before every run
- **D-99**: Empty task state is allowed only after a covering success commit; mid-milestone loss still halts
- **D-100**: D-77 flake-green requires at least one isolated pass per failing carried node
- **D-219**: ...and a green re-run of the verdict scope in the same order (evidence, not proof; red stays red); a legacy run with no result reports blank, not 0 regressions
- **D-222**: The builder owns the sandbox recipe; apps carry no sandbox files; the image is built at first pipeline use; nothing in the blueprint or its apps runs on a schedule
- **D-221**: Failure detail keeps the failed assertion (start + end, middle elided); TPM tallies tests against the ERD before freezing
- **D-220**: A run that passed by accepting a flake lands as `[success] spec vN — WITH ACCEPTED FLAKE`, never a plain success
- **D-318**: Every test is independent by rule; the parallel-worker comparison is removed
- **D-317**: (removed by D-318) The comparison's one-worker run had a clone of its own
- **D-316**: An app's GitHub check is one small fixed core for every commit; the frozen suite is proved before the pull request
- **D-315**: A new web app is not frozen without a browser test of its tab: a title starting with its name, and an icon that loads
- **D-300**: A freeze may not leave a UI control without a browser test; `swbp iphone-check` runs the browser tests as an iPhone; the CEO is asked about look, feel and speed only
- **D-299**: A model server or container fault stops the build and names itself; it spends no strike or repair attempt, and a file already written is tested by the next build
- **D-297**: The trial reports tokens per role and model; `vm-sync` brings the pipeline's model call record home
- **D-296**: A feature is timed from the business request to the CEO's acceptance, later corrections included; unrecorded time is unknown, not zero
- **D-295**: (removed by D-318) Nine parallel test workers beside finished milestones, for comparison only
- **D-294**: A `ready` full run is reused instead of repeated; landing prints whether it still counts
- **D-293**: The freeze names files no test was ever pinned to, and tests crowded on one file; advisory
- **D-287**: The dashboard reads the newest milestone event; an old failure or escalation is history, and the TPM is not "a person"
- **D-286**: Recovery of a VM copy that `vm-sync` did not create; spec staging from outside the repository
- **D-285**: A minimal contracts delta example, named in the merge errors
- **D-284**: An oversized EM context warns; stopping there is opt-in
- **D-283**: Refreezes are classified, so planned ones do not count as corrections
- **D-282**: Token counts and latency of each model call, without its contents
- **D-281**: One set of failure classes for escalations and exit rows
- **D-280**: Rechecks of accepted files share one test run, or the milestone verdict; red means each is rechecked alone
- **D-279**: A verdict that ran every frozen test counts as a full run; a commit that changes only Markdown no code can reach keeps readiness
- **D-278**: One test may take 300 s; a hung test ends the run and is named
- **D-277**: A locked file reached only through a dependency is rechecked, not re-planned
- **D-276**: Refreeze names stacked briefs and rejects a stack too long to build; the one-file path delivers all of them
- **D-275**: Repair planning and EM plans keep the frozen brief word for word
- **D-274**: Closure repair makes the last task wait for other loose ends, so it never reverses the plan's order
- **D-273**: The plan gate honors owners stated in the ERD-DELTA; `--test-owners` lists every past owner
- **D-272**: Repair notes are read in every reasonable spelling; one that cannot arrive is rejected at refreeze
- **D-271**: Refreeze compares test ids and table columns in briefs with what contracts and code declare
- **D-270**: Refreeze rejects any brief, dependency or Task-order step the planner would drop, using the planner's own parsers
- **D-269**: Every refreeze preflight reports before one final stop; nothing is applied before it
- **D-268**: A mapped verdict failure that only occurs under full-run load halts red as load-only, not drift; it is never accepted on re-runs
- **D-267**: A rebuild after a cancel rechecks previously accepted files and recodes only those that fail or that a later freeze touches
- **D-266**: Changed briefs and repair notes reach the coder even when the file already passes; undeliverable ones are named
- **D-265**: Milestone boundaries are read across merged history; a finished milestone's leftover checkpoint is archived, not obeyed
- **D-103**: Frozen acceptance requires ordinary passed outcomes; skip/xfail/xpass remain red
- **D-110**: Report-parser compatibility is exercised against the real pytest-json-report producer
- **D-189**: Host verdict cross-checks runner status, report consistency, and frozen test coverage; cache access refuses links. In-process pytest remains untrusted (TESTING.md).
- **D-111**: Accepted flakes persist by spec; the recurring threshold routes directly to a TPM bundle
- **D-108**: Successful exact task/output matches persist in a bounded completion ledger
- **D-113**: Post-success spec continuity comes from the validated completion ledger, preserving delta invalidation

### Gates, lanes & governance

- **D-19**: `docs/.pm-last-review` — PM-owned ref marker (historical; reports are scoped by an explicit full range since D-340)
- **D-85**: A red CI stops the line — pre-flight consumes the external verdict, INCONCLUSIVE when it cannot, `SWBP_SKIP_CI_CHECK=1` to override
- **D-298**: ...and it is asked on the Mac, by `vm-sync`, before a run starts and before each build; the VM cannot ask
- **D-25**: INV-3 — decision-traceability gate (retired 2026-07-22, see D-25 amendment; keeping this section current is now a PM-review discipline)
- **D-33**: Fleet drift — birth-SHA identity, ownership-split manifests
- **D-34/D-35**: Fleet propagation — copied children used `update-template.sh`; linked children delegated to `link-template.sh` (both retired at stage F, D-218: apps pin `.swbp` and run from the builder)
- **D-101**: Template removals contribute to the approval hash and apply atomically
- **D-36**: Gate-script self-tests (`scripts/selftest/`)
- **D-106**: The unconditional selftest CI job lints all template-owned Python under `scripts/`
- **D-37**: `build_extra`/`test_extra` exact-file lane exceptions in `.gate-paths` (retired 2026-07-22 with the `build`/`test` phase-gate phases that read them)
- **D-45**: Conductor bash allowlist — pipeline scripts + read-only git; everything else asks
- **D-47**: External TPM review of D-40..D-46 adjudicated
- **D-59**: The coder edits existing files through anchored blocks
- **D-190**: Plan and coder paths share canonical lane validation and no-follow filesystem access; atomic replacement prevents writes through hard links.
- **D-191**: Dependent verdict coverage follows the transitive import graph and modified conftest subtrees; an uncertain lookup exits 1 and the verdict falls back to the full frozen suite instead of narrowing to the mapped union (TESTING.md).
- **D-192**: The app guard inspects merge-introduced diffs (first-parent, line-authorized) and ratchets enforcement — a hand downgrade of `guard=enforce` cannot demote the check that catches it; the authenticated-role claim waits on the M2b provenance gate (CEO decision).
- **D-193**: Every `[template-update ...]` commit records the `Template-Diff-SHA:` trailer binding the applied bytes to the reviewed diff. (Its approval-only default was reversed by D-194.)
- **D-194**: Template updates apply automatically again (D-96); `--require-approval` is the opt-in stop, and a supplied `--approve` hash is verified before any mutation in every branch, ref-advance-only included.
- **D-205**: The dev VM mounts no host project writable (only the builder, read-only). Runs work on VM-disk clones made by `scripts/vm-sync start`; their commits return only through `vm-sync land`, which `scripts/vm_land.py` checks (base from the host's own record, linear history, no symlink/submodule/`.git`/ignored paths, host branch unmoved, no dirty touched files) before the host changes. Supersedes D-196's four-project mount.
- **D-218**: Stage F — the copy/link sync layer is retired; every app runs only through `scripts/swbp` from a snapshot of its `.swbp` pin.
- **D-217**: The coder's edit-mode output budget defaults to 20480 tokens (CEO directive).
- **D-216**: The coder's message puts the existing file first and the brief + reply rules last (`coder_prompt`); instructions-first made the coder lose the task behind a large file.
- **D-215**: In the milestone verdict, a dependent (unmapped) test's skip is not a failure; a mapped test's skip still is.
- **D-214**: Pipeline pytest calls pin `--rootdir=.` (repo-relative node-ids under any app config); a failed first freeze rolls back cleanly.
- **D-213**: The type gate and failure pointers follow `.gate-paths` `build=` (an adopted app keeps its own layout, e.g. `rich/`), never a fixed `src/`.
- **D-211**: Metrics count human interventions — hand commits to the build lane during a milestone (`human_edits`) and after the previous one was declared done (`post_success_fixes`), from the D-174 `Swbp-Role` trailers.
- **D-212**: At milestone success an adopted project's pinned pre-existing suite runs once, report-only; new failures are recorded (`legacy_regressions`, the Results entry), never gate (D-165 stands).
- **D-209**: Rule 1 is a seat admission test (`scripts/seat-check.sh`): a seat must return a complete, parseable artifact in `content` within budget; reasoning models are allowed when they do.
- **D-210**: The shell-driven repair loop gives more attempts only on new evidence: a strict reduction in failing tests earns one more attempt (capped per brief); the same failure with no change goes to the EM. Failure details point at the implementation lines (`src/` frames), never the test code. Attempt numbers are per task.
- **D-207**: Run-time gates record catches (plan validator, edit applier, reply format, swallowed-error, lint, mypy, test verdict, smoke, lane, source paths) in `.catch-ledger.json`, which `vm-sync` brings home from VM runs, so gate-tiering can show which gates earn their keep. The coder may reply `=== SPEC PROBLEM: <reason> ===`; that skips the retry and goes straight to the EM consult.
- **D-76/D-84**: `project-trail/` running project record (né `postmortems/`) — unauthoritative, conductor- and human-authored, zero pipeline dependency, narrative never evidence

### Recent pipeline architecture (post-D-108 highlights)

> Selective — the ledger holds the rest. Added here because each changed how
> the pipeline is built, verified, or governed.

- **D-112**: Feature verdict is the delta's dependent set; the full frozen suite is an on-demand regression check, not the completion criterion
- **D-116**: Context minimalism — the EM's standing ERD is a generated summary, the coder's context drops the contracts, task consults are scoped to the task
- **D-121**: The refreeze lane has no human approval step — installs are gate-verdict-only
- **D-126**: The metrics layer — a per-milestone aggregate over data the pipeline already writes (`.measurement/metrics.tsv`), the D-115 admission input
- **D-133**: Mechanical plan synthesis (B3) — a complete ERD-DELTA transcribes into the plan with no EM call
- **D-139**: TPM and milestone runs are CEO-gated at launch — inform first, ask who takes the TPM seat
- **D-140**: Active milestones carry exact work, per-freeze instructions, and runnable test scope
- **D-160**: Placeholder gate mechanized — bootstrap arms `.placeholder-gate`; phase-gate enforces BLUEPRINT Step 7
- **D-166**: Active ERD context deduplicates the execution payload without dropping skipped-freeze instructions
- **D-168**: Runs execute from an immutable snapshot of the child's pinned plane ref, never from moving symlink targets
- **D-172**: Engineering principles delivered as role-shaped guidance per channel — `docs/ENGINEERING-CONSTITUTION.md` is the canonical source
- **D-174**: The trusted commit broker — model-specific Git provenance (author/committer split, `Swbp-*` trailers), unsigned
- **D-184**: T7 M2a — GPG-signed provenance: dedicated sign-only key (pin/rotate/revoke, `~/.swbp/provenance`), signed broker commits, `Swbp-Call-Id`, in-tree evidence (`.swbp-evidence/`), report/gate verifier (`check-provenance.py`), CI advisory job
