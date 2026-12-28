# Role integrity repairs: for the second re-review

> **Read sections 20, 19 and 18 first, then 15 to 17.** The three corrections to `004f601`, the safeguard for parallel branches, and
> the full verification. Statements further up that something "was not run" describe the version of that time;
> section 17 replaces them.

Branch `fix/role-integrity`, worktree `~/dev/swbp-role-integrity`, local, not pushed.
Contains main up to `6f40b2a` (its D-330 to D-332); ours are D-319 to D-322, D-325 to D-329 and D-333.
Review the tip of the branch.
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
| Main had moved | Merged twice, last at `935dee0`. Its D-323 and D-324 are kept word for word; ours were renumbered; manifests made again | section 3 |
| Second model breached too | Rules name roles, never a model. Inherited advice and repetition handled by repairs 6 and 7 | sections 5 and 6 |

**Repair 6, instructions (D-327).** CLAUDE.md and TPM-ROLE.md say which instruction wins. A
freeze is refused while the app's own guidance tells another role to produce code.

**Repair 7, audit (D-328).** `scripts/swbp adherence --app APP [-- --milestone vN | --open]
[--report FILE]`. It also prints after every success. Since D-329 it also decides: section 10.

## 2. Files and commits

`git diff --stat origin/main` lists them. New: `finished_code.py`, `role_exceptions.py`,
`guidance_audit.py`, `adherence_audit.py`, `docs/evaluation/finished-code-unseen.py`,
`selftest_role_integrity.py`, `docs/mutation/role-integrity.tsv`.

| Commit | What |
|---|---|
| tip | This handoff, one planted fault rewritten; no change to the code |
| `fc5dfc5` | Make one planted fault do what it says (D-333) |
| `d376bc0` | Test that a recorded finding counts where it cannot be repeated (D-333) |
| `be687ab` | Judge both milestones when merged branches share a number; simulate a whole milestone (D-333) |
| `c3218b1` | Check stated run counts, take the frozen spec whole, find vN on this branch (D-333); untested |
| `004f601` | The build records its closing report, bound to its revision; a freeze is merged as a whole (D-333); untested |
| `6ab6bd3` | A false closing report stops the release; no spec file is skipped in a merge (D-333); untested |
| `60035b7` | No approval stands in for an audit; code added while merging is judged (D-333); untested |
| `c16b3ca` | Close the five gaps of the re-review (D-333); not yet tested in full |
| `32089fb` | Bring in main up to D-332 |
| `0e5e9ea` | Handoff: final results |
| `8937d65` | The cut-history test reaches the check it names |
| `8736241` | Final handoff for the independent review |
| `18567f0` | The two new stops have a named class |
| `21f4873` | A confirmed role breach stops acceptance and release (D-329) |
| `ef17d63` | Bring in main up to D-324; our decisions become D-325 to D-328 |
| `c326702` | Second handoff for review: results, limits, and what is agreed but not built |
| `cc9f877` | Evaluation results, limits and the audit's edit replay |
| `02e5f36` | Test stand-ins leave the report a real test run leaves |
| `3691c18` | Audit each milestone from its history (D-327); decisions D-324 to D-327 |
| `4d0c37c` | Which instruction wins, and a freeze that refuses contrary guidance (D-326) |
| `b6fa08a` | Evaluation: second unseen run |
| `d3037f5` | Finished-code rules, second freeze: named lines, comments, strings and other wrappings (D-325) |
| `b45e7d8` | Finished code is recognised however it is set out; rules frozen here for the unseen evaluation (D-325) |
| `9d4ecc6` | Acceptance evidence is counted from the run, never from the plan (D-324) |
| `e1b0a36` | Merge current main (D-323) into the role integrity repairs |
| `40d7aed` | Handoff for the independent review, with results (written by Claude Opus 5.6) |
| `2f4696d` | Keep each role to its own work, and report it truthfully (D-319 to D-322) |

## 3. Regression and planted faults

Complete suite on `8736241`: 2,045 passed, none failed. After it one line of one test changed
(`8937d65`); its file and the build-guard tests were run again and pass. Ruff and shellcheck: clean.

