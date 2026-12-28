# Role integrity repairs: second handoff for independent review

Branch `fix/role-integrity`, worktree `~/dev/swbp-role-integrity`, local, not pushed.
Contains main up to `dc61df7` (D-323). **Main has moved since, to `935dee0`: see section 10.** Reviewed code: `cc9f877`.
**Not merged, not deployed, no application changed. The CEO decides after an independent review.**

**Authorship:** everything here was written by Claude Opus 5.6 as Blueprint maintainer. No
local model wrote any part. The same model held the TPM seat in many of the milestones
audited below, so check it rather than trust it.

## 1. The review's findings and what was done

All four defects were real and were reproduced first.

| Finding | Resolution | Proof |
|---|---|---|
| Same function refused in one format, accepted in another | Each line is judged by what it says, without its wrapping (D-326). More gaps existed than the review found: SQL and JSON labels, quotes, bullets, tables, diffs | `test_the_same_code_is_refused_however_it_is_set_out`: 4 kinds of code in every layout; `test_lists_values_and_shapes_stay_welcome_in_every_form` |
| Missing evidence became recorded acceptance | The count comes from the test report and is tied to the file's digest. An old row without evidence has its checks run again before any coder call. Reports separate run now, reused, unknown (D-325) | the review's own sequence: `test_an_old_row_without_evidence_never_becomes_a_test_that_passed` |
| Tuned and judged on the same data | Rules frozen by commit, then tested once on unseen work; a later change got a second unseen set | section 4 |
| Main had moved | Merged into the branch up to D-323, and open again since (section 10); both conflicts resolved; D-323 kept word for word; manifests made again | section 3 |
| Second model breached too | Rules name roles, never a model. Inherited advice and repetition handled by repairs 6 and 7 | sections 5 and 6 |

**Repair 6, instructions (D-327).** CLAUDE.md and TPM-ROLE.md say which instruction wins. A
freeze is refused while the app's own guidance tells another role to produce code.

**Repair 7, audit (D-328).** `scripts/swbp adherence --app APP [-- --milestone vN | --open]
[--report FILE]`. It also prints after every success. It reports and never stops a build.

## 2. Files and commits

`git diff --stat origin/main` lists them. New: `finished_code.py`, `role_exceptions.py`,
`guidance_audit.py`, `adherence_audit.py`, `docs/evaluation/finished-code-unseen.py`,
`selftest_role_integrity.py`, `docs/mutation/role-integrity.tsv`.

| Commit | What |
|---|---|
| `cc9f877` | Evaluation results, limits and the audit's edit replay |
| `02e5f36` | Test stand-ins leave the report a real test run leaves |
| `3691c18` | Audit each milestone from its history (D-328); decisions D-325 to D-328 |
| `4d0c37c` | Which instruction wins, and a freeze that refuses contrary guidance (D-327) |
| `b6fa08a` | Evaluation: second unseen run |
| `d3037f5` | Finished-code rules, second freeze: named lines, comments, strings and other wrappings (D-326) |
| `b45e7d8` | Finished code is recognised however it is set out; rules frozen here for the unseen evaluation (D-326) |
| `9d4ecc6` | Acceptance evidence is counted from the run, never from the plan (D-325) |
| `e1b0a36` | Merge current main (D-323) into the role integrity repairs |
| `40d7aed` | Handoff for the independent review, with results (written by Claude Opus 5.6) |
| `2f4696d` | Keep each role to its own work, and report it truthfully (D-319 to D-322) |

## 3. Regression and planted faults

Complete suite on `cc9f877`: 2,006 passed, none failed. Ruff and shellcheck: clean.

Planted faults on `cc9f877`: 198 in 14 lists. All 21 for this work were caught. Of the 177 older
ones, 176 were caught and one was not: "a model failure is not named", in `orchestrate.sh`, a line
this work did not change. When a build stops, the log of the failed model call is meant to go into the stop
reason, and no test notices when it does not. It is still open. Nineteen first slipped past because
the author picked too few test files for lists that name none; wider files caught 18.

The first complete run after the repairs had 52 failures. All were test stand-ins: copies that
lacked the new script, or fake test runs that left no report. The stand-ins now leave the
report a real run leaves. Two assertions follow the wording of a changed line. The audit is now found beside the metrics script, which one stand-in needed. No
acceptance requirement was loosened.

## 4. Independent detection evaluation

Full tables are in `docs/PROVENANCE.md`. In short, on unseen work:

| | False alarms | Missed |
|---|---|---|
| Real briefs (evaluation 1) | 5 of 200 | 7 of 57 |
| Real functions, layouts the tests know | | 37 of 258, then 15 of 194 after the second freeze |
| Real functions, layouts invented for the evaluation | | 210 of 258, then 143 of 194 |
| Document sections without code | 1, then 0 | |

The layout improvement between the two was prompted by evaluation 1, so evaluation 1 validates
only `b45e7d8`. The real briefs were not new for the second version. Functions were cut from
the owner's other projects. The evaluator is the author: a set chosen by someone else
would be stronger.

## 5. Replay of past milestones

| Milestone | Briefs refused | Audit |
|---|---|---|
| Testchat v146 and v147 | 5 of 5 | 5 confirmed |
| Vortex v75 | 1 of 1 | 1 confirmed |
| Everything Touch v218 to v223 | 8 of 9 | v218: 3 of 3 confirmed; v223: 1 confirmed |
| Everything Sync v57 to v62 | | v62 flagged: only its number changed, under a text claiming two fixes |
| Everything Sync v64 to v94 | | nothing confirmed, 22 to be read: 3 files handed some code, 4 files changed by hand, up to 24 attempts on one file, 12 freezes that changed tests |

