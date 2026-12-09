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

> Reconciled 2026-10-09: nothing in the blueprint is in flight. The items
> below ride the next real milestone (no clock) or are small.

### Confirm D-213..D-217 in a real milestone run
**Priority:** P2
**Why:** the coder-message layout (D-216) is proven by repeated trials, and the build-lane, rootdir, dependent-skip and budget fixes by rich-adoption v1 / selftests only; a Vortex or Testchat milestone that edits a large existing file is the first real check (first-attempt edit rate, `post_success_fixes`, catch ledger).
**Rough size:** rides the next milestone
**Depends on:** a feature to run (none queued in any app 2026-10-09) and the seated Flash Next server being up

### Silent-halt live-fire (moved from TODO.md §6)
**Priority:** P3
**Why:** a double coder failure should reach the caps-exhausted escalation end to end; observe and report on the next real orchestrate run that produces one.
**Rough size:** rides the next milestone
**Depends on:** a run that naturally hits it

### check-spec-delta: route/schema file pins still assume `src/`
**Priority:** P3
**Why:** D-120's pin check (`check-spec-delta.py`) requires `src/...py`; an adopted app with another layout (rich: `rich/`) that freezes routes or schemas would be refused. D-213 moved the type gate to the `.gate-paths` lane; this is the one remaining `src/` assumption in a gate.
**Rough size:** Small
**Depends on:** —

### Staged `contracts.json` `files` is a silent wholesale restatement
**Priority:** P2
**Why:** a staged freeze contract replaces `files` wholesale, so staging only the file a delta touches shrinks the milestone inventory and orphans the `no_edit_files` and `smoke_checks` entries that still name the dropped files — and `contracts-merge.py` accepts it quietly. Vortex v47 hit it: the defect surfaced only ~10 minutes later at `validate-plan.py` ("no_edit_files entries not in the ERD inventory", "smoke_checks key ... is not in contracts.files"), far from the staging mistake. Reject at the merge (a staged `files` that drops members named by `no_edit_files`/`smoke_checks`), or make the replacement explicit with a required `files_replace: true`.
**Rough size:** Small
**Depends on:** —

### `refreeze_delta.py pin-gate` reports green when given no files to check
**Priority:** P2
**Why:** the gate iterates the positional file list, so `pin-gate --old-root . --new-root <staging> --erd-delta ...` with no files exits 0 having examined nothing. `refreeze.sh` always passes the list, but a hand-run pre-check that omits it looks passing while the freeze later rejects the same delta — cost a v47 freeze cycle in vortex. Require the file list (or derive it from the staging dir) and print "0 test functions gated" on an empty one so a vacuous pass is visible.
**Rough size:** Small
**Depends on:** —

### Two parsers for `## Test-to-file mapping`, two accepted shapes
**Priority:** P2
**Why:** `refreeze_delta._erd_pins` needs the two-line row (`* \`node-id\`` then an indented `-> \`file\``), while `validate-plan._parse_mapping_pins` also accepts the single-line form. A delta written single-line passes the plan-side pre-check and then fails the freeze pin gate with "changed test function(s) carry no owning-file pin" — vortex v48 restage. Share one parser, or have both accept both shapes.
**Rough size:** Small
**Depends on:** —


### D-134 pin gate reads only the staged contracts' `test_mapping`
**Priority:** P3
**Why:** `refreeze.sh` passes `--test-mapping "$IN/contracts.json"` (the staged delta, line ~482), so a modified test whose pin lives only in the standing `contracts.json` (carried under D-136) is reported unpinned. It errs strict, never loose. Pass `$MERGED_CONTRACTS` (or `$APPROVED/contracts.json` when none are staged), as D-224's preview does. Found by the second review of vortex v49 (2026-12-04).
**Rough size:** Small
**Depends on:** —

### Widened tests as verdict-only in synthesis (deferred option b, vortex v49 review)
**Priority:** P3
**Why:** synthesis would need pins only for tests whose own function changed, and run infra-widened siblings in the verdict like D-188's dependents, so freeze and plan agree by construction. Needs the DELTA to record widened tests separately from changed ones; inferring it from missing pins would recreate testchat v99 (an unpinned NEW test silently dropped). Check against `milestone_scope_ids`' "the mapping NEVER trims" and D-140's runnable scope. D-224's preview covers the practical gap meanwhile.
**Rough size:** Medium
**Depends on:** a decision record

### Relabeled ids in a changed test file are recorded as retired (deferred option d)
**Priority:** P3
**Why:** D-124's relabel guard scopes retirements only for byte-identical files; vortex v49 recorded three `test_unsynthesizable_models_raise_with_a_reason[...]` cases as retired when AST fallback froze the bare family. False retirement only over-invalidates (conservative), but it also makes a delta non-planning-only (`validate-plan.py` ~2449), which turns a brief-only repair into an appending freeze. Do NOT suppress whenever the family survives: `[a],[b]` -> `[a]` is a real deletion an AST-fallback snapshot cannot rule out (both reviewers).
**Rough size:** Medium
**Depends on:** a way to know which cases survived (pytest collection at freeze)

### D-224 preview limits
**Priority:** P3
**Why:** the preview checks only THIS freeze's changed tests and reads pins from the staged ERD-DELTA plus contracts, not earlier ERD-DELTAs of the same milestone (possible false warning); ids come from static collection, so runtime-generated tests escape it. Revisit if either shows up in a run.
**Rough size:** Small
**Depends on:** a run that shows it
---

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

### Model trials (coder upgrade, EM skip)
**Status:** PARKED — CEO 2026-10-08: "we dont need to try new coder or EM local llms for now".
**Evidence so far:** 2026-10-09, rich v1 coder prompt, 6 trials each, same sampling: Qwen3.8-27B 8-bit (LM Studio, not seated) 6/6 full pass at 46–130 s/reply; seated Flash Next 5/6 at 2–9 s/reply. Too few trials to rank reliability; the speed gap is real.

---

## Icebox (someday/maybe)

- EM-tier collapse experiment: M1–M4 showed EM is strong at decomposition, weak at diagnosis — test whether a frontier TPM emitting the plan directly (skipping EM) changes outcomes.
- Coder model upgrade pass — see "Model trials" under Parked.

---

## Completed

| Task | Completed | Notes |
|------|-----------|-------|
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
