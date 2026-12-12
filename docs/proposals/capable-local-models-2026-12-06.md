# Proposal: instructions for capable local models

**Record updated 2026-12-10.** D-232 improved retry evidence, D-234 added in-run brief repair, and D-236 shipped interface context and language-specific instructions. Model trials remain parked. The proposed benchmark, larger coder limits and thinking settings remain open.

Status: PROPOSAL for the CEO (2026-12-06). Not a decision. Nothing in the
blueprint changes because of this document. It complements
`architecture-first-2026-12-06.md`. That proposal says the coder's limits
shape the app's architecture. This one asks whether those limits still fit
the models that now hold the seats.

## The question

The coder and EM instructions were written for Qwen3.6-27B at an 8K
context in July 2026 (D-59, D-60, D-116). The seats are now Qwen4-35B-A3B
(Q8, 131K native context, 32K configured) and Qwen3.8-27B. Both pass the
D-209 admission test easily. D-60 says sizing changes only on the
project's own evidence, never on a bigger context window or external
benchmarks. So the question is not "are the models better?" It is: which
of today's limits produce failures we can see, and what would we measure
to change them?

## What the coder gets today

One HTTP call per attempt with:

- `coder.md`: about 4.7 KB of rules, many of them scars from specific
  incidents.
- the brief: 2,500 characters at most (`MAX_BRIEF_CHARS`), usually
  written verbatim by the TPM (B3).
- the file it edits (edit mode) or nothing (create mode).
- on a retry, the previous failure, cut to 900 characters and at most
  three failing tests.

It does not get the interfaces of the files it calls, the contracts
(dropped in D-116), the prototype, or its own previous attempt. Thinking
is off in every seat profile, and the edit-mode instruction says "Do not
analyze, plan, or explain anything."

## Where this hurts, with evidence from Everything M2

