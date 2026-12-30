# BACKLOG.md — Task Queue

> Ordered by priority. Top = next up.
> When starting a task, move it to CURRENT.md and expand it into a full spec.
> Source: testchat M1–M4 supervised-run retrospective (2026-07-05).
>
> **Scope:** this is the blueprint's authoritative future-work queue. Active
> work → `CURRENT.md`. (`TODO.md`, the transient cross-repo checklist, was
> retired 2026-10-09; its open items moved here.) Other repos' backlogs live
> in those repos.

---

## Format

```
### [Task name]
**Priority:** [P0 critical / P1 high / P2 medium / P3 low]
**Why:** [One sentence on the value]
**Rough size:** [Small / Medium / Large]
**Depends on:** [Any blockers]
```

---

## Up Next

> Reviewed 2026-12-13. No additional app milestone is needed for the two observations below.

- D-213 through D-217 field check closed. Testchat attachments exercised large existing files, including T7 on app.js. Both runs recorded eight post-success fixes at v139 and zero on the next two freezes. This is field evidence for ordinary app work. Unusual build lanes and failure paths still rely on selftests.
- Silent-halt check closed. Four exhausted retry budgets reached escalation in the Testchat logs. Qwen4 reached it on T1 v135, T2 v136 and T5 v137. Qwen3.8 reached it on T5 v135.

### Role integrity: noncritical findings (2026-12-28, D-333)
**Priority:** P3
**Why:** Small gaps seen while verifying; none lets a confirmed breach through.
**Rough size:** Small
**Depends on:** The role-integrity merge.

1. **The closing report is read by fixed phrases.** Only known ways to state or deny a stopped run are recognised; other wording is not checked. Add a phrase when a real report shows one.
2. **Six older planted faults do not name the tests that catch them.** Four in `test-verdict.tsv` need `selftest_acceptance_boundaries.py`; the two about an oversized request need `selftest_phase2_instruction_quality.py`. Add a `# Suite:` line to those lists.
3. **Two more contract fields can be refused for plain names (D-319).** New names in a list beside standing ones count as an edit: `module_boundaries` (test names) and `modules` (exports). `entry_points` was fixed on 2026-12-29. No freeze is known to have been stopped by these two.

### Post-C7 review: per-commit hashing and brittle selftests (2026-12-30)
**Priority:** P3
**Why:** Two findings from the C7 cost and complexity review, kept until real milestone timings on the updated Blueprint (C7, nine-worker verdict) show whether they matter.
**Rough size:** Small (1), Large if done at once (2)
**Depends on:** Measured milestone timings after PRs #50 and #51; for item 1, the end of the mutation campaign (two `build-guards.tsv` mutants target the `phase-gate.sh` call sites in `orchestrate.sh`).

1. **Frozen-file hashing.** `phase-gate.sh` hashes each frozen file in its own `sha256sum` subprocess, and a task runs it twice: the explicit task gate, then the commit hook's manifest gate on the same files. On Testchat's 125 frozen files each call took 0.71–0.79 s in a 4 vCPU cloud copy; one `sha256sum -c` call over the same files took 8 ms. Testchat job 39 (17 tasks) made 37 gate calls, roughly 20–26 s (estimated from cloud timings; the Mac VM is unmeasured). Consolidate to one hashing call, keep `shasum -a 256` for macOS, keep naming the changed file on failure, and skip the second check right after a passed task gate.
2. **Selftests tied to `orchestrate.sh` source text.** `orchestrate.sh` carries 38 BEGIN/END extract markers; 18 selftest files read its text and 45 refer to it. C7 needed a fixup (`59b9cb3`) only to keep an extractor's anchor line, and its Bash 3.2 failure surfaced through an extracted harness. When a block is next changed, move it into a sourced helper with a real function boundary instead of extracting it by marker.

### Everything M3.4–M3.5 builder findings (2026-12-18/19, Everything v92–v116, pin 18f6c674)
**Priority:** all P1 items (1, 4, 5, 9, 19, 23) are fixed, see Status; P3 for item 28; P2 for the rest
**Why:** Each one cost Everything one or more failed or wasted freezes.
**Rough size:** Small (1, 2, 4, 5, 8, 11, 12, 15, 17, 18, 24, 25, 26, 28); Medium (3, 6, 7, 9, 13, 14, 16, 19, 21, 22, 23, 27, 29, 30, 31); 10 and 20 unknown
**Depends on:** Nothing. Land between app milestones, not during a pinned one.

