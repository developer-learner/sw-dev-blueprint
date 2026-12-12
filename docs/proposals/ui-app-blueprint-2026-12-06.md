# Direction: how the blueprint builds a UI app

**Record updated 2026-12-10.** D-235 added the frozen prototype and D-237 shipped the dashboard. D-238 is implemented on the architecture-first branch. The live pilot remains unscheduled.

Status: CEO direction captured 2026-12-06, written up for review. Not a
decision yet. It ties together `architecture-first-2026-12-06.md` and
`capable-local-models-2026-12-06.md`.

## The CEO's three points

1. **A UI app starts with a design prototype.** We did this for Everything:
   the CEO approved a prototype before any spec existed.
2. **Then an architecture that is designed, not derived from the process.**
   It is thought out from the product, not cut to fit the coder or the EM.
   Everything was split into 15 files to suit the coder; its natural shape
   is about 6.
3. **A live dashboard for the CEO.** It shows the stage and the status as
   work goes on, so nobody has to ask "what's the status, why is it delayed,
   why is it taking so long?" It is a CEO brief, not a technical log.

## The stages of a UI app

| Stage | What happens | Who | What comes out | CEO checkpoint |
|---|---|---|---|---|
| 1. Intent | The CEO says what the app is for and who uses it | CEO, TPM | A short product brief | — |
| 2. Design prototype | A clickable prototype of the screens and key flows, iterated with the CEO | TPM (frontier), CEO | The approved prototype, frozen as a reference | **Approve the look and feel** |
| 3. Architecture | Modules by real concern, where data lives, how modules talk, the interfaces between them | TPM | Standing ERD plus a one-page CEO summary of the shape | **Approve the shape** (plain language) |
| 4. Spec and tests | Milestones, acceptance criteria, contracts, frozen tests, briefs | TPM | The frozen spec (today's refreeze) | — |
| 5. Build | Plan, coder tasks, tests per task, verdict | Pipeline (EM, coder, shell) | Working code, `[success]` | — |
| 6. Acceptance | The CEO checks the app against the prototype | CEO | Accepted, or a list of differences | **Accept the milestone** |

What changes from today:
- **Stage 2 becomes a real stage.** The prototype is frozen with the spec.
  Coder tasks for screens get the matching prototype excerpt, so the
  result looks like what the CEO approved. Today the coder never sees it.
- **Stage 3 is designed first.** The file list follows the architecture.
  When a module is too big for one coder job, the work is cut into several
  tasks on the same file, not into more files (architecture-first, items
  1–2).
- **Stage 6 compares against the prototype.** Everything passed 141 tests
  and still differed visibly from the prototype.

## The CEO dashboard

### What it answers, in this order

1. **Where are we?** The stage (from the table above) and the milestone,
   for example "Building milestone 2: the Day screen, step 4 of 12."
2. **Is it on track?** Elapsed time against the typical time for a step
   like this, shown as one word: *on track*, *slower than usual*, or
   *stuck*.
3. **What is happening now?** One sentence, for example "Wiring the main
   screen to the frog feature (3rd try)."
4. **Why is it slow?** Only when it is: the cause in plain words, for
   example "The page crashed on load; the coder is fixing a missing
   import" or "The spec had a contradiction; it went back to the TPM."
5. **Do you need to do anything?** A clear yes or no. When yes: what, and
   why, for example "The TPM needs to answer one question: go to the
   escalation batch."
6. **What has happened?** A short timeline in plain words: freezes, plan,
   steps done, retries, halts, success.

It never shows node-ids, D-numbers, file hashes or log lines on the
front page. A "details" link per item leads to the technical evidence.

### Where its data comes from (all already written today)

| Dashboard item | Source |
|---|---|
| Stage and milestone | `scripts/.approved/VERSION`, `tasks/CURRENT.md`, the `[refreeze]` / `[plan]` / `[success]` commits |
| Step progress | `.pipeline-state/tasks/*.status`, the plan's task list |
| What is happening now | the last line of `.pipeline-state/logs/timings.tsv` (`mark`) |
| Retries and why | `[task Tn] attempt k` commits, `.lastfail`, the catch ledger |
| On track or slow | elapsed per phase from `timings.tsv`, against the app's earlier runs (`.measurement/metrics.tsv`) |
| Needs the CEO | a halt (`tasks/CURRENT.md`), an escalation batch (`.pipeline-state/escalations/BATCH.md`), an inform-first stop (D-139) |

The missing piece is translation. A small table maps each pipeline event
to a plain sentence. For example, `[task T11] attempt 7` plus its failure
becomes "Wiring the main screen, 7th try: the page crashed on load." The
task's file maps to a plain name ("main screen", "data store") taken
from the architecture summary from stage 3.

### How it stays live

- **The builder writes it.** A new `scripts/swbp dashboard --app <app>`
  builds a single HTML page. `orchestrate.sh` and `refreeze.sh` rebuild it
  at every `mark`, freeze, halt and success. It costs nothing when no
  run is active.
- **The page refreshes itself.** It lives at a fixed path in the app's
  git-ignored state, so one bookmark always shows the current state.
- **It can be shared.** The same page can be published as a private
  Claude artifact for viewing away from the machine.
- **It reads, never writes.** It is a view over the state the pipeline
  already keeps and never becomes a gate.

## Suggested order

1. **Dashboard first.** It needs no rule change and helps with every run
   from now on, including the next Everything milestone. Build it, show
   it on Everything's history (v1–v29), adjust the wording with the CEO.
2. **Prototype as a frozen artifact** (stage 2) and **prototype excerpts
   in coder tasks**. This is a spec-format change (TPM-ROLE, refreeze
   allowlist) and a coder-context change (capable-local-models A1).
3. **Architecture-first** (stage 3), piloted on the next small UI app, with
   the measured coder limits from capable-local-models B.

## Decisions needed from the CEO

- The six dashboard questions: right questions, right order?
- A local page that refreshes itself, or a shared artifact, or both?
- Should the prototype become a frozen spec artifact the coder can read?
