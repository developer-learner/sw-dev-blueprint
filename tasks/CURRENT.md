# CURRENT.md — Session Notes

> This is the human-facing status page, NOT the spec. The PRD, ERD, contracts
> and test suite live frozen in `scripts/.approved/` + `tests/` and change
> only via `scripts/refreeze.sh` (D-31). Update this file at the start and end
> of every working session; halt notes (Rule 4) land here.
>
> **Scope:** this file is *status* — what is active or halted now. The
> prioritized queue of not-yet-started work is `BACKLOG.md` (`TODO.md` is
> retired). Don't grow a second queue here.

---

## Active Feature

The blueprint is a template repository — it ships no product features of its
own. "Active work" here means changes to the template itself, tracked in the
notes below and in `docs/DECISIONS.md`. The per-project instance of this file
(in a derived repo like testchat) tracks that project's milestone instead,
using the fields below:

**2026-12-25, UI flows are proved, not tried.** Branch `feat/ui-tests-required`
(D-300). A freeze refuses a control without a browser test, and `swbp iphone-check`
runs an app's browser tests as an iPhone. Checked on Everything (451 pass) and by
replaying 389 past freezes; not yet by a live milestone.

**2026-12-25, two build safeguards.** Merged in PR #27.
A red CI is now asked about on the Mac, before a VM run and before each build
(D-298). A model server or container fault stops the build instead of costing a
coder attempt (D-299). Verified by the selftests and simulated milestones, not
by a live app milestone.

**2026-12-24, milestone speed trial.** Merged in PR #25 (D-293 to D-296) and PR
#26 (D-297, model usage): warnings at the freeze for files no test covers, reuse of the recorded
full test run, nine-worker comparisons beside finished milestones, and timing
from request to acceptance. Pending: five Everything features with it, one of
them large; none has started. Comparisons run on the separate benchmark VM; dev-vm keeps its size for now. Not
in scope: one command from freeze to landing, and overlapping the final tests
with the coder.

**2026-12-24, audit corrections.** Merged in PR #23 (`7cfe5ca`). It holds D-288 to
D-292: corrections frozen mid-build, a record of every run, authorship in the
reports, a JavaScript check, and removal of the VM recovery tool, and a
type-check cache that follows the app's folders. Verified by the full selftest
suite and simulated milestones in the dev VM with the real container, not by a
live app milestone. Milestone acceleration is separate work and not included.

**2026-12-23, diagnostics, recovery and dashboard.** PR #21 holds D-281 to D-286
and closes P2 items 12, 14 and 24 to 29. PR #22 (`3aa99ae`) holds D-287 and
closes item 10. Verified by the full selftest suite and simulated milestones in
the dev VM, not by a live app milestone. Item 22 was benchmarked on
`experiment/parallel-tests`: two workers are 48% faster, and one Everything
swipe test still fails now and then, with one worker too. Production stays on
one worker.

**2026-12-22, efficiency.** Merged in PR #20 (`727ccf2`). D-278 to
D-280 close P2 items 6, 11, 20 and 21: accepted files share one recheck run, a
hung test is stopped and named, and readiness asks for a full run only when one
is needed. A simulated ten-file correction fell from 30.6 s to 15.5 s. Verified
by the full selftest suite and simulated milestones in the dev VM, not by a live
app milestone. Model trials stay parked.

**2026-12-22, build correctness.** Merged in PR #19 (`d097894`). D-273 to D-277 close P2 items 2, 3, 7, 16, 30 and 31: the plan that is
built keeps the owners, order and wording the TPM froze. Verified by the full
selftest suite, archived freezes replayed old against new, and simulated
milestones in the dev VM, not by a live app milestone.

**2026-12-22, pre-build validation.** Merged in PR #18 (`2af141c`). D-269 to D-272 close P2 items 8, 13, 15, 17 and 18. Refreeze
reports every problem in one pass and rejects instructions a build would
ignore. Verified by the full selftest suite, 386 archived freezes and simulated
milestones in the dev VM, not by a live app milestone. An app gets this at its
next milestone, when its builder pin moves.

**2026-12-22.** PR #17 (`fix/reliability-p1`) holds D-265 to D-268: milestone
detection, delivery of corrected instructions, rebuilds after a cancel and
load-only failures. It closes the last P1 backlog items (19 and 23).
Verified by the full selftest suite and by simulated milestones in the
dev VM (build, merge, second milestone, cancel, repair freeze, rebuild), not by
a live app milestone. Update the VM's Blueprint checkout after each merge;
it had stayed at PR #12. Vortex's leftover checkpoint then archives itself at its
next freeze.
Two older branches are not on main: `feat/vortex-seat-identity` (D-243) and
`fix/verification-gaps`, whose D-244 to D-248 landed separately in PR #8.

**2026-12-19.** D-261–264 (Everything M3.4–M3.5 P1 findings) merged in
PR #14, D-259 and D-260 in PR #15. Everything milestones have run on that
version since. Active app runs keep their recorded revision (D-258).

