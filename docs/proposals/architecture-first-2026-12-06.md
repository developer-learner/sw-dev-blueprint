# Proposal: architecture first, coder limits second

Status: PROPOSAL for the CEO (2026-12-06). Items 1, 5 and 6 are drafted as
D-238 (2026-12-09, proposed). Item 4 shipped as D-235/D-236; the
`tpm-pack`/`tpm-unpack` quirk below was fixed in PR #4. Items 2, 3, 7 and 8
remain open.

## The problem in one sentence

The blueprint's limits for the coder (one file per task, briefs capped at
2500 characters, "prefer many small files") end up dictating the
application's architecture, and the seams this creates between files
become the main source of failures.

## Evidence: building "Everything" M2 (a three-screen web app)

- The app was split into 15 code files to fit the coder (D-60 "cut for the
  coder"), where its natural shape is about 6 (page, styles, interaction,
  data store, backup, offline). The CEO-approved prototype is one file.
- Most build stops happened at the seams between files, not inside them:
  `screens.js` exported `goTo` wrongly; `app.js` called `moveDayToPast`,
  which `store.js` did not export; `rows.js` and `app.js` disagreed on
  `data-action` values; `frog.js` reported a drop as one object that
  `app.js` read as separate values.
- Later steps rewrote shared files from their new brief only, and silently
  dropped earlier behaviour: step 3's `app.js` lost step 2b's frog wiring.
  Only the end-of-pipeline browser tests caught it.
- Browser tests can run only at the last task, so one early slip surfaced
  as dozens of failures far from its cause.
- The coder never saw the CEO-approved prototype (it only receives its
  brief), so the result passed 141 tests yet still differs noticeably from
  the prototype in look and feel.
- About 40 freezes for one milestone of a small app; most were spec and
  pinning repairs, not missing features.

## Proposed changes

1. **Architecture first.** The TPM designs the architecture from the
   product (modules by real concern, where data lives, how modules talk)
   and writes it as the standing ERD. The file list follows the
   architecture, never the coder's limits.
2. **Cut tasks, not modules.** When a module is too big for one coder job,
   split the work into several tasks that edit parts of the same file
   (the coder already replies with search-and-replace edit blocks, D-59),
   rather than splitting the module into more files.
3. **Brief size per coder model.** Replace the fixed `MAX_BRIEF_CHARS =
   2500` with a value set per seat from its admission test (D-209). The
   2500 cap came from older, smaller local coders; today's seats
   (Qwen4-35B-A3B, 131k context; Qwen3.8-27B) pass the admission test
   easily and were never measured against a larger brief.
4. **Give the coder what it needs to see.** Each task carries the file it
   edits, the exact interfaces it must honour (names, argument shapes,
   attribute values) and, when one exists, the reference implementation or
   prototype excerpt for the behaviour. Behaviour a task must preserve is
   stated by the spec, not left to the coder's memory.
5. **Machine-checked contracts at module boundaries.** Exported names and
   call shapes are locked in `contracts.json` for every language (today the
   schema file pin only accepts `src/...py` owners, D-120), and checked at
   the producing task, not only by end-to-end tests.
6. **Test each module at its own task.** Every module with behaviour gets a
   standalone test pinned to it (as `test_frog_module.py` did), so a broken
   module fails at its own step. End-to-end browser tests remain the final
   gate.
7. **Language-aware gates.** Make the Python-centred checks work for other
   stacks: route checks that recognise static files, contract owners in any
   language, a JavaScript lint step for coder output.
8. **Fewer, stronger rules.** Review the D-series gates and retire rules
   that only patch symptoms of the items above.

## What stays

The principles that worked: tests written before the code by a separate
author (INV-1), frozen versioned specs, the sandbox, small verifiable
steps, the escalation ladder, and the CEO's single acceptance check.

## Suggested next step

After Everything M2 is settled, run one pilot milestone with items 1-4 on a
small app, and compare freezes, stops and post-success fixes with M2.

## Also logged (smaller blueprint quirks found during M2)

- `tpm-pack.sh` / `tpm-unpack.sh` read plane files from the app root
  (fixed on branch `fix/tpm-pack-role-from-plane`, not pushed).
- The plan gate matches test node-ids exactly (bare vs `[chromium]`), unlike
  the rest of the engine.
- The D-79 audit flags static-file routes as unimplementable.
- A milestone's first freeze cannot pin its new tests in
  `contracts.test_mapping`, and `--affected` ignores ERD-DELTA pins.
- The full suite reported green to the orchestrator while a direct run had
  8 failures (step 3, v24); the completion ledger then failed.