| # | Limit | What it caused |
|---|---|---|
| 1 | **The coder cannot see the interfaces it calls.** It gets only its brief and its own file (D-116). | Most build stops were at seams. `screens.js` exported `goTo` wrongly. `app.js` called `moveDayToPast`, which `store.js` does not export. `rows.js` and `app.js` disagreed on `data-action` values. `frog.js` sent a drop as one object that `app.js` read as two values. Each is a fact the coder could have read from the other file. |
| 2 | **Brief cap, two edits per task, new files under 150 lines, one file per task (D-60).** | Briefs leave out interfaces and behavior to keep, so later steps "rewrite from the brief" and drop earlier work (`app.js` lost step 2b's frog wiring). The app was cut into 15 files instead of about 6. |
| 3 | **Brief fixes go through the TPM.** In the B3 lane the TPM writes every brief, and a wrong brief usually means a refreeze. | v24 to v28 were five freezes, mostly rewriting the `app.js` brief ("Restore…", "Fix…", "Verify…"). The EM's `brief_wrong` verdict exists, but that path went to a TPM refreeze instead. |
| 4 | **Retries are blind.** Every attempt is a fresh call. The failure arrives cut to 900 characters, without the browser's console error or the previous attempt. | T11 (`app.js`) took 7 attempts. A load-time `ReferenceError` showed up as 49 timeouts, not as the one line that names the bug. |
| 5 | **Thinking is off, and "do not plan" is mandatory.** This was set when thinking-mode drift burned thousands of tokens (D-62, D-69). D-209 now allows reasoning models when `content` is complete. | Not measured. Multi-step wiring tasks (`app.js` connects 6 modules) are the kind of task where planning helps most. |
| 6 | **Python rules are applied to JavaScript tasks.** `coder.md` asks for type hints, `pydantic` and `logging`. | Irrelevant or misleading for 10 of the v23 milestone's 12 inventory files (7 `.js`, `index.html`, 2 `.css`). |
| 7 | **Context budgets were sized for 8–16K windows.** em-context is 65 KB (about 16K tokens), and the profiles say 32K. | The EM is starved and the coder is mostly empty. Neither is near what the models hold. |

What still holds, and should not change:
- **Anchored edits (D-59).** They exist because full-file retyping deleted working code, and that risk does not shrink with model size.
- **The coder never sees frozen test code (INV-1, D-210).**
- **The rest:** shell-owned procedure, sandboxed tests, frozen specs, and the admission test.

## Proposed changes

Grouped by what they need: some need only a run to measure them, some
change a rule.

### A. Give the coder what it needs to read (no rule change beyond D-116)

1. **Interface context.** For each task, the shell pastes the exported
   surface of every file the task depends on: export names and call
   shapes, and for small files (under about 300 lines) the whole file.
   This is mechanical: the DAG already names the dependencies. It
   directly addresses row 1.
2. **Preserve-list in edit mode.** The shell lists the functions,
   handlers and exports the current file already has. The instruction
   says "keep every one of these unless the brief says to remove it."
   That targets the "rewrote from the brief and dropped earlier work"
   failure without the brief restating carried behavior (D-133 stays).
3. **Richer retry evidence.** On a retry, give the full failure text up
   to a per-seat budget (not 900 characters), the browser console and
   page errors when there are any, and the diff of the previous attempt.

### B. Make the limits per seat and measured (amends D-60)

4. **A seat capability profile.** `model-profiles.toml` gains
   `max_brief_chars`, `max_edits_per_task`, `new_file_lines`,
   `thinking`, and `retry_evidence_chars`. `validate-plan.py` and the
   prompts read them instead of constants. D-60's rule ("measured, not
   assumed") stays; only where the numbers live changes.
5. **Measure before raising.** Build a coder bench from Everything M2's
   real tasks: brief, file and upstream files, scored by the frozen tests
   in the sandbox (`em-bench.sh` has the plumbing). Run each seat on:
   - brief cap 2,500, 6,000 and 12,000;
   - brief-only versus with interface context (A1, A2);
   - thinking off versus on with a reasoning budget;
   - single-concern versus multi-concern tasks.

   Raise a limit only where the bench shows the pass rate holds.

### C. Move brief repair to the EM (rule change)

6. **The EM owns brief fixes.** When the EM's `brief_wrong` verdict
   revises a brief, the revision is used directly, even in the B3 lane,
   with no refreeze. A refreeze stays required only for a spec defect
   (`contract_or_test_wrong`). The TPM still authors the first brief.
   Repair rounds stop costing frontier calls and freezes (row 3).
7. **The EM drafts briefs from architecture.** With a capable EM, the
   TPM can write the architecture, interfaces and ownership pins, and the
   EM drafts briefs from them. This only works together with the
   architecture-first proposal; pilot it, don't switch to it.

### D. Clean up the instructions

8. **Language-aware conventions.** `coder.md` keeps general rules and
   loads a short per-language block (Python, JavaScript/HTML/CSS) chosen
   by the task file's extension.
9. **Rewrite `coder.md` as rules with reasons, not incident scars.** Cut
   rules that only one past model needed (for example the think-tag
   literal), check what remains against the bench, and keep the reply
   formats exactly as they are.
10. **Allow planning where it is measured to help.** If the bench shows
    thinking helps on wiring tasks, turn it on per seat with a reasoning
    budget, and drop "do not analyze or plan" from those prompts. Keep
    the first-line format rule.

## How this fits the architecture-first proposal

| Architecture-first item | This proposal |
|---|---|
| 1 Architecture first | C7 needs it |
| 2 Cut tasks, not modules | needs B4/B5 (multi-edit tasks on one file) |
| 3 Brief size per model | B4, B5 |
| 4 Give the coder what it needs | A1, A2, A3 |
| 5 Contracts at module boundaries | A1 reads them; checking them stays a gate item |
| 6 Module tests at their own task | unchanged, still worth doing |
| 7 Language-aware gates | D8 for the prompt side |

## Suggested order

1. Build the bench (B5). It is the evidence D-60 requires, and no rules
   change. Run it on Qwen4-35B-A3B and Qwen3.8-27B.
2. Ship A1–A3 behind a flag and re-run the bench with them on.
3. From the results, write the per-seat profile (B4) and a decision
   amending D-60.
4. Decide on C6, the EM owning brief fixes, which is a ladder change.
5. Pilot one small milestone with A + B + C6, plus architecture-first
   items 1–2. Compare freezes, attempts and post-success fixes with
   Everything M2: about 40 freezes, 68 task commits, T11 at 7 attempts.

## Decisions needed from the CEO

- Is the bench (step 1) the right gate for changing D-60, or do you want
  a pilot milestone instead?
- Should a `brief_wrong` revision be used directly without a refreeze
  (C6)?
- Thinking on for coder seats: allowed if the bench supports it?