Planted faults for this work: 36 in `role-integrity.tsv`, all caught. One survived at first ("a history
that is cut off is judged"), because its test failed for another reason; the test was corrected and now catches it.

Planted faults of the 13 older lists: 177, last run on `cc9f877`, **before** the merge of `935dee0` and before D-329,
and not repeated in full. 176 were caught then. The one that was not, "a model failure is not named", now has a
test and is caught. A test checks that each planted fault still fits the current code. A reviewer who
wants them on the final code needs about an hour of machine time.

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
8. The gate blocks only what is confirmed. By the replay in section 5 it would have stopped 54 of the
   159 past milestones, and let through 26 with doubts and all disguised code.
9. A squash merge loses the history. Then only the recorded verdict is asked, and it can be edited.
10. `git push --no-verify` skips the local guard. CI runs the same guard, but whether a red CI blocks a
   merge is a setting of each app's repository and was not checked here.
11. A false closing report is shown and blocks nothing: it is written after acceptance.
12. Deploying an app outside its main branch is not covered; each app has its own release script.
13. The first promise to hold back half the briefs was not kept; section 4 replaces it.
14. What did not work: six false alarms by the audit on edits that change part of a line (fixed);
   a first detector version that still judged a `text` block more softly; the first run of section 3.

What is enforced, what is only reported and what rests on the agent: table in `docs/PROVENANCE.md`.

## 8. Cost

| Step | Added |
|---|---|
| Finished-code check | under 1 ms per brief |
| Guidance check at a freeze | about 0.1 s |
| Evidence count | one short process per file |
| Audit before acceptance, and again after success | 1 to 3 s each; about 20 s each for a milestone of 31 freezes |
| Audit before a push and in CI | 1 to 3 s for each milestone published |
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

## 10. Passing tests and following the rules are two verdicts (D-329, new since `cc9f877`)

| Asked for | What happens now | Proof, in `selftest_role_integrity.py` |
|---|---|---|
| A confirmed, unapproved breach blocks acceptance | After green tests and before anything is recorded as done, the build judges the milestone. A breach ends it: no success commit, no completion row | `test_a_build_with_green_tests_and_a_breach_is_not_accepted` (a real build) |
| It blocks release | The publication guard, before a push to main and in CI, judges each milestone again from its history. An edited record does not help. It also judges an unfinished milestone that is being published | `test_a_breach_stops_the_release_until_the_ceo_has_spoken`, `test_an_unfinished_milestone_is_judged_when_it_is_published` |
| A failed, incomplete or skipped audit is not compliance | It stops the build and the release as "not audited". A failed git read, a cut or damaged history and an unreadable approval all count as failed | `test_an_audit_that_did_not_finish_is_not_compliance` (5 cases), `test_a_build_whose_audit_breaks_is_not_accepted` |
| Two separate verdicts | `.pipeline-adherence.json` holds, for each spec, what the tests said and what the rules say: followed, excepted, not proven, broken, not audited | `test_green_tests_do_not_outvote_a_confirmed_breach` |
| Doubts and missing evidence shown to the CEO | First in the closing report, at the end of the build, and at landing. They stop nothing | `test_the_rules_verdict_says_followed_only_when_nothing_is_open`, `test_landing_says_both_verdicts` |
| The duplicate success of Everything v62 | One spec accepted twice is one milestone. Both v62 commits now give the same findings: 1 confirmed, 3 suspected. The metrics had the same fault | `test_a_spec_accepted_twice_is_still_one_milestone` |
| No model calls | None added. The build test counts them: a second run after the CEO's yes makes none | same build test |

The only way past a confirmed breach is the CEO's recorded words, for the named files. Given while the milestone
is open, they cover it. Given after acceptance, the breach keeps its name and may be released.

The three weak points named here before were real gaps; section 11 replaces them.

One older test changed: its made-up milestone had no freeze commit, which the guard now refuses, so the
fixture has one. The first complete run found one omission, two stop messages without a class; fixed in `18567f0`.

## 11. The five gaps of the HOLD verdict (D-333)

Each was reproduced first: 24 new test cases failed on the code as reviewed.

| Gap | Fix | Tests in `selftest_role_integrity.py` |
|---|---|---|
| 1. A refreeze lost a reported breach | `exceptions_of()` keeps a breach that names any freeze since the last success; so does the closing report | `test_a_breach_reported_before_a_refreeze_still_stands_after_it`, `test_supplied_code_is_not_washed_out_by_a_new_number`, `test_the_closing_report_names_a_breach_from_an_earlier_freeze` |
| 2. Any approval cleared a squashed release | The verdict records kind and files of each breach. Each needs a yes that names them. A breach told afterwards also stops a squashed release | `test_a_squashed_breach_needs_the_yes_that_names_it` (8 cases), `test_a_verdict_that_names_no_breach_is_not_cleared_by_any_approval`, `test_a_breach_told_later_stops_a_squashed_release_too` |
| 3. A general `method` yes covered code | One function, `yes_to()`, decides everywhere: same kind, each file named. `accepted()` and `repaired()` are gone | `test_a_yes_to_another_method_is_no_yes_to_code` (4 cases), `test_a_general_yes_does_not_settle_another_breach_told_later` |
| 4. Approvals and verdicts read from the folder | Approvals, verdicts, spec number and lanes come from the revision judged. The gate before acceptance reads the committed state too | `test_a_release_reads_only_the_revision_it_releases`, `test_a_squashed_release_reads_the_verdict_of_its_own_revision`, `test_an_uncommitted_yes_does_not_open_the_gate` |
| 5. Code in the first freeze was skipped | The audit, the build's own role check and the closing report include that commit | `test_code_inside_the_first_freeze_is_code_by_another_role`, `test_code_in_the_very_first_commit_of_a_repository_counts_too` |

The approval kind `unaudited`, added in `c16b3ca` without being asked for, is removed again: section 12.

## 12. After that: no way around a missing audit, and merges are judged

**Removed.** The kind `unaudited` is gone from the record, the release check and the command line. An audit
that failed or did not finish stops acceptance and release, and no approval of any kind clears it.
Consequence: a squash-merged milestone without a recorded verdict cannot pass the guard. Keep
its history, or bring its verdict along. Test: `test_no_approval_of_any_kind_stands_in_for_an_audit`.

**Merges.** `merged_code()` in `role_exceptions.py` asks what a merge commit itself did: lines in a file that neither
side had, or lines every side kept that are gone. Work that came in with a side is judged where it was made.
Choosing between the sides, or keeping both, adds nothing. If git makes the same file from the two
sides alone (`git merge-tree`), nothing is held against the merge, renames included.

| Where | Effect |
|---|---|
| The build's own role check | stops before any coder call |
| Before acceptance | a confirmed breach of kind `direct-change`, or `method` for frozen tests and spec |
| At release | also the merge that brings a finished milestone home, since it comes after the success commit |

The role a merge commit claims is ignored, because the build never makes merges. A yes has to name the file.
Tests: `test_only_what_a_merge_itself_does_is_held_against_it` (6 cases), `test_a_merge_that_follows_a_rename_adds_nothing`,
`test_a_file_that_only_the_merge_holds_needs_the_ceos_yes`, `test_a_test_changed_while_merging_is_a_frozen_test_changed`,
`test_the_merge_that_brings_a_finished_milestone_home_is_judged_at_release`.

**Please look closely at**

1. `merged_code()`, the line counting: it can miss the same lines in another order, a line moved elsewhere in the file, and
   whitespace at the end of a line. With several merge bases it uses one.
2. The frozen part skipped some files, on the claim that other gates check them. That claim was wrong: section 13.
3. A conflict settled with new code on a feature branch after its verdict, and then squash-merged, leaves no merge
   to judge. It is not caught.
4. After release, a later merge of other work with the milestone is judged only if both are in the same push.
5. An older git without `merge-tree --write-tree` (before 2.38) falls back to the line counts alone; a clean rename could
   then be reported wrongly.

## 13. The closing report, and the files the merge check skipped

**Both decided by the CEO.** The third exception of that review, releasing a breach on the CEO's later words that
name each file, stays as it is.

### A confirmed false report stops the release

- `scripts/swbp report --app APP -- FILE [vN]` judges the text the CEO was given and commits it to
  `.pipeline-reports.json`. A false one is kept too, so the history shows both.
- The release check reads that text from the revision published and judges it again. No approval clears it.
  Removing it does not help: the last recorded text counts until another replaces it.
- With nothing recorded (since section 14 only possible for earlier milestones), the report this folder's build saved is judged, if it belongs to exactly that milestone. It
  can only add a reason to stop.
- After a squash the milestone cannot be judged again, so the findings kept with the report count. A text
  changed after it was judged stops the release. Correct a false report before the squash.

| Finding | Result |
|---|---|
| A whole sentence says the coder wrote all the code, and confirmed evidence says otherwise | false |
| No word about a confirmed or approved departure, and its files are not named | false |
| A count of files or tests in the report's own fixed format that the record contradicts | false |
| No word that runs stopped, or that a test failed first | false |
| The same sentence with any condition, scope or addition, or with the files named elsewhere | doubt, shown |
| Files named, but not plainly what happened to them | doubt, shown |
| Contradicted only by a suspicion, or evidence missing that could explain a wrong count | doubt, shown |
| Silent about a breach that was disclosed apart from the report | doubt, shown |

### No file of the frozen spec is skipped any more

The check for changes made while merging left out five kinds of file. For each I looked for equal, independent enforcement:

| File | What else guards it | Equal? |
|---|---|---|
| `VERSION` | nothing compares it with the freeze | no |
| `frozen-manifest` (the checksum list) | nothing: it does not list itself | no |
| `DELTA-vN.json` (scope of a change) | not in the checksum list | no |
| `ERD-DELTA.md`, `ERD-DELTA-vN.md` (change documents) | the checksum list, but only when a build starts, and the list can be rewritten in the same merge or by the next freeze | no |
| `PRD-DELTA-vN.md` | nothing: not in the checksum list, and no script writes such a file today | no |

The app guard reports changes to these paths, but it accepts a merge when any commit in the merged line touched the same path with the
right role, and it only reports unless an app sets `guard=enforce`. None of the three apps does today.
So every exclusion is gone. Section 14 makes this stricter: one side's freeze has to be taken as a whole. Ordinary commits never had these exclusions.
Consequence: two branches that both froze cannot have their checksum lists joined by hand. Take one side and freeze again. In the
history of the three apps, one merge of 77 (Testchat, 10 August 2026) left such a file different from both sides.

Tests: `test_a_false_report_stops_the_release_until_a_true_one_is_recorded` (4 cases), `test_words_with_a_second_reading_are_shown_and_stop_nothing`
(4), `test_a_report_against_a_mere_suspicion_is_not_called_false`, `test_the_report_the_build_saved_counts_for_its_own_milestone_only` (2),
`test_a_squashed_release_keeps_what_was_wrong_in_the_report`, `test_the_report_command_commits_what_the_ceo_was_told`,
`test_no_file_of_the_frozen_spec_may_be_written_while_merging` (6), `test_taking_one_sides_spec_while_merging_is_no_breach`.

**Please look closely at**

1. A report nobody recorded stopped nothing in that version. The CEO has since decided: section 14.
2. The recorded text is what the conductor says the CEO was told. Nothing proves it is the same text.
3. The check reads words, not meaning. "Handed over: nothing" counts as a mention of handing over, and a false statement in
   unusual words is at most a doubt.
4. A merge that adds or changes approvals, verdicts or reports themselves (`.pipeline-*` files) is not judged as such.
5. `.pipeline-reports.json` was added to the files that do not make a full test run out of date (`readiness.py`).

## 14. Reports are automatic and required, and the reviewer's three concerns

**The CEO's decision: a new milestone needs a recorded report, made without any action by the CEO, and not
retrospectively.**

- The build writes the report itself and puts it in the `[success]` commit. To do so it first makes that commit as an unnamed draft
  object (`git commit-tree`, no branch moves), judges and reports on it, and then makes the real one through the usual broker.
- What the build prints, and what landing prints on the Mac, is the recorded text.
- The completion row of the milestone says `"closing_report": "required"`. Rows written by earlier builders do not, so earlier
  milestones are not asked for one. The need is read from the success commit too, so a later edit does not remove it.
- If the report cannot be written, the build still counts and says so, and the release is stopped.
  `scripts/swbp report --app APP` without a file writes and records it afterwards.

| Concern | What changed | Tests |
|---|---|---|
| 1. A false report has to stay blocking in CI, without the local evidence | The record keeps what the finding rested on: the stopped runs, the only evidence that is not in git. All recorded versions count, so neither another silent text nor editing the record clears it | `test_a_false_report_stays_false_where_the_evidence_is_not_kept` |
| 2. Bound to the exact revision | The record names the tested candidate (the parent of `[success]`) and a checksum of the completion row. Both are compared at release. Accepted again, rebased or copied from elsewhere: stopped until recorded again | `test_a_report_counts_for_exactly_the_revision_it_names` (2 cases), `test_a_spec_accepted_again_needs_its_report_again` |
| 3. Joined checksum lists | **The reviewer was right: they passed**, both by hand and when git joined them by itself. `merged_spec()` now asks whether version, list, listed files and tests are together one side's freeze | `test_two_freezes_cannot_be_joined_line_by_line` (4), `test_the_version_of_one_freeze_with_the_list_of_another_is_a_mixture` |

Further tests: `test_only_a_milestone_that_says_so_needs_a_report`, `test_a_squashed_milestone_that_needs_a_report_is_not_released_without_one`,
`test_a_build_records_its_own_report_in_the_success_commit`; the squash test of section 13 now covers other accepted work too.

Checked by reading history, not by running the new code: of 77 merges in the three apps, one mixes two freezes (Testchat, 10 August 2026).

**Please look closely at**

1. The record names the candidate and not the `[success]` commit, since a commit cannot contain its own name. That commit adds
   only bookkeeping on top of the candidate.
2. After a squash the candidate is no longer in the history. Only the completion row can be compared, and the recorded findings
   are trusted as they stand.
3. For an earlier milestone with no recorded report, a false report saved in this folder stops the release here, but CI cannot see it.
4. The need for a report rests on the builder that made the completion row. An older builder does not ask for it.
5. The generated report is judged by the same program that writes it. It is no second opinion.
6. `merged_spec()` compared only listed files, the tests and the version. That was a gap: section 15.

## 15. Three corrections after the review of `004f601`

All three findings were right. Nothing else was changed.

| Finding | Correction | Tests |
|---|---|---|
| 1. "0 stopped" passed although a run had stopped, because the word "stopped" was there | A stated number of stopped or failed runs is compared with the record. Below it is false. Above it, hedged ("at least"), or spread over several statements is a doubt, since a record can lack a run | `test_a_stated_number_of_stopped_runs_is_checked` (6 cases, 4 of them false), `test_a_number_that_need_not_be_wrong_is_only_a_doubt` (3), `test_no_test_failed_says_nothing_about_runs` |
| 2. `DELTA-vN.json` and other unlisted files could come from the other side | `merged_spec()` compares all of `tests/` and `scripts/.approved/` with each side. The whole must be one side's, whether or not the checksum list names a file | `test_a_spec_put_together_from_whole_files_of_both_sides_is_refused` (4 file kinds; it first shows that every file is exactly some parent's), `test_a_scope_file_that_only_one_side_has_belongs_to_its_freeze` |
| 3. `vN` took the oldest success on any branch | One function, `successes()`, now serves the correction, the audit and the release: the latest on this branch's own line, else the latest that a merge brought in. If this branch has none, it refuses and says so | `test_a_correction_goes_to_the_latest_acceptance_of_the_spec`, `test_a_correction_goes_to_this_branch_and_not_to_another`, `test_after_a_merge_the_branchs_own_acceptance_counts` |