**2026-12-17.** D-254–258 merged in PR #12, including automatic plan
attribution and milestone adoption. Merge Blueprint branches with their
history intact so apps can verify ancestry.

**2026-12-17.** Everything M2.1 review (merged in PR #12). D-254 through
D-256 cover cross-spec retries, baseline tests and repeat EM diagnosis. Qwen4 retains both roles. Verify on the next live
repair before treating the operational improvement as measured.

**2026-12-13.** D-250 merged in PR #10 at 38ffa15. D-251 and D-252
merged in PR #11. Existing apps retain their builder pins. Qwen4
remains in both seats. See docs/TESTING.md for the strict handoff command.

**Earlier on 2026-12-13.** D-249 merged in PR #9 at 82d0fbf. Qwen4 remains EM and
coder. Testchat attachments closed the outstanding live observation requests.
D-250 (merged in PR #10) addresses the repair failures reproduced from both archived freezes. Verification uses isolated copies of
the plans. No app adoption or fresh model run is required for this check.

### Earlier verification notes

**Local verification branch (2026-12-12, through 559a555).** D-244 through
D-246 cover pre-implementation evidence, task output identity and regression
selection. D-247 separates engineering success from product readiness. D-248
extends the optional TPM module design with persistent compatibility promises
and producer and consumer checks. The pinned launcher in a temporary repo
reported incomplete, ready and stale as host evidence and source changed.

The clean clone passed 970 of 1,004 checks. All 24 additions since 71cc74a
passed. The same 34 checks were blocked at both revisions by local networking,
signing and process inspection restrictions. Manifest, lint and documentation
checks passed. Local worktree only. No app pin changed or live milestone ran.

**Release status (2026-12-12).** PRs #4 and #5 merged. The local branch
`fix/configured-source-pins` contains the PR #6 export-reader fix, configured
source-folder support, shared-setup verdict coverage (D-239), and verification
of individual test retirements (D-240). Both December 6 proposals are archived.
No app milestone is scheduled.

**Local follow-up (2026-12-12, through c73248a).** Regression selection now
covers relative imports, configured roots and indirect browser fixtures.
Module checks cover Python bindings, local JavaScript star exports and
restored or no-edit modules. D-241 below supersedes the earlier wildcard warning.
All 46 focused checks passed. The restricted full run passed 918 of 943.
All 25 failures also reproduced at babafe2 in the same environment. No new
failures were observed. The original missed regression now fails on the
broken example and passes after repair. No live app or remote CI run.

**D-241 and D-242 follow-up.** Missing promised exports now trigger repair
even with an unresolved wildcard. All 47 focused tests passed. The conductor
checks the full suite before offering product acceptance. App work remains
parked until the CEO names a product. No live app was run.

**Prior verification (babafe2).** The operator ran the full suite on the Mac on December 12.
All 934 checks passed in 165.02 seconds. Plan and unsigned metadata tests now
use isolated signing directories. The restricted runner still failed 25 checks
that require local networking, signing or process inspection. Python lint,
shell checks and manifest verification passed. Git records a push through
`5e4582e`. Publication of the test isolation change and CI confirmation remain
pending. The three observations in `tasks/BACKLOG.md` await a real milestone.

**Frozen spec version:** n/a — the template's own files mutate via its normal
commits, not `refreeze.sh` (children's specs still freeze there)

- 2026-12-09: **D-238 — architecture first (PR #6), CEO-approved.** For an
      app that opts in via `contracts.modules`: the TPM designs modules in the
      standing ERD and the CEO approves the shape before the first freeze;
      each module's exports are frozen and `module_gate` fails a coder task
      whose file misses one, before its tests. D-60 sizing unchanged. Next:
      a pilot on one new small UI app (CEO names the app and TPM seat, D-139),
      compared with Everything M2.
- 2026-12-09: **Smoke-check evidence; two freeze-gate fixes (PR #5).**
      `765cf77` (on #4): a failed smoke check now hands the coder retry and
      the EM what the check printed, not just the command. `e5867e4` (#5):
      the D-134 pin gate reads the merged contracts (or the standing file; D-134 amended, CEO-approved 2026-12-09)
      so a modified test pinned only in standing contracts is no longer
      reported unpinned; `refreeze_delta.py pin-gate` given no files derives
      them from staging and always prints how much it checked. Backlog
      reconciled: the two-parser entry was already fixed (2026-12-05) and
      the staged-`files` entry is already enforced by D-179. 903 selftests.
- 2026-12-06: **D-228..D-237 — Everything M2 (v24–v28) review, PR #4.**
      Everything (masterlist), a three-screen web app, was the first
      builder-targeted UI app; its M2 build exposed seam failures between
      files, a coder that never saw the approved prototype, and ~40 freezes
      mostly for spec/pin repairs. Shipped: test_mapping and smoke_checks
      merge by key (D-228), per-task acceptance stops a red run early
      (D-229), briefs can replace earlier briefs (D-230), seat-check
      onboarding (D-231), a coder retry needs new evidence (D-232), named
      required tests in re-plan prompts (D-233), the EM can fix an earlier
      brief without a refreeze (D-234), the prototype as a frozen artifact
      the coder sees (D-235), dependency interfaces and keep-lists in the
      coder prompt (D-236), a live CEO dashboard per app (D-237), plus
      TPM pack/unpack/view fixes. The CEO signed off D-228..D-233.
- 2026-12-05: **D-226 + D-227.** The first milestone's delta baseline is v0;
      a plan-budget halt sets the rejected plan aside. CEO approved.
- 2026-12-04: **D-223..D-225 — vortex v49/v50 freeze-vs-plan review.**
      Verdict coverage matches a bare frozen node-id by family (D-223,
      narrowed); plan synthesis resolves ownership by family (D-225); an
      advisory freeze-time synthesis ownership preview (D-224). Four
      follow-ups went to the backlog.
- 2026-12-02: **D-222 — the builder owns the sandbox recipe.** No app-side
      sandbox files, no CI image build, no scheduled runs (supersedes D-123).
- 2026-10-11: **D-221.** Verdict failure detail keeps the failed assertion
      (start + end, middle elided); TPM pre-freeze tally of tests vs the ERD.
- 2026-10-09: **D-219 + D-220 — flake acceptance.** Accepting a flake needs a
      green same-order re-run of the verdict scope, and such a run lands
      labelled WITH ACCEPTED FLAKE, never a plain `[success]`.

- 2026-10-09: **D-217 + D-218 — coder budget 20480; stage F (sync layer retired).**
      Edit-mode coder budget defaults to 20480 (CEO standing directive). The
      copy/link era's scripts, workflow and every hosted/linked-child path
      are removed — apps run only through `swbp` from their `.swbp` pin.
      e2e simulation PASS on the stage-F commit; Vortex, Testchat and
      rich-adoption all pass its manifest gate. Backlog reconciled: M2b and
      fault attribution parked (CEO 2026-10-01), TODO.md retired.
- 2026-10-08: **D-213..D-216 + rich-adoption v1.** First adopted-app milestone
      landed (`[success] spec v1`, 968 passed, legacy 956/25/0); fixed the
      build-lane type gate, repo-relative node-ids, first-freeze rollback,
      dependent platform skips, and the coder's attempt-1 tool-call habit.
- 2026-10-08: **D-211 + D-212 — intervention metrics; existing-suite regression evidence.**
      metrics.tsv now counts hand edits during a milestone and hand fixes
      after a declared success (from the commit role trailers). At success,
      an adopted project's pinned existing suite runs once, report-only,
      and new failures are named in Results. Rich: 956/25/0 reproduced; a
      planted bug showed 30 regressions. Real-run value still to be seen.
- 2026-10-08: **D-209 + D-210 — seat admission test; evidence-driven repair loop.**
      Rule 1 is now `scripts/seat-check.sh` (complete artifact in content,
      reasoning models allowed when they pass); test retirement needs
      positive evidence, not silence. Repair loop: a retry that cuts the
      failing tests earns one more attempt (cap 4 per brief), a repeat with
      no change goes to the EM, failure details point at the coder's own
      lines. Proven in unit tests (7/7 mutants) and live in the e2e
      simulation. Real-model value still to be measured.
- 2026-10-08: **D-208 — full milestone simulated end to end; pending gates proven.**
      `scripts/selftest/e2e-sim.sh` ran a scripted-model milestone through
      the real pipeline in the VM: E2E PASS (catches came home, spec report
      reached the EM). It found two defects, now fixed: ruff 0.16's 413
      default rules silently changed both lint gates for projects without a
      ruff config (testchat, rich-adoption), and the bundled example spec
      could no longer be frozen. All six pending gates mutation-proven.
- 2026-10-08: **D-207 — prove the checks; coder can report a bad spec.**
      Run-time gates now record catches in `.catch-ledger.json` (vm-sync
      brings them home, including from discarded runs); gate-tiering lists
      them. The coder's `=== SPEC PROBLEM ===` reply skips the retry and
      goes straight to the EM. Next: ~10 milestones of data, then
      `python3 scripts/gate-tiering.py` per app to decide what to demote.
- 2026-10-07: **D-206 — security plan gaps closed.** VM provisioning pinned
      and verified (dated image + digest, NodeSource key fingerprint, no
      `curl | bash`, pinned Claude Code and OpenCode with checksum).
      D-190/D-191 mutation-checked; three holes found and covered by new
      tests (coder pre-check before any model call, unparseable graph file,
      guard vs a regenerated frozen manifest). 69 Playwright tests passed
      under the pids cap (peak 99/1024). LM Studio appears to stop
      generating on disconnect (weak signal; seat server not probed).
- 2026-10-06: **D-205 — copy-in / copy-out: the dev VM writes no host project.**
      The VM's only mount is the blueprint, read-only; projects go in with
      `scripts/vm-sync start` (committed HEAD only, onto the VM's disk) and
      come back only via `scripts/vm-sync land`, which `scripts/vm_land.py`
      checks before the host changes. 29 selftests, every check
      mutation-killed; proven live through the Lima VM (round trip, refused
      symlink, interrupted landing with the host untouched, resume after
      restart, `swbp tpm-view` against a VM-disk vortex clone). The live VM
      was reconfigured and its leftover empty mountpoint dirs removed.
      Workflow change for VM work: start a run, work in the printed VM path,
      land from the Mac.
- 2026-10-01: **Security plan, remaining items landed (D-195..D-202), branch `secplan-4-15`.**
      Each with a test shown failing before the fix. D-195 mypy cache
      fingerprint really hashes the sandbox helper. D-196 the dev VM mounts
      four projects, not all of `~/dev` (repo file only; the live VM still
      needs recreating). D-197 cancelling a parallel coder call kills the
      whole call tree (orphans held a model slot up to 30 min). D-198 the
      template updater refuses while unrelated changes are staged. D-199
      the updater survives large new files (SIGPIPE exit 141) and syncs
      exec-bit changes; the "hidden tail not hashed" premise was tested and
      wrong (the manifest hash already binds it). D-200 the updater refuses
      unsafe destinations — a symlinked dir in the child let it write
      outside the repo. D-201 plane snapshots publish by atomic rename and
      app hooks are shims in `.git` that refuse when the snapshot is purged
      (before: concurrent launchers deleted each other's snapshot, and a
      purged cache left commits with no hooks). D-202 every plane helper
      path is quoted. VM pids-cap runtime check added, not yet run in the
      VM. T7 and T10 were coded by the local coder (Splash fan-out) and
      reviewed; the rest written directly (ad hoc rule). Suite 706 green.
      Finished the same week: shellcheck in CI (D-203), Containerfile tool
      pins (D-204, built in the VM), live VM narrowed to four mounts (probed:
      other projects invisible/unwritable), VM sandbox verifier 12/12 incl.
      pids cap — published at `43c4b3d`, CI green. All 32 shellcheck
      warnings triaged: none is a bug (21 test-driver globals read by
      extracted functions, 1 placeholder in `pre-push`, 1 dead `build_dir`
      parse in orchestrate.sh, the rest reviewed in D-203). Deferred by
      decision: signed roles, test-oracle isolation (copy-in/copy-out landed
      as D-205).
- 2026-10-01: **D-194 — template updates auto-apply again; wrong `--approve` refuses everywhere.**
      The CEO ruled that a business owner is never asked to approve a
      technical diff, so D-193's stop-by-default is reversed: the pull
      applies automatically (D-96), `--require-approval` is the opt-in stop,
      `--auto` is a compatibility no-op. A supplied `--approve` hash is now
      verified before any mutation in every branch — the ref-advance-only
      branch used to run ahead of the gate and committed on a wrong hash
      (fail-before demonstrated). D-193's Template-Diff-SHA trailer stays.
- 2026-10-01: **Security plan item 6 implemented (D-193), worktree `secplan-4-15`.**
      D-193 made template updates stop for approval by default (the diff +
      claims + DIFF-SHA printed, nothing applied) with the D-96 auto-apply
      behind `--auto`; superseded the same day by D-194. Every [template-update ...] commit records a
      Template-Diff-SHA: trailer (new SWBP_EXTRA_TRAILERS hook in
      swbp_commit). Validation: 682 control-plane selftests passed (680 +
      2 new); fail-before demonstrated (default auto-applied, no trailer).
- 2026-10-01: **Security plan item 5 (partial) implemented (D-192), worktree `secplan-4-15`.**
      App guard now inspects merge-introduced diffs (a merge's first-parent
      diff, authorized by the brokered origin commits in the merged line)
      and ratchets enforcement: once a range was under guard=enforce, a
      hand downgrade cannot demote the check that catches it. The
      authenticated-role half (M2b provenance gate flip) remains a CEO
      decision; until then the guard's claim is bounded to
      "broker-commit required" and says so in its docstring.
      Validation: 680 control-plane selftests passed (677 + 3 new guard
      tests); fail-before demonstrated for both the merge hole and the
      downgrade hole.
- 2026-10-01: **Security plan item 4 implemented (D-191), worktree `secplan-4-15` (branched from main @ D-190).**
      Dependent verdict coverage now follows the transitive import graph (two-hop
      dependencies, `__init__` chains) and modified conftest.py directory subtrees.
      The old fail-open `|| true` is gone: a missing or unparseable input makes
      `--dependent-ids` exit 1 and the verdict block runs the full frozen suite.
      Validation: 677 control-plane selftests passed (670 baseline + 7 new);
      fail-before/passing-after demonstrated for all six new failure modes.
      Items 5–15 continue in this worktree; the main tree stays free for the
      dev-VM run.
- 2026-09-30: **Security plan items 1–3 + 11 landed (D-189/D-190), committed 2026-10-01 as three commits (item 11 sandbox; items 1+2; item 3).**
      Host cache access refuses symlinks; test verdicts cross-check runner status,
      report consistency, and exact frozen coverage; plan/create/edit paths enforce
      source containment through actual filesystem writes. Sandbox hardening (item 11) is its own
      commit; its pids cap still needs one live check in the dev VM. Hostile in-process pytest can
      still forge both a report and its exit status; oracle isolation remains future
      work. Guard authority and template approval are separate outstanding items.
      Validation: 670 control-plane selftests passed; scripts lint, shell syntax,
      manifest, and documentation checks passed. No live VM milestone was run.
- 2026-09-22: **D-186 central builder approved; stage A landed.** Entry
      scripts (orchestrate, refreeze, tpm-pack/agent/view, em-bench) resolve
      plane files from the plane root, app files from cwd. Side fix:
      orchestrate read EM/coder prompts and schemas through the app's
      symlinks (the live blueprint checkout) instead of the pinned D-168
      snapshot — now read from the snapshot. No new plane files (children's
      drift checks unaffected). Suite 604 green (CI green).
      **Stage B landed same day:** `scripts/swbp <cmd> --app <path>` —
      builder-only launcher (not in `.manifest-template`); snapshots the
      app's pinned ref (D-168 cache layout), refuses refs predating it and
      mid-milestone ref changes; `.swbp`-marked apps skip hosted-plane checks
      in phase-gate/orchestrate while the frozen spec stays fail-closed;
      hooks via untracked `core.hooksPath`. Suite 609 green. Orchestrate
      end-to-end via `swbp` is unproven until stage D (VM live run). **Stage C landed:**
      `check-app-guard.py` (builder-only, report-first; tests/ + frozen spec
      need Swbp-Role: tpm, adaptations need any broker commit), `swbp guard`,
      `swbp commit` (a person's change via the broker), pre-push app mode
      (frozen spec + guard + static ruff/mypy — never the app's tests on the
      host, D-114), `app-template/.github/workflows/swbp-guard.yml`. Suite
      612 green.
      **2026-09-23 — D/E:** vortex migrated and pushed (CI + guard green
      with no builder files); rich-adoption migrated locally (branch
      `adoption`); `new-project.sh --targeted` added. Testchat skipped
      (another session's unfinished work). Pending: vortex live milestone
      via `swbp orchestrate`, testchat cleanup + migration, rich-adoption
      spec fix (D-179), then stage F. Details:
      `tasks/central-builder-design.md` § Progress. Design: `tasks/central-builder-design.md`.
- 2026-09-01: **T7 M1 landed (D-174) + T7 M2 designed (D-176) + T11 Phase 0 done (D-175).** CEO ruling of the day: Option 3 approved as staged (M1 now, M2 after the three prerequisites), Rich approved for Phase 0, T6 untouched. M1: trusted commit broker at every pipeline commit site, author/committer separation, `Swbp-*` trailers, provider-returned model preference, run-id, coder-prompt byte-capture; suite 548 green; published `1b455f0` + bootstrap fix `1684e0b`. M2 design (no code yet, awaiting go): out-of-band pinned-fingerprint trust anchor, atomic durable evidence under `.swbp-evidence/<run-id>/`, attestation semantics stated for the record, verifier report-first → T1 after one clean cycle — `tasks/T7-m2-design.md`. T11 Phase 0: rich-adoption born — rich 15.0.0 pinned at `v15.0.0`/`6ac483cb`, baseline 956/25/0 with lockfile deps (pygments 2.21.0 breaks 8 legacy tests → lockfile is the dependency authority), 73-file legacy pin, plane LINKED at `1684e0b` (run #2 born on the broker plane; first child commit `0127c3bf` carries the full trailer set), pre-spec tunnel state recorded, child verification green. **v1 spec
      drafted (Phase 1 prep):** M1 = `Table.add_rows` +
      `Table.from_rows` (purely additive, delegates to `add_row` cell
      semantics), 12-test frozen suite with deterministic rendered-
      output contracts; refreeze --diff all preflights green (v0→v1);
      tests fail cleanly against unmodified code (target state);
      legacy 956-test suite stays a pinned snapshot, not carried into
      the frozen gate (D-165). Freeze + live run await the Linux dev VM
      slot (orchestrate hard-dies on Darwin, D-152).
- 2026-09-01 (later): **Fleet pin adoption (D-177).** The Track A
      reconcile (manifest-only re-hash) had left both legacy children
      check-drift RED (`MISSING_IN_CHILD: scripts/git-provenance.sh` —
      union semantics: template@HEAD lists the file, children lacked
      it) with pre-broker pins (Vortex `ec81667`, Testchat `9a5ac32`).
      CEO delegated the pin decision to Track C; **adopted now at
      `6f51d63`** — "defer" was not a stable option (pre-broker pins
      can't be drift-green while the shared checkout is post-M1).
      `link-template.sh --ref 6f51d63` on both: Vortex `b7fb2c2`,
      Testchat `f08ad6e` (both `[template-link 6f51d6313669]` with the
      full `Swbp-*` trailer set); pins advanced, check-drift green on
      both, trees clean. **Fleet state: all three children on the
      D-174 broker plane** (Vortex `6f51d63`, Testchat `6f51d63`,
      rich-adoption `1684e0b` — advances at its Phase 1 run time).
- 2026-09-01 (later): **T8 Testchat v115 spec drafted + staged (offline; build not started).** The delegated next serialized item: recut Testchat's router seams from the single hardcoded `ROUTER_MODEL_ID` (v107 assumption) onto Vortex v26's full dynamic ready set. Staged in testchat `scripts/.approved/incoming/` (durable copy `tasks/T8-v115-spec-draft/`, pushed `ed9ffe0`): PRD delta AC-175..AC-181 (AC-175..178 supersede AC-170..173; AC-179 = mid-flight 404-race not-ready message, exact string; AC-181 = constant retirement), ERD-DELTA v115 (changed files `src/services/models.py` + `src/api/chat.py`, `src/api/models.py` acceptance-only; 7 new/renamed test families pinned in the delta's mapping section — not frozen node-ids yet), contracts delta (`erd_version` 115, `test_mapping` = standing 20 minus the 2 retired v107 422-rejection pins), 20-test oracle (pytest-httpserver simulates Vortex; S6-safe local-def mocks). All `refreeze.sh --diff` preflights green (DIFF-SHA `d9dab64d`); oracle vs unmodified code **8 failed / 12 passed** — the 8 are exactly the new-behavior pins. Run sequence when the window opens (Linux dev VM, one-live-run-at-a-time): `refreeze.sh` (D-121 auto-apply) → `orchestrate.sh`. Gates learned: `contracts.files` must cover every `test_mapping` target (not just changed files); S5's AC-span extraction reaches from an AC's first mention to the next AC/`##` heading, so design prose with state verbs inside a span trips the post-condition rule.
      Vortex's next live run = the broker's second live validation.

- 2026-08-23: **D-169 implemented.** Diagnosis now has an explicit,
  positive-evidence-only `transient_or_environmental` verdict. It writes a
  preserved operator-review record and halts with no automatic retry,
  re-probe, plan mutation, or TPM escalation; only an explicit operator rerun
  re-enters the bounded task path. The change closes the taxonomy gap isolated
  by the diagnosis A/B rather than shipping the denser prompt candidate.

- 2026-08-15: Adversarial review of both repos (2026-07-01 REVIEW.md follow-up)
  produced two must-fix defects, now landed as code: **D-150** — failed B3
  plan synthesis no longer clobbers `tasks/plan.json` (temp file + mv, reason
  readable again); **D-151** — `refreeze.sh` is now transactional (git-identity
  preflight, clean-lane guard on tests/ + scripts/.approved/, HEAD rollback +
  unstage on a failed freeze commit). Both carry ledger entries. Second batch
  landed same day: **D-152** — refreeze fails fast on stock macOS (dies
  immediately without sha256sum, loud warning with coreutils — the host-run
  fixture suite stays green), and **D-153** — placeholder gate hardened
  (lowercase-led + Type-1 uppercase-class tokens caught, markdown links filtered,
  verbatim-record exceptions documented) + doc sweep (QUICKSTART Step 5
  rewritten to the D-121 auto-apply reality, .env.example dead LM
  Studio/ANTHROPIC config removed, plan.schema tests-description reworded to
  the D-119/D-130 omit rule, live docs verified to carry no dead manifest
names). Open queue: third batch landed same day as **D-154** (fail-open
  pass: `curl -f` on the LLM preflight, `gh auth status` named in CI health,
  `[plan]`/`[task]` commits no longer swallow real failures — status-guarded,
  D-151 class), **D-155** (INV-1 cross-check scans disk for pytest-collectible
  files — the gitignore blind spot is closed), **D-156** (mypy pinned
  `==2.3.1` in the Containerfile — the mypy-green cache can no longer go
  stale). Fourth batch landed same day: **D-157** (LOW batch — coder
  `=== FILE:` extraction greedy (no more first-marker truncation), llm-call
  fence-strip prose-tolerant + count-guarded, mkdir-lock pid-window fail-closed,
  `$REMOVED_FILES` loops line-based with the house empty guard (space-in-path
  word-split was a wrong-path deletion), new-project.sh `LLM_HOST` override;
  the review's "remove docs/.pm-last-review" was REFUTED — it is Rule 1's
  backstop, valid ancestor, PM-owned, kept). Remaining closed same day:
  **D-158** — `scripts/.manifest-template` now covers the full script
  inventory (bootstrap.sh + new-project.sh added — they were the only two
  control-plane scripts the drift gate could not see; 64 entries after
  regen); ledger back-port executed (testchat now mirrors D-1..D-157
  verbatim, padded `comm` clean, testchat-local renumbered to D-158);
  same-LLM TPM mode already documented (D-139 language in TPM-ROLE.md,
  both repos). Testchat: input bounds + same-origin gate on bodyless POST
  routes + stale refreeze-pending.diff removed (D-159), script paths
  env-ified (testchat D-158, committed `a42076a`). Re-verification of the
  whole remediation: every valid HIGH/MEDIUM finding confirmed fixed in
  code; one substantive miss found and closed — **README file tree** now
  lists all 11 docs/ files (D-159), and the D-153 placeholder gate was
  independently confirmed live (BLUEPRINT.md Step 7, real and consistent;
  template-repo hits are Step-6 skeleton rows + the two documented
  exceptions). Mechanized same day (Rule 3 ruling): **D-160** — bootstrap
  arms `.placeholder-gate`; `phase-gate manifest` enforces Step 7 at the
  commit door (exemptions: records/archives/runtime — project-trail,
  .em-archive, .pipeline-state, .measurement, .tpm, .venv*, .cache, data,
  HANDOFF-*, CURRENT/BACKLOG, DECISIONS, BLUEPRINT, date-led rows, `](`
  links); armed and proven on testchat — planted token → GATE FAIL, and
  arming surfaced two real residual template rows in child docs, now
  de-bracketed (TESTING.md flake-table example, ESCALATION.md `[refreeze
  vN]` prose). **D-161**: oracle-strength gap recorded as open — the
  frozen suite's discrimination is unverified (D-75 continuation: per-run
  mutation still rejected; freeze-cadence one-shot report-only pass named
  as the shape of any fix; Rule 5 "ground truth" wording corrected in the
  same batch — BLUEPRINT.md, CLAUDE.md, and new-project.sh's child
  CLAUDE.md template now say "binding automated completion evidence";
  REVIEW.md and historical entries untouched). **D-162/D-163/D-164**
  (same-day batch, record-only — no code changed): TPM read wall
  recorded as requiring a materialized view (a settings allowlist is not
  a boundary); comparative eval deferred until independent oracle
  authorship exists; multi-file transactional task groups sequenced
  behind measured oracle strength. Rule 5's D-44 acceptance sentence was
  already present in `BLUEPRINT.md` and `docs/CEO-PLAYBOOK.md`; the earlier
  "still pending" note was stale and is reconciled here. **D-162 implemented**
  (same day): the materialized TPM
  view shipped — `scripts/tpm-view.sh` builds `.tpm/view/` (spec +
  frozen tests + sanitized escalations, outbox symlinked to
  `.tpm/outbox`), `tpm-agent.sh --view` roots the agent there with
  `tpm-view-settings.json`; src/ physically absent; three selftests
  (454 total).

---

## Escalations In Flight

> Orchestrator exit 2 means a batch is waiting in
> `.pipeline-state/escalations/BATCH.md`. Track its round-trip here.

- [ ] Batch carried to the TPM chat: [DATE or n/a]
- [ ] TPM delta staged under `scripts/.approved/incoming/`: [DATE or n/a]
- [ ] Re-frozen as v[N] and orchestrator re-run: [DATE or n/a]

---

## Notes / Context

> Halt-and-notify notes (Rule 4) go here: what stopped, why, what decision is
> needed. Also temporary context for this session that isn't worth a
> DECISIONS.md entry.

- **2026-09-01 (Track C session)**: CEO-gated decision notes prepared —
  `tasks/T7-provenance-decision.md` (Git provenance: trusted commit broker
  design, options 1–3, recommendation full-staged M1/M2, blind-test plan)
  and `tasks/T11-oss-subject-decision.md` (OSS adoption subject #2: five
  PyPI-verified candidates, recommendation Rich, program shape Phase 0–2).
  T6 (organic ladder observation) status recorded in `tasks/TODO.md` §7 —
  no new organic run since 2026-08-30; close criterion (one uninterrupted
  full-ladder run accepted against D-70/D-69) still unmet. No code written
  (Rule 3: T7/T11 gated on the CEO's go/subject). Both repos' trees clean
  after this commit.

- **2026-08-08 (session end — 2)**: post-handoff hygiene batch closed in
  testchat (`d0ac352`): AC-48 audit DONE (text recovered from refreeze v20,
  §5.1 lint fails — re-cut drafted into the next TPM bundle; see testchat
  BACKLOG.md); `.opencode/node_modules` removed. CEO decision memos
  (manifest-drift hard-gate vs warning; statuses coverage tooling) were
  deliberately NOT drafted — they were due to the CEO conversation, and the
  session stopped there. Both repos clean, in sync at `1f7d1c4`.
- **2026-08-08 (handoff)**: S6 reverse-direction lint shipped + amended —
  `scripts/check-test-direction.py` (+ D-128, D-128 amend): check 1 rejects
  whole-world URL mocks (bare Mock / fake that ignores its URL param),
  scoped to delta-touched tests only (testchat's live frozen suite carries 9
  legacy whole-mock sites — a whole-suite halt would brick every refreeze;
  caught by the parallel session's live probe, then resurrected as the
  D-128 amend); check 2 rejects carried tests citing ACs the delta ADDS.
  Wired as S6 in refreeze.sh after INV-4 (merged preview). 304 selftests,
  4 of them S6; both repos in sync (drift @ `0598ab6`). Live-suite status:
  grandfathered (testchat 9) — intended; their eloquence re-cut requires a
  TPM refreeze. Parallel session: em.md verbatim node-ids (`9a623c6` →
  testchat `05418dc`) shipped; mypy-into-sandbox parked in that lane;
  one-writer per control-plane file until both sessions clear.
- 2026-08-08: current node of the handoff — see `testchat/tasks/CURRENT.md`
  2026-08-08 section for the CEO-visible handoff (open P1: AC-42 TPM
  bundle; CEO-demoted MTPLX; two directional decisions waiting on the CEO:
  manifest-drift hard-gate vs warning, statuses coverage tooling).
- 2026-08-08: **correction-log row for this column** (both CLAUDE.md):
  fixture-only gate validation is insufficient — a new refreeze gate must
  be exercised against the LIVE frozen suite before wiring (Rule 6 on
  gates; D-128 amend). Also collation guard: grep the shipped preflight
  list before listing a gate as "to build".
- 2026-08-07: milestone-trim arc CLOSED in testchat (close-out verdict in
  `testchat/tasks/CURRENT.md`): 291 selftests green, both repos in sync,
  D-121/D-112 doc classes swept to zero. Next trigger = next real milestone
  freeze (the trim's lineage test).
- 2026-08-07: CEO decided **guard-as-warning** — `scripts/doc-consistency.sh`
  (enumerated retired-token scan over enumerated state-describing docs) is
  wired into the pre-commit hook, non-blocking by design (D-115: prose has no
  runtime blast radius). First run caught testchat `README.md:61` (D-121
  class — README.md was on no sweep list) and `examples/minimal-spec/README.md:6`
  (D-112 class). Recorded in CLAUDE.md correction log 2026-08-07.
- 2026-08-07: DECISIONS.md ledgers realigned with the testchat lineage
  (`71d7404`): container/relabel/size renumbered to D-123/124/125;
  D-112/D-116..D-120/D-122 back-ported from testchat verbatim. Both ledgers
  now agree number-for-number. Guard rule (correction log): code back-ports
  carry their DECISIONS entries in the same operation.
- 2026-08-07: metrics layer landed (D-126, CEO: shipping-pipeline verdict) —
  `scripts/metrics-report.py` aggregates the existing substrate into
  per-milestone rows in `.pipeline-state/logs/metrics.tsv` (+ `--evidence`
  block for D-115 retirement entries). Report only, never a gate. Testchat
  carries the mirrored D-126; 299 selftests green.
- 2026-08-07 (later): durability defect in the metrics layer — `.pipeline-state`
  is wiped by the success teardown, so the original sink could never
  accumulate. Fixed same day: sources are now only post-teardown-durable
  artifacts (`.measurement/counters`, timings copies, `.em-archive`,
  flake ledger), output moved to `.measurement/metrics.tsv`, and the success
  path records the row automatically (`|| true`). Correction row logged;
  D-126 amended in place; 300 selftests green.


---

## Definition of Done (per feature)

Mechanical checks:

- Delta-mapped verdict green (`scripts/orchestrate.sh` exit 0; the full frozen suite is an on-demand `--full-suite` regression check, D-112)
- `docs/ARCHITECTURE.md` updated if structure changed
- `docs/DECISIONS.md` updated if a non-obvious choice was made
- No linter errors (`ruff check src/`)

The one judgment check (D-44 — the CEO's gate, never skipped or delegated):

- **CEO has used the running prototype and accepted the milestone.**
  "Tests green" means built-as-specified; only this means built-right.
  Record the acceptance here with a date.

Then: branch merged to main; entry moved to `BACKLOG.md` completed table
- 2026-08-08: sandbox privilege property verified + pinned (D-127): the container
  has run as agent/1000 since the template bootstrap (verified live in the
  dev-vm); the M29 backlog premise ("container ran as root") was stale —
  that incident was macOS-vs-Linux psutil semantics. The constraint-2
  verifier now asserts non-root uid (check 6).