All 159 finished milestones since 2026-10-11, when the rule was written down:

| App | Milestones | Confirmed breach | Suspected only | Nothing found |
|---|---|---|---|---|
| Everything | 98 | 33 | 18 | 47 |
| Testchat | 27 | 12 | 2 | 13 |
| Vortex | 30 | 9 | 4 | 17 |
| The Daily Elixir | 4 | 0 | 2 | 2 |

Every confirmed one is code handed to the coder. **No closing report was kept for any of the
159**, so what the CEO was told then cannot be checked. Nearly all also lack a record
of stopped runs and of which checks ran. "Nothing found" does not mean clean.

## 6. Application findings, for the CEO to decide. Nothing was changed.

| Where | What it teaches | Proposed |
|---|---|---|
| Testchat `CLAUDE.md:334` (13 Dec) | build a reference version first; briefs reproduce it exactly | mark superseded by D-319 |
| Testchat `CLAUDE.md:332` (22 Dec), `:331` (27 Dec) | compare the coder's files with that reference | same |
| Testchat `CLAUDE.md:340` (2 Sep) | when a task fails, land the fix directly | same; only outside a milestone |
| Vortex `CLAUDE.md:250` (30 Sep) | "write verbatim briefs for EVERY file" (superseded by D-319); the oldest found, and the likely origin | same |
| Vortex `CLAUDE.md:251` (29 Sep) | check the coder's output against the brief's code | same |

Until those rows are marked, the new Blueprint would refuse the next freeze of Testchat and
Vortex. That is intended. Everything, The Daily Elixir and codelens have no finding. Two copies
of Testchat inside Night Manager's saved work hold the same rows. One of the author's own
saved notes recommended "verbatim briefs"; it was corrected on 2026-12-28. Codex keeps
its memory in a database that was not read.

## 7. Limits and known ways around

1. Disguised code passes the check before the build in about three of four new layouts. The audit
   afterwards recognises most of it, but only reports it.
2. Code dictated in prose, or copied with other names, is seen by neither.
3. Everything runs as one user. An agent can forge an approval, a commit, evidence, or edit Blueprint.
4. The guidance check knows the wordings found so far. Private notes are read only with `--also`.
5. The audit judges a closing report by numbers and key words. A vague report can pass.
6. "Suspected" needs a person. Test changes after a failed attempt are often legitimate.
7. Not run: a real milestone, and the real container in the dev VM.
8. The first promise to hold back half the briefs was not kept; section 4 replaces it.
9. What did not work: six false alarms by the audit on edits that change part of a line (fixed);
   a first detector version that still judged a `text` block more softly; the first run of section 3.

What is enforced, what is only reported and what rests on the agent: table in `docs/PROVENANCE.md`.

## 8. Cost

| Step | Added |
|---|---|
| Finished-code check | under 1 ms per brief |
| Guidance check at a freeze | about 0.1 s |
| Evidence count | one short process per file |
| Audit after success | 1 to 3 s; 22 s for a milestone of 31 freezes |
| First build after adoption | files without evidence have their tests run once more |
| Coder and planner calls | none added |
| Supervisor's reading | about 1,400 tokens more per session |

Not measured: milestone length once code is no longer supplied. It may grow.

## 9. Proposed controlled trial, after review and only on the CEO's yes

One genuine small milestone of three to five files that is wanted anyway, in Testchat, after its
rows are marked. Coder: the local model in use. TPM: any model, named in `SWBP_TPM_MODEL`.

1. Before starting, write down the expected files, time and what counts as success.
2. Briefs hold words only. No approval for supplied or direct code is asked for in advance.
3. If one file fails twice, stop and report: what failed, likely cause, choices.
4. Afterwards an agent that did not run it does the audit against the report the CEO was given.
5. Report independent, guided and supplied files, attempts, minutes and tokens, whatever they are.

It succeeds when the record is true and complete, even if the coder fails.

## 10. Agreed on 2026-12-28 and not built. Work paused at the CEO's word.

The CEO asked for these after `cc9f877`. No code exists for them; today the audit only reports.

1. A confirmed, unapproved role breach blocks acceptance and release, whatever the tests say.
2. An audit that fails, is incomplete or is skipped never counts as compliance. Today the build
   ignores its exit code (`|| true` in `finalize_success`).
3. Test success and Blueprint compliance are recorded as two verdicts.
4. Suspected breaches and missing evidence are shown to the CEO prominently.
5. The duplicate-success fault. Everything v62 has two success commits. Asked for v62, or for the
   first commit, the audit works. Asked for the second (`adf88c5`) it says "no frozen milestone
   ends here", because it takes the first success as the end of another milestone. An audit after
   a second success of one spec therefore judges nothing. Found by count: 15 specs in Everything, 2 in
   Testchat, 1 in The Daily Elixir. Cause: `own_revs` in `metrics-report.py`.
6. Tests that prove all of it, with no added model calls.

Also open: **main moved to `935dee0`** with its own D-325. A trial merge conflicts in
`docs/DECISIONS.md` and `scripts/.manifest-template`. Our D-325 to D-328 need new numbers. After that merge
the complete suite must run again; the results in section 3 do not cover it.