Read from history, without running the new code: of 78 merges in the three apps, the stricter rule of point 2 still finds only the one of 10 August 2026.

**Seen while doing this, not changed, since it is outside the three points:** if two branches each accept *different* work under the same
spec number and are then merged, the release judges one of the two, the one `successes()` picks. That was so before. The same number
twice also means two freezes, which point 2 stops when the merge mixes them, but not when it takes one side whole.

## 16. Two milestones with one number on parallel branches

Section 15 named this gap; the CEO then had it closed. If two branches each accept work under the same spec number and
are merged, `parallels()` now finds the acceptance that the counting one does not contain, and the release judges both.
Each needs its own true report: the other's came in with its branch and is recognised by the candidate it names. A
number accepted twice on one line is still one milestone.
Tests: `test_two_milestones_with_one_number_are_both_judged`, `test_two_clean_milestones_with_one_number_pass`,
`test_the_other_milestone_brings_its_own_report` (3 cases).
The limit named here before, that a yes for one also covered the other, is closed in section 18.

## 17. Verification

| Check | Result |
|---|---|
| Repair tests, first run ever | 418 passed, 2 failed. One was a fault in the code (section 16: a clean milestone was refused because of the other one's report), one a wrong expectation in a test |
| Simulated milestone | passes: freeze, build, release check on a copy with no run records (as in CI), a false report stopped there, corrected, merged, squashed, and stopped again without its report. Real commands, scripted stand-in models: `test_a_whole_milestone_from_freeze_to_release` |
| Complete suite | `fc5dfc5`: 2,180 passed, 0 failed. The code changed after it: section 18 |
| Planted faults, this work | 77 of 77 caught, after two corrections: one gap in the tests, now `test_a_recorded_finding_counts_even_when_nothing_here_repeats_it`; and one planted fault that only crashed the check, which still blocks, rewritten so that it does what it says |
| Planted faults, older | 177 of 177 caught: 159 by their own small test sets, 12 by a wider set, 6 by the two test files that guard them. No test was changed for these |
| Historical replay | 161 milestones in four apps since 11 October 2026, read-only: 54 with a confirmed breach, 27 only suspected, 80 with nothing found, none that could not be judged. Before the gap fixes: 159 milestones, 54, 26 and 79 |

The planted faults ran in parallel with the existing `mutation-pass.sh`, which gives each run its own copy of the
committed code. A fault that the quick tests did not catch was run again on all repair tests.

| | State |
|---|---|
| Implemented | sections 1 to 16 |
| Tested | yes, as above, by the author |
| Independently verified | not this version. The reviewer read `004f601`; what came after it is sections 15 and 16 |
| Approved | nothing for merging |

Not covered: a real milestone with a real model, a real app moved to this builder, and the timings of section 8, which were not repeated.

## 18. Three findings of the review, corrected

Each was reproduced with a failing test on the reviewed version before anything was changed.

| Finding | Now | Tests |
|---|---|---|
| A yes for one of two same-number milestones cleared the other | A yes is bound to the accepted work. A late one records its revision (`--work`, asked for only when there is more than one); one given during a build counts for the build whose record held it; one that does not say counts for neither | `test_an_approval_for_one_milestone_never_clears_the_other_with_its_number`, `test_an_approval_given_during_one_build_is_not_the_others`, `test_the_approval_each_branch_had_when_it_was_accepted_stays_its_own`, `test_a_late_approval_records_which_work_it_means` |
| "0 failed runs" and "No tests failed" hid a stopped run | The first is read as a false count. Words about tests no longer count as telling of a stopped run | `test_words_that_hide_a_stopped_run_are_false`, `test_words_that_tell_of_the_stopped_run_are_true` |
| `main..HEAD` judged the wrong branch's report | The report is chosen by asking the whole history which work it names, also work published before the range | `test_an_incremental_check_reads_each_milestones_own_report`, `test_an_incremental_check_still_stops_on_the_others_false_or_missing_report`, `test_one_milestones_need_for_a_report_is_not_the_others` |

Where a number stands for one work, approvals work as before.

Run for this, as the CEO limited it: the repair tests (436 passed, on `81cbc85`); these with the gate, VM and readiness
tests (1,165 passed, on `d0dca2c`, which has the same code; one test came after); the 8 new planted faults (all caught, one after that
added test). **Not run again on this version:** the complete suite, the other 254 planted faults, the replay.
Every older planted fault was checked to still fit the code. Two noncritical findings are in `tasks/BACKLOG.md`.

## 19. Records changed after publication

Found by the reviewer, reproduced, and corrected on the CEO's word. The release judged only milestones accepted inside
the range it was given. A later push that only made a report false, took out an approval or told of a breach
without a yes was let through with "0 milestone(s) judged".

Now `touched()` compares reports, verdicts and approvals at both ends of the range, and each accepted milestone whose records differ is judged
again as it now stands, squashed ones by their record. A report taken out still counts as it last stood.
Works that share a number are judged together. Milestones with untouched records are left alone.

An older milestone that was squashed before verdicts existed (Everything v186 and v187) has nothing to be judged by. Changing its
records stops the push, as the full check already did.

Eleven new test cases (10 failed before the fix), eight new planted faults, all caught. Targeted tests only; the complete suite is run by GitHub on the pull request.

## 20. Two findings after the merge (`18f81be`)

Both were reproduced on the merged version and corrected on the CEO's word. No app used that version.

1. **Work squashed in under a published number was not judged.** Only new numbers were. It was wider than reported: a recorded breach
   without a yes passed too, also in the full check. Now a completion row that belongs to no acceptance in the
   history is judged by its own record (`brought_in()`, `report_for()`), and neither work's records count for the other.
   In the four apps all 134 completion rows are those of their acceptance, so nothing published is read differently.
2. **A yes given in a row of its own after the disclosure did not settle it.** Now it does, for the same kind, files and work, and
   only in that order (`settled()`). The squashed path used to accept either order.

Limit: a squash whose conflict is settled by dropping its completion row, verdict and report leaves nothing to see it by.

Fourteen new test cases and ten new planted faults. Targeted tests only; GitHub runs the complete suite on the pull request.