1. **Over-long brief silently hands planning to the EM.** A verbatim brief over `MAX_BRIEF_CHARS` (2500) made mechanical synthesis fall back to EM planning, which paraphrased every brief and committed that plan (Everything v92 T14 brief at 2591 chars). Fail the refreeze with the brief name and length instead of degrading.
2. **Briefs for one file accumulate across active deltas unless the label contains "replaces" (D-230).** v93's T9/T14 briefs reached 3252/3546 chars by stacking. Make replacement the default, or warn at refreeze when a file's combined brief grows.
3. **Subtree repair refuses carried tasks whose briefs the EM paraphrased.** After (1), the committed plan held EM-worded briefs; v93's `--synthesize-plan --repair` failed "conflicts with carried task T1", fell back to the EM, and the EM reworded the new verbatim T9 brief. Repair should re-synthesize carried tasks from the frozen verbatim briefs (or replan fully) rather than fall back to EM paraphrase.
4. **Multi-file dependency lines keep only the first edge.** The DAG regex matches one `` `a` depends on `b` `` per line; a comma-separated list silently drops the rest. Parse lists or reject the line at refreeze.
5. **EM seat and coder resolve the model port differently.** The coder uses the run's exported `SANDBOX_LLM_PORT`; the EM consult reads `~/.config/sw-dev-blueprint/models.env`. Vortex reloads moved Qwen4 between :8301 and :8302 four times in two days, so the coder kept working while EM consults failed their smoke test with a message that does not mention the port ("could not complete the trivial probe within 240s"). Use one resolution for both seats, print the URL in the smoke failure, and consider reading the live port from Vortex `/api/status`.
6. **Docs-only commits force a full-suite reseal.** Readiness (D-247) counts only `tasks/CURRENT.md` and ledgers as bookkeeping, so each docs commit cost a ~5 minute full run (six times in M3.5). Consider treating `docs/**` changes as non-runtime for readiness when no runtime, test or spec file changed.
7. **contracts.json keeps only the latest delta's `test_mapping`.** Older tests lose a visible owner and fall to D-64's final-task acceptance; the TPM must reconstruct owners when rewriting old tests. Keep a cumulative owner map, or expose one via a command.
8. **Refreeze rules surface only on failure.** S6 (a re-freeze may not re-introduce acceptance criteria), the red-smoke-check gate, INV-4's ban on raw selectors and new testids missing from `contracts.ui`, and the "Repair strategy for `<file>`:" line after repeated failure each cost a failed freeze. Add them to `docs/TPM-ROLE.md` with a minimal example.
9. **Passing work is not preserved across repairs and cancellations.** A halted or re-planned run can leave earlier passing files changed or reset; Everything v92 regressed passing sync files and needed a manual restore commit. Lock files that already pass their pins when a repair re-plans. (Recorded from another session's list.)
10. **[FIXED, D-287, PR #22, `3aa99ae`]** **Dashboard reports "waiting for a person" when no person is needed.** Reproduced 2026-12-23: a leftover escalation outranked a newer success, and an old failure outranked a newer freeze.
11. **Hung tests are caught only by the whole-run timeout.** A per-run sandbox timeout already exists (`SANDBOX_TIMEOUT`, default 1800 s, `podman --timeout` in `scripts/sandbox-run.sh`), so a hanging browser test cannot stall a run indefinitely. What remains: it can still burn up to 30 minutes, and the failure does not name the hung test. Add a per-test timeout and name the test in the failure.
12. **Readiness evidence does not move between VM and host.** After VM runs, `.measurement/readiness*.json` had to be copied to the Mac by hand (six times in M3.5) before host readiness agreed. Already handled for the supported path: `vm-sync land` imports readiness through `readiness.py import-vm` (`pull_readiness`, on `main` since 2026-12-12). The hand copies came from workspaces not started with `vm-sync start`, which is item 27.
13. **Cross-module contracts are not checked before coding.** Mismatched UI test ids and a wrong database column reached the coder in M3.5 and later versions. Validate briefs against `contracts.ui` and declared schemas at refreeze.
14. **Failure classification is coarse.** Edit-block mismatches, model-endpoint failures and real test failures look alike in summaries. Classify them in the run summary and the escalation bundle.


Items 15–31 come from the Everything TPM's review of the same thread (2026-12-19), which also covered M1–M3.2. Its items already listed above are not repeated.

15. **Briefs under any other heading are ignored without a warning.** Only `## Coder briefs (verbatim)` is read; a near-miss heading yields zero briefs and mechanical planning is skipped (v94 dry run). Warn or reject at refreeze when `### T<n> — <file>` blocks sit outside that section.
16. **Locked dependents block the one-file repair path.** Downstream tasks of the changed file land in `reemit` even when they are in `no_edit_files`, so `trivial_construct` is false and Cut 2 never fires for a single-file repair with dependents (v94).
17. **Brief-heading and DAG syntax errors surface after the freeze.** Multi-file `### T1` headings and `->` DAG lines are rejected only at planning (v65–v67, three refreezes). Check them at refreeze. (Item 4 covers comma lists only.)
18. **Repair-strategy lines are parsed strictly.** `repair_history.py` needs the whole line to be `Repair strategy for ...`, so a leading `- ` bullet is ignored, and B3 ignores a `## Repair strategies` section (v71, v72–v85). Re-check against D-260 before fixing.
19. **Cancel plus rebuild-from-scratch reverts verified files.** `swbp cancel` followed by `SWBP_REBUILD_FROM_SCRATCH=1` reset files to v63 and needed manual restore commit `ef08b20` (v92). The rebuild ignores task checkpoints by design, so D-264's lock does not apply. Keep accepted outputs unless their own tests fail.
20. **Readiness stays open after a sandbox pass.** 216/216 passed, yet VM readiness stayed `full-run-needed`, host readiness `stale` and the verdict `clean: false`; a heading-only refreeze (v62) did not clear it (M3.2.1).
21. **Every run resets and rechecks the whole active range.** `ACTIVE_AFFECTED` spans v64–v94, so all 15 tasks reset, and each unchanged task is rechecked in its own container (about 58 s per run) even when a full suite follows. Skip per-task rechecks the full suite will cover.
22. **No test sharding.** One full suite takes about 63 s with no pytest-xdist sharding, and independent tasks rarely run in parallel in practice. The nine-worker trial was dropped (D-318).
23. **Load-only flakes halt runs as DRIFT.** A docs-only commit with no code change since 77ab523 halted: 4 UI tests failed under full-suite load (a `TargetClosedError` in a Playwright route callback) and passed 28/28 in isolation. An accepted flake also leaves readiness at "investigate". Re-run failures in isolation before a DRIFT halt and record the flake.
24. **Context budgets only warn.** Standing summary 8,572 bytes against 8,192; EM context 86 KB against 64 KB (v94).
25. **Model-call metadata lacks token usage and time to first token.** `llm-call.sh` meta records neither, so token counts were estimated from bytes.
26. **The assessment counts every refreeze as corrective**, including productive ones, which overstates failure.
27. **VM-to-host handoff requires `refs/heads/swbp-run`.** A workspace not started with `vm-sync start` has no supported path; the TPM re-bundled by hand and used `readiness.py import-vm`. Related to item 12.
28. **Refreeze rejects staging directories outside the repository** (for example `/tmp`).
29. **Contracts staging is hard to discover.** An unstaged `contracts.json` gives an empty inventory; the staged delta needs `erd_version` and `entry_points`, yet repeating an unchanged route is rejected as a no-op (D-136) (v64–v65, v94). Document the minimal staged contracts file and name the missing piece in the error.
30. **Unpinned tests go to the wrong task.** Without `test_mapping` pins the EM put all seven unit tests on the cache task (M1, M2.1), masking failures. Related to item 7.
31. **Closure repair can misorder tasks.** A `module_boundaries` consumer entry scheduled `sw.js` before a file it precaches existed (M2.2).

Not Blueprint defects, from the same review: `gh` missing on the host (CI health always inconclusive; it was the VM copy that could not ask, fixed by D-298) and GPG signing unavailable in one session.

**Status (2026-12-19):** fixed on `main` (PR #14, merge `98ffb86`): item 1 by D-261 (`28b9ee9`), item 4 by D-262 (`fccd2f7`; comma lists only, item 17 remains), item 5 by D-263 (`a1d76ee`; reading the live port from Vortex stays with D-243 on `feat/vortex-seat-identity`), item 9 by D-264 (`ed32829`; covers a repair re-plan with task state intact, not cancel plus rebuild-from-scratch, which is item 19). Also on `main` (PR #15, merge `4621788`): per-test repeat tracking across refreezes, task ids and spec versions, with escalation at 2/4/6 failed attempts per file (D-260), and repair notes verified to reach the coder's final prompt (D-259); provenance for mechanical plans (D-257). Already handled before this review: item 11's whole-run timeout and item 12 on the `vm-sync` path (item 27 stays open). Fixed in PR #17 (2026-12-22): item 19 by D-267, and item 23 by D-268 (a load-only failure of a mapped test is isolated, recorded and named, and still halts red for one operator re-run; accepting it automatically would relax acceptance). Fixed in PR #18 (merge `2af141c`, 2026-12-22): item 8 by D-269 (`37c71f0`) and the rules plus example in `docs/TPM-ROLE.md`; item 13 by D-271 (`62ed642`; names and counts only, a value bound to the wrong column still needs a test); item 15 by D-270 (`62ed642`); item 17 by D-270 (`62ed642`, and `4160ca2` for Task orders cut at a hyphen); item 18 by D-272 (`89a01df`; an undeclared correction already counted since D-266). Fixed in PR #19 (merge `d097894`, 2026-12-22): item 2 by D-276 (a warning and an early refusal, not replacement by default, which D-230 rules out), item 3 by D-275, items 7 and 30 by D-273, item 16 by D-277, item 31 by D-274. Fixed in PR #20 (merge `727ccf2`, 2026-12-22): item 11 by D-278, items 6 and 20 by D-279, item 21 by D-280. Fixed in PR #21 (2026-12-23): item 14 by D-281 (`dab73ae` — `scripts/failure_class.py`, wired into `orchestrate.sh`), item 25 by D-282 (`dab73ae`, `bff1a03` — token/latency telemetry in `scripts/llm-call.sh`, `prompt_ms` separated from explicit `ttft_ms`), item 26 by D-283 (`dab73ae` — refreeze kind classification in `scripts/metrics-report.py` + `Swbp-Refreeze-Kind` trailer in `scripts/refreeze.sh`), item 24 by D-284 (`f84c276` — `context-budget.py enforce` with `--dedupe` and priority-ordered remediation; opt-in in `orchestrate.sh`, a warning by default), item 29 by D-285 (`f84c276` — `examples/minimal-contracts-delta.json` + clearer `contracts-merge.py` errors), items 12, 27 and 28 by D-286 (`0896caf` — `scripts/vm_recover.py` reusing `vm_land.validate`, since removed by D-291 in favour of replaying the commits in an ordinary run; controlled external staging import in `scripts/refreeze.sh`). Item 10 is fixed in PR #22 by D-287. Item 22 stays off in production: the 2026-12-23 benchmark (branch `experiment/parallel-tests`) found two workers 48% faster, with 1 of 60 runs failing on an Everything swipe test that also fails with one worker. Fix that test first, then decide. When an item lands on `main`, mark it here with its decision number and merge commit.

## Parked (CEO decisions)

> Not queued. Each needs a CEO decision to un-park.

### T7 M2b — clean adoption cycle + T1 gate flip
**Status:** PARKED — CEO 2026-10-01 (security plan wrap-up, `tasks/CURRENT.md`): signed roles deferred as an accepted risk under the buggy-not-hostile threat model. Also gates central-builder done criterion 4 (`swbp-guard` flip). Was P1.
**Priority:** —
**Why:** M2a (D-184) shipped the machinery; the gate flip needs one live adoption run on a child (machine slot) so the gate first bites on the run that proves it.
**Rough size:** Small (one live run + flip)
**Depends on:** machine slot (LM Studio up + run window)
**Done already (2026-09-04):** key initialized on the operator machine (fingerprint 346C7C0F2D471E68576CF9166E87DD78A1461240, ed25519 sign-only, expires 2028-09-03, pinned); pub anchor committed in all three repos (`scripts/.provenance/pub.asc`); `docs/PROVENANCE.md` public tier shipped (blueprint `3c0e2d5`); real-key end-to-end proof passed (broker signs, verifier gate validates signature + evidence against the real pub bundle, malformed commit correctly flagged).
**Remaining:** one live orchestrate run on a child (broker trail signed, evidence committed, verifier report clean) → T1 gate flip in CI + pre-push (CI needs a committed public pin list — `scripts/.provenance/pinned-fingerprints` — the runner has no machine tier) → M2b close.

**Gate-flip acceptance criteria (four negative cases — the flip is BLOCKED until all four are green in the supported Linux setup with real fixture keys).** A successful signed run proves the happy path only; each of these is a confirmed bypass in the current verifier/orchestrator (read against `979076c`, 2026-09-04) that the flip would otherwise turn *on* without closing. Each criterion is a behavioral test the flipped `--gate` (and orchestrate) must satisfy. **Implementation status (2026-09-05):** ALL FOUR implemented + selftested on branch stack `prov-c1-unsigned-rejection` → `prov-c3-evidence-by-role` → `prov-c4-finalization-surfacing` → `prov-c2-durable-activation` (full control-plane suite 598 passed locally); brief at [`tasks/m2b-provenance-fixes-brief.md`](m2b-provenance-fixes-brief.md). Pending push + CI (ruff/mypy/coverage) round-trip, then the live child adoption run and the T1 flip.

1. **[DONE — C1]** **Unsigned commit is rejected once provenance is active.** Fixture: a signed broker commit (establishes the boundary), then an in-scope task commit carrying valid `Swbp-Role`/`Swbp-Model`/`Swbp-Run` trailers but *no* signature. `--gate` must exit nonzero and name the missing signature. *(Fixed: [check-provenance.py:249](../scripts/check-provenance.py:249) now appends an unsigned-commit failure after the activation boundary.)*

2. **[DONE — C2]** **Activation boundary is durable, not window-derived.** The in-scope boundary must not be recomputable away by narrowing the inspected range. *(Fixed: the verifier reads a durable anchor from `scripts/.provenance/activation` in the inspected tip's tree and scopes each commit by strict-descendant ancestry against it; a narrow window still gates descendants; a live-but-unanchored history and an unreachable anchor both fail explicit. New broker `activate [<commit>]` subcommand records the anchor, monotonic.)* Remaining flip-time piece (tracked with the T1 flip, not the criterion): wire the gate to the actual push/PR range rather than the dev-default `HEAD~50..HEAD`.

3. **[DONE — C3]** **Evidence is required by role, not optional.** An in-scope model-generated commit (`Swbp-Role` = coder|em, `Swbp-Run` ≠ n/a) with BOTH evidence-hash trailers removed must FAIL `--gate`. Human/tpm and bookkeeping (`pipeline`) commits are the explicit exemptions and must still pass. Broker side: when a model role declares a real capture, capture must fail closed if prompt/reply files are absent rather than silently skipping. *(Fixed: verifier role-gate at [check-provenance.py:285](../scripts/check-provenance.py:285) + `REQUIRED_EVIDENCE_ROLES`/`EVIDENCE_SCHEMA`; broker fail-closed + `Swbp-Evidence-Schema` at [git-provenance.sh:182](../scripts/git-provenance.sh:182).)* Also closed the `Swbp-Run: n/a` model-commit escape.

4. **[DONE — C4]** **Finalization failure surfaces; the run does not exit 0.** Fixture: force the `[success]` commit to fail at its site (e.g. a signing failure). Orchestrate must persist durable results (completion ledger, measurement, evidence), then report a distinct "validation passed; finalization failed" and exit NONZERO. *(Fixed: `finalize_success` in [orchestrate.sh](../scripts/orchestrate.sh) reorders persist → commit → teardown and exits 3 with the checkpoint kept on a failed [success] commit.)*

**Environment precondition:** the provenance suite was NOT green on the operator's macOS host on 2026-09-04 (12 fail / 3 pass, fixture-key generation unavailable). Re-verified 2026-09-05: fixture-key generation now works and the full control-plane suite is 593 passed on the macOS host — the earlier blocker was transient/environmental. A clean CI (Linux) run still gates the "verified" claim (ruff/mypy/coverage live only in CI).

**Flagged dependency (not one of the four, tracked with fault-attribution below):** the broker commits raw prompt/reply bytes in-tree ([git-provenance.sh:195-196](../scripts/git-provenance.sh:195)), while the endorsed fault-attribution design requires deterministic, fail-closed redaction ([design §](fault-attribution-provenance-design.md:102)). Settle the stored-byte/hash/redaction contract before broader adoption; it does not block the T1 flip but does block wider evidence capture.

### Fault-attribution provenance — durable post-ship trace
**Status:** PARKED with M2b (depends on it).
**Priority:** —
**Why:** D-185 extends T7's immutable authorship evidence into an honest, queryable bug→task→tier→model trace after ship, with revisable shared-causality adjudications rather than permanent blame.
**Rough size:** Medium (approximately 10–15 engineer-days hardened; 4–7 days for a milestone-only MVP)
**Depends on:** T7 M2b for the trusted signed layer; a concrete deterministic, fail-closed redaction policy
**Design:** `tasks/fault-attribution-provenance-design.md`

### Further model trials

Qwen4 remains both EM and coder by operator choice on 2026-12-13.
Testchat attachments ran with Qwen4 and Qwen3.8 27B 8-bit on separate
branches. TPM-directed repairs changed the briefs across attempts, so
the runs do not establish a general model ranking. No seat change or
further experiment is queued.

---

## Icebox (someday/maybe)

- Skipping the EM by default remains a separate policy decision. Keep the existing deterministic planning path and EM fallback.

---

## Completed

| Task | Completed | Notes |
|------|-----------|-------|
| D-254–256 Everything M2.1 findings | 2026-12-17 | Repair escalation, basic behavior coverage and EM brief context. Live impact remains to be measured. |
| D-252 ownership preview | 2026-12-13 | Earlier active pins count. Runtime-only families receive an advisory after collection. |
| D-251 critical mutations and product readiness | 2026-12-13 | Full verdict probes and strict product handoff with a protected app push check. |
| `pin-gate` no longer passes having checked nothing | 2026-12-09 | Given no files, `refreeze_delta.py pin-gate` derives the changed test files from the staging dir exactly as `refreeze.sh` does, and always prints how many test functions and files it checked. Selftests shown failing first. |
| D-134 pin gate reads the merged contracts | 2026-12-09 | `refreeze.sh` passes the merged contracts (or the standing file when nothing is staged) to the pin gate, so a modified test pinned only in the standing contracts is no longer reported unpinned. End-to-end selftest, both cases, shown failing first. |
| Two `## Test-to-file mapping` parsers | 2026-12-09 (closed) | Already fixed: `refreeze_delta._erd_pins` accepts both the one-line and two-line row shapes (masterlist, 2026-12-05). Backlog entry was stale. |
| Staged `contracts.files` dropping named files | 2026-12-09 (closed) | Already enforced at the freeze by D-179 (2026-09-03): the spec preflight rejects `no_edit_files`/`smoke_checks` (and D-235 `prototype_refs`) outside `files`, in `--diff` too. A duplicate check in `contracts-merge.py` was tried and dropped. |
| Onboarding preflight uses the D-209 seat check | 2026-12-06 | D-231: `new-project.sh` no longer probes the first loaded model with a 5-token call and refuses reasoning replies; it checks a model is loaded and runs `seat-check.sh` for every mapped seat (unmapped seats are reported, never claimed admitted). BLUEPRINT.md Step 0 now uses the same admission test. Selftests: reasoning reply not refused, mapped seats checked, refused seat creates nothing. |
| Stage F — retire the copy/link sync layer | 2026-10-09 | D-218: `link-template.sh`, `update-template.sh`, `check-drift.sh`, `manifest-drift-guard.sh`, `bootstrap.sh`, the `check-drift` workflow and every hosted/linked-child code path removed (~3,400 lines); apps run only through `swbp`; e2e simulation PASS on the stage-F commit; all three apps pass its manifest gate. |
| mlx-serve as a model server | 2026-09-29 | In use: the seated EM/coder (Flash Next) runs on mlx-serve under Vortex since Vortex v38. |
| Coder edit budget 20480 + file-first coder prompt | 2026-10-09 | D-217 (CEO directive: 20K+) and D-216 (attempt-1 tool-call habit: 0/6 → 6/6 edit blocks in reproduction). |
| T7 M2a — GPG-signed provenance: trust anchor, durable evidence, verifier | 2026-09-03 | D-184: broker signs with a dedicated passphrase-less Ed25519 sign-only key (`git-provenance.sh init\|active\|rotate\|revoke\|retire`, homedir `~/.swbp/provenance/gnupg`, pin + revocation lists, revocation beats pinning); `Swbp-Call-Id:` trailer correlates commit↔LLM-call meta sidecar; prompt/reply/meta committed in-tree at `.swbp-evidence/<run>/<entry>/` (5 MB fail-closed guard); `scripts/check-provenance.py` report mode (advisory, exit 0) + `--gate` (M2b) verifies signature/pin/revocation/hole/trailers/evidence-hash/tamper per in-scope commit; blueprint CI advisory job; 10 blind selftests (`selftest_provenance_m2.py`). Suite 583 passed + 1 skip (machine-tier, M2b). Gate flip stays CEO-gated behind one live adoption run (M2b, Up Next). |
| Born-linked seeding: new children are born in the linked state (#8 seed-path half) | 2026-09-03 | D-183 (`a87f014`): `new-project.sh --linked <name> [--from <blueprint>]` seeds the child-owned files as a sibling of the blueprint checkout and converts to the linked state in the same run (seed commit → two-step `[template-link]` → bootstrap). `BLUEPRINT.md`/`QUICKSTART.md` join the plane manifest (linked and governed); bootstrap's birth-SHA stamp no longer demotes a linked child's local-HEAD pin. Selftest `test_born_linked_seed` + a real smoke child verified: 82/82 plane paths correct (81 symlinks + the check-drift exception), gate green, blueprint untouched, zero copy-seeded residue. The doc-layer half of #8 fell out of the 2026-09-03 child dismantling (root docs became symlinks there). |
| Escalation-ladder validation: first organic end-to-end run | 2026-09-03 | **CEO call: validated.** The v115 run (testchat T8 build, 2026-09-02, plane `6132185`) exercised the full ladder organically on two tasks: T1/T3 each struck twice (`MAX_TASK_STRIKES=2`, 8 coder calls) → schema-valid `brief_wrong` diagnoses with `verdict`+`reason`+`revised_brief` (`.em-archive/2026-09-02_{012954,013427}_diagnosis`) → in-run brief revisions (prompt-diff proven: the rewritten brief fixed exactly the diagnosed BLE001/S110 defect) → `caps-exhausted` TPM bundles → batch halt → v116 brief-only refreeze (`641aa8d`) → v119 success (`aa3deea`); D-69 budget contained the total (≈7 min ≪ 1200 s). What the run exposed was brief defects (lint awareness, router-gate consistency), not machinery defects — the ladder caught, diagnosed, revised, and escalated exactly as designed. |
| Trim CLAUDE.md / split the heavy log out of the hot path | 2026-09-03 | D-181: the 67 KB LLM Correction Log (~80% of the file) moved verbatim to `docs/CORRECTION-LOG.md`; CLAUDE.md 84 KB → 17 KB. Three anchors preserve the guardrail: session-start doc list, the read-before-control-plane/gate/doc-layer-change instruction, and the Documentation Impact Sweep routing. |
| Immutable-plane update across a successful multi-task run: live proof | 2026-09-03 | Plane update `403dc9f` `[template-link 6132185a850e]` (testchat, 2026-09-02 01:20 — `6f51d63`→`6132185`, the T7 M1 `orchestrate.sh` fix) followed by a successful **8-task** run on the new plane: v119 `[success]` `aa3deea` (09:53, commit records `plane 6132185a850e`; T3 real coder work `119.T3.0.1`). Corroborated by the v121 8-task no-edit success (`c6d78fe`, `run-exit.log` rc=0 69 s) and by the v115 run's 8-coder-call ladder exercise on the same plane (the hardest run shape the new plane could face). |
| EM plan gate: give the EM a self-correction signal on carried-contract claims | 2026-08-30 | D-173: `--active-erd-context` closes with a machine-computed changed-contracts section (the same `delta_changed_contract_ids` union the ride-along gate enforces) + claim rule. Option (a) was already in place — the v14 archive proves the rejection names the ids; the ticket's "names no ids" clause was an inaccurate recollection and is superseded. Option (b) is the fix that shipped, rendered in `validate-plan.py` (the file's owner), not `contracts-delta.py`. B3's mechanical lane remains the best fix when its precondition holds. |
| Correction-log row: Perl `s{}{}` interpolation eats shell variables in generated code | 2026-08-23 | Added to CLAUDE.md: generator-level interpolation can erase intended shell variables before the shell ever sees them; use literal patching or explicitly escape and exercise generated invocations. |
| EM diagnosis taxonomy: represent transient/environmental failures | 2026-08-23 | D-169 adds a positive-evidence-only verdict. The shell preserves an operator-review record and halts; it never retries, re-probes, rewrites the plan, or escalates to TPM automatically. |
| EM diagnosis hardening: A/B denser diagnosis brief | 2026-08-23 | Three archived consults replayed through both variants: both fixed 2 schema-invalid replies; neither could honestly classify a transient failure. Dense candidate not shipped; evidence isolates the missing verdict taxonomy. |
| 6 plumbing fixes ported from testchat M1 (fd-0, enable_thinking, error body, think-strip, mkdir, loguru) | 2026-07-03 | Commits `b73c2b7`..`5f4a59e` |
| 3 structural gates: DAG-brief consistency, smoke_check executability, smoke_check→TPM tier | 2026-07-04 | `9b4e379` |
| AST-first node-id collection (D-51 revised) | 2026-07-05 | `83073f2` — fixes M3's 8/19 partial collection |
| Brief length gate (2000 chars, Rule 8) | 2026-07-05 | `459ff25` |
| Constraints-first EM briefs | 2026-07-05 | `cae402a` |
| Model profiles (`model-profiles.toml`, consulted by llm-call.sh) | 2026-07-05 | `3f5e397` — context 67K→8K/16K was the biggest EM quality lever |
| orchestrate pre-flight fails closed on missing hooksPath | 2026-07-05 | `8b92e09` — bootstrap.sh had silently never run on testchat |
| Correction-log entry: conductor compliance is never a safety mechanism | 2026-07-05 | `c0f4a38` |
| refreeze: ast.parse staged tests before the diff | 2026-07-05 | `3114eee` — M4's broken TPM test syntax now caught pre-approval |
| orchestrate: pre-flight clean-tree check | 2026-07-05 | `e4b5b7a` — dirty host tree no longer misattributed to the first tier |
| refreeze: REMOVED manifest for retiring test files | 2026-07-05 | `338f4a3` — removals are a first-class, human-approved part of the delta |
| validate-plan: regression bucket for carried-forward tests | 2026-07-05 | `c111442` — chosen semantics: plan-level `regression` array, accepted by the final full-suite pass; 24/24 selftests |
| Spec-drift policy decided | 2026-07-05 | D-54: test surface is binding, ERD prose is advisory; deviations must be reported, refreeze re-trues drifted prose. CEO delegated the call. |
| Linux Dev VM for zero-prompt agent operation | 2026-07-06 | `c7c78c4`..`68ba1da` — Lima VM provisioned (4 CPU/8 GiB, virtiofs, Podman native), D-55 parameterization, OSC 52 shims, conductors installed. Acceptance pending: first unattended orchestrate.sh run inside the VM. |
| D-57: carried-forward regression bucket computed by the shell | 2026-07-07 | `c92c06f` — testchat M6: EM failed twice transcribing 58 ids; ownership signal from import/route reachability; 33/33 selftests |
| Smoke-test budget for cold model starts (SMOKE_MAX_TIME, 240s) | 2026-07-07 | `9789c1e` — M6 false pre-flight failure on cold 122B EM |
| MAX_PLAN_REVISIONS default 2 | 2026-07-07 | `b380326` — validator feedback loop fixes plans on second emit |
| refreeze surfaces D-56 externals count at the approval gate | 2026-07-07 | `1705dfc` — testchat froze v8/v9 with externals undeclared; the capture gate had never fired |
| Browser oracle (D-58): frozen suite sees the frontend | 2026-07-08 | `568a8dd` — contracts.ui locked testids, chromium sandbox layer, determinism gate; spike `13dd6b5` measured +1.2GB image |
| D-59: coder edits existing files via anchored blocks | 2026-07-09 | `e5d17bf` + applier `0cd9c9b`/`55ea0ec` — full-file retype deleted 99/119 lines twice; 11/11 anchors in controlled re-runs |
| D-60: coder-capability sizing law into em.md/TPM-ROLE.md | 2026-07-09 | `b89f270` — M7 bundled three concerns per brief twice; knowledge lived in folklore |
| Audit fix: applier validates anchors against the ORIGINAL file | 2026-07-11 | `8834ec7` — multi-block replies could sneak an ambiguous anchor past the uniqueness check (reproduced) |
| Audit fix: D-58 UI gate page-receiver rule | 2026-07-11 | `cc19761` — `page.click("button")` froze unlocked DOM with no gate feedback (reproduced) |
| Audit fix: refreeze determinism gate catches aliased sleeps | 2026-07-11 | `2b3671a` — literal `time\.sleep` grep missed `import time as t` / bare `sleep(` |
| D-61: hash-bound `--approve` for update-template.sh | 2026-07-11 | D-42 pattern on the second protected-artifact class; retires the pty/expect workaround for conductor-driven pulls |
| D-77 flake branch selftest coverage (`drive-drift.sh`) | 2026-07-22 | `1930723` — 7 pytest cases pinning the 5 review-named behaviors; Rule 6 discharged for the budget-skip pin via stash-test; 100 → 107 selftests |

---

## Declined

- **Fast path: skip the coder when mapped tests already pass** — CEO decision 2026-07-13: dropped. Savings are minutes per ratify milestone; the pipeline's reliability comes from one path with no shortcuts, and the skip removes a per-task check (Rule 3 relaxation). Ratify milestones (D-63) simply eat the no-op coder calls.
