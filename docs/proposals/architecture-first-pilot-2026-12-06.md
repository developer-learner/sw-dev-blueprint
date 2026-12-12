# Pilot plan: architecture-first on a small UI app

Status: PLAN for the CEO (2026-12-06). Option A is drafted as D-238
(2026-12-09, proposed). Nothing runs until the CEO names the
app and the TPM seat (D-139: TPM and milestone runs are inform-first).
Builds on `ui-app-blueprint-2026-12-06.md`,
`architecture-first-2026-12-06.md` and
`capable-local-models-2026-12-06.md`.

## What the pilot tests

Is a milestone faster and closer to the CEO's intent when:
- the CEO approves a prototype first, and the prototype is frozen with the
  spec;
- the architecture is designed from the product, not cut to fit the coder;
- the EM fixes a brief fault in-run instead of a TPM refreeze?

## What is ready in the blueprint now

| Piece | Status |
|---|---|
| Prototype as a frozen artifact the coder sees | Ready: D-235 (`prototype/`, `contracts.prototype_refs`) |
| EM fixes an earlier task's brief, no refreeze | Ready: D-234 (`brief_task`) |
| Retries only on new evidence; browser errors reach the coder | Ready: D-232 |
| Fast fail on a crashing page | Ready: D-229 |
| Frontend files pull browser tests into the verdict | Ready: D-191 amendment |
| CEO dashboard | Ready: D-237 (`swbp dashboard --app <app>`) |
| Coder limits measured per seat (benchmark) | Not built. The pilot runs on today's limits (2,500-character briefs, two edits per task). |
| Several tasks on one file ("cut tasks, not modules") | **Blocked by a gate.** `validate-plan.py` requires one task per file and one file per task. |

## The one real blocker

Architecture-first means files follow the design. Some of them will be bigger
than one coder task. The architecture-first proposal's answer is several
tasks that edit parts of the same file in sequence. The plan gate forbids
that today, and the one-file-per-task rule is part of the lane gate
(`phase-gate.sh task`), the DAG and the completion ledger.

Two ways to run the pilot:

- **A. Within today's gate.** Design the architecture (about 6 modules for an
  app like Everything), one task per file. If a module is too big for one
  coder task, that is a measured finding for the benchmark, not a reason to
  split the module. This is cheapest and tests items 1 and 3 of the
  direction.
- **B. Change the gate first.** Allow ordered tasks on one file (T5a, T5b),
  each with its own brief and tests. This is a significant change to the
  plan gate, the lane gate, fingerprints and the ledger. Do it only if A
  shows modules too big for one task.

Recommendation: A first.

## Steps

1. **Pick the app.** A small UI app, new, not mid-milestone: about 3
   screens and a data store. A fresh app keeps the comparison clean.
2. **Name the TPM seat** (D-139).
3. **Stage 2, the prototype.** The TPM builds a clickable prototype with
   the CEO. **CEO checkpoint: approve the look and feel.**
4. **Stage 3, the architecture.** The TPM writes the standing ERD with modules
   by real concern, data ownership and interfaces, plus a one-page summary
   in plain language. **CEO checkpoint: approve the shape.**
5. **Stage 4, the spec.** Frozen tests, contracts with `prototype_refs`,
   TPM briefs, pins and the DAG, first freeze.
6. **Stage 5, the build.** Run the pipeline.
7. **Stage 6, acceptance.** **CEO checkpoint:** compare the app against the
   prototype.

## How to judge it

Compare with Everything M2 (about 40 freezes, 68 task commits, T11 at 7
attempts):

| Measure | Source |
|---|---|
| Freezes to `[success]` | `[refreeze]` commits |
| Coder attempts per task | `[task] attempt` commits |
| TPM round-trips (escalations) | `.pipeline-state/escalations/` |
| In-run brief fixes (D-234) | run log: "reopened (D-234)" |
| Wall clock from first freeze to success | commit times |
| Post-success fixes | `.measurement/metrics.tsv` |
| CEO verdict at acceptance: matches the prototype? | stage 6 |

## Decisions needed from the CEO

1. Which app?
2. Who holds the TPM seat?
3. Option A (today's gate) as recommended, or B?
4. Build the dashboard before the pilot, or run the pilot without it?
