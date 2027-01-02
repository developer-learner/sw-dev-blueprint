# DECISIONS.md — Architectural Decision Log

> Every non-obvious technical decision goes here with the reasoning.
> This prevents the LLM from "helpfully" undoing choices you already made.
> Format: date, decision, why, what not to suggest.

---

## Template

```
## YYYY-MM-DD — [Decision title]

**Decision:** [What was decided]
**Alternatives considered:** [What else was evaluated]
**Reason:** [Why this choice was made]
**Do not suggest:** [What the LLM should not propose as a "fix"]
```

---

## Decisions

## D-347 — 2027-01-02 — Standalone prior authorization outside milestones; standing infrastructure-repo rule

**Decision:**
1. **Standalone prior authorization (`--standalone`):** Extend `.pipeline-exceptions.jsonl` (`scripts/role_exceptions.py`, `scripts/adherence_audit.py`, `scripts/metrics-report.py`, `scripts/swbp`) with an explicit `scope: "standalone"` record (`spec: 0`, `kind: "direct-change"`, `found_late: false`) for CEO-authorized direct code edits outside an open or upcoming milestone. Each record is bound to:
   - specific repository (`repo` canonical slug + `repo_root` root-commit SHA),
   - concrete authorized actor (`by`, rejecting wildcards and generic roles such as `supervisor` or `human` alone),
   - explicit relative file list (`files`, no globs or directories),
   - explicit work/change identifier (`work`, matched against commit trailers `Swbp-Auth: <auth_id>` or `Swbp-Work: <work>`, or explicit 40-char `commits` SHAs),
   - explicit non-placeholder CEO consent (`approved`) with timezone-aware `consented_at` and `recorded_at`.
2. **Integrity & anti-reuse:** Standalone records are immutable in Git history (`standalone_auth_history()` rejects any `auth_id` whose canonical JSON changes after introduction or duplicates). Pre-edit unpinned authorizations are single-use across the entire repository history (`_first_pre_edit_consumer()` checks `auth_commit..tip`, independent of `--range`, preventing cross-PR reuse). Same-commit self-approval is forbidden; standalone authorizations cannot cross a milestone boundary (`[refreeze vN]` / `[success] spec vN`), cannot be recorded while a milestone is open, and are excluded from milestone `approved_files()`, `metrics-report.py`, and `adherence_audit.touched()`.
3. **Five distinct audit classifications (`role_exceptions.CLASSIFICATIONS`):** `normal_coder`, `prior_authorized_milestone`, `prior_authorized_standalone`, `retrospectively_accepted_breach`, and `unapproved_breach`.
4. **Honest handling of post-edit recording (`--recorded-after-edit`):** `--recorded-after-edit` preserves the distinction between `consented_at` and `recorded_at` with pinned `commits` and `prior_consent_evidence` without fabricating timestamps or history. However, because Blueprint runs under a single-user Git trust model where a self-declared `consented_at` and free-text evidence string cannot independently establish prior consent, `classify_standalone_commit()` fails closed on `recorded_after_edit: true` records: `prior_authorized_standalone` strictly requires pre-edit Git commit ancestry (`auth_commit` is an ancestor of the edit commit). Releasing an already-committed post-edit fix requires either re-applying it after a pre-edit authorization commit or explicit retrospective acceptance (`--found-late --approved`).
5. **Standing infrastructure-repository rule:** `sw-dev-blueprint` and `nightshift` are infrastructure repositories maintained directly outside the Night Manager application workflow (direct engineering authorized; no NM job, hierarchical workflow, or local coder required). Independent review, regression tests, PR, and CI remain required. Application repositories continue to follow normal Night Manager and Blueprint governance without relaxation. *(D-346 is reserved for PR #72.)*

**Reason:** Application repositories occasionally need a small, explicitly CEO-authorized direct fix outside any milestone (as in Vortex `fix/lmstudio-stays-closed` after v101). Previously, `role_exceptions.py` bound prior approvals to an open or upcoming milestone via `after`, while `adherence_audit.py --release` only accepted retrospective breaches (`found_late: true`) for post-milestone commits, misrepresenting prior-authorized standalone work as a retrospective breach against an unrelated milestone. At the same time, allowing a post-edit self-declared timestamp and free-text string to pass as `prior_authorized_standalone` would let an unapproved edit masquerade as prior-authorized; requiring pre-edit Git ancestry keeps the gate honest without adding new signing infrastructure.

**Limits:** Under Blueprint's single-user Git trust model, a pre-edit standalone record proves commit ordering in Git history, not cryptographic identity of the human who typed `--approved`. For genuine prior consent given before an edit that was only recorded afterwards (such as existing Vortex `0f9abc1d`), Git history cannot independently establish prior timing; the `--recorded-after-edit` row preserves the factual timeline while release requires either pre-edit re-application or explicit `--found-late --approved` acceptance.

**Do not suggest:** Letting `--recorded-after-edit` pass as `prior_authorized_standalone` based on a self-declared timestamp or minimum evidence string length; weakening application role-integrity rules based on the infrastructure-repository exception; or allowing a standalone authorization to cover multiple commits or cross into a milestone.

## D-346 — 2027-01-02 — Hierarchical planning V1 is an opt-in mode with bounded EM and TPM recovery

**Decision:** A milestone runs hierarchically only when its frozen `ERD-DELTA.md` carries a `SWBP-HIERARCHY-V1` section rendered by `scripts/hierarchy.py render`; every other milestone runs the flat workflow unchanged (docs/HIERARCHY.md). The TPM supplies behavioural per-file inventories and no code (D-221, D-319); grouping is deterministic by default (`SWBP_HIERARCHY_SCHEDULER=em` opts into LLM grouping); the coder edits one assigned region at a time. Recovery is bounded: `MAX_TASK_STRIKES` coder repairs, then at most `SWBP_HIERARCHY_MAX_EM_INTERVENTIONS` (1) EM diagnosis whose corrective briefs are validated mechanically before they run, each with `SWBP_HIERARCHY_CORRECTIVE_MAX_STRIKES` (2) attempts, all under the file ceiling `SWBP_HIERARCHY_MAX_RETRIES` (6) and D-260's repair budget, then the TPM bundle. L5 supplied code needs a recorded D-319 exception. Night Manager's unattended TPM recovery is a separate opt-in (`--recovery-mode unattended` with an explicit provider) with cycle, wall-clock, call and total-token caps (nightshift docs/HIERARCHICAL-RECOVERY.md). Merged by the CEO on 2027-01-01 (#67; nightshift #9).

**Reason:** Milestones that edit existing files failed most often where one brief asked a local coder for a whole file. Region-sized edits from a behavioural inventory keep the TPM out of the code and the coder inside a span the shell can check. Evidence at merge: one genuine milestone, TestChat v173 (21 coder calls, 2 region repairs, no EM or TPM call). The CEO reports a second, Everything v239, that reached EM diagnosis, corrective briefs, failed recovery and TPM escalation: bounded escalation is shown, successful autonomous EM recovery is not. Its artifacts are on the Mac, not in this repository.

**Known limits (D2 audit, 2027-01-02):** the authorship check matches patterns; prose that dictates every step, or code below its limits, still passes, and a clean scan does not establish independent authorship. A D-319 exception is a self-declared record committed through `swbp exception`, not a signed approval, so L5 rests on that procedure. Both are left for separate consideration. Successful L2 recovery and unattended Night Manager recovery have run only in scripted tests.

**Do not suggest:** making hierarchical mode a default or switching modes inside an active job; letting the TPM or EM supply code outside a recorded D-319 exception; raising the EM intervention or corrective limits to get a milestone through; treating a green scripted recovery test as evidence of real-model recovery.

## D-345 — 2026-12-31 — The push check runs mypy only on Python it would check

**Decision:** In app mode, `.githooks/pre-push` runs `mypy --explicit-package-bases src/` only when `src/` holds, at any depth, a `.py` or `.pyi` file that mypy would collect. The test mirrors mypy's own directory walk: it skips entries whose names start with a dot and directories named `__pycache__`, `site-packages` or `node_modules`, and follows symlinks to both files and directories (guarding against directory symlink cycles). If Python source discovery fails for any reason (such as an unreadable directory, a permission or I/O error on any entry, or an unavailable discovery command), the hook falls back to running mypy rather than skipping it. Only a dangling or looping link is skipped when it cannot be read, as mypy skips it. Only when discovery completes cleanly and finds no Python files does the hook print `release-gate: note — mypy skipped: src/ holds no Python files it would check.` and go on. ruff, the frozen-spec check, the guard and every other step are unchanged, and Python and mixed-language apps are type-checked exactly as before.

**Reason:** mypy exits 2 ("There are no .py[i] files in directory 'src'") on a source directory with nothing for it to check. Every push of a JavaScript-only app was therefore refused on any machine with mypy installed, while CI, which does not install mypy, skipped the step and passed. Six release-integrity selftests failed for this reason wherever mypy was present. A mypy `exclude` setting that removes every Python file still produces that exit; that case is left as it was.

**Do not suggest:** treating any mypy exit 2 as "nothing to check", which would also pass a broken mypy configuration; dropping mypy from the push check for mixed-language apps.

## D-344 — 2026-12-31 — A test that cannot load is evidence, also when pytest exits 4

**Decision:** `scripts/test-verdict.py` reports a failed collector as `COLLECTION_ERROR` whenever pytest exits 4 with one, as it already did for exit 2. The detail names the test file and quotes pytest's own `E` lines, so the ImportError, or the SyntaxError and its line, reaches the coder's retry (D-232) and the EM's consult, which then also gets the test file. Exit 4 with no failed collector (an unknown option, a named path that does not exist) stays `RUNNER_ERROR`, as do 3, 5 and every other runner exit. Machine faults (125–127, D-299) still stop before the verdict. Retry limits, the no-progress rule and the consult are unchanged. Approved by the CEO on 2026-12-31 ("Make the fix").

**Reason:** A task's own acceptance names its tests on the command line. When such a test's module fails to import, pytest exits 4, not the 2 of a run over `tests/`, and the verdict returned `RUNNER_ERROR — pytest/sandbox exited 4` before reading the collector it had already parsed. The empty catch label made D-232 skip the retry ("no actionable evidence"), and the consult got neither the error nor the test. Acceptance scenarios S16 and S17 (a change silently deletes `describe()`, which a frozen test imports) went straight to the EM this way. Found by the C10 review: a mechanically diagnosable failure that reached the EM with nothing to judge.

**Do not suggest:** turning every non-zero runner exit with a failed collector into coder evidence (exit 3 is pytest's own internal error); a coder retry for a usage error; showing the coder the frozen test's code (D-210 keeps it to the error and the frames).

## D-343 — 2026-12-31 — Retire the builder's control-plane manifests

**Decision:** Delete `scripts/.manifest-template`, `scripts/.manifest-project` and `scripts/regen-manifest.sh`, the control-plane loop in `phase-gate.sh` and orchestrate's check that both manifest files exist. `phase-gate.sh manifest` now checks the frozen spec only (D-31: `frozen-manifest`, the missing-manifest guard, unpinned tests, the D-160 placeholder scan); the `em` and `task` lane checks are unchanged. Approved by the CEO on 2026-12-31, to land after release-integrity (#53), which is merged.

**Reason:** The loop protected nothing at run time. Apps skip it (`.swbp`, D-186) because they run from a content-addressed `git archive` of a pinned builder commit (D-168). In the builder checkout it only caught a listed file committed without running the regen script, undone with one command. Its original purpose, drift in copied children (D-33), retired with them (D-218). It cost a regen in about 61% of builder commits since Dec 1 and was C7's only merge conflict. Git history, CI and the pre-push suite already check the builder's content. Night Manager never read these files. Nothing re-checks a published snapshot in `~/.cache/swbp-plane/<sha>` once stamped; that was true before and is a separate reliability question.

**Do not suggest:** reintroducing a hand-regenerated hash list for builder files; weakening `frozen-manifest` or the unpinned-test check on the strength of this decision. (D-342 is taken by the prototype-fidelity work in #63.)

## D-342 — 2026-12-31 — A prototype reference says how the file uses it, and exact and rule references are compared

**Status:** two steps, recorded apart.
- **Implementation authorised:** by the CEO on 2026-12-31 at 08:29 UTC ("Build the prototype fidelity correction"). That authorised building and opening the PRs. It did not approve this decision.
- **Decision approved:** by the CEO on 2026-12-31 at 09:34 UTC. The approval covers the narrow exception for exact reuse and named CSS rules, "subject to preserving role integrity", with independently verifiable approval of the referenced artifact and its contents (the approval section below).

**Decision:** D-235's `contracts.prototype_refs` entry now says how its source file uses the approved prototype. `scripts/prototype_fidelity.py` does all four steps.
- **create:** no entry. The coder writes the file from its brief, as before.
- **adapt:** `"prototype/x"` (the old form, same meaning) or `{"from": "prototype/x", "use": "adapt"}`. The coder sees the reference and matches its look. Nothing compares it.
- **adapt with rules:** `{"from": "prototype/x.css", "use": "adapt", "rules": [".sel"]}`. The coder sees only those top-level CSS rules. After every coder attempt, each rule's declarations in the built file must equal the prototype's after whitespace is normalised.
- **exact:** `{"from": "prototype/x", "use": "exact"}`. The built file must equal the prototype file byte for byte, checked after every attempt.
- **refreeze.sh refuses:** an unknown use, a missing file or rule, rules on anything but an adapt `.css` reference, any key besides `from`, `use` and `rules`, a selector that holds `{`, `}` or `;`, and a source file whose references exceed `SWBP_PROTOTYPE_CHARS` (16000). It warns, and does not refuse, about a staged prototype file that no entry uses (Everything v142 staged a demo page for the CEO only). It names every compared reference in the freeze output.
- **orchestrate.sh:** sends a reference whole or not at all. When the references do not fit, the prompt is not built: `coder_prompt` now returns on a `prototype_context` failure, which `|| die` used to ignore. `prototype_gate` fails an attempt that breaks an exact or rule reference (catch `prototype-fidelity`). `check-all` runs before the verdict.
- **No-op elsewhere:** with no `prototype_refs`, or no readable contracts, every step does nothing. When the contracts name no `prototype/` path, orchestrate.sh skips the interpreter. Measured per coder prompt, that is 2 ms, against main's 20 ms. With the v237 references, each attempt on a referenced file costs about 29 ms.

**Reason:** Everything v237 (30 Dec 2026) rebuilt the Better You award dock and the sprinter artwork from prose, with `prototype_refs: {}`. Production 559916f put the dock at `top:58%` over the list and redrew the approved inline-SVG sprinters, and the frozen tests passed, because they check counts and classes, not position or artwork. Even with references, D-235 would have pasted the first 16,000 of the prototype style sheet's 34,938 characters. That cut falls before `.by-dock` (character 23,524) and `.liltrack` (19,704), and the prompt told the coder "it is NOT the file you write". With the proposed references, `check-all` fails 559916f on both defects, and passes the Test copy ed4acc1 and the correction in masterlist-src PR #46.

**Approval of the referenced artifact:** a reference the build compares (exact, or adapt with rules) also needs the CEO's own approval of that file's exact contents.
- **The record:** `swbp approve-design` writes it to `.design-approvals.json` at the app root, as path and sha256 per file. It is signed with the CEO approval key that signs release approvals (`SWBP_CEO_APPROVAL_KEY` or `_FILE`, kept out of the VM). A record without a valid signature approves nothing. The TPM can edit the file but cannot sign it. A brief's `owner.approved_designs` or a contracts entry is a declaration and approves nothing.
- **refreeze:** refuses a compared file with no approved contents, or whose contents changed since the approval. Where the key is present, it verifies the signature itself.
- **Night Manager:** checks it on the Mac at `queue()`, and again just before each freeze: the preview and the real one, whether the spec was handed over, corrected on resume or written by Claude. Those two calls are its only ways into a freeze. It passes the exact files it verified to the VM's freeze as `SWBP_DESIGNS_VERIFIED` ({path: sha256} of the bytes it sends).
- **refreeze in the VM:** without the key, it accepts an approval only when every compared file it consumes has exactly the sha256 the Mac verified. With nothing from the Mac, it refuses. It never treats an approval it cannot verify as verified.
- **The release check:** verifies the signature again, fail closed, for every compared reference in the released spec.
- **The limit, deferred with public-key verification:** the VM cannot verify `SWBP_DESIGNS_VERIFIED` itself. A person or agent who sets it by hand in the VM gets past the freeze and is stopped only at release. That is a deliberate act, and the freeze output names it. The key's isolation is the same as for release approvals (docs/RELEASE-CREDENTIAL-ISOLATION.md).

**Role integrity:** the TPM only names files, a use and selectors. A reference cannot carry code (refused above), and the coder still writes every file. Plain adapt references need no approval, and Night Manager's notes on approved designs that no reference uses stay advisory.

**Alternatives considered:**
- Pixel or screenshot comparison: rejected. It is a new gate that needs a browser and becomes flaky across machines. Night Manager's product checks (fix 2) render journeys, and compare no pixels.
- Raising the budget: rejected. It moves the cut, and the prompt still says not to copy.
- Comparing whole adapt files: rejected. Adapting means the file differs.

**Supersedes:** D-235's "Do not suggest: treating the prototype as a test oracle", only for references the TPM marks exact or names rules for. Plain adapt references are still never compared. The frozen tests stay the acceptance authority for behaviour.

**Do not suggest:** truncating a reference to fit; letting a reference carry code or a declaration; comparing adapt references without rules; refusing a freeze over an unused staged prototype file (v142); accepting a TPM-editable declaration (contracts, brief, an unsigned record) as the CEO's approval of a compared file.

## D-339 — 2026-12-31 — A correction does not take away a test because it fails

**Decision:** in a correction freeze (`SWBP_REFREEZE_KIND=correction`), or any freeze while a build has stopped (the
newest `[task]` commit is not covered by a later `[success]`), `refreeze.sh` runs each frozen test that the delta takes
away on the code as it stands, before applying anything (`check-pinned-tests.py --retired-failing`). A single
parameterized case counts as a test: when a function stays, pytest lists the corrected file's cases and each frozen case
that is gone is run too. Only a run in which exactly that test passed counts as passing; a failure is refused, and so is
an inconclusive run (nothing collected or run, skipped, or a corrected file pytest cannot list). A test that passes is
retired as before, and named in the output. The operator, not the author of the
correction, can let a named failing test go with `SWBP_RETIRE_FAILING_JUSTIFIED=<node ids>`; the freeze commit records
it as `Swbp-Retired-Failing-Justified`.
**Reason:** the product acceptance stress test (S23) stopped a build on a failing negative-tip test, then froze a
correction that deleted that test; the build then succeeded and was reported ready without the behaviour. Real apps
retire tests in about one milestone in twelve, nearly all passing ones, so retirement in general stays allowed.
**Limits:** "passing" is judged by running the test once in the sandbox; a flaky test can be caught either way. A
correction that edits a parameterized test file so that it cannot be collected yet (it imports a name the build has not
written) makes that file's frozen cases inconclusive, so any of them that does not pass now must be kept or named by the
operator. Freezes outside a correction are not judged.
**Do not suggest:** a blanket CEO approval for every retired test (it would stop ordinary work), or trusting a reason the
correction itself gives.

## D-338 — 2026-12-31 — A pinned test reaches the file it is pinned to, and can fail

**Decision:** `refreeze.sh` runs `scripts/check-pinned-tests.py` on the merged preview, beside INV-4. A test in
`contracts.test_mapping` is refused when it drives code directly but never calls anything imported from its pinned
file (R1), or when every assert or `pytest.raises` in it sits inside a try that swallows the failure, or is always true
(`assert True`, a comparison of literals, `x == x`, `assertTrue(True)`) (R2). A test that
takes fixtures, starts a process, opens a page or calls a helper its own file defines may reach the file
indirectly and is not judged by R1.
**Reason:** the product acceptance stress test (2026-12-30) froze and built four such suites through the real launcher:
`test_negative_tip_refused` that checked zero people instead, tests that called a local copy of the function, and
tests that swallowed their own `AssertionError`. Every gate passed and Night Manager reported the builds ready. The
D-75 red-before-green check cannot see them: a delta that adds a module fails collection before the build, so the
check is inconclusive.
**Limits:** it reads structure only. It cannot tell whether an assertion checks the right value, and an indirect
test can still be vacuous. Methods of test classes and pins to non-Python files are not checked.
**Do not suggest:** running the pinned tests to decide this (D-75 already runs them), or applying R1 to fixture-driven
tests, which reach their file through the fixture.

## D-341 — 2026-12-30 — Retire the D-80 debt warning, correct stale role text, and reuse fixed git reads inside a finish step

**Decision:**
- Remove refreeze.sh's D-80 "D-68 debt sweep" and TPM-ROLE's "Legacy debt surfaces" section. Since 2026-08-11 (eba3aa1) check-swallowed-errors.py judges only the lines the coder changed, so an old empty handler can no longer fail a task; the warning had become false, and the section told the CEO or conductor to edit app code, against D-319.
- Correct five lines that no longer described the pipeline: the coder "no retries" wording in em-plan.md and TPM-ROLE (D-232), coder.md's "nothing is pasted beyond it" (D-236, D-312, D-235), CONVENTIONS.md's claim that coder.md mirrors it (D-236), and TPM-ROLE D-221 step 4, which asked the TPM to run ruff (the shell fixes what ruff can fix, D-304).
- Inside one process, `authorship.run_git` reuses a git read whose every revision is a full object id. Reads that name HEAD, a branch, an abbreviation, the index, the working tree or the clock, and failed reads, are never reused, and nothing is kept between processes. metrics-report resolves `--milestone` to a commit first. `SWBP_GIT_CACHE=0` turns reuse off.
- Delete two helpers with no caller (`refreeze_delta._slice_lines`, `instruction_checks._line`).

**Reason:** Read-only audit C8 (2026-12-30). On Testchat v172 the four finish steps took 19.7 s and 9.7 s with reuse, with byte-identical output and files; selftest_git_cache.py pins which reads may be reused and the equivalence on a released fixture. Night Manager reads refreeze's preview text but not the D-80 warning.

**Do not suggest:** reusing git reads across processes or across the [success] commit (HEAD moves between the closing report and the last audit); reusing reads keyed by a ref name or of the working tree; restoring the D-80 sweep without a gate that again judges whole files.

## D-340 — 2026-12-31 — Reports are scoped by an explicit range that covers all of the reported work

**Decision:** CLAUDE.md's Reporting section and Operating Rule 1, and TPM-ROLE's "Reports reconcile against the tree", no longer scope a report from `docs/.pm-last-review`. A report states an explicit Git range, `<base>..HEAD`, and why that base. By default the base is the commit the work started from (the pre-work base commit through HEAD, such as the merge base with main or the last `[success]` before the milestone). The range must cover every commit of the reported work: a later or narrower range that leaves relevant work out is not allowed. Every claim is still reconciled against the repository. The marker file stays, untouched, as a historical record.

**Alternatives considered:** (a) Keeping the marker as the scope: it was last advanced on 2026-08-01 and was 655 commits behind on 2026-12-30, so every report read from it covered months of unrelated history. (b) Letting the reporter pick any range: rejected by the CEO, because a convenient range can hide work.

**Reason:** CEO decision 2026-12-31 after audit C8. Supersedes D-19's use of the marker for scoping; D-19's rule that no agent writes the marker, and that the PM's source-side reconciliation stays, still holds.

**Do not suggest:** scoping a report from a range chosen to exclude part of the work; writing, advancing or deleting `docs/.pm-last-review`; dropping the reconciliation against repository evidence.

## D-337 — 2026-12-30 — The closing report names the hand repairs since the last milestone

**Decision:** the closing report (D-322) lists the commits that `post_success_fixes`
already counts (D-211): hand commits to the build lane between the previous `[success]`
and this milestone's first freeze, with their titles, ten at most. "None" and "not known"
are told apart. The CEO playbook's `git log --grep=live-fix` step is removed, and the
`## Results` line written at success no longer says "validated": it says the CEO has not
yet checked the product.
**Reason:** the reliability review of 2026-12-30. The grep found 0 in Testchat since
Dec 20, where about 14 fix commits landed outside the pipeline, and 4 in Everything,
which had about 8; the count that would show green milestones shipping faults read as
zero. D-211 counted these commits since October but only into metrics.tsv, which nobody
was asked to read.
**Limits:** a feature the CEO builds directly (D-132) is listed beside the fixes; the
titles let a reader tell them apart, and the report does not guess. Repairs to a
milestone show in the next milestone's closing report, never at its own close-out. The
section is worded to match none of the adherence audit's patterns, and the audit leaves it
out of what it reads (D-333), so a commit title can never count as telling the CEO something.
**Do not suggest:** a label that someone must remember to write, or a second count.

## D-336 — 2026-12-30 — A third-party file format needs one real sample

**Decision:** D-56's rule for external interfaces covers file formats and data written by
other programs. The TPM declares the format in `contracts.externals` with one real sample
as its capture (public-domain, or made by the operator with the real program; never the
CEO's own data), and at least one frozen test reads that sample. A binary sample is staged
as `captures/<name>.b64` so it travels through the text shuttle, and through prepared
handoffs once Night Manager carries `captures/` whole (its R3 change, merged with this one).
The operator stages the sample, kept small; its notes say what the real program shows.
No new check: refreeze already refuses a declared external without its capture, so that
existing refusal will be seen more often.
**Reason:** Testchat v169 (EPUB and MOBI) froze green with "all MOBI inputs synthetic
in-memory fixtures". The reader unpacked the PalmDOC header with the wrong layout; the
fixture, written by the same TPM, passed anyway. v171 corrected it. Everything M3.5's
pairing race showed only on the real network: the same family.
**Limits:** the TPM still decides that a file is third-party; nothing detects an
undeclared one.
**Do not suggest:** a mechanical detector for formats, or real data from the CEO's files.

## D-335 — 2026-12-30 — Recalibrate D-60 coder sizing for Qwen4-35B-A3B and Muse Glimmer 1.5 30B

**Decision:** Update the D-60 coder-sizing profile encoded in `.opencode/prompts/em-plan.md`, `scripts/orchestrate.sh`, and `docs/TPM-ROLE.md` from the original Qwen3.6-27B limits (~150 lines / at most 2 edits) to:
- **New files:** target under ~220 lines; do not artificially split a cohesive 150–220 line module into helper files.
- **Existing-file edits:** up to 3 tightly-related concerns per non-thinking brief (still recut 5–7+ unrelated concerns into sequential milestones or separate modules).
- **Python `coder_conventions` (`orchestrate.sh`):** keep the existing `PY_CONV_BASE` wording unchanged.
- **Model profiles (`~/.config/sw-dev-blueprint/model-profiles.toml`):** keep explicit per-model sampling and thinking controls (`Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit` at `temperature=0.6`, `max_output_tokens=24576`, `extra_body={reasoning_effort="none", thinking_budget=0}`; `local/qwen4-35b-a3b` unchanged).

**Reason:** Controlled 34-run isolated recalibration experiments (first-attempt only, reversed passes, unchanged Blueprint gates and `authorship.py` verification) across Qwen4-35B-A3B, Muse Glimmer 1.5 30B, and Nemochonk Nano 95B-A7B established:
1. **New-file splitting at 150 lines gave zero benefit:** Muse Glimmer scored `6/6` functional tests and `3/6` full `all_ok` on single `180–210L` modules (vs `3/6` tests split); Qwen4 scored `0/6` `all_ok` (`3/6` tests) both ways.
2. **Concern slicing on large existing files remains critical for non-thinking coders:** On Everything Job 85 `T6` (`app.js`, 699L, 7 concerns, ceiling `41/42`), slicing to 2×3 concerns raised Qwen4 from `0/2` (`38/42`) to `2/2` (`41/42`) in `10–13s`. Muse Glimmer hit `2/2` (`41/42`) unsliced only with bounded thinking (`thinking_budget=4096`, `reasoning_effort="low"`, `~1K` reasoning chars, `~21s`), whereas Qwen4's `think_low` burned `8–16K` reasoning chars and scored `1/2`.
3. **Existing `PY_CONV_BASE` conventions performed best on Muse Glimmer:** `5/8` `all_ok` and `8/8` functional tests on `base` vs `3/8` `all_ok` and `6/8` tests on relaxed `clean`.
4. **Muse Glimmer 1.5 30B is the strongest tested local coder:** `14/28 (50.0%)` full `all_ok` and `23/28 (82.1%)` functional tests on Python vs `1/28 (3.6%)` / `12/28 (42.9%)` for Qwen4 and `7/28 (25.0%)` / `16/28 (57.1%)` for Nemochonk Nano (which also scored `0/6` on `app.js` `apply-edit-blocks`).

**Do not suggest:** relaxing existing-file edit sizing to 6–7 concerns without bounded thinking; forcing 150-line splits on cohesive modules; or seating Nemochonk Nano without fixing its SEARCH/REPLACE edit-block adherence.

## D-334 — 2026-12-29 — The push check cannot reach the repository being pushed

**Decision:** `.githooks/pre-push` clears git's own variables and tests the pushed commit in a repository of its
own. That one borrows the objects and shares no settings, hooks, branches, index or remote.
**Reason:** pushed from a linked worktree, git gives a hook `GIT_DIR`. The self-tests inherited it, so their
`git init` and `git config` worked on the real repository: `core.bare` became true and `user.name` and
`user.email` those of a fixture. The push was refused and both were put back. The tree under test was a linked worktree as well, which shares the same settings.
**Limits:** a repository reached only through `GIT_DIR` or `GIT_WORK_TREE` is refused. A test that goes to the real
folder by its path is not stopped.
**Do not suggest:** a linked worktree for the check, or `--no-verify` to get round it.

## D-333 — 2026-12-28 — A yes counts for exactly what it names, in exactly the revision released

**Decision:** gaps in D-329, found by the second outside review, are closed.
1. A breach reported during a milestone stands through all its refreezes, until the next success.
2. The verdict records which breach it was (kind and files). After a squash merge each one needs
   a yes that names it. A verdict that names none, or a missing one, is cleared by no other approval.
3. A `method` approval never covers supplied or directly written code.
4. Approvals, verdicts, spec number and code lanes are read from the revision that is judged,
   not from the folder. An uncommitted approval counts for nothing.
5. Code inside the first freeze commit is code by another role, also in the closing report.
6. What a merge itself adds is judged: lines neither side had, or lines every side kept that are
   gone. It counts in the build, before acceptance, and at release for the merge that brings a
   finished milestone home. Choosing between the sides adds nothing. The frozen spec is stricter: a
   freeze is one whole, so a merge takes all of one side's `tests/` and `scripts/.approved/`, listed or not.
   A joined list is a breach even when every line stood on some side, or when git joined it.
7. (the CEO's) A closing report confirmed false stops the release until a true one is recorded with
   `swbp report`; no approval clears it. Confirmed means: it contradicts, or keeps silent about, what
   is itself confirmed, in words with one reading. Anything else is shown as a doubt and stops nothing.
   What it was found on is kept with it, so it stays false where that evidence is missing, as in CI.
8. (the CEO's) A new milestone is released only with a recorded report. The build writes it and puts it in
   the `[success]` commit. The completion row says that it is needed; earlier rows do not, so nothing is
   asked of earlier milestones.
9. A report names the tested candidate and the accepted work. At release both must be this milestone's.
   After a squash only the accepted work can be compared. `vN` means the latest acceptance on this
   branch's own line, else the latest one merged in; never one of another branch.
**An audit that did not finish** stops acceptance and release, and no approval clears it (the CEO's
decision; a kind of approval for that was tried and removed). A squashed milestone without a verdict
therefore cannot be published by the guard: keep the history, or bring the verdict with it.
**Limits:** a squash that leaves out its completion row, verdict and report leaves nothing here to see it by.
A breach by supplied code ends when the coder has really written the file anew, not when
its number changes. In a merge, the same lines in another order are not seen, nor is a conflict
settled with new code on a branch that is then squashed after its verdict. An earlier milestone without
a report is shown as not checked. The recorded text can differ from what the CEO was told.
**One number, two works:** branches can each accept work under the same spec number. The release judges
both. An approval is bound to the accepted work, not only to number and file: a late one names the
revision that was accepted (`--work`, asked for only when there is more than one), one given during a
build counts for the build whose record held it, and one that does not say counts for neither. A report
belongs to the milestone whose revision it names, also when the other one is published already.
**After publication:** a push that changes the report, verdict or approvals of a milestone has that milestone
judged again as it now stands, however long ago it was published. Milestones with untouched records
are not. Works that share a number are judged together.
**Squashed in under a taken number:** a completion row that belongs to no acceptance in the history, or that changed
without one, is other work. It is judged by its own record: a verdict that is not the published work's, a
report about exactly that row, and only approvals that name it. Give the yes on the branch before the squash,
or merge the branch with its history.
**A yes after the disclosure:** a breach told first is settled by a later row with the CEO's yes to the same kind and
files of the same work. Told again after that yes, it needs a new one.
**Do not suggest:** a general approval that covers whatever was found.

## D-332 — 2026-12-28 — A diagnosis sees the code, proves its blame, and may say it does not know

**Decision:** three changes to the EM consult, written by Claude as a direct fix.
1. The EM gets the code that failed (`coder-work`: the lines the coder added or removed, numbered)
   and the agreed data shapes.
2. `brief_wrong` and `coder_error` must quote the faulty line. The validator looks it up and refuses
   a quote that is not in the code.
3. Two verdicts more. `coder_error`: same brief, one more round for the coder, with the line and the
   EM's explanation. `insufficient_evidence`: straight to the TPM, brief untouched.
**Reason:** Testchat v165. Seven consults, seven times `brief_wrong`, each guessing what the coder
"likely" wrote, because no consult ever showed the code; two rewrites sent the coder the wrong way.
The seven failures again with the same model: before 7 of 7 `brief_wrong` and no line; after, in 14
runs, 13 quoted a real fault (10 `coder_error`, 3 `brief_wrong` on a brief that was unclear; in 2 it was a
real fault but not the first one the tests hit) and 1 said the evidence was not enough. The coder then repaired 0 of 12 with today's evidence, 1 of 12
with the line, 5 of 12 with the line and the explanation.
**Limits:** a real line can still be the wrong one. The quote proves the EM read the code, not that it is right.
**Do not suggest:** the new verdicts without the code, or a second consult per task.

## D-331 — 2026-12-28 — The coder sees the agreed shape of new data, whatever words the brief uses

**Decision:** a contracts.schemas entry this milestone changed goes into the coder's prompt when the
file owns it, or when the brief speaks of it in plain words ("the chat request", "the sources event")
and names one of its fields.
**Reason:** D-312 looked only at names in code marks. Briefs in plain words have none, so it went
silent. Testchat v165: the contracts said the page id is one text of 32 characters; two coders were
never shown that and used a list. The page script again, five tries each: a list in 4 of 5 without
the shape, in 1 of 5 with it.
**Do not suggest:** all schemas in every prompt; a shape that is not used misleads (D-312).

## D-330 — 2026-12-28 — A brief that uses another file of the build depends on it

**Decision:** the freeze and the plan gate refuse a brief that uses another file of the build (a name
only it exports or, in Python, its import path or `module.name`) without a direct dependency on it. The
checks of D-311 and D-314 now read plain words too. A path alone is no use, as in D-314.
**Reason:** Testchat v165, four builds: `chat.py` came after both files it uses but depended on neither, and
its coder never saw how to call them. Those checks read only names in code marks. Of 223
earlier hand-overs, 13 had such a gap; the one that passed at the end of v165 has none.
**Do not suggest:** adding the dependency silently, since the order of work is the TPM's to state.

## D-329 — 2026-12-28 — Passing tests and following the rules are two verdicts, and both are needed

**Decision:** (the CEO's) before a milestone counts as accepted, `adherence_audit.py --gate`
judges it and writes `.pipeline-adherence.json`: what the tests said, and what the rules say
(followed, excepted, not proven, broken, not audited). A confirmed breach without the CEO's
recorded yes stops the build: no `[success]`, no completion row, and a `[compliance]` commit that
keeps both verdicts. An audit that fails or cannot finish stops it too. The publication guard
(before a push and in CI) judges every milestone in the range again, whatever the guard's mode.
Doubts and missing evidence stop nothing; they stand at the top of the closing report, at
the end of the build and at the landing. A spec accepted twice is one milestone (Everything v62).
**Reason:** the audit was run with its result ignored, so green tests hid a breach.
**After acceptance:** a breach keeps its name. Only the CEO's words on it (`exception
--found-late --approved`) let it be released.
**Limits:** a false closing report is shown and does not block (superseded by D-333: it stops the release).
A squash merge loses the history; then only the recorded verdict is asked. `git push --no-verify`
skips the local guard, not CI. One user account can still forge all of it.
**Do not suggest:** blocking on suspicion, or asking a model to judge.

## D-328 — 2026-12-28 — A milestone is audited from its history, not from its report

**Decision:** `scripts/adherence_audit.py` (`scripts/swbp adherence`) compares a finished or
an open milestone with the rules that were in force on its day: who changed the code, what
the coder was handed and what came back, freezes, attempts, stopped runs, test evidence,
approvals, and the closing report. It sorts findings into confirmed, suspected, approved and
insufficient evidence. It runs after every success. It says; it does not stop a build (changed by D-329).
**Reason:** the closing report is made by the side being judged. A freeze that changed only
its version number (Everything v61 to v62) carried a text claiming two fixes; nothing noticed.
**Alternatives considered:** stopping on a confirmed finding was left to the CEO: the freeze
and plan gates already stop what can be known early. A model as auditor adds a second opinion
with the same incentive.
**Do not suggest:** reading "0 confirmed" as proof. Missing evidence is listed for that reason.

## D-327 — 2026-12-28 — Role rules win over saved lessons, and a freeze checks for contradictions

**Decision:** CLAUDE.md and TPM-ROLE.md state which instruction wins: the CEO's words and
recorded approvals, the role rules, the newest decision, then everything else. Correction
logs, handoffs and saved notes say what happened and never widen a role.
`guidance_audit.py` reads what an agent loads in an app, and the freeze is refused while a
line tells another role to produce the code. History stays: the line is marked "superseded
by D-319".
**Reason:** two models in the TPM seat supplied code in Testchat v146 and Vortex v75. The
apps' own logs told them to ("a reference implementation … briefs reproduce it byte for
byte"; "write verbatim briefs for EVERY file"). Forbidding it in one place left the advice
standing in another.
**Limits:** it knows the ways it was said so far. It does not read a model's private notes
unless they are named with `--also`.
**Do not suggest:** deleting old rows; they are the evidence.

## D-326 — 2026-12-28 — The same code is refused however it is set out

**Decision:** `finished_code.py` judges a line by what it says. Fence labels, indentation,
bullets, numbers, quotes, tables, comments and strings around it are taken off first. The
limits of three and twelve are unchanged.
**Reason:** an independent review passed a refused function through as a `text` fence and
again with two spaces of indentation.
**Evidence:** two evaluations on unseen material, each run once on frozen rules; a change
after the first needed the second. See docs/PROVENANCE.md.
**Limits:** any new disguise gets past a text check. The audit (D-328) compares the
coder's file with its prompt line by line, so a disguise does not help there.
**Do not suggest:** a longer list of disguises after each evaluation, reported on the same set.

## D-325 — 2026-12-28 — Acceptance evidence is counted from the run

**Decision:** what accepted a file is written where its checks run, with the file's digest,
and the number of tests is read from the test report. A completion row without such evidence
is not trusted: its checks run again, before any coder call. Reports tell apart checks that
ran in this milestone, evidence reused from an earlier one, and unknown.
**Reason:** for rows older than D-321 the ledger filled in the number of tests the plan
expected. A restore followed by a success then recorded a test as passed that never ran.
**Do not suggest:** inferring a result from a plan, a count or a status file.

## D-324 — 2026-12-28 — Faults in a brief show at the hand-over, and a failure shows its values

**Decision:** three changes from Testchat's failure log (v164, 11 failures).
1. The freeze refuses a brief that names the file of a later task, by the plan gate's own rule.
2. A brief over 2,000 of the 2,500 characters gets a warning, not a refusal.
3. A failed list or dictionary comparison shows both values (`swbp_compare`), or the
   part around the first difference.
**Reason:** (1) surfaced only after two EM calls that could not repair a frozen brief.
(2) Briefs of 2,216 to 2,488 characters lost their last rules in three builds, and the EM's fuller
rewrite did not fit; two files with 1,565 and 1,707 passed at once. (3) "Use -v to get
more diff" is no help to a coder without tools, so it guessed twice.
**Do not suggest:** a lower hard limit, or `-vv`, which prints one item per line and is cut off.

## D-323 — 2026-12-28 — A failed file reports types and tests together

**Decision:** when a coder's file fails the type check, its tests run as well, and the
coder gets both results. The local planner now sees the coder's rules for the file
when it rewrites a brief.
**Reason:** Testchat v164. The coder used both tries on a type error and never heard
that a test was red too. The planner's new brief then asked for `Any`, which those
rules forbid, so the coder refused it and the build stopped.
**Do not suggest:** more tries instead of a fuller report, or dropping the rule
against `Any`.

## D-322 — 2026-12-28 — Every milestone ends with one honest report

**Decision:** a finished build prints a closing report and keeps it as
`.measurement/closing-vN.txt`; `vm-sync land` prints it on the Mac. It is written
from the existing assessment, which now also holds the roles and models, what
accepted each file, approved exceptions, model use and time.
`metrics-report.py --closing` shows it again with breaches found since.
Files, tasks and build runs are counted apart, and what was not
recorded says "not recorded".
**Reason:** "accepted on the first attempt" was reported as the coder's success
when the code had been in the brief.
**Do not suggest:** a dashboard for this, or leaving out a line because the
milestone passed.

## D-321 — 2026-12-28 — An honest failure is worth more than a hidden workaround

**Decision (CEO):** the principle in CLAUDE.md binds every supervisory role,
whichever model holds it. In code: a success needs a record that all mapped tests
of each file ran, or its smoke check did; an escalation says how often it was
tried and what the TPM owes the CEO; `vm-sync discard` keeps the failed replies.
A file accepted by a smoke check alone is still allowed and is now reported
(D-293 left blocking it to the CEO).
**Reason:** the first supplied brief (Testchat v124, September 2026) followed a
failure whose cause was elsewhere: the new test was not tied to its file, and the
type check failed on JavaScript. Nobody was told; the code went into the brief.
**Do not suggest:** a larger retry budget as the answer to repeated failure.

## D-320 — 2026-12-28 — The coder's own earlier work is not supplied code

**Decision:** corrects D-289. A line counts as given only if the instructions held
it before the coder wrote it. A retry's quoted diff, the current file and an
approved prototype are not instructions. Six classes are kept apart: independent,
guided, supplied, prototype, direct (another role wrote it) and unmeasured, for
each model. A model call counts once, however many branches carry its commit, and
a milestone owns only commits no earlier success had.
**Reason:** the old count blamed the supervisor for the coder's own retries
(Testchat v134, Vortex v53) and for approved designs, and counted ten Everything
files twice. docs/PROVENANCE.md has the figures. Old rows are not rewritten.
**Do not suggest:** reading a class as proof of who wrote a line. It compares text.

## D-319 — 2026-12-28 — In a milestone only the coder writes the code

**Decision (CEO):** D-221's rule is now checked. A freeze, a plan and a revised brief
are refused when they carry finished code. A build stops, before planning and
before success, when a commit since the milestone's first freeze changed the app's
code and neither the coder nor the shell made it. The CEO's yes opens either, for
named files and one milestone, through `scripts/swbp exception`. It is committed as
`.pipeline-exceptions.jsonl`. The coder is told that how the code does it is its own.
**Clarifies D-132:** a direct fix is for work outside a milestone. Inside one it needs
the recorded yes, however small. **Clarifies D-133 and D-275:** the TPM decides the
split and the shell copies it; the EM plans only what was left open. That lane may
carry requirements word for word, never the code. The lane itself is unchanged.
**Reason:** 201 of 568 recorded first-attempt briefs held most of the code, including
all of Everything v218 to v223. The rule was prose, and nothing read it.
**Limits:** it counts the shape of code, not intent; see docs/PROVENANCE.md. A yes can be
written by an agent that lies: all of this runs as one user. Work merged from another
branch is reported, not stopped.
**Alternatives considered:** forbidding phrases ("find exactly", "replace by") refused
good briefs and missed bare code. A second model as judge adds a call and an opinion.
**Entry points (2026-12-29):** a new `module:name` in `contracts.entry_points` is a name. Beside standing ones it was
counted as an edit of the list, and five of them stopped a real Testchat freeze. Only a whole entry of that form, in that list, is
left out of the count; anything else beside it is judged as before.
**Do not suggest:** raising the limit because a brief was refused; an override without
the CEO's words.

## D-318 — 2026-12-28 — Tests are independent by rule; the parallel comparison is removed

**Decision (CEO):** TPM-ROLE.md says each test sets up what it needs and passes alone,
in any order. `parallel_compare.py` (D-295, D-317) is removed; it never ran beside a
real milestone.
**Reason:** a comparison proves only the tests that exist, not one written later.
Whether tests may be split depends on how they are written. A read of Everything's,
Testchat's and Vortex's tests found no dependence between them, but no rule asked for it.
**Do not suggest:** a trial or a gate for independence. If a dependent test ever fails,
fix that test then.

## D-317 — 2026-12-28 — The one-worker comparison run has a clone of its own

**Decision:** `parallel_compare.py` runs the single-worker suite in its own clone and
the parallel suite in fresh ones.
**Reason:** the first worker reused the clone of the single run. `.cache` is writable,
so files left there could hide a test that fails without them, and the comparison
said "agrees". Which test got that worker depended on timing, so the self-test
failed only now and then (GitHub, 2026-12-27).
**Do not suggest:** rerunning or skipping that self-test when it fails.

## D-316 — 2026-12-27 — GitHub runs the same small check on every app commit

**Decision (CEO):** an app's GitHub check is a fixed core: lint, type check, every
test file loads, and the first page is served, plus the provenance report and
`swbp-guard`. It is the same for every commit and never depends on what changed.
The frozen suite is proved before the pull request: a milestone runs it in full
(D-294), a direct fix runs the tests of what it touches.
**Reason:** GitHub repeated a suite the milestone had already passed, on the pull
request and again after the merge. Everything took about 8 minutes each time, also
for commits that changed only notes. If a change is small enough for a direct fix,
GitHub must not demand more proof than we did.
**Cost:** a direct fix that breaks something it does not appear to touch is found at
the next full run, not on GitHub. The coverage floor existed only there and is gone.
**Alternatives considered:** choosing the tests by the kind of commit. Rejected by
the CEO: the check must be predictable.
Blueprint's own check is unchanged.
**Do not suggest:** running the suite, browsers or coverage on GitHub again, or
different checks for different commits.

## D-315 — 2026-12-27 — A new web app has its own name and icon in the browser tab

The CEO could not find Vortex among many Safari tabs: apps built here had no icon,
so each showed a grey "1" or "L". The existing apps got icons by hand. For new
ones it is part of the frozen suite.
- `scripts/tab_identity.py` holds `check_tab(page, "App Name")`. The browser itself
  reads the title and loads the icon. It fails when the title does not start with
  the name, or an icon is missing or is not an image.
- `check-ui-tests.py` refuses the freeze that adds an app's first page unless a
  test calls it, and any later freeze that removes or changes it. `refreeze.sh`
  installs the file, so the spec's author only writes the call.
- Exempt: an app without a page, and an app that had a page before it had the
  check. Replayed on 416 freezes of four apps it refuses three, each the first
  freeze of a web app, and it accepts the next freeze of all four.

The check runs in the build, not at the freeze, because the page does not exist yet
at the freeze. Not covered: a first page written inside a Python string with no
control in `contracts.ui` and no browser test (Vortex's first freeze); pages after
the first tested one; and whether the icon is good or differs from the others. The
advice for that is in `docs/TPM-ROLE.md`.
**Do not suggest:** applying this to apps that already have pages, or comparing icons
by machine.

## D-314 — 2026-12-26 — The coder sees the interface of a module its brief uses

D-311 lets a Python brief use another module's name when it says where the name
lives, without a dependency. `interface_context` pasted only the files the task
depends on, so the coder knew the module of `Commit` and not its fields. Gazette
T22 (`src/riddle.py`): the first reply read `commit.date`; the field is `at`. It
stood in all five attempts, the type check named it after the third, and v14,
which gave the right module, failed on it again. The file was then written
outside the build.

After the dependencies, and from what they leave of `SWBP_INTERFACE_CHARS`, the
coder now gets the interface (never the whole file) of each Python module its
brief uses in code: by a name only that module exports, the rule of D-311, or by
its import path (`src.repos`). Left out: a name the module does not export as it
is on disk, a name the file or the brief defines itself, and a module this plan
still changes with no path to it in the DAG, whose interface is not final. A file
only named as a path (`src/repos.py`) is not a use; briefs name files they forbid.

**Measured.** Of 339 past Python briefs of four apps (gazette, vortex, testchat,
everything), 33 receive 1 to 3 interfaces, at most 3,346 characters together.
Read one by one, each is the module the brief means or the file imports; nothing
else in any prompt changed. Replayed with the same coding model from the archived
T22 prompts, eight runs each, old against new:
- Attempt 1: `commit.date` in 8 runs against 0. Tests passed: none in any run
  against all 7 in 2 runs, 6 in 4 and 4 in 2.
- Attempt 4, where the error names the field: no usable file in 8 runs against
  6 of 7 tests in 3 runs. 3 replies were refused as edits, 2 kept a wrong field.
- Attempt 3: no gain. Its brief said that `clean_subject` lives in `src.repos`,
  which is wrong, and the coder follows the brief.
- v14: the wrong import of `clean_subject` in 8 runs against 0, but `commit.date`
  stays in all: the brief says to leave everything else. A wrong field that is
  already in the file needs a brief or an error that names it.

**Do not suggest:** a dependency in the DAG for every such name. It would only
order tasks that need no order, and the interface is what was missing.

## D-313 — 2026-12-26 — A failure names the file that holds the wrong text

Gazette v7: `phrases.py` returned the brief's example, `Vortex Is Alive`, for every
project, and its tests used that name, so it was accepted. `desk.py`, built next,
was right and failed two tests. The EM blamed `desk.py`; its coder broke it. The
file accepted later was the one from before the consult, byte for byte.

**What can be detected.** In general, nothing: a failing test does not show which
file is at fault. One case is certain. The wrong text stands in the source as a
whole, it differs from the right one in one place, and no text in the source has
the words around that place next to a value. Then no caller can get the right
text. `test-verdict.py` now says so in the failure, with file and line, for the
coder, the EM and the TPM. It charges nobody by itself.

**The EM could not act on it.** D-234 lets it send an earlier file back with
`brief_task` and a new brief. The model server fills in the fields in the order of
the schema, and `brief_task` stood after `revised_brief`: an EM that named the file
could no longer give the brief, and was refused. `brief_task` now comes first, and
the consult asks for it always.

**Measured.** Over 127 recorded failures of four apps the sentence appears only
for this fault. The consult of gazette v7, replayed 16 times: the right file with
its brief in 10, before in 0; the others blame `desk.py` as before. Two
consults where the charged file was at fault: right in 16 of 16. Rejected: reading
the coder's new texts for values out of the tests. In 861 task commits it reported
8, all wrong, and missed this one.

**Do not suggest:** moving the charge to another file without the EM. This is one
case, and any other fault in an accepted file still shows up one file later.
D-309 is what stops this one at its source.

## D-312 — 2026-12-26 — The coder sees the fields of the data its brief uses

Three gazette briefs used a paper's data ("the edition") without listing its
fields, although `contracts.schemas` had them. The coder guessed: `issue_number`
for `number`, `edition["day"]["date_text"]`, `len()` of a whole number. This cost
more attempts than any other fault, and advice to the author did not stop it.
`shape_context` now adds to the coder's prompt the fields of every schema entry
the brief uses, and of the entries those refer to. A schema counts as used when
the brief names it (`ThreadSnapshot`, `thread_snapshot`), or uses its one-word
name in code as data: a route (`/api/edition`), a `dict` parameter, or a variable
whose read fields all belong to it. A plain word like `answer` does not count, and
neither do CSS and HTML files. Limit: `SWBP_SHAPE_CHARS`, 6000 characters.

**Measured.** Over 1,409 past briefs of four apps, 55 receive shapes; read one
by one, none receives a wrong one. The first version matched any code word and
gave 8 briefs a shape that was not theirs. Replayed with the same coding model,
from the archived first prompts, six runs each, old against new:
- `paper.js` v1: invented field names in 5 runs against 0; at most 10 of 13 tests
  pass against 12 or 13.
- `columnist.py` v13: `len()` of a whole number in 5 runs against 0.
- All three briefs, with `columnist.py` v7: every test passes in 1 of 18 runs
  against 6 of 18. What still fails is mostly other parts of the briefs.

**Not covered.** The briefs that receive nothing were searched for schema data.
One was a plain miss: `archive.js` v13 fetches `/api/archive`, but the page name
`archive.html` was read as a field of the archive; file names no longer count.
18 others describe data without its schema name (`source` and `router` in
testchat v107 to v124, chats in v127, attachments in v135 and v139, task records
in everything v1 and v4, the riddle in gazette v16). They receive no shape. Each
of them writes out the fields it uses, so nothing was hidden from the coder; a
brief that does neither would still leave the coder guessing.

This narrows D-116: the coder still gets no contracts, except these fields.

**Do not suggest:** a refusal at the freeze. Every one of the 36 schema entries
of these apps has fields, so there is nothing to refuse, and a brief that uses
data under another word cannot be recognised.

## D-311 — 2026-12-26 — A brief says where a name lives

A coder sees its brief, its own file and the interfaces of the files it depends
on. A gazette brief used `Commit` in a signature without saying that it lives in
`src/repos.py`; the coder imported it from a made-up `src.commit` and lost four
attempts. The freeze now refuses a Python brief that uses, in code, a name only
one other module exports (contracts.entry_points or modules) when the brief does
not name that module, the DAG has no dependency on it and the file does not use
the name already. Only names that cannot be ordinary words are looked at. Run
over 362 past briefs of three apps it reports none; it reports the gazette one.

## D-310 — 2026-12-26 — An edit marker may have the wrong number of arrows

A gazette coder opened two right edits with `<<< SEARCH` and closed them with
`>>>>>>> REPLACE`. The reply counted as having no edits and cost the last try.
A line that holds only three or more arrows and `SEARCH` or `REPLACE` is now
read as that marker. Unique anchors, whole blocks and the check for markers in
the result are unchanged.

## D-309 — 2026-12-26 — A test never uses only the brief's own example

A gazette brief gave `Vortex Is Alive` as its example, and the tests used the
same name. The coder returned that fixed text and passed; the fault showed one
file later, where the coder broke good code to work around it. TPM rule: at
least one case of every tested text or number uses values the brief does not.

## D-308 — 2026-12-26 — A whole file is accepted while the file is new

For an existing file the coder must send edit blocks (D-59), because retyped
files once lost 99 and 119 lines of accepted work. On gazette v8 a brief asked
for a rewrite of a file that had never passed. The coder sent the complete file
twice; both were refused unread, the first was right in every test, and the two
refusals used up the file's last attempts. A complete, closed reply for the
named file is now accepted when no earlier milestone holds the file and a
`[task]` commit of this one added it. Files with earlier work still take edits
only, and the refusal now says why.

**Do not suggest:** accepting whole files for work an earlier milestone accepted.

## D-307 — 2026-12-26 — The coder sees the fields of a class it must use

A file longer than 150 lines is shown to the files that depend on it as a
summary (D-236): "call it exactly as defined here". For a class that summary was
its name only. On gazette v2 the coder had to guess the fields of `Facts`, made
one up and lost two attempts and a freeze. The summary now lists base classes,
decorators and public fields, and drops private constants, which no other file
may use.

## D-306 — 2026-12-26 — A refused attempt leaves no phase behind

When the attempt limit refused a file and nothing ran after it, the state still
said that this file's model call was in progress. The next freeze, the very one
the refusal asks for, was rejected as "task phase touched files other than
src/static/paper.css" and rolled back (gazette v5). The refusal now clears it.

## D-305 — 2026-12-26 — A page or style file is not judged by Python types

A type error left in `src/desk.py` failed the finished `paper.css` twice on
gazette v3, sent it to the TPM and blocked the files behind it. The code meant
to skip the type check for a file that is not Python, but leaving the scope
unset selected every Python file of the change instead. The scope is now set and
empty. The whole-tree type check at the end of a milestone is unchanged.

## D-304 — 2026-12-26 — The shell removes unused imports itself

An unused import or an f-string without a placeholder failed the lint gate and
cost a whole model attempt, one of two. On gazette it cost 3 of the first 7
failed attempts, on testchat and vortex 4 of 34. One took a file to its limit.
The shell now applies ruff's own fix for these two rules (F401, F541) before the
file is committed, prints what it changed, and only when every such finding is
on lines the task wrote. `__init__.py` is left alone. Every gate still runs.
**Do not suggest:** adding rules whose fix can change what the code does.

## D-303 — 2026-12-26 — One invalid EM answer stops one file, not the build

On gazette v2 the EM twice answered "the brief is wrong" without a new brief.
The run halted, although a waiting file did not depend on the failed one. The
file now goes to the TPM like any other escalation, and independent files go on.
An invalid answer about the finished milestone (DRIFT) still halts. The consult
now also shows an example with `revised_brief`: its only example was of another
verdict, and two of three consults left the brief out.

## D-302 — 2026-12-26 — An improving file gets its extra attempt

D-210 grants one more attempt when a retry makes progress. D-260 allows two
attempts per instruction. Together they stopped the file: the grant skipped the
EM consult and the limit then refused the attempt. No app has ever recorded one
that ran. Seen on the first milestone of a new app (gazette v1, `src/phrases.py`).
Each rule had its own tests; nothing tested them together.
- A progressing file gets its third attempt, once. Four and six stay as they are.
- When the limit would refuse the attempt, none is granted and the EM is asked.
- Test runs stop at three failures, which hid progress. A run in which every
  test that failed before now passes counts as progress.
**Do not suggest:** raising the limits of four and six; they bound the cost.

## D-301 — 2026-12-26 — A refused freeze names the file

A hidden `._test_x.py` from a Mac archive crashed four gates with a decoding
error and no file name, and a leftover beside the staging folder was reported
only as "frozen lane is dirty". Refreeze now stops on macOS side files first and
names them, and lists what is dirty.

## D-300 — 2026-12-25 — The suite proves that the UI works; a person judges how it feels

The CEO: "I should not be asked to test all tasks. I can check for usability, and
comment on lag, look and feel." Browser tests existed (D-58), but only a sentence
in TPM-ROLE.md asked for them, and they ran in Chromium only, so people were still
asked to try basic flows on a phone.
- `check-ui-tests.py` refuses a freeze that adds a control in `contracts.ui` no
  browser test uses, removes the last test of one, or adds a first page with no
  browser test. Replayed on the 389 freezes of three apps it refuses 10, each for
  controls that had no test. ERD-DELTA.md may waive look and feel, with a reason.
- `swbp iphone-check` runs the same frozen browser tests on the Mac in WebKit as
  an iPhone, plus the app's `uichecks/`. An app with that folder is not ready for
  product review until it passes. Everything: 451 tests in 80 s.
- Nobody asks the CEO to try a flow, or to use a test site.
A failure there is the app's until shown otherwise. The first run had 51, all
from the test engine: 13px text instead of 17px, and a service worker hiding
requests from the stand-in server. `swbp_iphone` corrects both.
Up to three failed tests are repeated alone. One that passes three times is
printed as FLAKY and does not fail the run: on a busy Mac a swipe test measured a
row while the list redrew, once in 84 runs. Four or more failures always fail it.
Not covered: Vortex, whose page sits in a Python string and whose UI the CEO calls
nearly frozen (CEO choice, 2026-12-25); and a real iPhone, which WebKit is not.
**Do not suggest:** a manual trial as the check of a flow; a second frozen suite for
the iPhone; or WebKit in the sandbox, whose Linux build has other fonts.

## D-299 — 2026-12-25 — A fault of the machine stops the build and is not a coder attempt

A model server that went away, or a test container that never ran, was recorded
as a failed coder attempt. It cost a strike and one of the six attempts a file
has per milestone (D-260), and a type check that never started was reported as a
type error. Most failed calls also ended in a traceback with no usage record.
Now the scripts say which it was. `llm-call.sh` exits 65 only when a reply
arrived and is unusable (empty or reasoning only), which stays the coder's
failure; any other nonzero exit means there was no reply. It records timeouts,
dropped connections and answers that are no chat completion as it does the rest.
`sandbox-run.sh` exits 125 when the container never ran. The build then stops,
names the fault, and spends no strike and no attempt. A file already written
when the container failed is tested by the next build, not written again; its
attempt counts if it fails then. A new spec or a revised brief sends it to the
coder as usual.
Kept as before: a container killed while tests run (137) gives no verdict,
because the generated code may be the cause. A type check beside a finished
verdict fails without ending the run. The freeze's own checks are unchanged.
**Do not suggest:** retrying the call or the container automatically (Cardinal
Rule: find the cause first), or treating an empty reply as a machine fault.

## D-298 — 2026-12-25 — CI is asked on the Mac, before the VM copy and before each build

D-85 stops a build on a red CI. Since D-205 a build runs in the VM, on a copy
with no remote and no `gh`, so the check skipped itself every time and said CI
could not exist yet. `scripts/ci_health.py` now holds the one check. `vm-sync`
runs it on the Mac at `start` and before an `exec` that builds;
`orchestrate.sh` still runs it for a checkout that has a remote. A branch CI
never ran on answers for the default branch's commits it contains.
`timed_out` and `startup_failure` count as red, and a cancelled run no longer
hides the one before it. An answer that cannot be had is still INCONCLUSIVE and
the build proceeds. `SWBP_SKIP_CI_CHECK=1` still overrides; given at `start`, it
holds for that whole run, because such a run is usually the repair.
A build started by hand inside the VM is covered by the check at `start` only.
**Do not suggest:** giving the VM a remote or GitHub credentials so that it can
ask for itself; D-205 keeps both out.

## D-297 — 2026-12-24 — Model usage is part of the trial's measurements

The pipeline records tokens and time of every model call (D-282), but in the VM
copy only, which a cleanup can remove. `vm-sync` now brings that record home with
the other telemetry, known fields only, and `feature_time.py` reports it per role
and model. The supervisor's tokens come from its Claude session, subagents
included. No record shows as `not recorded`, never as zero.
**Do not suggest:** adding the supervisor's cached input to its new input; it is
the same conversation read again, and it is billed differently.

## D-296 — 2026-12-24 — A feature is timed from the request to its acceptance

Milestone reports count one spec at a time, so a feature that needed two more
specs after its first `[success]` looked like three clean milestones (Everything
v166 to v168). `scripts/feature_time.py` opens at the business request and closes
at the CEO's acceptance; every spec between belongs to the feature. It splits
that time into pipeline, supervisor, background and waiting, and reports rework
and duplicate tests apart. Time no session covers is `not recorded`, never zero.
Freezes after the first count as corrective unless they carry
`Swbp-Refreeze-Kind: planned_progression` (`SWBP_REFREEZE_KIND=planned_progression`).
Tests the supervisor starts through a script of another name count as its other
commands, and changes not committed yet cannot be seen when judging a repeat.
**Do not suggest:** comparing these minutes with the 16.6-minute average of
2026-12-23. That average was per milestone and started at the last message.

## D-295 — 2026-12-24 — Parallel test workers run beside finished milestones, for comparison only

Nine workers ran Everything's suite about seven times faster, 122 of 122 cycles
clean, on one app version. That is no proof for the next version. For five
Everything milestones `scripts/parallel_compare.py run` repeats the suite after
the milestone was accepted, with one worker and with nine, on clones in a VM. It
agrees only when both ran exactly the tests the milestone ran, once each, with
equal outcomes. No pipeline script calls it or reads it. It refuses to start
beside a build and stops when one starts. Nine workers need 16 processors;
enlarging dev-vm is a separate decision, and another VM can be named meanwhile.
**Do not suggest:** using a comparison as readiness evidence, or accepting a
milestone from the parallel run. Turning it on needs a CEO decision.

## D-294 — 2026-12-24 — The pipeline's full test run is reused, not repeated

Readiness (D-247, D-279) already proves which commit the whole suite passed on,
and all seven Everything milestones v163 to v169 left such a record. `vm-sync
land` now prints whether it still covers the landed commit, and the guides say
to rely on it. Nothing about readiness changed: only `ready` allows reuse, and
host checks, critical tests, device checks and CI stay required.
**Do not suggest:** treating `stale` or `full-run-needed` as good enough because
the change looks small.

## D-293 — 2026-12-24 — The freeze names files no test was ever pinned to

The untested-JavaScript advisory warned at Everything v142 and was overlooked:
seven similar lines among the preflight output, three of them for files older
tests cover. Four new modules had no test at all, 53 of 58 pinned tests sat on
`sync-sheet.js`, and seven more freezes followed. The advisory now knows the
owners of earlier freezes (D-273), covers Python too, names a file that holds
most tests while another has none, and is repeated after the freeze. It stays
advisory. Replayed on 146 Everything freezes it warns on 12: v24 to v26, v142 to
v149 and v166, whose two named files v167 then had to correct. It does not find
a brief that is wrong but tested, as at Vortex v62 to v66.
**Do not suggest:** blocking a freeze on it without a CEO decision.

## D-292 — 2026-12-24 — The type-check cache follows the app's source folders

A green type check is reused while nothing it read has changed (D-142), but only
files under `src/` were compared. An app with its own layout (D-213,
rich-adoption: `rich/`) could reuse an old result after its code changed, and a
type error there reached the coder without its text. Both now follow `build=`.

## D-291 — 2026-12-24 — The VM recovery tool is removed; planted faults must keep fitting

`scripts/vm_recover.py` (D-286) reported a copy pinned to a different builder as
compatible, landed it, and imported host checks and a review written in the VM,
which `readiness.py import-vm` drops on purpose. Nothing called it and no app
holds one of its backup refs. The ordinary path does the job: start a run, fetch
the copy's commits into it, cherry-pick, build, land. A self-test does exactly
that. The other half of D-286, staging outside the repository, stays.

An audit planted 25 faults in the checks around a build. Eight went unnoticed:
the checks worked, but nothing would have shown it if they stopped. Seven now
fail a test. The eighth was in the removed tool. Faults that D-288 to D-290
added are planted too (`docs/mutation/build-guards.tsv`). Four older entries no
longer matched the code, so they proved nothing. They are repaired, and a
self-test fails when any entry stops matching exactly once. That self-test also
fails on any planted fault, so `mutation-pass.sh` turns it off while it plants;
left on, it would report every fault as caught.
`scripts/selftest/lifecycle.py` runs whole milestones through the shipped
launcher on an app set up like Everything. `e2e-sim.sh` repeats them in the dev
VM in the real container, with this checkout's builder instead of the shared one.
**Do not suggest:** a second way to land VM work.

## D-290 — 2026-12-24 — A JavaScript file must parse, link and name real things

11 of 20 file tasks in Everything v164 to v168 were accepted by a text search
alone. Lint, types and the swallowed-error check are Python only, so a file that
did not even parse could pass. `scripts/pytest_plugins/swbp_js_check.py` now runs
in the sandbox before a JavaScript file's tests. It rejects a syntax error, an
import of a file or name that does not exist (also in the files that import this
one), and a name nothing declares. It uses the parser inside the node that
Playwright ships, so nothing is installed, and it runs no project code. Problems
from before the milestone are not reported, and what a file still to be written
lacks is reported at that file's own task. Another script's global is declared
with `/* global name */`. Without node in the image it warns.

Replayed over Everything's history: of 86 accepted milestones it objects to ten,
v51 to v63, all for `ctx` in `sync-engine.js`, a real ReferenceError that stayed
until 2026-12-21. It objects to nothing else.
**Do not suggest:** treating this as a behaviour test. A freeze still warns when
an editable JavaScript file has no pinned test.

## D-289 — 2026-12-24 — Reports separate the coder's own code from supplied code

First-attempt success counted a file the coder had only copied from its brief.
`scripts/authorship.py` compares each accepted file's new lines with the prompt
the coder was given, which is committed with every attempt. Up to 10% given is
`independent`, 80% or more is `supplied`, between them is `guided`, and a file
without a recorded prompt is `unmeasured`. The assessment and `metrics.tsv` count
each class apart, and supplied files are marked as not evidence about the coder.
`first_attempt_coder_success` is now `first_attempt_acceptance`. In Everything
v153 to v169, 27 files were supplied, 12 guided and 12 independent.
**Do not suggest:** one combined coder success rate.

## D-288 — 2026-12-24 — A mid-build correction keeps unfinished rules; every run is recorded

A freeze accepted before the previous one was built (Everything v167) had to drop
the checks of the files it did not list, because the freeze gate refuses to carry
them. The plan was then accepted, committed, and refused at the next read. Each
`DELTA-vN.json` now records the per-file rules it froze, and the newest unfinished
freeze that lists a file governs it. A plan is judged after the gate has placed
its tests, not before.

A stopped run was never counted unless it was landed, its reason was often
"unknown", and a run ended by a closed terminal was recorded as a success. A run
now writes a row when it starts and a row with a class and a reason when it ends.
A start without an end is a killed run. A milestone's report covers every run
since the previous success, and VM runs come home when they stop, not only when
they land. A model call left over from a killed run no longer blocks the next.

## D-287 — 2026-12-23 — The dashboard reads the newest milestone event

D-237 ranked evidence by type, so a leftover escalation file outranked a newer
success, and an old failed run outranked a newly frozen spec. Both told the CEO
that a person was needed. The newest freeze or success is now the state of the
milestone, and older failures and escalations are history. An escalation is
closed by a newer frozen spec (the batch names its version) or by a later
success on the same spec. One that cannot be dated stays, so a real request is
never hidden. A failed run that started after a success is now shown too.
Waiting for the TPM no longer reads "stuck, waiting for a person": the TPM is a
model, and the page says no decision is needed. A build whose end was never
recorded reads "Status unknown" instead of "Not started". Display only, and the
layout is unchanged.
**Do not suggest:** a "waiting for the CEO" state. Nothing the pipeline writes
says when a decision is the CEO's, so the page would be guessing.

## D-286 — 2026-12-22 — Supported recovery for nonstandard VM workspaces and external staging

> The recovery tool described here was removed by D-291. External staging stands.

Workspaces not started with `vm-sync start` lacked a supported recovery path
(items 12 and 27), and `refreeze.sh` rejected staging directories outside the
repository such as `/tmp` (item 28). `scripts/vm_recover.py` validates project
and milestone identity, `.swbp` pin compatibility, linear history and safe paths
(reusing `vm_land.validate`), destination working-tree conflicts, and readiness
checksum/SHA/verdict integrity. Missing or unverifiable readiness is reported
as `fresh_verification_required`. With `--apply`, a backup ref is created on
the destination before fast-forwarding via a temporary quarantine ref, never
modifying the source workspace. For external staging, `refreeze.sh` imports only
regular files (rejecting symlinks) into an isolated gitignored directory under
`scripts/.approved/incoming/` so every existing validation gate runs unchanged.
The copy is removed on every exit, because a leftover got the next staging
refused; the original is never touched. Recovery refuses to overwrite unsaved
files, new folders included, and names uncommitted work left in the workspace.

## D-285 — 2026-12-22 — Minimal staged contracts delta template and clearer errors

Item 29 showed that discovering the minimal valid staged `contracts.json`
delta was error-prone. `examples/minimal-contracts-delta.json` provides a
minimal valid delta (linked from `docs/TPM-ROLE.md`), and `contracts-merge.py`
explicitly names missing `erd_version`, invalid `entry_points`, and
byte-identical no-op entries with a pointer to the template.

## D-284 — 2026-12-22 — A context budget check that can stop a build, off by default

Context budgets previously only warned (item 24). `scripts/context-budget.py`
adds an `enforce` command (with `--dedupe` duplicate-block detection, per-file
byte breakdown, and priority-ordered remediation guidance). `orchestrate.sh`
runs it on `em-context` only with `SWBP_STRICT_CONTEXT_BUDGET=1`, where an
oversized request stops instead of losing approved instructions. The default
stays a warning (CEO, 2026-12-23): 104 of 446 past EM calls were over 64 KB, in
18 runs, and many of those runs succeeded. Existing `warn`/`warn-bytes`/`slice`
commands remain unchanged for compatibility.

## D-283 — 2026-12-22 — Classify specification refreezes instead of assuming corrective

The assessment previously counted every refreeze after the first as corrective
(item 26). `scripts/metrics-report.py` classifies refreezes as
`planned_progression`, `correction`, `scope_change`, `clarification`, or
`unknown` (excluding productive kinds from `corrective_commits` while keeping
existing keys compatible). `scripts/refreeze.sh` accepts an optional validated
`SWBP_REFREEZE_KIND` to emit a `Swbp-Refreeze-Kind:` trailer. A wrong value is
refused before anything changes.

## D-282 — 2026-12-22 — Record actual model usage, latency, and separate prompt time

`scripts/llm-call.sh` previously recorded only `model` and `call_id` on success
(item 25). It now records `prompt_tokens`, `completion_tokens`, `total_tokens`,
`latency_ms`, `prompt_ms` (server-reported prompt-processing time), explicit
`ttft_ms` (never aliasing `prompt_ms`; empty/`null` when unavailable),
`finish_reason`, `outcome`, and `role` on both success and failure paths, with
an optional local JSONL sink (`SWBP_LLM_TELEMETRY_OUT`) that stores no prompt
or reply contents.

## D-281 — 2026-12-22 — Standardized failure classification across reports and escalations

Edit-block mismatches, model endpoint failures, specification defects,
infrastructure errors, and test failures previously looked alike (item 14).
`scripts/failure_class.py` defines six canonical categories (`coding`,
`specification`, `infrastructure`, `model`, `test`, `unknown`) and avoids
automatic blame when evidence is inconclusive. `orchestrate.sh` attaches the
classification to escalation bundles (`package_escalation`) and non-zero
`run-exit.log` rows (`record_exit`). A row is classified from that run's own
stop message, plus the call log when a model call was in progress.

## D-280 — 2026-12-22 — Rechecks of accepted files share one test run

A recheck runs a file's own tests although the file did not change. Each one
started its own container, and the milestone verdict then ran the same tests
again. Lint, module and smoke checks still run per file, in place. The tests
now run together, before any coder call or stricter recheck, so no model builds
on a broken file. When nothing is left to build, the milestone verdict runs
them. If a shared run is red, or did not run every waiting test, each file is
rechecked alone, as before. If all of them then pass alone and nothing changed,
the first red verdict stands and goes to the flake rules (D-77). Tests that the
freeze changed never wait, and a killed run starts the recheck again.
A simulated ten-file correction fell from 30.6 s to 15.5 s (two runs each).
**Do not suggest:** skipping rechecks. In one Everything log, 19 of 196 failed.
Running files in parallel (backlog item 22) needs its own evidence first.

## D-279 — 2026-12-22 — Readiness asks for a full run only when one is needed

Two cases forced a full run that proved nothing new. A milestone verdict could
run every frozen test and still count as partial (Everything v62, 8 mapped plus
208 dependent tests, all 216). It now counts as full when the report shows a
clean pass of every frozen test and the whole app type-checks. And a commit
that changes only documentation no longer expires the result.
Documentation is Markdown, and only Markdown: at the top level, in `tasks/`, or
anywhere under `docs/`. The first version exempted every file under `docs/`. An
independent review broke an app by changing `docs/helper.py`, which the app
imports, and readiness still said ready. Location does not make a file a
document. A Markdown file is not exempt either when anything suggests that code
can reach it: its name or folder in any other tracked file (code inside `docs/`
included), a path or `.md` name built at run time, an import from the folder, a
link, a recursive search of any folder, or a built docs site. Every uncertain
case asks for the full run. A path that arrives from outside the repository is
not recognised.
The cost is measured: of 52 past documentation commits in Everything, 38 need no
new run. Vortex and Testchat search folders recursively, so theirs still do.
**Do not suggest:** adding file types or folders for convenience. pytest runs
`test*.txt` as doctests, and an SVG or HTML file may be served.

## D-278 — 2026-12-22 — A hung test is stopped and named

Only the 30-minute limit on a whole run caught a hang, and it named nothing.
Each test, with setup and teardown, now has 300 seconds (`SWBP_TEST_TIMEOUT`,
0 turns it off). The slowest passing test in any app takes 15 s. The timer is
Python's `faulthandler`, a C thread, so it also stops a hung regular expression.
In a task's own run the hung test is a failed test and goes back to the coder.
In a milestone verdict it stays "no verdict", because the rest of the suite
never ran, so the flake rules cannot accept it. A freeze whose red check hangs
is still refused, and now says which test.
**Do not suggest:** raising an exception inside the test. A test can swallow
it, and the shared browser is often unusable afterwards.

## D-277 — 2026-12-22 — A locked dependent is rechecked, not re-planned

Everything v94 repaired one file, but the locked service worker depends on it.
The planner listed both for re-planning, so the one-file path never fired. A
`no_edit_files` task reached only through a dependency now stays carried. It
is still re-planned when the freeze changes its tests, contract or
predecessors, and `--affected` still resets and rechecks it either way.
A carried plan can be the previous milestone's, so a carried task drops claims
on its own contracts that no active freeze changed. The plan gate refuses
them; the first simulated run of this change halted on exactly that.

## D-276 — 2026-12-22 — Show stacked briefs before the freeze

A brief without `(replaces)` is added to the earlier ones in the milestone
(D-230). Everything v93 passed the freeze and then halted at 3252 and 3546
characters. Refreeze now names each brief it adds to, with the joined size,
and rejects a stack the build would halt on. Replayed on 371 archived freezes:
102 are refused, all of them builds the planner already halts, and it misses
none. The one-file path used the newest brief alone and lost the one it was
added to; it now uses the same rule as the planner, and takes dependencies the
delta states.
**Do not suggest:** replacement by default. D-230 rejected dropping an
instruction the TPM did not retire.

## D-275 — 2026-12-22 — Approved wording survives a repair

The repair planner refused when a carried task differed from its frozen brief
or order, and handed the plan to the EM. In Everything v93 the EM then
reworded the corrected instruction as well. A carried task is now rebuilt
from the frozen brief and order, keeping its id, contracts and runnable tests.
When the EM does plan, `--repair-briefs` puts every verbatim brief back before
the plan gate. A committed plan is left alone, and a brief the EM revises
after a failed attempt still overrides the plan as before.

## D-274 — 2026-12-22 — Order repair keeps the order the plan has

D-64 needs one final task. When a plan had several ends, closure repair made
the file holding a browser test wait for all others. In Everything M2.2 that
built `sync-keystore.js` after the service worker that precaches it. The task
that already runs last now waits for the other ends, so no pair of tasks
swaps. The pass also adds the edge the gate asks for when a brief names a file
it does not wait for. The gate itself is unchanged.

## D-273 — 2026-12-22 — A stated test owner counts wherever it is stated

The pin gate accepts an owner in `contracts.test_mapping` or in the ERD-DELTA
mapping. The plan gate read only the first, so D-64 moved the other browser
tests to the final task and hid which file broke (Everything private sync
proof, M1, M2.1). It now honors both for the active milestone; a contract pin
wins, and an owner outside the plan is ignored. A row never takes a task's only
acceptance signal. In 180 archived plans that pass, 15 place tests on their
stated owner instead, and none loses a test.
Older owners stay in the frozen deltas, where 356 of 356 Everything tests have
one against 8 in `contracts.json`. `validate-plan.py --test-owners` lists them
and the pin gate offers them on a rejection. They are not applied by
themselves: a later change may have altered what the old test covers, so an
unpinned browser test still waits for the final task.
Limit: a test now runs as soon as its stated owner is built. If it needs a
later file, state that dependency or name the later file as owner.

## D-272 — 2026-12-22 — Read every spelling of a repair note

Everything v70 lost two repair notes to a leading `- `, and v72 to v85 kept
notes under a `## Repair strategies` heading. A note is now read with a
bullet, a number, bold, or no backticks, and a wrapped line belongs to it.
Every note an earlier spec delivered reads the same. Refreeze rejects a line
that looks like a note but cannot be read, an empty or second note for one
file, and a note for a file outside the milestone. The D-260 attempt limits
are untouched: a note still has to say something new.

## D-271 — 2026-12-22 — Compare names shared between parts before coding

Item 13 of the Everything findings: mismatched test ids and a wrong database
column reached the coder. Refreeze now compares each brief with
`contracts.ui` and with declared tables. A locked test id spelled another way
is rejected; one that nothing knows is a warning. SQL naming a column its
table lacks, or with unequal columns and values, is rejected. Tables come
from CREATE and ALTER statements in the source, tests and briefs, and from
`contracts.schemas` entries with the new optional `table` key. An undeclared
table gives no signal. The checks read text only and call no model.
Limit: in the archived M3.5 column failure the brief had every name right and
the coder bound a value to the wrong column. Only a test catches that.

## D-270 — 2026-12-22 — Reject an instruction the build would ignore

Briefs under a near-miss heading (Vortex v18 and v19, an Everything v94 dry
run), multi-file brief headings and `->` dependency lines (Everything v64 to
v66) all froze, then failed at planning or went unread. Refreeze now runs
`validate-plan.py --check-instructions` with the planner's own parsers and
rejects any brief, dependency or Task-order step they would drop, naming the
line and the accepted form. The same work found a parser fault: a hyphen in a
Task-order label (`T1 (proof-client.js)`) ended the chain, and 16 archived
freezes planned without an order their spec stated. The whole chain is now
read. A step without a brief here is placed by its path or unique file name.
Checked on 386 archived freezes: only the three that caused this are refused.

## D-269 — 2026-12-22 — Report every rejected check in one refreeze

Each preflight stopped the refreeze at its first finding, so one staging could
cost a failed freeze per mistake. Every preflight now runs, prints its
findings, and a single stop follows before anything is applied. A check whose
input is unreadable is skipped and named as NOT CHECKED. No check was relaxed.
Two checks can only be settled after the apply: a smoke check that already
passes, and exact parametrized node ids. A rejected staging or `--diff` run
previews them as warnings; after the apply both report together before the
rollback, so a second round is rare but possible.

## D-268 — 2026-12-22 — Tell a load-only failure from spec drift

Everything halted as drift on a docs-only commit: four mapped UI tests failed
under full-run load and passed 28/28 alone. D-77 re-ran only unmapped tests,
so a mapped failure went straight to an EM drift consult that could reopen a
passing task. Failing mapped tests now also run alone twice, then the verdict
scope runs once more in the same order. If any of that fails, it is drift as
before, and the first repeat stops the re-runs. If all of it passes, the run
still halts red, named load-only, with no model consulted and nothing changed.
**Mapped tests are never accepted on re-runs.** Success needs a complete green
verdict in a later run, which records the occurrence in the flake ledger. A
second load-only failure at one spec, or the D-111 threshold, goes to the TPM.
Alternative rejected: continue automatically as D-77 does for unmapped tests.
That would relax acceptance for the behavior a milestone is building.

## D-267 — 2026-12-22 — A rebuild rechecks accepted files before rewriting them

After `swbp cancel` the empty-state guard requires
`SWBP_REBUILD_FROM_SCRATCH=1`, and that sent every file in the milestone back
to the coder. Everything v92 regressed four verified sync files this way. The
rebuild still discards task state, but a file whose bytes match the last
success, the live checkpoint or one archived by `swbp cancel` runs its full
current acceptance first. It is recoded if that fails, or if a later freeze
names it or changes its instructions (D-266). Without matching evidence it is
recoded as before. Rebuilding a spec that already succeeded stays a full
rebuild. Before an app's first success, a rebuild now also resets live tasks.
Do not suggest: trusting archived results without rerunning acceptance.

## D-266 — 2026-12-22 — Deliver corrected instructions for passing files

D-249 and D-264 recheck a file that already passed instead of recoding it.
Both trusted the hand-declared `changed_files`, which is only read when
contracts are staged. A corrected brief or repair note for a passing file was
therefore dropped: the old bytes passed the tests that had missed the fault.
Testchat v139 and Vortex v50 both froze real undeclared corrections. The
builder now compares each file's briefs and repair notes with those in force
when it was accepted. Changed text goes to the coder. Restated text does not.
A file still waiting for its recheck keeps its lock through a second freeze.
Edit scope is unchanged: `no_edit_files` and undeclared files stay locked, and
a correction that cannot be delivered is named in a warning.

## D-265 — 2026-12-22 — Recognise a finished milestone from history

Vortex v50 finished in the VM, but an October checkpoint left on the host
refused every later refreeze as mid-milestone. A checkpoint is now finished
when the newest boundary is a success and it holds no tasks, or its recorded
spec is older than that success. The next refreeze archives it under
`.git/swbp-stale-*` and keeps the preview files. Tasks of the same or an
unknown spec still hold their builder.
Boundaries are read across every merged branch, not the first parent alone.
A milestone finished through a pull request (merged or squashed) releases its
builder. A merged unfinished freeze keeps its builder, where before it did
not. Lines that disagree about the builder at one version stop.

## D-264 — 2026-12-19 — Keep passing files through a repair re-plan

Everything v92 regressed passing sync files after a repair re-plan reworded
their tasks, and a manual restore was needed. D-249 rechecked a completed
task only when its plan entry was unchanged. Now a refreeze also locks a
completed task whose accepted bytes are unchanged and that no newer freeze
names directly. It is rechecked first, and goes to the coder only if its
current acceptance fails. A file the new freeze names is rebuilt as before.

## D-263 — 2026-12-19 — Resolve the model endpoint once per run

Everything M3.5 EM consults failed their smoke test while the coder worked.
The probe sourced models.env into the orchestrator and replaced the run's
exported port with a stale one. The run now resolves host and port once,
for every seat. The probe reads only the EM model name, in a subshell. Its
failure names the URL, the port's source and the model. Reading the live
port from Vortex stays with the unmerged Vortex seat work (D-243).

## D-262 — 2026-12-19 — Read every file in a dependency list

An Everything M3.5 DAG line listed several dependencies and only the first
became an edge. A `depends on` statement now accepts a list joined by commas
or "and", and every listed file is an edge for synthesis and the EM's
compacted packet. A listed file outside the inventory is refused loudly.

## D-261 — 2026-12-19 — Halt on an over-long verbatim brief

Everything v92 froze a 2591-char brief. The synthesized plan failed the
plan gate and the EM fallback paraphrased every brief. Refreeze now rejects
a staged verbatim brief over `MAX_BRIEF_CHARS`, naming it and its length.
Synthesis exits 3 when an accumulated brief exceeds the limit, and the run
halts for the TPM. Other synthesis refusals still fall back to the EM.

## D-260 — 2026-12-17 — Bound automatic repairs by output within a milestone

Everything M3.4 reached 33 attempts on one file. Accumulate failed coder
attempts per output path in the active checkpoint. A new spec, task ID,
error, dependency or test cannot reset this count. Allow one same-spec
retry with fresh feedback. After two failures, require revised instructions.
After four, require a later frozen diagnosis and a new strategy. At six,
stop model edits on that path. Existing committed outputs may still pass
the normal acceptance gates after a correction. See docs/ESCALATION.md.

## D-259 — 2026-12-17 — Verify delivery of repair instructions

Everything M3.4 v81 and v82 had owner-specific repair strategies outside
the verbatim coder briefs. The repair gate read them but the prompts omitted
them. Inject owner-specific directions at final prompt construction regardless
of planner or brief override. Check the saved prompt against the current
directions and brief before authorizing a normal or prefetched call.
Only foreground admission may unlock an exhausted repair history.

## D-258 — 2026-12-17 — Follow main at milestone boundaries

Apps adopt origin/main on the first freeze following success or explicit
local cancellation. A builder without origin uses local main. Keep the
resolved SHA in the existing ref field so hooks, VM handoff, readiness and
app workflows agree. Track main automatically even for legacy SHA pins.
Preserve ancestry when merging Blueprint changes already used by apps.
The freeze commit and runtime checkpoint bind all repairs and retries.
A conflicting revision, unavailable upstream or missing ancestry stops a
new freeze. Review completed work using the recorded version. A worktree
writer lock prevents concurrent cancellation during a build.

## D-257 — 2026-12-17 — Attribute generated plans to their actual author

Everything M2.2 exposed a broker refusal on a one-file replan. A mechanical
merge of carried tasks or a trivial subtree has no EM prompt or reply.
Commit it as pipeline work. Keep the EM evidence requirement whenever a
model produced the plan.

## D-256 — 2026-12-17 — Diagnose the attempted brief

When the EM revisits a task, supply the version-matched brief override used
by the coder in the consult entry. Ignore stale overrides. Ask for the
observation that distinguishes a new diagnosis from the unsuccessful one.
The frozen plan remains intact. Prompt quality still needs live evaluation.

## D-255 — 2026-12-17 — Check basic behaviors separately

Everything M2.1 passed a multi-edit test while a standalone creation lost
its text. Track distinct named baseline tests in opt-in module boundaries,
using the existing producer verdict and ownership rules. Seven changed
test families under one owner prompt a decomposition review. This advisory
is a signal from the incident, not a maximum module size. Check real
assertions through review and D-251 mutations.

## D-254 — 2026-12-17 — Retain failed repairs across refreezes

A task's strike counter correctly resets with its brief. This allowed
the same restore failure to survive repeated refreezes. Track exhausted
mapped failures by file and exact test ID outside the per-task reset.
Escalate through the existing TPM path on the second distinct exhausted
spec. Never count unrun tests as passing. See docs/TESTING.md.

## D-253 — 2026-12-13 — Harden readiness evidence, participant integration scope and milestone assessment

Isolate each critical mutation phase (baseline, probe, restore) in its own
fresh clone and `.cache` directory, requiring the restored implementation to
pass again before reporting `detected`. Bind `--review-legacy` to the verified
candidate (`tested` or `finalized`), the legacy report SHA-256 digest and a
mandatory `--disposition` reason. Transfer both `.measurement/legacy-v<N>.json`
and `.measurement/assessment-v<N>.json` during `vm-sync land`, verifying their
association with the landed tip while stripping any VM-side host checks or
dispositions.

Extend `contracts.integration_tests` with optional `participants` so changing
any participating module triggers the integration test in the milestone verdict.
Report changed files, still-valid evidence (with actual mutation detection
counts) and required reruns when readiness becomes stale. Persist full/fallback
verdict history in `.measurement/readiness-history.jsonl` and generate a
7-metric milestone effectiveness assessment (`metrics-report.py`) that requires
positive acceptance evidence for first-attempt coder success, separates EM
response validity from intervention resolution, reads checksummed readiness
records, and reports unavailable measurements as unknown (`null`) rather than
zero.

## D-252 — 2026-12-13 — Keep freeze ownership warnings in milestone scope

Use the last successful spec as the boundary for earlier ownership and
inventory. Include runtime-only families once sandbox collection supplies
them. Keep diff inspection static and keep the pin gate independent.

## D-251 — 2026-12-13 — Require product readiness and test declared defects

The strict readiness command blocks product handoff on incomplete or
stale evidence. Protected app pushes require the actual checked-out tip
and its local readiness evidence. Scoped engineering work can continue.
Local hooks cannot enforce external server actions.

A frozen critical mutation names an exact test and a one-line edit.
Run a passing isolated baseline and require an assertion in that test
after the edit under the standard sandbox. Preserve the outcome with
the initial full verdict through VM landing. Apps without declarations
keep their existing suite. The TPM selects the critical behaviors.
See docs/TESTING.md for deployment scope and limitations.

## D-250 — 2026-12-13 — Preserve task identity across repair plans

Testchat freezes ea21488 (v142) and 7d97a69 (v141) reordered local brief
labels. Both previously sent deterministic repairs back to the EM. Resolve
dependencies by file and reserve the prior plan's task IDs before assigning
IDs to new files. When a locked file gains a new prerequisite, refresh its
plan and dependents while preserving the edit restriction. Carried tasks
still require agreement with the prior plan.

An integration declaration counts as a pin at freeze and synthesis. Explicit
ownership takes precedence over prior placement for re-emitted tests. Only
an exact runnable test from the prior plan may fall back to that placement.
Unknown ownership, contradictory carried work and invalid graphs still
require intervention. The ordinary final validator remains in force.

Both archived repairs passed validation without model calls. They retained
all five and six prior task identities respectively, and all 14 and nine
still-collected prior tests. These checks cover planning only.

## D-249 — 2026-12-13 — Shared behavior and corrective builds

Testchat exposed a gap between passing one-file tests and preserving
documents during web search. The TPM names feature interactions under
`contracts.integration_tests`. The gate validates frozen families, enforces
consistent ownership and includes them in the verdict for participating
owners. Declaring coverage is still a design responsibility.

A finalized full candidate can gain a local host check through
`swbp readiness --app APP -- --require-host browser`. It stays incomplete
until the operator records `--host browser pass` after verification.
This is additive and scoped to the readiness record. Use frozen
`host_checks` for a standing requirement across builds and machines.

Before a corrective freeze, inspect rejected downstream edits. Run
`swbp restore-rejected --app APP -- T7` in the run checkout to restore
an existing file before writing anchors against its prior contents.
It verifies the escalated task, pre-task revision, unchanged rejection
digest and coder history, then records a separate restoration commit.
Restoration is explicit because some repairs intentionally target the
rejected bytes. New files and intervening human edits need separate review.
Matching accepted tasks rerun acceptance without another coder call.
Changed fingerprints or outputs still require normal processing.

Qwen4 stays in both seats by operator selection. Keep model names in local
configuration. After EM consultation, repeated identical lint, mypy or
assertion evidence paired with a transient verdict goes to the TPM.
Other environmental verdicts retain operator review. Invalid diagnoses
retain their halt with evidence packaged for triage.

## D-248 — 2026-12-12 — Preserve module behaviour across milestones

An unchanged export name can hide a change from strings to records. Extend
the D-238 pilot with TPM-authored promises and independently named producer
and consumer tests. Store them by owner outside the active export inventory
so a smaller milestone retains the obligations. Validate references at
freeze and run their frozen families when the plan touches either side.
Tests supply the evidence. The builder cannot infer compatibility from prose
or detect undeclared callers. Existing apps can adopt this incrementally.

## D-247 — 2026-12-12 — Record readiness separately from engineering success

The CEO requested implementation of the candidate readiness proposal.
Observe the initial frozen verdict and its actual scope before flake triage.
Bind the result to the committed inputs and publish readiness only after
successful finalization. The conductor checks the latest record on the host.
Supplemental checks are named in the frozen spec. Legacy anomalies require
engineering review. No change to D-112 success, retries or D-212 advisory
status. This is an engineering record under the trusted-host model.
See docs/TESTING.md for commands, invalidation and limits.

## D-246 — 2026-12-12 — Follow native bridges and server launches in the scoped verdict

Follow asset references through imported Python helpers and Uvicorn
module targets through the local import graph. If a native source lacks
a reachable reference, a header changes, or a recognized server target
cannot be resolved, use the existing D-191 full-run fallback. Tests in
a shared fixture subtree may all run. This trades time for coverage.
This covers the observed SoundRoom, Testchat and Everything paths.
It does not model every subprocess, runtime import or build system.

## D-245 — 2026-12-12 — Bind completed tasks to the output that passed

Record an output hash alongside the live plan fingerprint. Verify the
same bytes before and after acceptance and again at ledger recording.
For a changed or unstamped live output, run the task checks first, without
a model call, prefetch or model commit. Use the existing failure path
if the repair fails. A missing output cannot supply evidence.
Restore the matching hash from durable history. The ledger format and
the final mapped or full test verdict are unchanged.

## D-244 — 2026-12-12 — Report only observed pre-implementation failures

Compare the selected IDs, runner status, report counts and test phases before
claiming a red run. Treat incomplete runs as inconclusive under D-75. An
ordinary call failure establishes execution, not why the assertion failed.
M35 may use early passes only for the corresponding file, resolved from
the contract or the current ERD delta. Conflicting owners supply no exemption.
Keep the unsafe or unreadable report halt and the no-edit exception.

## D-242 — 2026-12-12 — Engineering owns readiness for product review

The conductor selects `--full-suite` for acceptance candidates and checks
for a clean result on the revision being demonstrated. This handoff
procedure preserves scoped engineering runs (D-112) and existing exit
codes. Keep detailed diagnostics with engineering. The CEO evaluates
the running app and resolves business tradeoffs.

## D-241 — 2026-12-12 — Verify promised names before accepting a module

The CEO delegated the D-238 wildcard decision to engineering. An unresolved
JavaScript star cannot stand in for a required export. Return the missing
names to the normal repair loop. An unrelated star is harmless when every
promised name is accounted for. Extra names retain their warning.

## D-240 — 2026-12-10 — Verify individual test cases before recording retirement

A successful pytest collection supplies exact case IDs. When suite collection
fails or returns too few IDs, retry edited files with previously collected
parameter cases individually in the sandbox. If collection still fails and
only a bare family is visible, record its missing individual cases as
unconfirmed. Keep the same conservative task invalidation and freeze handling
for these cases until there is evidence. A completed collection that loses
a case, or removal of the file, still records retirement.

## D-239 — 2026-12-10 — Run shared-setup siblings in the milestone verdict

**Status:** APPROVED by the CEO 2026-12-10 (reopened deferred backlog fixes).

A shared fixture or import edit can affect every case in a file. A case
already present under the same ID whose function is unchanged runs in the
final verdict without requiring an additional owner. New cases, edited
functions and files lacking comparable source retain conservative ownership.
Earlier deltas keep their original behavior. Separate the two sets at freeze
time so a missing owner can never be used as evidence that a test is unchanged.

## D-238 — 2026-12-09 — Architecture first: an app's modules are designed, frozen, and checked at their own step

**Status:** APPROVED by the CEO 2026-12-09 (after review of PR #6). Light version of `docs/proposals/architecture-first-2026-12-06.md`
(items 1, 5 and 6), run as option A of
`docs/proposals/architecture-first-pilot-2026-12-06.md`.

**Decision:** For a new app (or a milestone that adds a module), the TPM
designs the architecture before the spec, the CEO approves its shape, and the
pipeline checks each module's interface at the task that builds it.

1. **Designed in the standing ERD.** `ERD.md` gains two sections:
   `## Modules`, a table with one row per module (file, its job in plain
   words, the data it owns, what it offers other modules, what it depends
   on), and `## In plain words`, a short summary for the CEO. Modules follow
   the product's real concerns (a data store, a backup, each screen, the
   wiring), never the coder's limits. About 5–8 for a small app. It covers
   ownership and interfaces only, not screen layout, so it stays stable
   while the design iterates.
2. **CEO checkpoint: approve the shape.** The TPM shows the plain-words
   summary before the first freeze. This is a conversation step in the TPM
   seat, not a gate: the freeze still auto-applies on green preflights
   (D-121).
3. **Frozen interfaces.** `contracts.modules` maps each module file to the
   names it offers (`{"src/static/store.js": {"exports": ["listTasks",
   "moveDayToPast"]}}`). Every key must be in `contracts.files` (the D-179
   membership check); it merges by key with a `remove.modules` tombstone
   (D-228). Changing it is an explicit refreeze, as for the prototype
   (D-235).
4. **Checked at the producing task.** After a coder task, before its mapped
   tests, `orchestrate.sh` extracts the file's exported names with
   `code_surface.py` (D-236) and fails the attempt if a contracted name is
   missing, naming it ("store.js does not export moveDayToPast, which the
   architecture promises"). That evidence reaches the retry (D-232) and the
   catch ledger as `module-contract`. Extra exports are a warning, not a
   failure. Languages first: JavaScript and Python.
5. **One test module per behavioural module.** The TPM pins at least one
   standalone test to each module with behaviour, so a broken module fails
   at its own step. End-to-end browser tests stay the final gate.
6. **Opt-in for the pilot.** All of this applies only when
   `contracts.modules` is present. Whether it becomes the default for new
   apps is decided after the pilot.

**Sizing (D-60 stays law).** One task per file and the coder sizing profile
are unchanged. When a designed module is too big for one D-60 task, the TPM
does not split the module: it builds the module across successive milestones,
each adding to the file through an edit-mode brief (already allowed, D-133),
and records the conflict in `## Modules`. Each recorded conflict is evidence
for the coder benchmark (`docs/proposals/capable-local-models-2026-12-06.md`,
B5), not a reason to cut the module.

**Pilot.** One new small UI app (about 3 screens and a data store), with the
CEO naming the app and the TPM seat (D-139). Compared with Everything M2:
freezes to `[success]` (about 40), coder attempts per task (68 task commits;
T11 took 7), TPM round-trips, post-success fixes, and the CEO's verdict
against the prototype.

**Alternatives considered:** (a) Several ordered tasks on one file ("cut
tasks, not modules", option B of the pilot plan). Deferred: it changes the
plan gate, the lane gate, fingerprints and the completion ledger; do it only
if the pilot shows modules routinely too big for one task. (b) A separate
`ARCHITECTURE.md` artifact. Rejected: the standing ERD already owns
architecture and the file inventory. (c) Exact interface matching (extra
exports fail). Rejected for now: it would fail on harmless helpers; a
warning shows them. (d) A separate architecture milestone. Rejected: it is
one step with one checkpoint inside the first milestone.

**Reason:** Everything M2 was split into 15 files to fit the coder where its
natural shape is about 6, and most build stops happened at the seams: a wrong
export, a function the store did not provide, mismatched `data-action` values,
a drop event read in the wrong shape. Each was an interface fact. Fixing
interfaces at design time and checking them at the step that produces them
stops those failures where they start, instead of as dozens of browser-test
failures at the last task.

**Do not suggest:** Deriving the module split from the coder's limits;
splitting a module only to fit D-60 sizing; failing a task on extra exports;
letting the coder or EM edit `contracts.modules`; making the CEO checkpoint
a gate.

**Build, once approved (about 2–3 days):** TPM-ROLE.md (the architecture
step, the two ERD sections, the sizing rule); `contracts.schema.json`,
`contracts-merge.py` and the D-179 check (`modules`); `code_surface.py`
(export names); `orchestrate.sh` (the module gate and its catch); selftests
for each, shown failing first; a CEO-PLAYBOOK note for the checkpoint.

## D-237 — 2026-12-06 — A live CEO dashboard per app

**Status:** APPROVED by the CEO 2026-12-06 (in session: "a new dashboard that
actively covers the stage and status … CEO brief kind, not super
technical"; item 1 of the blueprint work list).

**Decision:** `scripts/dashboard.py` writes
`<app>/.measurement/dashboard.html`, a self-refreshing page (every 15 s) in
plain language. It answers, in order: where are we (stage, milestone, step
progress), is it on track (on track, slower than usual, stuck), what is
happening now, why it is slow, does the CEO need to do anything, and what has
happened. Its sources are what the pipeline already writes: the `[refreeze]`,
`[plan]`, `[task]` and `[success]` commits, the run lock, `timings.tsv`,
`run-exit.log`, task status and `.lastfail`, the escalation batch, VERSION
and the plan. `orchestrate.sh` rebuilds it at every `mark` and on exit, and
`refreeze.sh` after a freeze. `swbp dashboard --app <app>` builds it on
demand (`--open` opens it). `SWBP_DASHBOARD=0` turns it off. "Stuck" means no
progress for 10 minutes, or a stop waiting for a person. "Slower than
usual" means more than twice the median plan-to-success time of the app's
earlier builds.

**Reason:** The CEO kept having to ask "what's the status, why is it
delayed, why is it taking so long". The answers existed only in logs and git
history meant for engineers.

**Alternatives considered:** (a) A hosted artifact page. Kept as an option
for viewing away from the machine; the local file needs no network and no
publishing. (b) A terminal status command. Rejected as the main surface: the
CEO should not need a shell. `status.sh` stays the engineer's view.

**Do not suggest:** Letting the dashboard gate or fail a run; showing node-ids
or D-numbers on its front page (the details sections hold the evidence).

## D-236 — 2026-12-06 — The coder sees its dependencies, what to keep, and its language's conventions

**Status:** APPROVED by the CEO 2026-12-06 (in session: items 2 and 3 of the
blueprint work list).

**Decision:** Three additions to every coder prompt. The new
`scripts/code_surface.py` reads source files without running anything.
1. **Dependency interfaces.** `interface_context` pastes each file the task
   depends on (its plan `depends_on`). A file up to
   `SWBP_INTERFACE_FULL_LINES` (150) goes in whole; a larger one as its
   surface: JS exports and call shapes, Python signatures, HTML ids and
   data-* values. The total is capped at `SWBP_INTERFACE_CHARS` (12000).
   The coder is told to call them exactly as defined and not to edit them.
2. **Keep-list in edit mode.** `coder_instr` lists what the file already
   defines and wires (functions, classes, event listeners, action cases),
   capped at `SWBP_KEEP_CHARS` (3000): "keep every one of them working
   unless the brief says to remove or change it".
3. **Language conventions.** `coder_conventions` picks a short block by the
   task file's extension (Python, JavaScript, HTML, CSS). `coder.md` keeps
   only the rules common to all languages.

D-116 (the coder gets no contracts) and D-133 (briefs never restate carried
behavior) are unchanged. These are file facts the shell reads, not brief
text.

**Reason:** Everything M2's build stops were mostly at seams. `app.js`
called `moveDayToPast`, which `store.js` did not export; `rows.js` and
`app.js` disagreed on `data-action` values; `frog.js` sent a drop as one
object that `app.js` read as two values. Each fact was in a file the coder
never saw. A later step also dropped step 2b's frog wiring from `app.js`
(v24). And `coder.md` asked for type hints, pydantic and logging on
JavaScript, HTML and CSS files, 10 of the milestone's 12.

**Alternatives considered:** (a) Paste every dependency in full. Rejected:
`app.js` and `store.js` are about 420 lines each, and the surface carries what
a caller needs. (b) A gate rejecting an edit that deletes a kept symbol the
brief does not name. Deferred: it is a new gate (rule change). The prompt
list goes first, and the gate follows if drops continue.

**Do not suggest:** Pasting the frozen tests (INV-1); letting the coder edit
a dependency it was shown.

## D-235 — 2026-12-06 — The design prototype is a frozen spec artifact the coder sees

**Status:** APPROVED by the CEO 2026-12-06 (in session: item 4, "the
prototype as a frozen artifact"; direction in
`docs/proposals/ui-app-blueprint-2026-12-06.md`).

**Decision:** `prototype/` joins the spec artifact policy
(`spec_artifacts.py`). `refreeze.sh` shows it in the freeze diff, installs
it under `scripts/.approved/prototype/`, hash-pins every file in
`frozen-manifest` and commits it, the same path as `captures/`.
`contracts.prototype_refs` maps a source file to the prototype files it
must match. Every path must be a staged or frozen prototype file (checked at
freeze), and every key must be in `contracts.files` (the D-179 membership
check). It merges by key (D-228) and has a `remove.prototype_refs`
tombstone. `orchestrate.sh` pastes the referenced files into that file's
coder prompt as the CEO-approved reference, within `SWBP_PROTOTYPE_CHARS`
(default 16000). `tpm-view.sh` includes the prototype. The frozen tests
remain the acceptance authority.

**Reason:** Everything M2 passed 141 frozen tests yet differed visibly from
the prototype the CEO approved. The coder only ever saw its brief. A UI's look
and structure are exactly what briefs and tests capture worst and a
prototype captures best.

**Alternatives considered:** (a) Ship the whole prototype to every task.
Rejected: it costs context on tasks it has nothing to do with. The TPM maps
what each file must match. (b) Visual-diff acceptance against the prototype.
Deferred: worth doing, but it is a new gate. The CEO's acceptance check
(stage 6) compares against the prototype for now.

**Do not suggest:** Treating the prototype as a test oracle; letting the
coder or EM edit it (it is a frozen spec artifact).

## D-234 — 2026-12-06 — The EM can fix an earlier task's brief without a refreeze

**Status:** APPROVED by the CEO 2026-12-06 (in session: item 3, "EM brief
fixes without a TPM refreeze").

**Decision:** A `brief_wrong` diagnosis may name `brief_task`: the task whose
brief is wrong. In a task consult it must be the consulted task or one it
depends on, transitively. In a drift consult (all tasks passed, the verdict
run failed) it may name any task. `validate-plan.py --diagnosis` enforces
this. The shell stores `revised_brief` as that task's override, counts the
revision against that task's `MAX_BRIEF_REVISIONS`, and reopens the task.
The task loop then runs it again before the failing task; after a drift
consult the run exits for resume. A task consult now also receives the
entries of the tasks it depends on (`upstream-tasks`). A spec defect
(`contract_or_test_wrong`) still goes to the TPM.

**Reason:** everything v24, v25 and v27 were TPM repair freezes for a fault in
T11's brief (`app.js`) that surfaced on T12 or in the verdict run. The consult
could only rewrite the consulted task's brief, and a drift `brief_wrong` went
straight to the TPM. Each round cost about 20 minutes and a frontier call,
for a fix the local EM could state.

**Alternatives considered:** (a) Re-run the whole subtree from the revised
task. Rejected for now: the verdict run already re-checks the dependents,
and re-running them all costs coder calls on unchanged briefs. (b) Let the
EM name any task in a task consult. Rejected: only an earlier task in the
chain can cause a task's failure, and a free choice invites misattribution.

**Do not suggest:** Routing a brief fault to the TPM because it surfaced on
a later task; letting brief_task bypass the per-task revision cap.

## D-233 — 2026-12-06 — Every plan revision keeps the milestone's required tests; repair freezes synthesize mechanically

**Status:** APPROVED by the CEO 2026-12-06 (confirmed after review of commits `03023e0`, `d12127a` and `87073d8`).

**Decision:**
1. **Gate (`d12127a`).** `validate()` rejects any plan, first emission or
   revision, that leaves a runnable test of the frozen milestone scope
   (`runnable_milestone_ids`, the D-124 slice) unmapped: "required milestone
   tests missing from the plan". A revision may move a required test to
   another task, never drop it. Both re-plan prompts (decomposition-wrong
   and drift) now name those tests (`required_milestone_ids`), and
   `em-plan.md` says the same. Previously a revision could swap a required
   parameter case for another and pass.
2. **Procedure (`87073d8`).** A repair freeze (subtree mode) first tries
   mechanical synthesis from the frozen TPM briefs, dependencies and pins
   (`--synthesize-plan --repair PRIOR SCOPE`), before any EM call. It
   refuses, and falls back to the bounded EM path, if it would renumber a
   task, change a carried task, drop a carried test, or touch a task outside
   the inventory. Its output still goes through the plan gate.
3. **Fix (`03023e0`, no rule change).** Gate-owned placement groups moves by
   pinned owner. The old loop sent every misplaced test on a task to the
   last owner it looked up, and each validation moved them again. This was
   everything v24's T6 (hold, rows and screens tests all on T6), and the
   reason its placement never settled in `tasks/plan.json`. Replayed on v24:
   each module's tests land on their own task, and a second validation
   leaves the file unchanged.

**Reason:** everything v24–v28 spent most of its time in repair rounds. A
plan revision could silently drop required coverage, and every repair freeze
paid for an EM plan call even when the TPM had supplied complete briefs.

**Do not suggest:** Letting a revision drop a required milestone test "to get
the plan through"; repair synthesis that renumbers or rewrites carried tasks.

## D-232 — 2026-12-06 — A coder retry carries new information, or it does not happen

**Status:** APPROVED by the CEO 2026-12-06.

**Decision:** The first coder retry (`MAX_TASK_STRIKES`, D-70) happens only
when the failure evidence gives the coder something new to act on. That
means any gate that quotes its problem (lint, mypy, smoke, edit-apply,
reply format), or a test failure with an error message, an implementation
frame or a browser page error. A failure that is only timeouts, bare
outcomes or "no verdict", and a failed model call, go straight to the EM
consult (`evidence_is_informative` in `fail_attempt`). The evidence a retry
carries is also richer:
- **More detail.** `test-verdict.py` quotes up to 5 failures, 600 characters
  each, within `SWBP_RETRY_EVIDENCE_CHARS` (default 3000, was a fixed 900).
- **Browser errors.** A read-only builder plugin, `swbp_page_errors`, mounted
  at `/swbp-plugins` by `sandbox-run.sh` and loaded with `-p`, records
  browser page and console errors per test. The verdict quotes them.
- **The previous attempt.** The retry brief includes the previous attempt's
  own diff (`.lastdiff`, `SWBP_RETRY_DIFF_CHARS`, default 4000). It is
  cleared wherever `.lastfail` is.

**Reason:** The CEO's rule and CLAUDE.md's cardinal rule say a failed call is
never re-run without a change. The ladder's retry appended the failure, but
that was often a 900-character timeout. For a browser task, the retry
received no more than the attempt that failed. everything v26: `app.js` threw
a `ReferenceError` at load, and the cause reached neither the coder nor the
EM. Every test reported a 30-second locator timeout.

**Alternatives considered:** (a) `MAX_TASK_STRIKES=1` for every failure.
Rejected: a lint or edit-apply error quotes its exact cause, and a retry
fixes it cheaply without an EM call. (b) A `pageerror` assertion in the
tests. Rejected: tests are TPM-authored and frozen (INV-1). The plugin only
observes and never changes an outcome.

**Do not suggest:** Retrying on a timeout-only or no-verdict failure "in case
it was flaky" (D-77 triages flakes at the verdict, not by re-asking the
coder); letting the plugin fail, skip or alter a test; mounting the plugin
directory writable.

## D-231 — 2026-12-06 — Onboarding and Step 0 admit models by the seat check

**Status:** APPROVED by the CEO 2026-12-06.

**Decision:** `BLUEPRINT.md` Step 0 and `new-project.sh`'s preflight use the
D-209 admission test. A model must be loaded, and each mapped seat must pass
`seat-check.sh coder` / `seat-check.sh em`. Step 0 no longer requires an
empty `reasoning_content`. `new-project.sh` no longer probes the first listed
model with a 5-token call. A seat that is not mapped yet is reported with
the command to run, and app creation continues. The skipped check is never
reported as an admission.

**Reason:** D-209 made Rule 1 an admission test: a reasoning model is fine
when its backend delivers a complete artifact in `content` within budget.
Step 0 and the onboarding probe still enforced the older rule. They refused
any reply with text in `reasoning_content`, and the 5-token budget could
refuse a model that passes the real seat check (review of `2d846bc`).

**Alternatives considered:** (a) Require both seats mapped before an app can
be created. Rejected: onboarding tells the CEO to map seats after creation,
and `orchestrate.sh` already halts on an unmapped role (D-52/D-53). (b) Keep
the probe with a larger budget. Rejected: it would still test the first
listed model, not the mapped seat, through a path that is not `llm-call.sh`.

**Do not suggest:** Reinstating a "reasoning_content must be empty" check;
probing a model outside `llm-call.sh` as an admission decision.

## D-230 — 2026-12-06 — A brief can declare that it replaces earlier briefs

**Status:** APPROVED by the CEO 2026-12-06.

**Decision:** One function, `validate-plan.py:active_brief_segments`, decides
which coder briefs are in force across the active freeze range. Plan
synthesis and the EM's active ERD context both use it. A later freeze's brief
for a file is appended to the earlier ones, as before. It replaces them
instead when its freeze is planning-only (the existing B3 rule) or when its
heading is labeled `(replaces)`, e.g. `### T11 — src/static/app.js
(replaces)`. A segment identical to one already in force is not repeated.
`TPM-ROLE.md` teaches the label.

**Reason:** everything v23..v28 stacked five `app.js` briefs onto the EM
context. v25, v27 and v28 each restated the whole change ("Restore…", "Fix…",
"Verify…"), and em-context reached 75–95 KB against its 65 KB budget. All six
freezes were behavioral, so no rule could tell a replacement from an
addition. v24's brief was a real addition to v23's. Separately, synthesis
already let a planning-only restatement supersede, but the EM context kept
both copies, so the EM was shown briefs the plan no longer held. Replayed on
v23..v28 with the label on the repair briefs: the active ERD context drops from
31,514 to 24,542 bytes. Unlabeled, it is unchanged.

**Alternatives considered:** (a) Keep only the newest brief per file.
Rejected: it drops real incremental instructions (v24 added frog wiring on
top of v23's step 3). (b) Guess replacement from text similarity or
phrasing. Rejected: not mechanical, and a wrong guess silently drops work.
(c) Change only the EM view. Rejected: the plan and the EM's view of it would
then disagree.

**Do not suggest:** Dropping briefs by age or similarity; letting the EM
context and plan synthesis use different supersession rules.

## D-229 — 2026-12-06 — Per-task acceptance stops a red run after a few failures

**Status:** APPROVED by the CEO 2026-12-06.

**Decision:** Per-task acceptance runs its mapped tests with
`pytest --maxfail=$SWBP_ACCEPTANCE_MAXFAIL` (default 3; 0 turns it off).
`test-verdict.py` accepts the shortened report as a RED verdict only when
pytest exited 1 and at least that many records failed or errored. The
failing set then ends in a `MAXFAIL:<n>` token. The D-210 progress rule
treats a capped set as a prefix: a drop from a capped run to an uncapped one
is progress, and two capped runs are not. The milestone verdict, its flake
triage and the full-suite check run uncapped.

**Reason:** everything v26: `app.js` crashed at load, and acceptance of the
final task ran all 49 mapped Playwright tests to their 30-second timeouts,
14+ minutes before the run was killed. Every one of those failures had the
same cause. Three failures are enough to send the task back to the coder.

**Alternatives considered:** (a) A `pageerror` fixture that fails a browser
test on the first page error. Rejected: fixtures live in the frozen,
TPM-authored suite (INV-1), and a plane-injected plugin would reach into
tests the TPM owns. (b) Capping the milestone verdict too. Rejected: D-77
flake triage and DRIFT routing need the whole failing set. (c) Relaxing
the coverage check for any red report. Rejected: only a run the shell
capped may omit tests; the same short report without the cap is still
incomplete evidence (D-189).

**Do not suggest:** Letting a capped report produce a green verdict;
capping the milestone verdict or the full-suite check; comparing capped
failing sets as if they were complete.

## D-228 — 2026-12-06 — contracts.test_mapping merges by key

**Status:** APPROVED by the CEO 2026-12-06.

**Decision:** `contracts-merge.py` merges a staged `test_mapping` onto the
standing one by key, instead of replacing it. A staged pin adds or re-pins one
node-id, and every standing pin the delta does not name is carried. Keys match
on family (D-116), so a re-spelled key (`name` vs `name[chromium]`) replaces
the standing spelling. A new `remove.test_mapping` tombstone (D-137 shape)
drops a standing pin. It must name an existing pin and may not also be staged.
Omitting `test_mapping` still carries it whole, and staging `{}` still clears
it (D-136/D-179).

**Reason:** everything v25 staged its 8 new `test_ui_frog` pins, the shape
`TPM-ROLE.md` teaches for every other contract family ("include only the
entries this milestone CHANGES or ADDS"). The wholesale replace silently
dropped the 8 carried module pins of `hold.js`, `rows.js`, `screens.js` and
`toast.js`. The `contracts-merge.py` docstring already said the carried
accumulators "merge like the id-arrays do"; for `test_mapping`, the code did
not.

**Alternatives considered:** (a) Keep the wholesale replace and tell the TPM
to restate every pin. Rejected: it is the full-file-return shape D-136
rejects, and a forgotten pin is lost silently. (b) Drop carried pins whose file
leaves the inventory during the merge. Rejected by D-179's rule: stale entries
fail by name at the freeze door (`check-spec-delta.py`), and the TPM retires
them explicitly.

**Do not suggest:** Replacing `test_mapping` wholesale when it is staged;
silently pruning carried pins in the merge; matching tombstones on exact
spelling only (the spelling flips with collection, D-116).

**Amendment (2026-12-06, smoke_checks):** `smoke_checks` had the same defect:
staging one changed check replaced the map and dropped every other file's
carried check. It now merges the same way, on the exact file-path key, with a
`remove.smoke_checks` tombstone. `no_edit_files` and `externals` keep the
D-136 behavior: they are restated whole when staged, because each is this
milestone's own declaration rather than an accumulating map.

## D-227 — 2026-12-05 — A plan-budget halt sets the rejected plan aside

**Status:** APPROVED by the CEO 2026-12-05. Hygiene only; the halt itself is
unchanged.

**Decision:** When `ensure_plan` exhausts the EM revision budget, the shell
copies the rejected `tasks/plan.json` into `.pipeline-state/logs/plan-rejected-<UTC>.json`
and restores `tasks/plan.json` to its committed version, or removes it when no
plan was ever committed. Then it halts as before: same message, same D-79
audit and escalation bundle, same exit.

**Reason:** masterlist v2 (2026-12-05): the halt left the EM's rejected plan
uncommitted in the tree. The next pre-flight then refused with "working tree
not clean" until someone reverted it by hand. A rejected plan never passed the
gate, so it is not a `[plan]`. It is evidence, and evidence lives in the run log.

**Alternatives considered:** (a) Commit it — rejected: a `[plan]` commit
states that the plan passed the gate, and history would then hold an invalid
plan that the next run reads as its prior plan (subtree mode). (b) Leave it and
have pre-flight ignore `tasks/plan.json` — rejected: the clean-tree check
protects lane attribution (testchat M2), and weakening it is a gate change.

**Do not suggest:** committing a rejected plan; exempting `tasks/` from the
pre-flight clean-tree check.

**Amendment (2026-12-06, wiring fix):** The set-aside first ran only on the
actor-path `die`. The SPEC-DEFECT branch halts inside `finalize_batch` before
reaching it, so that halt still left a dirty tree. The set-aside now runs once,
before the D-79 audit, so both exits leave a clean tree. It also keeps and
removes `tasks/plan-subtree.json`, the never-committed subtree re-plan. The
SPEC-DEFECT bundle reads `tasks/plan.json` only for task items, because by then
the plan may be gone. The halts themselves are unchanged.

## D-226 — 2026-12-05 — The first milestone's delta baseline is v0

**Status:** APPROVED by the CEO 2026-12-05. Fixes a D-113 defect found on the
first builder-targeted greenfield run (masterlist). Amends D-113.

**Decision:** `orchestrate.sh` `resolve_delta_baseline` owns
`delta_baseline_spec`. While `.pipeline-completions.json` records no success,
the baseline is **0**, so the active range is v1..frozen. After a success it is
the last successful spec, as before. A stored v0 baseline next to a recorded
success halts, as does any malformed baseline. `LAST_V` (and with it
`SPEC_ADVANCED`, restore and reset) is unchanged.

**Reason:** with no task state and no ledger, `resolve_last_spec_version` falls
back to the current freeze. That is right for `SPEC_ADVANCED`, but the baseline
inherited it. The first run therefore recorded v1 as its own baseline, and after
a mid-milestone re-freeze to v2 the active range was v2 only. v1's inventory,
briefs and test scope dropped out, synthesis failed with "empty active
inventory conflicts with runnable tests", and the EM could not recover.
masterlist worked around it with three restatement freezes (v3–v5). Freezes made
before an app's very first run were lost the same way. Vortex never hit it
because every re-freeze there followed a success.

**Consequence:** a re-freeze during the first milestone resets every task the
v1..vN range touches, including tasks already done at v1. That is the D-113
rule for skipped freezes after a success, applied to the first milestone.

**Alternatives considered:** (a) Make `resolve_last_spec_version` return 0 —
rejected: it would arm `SPEC_ADVANCED` and the reset on every first run, and it
would break the subtree re-plan's `prior_v >= 1` guard. (b) Infer "first
milestone" from the absence of a `[success]` commit — rejected for the reason
D-113 gives (the tracked ledger is the authority, not commit subjects).

**Do not suggest:** defaulting the baseline to the current freeze when no
success exists; accepting a v0 baseline once a success is recorded.

## D-224 — 2026-12-04 — Freeze-time synthesis ownership preview (advisory)

**Status:** APPROVED by the CEO 2026-12-04 (same review as D-225). Adds an
advisory alongside D-134; it does not change D-134.

**Decision:** `refreeze.sh` runs
`validate-plan.py --preview-synthesis-pins <preview tree> <contracts> <erd> <changed test files>`
after D-134's pin gate, before the diff is built. So it runs on `--diff` and
on apply alike.

Inputs:
- `<contracts>` is the merged contracts, or the standing ones when none are
  staged (`$INV4_CONTRACTS`). That way carried `test_mapping` pins and the
  current inventory both count.
- `<erd>` is the staged ERD-DELTA (ERD.md on a v1 freeze).

What it does:
- It computes this freeze's changed tests the way the DELTA producer does
  (`compute_test_delta`, including its infra-level whole-file fallback).
- It reads node-ids from the post-overlay tree with the same static
  collector the apply path uses. That collector is moved into
  `refreeze_delta.py static-nodeids`, unchanged in behaviour.
- It resolves ownership with D-225's `synthesis_ownership`.
- It prints one `WARNING: synthesis ownership:` line per id that synthesis
  could not place: either no owner, or an owner outside the inventory.

It never fails the freeze. If the preview itself cannot finish, refreeze
prints a warning and continues.

**Why:** vortex v49.
- D-134 correctly passed a freeze whose test file had a module-level edit
  plus one pinned body edit. D-134 grandfathers infra-widened siblings by
  design.
- The DELTA producer still recorded all four tests of that file.
- `--synthesize-plan` then refused the three unpinned siblings on every run,
  and the EM was called instead. Run 3 halted on two bad EM plans.
- Nothing at freeze time said so. Even after D-225, an id with no owner, or
  one owned outside the inventory, cannot be placed.
- The preview tells the TPM before the first run, so they can add the pins.
  Two independent reviews recommended exactly this and confirmed the
  analysis.

**Limits, accepted:**
- Scope is THIS freeze's changed tests. Earlier freezes of the same milestone
  were previewed when they froze. Pins from earlier ERD-DELTAs of the
  milestone are not read, so a re-changed test pinned only there can warn
  falsely; it is a warning, not a halt.
- Ids come from static collection, so tests pytest generates at runtime
  (beyond parametrize) can escape the preview.

**Selftests:**
- `selftest_milestone_trim.py`:
  - `test_import_widened_siblings_warn_before_apply`: no owner, and an owner
    outside the inventory.
  - `test_synthesis_ownership_emits_current_collection_spelling`: D-225.
- `selftest_gates.py` `test_refreeze_diff_warns_on_import_widened_unpinned_siblings`
  runs the v49 shape through the real `refreeze.sh --diff`.
- A replay on the real vortex v49 freeze warns on exactly the three ids that
  synthesis refused.

**Do not suggest:**
- Making the preview a hard gate. D-134's "Do not suggest" forbids gating
  infra-fallback scopes; a whole-file fixture edit would halt every freeze.
- Folding it into D-134's pin gate. That gate's hard semantics for new and
  modified functions stay as they are.
- Running it post-apply only. It would then cost a second freeze, as v50 did.

## D-225 — 2026-12-04 — Plan synthesis resolves test ownership by family and emits the runnable ids

**Status:** APPROVED by the CEO 2026-12-04, after two independent reviews of
the conductor's vortex v49 analysis (an unkept report; its findings are
recorded here and in D-224). Aligns `--synthesize-plan` with D-124/D-134/D-178.

**Decision:** `validate-plan.py` `synthesis_ownership()` is the single owner of
"which milestone node-id goes to which task". Behaviour:
- It builds the scope exactly as before (`milestone_scope_ids` over every
  active delta).
- It resolves each id's owner through `_family_mapping` over
  `contracts.test_mapping` plus every active ERD-DELTA mapping. So a bare pin
  owns its bracketed cases and a case pin owns its bare id. Conflicting owners
  within one family still fail, as D-178 already requires.
- It emits the ids the frozen collection actually holds: a bare scope id
  expands to its collected cases, and a case id collapses to the bare id when
  only that was collected.

`cmd_synthesize_plan` uses it for both the refusal check (no owner) and task
emission. Before this change the two used exact string membership
independently.

**Why:** the refusal check compared `set(scope) - set(pins)` by exact string.
Meanwhile `milestone_scope_ids` expands a bare family into bracketed frozen
ids. So a bare pin made synthesis refuse ids it did own. Making only the
refusal check family-aware would have let synthesis succeed while task
emission (`n in set(scope)` over raw pin keys) silently dropped those cases.
Both reviewers caught that. One function now serves both uses, so they cannot
diverge.

**Do not suggest:** a family match on the refusal check alone (the silent-drop
form above); last-wins resolution of two owners within one family (D-178).

## D-223 — 2026-12-04 — A bare frozen node-id is covered by its parametrized instances (narrow amend of D-189)

**Status:** APPROVED by the CEO 2026-12-04, in two steps. The first version
(`7126dc1`) was approved as a plain bug fix; it was not disclosed that it
loosened D-189's coverage property. The CEO approved this narrowed version
after that was reported. Amends D-189's coverage rule; supersedes `7126dc1`.

**Decision:** `scripts/test-verdict.py` (`coverage_gaps`) keeps D-189's exact
coverage with one exception. A BARE frozen node-id (no parametrization suffix)
is covered by itself or by any reported instance of it (`name[p0]`), and those
instances are expected. Every other case stays exact: a frozen id with a
suffix must be reported exactly (a frozen instance that did not run is
missing), a bare report does not satisfy a frozen instance list, and an
instance of a test that is not frozen bare is unexpected. Duplicate ids and
per-instance pass/fail are unchanged.

**Why:** `test-nodeids` falls back to the static AST shape (bare `name`) when
the sandbox collection falls short, which is the normal state for a freeze
whose new tests import modules that do not exist yet. pytest's report lists
each parametrized instance. vortex v49 re-froze `tests/test_catalog_synth.py`,
which holds one parametrized test; all five tasks passed and the full suite was
green on the host, but the verdict raised "coverage mismatch: missing [bare],
unexpected [3 instances]" and halted as SPEC DRIFT. The pipeline produced both
shapes itself, so the bare id was covered and the halt was false.

The first fix (`7126dc1`) compared both sides by family. That also accepted a
frozen instance list with an instance missing, which D-189 names as its
security property ("cover exactly the frozen set") and lists under "Do not
suggest: re-adding coverage leniency". The conductor had not read D-189 before
changing its gate (correction log 2026-12-04).

**Not changed:** D-215 skip tolerance still matches exact node-ids.

**Do not suggest:** family-matching both sides (the `7126dc1` form); a one-time
rewrite of `test-nodeids` into the bracketed form — the shape follows the
collection method, so the next freeze voids it.

## D-222 — 2026-12-01 — The builder owns the sandbox; nothing runs on a schedule

**Status:** APPROVED by the CEO 2026-12-01/02. Amends D-186 (app adaptations)
and supersedes D-123 (CI clean builds).

**Decision:** (1) The builder keeps one canonical, pinned `Containerfile`
(D-204). `scripts/sandbox-run.sh` builds it with a context holding ONLY the
app's `requirements.txt` (an empty file if the app has none), so no project
tree reaches the image builder and apps need no `.dockerignore`. An app's own
`Containerfile` is used only as a deliberate override (rich-adoption: no
browser layer), built with the app as context as before. (2) The image tag is
the hash of the recipe mode, the recipe actually used, and `requirements.txt`,
so D-50's automatic rebuild holds and a recipe change at a new builder pin
rebuilds too; `sandbox-run.sh --image` prints it. The D-142 mypy fingerprint
also covers the canonical recipe. (3) No CI job builds the sandbox: the
blueprint's `container-build.yml` and `.dockerignore` are deleted, and
`new-project.sh` seeds no `Containerfile`, `.dockerignore` or container
workflow. The clean build is verified at first use — the next pipeline run
(refreeze collect or orchestrate's first test run) builds a missing tag before
any test executes. (4) Standing rule: nothing in the blueprint or its apps
runs on a schedule. A selftest fails if any blueprint or app-template workflow
has a `schedule:` trigger or builds a container image. (5) `check-app-guard.py`
keeps `Containerfile`, `.dockerignore` and `container-build.yml` guarded:
adding an override, or removing a legacy copy, still goes through the
provenance broker.

**Accepted cost:** upstream breakage of the recipe (a base-image change, a
Playwright release needing a new system library) surfaces at the start of the
next pipeline run, as a sandbox build failure, instead of earlier in CI. The
pins (D-204) keep that rare: the 2026-11-16 Vortex break hit an unpinned
app copy, while the pinned builder recipe kept building.

**Reason:** Each app carried a copy of the sandbox recipe (D-186 listed it as
an app adaptation). Copies drift: Vortex's was unpinned and broke its weekly
clean build on 2026-11-16 (Playwright 1.65 needs `libatomic1`); testchat's is
unpinned on an older Playwright. The sandbox is pipeline machinery, not
product: a finished app should not carry it. The CEO ruled (2026-12-01) that
nothing should run on a schedule and that the build need not be checked
separately — it is checked when the blueprint is next used.

**Migration:** each app deletes `Containerfile`, `.dockerignore` and
`container-build.yml` through `swbp commit`, in the SAME commit that moves its
`.swbp` pin to a builder at or past D-222 (an older pin's `sandbox-run.sh`
still requires the app's own `Containerfile`). Vortex first; testchat later
(its only app-specific line, `pytest-xdist`, moves to `requirements.txt`);
rich-adoption keeps its override.

**Do not suggest:** Re-adding a scheduled or CI clean-build "to catch upstream
breakage earlier"; copying the canonical recipe into apps; sending the app tree
as the canonical build context; un-guarding the sandbox files in
`check-app-guard.py`.

## D-221 — 2026-10-11 — Failure detail keeps the failed assertion; the TPM tallies tests against the ERD before freezing

**Decision:** (1) `test-verdict.py` bounds a failure message by keeping its start and its end and eliding the middle (`clip`), instead of keeping only the last 240 characters (900 for the combined detail). (2) `docs/TPM-ROLE.md` gains a pre-freeze discipline: every name and literal a test checks appears in the ERD section of the file it is mapped to; a file that consumes another file's data names the exact fields in its own section; tests that pin an exact number, format or timing are checked to be passable by a faithful implementation. Specs carry behavior and interfaces, never implementation code.

**Alternatives considered:** A mechanical freeze-time gate for the tally (test literals ⊆ owning file's ERD section) and a plan-time gate on the EM briefs — deferred (CEO 2026-10-11): about 200 lines of new gate code with a false-positive risk from test-data literals; it is built only if the TPM discipline lets the class through again. A blind per-file "cold read" of the spec by the local coder model — tried on v45: it cleanly caught 1 of 3 known defects (vague field names), half-caught one, missed the contradiction, and raised noise on a control file; not adopted. A full throwaway reference implementation by the TPM — rejected as routine: it roughly doubles TPM time and invites the code into the spec; only the exact-number tests are checked.

**Reason:** Vortex v45 (2026-10-11, the first milestone with no verbatim coder briefs): T3 (`speed_ui.py`) failed twice because its ERD section said "the run status/message", "RAM", "the id" while the field names lived in the routes section — the EM's brief faithfully compressed the page section and the coder never saw `run_status`. The retry could not recover: pytest's crash message is `assert 'run_status' in '<page>'` followed by the page repr, and the tail-only bound kept the end of the page and cut off the assertion. T1 failed once on a TPM contradiction: `first_token_s` rounded to 2 decimals and a test requiring it above zero, against a fake server that answers in milliseconds.

**Do not suggest:** bounding failure detail by its tail alone; putting implementation code in the ERD or briefs to make a local coder pass (it measures transcription, not coding).

## D-220 — 2026-10-09 — A run that passed by accepting a flake is labelled, never a plain success

**Decision:** When the D-77 triage accepts a flake (D-219), the milestone still lands — the pipeline keeps moving — but it is never presented as clean: the commit subject is `[success] spec vN — WITH ACCEPTED FLAKE (k test[s])`, the run banner says "PASSED WITH ACCEPTED FLAKE — NOT a clean run", and the `## Results` entry opens with "SUCCESS WITH ACCEPTED FLAKE — not a clean run" and names the tests. The `[success] spec vN` prefix is unchanged, so every reader that keys on it (metrics windows, completion, provenance, the empty-state guard) keeps working; the label is a suffix the CEO sees at acceptance (D-44). The D-111 recurrence threshold still routes a repeating flake to the TPM.

**Alternatives considered:** (a) keep the plain `[success]` with a warning buried in Results — rejected: an accepted flake read as a clean pass. (b) never auto-accept: any carried failure stays red and goes to the TPM — rejected for now: genuine flakes would halt milestones, and the CEO chose to keep the pipeline moving with an honest label. A new subject prefix (`[success-with-flake]`) — rejected: it would silently drop these milestones from every reader that keys on `[success] spec v`, here and in app histories.

**Reason:** CEO decision 2026-10-09 (option c), after an external review pointed out that re-runs are evidence, not proof: a flake can fail twice, an interaction bug can pass on a re-run, and passing alone does not by itself justify turning a failed combined run into success. Since no rule can prove a failure harmless, the honest output is a distinct status the CEO sees, not a silent pass.

**Evidence:** `selftest_flake_real_runs.py` runs the real `run_tests` + triage + `test-verdict.py` + `flake-ledger.py` against real pytest on small projects: a shared-state regression stays red despite 2/2 isolated passes (the pre-D-219 code accepted it — the test fails there); a flake that fails once is accepted and recorded; a flake that fails again on the re-run stays red (the known cost: a false red, never a false green); a failure that never passes alone stays red with no re-run. `selftest_finalize_success.py` pins the subject label (and now really checks the metrics row is still recorded — its metrics stub was a bash script run through `python3`, so it had never run).

**Do not suggest:** reporting an accepted-flake run as a plain `[success]`; changing the `[success] spec vN` prefix; claiming a re-run proves a failure was or was not a flake.

## D-219 — 2026-10-09 — Flake acceptance needs a green same-order re-run; an unrun legacy suite is unknown, not zero

**Decision:** (1) D-77/D-100 flake triage: after every failing carried node earns an isolated pass, `orchestrate.sh` re-runs the verdict scope once, with the same node-ids in the same order (and the same D-215 skip tolerance). Green → the flake path proceeds as before (ledger, D-111 threshold). Red → the suite stays red and the evidence names whether the original nodes repeated; over budget → no flake evidence, red. The verdict block records its scope in `VERDICT_RUN_ARGS` / `VERDICT_SKIP_TOLERATED` for this. (2) `metrics-report.py`: a `legacy-v<N>.json` record with a `run_problem` reports a blank `legacy_regressions` cell, not the length of its empty `regressions` list.

**Alternatives considered:** Re-running only the failing node's file, or random-order runs — rejected: the defect class is "an earlier test in this run leaves state that breaks a later one", and the same scope in the same order is the run most likely to reproduce it. Requiring 2/2 isolated passes — rejected: it does not address order dependence at all.

**Reason:** From an external review (2026-10-09). An isolated pass shows a node can pass alone, not that its suite failure was chance: if test A damages shared state and test B then fails, B passes alone every time, and the old triage accepted a real interaction defect as a flake. The re-run is evidence, not proof, in both directions: a red re-run may be an interaction defect *or* a flake that failed twice (timing, resource pressure), and a green re-run does not prove the first failure harmless (an interaction bug can disappear). The rule is fail-closed — a red re-run keeps the suite red, so its error is a false red, never a false green — and an accepted flake is labelled, not presented as clean (D-220). The cost is one extra verdict run, only on the rare flake path.

**Corrected 2026-10-09:** the first version of this entry, and the conductor's chat summary, said a true flake "doesn't repeat" and that a red re-run means order dependence. Both overclaimed; see the Reason above and the correction log. Separately, a legacy run that produced no readable report wrote `regressions: []` with a `run_problem`; the metrics reader counted the list and recorded "0 regressions", making "not checked" indistinguishable from "checked and clean".

**Do not suggest:** accepting a flake on isolated passes alone; reporting 0 for a legacy run that did not produce a result.

## D-218 — 2026-10-09 — Stage F: the sync layer is retired; apps run only through the builder

**Decision:** Every app is builder-targeted (D-186), so the copy/link era's machinery is removed from the builder: `scripts/link-template.sh`, `update-template.sh`, `check-drift.sh`, `manifest-drift-guard.sh`, `bootstrap.sh`, the `check-drift` workflow, the builder's own `.template-version`, and their selftests. Every code path that served a hosted or linked child goes with them: orchestrate's non-snapshot entry (`.template-version` pin, installed-plane verification, dry-run re-exec) now refuses with "orchestrate runs only through the builder"; phase-gate's `.template-link` structural pass, the pre-push linked-child materialization, CI's "Materialize linked Blueprint" steps and swbp's `.template-version` fallback are gone; the broker's plane trailer falls back to `.swbp` only. `new-project.sh` creates builder-targeted apps only (`--linked` refuses with a pointer; `--targeted` stays accepted). The builder keeps its own integrity manifests (`.manifest-template` / `.manifest-project`, `regen-manifest.sh`, `phase-gate.sh manifest`) — they guard the builder's files, not apps. Permission lists protect `.swbp` where they protected `.template-version`. `doc-consistency.sh` warns on the retired onboarding commands (and now passes tokens with `-e`, so a token may start with `--`).

**Reason:** The precondition (D-186: every app completes a real milestone under `swbp`) is met — Vortex v37/v38/v43, Testchat v128, rich-adoption v1 (2026-10-08). All three apps were checked: no plane symlink, manifest, `.template-link` or `.template-version` remains. Keeping the layer meant maintaining dead modes in the three most-run scripts (orchestrate, phase-gate, pre-push) and the "keep the shared checkout on main" class of incident it existed to manage.

**Evidence:** Full selftest suite green after removal (32 tests for deleted scripts removed; replaced where the behavior moved: direct orchestrate launch refused, snapshot launch passes the guard, provenance plane trailer reads `.swbp` and ignores a stray `.template-version`, new apps' seed commit goes through the broker, onboarding prints the model-seat names). The e2e simulation (D-208) ran the whole pipeline through `swbp` in the dev VM on the stage-F builder.

**Not done by this decision:** central-builder done criterion 4 (flip `swbp-guard` to failing, with signed roles) stays parked with M2b (CEO 2026-10-01: signed roles deferred, buggy-not-hostile). Historical records (DECISIONS, correction log, project-trail, research reports) keep their references verbatim.

**Do not suggest:** reintroducing a copied or linked plane in an app "for offline use" (the snapshot cache already runs offline at the pinned ref); a second update channel besides bumping `.swbp` between milestones.

## D-217 — 2026-10-09 — The coder's edit-mode output budget defaults to 20480 tokens

**Decision:** `SWBP_CODER_EDIT_MAX_OUTPUT` defaults to 20480 (was 4096). It stays overridable per run.

**Reason:** CEO standing directive (2026-08-02, reaffirmed 2026-10-09): coder calls get 20K+. The 4096 cap truncated legitimate edit replies (testchat M33 v76: two attempts cut mid-prose at the limit). 20480 equals the allowance create mode already gets from the seated Flash Next profile, and fits a 32K-context seat with rich v1's ~11K-token edit prompt; `llm-call.sh` does not clamp to the context window, so a larger default would overrun a 32K seat on big files.

**Cost accepted:** a runaway edit attempt now runs up to 5x longer before the applier can reject it (about 3.5 min on Flash Next, far longer on a slow dense seat); the run budget (`SWBP_RUN_BUDGET`) still bounds the milestone.

**Do not suggest:** silently restoring 4096 as the default; raising it past what a 32K seat can hold without first adding a context clamp in `llm-call.sh`.

## D-216 — 2026-10-08 — The coder's message puts the file first and the instructions last

**Decision:** `orchestrate.sh` builds every coder user message through one function, `coder_prompt <file> <instr>`: the existing file's labeled block first, then the brief and reply rules. Create mode (no file) is unchanged. `run_coder` and `prefetch_launch` both call it, so a prefetched reply is still reused only for a byte-identical prompt. Content is unchanged (the brief + the one file, D-116); only the order moved.

**Reason:** In rich-adoption v1 the coder (Qwen3.8 Flash Next, mlx-serve) answered attempt 1 with a bare `<tool_call><function=Read></function></tool_call>` in both runs, as it had on Vortex v42/v43. Every such attempt burned a strike, and apply-edit-blocks caught it. Reproduced through the pipeline's own `llm-call.sh` with rich v1's exact attempt-1 prompt (3.7 KB of instructions, then the 40 KB file): 0 of 6 replies were edits (4 tool calls, 2 essays about the code, one calling it "corrupted"). The model lost the task behind the large trailing file. Instructions last: 6 of 6 edit blocks with the prompt the new function builds, all applying cleanly, 5 of 6 passing all 12 spec tests on the first try (the sixth added one of the two methods; the verdict catches that and D-210's progress rule earns a retry). A trailing reminder after the file did as well (6/6), but leaves the brief far from the answer and adds text to keep in sync. Small files show no change (33-line file: 4/4 both layouts).

**Evidence:** The trial numbers above (scratch harness over the real coder_instr/coder_prompt, real brief, the pre-milestone `rich/table.py`, the seated model and profile, temperature 0.6). `selftest_coder_prompt_layout.py`: file block before the brief, prompt ends with the reply rules, create mode is instructions only, both call sites use `coder_prompt`; the D-116 test now checks `coder_prompt` ships only the existing file. Planted defects killed. Not yet observed in a real milestone run.

**Do not suggest:** putting the instructions back before a large file; adding tools to the coder (D-53); stripping the file to a window, which hides the anchors edit blocks need.

## D-215 — 2026-10-08 — A dependent test's skip is not a verdict failure; a mapped test's still is

**Decision:** In the milestone verdict (D-112), the shell lists the dependent node-ids (frozen tests not mapped to a task that reach a modified module) in `.pipeline-state/skip-tolerated` and exports `SWBP_SKIP_TOLERATED_FILE` for that one `run_tests` call only. `test-verdict.py` does not count a SKIPPED outcome for a listed node as a failure (no xfail marker, no failed or errored phase). Every other rule stands: a mapped (spec) test's skip fails the verdict; a dependent test that fails or errors fails it; per-task acceptance is untouched.

**Reason:** rich-adoption v1 (2026-10-08): the task passed all 12 spec tests, the 72 dependent legacy tests ran, 70 passed and 2 were skipped as "Windows specific" on Linux (`tests/test_tree.py::test_render_tree_win32`, `…_hide_root_win32`). Treating those skips as failures halted the milestone as spec drift (the EM correctly diagnosed `contract_or_test_wrong`), and no spec change could fix it — rich has 25 such platform skips, so every milestone touching `rich/` would halt. Dependents are in the verdict to catch breakage; a skipped test can show none. A spec-mapped test is the milestone's evidence, so its skip stays a failure. This relaxes the gate for dependents only; recorded as a decision because it changes what the verdict accepts.

**Evidence:** Tests: a dependent platform skip passes; a mapped skip fails (with or without a tolerated dependent alongside); a dependent failure fails; the tolerance is exported only around the dependent verdict call and unset after. Planted defects (no tolerance, tolerate every skip, leak past the call) killed; "tolerate any outcome" is equivalent (a failed phase still blocks).

**Do not suggest:** tolerating skips of mapped tests; tolerating skips in per-task acceptance; a global "skips are fine" switch.

## D-214 — 2026-10-08 — Repo-relative pytest node-ids; a failed first freeze rolls back cleanly

**Decision:** (1) All four pipeline pytest calls (refreeze collection and red-check, orchestrate's `run_tests` and D-212 legacy run) pass `--rootdir=.`, so node-ids are repo-relative (`tests/x.py::t`) whatever pytest config an app keeps below its root. (2) `refreeze.sh`'s post-apply rollback restores from HEAD only the lanes HEAD has, and unstages (never restores) a lane HEAD lacks, so the clean step can remove what the apply added.

**Reason:** rich-adoption's first real milestone (2026-10-08). Rich keeps `tests/pytest.ini`, which made pytest root itself at `tests/`: the frozen `test-nodeids` read `test_table_bulk.py::…` while the spec's `test_mapping` (and every other pipeline consumer) uses `tests/test_table_bulk.py::…`. The plan gate rejected both EM revisions with "mapped test node-id(s) not in the frozen suite" — no plan could have passed, so the halt was a harness seam, not a model failure, and was not re-run. Separately, rich's first freeze attempt failed after apply (a spec defect), and the rollback's single `git restore` named `scripts/.approved/`, absent from HEAD before a first freeze; the unmatched pathspec failed the whole call, printing a false "rollback restore failed" and leaving the tests/ lane unrestored.

**Evidence:** rich's real suite: plain collection gives `test_align.py::…`, with `--rootdir=.` `tests/test_align.py::…`; its 956 legacy tests still pass under the sandbox's Python 3.12 / pytest 8.4.2. `selftest_first_freeze_rollback.py`: the real `on_refreeze_exit()` on an adopted repo (unstaged and staged cases — the pre-fix code fails the unstaged one), never unstaging a tracked lane, an anti-drift check that every pipeline pytest call carries `--rootdir=.`, and a nested-config collection demo; planted defects killed.

**Do not suggest:** rewriting or deleting an adopted app's own pytest config to fit the pipeline (legacy bytes are pinned, D-165); restoring a lane from HEAD that HEAD does not have.

## D-213 — 2026-10-08 — The type gate and failure pointers follow the declared build lane, not src/

**Decision:** `orchestrate.sh` reads the build lane once at pre-flight from `.gate-paths` `build=` (space-separated directories, default `src/`; an absolute or `..` entry halts) into `BUILD_DIRS`. The mypy gate uses it in all three places that had `src/` hard-coded: the task-scoped target must be a `.py` under the lane, the delta scope keeps changed files under the lane, and the whole-tree fallback checks the lane (label `mypy:<dirs>`; `mypy:src` unchanged for src/ apps). `run_tests` defaults the lane to `src/` when extracted on its own. `test-verdict.py`'s D-210 frame pointers match the lane and drop leading `../` (a pytest rootdir below the repo, e.g. rich's `tests/pytest.ini`).

**Reason:** Found preparing rich-adoption's first milestone (code in `rich/`): the first task's acceptance would have died "invalid task-scoped mypy target: rich/table.py", and a delta-scoped verdict would have silently skipped type-checking the app's real code. validate-plan.py already read `build=`; the type gate never had. This changes where the gate looks, not what it decides.

**Evidence:** Six new tests (lane-scoped delta, whole-lane fallback, task-file must be lane `.py`, `.gate-paths` parse incl. refusals, nested-rootdir frame pointer); seven planted defects all killed; full suite green.

**Do not suggest:** re-adding a fixed `src/` anywhere in the gate path (D-120 also uses the configured build lane as of 2026-12-10).

## D-212 — 2026-10-08 — Existing-suite regression evidence at milestone success (report-only)

> Amended 2026-10-08: a pinned file whose current bytes match `scripts/.approved/frozen-manifest` is not reported as changed — it was carried into the frozen suite and changed through refreeze (Vortex's carried-in legacy tests: all three pinned files differ from the 2026-08-15 pin, all match the manifest). Bytes matching neither are still flagged. Vortex's pinned tests through the check: 38 passed, no regressions, no changed files, 63 s.

**Decision:** When a milestone succeeds in a project that carries a legacy pin (`legacy-pin.json`, D-165/D-175; looked up at `scripts/.approved/` then the root), `orchestrate.sh` runs the pinned test files once in the sandbox, after the frozen verdict and before the `[success]` commit. `scripts/legacy-regression.py` turns the pytest json-report into `.measurement/legacy-v<N>.json` (counts; `regressions` = failing or erroring nodeids, collection errors included, minus the pin's optional `known_failing`; pinned files whose bytes changed, tool caches excluded; `run_problem` when nothing ran) and one summary line that is appended to the `## Results` entry and counted into the `legacy_regressions` metrics column. Report-only: the call is `|| true`, nothing reads the record as a verdict, and a suite that could not run reports `NOT RUN`, never "no regressions". No pin, no run.

**Alternatives considered:** (a) Gate the milestone on the legacy suite — rejected: D-165 stands. Those tests were written with the implementation in view; a green run proves little and gating would make them an acceptance oracle. Changing that is a rule change (stop-and-ask), not part of this. (b) Run before and after each milestone and diff — rejected: doubles the cost and needs a pre-implementation tree that resumed runs no longer have; the committed pin (`known_failing`) is a stateless, VM-safe baseline. (c) Compare against the previous run's record — rejected: `.measurement/` detail does not come home from the VM (D-207 brings back only the ledger and metrics.tsv), so every run would see "no earlier record".

**Evidence:** 14 tests in `selftest_interventions_legacy.py`, including the real `legacy_regression()` extracted from orchestrate.sh with a stub sandbox (regression recorded without failing the run, NOT RUN on a broken suite, no-op without a pin); every planted defect killed. Real data: rich-adoption's pinned suite against lockfile deps reproduced the adoption baseline exactly (956 passed, 25 skipped, 0 failed, 4 s); a planted padding bug in a scratch copy produced 30 regressions by name. That run also found rich's pin holds `tests/.pytest_cache/` files, which is why caches are excluded from the changed-file check. Not yet observed in a real milestone run.

**Do not suggest:** making the legacy suite acceptance-gating (D-165); calling a suite that did not run "clean"; listing a test in `known_failing` to silence a regression a milestone caused (that list is for failures present at adoption).

## D-211 — 2026-10-08 — Metrics count human interventions and post-success repairs

**Decision:** `metrics-report.py` adds three columns to `.measurement/metrics.tsv`: `human_edits` — commits from this milestone's first `[refreeze vN]` (after the previous `[success]`) up to its `[success]` that change build-lane files (`.gate-paths` `build=`, default `src/`) and were not made by a pipeline role (D-174 `Swbp-Role` em/coder/tpm/pipeline; role `human` or no trailer counts); `post_success_fixes` — the same kind of commit between the previous `[success]` and this milestone's first refreeze, i.e. hand repairs to work the pipeline had already declared done (empty for the first milestone); `legacy_regressions` (D-212). Halts that needed a person remain `retry_runs`. Existing tables are upgraded in place (header extended, old rows padded), and the VM telemetry merge accepts a header that only appends columns.

**Alternatives considered:** (a) A manual "I intervened" log — rejected: it depends on someone remembering; git trailers already record who made each commit. (b) Count every hand commit — rejected: docs and notes are not repairs; the build lane is where a pipeline miss shows. (c) Attribute post-success fixes back to the earlier milestone's row — rejected: metrics.tsv is append-only and VM-merged; the row records them when they become known, and the column name says whose work they repair.

**Evidence:** Tests over a two-milestone git history (mid-run edit, post-success fix, a docs-only commit that must not count, `.gate-paths` lanes, old-table upgrade) and the VM merge; every planted defect killed. Whether these numbers move is for real milestones to show.

**Do not suggest:** counting conductor documentation commits as interventions; inferring roles from author names instead of the trailer.

## D-210 — 2026-10-08 — Repair loop: more attempts follow new evidence; failures point at the coder's own lines

**Decision:** The coder still has no tools; the shell runs the frozen tests and decides. Three changes in `fail_attempt` / `test-verdict.py` / the task loop: (1) **Progress earns an attempt.** When a retry fails on a strict subset of the previous attempt's failing tests, the coder gets one more attempt even at the strike cap, up to `SWBP_REPAIR_ATTEMPTS` attempts per brief (default 4; the run budget D-69 still applies). (2) **A repeat earns nothing.** The same failure signature with the file unchanged skips the remaining retries and goes to the EM consult. With the default `MAX_TASK_STRIKES=2` the second failure reaches the EM anyway, so this rule matters only when the strike budget is raised or after a progress extension. (3) **Richer failure detail.** Each failing test's detail now names the traceback frames under `src/` (`[at src/app.py:6]`) — the coder's own lines — while test-file frames stay hidden (the coder still never sees the frozen test code). Attempt numbers are now per task (`attempts` counter), so an extension can never overwrite an earlier attempt's logs, archive or provenance evidence; strikes remain the retry budget.

**Alternatives considered:** (a) Give the coder tool access to run tests itself — rejected (October 2026 review): the shell can supply the same feedback while keeping the property that the model only proposes. (b) Show the coder the failing test's source — rejected: hidden tests are a defense against test-gaming (capped-evaluation research, 2026); implementation frames give location without the oracle. (c) Raise `MAX_TASK_STRIKES` — rejected: more attempts regardless of evidence is the repetition this decision removes.

**Evidence:** Unit tests for each rule (stuck, change-is-not-stuck, progress, cap, non-subset, frame pointer, no test-frame leak), all seven mutants killed. Live: the e2e simulation (D-208) now scripts an api.py with two bugs; fixing one cut the failing set, earned attempt 3 without an EM consult, and the milestone reached `[success]`. Whether the extension improves outcomes with a real local model is an open question for real milestones (`repair-progress` / `repair-stuck` counters in `.measurement/counters`).

**Do not suggest:** treating "different failures" as progress (only a strict reduction counts); feeding test source to the coder.

## D-209 — 2026-10-08 — Rule 1 becomes a seat admission test; test retirement needs positive evidence

**Decision:** (1) BLUEPRINT.md Rule 1 no longer bans "thinking" models. A model/backend combination may hold the EM or coder seat only if it reliably returns a complete, parseable artifact in `content` within its configured budget. Reasoning models are allowed when they do. `scripts/seat-check.sh <coder|em>` is the admission test: it runs the seat through the real `llm-call.sh` with a small representative task (a compilable file block; a schema-valid diagnosis) and admits it only on a complete artifact with `finish_reason=stop`. At runtime `llm-call.sh` still fails closed on empty or reasoning-only replies, and truncation never counts. Docs and the `llm-call.sh` error message now say this. (2) TESTING.md test retirement: "has not failed for five milestones" is removed. A good regression test is supposed to stay green; a frozen test becomes a retirement candidate only on positive evidence — lost relevance, redundancy, a mutation pass showing it kills nothing unique, or upkeep that outweighs what only it catches.

**Alternatives considered:** Keep the ban — rejected: it generalized one integration failure (a backend that put the answer only in reasoning) into a rule about a whole model class, and it said "frontier models are not thinking models", which is false. Admit models on a name or vendor list — rejected: what breaks parsing is the model + backend + profile combination, which only a real call shows.

**Reason:** Both came from the October 2026 review: the old Rule 1 named the wrong property, and silence is weak evidence that a test is unnecessary. `doc-consistency.sh` now flags the retired phrasings.

**Do not suggest:** a model-name ban list; retiring a test because it never failed.

## D-208 — 2026-10-08 — A full milestone runs end to end with scripted models; the pending gates are proven

**Decision:** (1) `scripts/selftest/e2e-sim.sh` (run on the Mac; builds in the dev VM) drives one complete milestone through the REAL pipeline — `vm-sync start`, `swbp refreeze`, `swbp orchestrate`, the real gates and Podman sandbox, `vm-sync land` — with `scripts/selftest/e2e_fake_llm.py` standing in for the local model server. The script deliberately misbehaves (a plan missing a task, a coder SPEC PROBLEM report, a reply with no file block, code that fails the frozen tests) and the harness checks the milestone still reaches `[success]`, the catch ledger comes home with every expected gate, and the spec report goes straight to the EM consult. It is builder-only and not part of the pytest suite (it needs the VM). (2) The six gates marked `pending` in `gate-inventory.tsv` were mutation-tested with `scripts/mutation-pass.sh`; all are now `proven`. The curated mutant lists live in `docs/mutation/*.tsv` for re-running. (3) Fixes the simulation and the mutation pass forced: both lint gates (refreeze's staged-test lint, D-67, and coder-output lint, D-74) pin the core rule set `E4,E7,E9,F` when a project has no ruff config of its own; `examples/minimal-spec` gains the `test_mapping` the freeze pin gate requires; `smoke_gate` is a function so the smoke check is testable; new tests cover an XPASS never counting as green and an empty file block being refused.

**Alternatives considered:** Waiting for real milestones to exercise these paths — rejected: about ten milestones of calendar time, and real models misbehave unpredictably, so a given path might never be exercised.

**Reason / evidence:** The simulation found two real defects in its first runs. ruff 0.16 changed its built-in defaults from 59 rules to 413; with no project config, the same staged test passed the freeze lint on the Mac (ruff 0.15) and failed it in the VM (ruff 0.16), and testchat and rich-adoption (no ruff config) would have been judged by the new set on their next run. And the bundled example spec — documented as a real, working example — could no longer pass the current freeze. Final run: E2E PASS, model calls `em:smoke → plan (rejected) → plan → coder T1 (spec report) → EM consult → coder T1 → coder T2 (no file block) → coder T2 (fails tests) → EM consult → coder T2 (anchored fix) → [success]`; ledger came home with `validate-plan`, `coder-spec-report`, `coder-reply-format`, `test-verdict`. Mutation pass: test-verdict 5/5, lint-changed 4/4, mypy 1/1, smoke-check 2/2, coder-reply-format 3/3, coder-spec-report 2/2 — two survivors on the first pass (XPASS, empty file block) and the untestable inline smoke check were closed by new tests and the `smoke_gate` extraction.

**Do not suggest:** calling ruff without the rule choice from `lint-changed.py --rule-args`; treating the simulation as a substitute for a real-model milestone (it proves the plumbing, not model quality).

## D-207 — 2026-10-08 — Prove the checks: run-time gates record catches; the coder may report "this spec is wrong"

**Decision:** (1) Every run-time gate that rejects the local model's output records a catch (one event per gate per spec version) in the D-170 ledger `.catch-ledger.json`: `validate-plan` (an EM-emitted plan rejected), `apply-edit-blocks`, `coder-reply-format`, `check-swallowed-errors`, `lint-changed`, `mypy`, `test-verdict`, `smoke-check`, `phase-gate`, `source-paths`, plus `coder-spec-report` for (2). Infrastructure failures (model unreachable, no test verdict) are not catches. The new gates are in `scripts/gate-inventory.tsv`, so `gate-tiering.py` reports them; `apply-edit-blocks` moves from "tool" to "hard". Because runs now happen on VM clones (D-205), `vm-sync land` and `discard` bring home exactly `.catch-ledger.json` and `.measurement/metrics.tsv` — validated, merged, only where the project ignores them (`catch-ledger.py merge`). (2) The coder may reply with one line, `=== SPEC PROBLEM: <reason> ===`, in either mode. The reply touches nothing, skips the remaining retry (`fail_attempt`), and goes straight to the EM consult with the reason as evidence; `em.md` tells the EM to judge brief vs frozen spec. A report mixed with other content is refused as a reply-format failure. The old `coder.md` advice (write a file containing an "ambiguous" comment) is retired: it was invalid in edit mode and surfaced only as a test failure.

**Alternatives considered:** (a) Count catches per task instead of per milestone — rejected: the D-170 question is whether a gate catches anything across features; per-milestone events keep the ledger idempotent and small. (b) Commit telemetry into the project — rejected: it is evidence about the pipeline, not product history. (c) Leave reporting to the existing failure path — rejected: research on coding agents (escalation channels, 2026) found a sanctioned reporting action plus an explicit policy cut test-gaming by about 78% with no loss in solve rate.

**Reason:** The blueprint's claim is that a local model becomes trustworthy through checks and gates. Before this, the catch ledger was empty in every app because only the freeze gates wrote to it, so nothing showed which checks earn their keep. With about ten milestones of data, gate-tiering can name the gates to keep and the ones to demote.

**Evidence:** `selftest_catch_and_report.py` (13) and five new `selftest_vm_sync.py` cases; every new branch was mutation-checked (11 mutants, all killed). Not behaviorally tested: the catch-label lines inside the main task loop (lint, mypy, test verdict, smoke) and the plan-gate catch — the loop is not extractable; a test pins that every label exists in the gate inventory, and the first live milestone is the proof.

**Do not suggest:** treating a missing ledger as "no gate ever catches" before ~10 milestones; letting a spec report write any file; copying more VM files home than the two named.

## D-206 — 2026-10-07 — Security plan gaps closed: pinned VM provisioning, mutation-checked D-190/D-191, live Playwright under the pids cap

**Decision:** (1) `lima/dev-vm.yaml` provisions only from pinned, verified inputs: a dated Ubuntu image (`release-20260926`) with its published sha256 digest per arch; Node.js from NodeSource's signed apt repo after the downloaded key matches the pinned fingerprint (`6F71F525…1BE0B4`) — no script piped into bash; the major line `node_22.x` is pinned because NodeSource drops old patch builds; `@anthropic-ai/claude-code@2.1.201`; OpenCode `v0.0.55` `.deb` checked with `sha256sum -c` against the release's published digest (upstream is archived). `selftest_lima_mounts.py` refuses a floating image, `curl | bash`, a `releases/latest` install, an unpinned Claude Code, or a missing checksum/fingerprint check. (2) Three new tests close holes found by mutation checks: the coder pre-check must stop an unsafe destination BEFORE any model call (D-190; the inner write check alone hid its absence), an unparseable file in the import graph makes dependent selection uncertain (D-191; previously skippable silently), and the app guard flags a test edit that also regenerates `scripts/.approved/frozen-manifest`, in enforce mode even when the same commit drops `guard=enforce` (D-192).

**Evidence:** D-190: every safeguard (`..`, symlinked dirs, symlinked destination, atomic non-following write, plan gate, coder pre-check) killed by a test when disabled; the applier's early check is covered by the inner write check and stays as defense in depth. D-191: transitive closure, conftest subtree, missing file, unparseable file and the full-suite fallback each killed. Item 5: one commit, a merge commit, and a two-commit downgrade-then-edit sequence, all with a regenerated frozen manifest, refused in enforce mode. Provisioning: inside the VM the NodeSource key matched the pin, the OpenCode `.deb` passed `sha256sum -c` and a tampered copy failed, and the pinned Claude Code version exists; image digests are checked by Lima at VM creation (not re-run). Process cap: testchat's 69 Playwright tests passed inside the sandbox with `pids.max=1024` and a measured `pids.peak` of 99. Model server after disconnect (D-197 open question): LM Studio, measured by throughput — a 300-token request right after abandoning a 3000-token request ran at idle speed (33.1 tok/s) while one beside a live long request ran 8% slower (30.4), consistent with LM Studio stopping on disconnect; weak signal, LM Studio only — the configured coder seat (port 8112) was not running.

**Do not suggest:** reintroducing `curl | bash` or `releases/latest` installs; pinning NodeSource patch versions (they disappear from the index).

## D-205 — 2026-10-06 — Copy-in / copy-out: the dev VM writes no host project (supersedes D-196's mount set)

**Decision:** The dev VM's only mount is `~/dev/sw-dev-blueprint`, read-only. A project reaches the VM through `scripts/vm-sync start <project>`, which bundles the current branch's committed HEAD and clones it onto the VM's own disk (`~/swbp-runs/<project>/<run>/ws`, branch `swbp-run`); uncommitted and ignored host files never go across unless named with `--copy-file`, and those never come back. Work happens there exactly as before (`swbp orchestrate --app <ws>`). `scripts/vm-sync land` (host-only — the VM cannot push) pulls back ONE bundle carrying only the run's new commits; `scripts/vm_land.py` fetches it into a quarantine ref and checks, before the host changes: the bundle verifies and carries exactly `refs/heads/swbp-run`; the tip extends the base recorded by the HOST in `.git/swbp-vm/<run>` (never the VM's claim) with no merge commits; no commit adds a symlink, a submodule, a path with an empty/`.`/`..`/`.git` (any case) component, or a path the host's ignore rules exclude; the host branch still points at the base; no touched file has uncommitted host edits. Then a fast-forward (host on that branch) or a compare-and-swap ref update (host elsewhere); the quarantine ref is always removed. `vm-sync`, `vm_land.py` and their selftests are builder-only (not in `.manifest-template`), like `swbp`.

**Alternatives considered:** (a) Keep D-196's four writable mounts — rejected: a buggy VM agent could still destroy uncommitted work in those projects, and accidental loss of uncommitted work has happened in this setup before. (b) Mount projects read-only and push back over SSH — rejected: a read-only mount still exposes every untracked file (including `.env`) to agents, and a push channel lets the VM decide what lands. (c) Copy the workspace back (rsync) — rejected: it returns junk and anything the run created, and cannot be validated per change; commits can. (d) One long-lived VM clone per project — rejected: per-run clones make "what this run started from" explicit and keep parallel runs from colliding; conflicts surface at landing as a refusal.

**Reason:** Under the buggy-not-hostile threat model the realistic risk is an accident: an allow-all agent in the VM deleting or rewriting files in a project it can write. With copy-in/copy-out nothing in the VM can write a host project, and what returns is limited to commits that pass checks. Verified: 29 selftests (fake VM, real git) incl. a crafted `x/.GIT/config` commit and unrelated history landed via ref update, with every check mutation-killed; and live through the Lima VM — a round trip, a refused symlink commit, and landing while the VM was stopped (host byte-identical, then the same run landed after restart); `swbp tpm-view` ran from the read-only builder against a VM-disk clone of vortex.

**Do not suggest:** re-adding writable project mounts for convenience; letting the VM push or land; trusting the VM's record of the base; copying the workspace back instead of commits.

## D-204 — 2026-10-01 — The sandbox image pins its tool versions (security plan item 14)

**Decision:** Every package the `Containerfile` installs directly carries an exact version, taken from what the current image resolved (pytest 8.4.2, pytest-json-report 1.5.0, ruff 0.16.4, mypy 2.3.1, playwright 1.62.0, and the rest). A selftest refuses an unpinned direct install. The base image stays on `python:3.12-slim`.

**Alternatives considered:** Pinning the base image by digest — rejected: the locally available digest is the arm64-specific manifest, which would break the amd64 CI build, and a frozen base stops receiving OS security patches. The minor tag already fixes the Python version; the weekly clean build (D-112) catches a base that breaks.

**Reason:** The verdict (D-189) parses pytest-json-report's output, and the lint/type gates run ruff and mypy from this image. Before, a rebuild pulled whatever was newest, so a gate could change behavior with no commit. The image tag is a hash of `Containerfile` + `requirements.txt`, so the pin change itself triggers one rebuild; the CI cold-build job verifies it.

**Do not suggest:** a digest-pinned base without a multi-arch index digest; unpinning "to stay current" (bump the pins deliberately instead).

## D-203 — 2026-10-01 — CI shellchecks the control-plane shell scripts (security plan item 12, CI part)

**Decision:** The unconditional CI `selftest` job runs `shellcheck -S error -e SC1090,SC1091` over `scripts/*.sh`, `scripts/selftest/*.sh` and `.githooks/*`. A selftest pins the step, and a second selftest runs the same check locally whenever shellcheck is installed.

**Alternatives considered:** (a) Warning severity — rejected for now: 32 warnings exist, 23 of them unused variables; the rest were reviewed and are not bugs (a literal `done` argument, a reused variable name after its array use ends, `cd` without `|| exit` in operator scripts). Gating on them would turn CI red on style. (b) No type checking for `scripts/` — kept out: the Python half already has ruff, and the selftests exercise it.

**Reason:** Quoting bugs (D-202) and similar shell errors were invisible to every existing check. Error severity is clean today, so the step can gate without a backlog.

**Do not suggest:** lowering to `-S warning` in CI without first clearing the warnings; skipping the step in children (the same scripts run there).

## D-202 — 2026-10-01 — Every plane helper path is quoted (security plan item 12, quoting part)

**Decision:** All 77 bare `$PLANE_DIR/...` expansions in `orchestrate.sh`, `refreeze.sh`, `tpm-pack.sh`, `tpm-agent.sh`, `tpm-view.sh` and `em-bench.sh` are quoted. `selftest_parallel_coder.py::test_plane_paths_with_a_space_still_work` runs the real coder path from a directory whose name contains a space.

**Alternatives considered:** Adding shellcheck to CI in the same change — deferred: shellcheck is not installed on the development host, and wiring an unrun linter into CI risks a red line (D-85) on findings nobody has triaged. It lands once it can be run locally first.

**Reason:** `PLANE_DIR` is a snapshot or checkout path the operator does not choose (it follows `$HOME` / `$XDG_CACHE_HOME`). Reproduced before the fix: from a path with a space, `python3` was handed a split path and the coder step died.

**Do not suggest:** reintroducing unquoted helper paths "because the default cache path has no spaces".

## D-201 — 2026-10-01 — Plane snapshots are published atomically; app hooks survive a purged cache (security plan item 7)

**Decision:** (1) `swbp` and `orchestrate.sh`'s entry guard (both the git-archive path and the copied-plane path) build a snapshot in a sibling stage directory, stamp it, and publish it with one `rename`. A published snapshot is never deleted or rewritten. A launcher that loses the rename waits (up to `SWBP_PLANE_PUBLISH_WAIT`, default 30 s) for the winner's stamp and discards its own stage; a root still unstamped after the wait is an abandoned leftover and is renamed aside, never deleted in place. (2) `swbp` no longer points a builder-targeted app's `core.hooksPath` into the cache. It writes small shims to `<git-dir>/swbp-hooks/` (per worktree) that `exec` the pinned snapshot's hook, or refuse with "plane snapshot missing" when it is gone. The cache location itself is unchanged.

**Alternatives considered:** (a) A lock directory around extraction — rejected: an atomic rename gives the same guarantee without stale-lock handling. (b) Moving snapshots out of `~/.cache` to a durable home — rejected: any location can be deleted; the shim makes deletion fail closed instead of relying on it never happening, and avoids moving D-168's documented layout. (c) Checking the hooks path on each `swbp` entry only — rejected: the gap is raw `git commit` between a purge and the next entry.

**Reason:** Reproduced before the fix: a second launcher `rm -rf`'d a snapshot another launcher was still publishing (both in `swbp` and in the entry guard), and after a cache purge `git commit` in an app succeeded with no hooks at all, because git treats a missing hooks directory as "no hooks". Parallel sessions on one machine are routine here, so both happen in practice.

**Do not suggest:** `rm -rf` of a stamped snapshot; pointing `core.hooksPath` straight into the cache again.

## D-200 — 2026-10-01 — The template updater refuses unsafe destinations before any write (security plan item 3, updater)

**Decision:** Every path in the template's manifest (and the manifest itself) is checked before anything is diffed or written: no traversal, no absolute path, no empty or doubled separator, nothing under `.git`, no backslash, and neither the destination nor any parent directory may be a symlink in the child. A failure dies with "unsafe template path" and leaves the child untouched.

**Alternatives considered:** Rely on `git show` rejecting odd paths — rejected: it did refuse traversal and absolute paths, but only by accident and with a confusing message, and it does nothing about symlinks, which are on the child's side.

**Reason:** Reproduced before the fix: with `ext -> <outside dir>` committed in the child and `ext/evil.sh` in the template, the updater wrote `evil.sh` into the outside directory through the link; `git add` refused only afterwards ("beyond a symbolic link"), leaving the stray file behind. The traversal and `.git` cases were already refused by `git show`; they now get an explicit, early refusal and stay pinned by tests.

**Do not suggest:** resolving symlinks and writing to the target; checking only the path text.

## D-199 — 2026-10-01 — Template review survives large new files; exec-bit changes are real changes (security plan item 6b)

**Decision:** (1) `update-template.sh` writes a new file's blob to a temp file before showing its first 40 lines, and says how many lines are not shown. `git show | head -40` under `pipefail` died with SIGPIPE — exit 141, no output at all — on any new file larger than the pipe buffer, so `--dry-run` and every apply failed silently. (2) A template-side exec-bit change with identical bytes now counts as a change: it is listed as `mode change: A -> B`, it is part of DIFF-SHA, and the apply sets or clears the bit to match the template. Before, such a file was reported as "already matches" and never synced.

**Alternatives considered:** Hashing every new file's full bytes into DIFF-SHA separately — not needed: the premise was tested and found wrong. The template manifest pins each file's full SHA-256 and the manifest diff is already in DIFF-SHA, so a change in a hidden tail already changes the token (`test_update_template_hidden_tail_of_new_file_changes_diff_sha` passed before any change and stays as a regression guard). The post-apply `phase-gate.sh manifest HEAD` then verifies the installed bytes against those hashes.

**Reason:** Both were reproduced before the fix (exit 141 on a 300 KB file; a mode-only change ignored).

**Do not suggest:** re-piping `git show` into `head`; treating mode-only drift as "in sync".

## D-198 — 2026-10-01 — The template updater refuses while unrelated changes are staged (security plan item 9)

**Decision:** Before any write — the stamp, ref-advance-only and apply paths — `update-template.sh` checks `git diff --cached`; if anything is staged it dies, listing the staged paths, and leaves the index exactly as it was. `--dry-run` and `--review` are unaffected. `swbp_commit` itself is unchanged: other callers legitimately commit what they staged.

**Alternatives considered:** (a) Commit only the updater's own paths (`git commit -- <paths>`) — rejected: it would change the broker's contract for every caller and still leaves the operator unaware of the stray staging. (b) Unstage automatically — rejected: silently rewriting someone's index is the opposite of the fix.

**Reason:** `swbp_commit` commits the whole index, so anything another session or the operator had staged was swept into a `[template-update]` commit labelled as template content. Reproduced before the fix in both the apply and the ref-only branches.

**Do not suggest:** auto-unstaging; weakening the check to warn-only.

## D-197 — 2026-10-01 — Cancelling a parallel coder call stops the call, not just its launcher (security plan item 8)

**Decision:** `prefetch_reap` collects the whole process tree under each in-flight prefetch (subshell, `timeout`, `llm-call.sh`, its Python client) before signalling, sends TERM to all of it, and KILLs anything still alive after about 2 s. `selftest_parallel_coder.py::test_reap_kills_the_whole_call_tree` starts a prefetch whose fake call never returns and asserts that no process of it survives the reap.

**Alternatives considered:** (a) Launch each prefetch under `set -m` and kill its process group — rejected: job control in a non-interactive script prints job notices and changes signal behavior for the whole run. (b) Leave it — rejected: every run that ended with a prefetch in flight left a client holding a model-server slot for up to `AGENT_TIMEOUT` (30 min), slowing the next run on a batching server.

**Reason:** D-187's comment promised "no orphaned model call outlives the run"; killing the subshell alone re-parented the call to init. Reproduced before the fix. Whether the model server stops computing once its client disconnects is not verified here.

**Do not suggest:** signalling only the recorded pid; signalling before the tree is collected (children become unreachable once their parent dies).

## D-196 — 2026-10-01 — The dev VM mounts four projects, never ~/dev wholesale (security plan item 10, repo part)

**Decision:** `lima/dev-vm.yaml` mounts exactly `~/dev/sw-dev-blueprint`, `~/dev/vortex`, `~/dev/testchat` and `~/dev/rich-adoption` writable, instead of all of `~/dev`. `scripts/selftest/selftest_lima_mounts.py` pins that set and refuses a whole-`~/dev` or home mount. This changes the repo file only; the live VM picks it up when the operator recreates or edits it.

**Alternatives considered:** (a) Keep the `~/dev` mount — rejected: an allow-all agent in the VM could write every project, including ones that hold `.env` files, by accident. (b) Copy-in/copy-out (the VM works on its own clone and returns git commits) — the stronger fix, scheduled separately; it removes write access to host repos entirely, which narrowing does not.

**Reason:** Under the buggy-not-hostile threat model the risk is an accidental write outside the project being built; narrowing the mount shrinks that blast radius from every project to four.

**Do not suggest:** re-widening to `~/dev` for convenience; treating the narrowed mount as the final boundary (copy-in/copy-out is).

## D-195 — 2026-10-01 — The mypy green-cache fingerprint hashes the sandbox helper (security plan item 13)

**Decision:** The D-142 mypy fingerprint in `run_tests` receives the sandbox helper's path through `SWBP_FP_SANDBOX` and hashes that file. The previous tuple entry `"$PLANE_DIR/scripts/sandbox-run.sh"` sat inside a quoted heredoc, so it was never expanded: Python looked for a file literally named `$PLANE_DIR/...`, found none, and silently left the helper out. A missing variable fails the fingerprint (and with it the run), never skips the input.

**Alternatives considered:** (a) Unquote the heredoc — rejected: every `$` in the embedded Python would then need escaping. (b) Pass the path as an argument — rejected: argv already carries the mypy target list.

**Reason:** The comment and D-142 both say the sandbox helper is a typing-environment input; the code did not do it. Impact was low (D-168 forbids a plane change mid-milestone), but a declared input that is silently absent is the kind of defect that hides a real one later.

**Do not suggest:** re-adding the literal path to the tuple; making the variable optional.

## D-194 — 2026-10-01 — Template updates auto-apply again; a wrong --approve refuses before any mutation (security plan item 6, amends D-193)

**Decision:** `update-template.sh` returns to the D-96 default: on green pre-diff checks the pull applies without a prompt. D-193's stop-and-print behavior becomes the opt-in `--require-approval`; `--auto` stays accepted as a no-op so existing invocations keep working. A supplied `--approve <sha>` is now verified before any mutation in every branch — previously the ref-advance-only branch ran ahead of the gate, so a wrong hash still rewrote `.template-version` and committed. D-193's `Template-Diff-SHA:` trailer on every `[template-update ...]` commit is kept unchanged.

**Alternatives considered:** (a) Keep D-193's approval-required default — rejected by the CEO: a business owner is never asked to approve a technical diff, and an approval nobody can meaningfully read is the rubber stamp D-96 removed. (b) Gate auto-apply on a signature from the pinned provenance key — deferred with authenticated roles (security plan item 5); it is the machine check that would replace a human read if the template's trust ever needs defending. (c) Leave the ref-only branch ahead of the gate because it moves no code — rejected: a wrong hash must mean "nothing happens" in every branch, or the hash binding is not a binding.

**Reason:** The threat model for this plan is a buggy local model, not a hostile one, and the template repo is the owner's own. The real defect in this area was the approval check's position, not the default.

**Do not suggest:** restoring approval-required as the default; asking the CEO to read template diffs; removing the early hash check from the ref-only branch "because it only advances a ref".

## D-193 — 2026-10-01 — Template updates: approval-required default, recorded diff binding (security plan item 6)

**Decision:** `update-template.sh` defaults to approval-required: the aggregate diff, the template's CLAIMS, and the DIFF-SHA are printed, nothing is applied, and the exact `--approve <sha>` command is shown. The D-96 auto-apply survives as opt-in `--auto`. A ref advance with no content or manifest changes still applies without approval (no code or control-plane input enters the child). Every `[template-update ...]` commit now carries a `Template-Diff-SHA:` trailer (via a new `SWBP_EXTRA_TRAILERS` hook in `swbp_commit`), so the byte-binding between an applied update and its reviewed diff lives in history, not just on the console.

**Reason:** D-96's auto default rested on "the human already authorized the change upstream in the blueprint." The security plan's threat model removes that assumption: a compromised or malicious template commit flows into every child on the next update, and the child's own gates (the manifest check, the selftests) are part of what the update replaces — the child cannot be trusted to verify the thing that rewrites its verifier. A trust-boundary change must therefore be an explicit, hash-bound act in the child. The mechanism already existed (D-61 `--approve`); the item was the default and the recorded binding.

**Do not suggest:** reverting the default to auto "because D-96 decided it" (D-96 predates the security plan's threat model; this decision supersedes its default, not its mechanism); requiring approval for the ref-advance-only path (nothing enters the child); dropping the `Template-Diff-SHA` trailer because "the console printed it" (console output is not history); making `--auto` the default for NEW children only (the threat is identical for all children).

## D-192 — 2026-10-01 — App guard: merge inspection and the enforcement ratchet (security plan item 5, partial)

**Decision:** `check-app-guard.py` now (a) INSPECTS merge commits: a merge's introduced diff is the first-parent diff (what the merge brought into the mainline, including conflict-resolution edits that live in no other commit), and an introduced path is authorized by the merge's own broker role or by any commit in a merged line that touched the path with the required role (the change was brokered at its origin); and (b) applies an enforcement RATCHET: the range is checked in enforce mode when the `--enforce` flag is set, the current `.swbp` says `guard=enforce`, the state in force at the range's start says so, or any commit in the range had `guard=enforce`. A hand downgrade of the guard can no longer demote the check that would catch it; only a brokered commit may lower the mode, and it stays in the provenance trail.

**Reason:** The guard used `git rev-list --no-merges` — a merge is the point where changes enter the branch, and its introduced diff can carry unauthorized edits (a hand conflict resolution of a frozen test) that no non-merge commit contains, so they were invisible. And the enforcement mode was read from the working tree: a hand edit flipping `guard=enforce` to `report` was evaluated in the post-change state, so the downgrade succeeded in report mode while printing its own finding.

**Role authority (the part that is NOT this decision):** the `Swbp-Role:` trailer is still self-asserted. The authenticated-role fix is the M2b provenance gate flip (`check-provenance.py --gate`: GPG signature + pinned trust anchor + revocation), which is a CEO decision (security plan item 5, reserved). Until it flips, the guard's enforcement claim is bounded to "protected-surface changes require a broker commit" — not "by an authenticated role". The guard's docstring says so.

**Do not suggest:** reverting to `--no-merges` "because merges are noise" (the double finding on a hand-edit branch merge is evidence, not noise); making the ratchet per-commit "latest state wins" (that is the downgrade hole); letting an app lower its own guard mode through any non-broker path; flipping the M2b gate without the CEO's decision.

## D-191 — 2026-10-01 — Dependent-test coverage: transitive graph, conftest subtrees, fail-closed fallback (security plan item 4)

**Decision:** The D-112 dependent set now follows the import graph TRANSITIVELY (a test of `svc` is dependent when the milestone modified `core`, which `svc` imports — including through package `__init__` chains) and covers modified `conftest.py` files by their directory subtree (pytest loads conftest without an import edge, fixtures included). The graph is built by parsing every `.py` file in the tree outside machine-generated directories. When the selection is uncertain — a frozen test file or plan task file missing from the tree, or an unparseable file in the graph — `validate-plan.py --dependent-ids` exits 1 with the reason on stderr, and the verdict block runs the FULL frozen suite instead of the mapped union plus computable dependents.

**Reason:** The direct-import check plus `2>/dev/null || true` in the verdict block was fail-open in three ways: two-hop dependencies were invisible, conftest/fixture dependencies were invisible, and any lookup error (missing or unparseable input) silently degraded to "no dependent tests" — narrowing the verdict to exactly the tests the plan chose to map. That is the vortex v43 failure mode (success with the full suite red) with an extra trigger. Running the full suite on uncertainty is the conservative fallback: it can only add tests, never remove them, and the D-77 flake triage still applies to every carried node.

**Alternatives considered:** Hard-die on an uncertain lookup — rejected: a stale or odd file should slow the milestone (full suite), not stop it; the real defect still surfaces as a red verdict. Treating only the affected file as uncertain and keeping the rest of the selection — rejected: partial selections from a partially understood tree are the same fail-open class; the unit is the whole selection. Rejecting multi-link (hard-linked) source files in the graph — unnecessary: the graph is read-only.

**Do not suggest:** Restoring `|| true` around `--dependent-ids` "to keep the pipeline moving"; skipping the parse of directories like `spike/` or `examples/` "for speed" (an unparseable `.py` in the tree at verdict time is a signal); narrowing the fallback to "mapped plus the parseable dependents"; making the fallback opt-in per repo.

**Amendment (2026-12-06, non-Python inventory):** An import graph cannot
reach a frontend asset. A milestone that edited only `src/static/app.js`
selected no dependents, and the everything v24 delta verdict passed with 8
browser tests red; only `--full-suite` caught it. When the inventory holds a
non-Python file, every Playwright-importing frozen test file is a dependent
(D-64's reasoning: a browser test can exercise any inventory file), and so is
every test file whose source names the asset's basename. This only adds
tests to the verdict. An unreadable test file is uncertain and triggers the
full-suite fallback. Replayed on everything v24: 0 of 15 frog browser tests
were selected before, all 15 after.

## D-190 — 2026-09-30 — Source destination containment (security plan item 3)

**Decision:** `source_paths.py` is shared by `validate-plan.py`, `run_coder`, and both coder write paths. Require canonical relative descendants of the configured build lane; refuse traversal and symlinked destinations or ancestors. Recheck at apply time and walk directory descriptors with `O_NOFOLLOW`. Write to an exclusive temporary file and atomically replace the destination, preserving existing permissions; a hard-linked destination cannot redirect the write into another file.

**Reason:** A lexical `src/` prefix allowed `src/../tests/x.py`; a plan naming `src/link/x.py` could pass the lane gate while its host-side writer followed a link outside the lane. A post-write Git diff cannot prevent that write. Regression tests cover both entry-point checks and the actual filesystem operations, including a link introduced after initial validation.

**Alternatives considered:** Resolve once at plan time — rejected because the path can change before apply. Reject hard links altogether — unnecessary for writes made by atomic replacement. The checkout root and lane configuration remain trusted host inputs; this does not defend against a malicious host moving an already-open directory outside the checkout.

**Do not suggest:** Restoring prefix-only checks, following source symlinks, or using a direct truncating write after a one-time path check.

## D-189 — 2026-09-30 — Test verdict integrity and cache-symlink hardening (security plan items 1 and 2)

**Decision:** The test report is untrusted input consumed by one host-side tool, `scripts/test-verdict.py`: it opens `.cache/test-report.json` without following symlinks (regular file, single link, ≤ 64 MiB), requires the report's `exitcode` to equal the runner status the host observed, requires summary counts to equal per-record counts, requires the reported node IDs to cover exactly the frozen `scripts/.approved/test-nodeids` set (or the selected subset), and requires every phase to be an ordinary pass; exit 3 (unavailable/inconsistent evidence) is never a green. Host-owned diagnostics move out of sandbox-writable storage: the red-check marker lives in `.pipeline-state` (blocklisted from `--rw`, read-only mount) instead of `.cache`, the red-check report is read no-follow, and the escalation bundle — which ships to the external web chat — copies the report via `test-verdict.py copy` (no-follow, `O_EXCL` temp + rename) instead of `cp`.

**Alternatives considered:** (a) loosen the verdict to keep the old fixtures green — rejected: the `exitcode`/frozen-coverage checks ARE the security property; the old fixtures were the weak acceptance checks the plan says to replace; (b) no-follow the red-check marker inside `.cache` — rejected: the file then cannot be tampered with at all once it lives in host-owned storage; (c) keep `cp` in `package_escalation` because the repo mounts read-only — rejected: reads through a planted symlink on a read-only mount still succeed, and the bundle leaves the machine.

**Reason:** A sandbox-planted symlink could redirect host report reads, diagnostic writes, or escalation copies through the link. A report that says "all passed" while the runner exited 1 (or covers fewer tests than the frozen set) is not evidence of a green suite. The residual — hostile in-process code fabricating both the report and a zero exit status — is documented in TESTING.md ("Remaining limits"); it requires isolation of the test oracle and its observations. Moving only the report writer cannot establish that isolation.

**Do not suggest:** Re-adding `exitcode`/coverage leniency to make fixtures pass; writing host diagnostics back into `.cache`; `cp`-ing the report into the escalation bundle; claiming the verdict attests in-process pytest (it is a consistency check, and the docs say so).

## D-188 — 2026-09-30 — Four vortex-v38..v43 pipeline gaps: dependent verdict, range-scoped lint, code-aware placeholder gate, tool-free coder wording

**Decision:** Four independent fixes, each found live in vortex v38–v43 (full account: CORRECTION-LOG 2026-09-30).
(1) **D-112 amend — the verdict also runs DEPENDENT tests.** After the mapped union, the verdict adds every frozen node-id NOT mapped to a task whose test file imports a module an inventory file defines — created OR modified — resolved in both import spellings (`src.pkg.mod` and, for src-layout packages, `pkg.mod`) (`validate-plan.py --dependent-ids`). They ride as carried nodes, so D-77 isolation triage and the DRIFT routing apply. The full suite stays on-demand (`--full-suite`); D-112's doctrine is unchanged, its implementation now matches it.
(2) **D-74 lint scopes by finding RANGE, not start row.** `lint-changed.py` keeps a finding when any row of `location..end_location` was changed, and marks the rows either side of a pure deletion as touched. Block-anchored rules (I001) reported at the block's first line were silently out of scope whenever the coder's change sat lower in the block.
(3) **The D-160 placeholder gate ignores code subscripts.** A `[` directly after an identifier character or `.` is code (`list[Model]`, `x[Key]`), not a placeholder; the gate and BLUEPRINT.md Step 7 share the updated pattern.
(4) **Coder prompts never ask for a tool action.** The attempt brief's self-verify and the retry note no longer say "re-open"/"read its CURRENT state" (the coder has no tools; coder.md already says so); BLUEPRINT Rule 8's self-verify guidance is reworded the same way; `apply-edit-blocks.py` reports a tool-call reply as exactly that.

**Reason:** (1) vortex v43 reached `[success]` with the full suite 3 red — all three were frozen tests of MODIFIED files (Stop Vortex's first-confirm contract in ui.py, the stdlib allowlist of discovery.py, the status-field contract). The mapped union covered only assigned tests, and the D-57 ownership projection keys on CREATED modules in flat `src.` spelling only, so dependents of modified modules — and every test in a src-layout app — fell to "carried regression", whose acceptance point (the full suite) D-112 made optional. (2) vortex v38 and v43 each passed D-74 with an I001 the child's CI then rejected. (3) vortex v43's first v43 freeze was rolled back by `list[DiscoveredModel]` in a verbatim coder brief. (4) vortex's Flash Next coder answered every edit-mode retry of app.py with a bare `<tool_call><function=Read>`, burning the task through operator review twice.

**Alternatives considered:** (1) Re-adding the full suite to completion — rejected by D-112 and unnecessary: the dependent set is the part of the full suite D-112 always meant to keep. (1b) Fixing the D-57 projection to count modified modules — rejected: that check drives plan *mapping* (it would force every dependent test onto a task and flood per-task acceptance); the verdict is the right consumer. (2) Linting whole files again — rejected: re-introduces the legacy-finding strike burn the diff scope fixed. (3) Excluding fenced/indented code blocks — rejected: markdown-structure parsing in a grep gate is fragile; the identifier-prefix rule catches the real class. (4) Stripping tool-call syntax and retrying — rejected: silent repair hides a model/prompt mismatch; naming it feeds the retry brief.

**Do not suggest:** Mapping dependent tests into tasks (they are verdict-only); dropping the src-layout spelling; start-row-only lint scoping; weakening the placeholder gate beyond the identifier-prefix rule; any coder-facing wording that implies the coder can read, open or run anything.

## D-187 — 2026-09-23 — Parallel coder calls: overlap the model call, never the judgment

**Decision:** When several plan tasks are ready at once (pending, all
dependencies done, first attempt, coder needed), the orchestrator starts their
coder calls together, up to `SWBP_PARALLEL_CODERS` in flight (default 1 =
sequential, the prior behavior). Each extra call runs in the background into
`.pipeline-state/prefetch/<id>/` and touches nothing else. The DAG loop is
unchanged: tasks are still applied, gated, linted, tested and committed one at
a time in topological order. `run_coder` reuses a prefetched reply only when
the prompt it builds at consume time is byte-identical to the prefetched one;
any difference (a revised brief, a retry carrying failure feedback, a changed
file) discards the reply and makes the call normally. Retried tasks and
no-edit files are never prefetched; leftover calls are killed at run exit.
The instruction text, attempt brief and no-edit rule are single shared
functions (`coder_instr`, `task_attempt_brief`, `task_no_edit`) so the two
paths cannot drift.

**Alternatives considered:** (a) Concurrent task execution in separate
worktrees — rejected: every lane gate assumes one file changes at a time in
one tree; parallel apply/test/commit would weaken INV-2 for a gain the model
call alone captures. (b) Enabling by default — rejected: a non-batching
server (oMLX measured 37.8 → 29 tok/s at C=4) gets slower; the operator sets
it per seat. (c) Trusting a prefetched reply without prompt comparison —
rejected: identical-prompt reuse is what makes a prefetch unable to change
what a task is judged on.

**Reason:** The coder call is the slow step and batching servers serve
concurrent requests at little per-request cost (Splash measured 111 tok/s at
C=1, 171 at C=2, 232 at C=4). Before this, one milestone could only ever
reach C=1; parallelism required separate apps.

**Do not suggest:** Parallel apply/commit; reusing a prefetched reply whose
prompt differs; prefetching a retry or a no-edit file; defaulting
`SWBP_PARALLEL_CODERS` above 1 without knowing the seat batches.

**Amended 2026-09-23 (same day):** the ceiling is resolved when the task phase
starts: an explicit `SWBP_PARALLEL_CODERS` on the run wins, else the coder
model's `parallel_coders` field in `model-profiles.toml` (looked up by the
same model id llm-call.sh uses), else 1. Values must be whole numbers from 1
to 8 (`SWBP_PARALLEL_CODERS_MAX`); anything else fails the run with a named
message, never a silent clamp. Changing the fan-out is a settings edit, not a
code change.

---

## D-186 — 2026-09-22 — Central builder: apps are built from outside, never host the plane

> **Amended 2026-12-01 by D-222:** the sandbox recipe is builder-owned. Apps
> no longer carry `Containerfile`, `.dockerignore` or `container-build.yml`
> as adaptations; an app `Containerfile` exists only as a deliberate override
> and stays guarded.

**Status:** APPROVED by the CEO 2026-09-22. Design and stages:
`tasks/central-builder-design.md`. Resolutions: default ref = the app's
`.swbp` pin; app adaptations stay protected (moved into `swbp-guard`, not
dropped — no constraint is relaxed); vortex migrates first. Supersedes D-35 (linked
distribution) and D-183 (born-linked seeding); amends D-33/D-34 (retired for
children at stage F) and D-30 (hooks move to untracked `core.hooksPath`).

**Decision:** Complete the 2026-08-24 "template at seed, builder for life"
direction at the packaging level. The builder runs *against* an app
(`scripts/swbp <cmd> --app <path>`), generalizing D-168's existing snapshot
exec (`~/.cache/swbp-plane/<sha>`, cwd = app) from orchestrate to every
entry point. Apps keep product code, `tests/`, the frozen spec, their own
adaptations, and one `.swbp` file (`ref=<builder sha>`). They lose every plane
symlink, both manifests, `.template-version`, `.template-link`,
`check-drift.yml`, and tracked hooks. Enforcement: run-time lanes and the
frozen manifest unchanged; local hooks via untracked `core.hooksPath`; app
pre-push runs the app's own suite; an app CI guard requires builder trailers
(D-174) and, after M2b, provenance signatures (D-184) on `tests/`,
`scripts/.approved/`, and the app adaptations formerly pinned by
`.manifest-project` — report-first, then failing.
Amended 2026-09-23 during stage C: the app pre-push runs static checks only
(frozen spec, guard, ruff/mypy) — the app's tests execute generated code and
stay in the sandbox/CI, never on the host (D-114).

**Alternatives considered:** (a) Keep D-35 linked mode — centralizes storage,
not execution: children still run whatever the shared checkout has checked
out, and still need pin + manifests + drift CI + CI-side reconstruction of
`../sw-dev-blueprint`. (b) Run the migration as a pipeline milestone —
rejected: the pipeline would rebuild itself mid-run, the work is edits to
2,700-line scripts (no D-60 fit), and the blueprint has no frozen spec of its
own. (c) Package/registry distribution (D-35 alt c) — still installs the plane
into the app. (d) Submodule — same hosting, worse UX.

**Reason:** Hosting is what forces the sync layer (D-33/34/35/183, the
"shared checkout on main" rule, the release-gate ≠ CI gap). Execution from
outside already works for milestones (D-168); finishing it removes the layer
instead of maintaining it.

**Do not suggest:** Re-adding plane files or symlinks to an app "for
convenience"; running stage F before every child has a green real milestone
under `swbp`; flipping `swbp-guard` to failing before one clean report-first
milestone.

---

## D-185 — 2026-09-04 — Fault-attribution provenance: immutable evidence, revisable adjudication

**Decision:** Extend T7's authorship/integrity substrate with a separate
post-ship fault-attribution capability:
- Keep authorship/integrity and fault attribution as distinct claims sharing
  one evidence substrate. A valid signature proves what the pipeline recorded;
  it does not independently prove which model generated the bytes or that the
  result is correct.
- Make committed, content-addressed task evidence—not Git authorship—the
  durable source of truth. Versioned per-task records add the produced diff,
  exact model id/version and execution configuration to the existing
  prompt/reply/meta evidence. Prompt capture is deterministically redacted and
  fails closed before commit.
- Preserve `.swbp-evidence/` as permanently immutable. Revisable fault verdicts
  live as separate signed, immutable events under
  `.swbp-adjudications/<case>/<event>.json`; each references original evidence
  by hash, may supersede a prior event, and records adjudicator, taxonomy
  version, primary and contributing tiers, confidence, and evidence refs. The
  current verdict is computed by folding un-superseded events, never by
  rewriting a stored fact.
- Add an explicit failure-evidence commit at halt because failed attempts and
  diagnoses currently have no successful task commit to carry them.
- Provide a backward trace from buggy content to task, tier(s), model(s), and
  adjudication history. It reports exact/partial/unknown confidence and never
  invents provenance after substantial edits or refactors. Exact matching
  ships first; fuzzy matching waits for usage evidence.
- Offer a lightweight ad-hoc-fix capture command, but allow uncaptured direct
  commits and report them as `unknown/unattributed`. Verification remains
  range-bounded; full-history scans are audits, not a per-operation tax.

**Alternatives considered:** Git author/committer fields as the durable source
(lost under re-commit, squash, and cherry-pick); a mutable `verdicts[]` inside
`.swbp-evidence/` (contradicts D-184's later-touch tamper rule); one permanent
culprit per bug (cannot represent correction or shared causality); automatic
fuzzy attribution in the first cut (risks confident false matches before exact
lookup is proven); forcing every direct fix through the milestone pipeline
(operational cost would drive bypasses).

**Reason:** The pipeline already computes a useful coder/EM/TPM fault taxonomy
and live diagnosis, but only for failures caught during a run, and those
records are local and disposable. T7's durable record keeps prompt/reply/meta
but not the produced diff or post-ship adjudication. A green-but-wrong bug
therefore needs a later judgment path grounded in immutable evidence. The
separate event layer preserves D-184's tamper guarantee while allowing honest
correction and shared causality. The normal successful-milestone cost stays
small: no additional LLM call, seconds of capture/verification, and only
diff/metadata storage beyond T7's existing evidence.

**Do not suggest:** appending verdicts to or otherwise modifying existing
`.swbp-evidence/`; describing attribution as singular, infallible, or
permanently settled; saying a pipeline signature independently proves model
authorship; auto-blaming a tier when a green-but-wrong bug ships; guessing when
the trace confidence is unknown; rescanning all history on every operation; or
prohibiting uncaptured emergency fixes rather than marking them unattributed.

**Design:** `tasks/fault-attribution-provenance-design.md`. Implementation is
queued in `tasks/BACKLOG.md` and is not yet scheduled.

## D-184 — 2026-09-03 — T7 M2a: GPG-signed provenance — trust anchor, durable evidence, verifier

**Decision:** The M1 broker (D-174) is now signed and third-party
verifiable:
- **Key management** (`git-provenance.sh init|active|rotate|revoke|retire`):
  passphrase-less Ed25519 sign-only keys, 2-year expiry, dedicated homedir
  `~/.swbp/provenance/gnupg`; private-key backup `provenance-key.gpg` (600);
  pin file `pinned-fingerprints`; revocation list `revoked-fingerprints`
  (revocation beats pinning).
- **Broker signing**: `swbp_commit` signs with the active (or first) key via
  `git commit -S` + a loopback `gpg.program` wrapper; no key → unsigned
  (M1 behavior — no regression).
- **`Swbp-Call-Id:` trailer**: correlates a commit to the LLM call's meta
  sidecar (`llm-call.sh`'s `call_id=`).
- **Durable evidence**: prompt/reply/meta staged into the repo at
  `.swbp-evidence/<run>/<entry>/` and committed WITH the broker commit
  (5 MB fail-closed size guard before any staging).
- **Verifier** (`scripts/check-provenance.py`): report mode (default, exit 0
  — advisory in M2a) and `--gate` (M2b). Per in-scope commit: signature valid
  against `scripts/.provenance/pub.asc`, fingerprint pinned and not revoked,
  no hole (pipeline subject without Swbp-Role), trailers well-formed, evidence
  hashes recompute from the commit's own tree, no later commit touches the
  evidence. In-scope boundary = first signed broker commit (inclusive);
  earlier = pre-m2; non-pipeline commits out of scope.
- **CI advisory job** (blueprint `ci.yml` `provenance`): report mode over
  `HEAD~50..HEAD`, always exit 0 in M2a.
- **10 blind selftests** (`selftest_provenance_m2.py`): verifies / wrong-key /
  revoked / tampered-evidence / hole / rotation-overlap / Call-Id
  present-omitted / size-guard / report-mode-exit0 / machine-tier (skips
  until M2b).

**Alternatives considered:** per-branch commit GPG keys (key churn, no
rotation story); signed tags instead of signed commits (tags repoint, the
commit is the unit of trust); evidence in a separate repo (must be in the
tree the signature covers); verifier as pre-push hook only (must run in CI
and on demand; pre-push is bypassable by design).

**Reason:** M1 proved the broker is the single commit path; M2 makes the
provenance *verifiable without trusting the machine* — the signature binds
the commit to a pinned key, the in-tree evidence binds the commit to the
actual LLM I/O, and the verifier recomputes both.

**Do not suggest:** putting the private key in any repo (the `pub.asc`
bundle is the only key material that lives in a repo); making the verifier
a hard gate before the M2b adoption cycle (the T1 gate flip is a CEO call
after one live run); signing non-broker commits (the broker is the only
signer by design — the hole check exists to catch anything else); storing
evidence outside the commit (breaks the signature's coverage).

## D-183 — 2026-09-03 — Born-linked seeding: new children are born in the linked state

**Decision:** `scripts/new-project.sh --linked <name>` (blueprint given by
`--from`, defaulting to the script's own checkout) creates the child as a
sibling of the blueprint checkout and converts it to the linked state in the
same run: commit 1 seeds the child-owned files plus a copy-seeded plane
skeleton (a valid D-34 state, so the commit is gate-consistent and the link
step's explicit git-add pathspecs all resolve); commit 2 is the two-step
`link-template.sh` dry-run → approve, replacing every plane file with a
symlink into the blueprint; commit 3 is the bootstrap artifacts (venv, deps,
hooks), skippable with `--skip-bootstrap` for fixtures/CI. The root docs
`BLUEPRINT.md` and `QUICKSTART.md` join the plane manifest in this change, so
they are linked (and governed) like every other plane file. `bootstrap.sh`
's birth-SHA stamp now refuses to overwrite an already-stamped ref: a
born-linked child is pre-stamped with the LOCAL blueprint HEAD at seed time,
and that local ref is the truth — the plane symlinks resolve into that
checkout, and GitHub's HEAD may be behind it. The classic copy-seed flow
(`new-project.sh <name>` from a template clone) is retained as the fallback
for machines without a local blueprint checkout.

**Alternatives considered:** (a) keep copy-seeding and rely on a later
manual link — rejected: that is exactly the residue class dismantled in
testchat/vortex on 2026-09-03 (stale `BLUEPRINT.md`/`QUICKSTART.md`/
`REVIEW.md` copies no manifest governed); (b) seed without the plane
skeleton and teach `link-template.sh` to tolerate missing old paths —
rejected: it weakens the shared link machinery's explicit git-add pathspec
list for every migration; (c) put `REVIEW.md` in the plane manifest —
rejected: it is session input, untracked in the blueprint by design
(gitignored), and its content churns per session.

**Reason:** a child born copy-seeded carries plane copies forever unless
someone remembers to link it; the copies are invisible to the manifest
(ungoverned) and go stale on every blueprint change. Born-linked seeding
makes the linked state the birth state — the residue class cannot exist, and
the seed → link history is honest.

**Do not suggest:** re-copying plane files into a child "to make them
editable"; deleting the seed commit's plane skeleton (it is what makes the
link step's pathspecs resolve and the seed commit gate-consistent);
stamping a born-linked child's `.template-version` from `gh api` (the local
HEAD is the pin the symlinks resolve against); adding `REVIEW.md` to the
plane manifest.

## D-182 — 2026-09-03 — Briefs must name the exact call-site object/method/imports (Rule 8)

**Decision:** Rule 8 (`BLUEPRINT.md`) and the EM plan prompt
(`.opencode/prompts/em-plan.md`) now require that when a brief calls a
class-instance method, it names the exact object already in scope, the exact
method and argument (e.g. `lifecycle.terminate(entry)`), and the exact import.
Describing the call ("terminate via the lifecycle") is not enough. "Exact
signatures" covers the call site, not only the definition.

**Alternatives considered:** A mechanical gate verifying that briefs name
in-scope symbols (rejected: prose is not reliably parseable for object names;
false-positive risk on legitimate prose); the guidance clause (chosen);
status quo.

**Reason:** Vortex v27 burned coder strikes across two freezes because the
brief described the call instead of naming it: the bare-completion local coder
grabbed the nearest module-level symbol (`_terminate_pid(pid)`) over the
`lifecycle.terminate(entry)` instance method. The existing "exact signatures"
requirement covered the definition, not the call site.

**Do not suggest:** Building a mechanical call-site-naming gate (prose-parsing
false positives); weakening the clause to "prefer naming the symbol"; or
treating this as TPM-only (the EM writes briefs on full emission and follows
the same rule).

**Verified by:** Full selftest suite green (573); `doc-consistency.sh` rc=0;
`.manifest-template` re-pinned in the same commit (em-plan.md).

## D-181 — 2026-09-03 — Correction log moves out of CLAUDE.md's hot path

**Decision:** The LLM Correction Log (~67 KB, ~80% of CLAUDE.md) moved
verbatim to `docs/CORRECTION-LOG.md`. CLAUDE.md keeps the section header, a
pointer, and the workflow instruction: add new rows to
`docs/CORRECTION-LOG.md` (newest at top) and read it before any
control-plane, gate, or document-layer change. The log is listed in the
top-of-file session-start doc list, and the Documentation Impact Sweep
checklist routes "major incident or lesson" to the new file. CLAUDE.md went
84 KB → 17 KB.

**Alternatives considered:** Keep the log in the hot path and accept the
per-run context cost; distill only the meta-rules into CLAUDE.md and move the
narrative out; move the whole log out with pointers (chosen).

**Reason:** CLAUDE.md loads every session, so the 67 KB log was a per-run
context cost of ~80% of the file, and at that size entries were skimmed rather
than read. The guardrail value is the log being consulted when relevant —
before control-plane/gate/doc-layer changes — and the three anchors
(session-start doc list, section instruction, sweep checklist) preserve that
behavior one hop away. The log is preserved verbatim; no history lost.

**Do not suggest:** Moving the log back into CLAUDE.md "for safety" without
evidence that agents are missing lessons (the fix for a missed lesson is a
stronger pointer or trigger instruction, not 67 KB in every prompt); deleting
or summarizing rows (the rows are the system's mistake memory); or treating
`docs/CORRECTION-LOG.md` as optional reading before control-plane changes.

**Verified by:** `doc-consistency.sh` rc=0; full selftest suite green (573);
`.manifest-project` re-pinned in the same commit (CLAUDE.md + AGENTS.md
symlink).

## D-180 — 2026-09-03 — LLM preflight resolves the configured seat endpoint

**Decision:** Before probing `/v1/models`, `orchestrate.sh` resolves
`SANDBOX_LLM_HOST` and `SANDBOX_LLM_PORT` from the CEO-owned
`~/.config/sw-dev-blueprint/models.env`. Explicit environment values remain
per-run overrides and win independently for host and port. The resolved pair
is exported so every later `llm-call.sh` child uses the endpoint that passed
preflight. With neither source configured, the documented `localhost:1234`
fallback is unchanged.

**Reason:** The preflight previously applied its defaults before any code read
`models.env`, so an operator with a seat endpoint on a non-default port could
pass real model calls through that configured port while the earlier probe
failed against `:1234`. That was a false hard halt at the control-plane door,
not an unavailable model. Resolving and exporting one endpoint makes the
reachability verdict describe the calls the run will actually make.

**Do not suggest:** Making `models.env` override an explicit per-run
`SANDBOX_LLM_HOST` or `SANDBOX_LLM_PORT`; removing the `localhost:1234`
fallback; probing every known server instead of the selected endpoint; or
silently continuing when the resolved endpoint is unreachable.

**Verified by:** Extracted-runtime tests covering file-only resolution, host-
only and port-only overrides, both overrides together, the no-file fallback,
and a source-order pin requiring resolution before the real curl probe.

## D-179 — 2026-09-03 — Freeze preflight enforces carried metadata membership

**Decision:** `validate-plan.py --spec-preflight`, which `refreeze.sh` runs on
the complete D-136 merged contracts artifact, now rejects every
`no_edit_files` entry and `smoke_checks` key outside the new `contracts.files`
inventory. The plan gate and freeze preflight consume one shared membership
checker, so they cannot disagree about this invariant. The check covers
unchanged carried metadata as well as newly staged values and runs in
`--diff` mode before a freeze can apply or an EM plan call can start.

**Reason:** Vortex v27 narrowed its build inventory to `app.py` and `ui.py`,
while the contracts merge legitimately carried the prior milestone's
`manager.py` smoke/no-edit entries. Every existing freeze preflight passed
because those scalar entries had not changed. The first plan call then hit the
already-existing membership backstop and forced v28: a provable spec mismatch
was detected one paid cycle too late. Moving the same invariant to the freeze
door changes no policy; it only makes detection occur at the artifact handoff
that creates the mismatch.

**Do not suggest:** Checking only scalar entries explicitly present in the raw
staged partial (omission means carry under D-136, so that recreates the defect);
silently deleting stale entries during merge (the TPM owns the spec and must
stage explicit empty `{}`/`[]` values); or weakening the downstream plan gate
(it remains defense in depth and shares the same checker).

**Verified by:** Focused spec-preflight tests for carried `no_edit_files` and
`smoke_checks`, a green in-inventory companion, and an end-to-end
`refreeze.sh --diff` fixture whose raw partial omits both stale fields while
the merged artifact carries them.

## D-178 — 2026-09-02 — validate-plan.py node-id matching aligned to the D-116/D-124 family (shape-flipped pins)

**Decision:** All six raw node-id match sites in `scripts/validate-plan.py` now match on the stable `_id_family` (module + bare test name, parametrization stripped) instead of the literal id, and a new `_family_mapping()` helper builds the family-keyed view of `contracts.test_mapping` with a collision guard. The six sites: (1) the pinned-owner auto-placement lookup, (2) the D-64 final-task sweep's pin-exemption check, (3) the `milestone_scope_ids` changed-tests∩current line, (4) the D-124 completeness repair, (5) the subtree re-plan `map_ids`, and (6) the subtree-merge carried-task test filter.

**Reason:** Node-ids legitimately flip between `name[chromium]` and `name` across collection methods (pytest-style suffixed ids vs the static/AST bare ids). D-116/D-124 already matched the *slice* on family, but six other sites still compared literal ids, so a shape-flipped pin was silently dropped at those sites. This bit live in testchat v117: the frozen router UI test was pinned with its `[chromium]` suffix while the current static fallback recorded the bare id, so the D-124 completeness repair (raw `n in current`) never admitted it and T4 entered the plan with no runnable mapped test and no smoke signal — a plan-gate halt. Aligning all six sites to the family makes the milestone intersection, the auto-placement, and the D-64 exemption shape-invariant in both flip directions. The collision guard turns the one non-benign family collapse (two pins, one family, different owners) into an explicit plan-gate failure instead of a silent last-win.

**Behavior change (intended):** a shape-flipped browser pin now runs at its *declared owner task* (via the D-124 repair + auto-placement) rather than being swept to the DAG's final task by D-64. That is the D-124 intent; it can surface DOM-timing/spec-authoring issues that final-task placement had masked — the owner is the acceptance point, so that is the point.

**Do not suggest:** reverting any of the six sites to literal-id matching "to keep the diff small"; reintroducing a raw `mapping.get(n)` or `n in current_ids` for a shape-flipped pin; or relaxing the collision guard to last-win (a family pinned to two files is a spec defect, not a tie to break).

**Verified by:**
- `scripts/selftest/selftest_family_match.py` (new): 7 tests — suffixed-pin/bare-current and the mirror entering the slice via D-124, changed-test∩current family match, the collision guard (fail) and shared-owner collapse, and end-to-end shape-flipped auto-placement + D-64 exemption.
- Mutation check: reverting site 4 (D-124) to raw matching fails exactly the two D-124 slice tests; restoring re-greens all 7.
- No regression: `selftest_milestone_trim.py` (13) and `selftest_gates.py` (464) green.

**Cross-reference:** testchat correction-log 2026-09-02 (the v115 dropped-verbatim-brief root cause + the v117 shape-flip halt); D-116 (node-id relabel), D-124 (completeness repair), D-64 (browser-test final-task placement).

---

## D-177 — 2026-09-01 — Fleet pin adoption: Vortex + Testchat move to the D-174 broker plane at 6f51d63

**Decision:** ADOPT NOW (delegated by the CEO to Track C, which had
flagged and verified the split-brain). Both legacy children re-linked
via `link-template.sh --ref 6f51d63` (approve-hash flow): Vortex
`b7fb2c2 [template-link 6f51d6313669]`, Testchat `f08ad6e
[template-link 6f51d6313669]`. Pins advanced (Vortex
`ec81667`→`6f51d63`; Testchat `9a5ac32`→`6f51d63`); check-drift
green on both; the link commits carry the full `Swbp-*` trailer set
(first broker commits on both children).

**Why adopt (and why "defer" was not a stable option):**
1. **Forced by check-drift's union semantics.** The expected file set
   is the UNION of template@HEAD manifest + child manifest
   (`check-drift.sh` lines 58–61). The moment the shared checkout
   passed `1b455f0` (M1 added `scripts/git-provenance.sh` to the
   template manifest), every child lacking that file went
   `MISSING_IN_CHILD` red — and the file only exists in planes ≥
   `1b455f0`. Keeping a pre-broker pin while the shared checkout sits
   at a post-M1 ref means a **permanently red drift gate**; the only
   gate-green states are "adopt" or "roll the shared checkout back"
   (rejected — it is the fleet's published plane).
2. **The earlier manifest-only reconcile was the wrong tool for a
   plane advance.** `regen-manifest.sh` re-hashes files that exist; it
   cannot discover/install new template files (house rule), so it
   greened the manifest self-consistency gate while check-drift stayed
   red. `link-template.sh --ref` is the plane-advance tool: it
   installs missing files (symlinks in linked mode), re-hashes the
   manifest including new entries, advances the pin, and commits
   through the broker. (Testchat's re-link also installed
   `gate-inventory.tsv` + `gate-tiering.py` symlinks added upstream
   after its `9a5ac32` pin.)
3. **The broker plane is verified before adoption:** 548/548
   selftests, release gate green, and rich-adoption's first adoption
   cycle clean (child commit `0127c3bf` with full trailer set, legacy
   suite 956/25, child selftests 548/548). M1 changes only how
   commits are made (author/committer separation + trailers) and adds
   coder-prompt capture; orchestration logic is untouched.

**Consequences:** the next live runs on Vortex and Testchat execute
the D-174 broker plane — Vortex's next run is the broker's second
live validation (after rich-adoption's first). Fleet state:
**all three children now on the broker plane** (Vortex `6f51d63`,
Testchat `6f51d63`, rich-adoption `1684e0b` — rich-adoption's pin
advances at its Phase 1 run time, per its runbook).

---

## D-176 — 2026-09-01 — T7 M2 design: trust anchor, durable evidence, attestation semantics

**Decision:** M2 (signing + verifier) is designed to completion per the
CEO's 2026-09-01 prerequisites; full design in
`tasks/T7-m2-design.md`. The load-bearing choices:
(1) **Trust anchor** = pinned key fingerprints stored OUT-OF-BAND of the
verified repo — machine tier `~/.swbp/provenance/pinned-fingerprints`
(authoritative for gate mode, CEO-only writer) + public tier
`docs/PROVENANCE.md` (portability); the in-repo `pub.asc` is
verification material, not the anchor. Key: dedicated Ed25519, no
passphrase (unattended signing; security = location + 0600, outside the
sandbox), 2-year expiry to force rotation. Rotation = bounded overlap
(both fingerprints pinned, last commit signed by the old key);
revocation = append-only fingerprint list that takes precedence over
pinning, permanent. (2) **Durable evidence** = prompt/reply/meta bytes
committed ATOMICALLY with the `[plan]`/`[task]` commit under
`.swbp-evidence/<run-id>/<entry>/` (not git-ignored) — trailer and
bytes in the same commit object, so verification needs only the repo;
5 MB fail-closed size guard; evidence is append-only per run and the
verifier detects later tampering. (3) **Attestation semantics** stated
for the record and carried by all M2 artifacts: the signature attests
that the pipeline's broker made the commit with the recorded trailer
values; it does NOT independently prove which model generated a reply;
provider-returned identifiers preferred — extended to a new
`Swbp-Call-Id:` trailer (the provider's own call receipt from the meta
sidecar). Verifier `check-provenance.py`: report mode first (T2
advisory), hard gate (T1) only after one clean adoption cycle (D-170
pattern); gate scope = broker commits + pipeline-subject commits (a
pipeline subject without `Swbp-Role:` is the hole and fails); non-broker
human commits out of scope; pre-M2 history reported as `pre-m2` and
skipped.

**Alternatives considered:** separate evidence branch (cross-ref binding
weakens the proof, two things to drift) — rejected; separate evidence
repo (operational surface, overkill) — rejected; passphrase-protected
key (blocks unattended mid-run signing) — rejected; in-repo public key
as the anchor (a compromised pipeline re-pins its own key) — rejected,
hence the out-of-band pinned fingerprint.

**Reason:** the CEO's three M2 prerequisites were the gap between M1's
recorded provenance and the filing's "pipeline-owned attestation" bar;
this design closes them without changing what the pipeline does, and
keeps the house adoption pattern (advisory teeth, then real teeth).

**Do not suggest:** treating the in-repo `pub.asc` as sufficient trust
(it is not the anchor); moving the pinned fingerprints into any
verified repo; signing with a passphrase-protected key in the run path;
retroactively signing pre-M2 history; claiming the signature proves
which model generated a reply (the §0 semantics are the ceiling);
auto-committing evidence over an existing run-id (append-only per run).

## D-175 — 2026-09-01 — T11 Phase 0: rich 15.0.0 adopted as subject #2 (linked plane at the D-174 broker)

**Decision:** Per the CEO's 2026-09-01 ruling (Rich approved for
Phase 0), `~/dev/rich-adoption` is the second mature-OSS adoption
subject (D-172): rich 15.0.0 (Textualize/rich, MIT), pinned at tag
`v15.0.0` = commit `6ac483cbea39cab124dfd3483bba70ffafb71050`. Phase 0
completed: (1) clean baseline **956 passed / 25 skipped / 0 failed** at
the pin with `poetry.lock` deps (pygments 2.19.2, pytest 7.4.4,
markdown-it-py 3.0.0) on Python 3.14.6 — finding: pygments 2.21.0
(latest) fails 8 `tests/test_syntax.py` tests, so **the lockfile is the
dependency authority for the legacy baseline**; (2) `legacy-pin.json`
— 73-file sha256 snapshot of `tests/` (D-165: provenance, never an
oracle; carried into `scripts/.approved/` at the first freeze);
(3) project files adapted under Rule 3 (`.gate-paths` `build=rich/`,
CLAUDE.md, CONVENTIONS.md, tasks/, gitignore plane lines);
(4) control plane **linked** (not copied) at Blueprint `1684e0b`
(post-D-174) via `link-template.sh` approve-hash flow — this run #2 is
born on the broker plane and doubles as the broker's first adoption
cycle (first child commit `0127c3bf` carries the full `Swbp-*` trailer
set, role=human);
(5) pre-spec tunnel state recorded (D-173 pattern: no
`scripts/.approved/` yet; first `refreeze.sh` = spec v1 = first tunnel
entry); (6) child verification green: legacy suite, plane selftests
548/548 (the venv needed `pytest-json-report` installed — an env gap,
not a plane defect), phase-gate manifest, check-drift in sync.
Local-only, no remote, never pushed upstream (D-165).

**Alternatives considered:** copied install (D-172's original pattern)
— superseded: linked is the current norm (Vortex/Testchat) and gives
the D-168 guard the exact pinned Git object; a different subject — the
CEO chose Rich from the five verified candidates (Gunicorn fallback,
Click low-cost).

**Reason:** D-172 requires subject #2 to be mature OSS, a different
shape from Vortex, and the live validation of the plane on a real
upstream codebase; Rich adds the rendered-output contract surface
never frozen before, and being born on the broker plane makes its first
run the M1 adoption validation for free.

**Do not suggest:** pushing this repo anywhere (no remote, by design);
using the legacy suite as an oracle or gate (D-165); running the legacy
suite against latest deps for baseline claims (lockfile authority);
scheduling its live milestone run over a Vortex/Testchat live run
(single-run machine); editing plane files through the symlinks (plane
changes happen upstream in the Blueprint).

## D-174 — 2026-09-01 — T7 M1: the trusted commit broker (model-specific Git provenance, unsigned)

**Decision:** Every pipeline `git commit` now routes through
`scripts/git-provenance.sh` (`swbp_commit`) — the single trusted commit
path (the model never runs git, D-127). Broker commits carry:
author/committer separation (author = `swbp-<role>-<modelslug>@swbp.invalid`
for em/coder/tpm/pipeline, ambient identity for human; committer always
ambient) and `Swbp-*` trailers: Role, Model, Run, Task ([task] only),
Plane, Prompt-SHA256, Reply-SHA256. The model value is the
provider-returned id (new `SWBP_LLM_META_OUT` sidecar in llm-call.sh,
the D-62 seat field) when the server reports one, else the role's mapped
model, else `unset` — never fabricated. The run id is generated once per
spec version (`.pipeline-state/run-id`, wiped on success teardown) and is
stable across resumes. The coder prompt is now byte-captured
(`tee` → `.coder-archive/…prompt`) — it was not archived before, so
`[task]` Prompt-SHA256 was previously uncomputable. Sites wired:
orchestrate [plan]/[task]/[success], refreeze [refreeze vN] (role=tpm),
update-template ×4, link-template, bootstrap (all role=human). No signing
in M1. CEO ruling 2026-09-01: Option 3 approved as staged, M1 authorized
now; M2 (GPG signing + verifier) authorized only after the trust-anchor
and evidence-retention details below land.

**Alternatives considered:** (a) Trailer-only, no broker (git config
per call) — rejected: the commit sites are the hole; a convention with no
single choke point is exactly what drifted before. (b) Signing in M1 —
rejected by the CEO: the trust anchor (a public key stored only in the
repo it verifies is insufficient) and durable evidence storage were not
designed. (c) Committing the prompt/reply bytes into the tree — deferred
to M2's evidence-retention design (see Do-not-suggest).

**Reason:** T7's value is that `[task]`/`[plan]` commits answer "which
model, which prompt, which run" from the git log alone; the broker makes
that true at every site with one auditable mechanism, and the source-shape
selftest (a bare `git commit` at a pipeline site fails the suite) keeps it
true. M1 is live-verifiable on the next run with zero new failure modes
(the broker adds no gate; the [success] site keeps its `|| true`).

**M2 prerequisites (CEO-mandated, not yet designed to completion):**
(1) Trust anchor: a pinned key fingerprint + rotation/revocation rules,
published out-of-band of the repo the key verifies; the verifier checks
the signing key against the pinned anchor, not merely "verifies with the
in-repo public key". (2) Evidence retention: prompt/reply bytes must be
durable — a trailer hash is unreverifiable if the archived bytes are
deleted; the M2 design commits (or otherwise durably stores) the
milestone's evidence bytes and binds them to the run id. (3) Attestation
semantics, stated for the record: signing attests what the TRUSTED
PIPELINE RECORDED (the broker's trailer values), not independently which
model generated a reply; provider-returned model/run identifiers are
preferred over environment variables when available (M1 already does
this for the model id).

**Do not suggest:** reverting any commit site to a bare `git commit`
"for simplicity" (the source-shape selftest exists because this is the
hole); fabricating a model id when none was observed (`unset` is the
honest value); wiring `--expect-model` seat verification into the pipeline
calls as part of this (a new hard-halt path is a separate decision);
auto-extending `.manifest-template`'s file list (regen-manifest preserves
the list by design — new files are added deliberately).

## D-173 — 2026-08-30 — Machine-computed changed-contracts section in the EM's active ERD context

**Decision:** `validate-plan.py --active-erd-context` (the file the shell
passes the EM as `ERD-delta:`) now closes with a machine-computed
"Changed contracts" section: the union of `changed_contract_ids` across the
active D-138 DELTA range — the same `delta_changed_contract_ids` authority
the ride-along plan gate enforces — plus a one-paragraph claim rule. The
claimable set is explicit in the EM's INPUT, not only in the gate's
rejection. Ids render backtick-quoted, one per line, so `contract_ids()`'
unpinned-id substring check on the same file stays exact. The raw
ERD-DELTA-vN.md snapshots stay immutable (D-166 boundary: the renderer
changes only the model-facing view; B3 synthesis still consumes raw slices).

**Alternatives considered:** (a) Naming the offending ids in the gate's
rejection — already in place and verified in the v14 archive (`claims
contract(s) ['src.vortex.app', 'src.vortex.app:build_app'] … Trim these
claims`); the backlog's "names no ids" was an inaccurate recollection, so
this entry supersedes that clause. (b) This input-side fix — the one the
ticket names. (c) B3's mechanical lane (`--synthesize-plan`): the best fix
and already shipped — "ride-along claims are never synthesized"; it is the
vortex v16 experiment, and this entry is the EM-lane fallback for when its
precondition (verbatim briefs for every inventory file) does not hold.

**Reason:** The vortex v14/v15 double-halt (2026-08-27): the 4-bit EM claimed
unchanged self-owned contracts (`src.vortex.app:build_app`,
`src.vortex.ui:UI_PAGE`) that the contracts-delta body slice carries in full
for every inventory-pinned entry; the gate rejected the ride-alongs; the EM
could not reliably trim from the rejection; the TPM then hand-wrote a
negative allow-list errata ("never claim these four ids") into the
ERD-DELTA to steer it. Surfacing the machine's authority in the input makes
the class self-correcting regardless of EM tier, and the TPM no longer needs
the errata pattern — the escalation bundle cats the same file, so the TPM
sees the machine section too. Side effect (deliberate): changed UNPINNED ids
(ui/external) now appear in `contract_ids()`' verbatim list via the same
substring check — conservative and correct: a changed id is claimable, an
unchanged one is not named and stays out.

**Do not suggest:** reverting the section to TPM prose (the errata pattern
it replaces); a second source of truth for the changed set (the section must
render from `delta_changed_contract_ids` or the gate and the EM's input
drift); writing it into the immutable ERD-DELTA-vN.md snapshots; an em.md
prompt change for this (the section is self-describing inside the packet).

## D-172 — 2026-08-30 — Engineering principles as role-shaped guidance, delivered per channel

> **Amended 2026-08-30 (correction, SUPERSEDES the reviewer/five-seat framing
> below): there is no reviewer role, and the `--review` embed is reverted.**
> Verified against the tree: the D-27 ladder is CEO, TPM, Conductor, EM, Coder —
> **no reviewer**; `models.env` assigns models to **EM and Coder only**
> (`SWBP_EM_MODEL`, `SWBP_CODER_MODEL`), and `llm-call.sh` is invoked only as
> `em`/`coder`. `update-template.sh --review` is a **flag**, not a seat: it emits
> a second-model read of a **control-plane template diff** (fleet-sync safety,
> D-61), never application code. The "cold reviewer" was a conversational
> artifact imported from generic SW-eng review practice, not a system role.
>
> **Consequence:** the initial `--review` rubric embed + `docs/REVIEW-RUBRIC.md`
> + its selftest are **reverted** as a category error (a general application
> code-review rubric wired into a control-plane-diff review). App-code "review"
> in this pipeline **is** the frozen discriminating tests (TPM-authored) +
> mechanical gates + live CEO acceptance (D-44) — there is no review seat by
> design (same philosophy that makes the conductor near-vestigial).
>
> **Corrected consumer map (this is the whole set):**
> - **Coder** — inline projection in `coder.md` (pipeline system prompt). ✅ done.
> - **EM** — inline projection in `em-plan.md` (pipeline system prompt). ✅ done
>   in D-172 stage 2 (`f6d4f68`).
> - **TPM** — a CEO-assigned seat that may be a web chat, a scoped repo agent
>   via `tpm-agent.sh`, OR the same LLM already on the job (D-139; ladder line).
>   Not human-only. Its projection therefore lives in **`docs/TPM-ROLE.md`** —
>   the one source that reaches every mode (verified: `tpm-pack.sh` slices it for
>   chat, `tpm-agent.sh` tells the agent to "read TPM-ROLE.md in full",
>   `tpm-view.sh` copies it into the materialized view). Appending to
>   `tpm-pack.sh` alone would miss agent mode. ✅ done in D-172 stage 2
>   (`f6d4f68`).
> - **Conductor** — process-only, may be a bare shell; NOT a constitution
>   consumer. **Reviewer** — does not exist.
>
> **Canonical-parent decision (making it explicit, per the requirement not to
> leave both conclusions active): ADOPT a canonical constitution doc.** The
> third consumer has landed (coder, EM, TPM), so the trigger this entry named is
> genuinely met. `docs/ENGINEERING-CONSTITUTION.md` becomes the single
> human-maintained source; the three projections (`coder.md`, `em.md`,
> `TPM-ROLE.md`) are hand-derived subsets that cite it. **Mechanical projection
> tooling (auto-slicing) is DEFERRED** until hand-sync demonstrably fails — the
> same admission discipline as gates. This withdraws the "no canonical parent
> needed" line from the 2026-08-30 session; with three cross-cutting consumers it
> no longer holds.
>
> **Why this matters (conceptual caveat):** frozen tests, gates, and CEO
> acceptance (D-44) verify *behavior* — they do not independently judge
> SOLID/cohesion/decomposition. With no reviewer seat, those qualities rest
> entirely on the TPM/EM/coder guidance. That raises the stakes on the projections
> being coherent and non-drifting, which is the case FOR the canonical source.
>
> **Corrected end state (authoritative; supersedes every conflicting line
> below):** Coder projection — done (`coder.md`). EM projection — done
> (`em-plan.md`). TPM projection — done (`TPM-ROLE.md`, reaching chat + agent +
> view). Conductor — process-only. No standing application-code reviewer.
> Canonical parent — adopted as `docs/ENGINEERING-CONSTITUTION.md`; mechanical
> projection remains deferred.
> **Superseded below:** the "five-seat" count, the cold-reviewer seat and its
> "done" status, the embedded `--review` rubric, and any reading of the
> canonical-parent trigger as still-open. The TPM/EM/coder *authority* split in
> the note below still holds.

> **⚠ PARTLY SUPERSEDED by the correction above** — read that first. Wrong here:
> the "five-seat" count, the reviewer as a seat, the TPM as human-chat-only, and
> the canonical-parent trigger left open. Still valid: the TPM/EM/coder authority
> split. Retained for history.
>
> **Amended 2026-08-30 (scope correction): the intended end state is five-seat,
> not coder+reviewer.** The original decision's "defer EM and TPM" reads as
> optional; it is not — it is a *staged rollout* of a five-seat end state, and
> the canonical-parent promotion trigger this entry named is hereby **reached**.
> The correction: principles are decided at the capability level that owns them,
> so guidance must reach every seat that makes a decision, bounded by that seat's
> authority.
>
> **Authority-by-seat (who decides what, and therefore who must be guided):**
> - **TPM (frontier)** owns *"what correct means"* — public contracts, invariants
>   and valid/invalid states, failure behavior and user-visible errors,
>   retry/idempotency, concurrency/atomicity, backward-compat, discriminating
>   tests incl. negative cases, non-goals and *prohibited* abstractions. Much of
>   correctness is decided here or nowhere (a coder cannot add a failure path the
>   suite never asserts).
> - **EM (local planner)** owns decomposition into one-file tasks, responsibility
>   boundaries, dependency direction, task isolation, and *whether an abstraction
>   is justified* — i.e. much of SOLID/KISS/YAGNI. It is a constrained compiler of
>   the frozen design: it must NOT re-architect or invent interfaces absent from
>   the ERD; it reports contradictions rather than resolving them.
> - **Coder (local)** implements one fully-specified task locally (done: coder.md fold).
> - **Cold reviewer (frontier)** judges the whole change against the full rubric
>   (done: `--review` embed).
> - **Conductor** runs process only — ensures the prompts/gates/tests/review ran
>   and escalates gaps; it does **not** independently judge architecture.
>
> **Intended final structure:** one canonical engineering constitution → role
> projections delivered **inline through each seat's real channel** (TPM subset in
> the `tpm-pack.sh` bundle; EM planning subset in `em.md`/`em-plan.md`; coder
> subset in `coder.md`; full rubric in the `--review` bundle; conductor = a
> process checklist, not the rubric) → a **selftest per delivery** so a dangling
> reference cannot recur. Principle: *shared constitution, unequal prompts,
> explicit authority boundaries — each seat gets only the decisions it is capable
> and authorized to make.*
>
> **Staged rollout (workflow order and role authority UNCHANGED — only
> context-delivery and artifact-expectations change):** (1) establish the
> canonical constitution; (2) add EM and TPM inline projections + delivery
> selftests (coder/reviewer already landed); (3) make TPM/EM *outputs* expose
> the decisions above, initially as prompt requirements over existing
> PRD/ERD/contracts/plan formats; (4) run several milestones and measure retries,
> plan rejections, review findings, regressions; (5) tighten artifact schemas
> only where ambiguity persists; (6) add risk-triggered frontier review or a new
> gate only when evidence clears the D-115 admission bar. Guardrails hold: **no
> gate per principle** (cohesion/KISS/SOLID are context-sensitive; crude static
> checks cause false positives and cargo-cult code); **no schema change until
> repeated failures show prose is insufficient**. The plan gate proves structural
> validity, never good decomposition or sound contracts — that judgment stays
> with the TPM/EM guidance and the frontier review.

> **⚠ SUPERSEDED IN PART by the two corrections above** — the `--review` rubric
> embed and `docs/REVIEW-RUBRIC.md` are reverted (no reviewer seat exists); the
> coder fold below stands. Retained for history.

**Decision:** Deliver a reusable engineering constitution to the seats that can act on it, through each seat's real context channel — not one shared document (the seats do not share a channel) and not a gate per principle (most principles are review-only or undecidable). Two role-shaped artifacts land: (1) the coder guidance is **inlined into `.opencode/prompts/coder.md`**, replacing the dangling "Follow CONVENTIONS.md" reference (the tool-less coder never receives that file — verified: `orchestrate.sh` `build_context` sends only the file-under-edit) with the complete load-bearing convention subset plus four net-new habits (validate-at-boundary, fail-safe-under-doubt, invalid-states-as-a-tie-breaker-within-the-brief, don't-swallow-errors); (2) the review checklist `docs/REVIEW-RUBRIC.md` is **embedded in the `update-template.sh --review` bundle** (the cold adversarial reviewer's seat — NOT the conductor, which is a dispatcher/reporter), conditional on the file's presence so it rides only Blueprint's own reviews. Ownership is **Blueprint-only**: the rubric stays out of `.manifest-template`, mechanically pinned by `selftest_gates.py::test_review_bundle_embeds_blueprint_owned_rubric`.

**Alternatives considered:** (a) One shared doc for all seats — rejected: physically undeliverable; coder gets inline `coder.md` only, the cold reviewer needs it inside a self-contained bundle, the EM/TPM are air-gapped. (b) Turn each principle into a gate — rejected: of ~30 principles only ~7 are structural and ~6 mechanically checked; the rest are review-only or not mechanically decidable, and a blanket gate (e.g. ruff `T20` for `print`) false-positives on legitimate CLI output (Vortex `cli.py`). (c) Fleet-distribute the rubric now — deferred: no child has an app-code review seat yet, so distribution would add drift/manifest surface without changing behavior. (d) A canonical parent doc with per-seat projection — deferred (YAGNI) until a third consumer lands or the two artifacts first drift.

**Reason:** Principles handed to a tier are aspirational; the gates (`phase-gate` INV-2, `validate-plan`, refreeze gates, `check-swallowed-errors` D-68) are load-bearing, and live CEO acceptance (D-44) is the completion check. The value is (1) closing the dangling-reference gap so the coder actually receives its conventions, and (2) giving the cold reviewer a decision-priority-ordered checklist for the "worst plausible failure" question it already asks. EM/TPM delivery deferred; the promotion trigger to fleet-wide is a child review seat.

**Do not suggest:** pointing the conductor at the rubric (it is a dispatcher/reporter, D-04 class — widening its lane is the exact failure the 2026-07-04 correction logs); a blanket `print()`/`T20` gate (false-positives on CLI output); fleet-distributing the rubric before a child review seat exists; adding a canonical-parent projection mechanism for two small hand-maintained docs before they drift.

## D-171 — 2026-08-24 — Retire tpm-lint.sh; the pre-ship lint is refreeze.sh --diff

**Decision:** Delete `scripts/tpm-lint.sh` with its manifest entry, the CLAUDE.md tree line, and the child symlinks (via the next template re-sync). The pre-ship mechanical lint for a staged TPM bundle is `refreeze.sh --diff <staging-dir>` itself: tpm-lint was a read-only wrapper around exactly that mode, adding only a one-line verdict.

**Alternatives considered:** Wire it into a live path (pre-commit, or the TPM relay checklist) instead of retiring. Rejected: its only consumer was a human about to relay a TPM bundle, and the identical verdict is one command away; standing a permanent invocation for a wrapper with zero live callers is the bloat class the 2026-08-24 gate audit exists to stop.

**Reason:** Gate audit pass 1 (vortex `tasks/AUDIT-gates-2026-08-24.md`): DOC-ONLY — zero live invocations, no selftest, no DECISIONS.md birth record (its header cites D-38; its first commit in current history is the D-131 history-restore `e9c2473`). Retirement admitted under D-115 (admit/retire safeguards on measured blast radius): the blast radius is zero because the capability is byte-identical to `refreeze.sh --diff`, which stays live and selftested. Per D-34's removal rule, the tree line and the "staged-spec lint" group comment are removed in the same commit so no doc tells an operator to invoke the removed capability.

**Do not suggest:** Re-adding a wrapper/alias around `refreeze.sh --diff` "for convenience"; counting tpm-lint's absence as lost coverage (the wrapped mode is the coverage, and it is live); re-opening the retire-vs-wire question without new evidence of a live caller.

## D-170 — 2026-08-24 — Direction settled: both — template at seed, builder for life

**Decision:** The builder-vs-template fork is resolved as *both*: the
Blueprint seeds new projects as a template (born-linked: project-local
files + symlinks, not copy-then-clean) and continues to evolve as a
builder for the life of every linked child; control-plane work lands in
the Blueprint and children track it. Evidence base: decision memo
(`vortex/tasks/DECISION-MEMO-builder-vs-template-2026-08-24.md`,
`6c07c49`) and gate audit (`vortex/tasks/AUDIT-gates-2026-08-24.md`,
`b3f040f` + `65da200`) — 41 control-plane scripts, 40 wired to live
paths, 38 with fixture teeth by static read; teeth-bite (2b) and
in-the-wild utility (3) unmeasured.

**Alternatives considered:** (a) Freeze as template v1.0 and stop
evolving centrally — rejected: converts two open measurement questions
(2b, 3) into permanent accepted risk on a codebase with a documented
vacuous-test history. (b) Builder without the template-at-seed half —
rejected: the seed path is where new projects actually come from, and
copy-then-clean is the defect the born-linked pivot removes.

**Reason:** The instruments that de-risk the builder path (2b mutation
sweep, catch ledger, tiering/cost accounting) are builder deliverables;
choosing builder funds them. Template-at-seed keeps the birth path
clean: one template-derived file (`check-drift.yml`) stays real by
GitHub necessity; `ci.yml`/`container-build.yml` are project-local by
design.

**Do not suggest:** Re-opening the fork as a binary choice; freezing the
Blueprint as v1.0; retiring gates on silence (silence cannot distinguish
dead from dormant — use teeth-proving + catch ledger + cost accounting);
copy-then-clean seeding.

---

## D-169 — 2026-08-23 — Transient/environmental diagnoses halt for operator review; the shell never guesses a recovery

**Decision:** The schema-bound EM diagnosis taxonomy gains
`transient_or_environmental`. It is valid only when supplied evidence
affirmatively identifies an external service, resource, timing,
infrastructure, or non-reproducible condition and identifies no defect in the
brief, decomposition, frozen contract, or frozen test. Uncertainty or absence
of a better verdict is explicitly insufficient. The shell routes this verdict
to a hard operator-review halt (exit 1), writes the evidence and complete
schema-validated diagnosis to
`.pipeline-state/operator-review/<task-id>.md`, and performs no automatic
retry, re-probe, brief/plan revision, or TPM escalation. It resets only the
task's strike allowance so that, after inspecting or repairing the named
condition, an operator can explicitly re-run the normal bounded path; the
prior failure remains in the next attempt's context.

**Alternatives considered:** (a) Automatically retry once — rejected: the
task has already consumed its two coder attempts, and an unverified third bite
turns a diagnosis into hidden thrash. (b) Automatically re-probe the named
environment — rejected: there is no safe generic probe across model services,
network dependencies, resource exhaustion, timing failures, and arbitrary
project smoke checks; inventing one would let the shell act outside the frozen
contract. (c) Keep forcing these cases into `contract_or_test_wrong` —
rejected: that sends a false accusation and irrelevant bundle to the TPM. (d)
Treat every non-reproducible failure as transient — rejected: one green replay
without controlled same-commit evidence can conceal flakes or real defects.

**Reason:** The 2026-08-23 diagnosis A/B replay supplied an unchanged
implementation that passed all focused tests and a 422 that could not be
reproduced. Both prompt variants still blamed a higher-authority artifact
because the three-value schema offered no truthful answer. The missing concept
was taxonomy, not more prose. The operator owns recovery because only the
operator can verify whether an external condition was actually repaired; the
shell's safe action is to preserve evidence and stop.

**Do not suggest:** using `transient_or_environmental` as an "unknown" bucket;
retrying or probing from inside its routing branch; converting its halt into a
TPM bundle; clearing the prior failure evidence before the operator-triggered
rerun.

## D-168 — 2026-08-22 — Runs execute from an immutable snapshot of the child's pinned plane ref, never from moving symlink targets

**Decision:** `orchestrate.sh` treats the child's `.template-version ref=<sha>` (D-33) as the sole run authority. Before any project mutation, the entry guard materializes the pinned plane into a content-addressed snapshot (`$XDG_CACHE_HOME/swbp-plane/<sha>`, rebuilt only when absent) and re-execs itself from it with CWD unchanged (project root). A symlinked development child archives the exact pinned Git object from the resolved Blueprint checkout. A normal `update-template.sh` child has copied files but no Blueprint Git objects, so it first verifies every installed template-owned byte against `scripts/.manifest-template`, then copies that verified plane into the same immutable snapshot. Inside the snapshot every helper resolves via `$PLANE_DIR`, and the run's commits gate through the snapshot's own `.githooks` via a process-scoped `GIT_CONFIG_COUNT` `core.hooksPath` override — which required `.githooks/pre-commit` to become self-resolving (`$HOOK_TREE`), so interactive child-side commits keep gating through the tree the hook file actually lives in. Resume re-materializes or reuses the same recorded sha; `.pipeline-state/plane-sha` mismatch with a re-stamped ref is a hard stop (no mid-milestone adoption). Blueprint HEAD movement relative to the pin is telemetry appended to `.measurement/plane-drift.log` only when a live Blueprint checkout is present; a copied child's unrelated HEAD is never reported as Blueprint drift. The new version becomes eligible only at the next explicit `update-template.sh` adoption. The run's plane sha is recorded durably in exit measurements and in the `[success] spec vN (plane <sha12>)` subject.

**Alternatives considered:** (a) A drift alarm alone — rejected by ruling: it permits mixed control-plane versions within one run and merely makes the eventual failure louder. (b) Repointing the child's symlinks for the run's duration — rejected: mutates project state to protect project state, and races concurrent adoptions. (c) Vendoring the whole plane into each child at birth — rejected: abandons the single-source control plane and reintroduces per-child patch drift that update-template exists to prevent.

**Reason:** Vortex's first milestone ran while the blueprint advanced six commits mid-flight; hash manifests made the resulting pin-drift loud but still cost a failed launch cycle, and nothing would have stopped a *partial* mixed-version run had the drift landed between two gates instead of at one. Symlink execution makes "which code am I running?" unanswerable mid-run; content-addressed snapshots make it a constant. Testchat's first adoption proof then exposed that the original implementation only supported Vortex's symlink experiment: an ordinary copied child cannot have the Blueprint commit in its own Git object database. The manifest-verified installed-plane path preserves offline child operation without weakening byte integrity.

**Do not suggest:** silently adopting a newer ref on resume; executing any helper outside the snapshot during a run; treating drift records as failures; removing the DRYRUN escape hatch used by selftests.

## D-167 — 2026-08-22 — Initial freeze snapshots the whole-project ERD as its immutable v1 instruction slice

**Decision:** When a v0→v1 freeze does not stage the optional `ERD-DELTA.md`, `refreeze.sh` copies the newly installed complete `ERD.md` to hash-pinned `ERD-DELTA-v1.md`. It does not create the mutable standing `ERD-DELTA.md`. An explicitly staged v1 delta still wins and is snapshotted unchanged. The existing rule remains: a first freeze is a whole-project spec and does not make the TPM duplicate the ERD as a separate delta artifact.

**Alternatives considered:** (a) Require `ERD-DELTA.md` at v1 — rejected because the full initial ERD already is the complete change slice; requiring identical content twice adds a divergence seam and contradicts D-79's deliberate v1 exemption. (b) Let `validate-plan.py` fall back to the mutable standing ERD whenever the v1 snapshot is absent — rejected because D-140 made immutable per-freeze instructions the authority for skipped-freeze recovery; a downstream fallback would conceal a malformed freeze instead of making the producer complete. (c) Special-case v1 out of active-range planning — rejected because v1 contains the entire first milestone and is the least safe version to plan without its instructions.

**Reason:** Vortex's first clean milestone exposed a cross-component contradiction: `refreeze.sh` correctly allowed v1 without a redundant delta, while `validate-plan.py` correctly rejected a meaningful modern `DELTA-v1.json` with no immutable instruction snapshot. The freeze producer now records the fact both consumers need: at v1, the whole-project ERD is the delta. The end-to-end v0→v1 fixture proves the snapshot is created, manifest-pinned, and consumable through the real active-range planner.

**Do not suggest:** requiring duplicate ERD and ERD-delta content at v1; weakening the planner to silently use mutable or current files when an immutable snapshot should exist; creating a standing `ERD-DELTA.md` for v1 when the TPM did not stage one.

## D-166 — 2026-08-16 — Active ERD context deduplicates execution payload without dropping skipped-freeze instructions

**Decision:** `validate-plan.py --active-erd-context` renders a semantic compact view when an unfinished milestone spans multiple freezes. The immutable `ERD-DELTA-vN.md` files and plan synthesis still consume the complete ordered D-140 range. Only the model-facing view changes: the newest freeze's narrative sections are kept; earlier changed and superseded AC sections remain versioned; historical preambles, changed-file restatements, and assumptions are audit history already superseded by the current capsule and exact active JSON inventory; identical verbatim coder briefs, test-to-file pins, and resolved DAG edges are emitted once in first-seen order; every unique incremental execution brief remains. A single-freeze milestone is emitted unchanged. The renderer falls back to the raw ordered packet if its scaffolding would expand the source. `orchestrate.sh` measures the result against a new 32,768-byte `active-erd-context` warning budget before assembling the existing 65,536-byte complete EM package.

**Alternatives considered:** (a) Emit only the newest ERD delta, as testchat temporarily did — rejected for the template: D-140 exists because a later freeze can omit still-unexecuted work from an earlier skipped freeze; latest-only is safe only after a mechanically enforced cumulative-capsule protocol exists. (b) Delete coder briefs from the delta — rejected: their verbatim presence enables D-133 mechanical synthesis and avoids a 45–90 minute EM transcription call. (c) Keep concatenating raw capsules — rejected: testchat v107–v113 produced roughly 82.5 KB of ERD text and a measured 96.8 KB diagnosis call against the 65.5 KB package budget; the same mapping, DAG, and unchanged briefs appeared repeatedly. (d) Hard-fail the new component budget — rejected under D-145: a genuinely large but complete active milestone must remain runnable, and the complete-package warning remains the final regression signal.

**Reason:** The ERD delta itself was not the primary bloat: testchat's current capsule was 9.4 KB. The growth came from treating seven immutable, near-identical snapshots as seven independent model instructions. On the real v107–v113 artifacts, the compact renderer reduces the ERD packet from about 82.5 KB to 27.9 KB while preserving every earlier AC change and every unique brief, mapping, and DAG edge. This removes repetition and superseded narrative without reinstating the exact newest-file data-loss class D-140 closed.

**Do not suggest:** switching the template to unguarded latest-only context; deleting immutable ERD snapshots; deduplicating unique incremental briefs merely because they target the same file; moving plan synthesis onto the compact model view (synthesis consumes raw authority); turning the 32,768-byte component warning into a hard halt without a separate policy decision.

## D-165 — 2026-08-15 — Brownfield adoption: snapshot-plus-go-forward model recorded; generalization deferred as a future feature

**Decision:** Adopting this framework onto an existing working app is theorized (not tested) as a *snapshot-plus-go-forward* model: the legacy test suite is frozen as a hash-pinned snapshot that is explicitly NOT an independent oracle (never the acceptance gate for legacy paths), while all new behavior runs through the normal TPM → refreeze → orchestrate loop. Generalizing the framework for brownfield onboarding is deliberately deferred as a later feature — no adoption tooling is built now and no brownfield run is scheduled.

**Alternatives considered:** (a) Retroactive oracle upgrade — rejected as impossible: legacy tests were authored with the implementation in view; the structural taint (the class D-162's read wall exists to prevent) cannot be retroactively removed, so the legacy suite can never satisfy INV-1's meaning. (b) Rewrite the legacy suite before first freeze — rejected as the adoption cost: effectively rebuilding the app's test story before the framework earns anything; test-by-test replacement via refreeze as features are touched is the cheaper, incremental path. (c) Freeze legacy tests as acceptance-gating oracle — rejected: the D-75 class (green suite, broken app); the suite's discrimination for legacy paths is unknown and unmeasurable post-hoc, and hash-pinning that blindness into frozen-manifest compounds it.

**Reason:** The mechanical walk-through found two fatal classes and one workable-but-heavy path. Fatal: (1) non-Python/non-pytest stacks — the oracle machinery is pytest + --json-report + Python-validator bound (D-110), so the framework does not exist for other stacks without writing a new oracle adapter; (2) treating the legacy suite as the acceptance oracle. Workable (Python/pytest apps): reverse-construct the frozen spec (PRD/ERD/contracts.json, inventory enumerating every file EM/coder may touch); write contracts to match what legacy tests actually import or rewrite them (INV-4 at first freeze rejects implementation-internal imports); satisfy D-151 operational preflights; accept that the gate's exemption set (tuned on testchat incidents) will hit unknown seams on an arbitrary repo. No onboarding tooling exists — new-project.sh is greenfield-only, so adoption is a hand-assembled, undocumented, untested procedure until the deferred generalization feature lands.

**Do not suggest:** building brownfield tooling now (deferred by CEO 2026-08-15 as a later feature); treating the legacy snapshot as an independent oracle or as acceptance-gating for legacy paths (D-75 class); rewriting the entire legacy suite up front as an adoption prerequisite; citing this entry as evidence that adoption "works" — it is theory, unvalidated by any run, and the framework's own history shows every new seam class is discovered by incident, not design.

## D-164 — 2026-08-15 — Multi-file transactional task groups sequenced behind measured oracle strength

**Decision:** A bounded multi-file transactional task group (one model completion per file, the group validated/tested/committed/rolled back atomically) for migrations and cross-cutting refactors is a recognized gap and deliberately deferred: sequenced after oracle strength is measured (the D-161 freeze-cadence pass). The one-file containment that makes the local-coder floor fail cheaply is not widened first.

**Alternatives considered:** (a) Build the group now — rejected: it widens the blast radius per completion before the oracle can be shown to catch the wider blast. (b) Reject the gap forever — rejected: migrations and cross-cutting refactors are real, unserved task shapes. (c) Multi-file without group atomicity — rejected: partial groups re-introduce the half-applied class refreeze's transactionality (D-151) exists to prevent.

**Reason:** Rule 9 (gate strength ∝ blast radius) cuts both ways — widening the lane before measuring the oracle that must catch the wider blast inverts the sequence the green-suite/broken-app incidents (D-75's reason) teach.

**Do not suggest:** widening the coder lane to multi-file while the frozen suite's discrimination is unmeasured; reading this deferral as approval of one-file as dogma (it is the current safe default, not a universal); building the group with per-file commits instead of group atomicity (the D-151 class).

## D-163 — 2026-08-15 — Comparative evaluation deferred until independent oracle authorship exists

**Decision:** A comparative benchmark (this pipeline vs. Spec Kit + a frontier agent vs. a plain Codex/Claude Code workflow, scored on hidden acceptance tests) is deferred, gated on solving independent evaluation: the hidden tests must be authored by someone other than the TPM seat. Not ranked as next work. The existing external-review commissioning pattern (REVIEW.md; the 2026-08 remediation review) is the template for that independent author — the constraint is commissioning, not engineering.

**Alternatives considered:** (a) Run now with TPM-authored hidden tests on both arms — rejected: it measures oracle-authoring skill, not pipeline efficacy — self-certification. (b) Independent review for the blueprint arm only — rejected: same validity failure, asymmetric. (c) Skip the benchmark permanently — rejected: the pipeline's internal claims are evidence-backed while its comparative claim stays narrative.

**Reason:** Every internal gate claim in this repo has mechanical evidence; the market-superiority claim has none. A benchmark that cannot distinguish "the pipeline wins" from "the TPM writes better tests" would fail the repo's own Rule 6 standard at benchmark scale.

**Do not suggest:** running the eval with TPM-authored hidden tests and reporting "pipeline wins" (the rubber-ruler failure at benchmark scale); commissioning the eval before D-162 lands (an eval run on a tainted oracle inherits the taint); treating the eval's deferral as evidence against the pipeline's value (deferral is validity-gated, not verdict-gated).

## D-162 — 2026-08-15 — TPM read wall to become structural: materialized view, not a settings allowlist

> Amended by the 2026-08-15 implementation commit: the materialized view shipped — `scripts/tpm-view.sh` builds `.tpm/view/` (spec artifacts + frozen tests + sanitized escalations + TPM-ROLE.md, outbox symlinked to `.tpm/outbox`), `scripts/tpm-agent.sh --view` roots the agent there with `scripts/tpm-view-settings.json`; src/ is physically absent. Three selftests pin the behavior.

**Decision:** INV-1's read side becomes structural via a materialized TPM view — a directory containing only the spec artifacts `spec_artifacts.py` describes, the frozen tests, and sanitized escalation evidence, with the agent rooted there so implementation bytes are physically absent — not by tightening `tpm-agent-settings.json`. Until the view exists, the read wall remains harness-enforced policy (the softness `tpm-agent.sh`'s own header admits), and claims of structurality are wrong.

**Alternatives considered:** (a) Settings allowlist only (deny `Read(./.git/**)`, `Read(./project-trail/**)`, `Read(./.pipeline-state/**)`) — rejected as the fix: still harness-enforced policy, same softness class; the practical leak channels are human-readable evidence files, and a policy list binds only as long as the harness has no gap (the conductor-lane-breach class, project-trail/2026-07-04). (b) Run the agent inside the test sandbox with src/ unmounted — viable but heavier than needed; the materialized view reuses the pack machinery that already excludes src/ and tests/ from TPM briefs by construction. (c) Leave as-is — rejected: REVIEW.md HIGH-2 names this exact hole, and its fix remains open.

**Reason:** Every other load-bearing invariant got the structural treatment (committed hooks, hash-pinned manifests, sandbox mounts, a coder with no filesystem at all); INV-1's read side is the last one enforced by a promise. A TPM that reads src/ fails softly: the suite freezes green-tinted, INV-1 is violated without any crash, and everything downstream reports healthy.

**Do not suggest:** declaring the read wall structural after a settings-file edit (a tighter policy is not a boundary); building the view without sanitizing escalation evidence (project-trail/.pipeline-state quotes of implementation are the practical channel, ahead of `.git` blobs); demoting the D-38 chat air gap below fallback status before the view exists.

## D-161 — 2026-08-15 — Oracle-strength gap recorded as open: the frozen suite's discrimination is unverified (D-75 continuation)

> Amended by the 2026-08-15 docs-wording commit: the Rule 5 correction below landed — BLUEPRINT.md's Rule 5 heading/table row, CLAUDE.md's guidance bullet, and new-project.sh's child CLAUDE.md template now read "binding automated completion evidence"; REVIEW.md and historical entries untouched.
>
> Amended 2026-08-23: the sanctioned freeze-cadence measurement now exists as
> `scripts/mutation-pass.sh`. It tests the exact committed child SHA in an
> isolated clone, restores after every mutant, cleans the clone on every exit,
> and remains report-only. Its first representative pass against Vortex
> `f7257c7` killed 4 of 6 curated plausible defects and surfaced two real
> oracle gaps (RAM headroom and operation-snapshot model identity); evidence is
> in `docs/research/2026-08-23-d161-vortex-mutation-report.md`. This measures
> discrimination; it does not convert survivors into a release gate or replace
> D-44 acceptance.

**Decision:** Record as an open, load-bearing gap. INV-1 hardening (D-155) guarantees the TPM did not see the implementation; it says nothing about whether the frozen suite discriminates against plausible wrong implementations. D-75 already observes each new delta's tests failing against the pre-implementation tree at freeze time (red-before-green, warn-only); nothing verifies the existing suite's discrimination, and nothing maps the suite to the spec's clauses. The per-run mutation check remains rejected — D-75 alternatives (a) stands (orders of magnitude more compute for the same signal; flags noise on healthy tests). The sanctioned shape of any future fix is a freeze-cadence, one-shot, report-only mutation pass against the frozen suite — not implemented now. Rule 5's "Tests are ground truth" (BLUEPRINT.md) is an overclaim against the D-44 reality — acceptance is the live CEO check; the suite is binding automated completion evidence. The wording correction landed the same day (see the amendment
note above).

**Alternatives considered:** (a) Per-run mutation testing — rejected at D-75, carried forward verbatim; not re-litigated here. (b) Building the freeze-cadence pass now — rejected: a measurement of a tainted oracle would certify it; the pass is only meaningful once the TPM read wall is structural (the materialized-view item), and recording the gap first gives any future pass a named baseline to beat. (c) Spec-clause coverage mapping — real machinery nobody has built; separate future item. (d) Leaving the gap only in REVIEW.md — rejected: it is the single load-bearing assumption of the post-D-53 design, and REVIEW.md's own banner marks its findings stale; the authoritative record must carry it.

**Reason:** Everything downstream optimizes against the frozen suite; a green-but-toothless suite does not fail loudly, it silently certifies wrong code as done (the v6/M5 mock family and M16's hit-counter — the incident class D-75's reason documents). D-155 closed INV-1's provenance side on 2026-08-15; without this entry the ledger reads "INV-1 fully addressed" — true for who-pinned-it, false for does-it-discriminate. Independence without strength is a clean-provenance rubber ruler.

**Do not suggest:** re-proposing mutation-per-run (D-75 stands); building the freeze-cadence pass before the TPM read wall is structural (a tainted oracle certifies itself); relocating this gap back to REVIEW.md (historical by design); reading this entry as license to skip D-44's CEO-checkable milestone acceptance (the suite cannot replace the live check).

## D-160 — 2026-08-15 — Placeholder gate mechanized: bootstrap arms .placeholder-gate; phase-gate enforces Step 7

**Decision:** BLUEPRINT.md Step 7's placeholder grep is no longer judgment-only. `bootstrap.sh` creates `.placeholder-gate` before its baseline commit (which is exempt — the hook is not yet enabled when bootstrap commits the skeleton baseline), and from then on `phase-gate.sh manifest` — the mode the pre-commit hook and the orchestrator pre-flight both run — fails any commit whose tree still carries a Step-7 hit (same command, same exclusions: md/json, markdown links filtered, DECISIONS.md/BLUEPRINT.md exempt). The template repo itself never runs bootstrap.sh, so its intentional skeleton rows can never trip the gate; a derived repo is on the enforced side from its first bootstrap. Four selftests pin the behavior: dormant without marker, blocks hits when armed, passes clean when armed, ignores markdown links.

**Alternatives considered:** (a) Leaving Step 7 procedural — rejected (2026-08-15 PM ruling): the meta-rule treats an unmechanized rule as a suggestion, and the re-verification explicitly called the missing fail-closed mechanism. (b) Unconditional enforcement in phase-gate — rejected: the template repo's own commits would fail on its skeletons; the marker is the discriminator. (c) Wiring into bootstrap's fill step only — rejected: bootstrap runs at Step 4, before fill; enforcement belongs at the commit door.

**Reason:** A third-party re-verification confirmed the gate existed but could not find a mechanical failure path for unfilled slots; the repo's own correction-log meta-rule (a rule that cannot be enforced mechanically is a suggestion) demands the gate fail on its own.

**Do not suggest:** exempting skeleton files from the gate (they are the Step-6 fill contract — a derived repo must fill them); deleting `.placeholder-gate` from a child to quiet the gate (silent fail-open; the marker is the enforcement switch); adding the marker to the template manifest (it is a marker, not control-plane logic, and the template repo never carries one).

## D-159 — 2026-08-15 — README file tree completed; placeholder gate re-verified

**Decision:** `README.md`'s file tree now lists all 11 `docs/` files (BROWSER-ORACLE-DESIGN, CEO-PLAYBOOK, CONDUCTOR-ROLE, DEV-VM-SETUP, SANDBOX-VALIDATION were missing — DEV-VM-SETUP is referenced by the README itself). A third-party re-verification of the remediation batches independently confirmed the D-153 placeholder gate: it exists as BLUEPRINT.md Step 7 (a real fail-and-return gate with the hardened regex, markdown-link filter, and the two documented verbatim-record exceptions), and a live run against the template repo is clean except the Step-6 skeleton rows and the two exceptions — the gate's purpose is a derived repo after fill, and the template's skeletons are its fill targets by design.

**Alternatives considered:** (a) Adding CURRENT.md to the gate's exclusion list after a session note quoted a token class — rejected: exclusions are for intentional bracket content; the prose was reworded instead, and a derived repo's CURRENT.md should be gate-clean. (b) Mechanizing the gate (a script that exits nonzero on hits, wired into bootstrap/phase-gate) — held as a stop-and-ask: adding a new fail behavior to an existing gate is a Rule 3 change pending PM ruling.

**Reason:** The D-153 sweep covered QUICKSTART/.env.example/plan.schema but missed README's file tree; the re-verification caught it, and the same pass confirmed the gate was not lost in the hardening.

**Do not suggest:** removing the skeleton rows from the template to make the template repo gate-clean (they are the fill contract Step 6 targets); adding per-file exclusions beyond DECISIONS.md/BLUEPRINT.md (the maintained-list anti-pattern the 2026-06-04 correction log rejected); rewording the gate command.

## D-158 — 2026-08-15 — Manifest covers the full script inventory: bootstrap.sh and new-project.sh join the template manifest

**Decision:** `scripts/.manifest-template` now lists `scripts/bootstrap.sh` and `scripts/new-project.sh` (the only two `scripts/` files absent from it), so the manifest-drift guard covers the complete control-plane script inventory. Both scripts edit the control plane (bootstrap sets `core.hooksPath`; new-project rewrites placeholders across the template), and neither was drift-checked — a drifted copy in a child would have gone uncaught by the manifest gate. `regen-manifest.sh` preserves the file list, so the coverage gap had to be closed by adding the two lines, then regenerating (64 entries).

**Alternatives considered:** (a) Leaving them out and documenting the exception — rejected: the review flagged the gap as drift-invisible, and the correction-log rule (2026-06-30) treats a vanished control-plane file as a signal, which presumes the manifest lists everything that matters. (b) Adding a separate auxiliary manifest — rejected: one manifest, one gate.

**Reason:** The completeness check against the on-disk `scripts/` inventory showed exactly two absent files; both are setup/onboarding scripts that a child invokes by hand at bootstrapping time, so a stale copy is the first thing a new environment would run.

**Do not suggest:** excluding them because they are "one-time" scripts (bootstrap is exactly what a fresh child runs — its drift surface is the bootstrapping gate itself); adding them to `.manifest-project` instead (they are template-owned; template sync and drift must cover them).

## D-157 — 2026-08-15 — LOW batch: parser truncation, fence-strip tolerance, lock race, REMOVED quoting, LLM host override

**Decision:** Five LOW-class fixes plus one refuted finding. (1) The coder `=== FILE:` extraction in orchestrate.sh now captures content GREEDILY (`(.*)\n=== END FILE ===$` instead of lazy `(.*?)`): a file whose content legitimately contains a `=== END FILE ===` line was truncated at the first marker; greedy backtracking takes the LAST sentinel. (2) llm-call.sh's markdown fence-strip is prose-tolerant but count-guarded: exactly two fence lines anywhere in the reply (the old anchored `^...$` missed "Here is the plan:"-wrapped replies), never a global strip — a reply whose content legitimately contains fences (count ≥ 4) is untouched (the D-59 think-tag class). (3) The mkdir-fallback lock's mkdir→pid-write window is closed: a lock with no pid yet is treated as busy-and-unverifiable (fail-closed die) instead of being reclaimed as stale — a second run can no longer delete a live, still-initializing lock. (4) refreeze.sh's `$REMOVED_FILES` loops are line-based (`while IFS= read -r f` with the house empty-line guard) instead of word-splitting: a valid staged entry like `tests/My File.py` passes the shape whitelist but word-splits at apply into `rm -f tests/My` + `rm -f File.py` — deleting the wrong paths. (5) new-project.sh's LLM endpoints are `LLM_HOST`-overridable (port already was), matching orchestrate's SANDBOX_LLM_HOST pattern. REFUTED: the review's "remove tracked docs/.pm-last-review" — verified `0c9984b` is a valid ancestor (117 commits of review range, PM-advanced on 2026-08-02); it is Rule 1's documented mechanical backstop, PM-owned, and stays.

**Alternatives considered:** (a) Anchored fence-strip kept (safe but blind to prose-wrapped replies) vs. unconditional search-strip (corrupts content containing fences) — count==2 guards the safe middle. (b) `git diff --quiet`-style guards for REMOVED quoting — n/a; the read-loop is the direct fix, matching the existing line-119 house idiom. (c) Deleting .pm-last-review per the review — rejected after verification: its fallback (`git rev-list --max-parents=0`) only covers a fresh checkout, and Rule 1 reports derive from it.

**Reason:** Each fix closes a real edge the reviews named; the refuted finding shows the artifact is load-bearing, not stale.

**Do not suggest:** A global fence-strip in llm-call.sh; reverting the REMOVED loops to word-splitting; deleting docs/.pm-last-review or treating the marker as conductor-writable (PM-owned); removing the empty-line guards from the read-loops (a `<<<` herestring yields one empty iteration).

## D-156 — 2026-08-15 — mypy pinned in the sandbox image so the mypy-green cache cannot go stale

**Decision:** `Containerfile` now installs `mypy==2.3.1` instead of an unpinned `mypy`. The mypy-green cache key (orchestrate.sh's fingerprint) already hashes `Containerfile`, `requirements*.txt` and `sandbox-run.sh` — so an unpinned mypy was the one path where the resolved version could change without invalidating the fingerprint, silently serving a stale green after an image rebuild. The pin closes that path; any future version change is now a Containerfile change, which invalidates the cache.

**Alternatives considered:** (a) Capturing `mypy --version` inside the fingerprint — rejected: the version only exists inside the sandbox, so every cache-hit run would pay an extra container boot to fetch it, defeating the cache's purpose. (b) A version-annotated marker file — same problem: the host has no version source to compare against without a boot. (c) Leaving it unpinned and documenting the risk — rejected: the review's LOW-7 named exactly this silent-stale-green; a one-word pin is cheaper than the risk.

**Reason:** The fingerprint design is sound (source/config/toolchain surface hashed); it only lacked the toolchain's version, which belongs in the image definition per the repo's reproducibility ethos. The pin forces a real type-check on the next image rebuild (cache invalidated by the Containerfile hash change), so nothing skips silently.

## D-155 — 2026-08-15 — INV-1 cross-check scans the disk for pytest-collectible files, closing the gitignore blind spot

**Decision:** `phase-gate.sh`'s unpinned-test cross-check now adds a `find` scan for pytest-collectible files (`test_*.py`, `*_test.py`, `conftest.py`, excluding `__pycache__`) to its `git ls-files`-based list. A hand-added `tests/test_*.py` matching an existing ignore rule was invisible to the git-visible scan (tracked + `--exclude-standard` untracked) yet would still be collected and run by the frozen suite — unpinned, hash-unguarded, invisible to the ledger. Non-collectible helpers (e.g. `tests/helpers/gen_data.py`) are deliberately not scanned — pytest never runs them, so INV-1 has nothing to pin.

**Alternatives considered:** (a) Scanning all `*.py` on disk — rejected: it would flag non-collectible helper files the suite never executes, a false positive that could brick a child whose tests/ legitimately carries ignored generated modules. (b) Relying on `git ls-files --others` — that IS the hole; `--exclude-standard` hides ignored files by design.

**Reason:** The review's LOW-4 named the exact bypass (an ignored `tests/test_foo.py` runs unpinned); the collectible-scope disk scan closes it without inventing new obligations.

## D-154 — 2026-08-15 — Fail-open pass: curl -f on the LLM preflight, gh auth named in CI health, [plan]/[task] commits stop swallowing real failures

**Decision:** Three fail-open surfaces closed. (1) The LLM-reachability preflight now uses `curl -sf`: a server that is up but answering HTTP ≥400 (wrong base path, erroring server) previously passed the preflight and the run died deep inside the first model call with a confusing error; the document step (QUICKSTART.md's readiness table) matches. (2) `check_ci_health` probes `gh auth status` explicitly: an unauthenticated `gh` previously folded into the "returned nothing (not authenticated, no runs, or network)" bucket; it is now named as its own INCONCLUSIVE cause. (3) The orchestrator's `[plan]` and `[task]` commits are no longer `2>/dev/null || true`: each is guarded by `git status --porcelain -- <path>` so the normal "nothing to commit" case is skipped, while a real commit failure (missing git identity, hook rejection — the 2026-07-16 scratch-rung class D-151 fixed in refreeze.sh) now fails the run. The stale identity-preflight message claiming "failures are deliberately swallowed" was updated to match.

**Alternatives considered:** (a) Leaving the swallows and relying on the identity preflight that already exists — rejected: the preflight covers identity only; a hook or manifest-gate rejection was still silently eaten, so the pipeline could believe `[plan]`/`[task]` commits landed when they did not. (b) `git diff --quiet HEAD` as the guard — rejected for the task file: a brand-new untracked file shows no diff, so a coder's first-created file would be skipped forever; `status --porcelain` covers untracked + modified + staged uniformly. (c) `curl -f` only in orchestrate — the QUICKSTART table teaches the pattern and was kept in sync.

**Reason:** All three were the same class the repo's own correction log flags (checks that do not run must say so, and must not be silently swallowed); each fix names the real cause or fails closed while preserving the deliberate D-85 warn-and-proceed semantics and the normal no-op commit case.

## D-153 — 2026-08-15 — Placeholder gate hardened; dead doc config swept

**Decision:** Four classes of stale-template surface fixed. (1) BLUEPRINT.md Step 7's placeholder grep now catches lowercase-led placeholders (`[project name]`-class), `[Type 1]`-style letter+digit tokens, and filters markdown links via a trailing `](`-pipe (placeholders are never followed by `(`); the gate text documents the two verbatim-record exceptions — a correction-log row quoting a token (CLAUDE.md's `[NAME]` row) and a project-trail handoff quoting one — which the 2026-08-07 correction-log rule keeps unchanged. (2) QUICKSTART.md Step 5 rewritten for D-121: the mechanical preflights ARE the verdict, the freeze auto-applies and commits, `--diff` is the read-only preview — the y/N approval ritual was dead prose. (3) `.env.example` lost its dead LM Studio + ANTHROPIC config (D-53: the role→model mapping lives in `~/.config/sw-dev-blueprint/models.env`, read by `llm-call.sh`); the app vars remain. (4) plan.schema.json's tests description reworded to the implemented D-119/D-130 omit rule: the validator's exact-once contract binds the plan's delta-scoped union, re-plans may omit carried node-ids, and the validator names any id still needing a mapping.

**Alternatives considered:** (a) Excluding CLAUDE.md or tasks/ from the grep — rejected: both carry live placeholder surfaces (the fill-in-the-blanks table, BACKLOG template rows) the gate must verify. (b) A maintained list of known placeholders — rejected: that is the 2026-06-04 correction-log class ("never rely on a maintained list for completeness"); the gate stays shape-based. (c) Editing the historical rows — rejected: the correction-log rule says verbatim; the live docs were verified to carry no dead `.control-plane-manifest`/`architect.md` references at all.

**Reason:** The external review flagged the lowercase-led blind spot and the dead docs; the gate's strict "ANY lines → placeholder survived" contract was also false for every child (verbatim records quote placeholder tokens forever). Shape-regex + documented exceptions keeps the gate mechanical without pretending zero noise.

## D-152 — 2026-08-15 — Refreeze fails fast on stock macOS instead of dying mid-flow at sha256sum

**Decision:** `scripts/refreeze.sh` checks the platform early: on macOS without GNU coreutils (`sha256sum` absent) it dies immediately with a pointer to docs/DEV-VM-SETUP.md; on macOS with coreutils it proceeds with a loud warning. The old behavior died at the first hash with a confusing "command not found" after the diff was already printed.

**Alternatives considered:** (a) Hard die on Darwin unconditionally (orchestrate.sh's pattern) — rejected: the fixture selftest suite runs the full apply path on the macOS host by design, so a blanket die would break the 443 selftests or force a fixture-side escape hatch that weakens the guard. (b) Warning-only everywhere — rejected: stock macOS genuinely cannot run the freeze (no sha256sum), and the point is fail-fast clarity. (c) Testing for coreutils presence instead of the OS — the sha256sum check IS that test; uname supplies the message context.

**Reason:** Operational freezes belong in the Linux dev VM (the same constraint orchestrate.sh hard-dies on); the host-side fixture apply path on macOS-with-coreutils is legitimate (sandbox stubbed), so the guard distinguishes the true failure mode from the workable one instead of banning both.

## D-151 — 2026-08-15 — Refreeze is transactional: identity preflight + clean-lane guard + HEAD rollback on a failed commit

> **Amended 2026-08-22 (Vortex first freeze):** rollback now covers every
> non-zero exit after the first apply mutation, not only `git commit` failure.
> The clean-lane guard includes untracked files outside `incoming/`, because
> rollback removes apply-created untracked files and must never erase an
> operator's pre-existing file. A v0→v1 fixture pins the other exposed seam:
> absent standing contracts mean `{}` for the smoke-check comparison.

**Decision:** `scripts/refreeze.sh` can no longer leave the tree half-applied. Three additions: (1) a git-identity preflight (fail-closed, same idiom as `orchestrate.sh`'s D-30-era hooks check) runs before any mutation in auto mode — `--diff` stays read-only and skips it; (2) a clean-lane guard before the apply: `git status --porcelain --untracked-files=no -- tests/ scripts/.approved/` must be empty (untracked `incoming/` staging is excluded by design), so a rollback can never clobber pre-existing uncommitted edits to the frozen lane; (3) the freeze commit is now wrapped — on failure it restores `tests/` + `scripts/.approved/` from HEAD (`git restore --source=HEAD --staged --worktree`), unstaging the applied delta, deleting newly created files, and reverting the VERSION bump, then exits 1 with the staging dir left intact for inspection.

**Alternatives considered:** (a) Commit failure left as-is (the pre-D-151 state) — rejected: the repo's own 2026-07-16 correction log documents the class (missing git identity silently no-op'd every pipeline commit in the dev VM); refreeze is the one script that mutates before committing, so the class hit it worst — a retry would freeze as vN+1 against a tree already containing the vN delta, skipping a version and wrong-diffing. (b) Snapshot-and-restore via `cp -R` of the lane before apply — rejected: git's own index/HEAD is the correct pre-image; a byte-copy snapshot duplicates state the index already owns and can silently desync. (c) `git checkout --` instead of `git restore` — same semantics; restore is the modern, explicit `--source` form. (d) A full-tree clean check — rejected: the working tree legitimately carries untracked/ignored state during runs; only the freeze's own footprint needs to be clean.

**Reason:** The apply (docs/tests install, REMOVED deletions, VERSION bump) and the commit were never one transaction, and `set -euo pipefail` made a failed commit abort *after* mutation with no recovery path. The three guards make the freeze atomic in the only direction that matters: either the delta is committed, or the lane is byte-identical to HEAD and the staging dir is intact for a clean retry.

**Do not suggest:** Reintroducing a human approval prompt as "recovery" (D-121 removed the approval path by CEO ruling); widening the clean-lane guard to the whole tree (false positives on legitimate run-time state); replacing the rollback with a partial file-by-file restore list (it will rot as the freeze's file set grows); treating a failed rollback as a normal retry state (the explicit WARNING line means manual inspection first).

## D-150 — 2026-08-15 — Failed plan synthesis must not clobber tasks/plan.json

**Decision:** The B3 mechanical-synthesis call in `scripts/orchestrate.sh` writes to a temp file (`$STATE_DIR/synthesize-plan.$$`) and only `mv`s it over `tasks/plan.json` on success. The old form — `synth_err=$(python3 validate-plan.py --synthesize-plan ... > tasks/plan.json 2>&1)` — redirected both stdout and stderr into the plan file: on a refusal (TPM materials incomplete, the *designed* fallback path), the validator's error text replaced the prior plan that was about to feed the EM's revision loop as plan-being-revised, and `synth_err` captured nothing (both fds went to the file), so the printed "reason:" was empty too. The reason is now read back from the temp file, and the temp is cleaned in both branches.

**Alternatives considered:** (a) Capture stderr via a process substitution — rejected: the repo's own correction-log meta-rule favors the simplest explicit form; a named temp file is deterministic and inspectable on failure. (b) Have validate-plan write the file itself — rejected: D-53's "shell owns all writes" is the standing rule; the shell redirects, the shell moves.

**Reason:** A refused synthesis is the expected B3 exit — the EM full emission is "exception-only in the mechanical lane" by design — so this was not an edge case but the normal fallback corrupting its own input. The prior plan is context the EM revises against; destroying it silently changed what the EM was answering, with an empty reason hiding the cause.

**Do not suggest:** Letting validate-plan write tasks/plan.json directly (violates D-53); suppressing the refusal reason "because the EM will see the error anyway" (the empty-reason bug hid the failure class for two review passes); removing the temp cleanup on failure (a stale $STATE_DIR file is exactly the residue this repo's hygiene rules target).

## D-149 — 2026-08-14 — check-spec-delta's test_mapping pin gate family-matches node-ids (D-116/D-124)

**Decision:** The `check-spec-delta.py` pin gate no longer compares `contracts.test_mapping` keys to frozen `test-nodeids` by raw string equality. Both sides are reduced to the D-116/D-124 node-id family (module-prefix + bare test name, parametrization suffix stripped via the same `_node_family` rule `validate-plan.py`'s `_id_family` uses) before membership testing, so a mapping key of either shape — `name[chromium]` or `name` — satisfies a frozen node-id of the other. The "unknown node-id" rejection still fires for a key whose family is genuinely not frozen (testchat v106 froze `test-nodeids` in bare form while `contracts.json` kept the three `[chromium]`-suffixed keys, and select-2 transport was already family-tolerant; remaining tolerance asymmetry was a latent false-positive trap at the next real freeze).

**Alternatives considered:** (a) Data-side only: normalize the two frozen `test_mapping` keys in `contracts.json` to bare form — rejected as the sole fix because the collection shape flips both ways between freezes (D-116 selftests pin `_FLICKER_OLD`/`_FLICKER_NEW` in both directions), so a one-time rewrite would break again at the next environment flip; the gate, not the data, is the recurring failure mode. (b) Gate tolerance only, keeping the frozen mapping suffixed — accepted (family matching on both sides is symmetric and matches the file's own DELTA-token handling at ~line 151).

**Reason:** The pin gate existed to stop a mapping key that is not a frozen node-id (M35b class — a gate cannot honor placement for a test that does not exist). Exact-match satisfied that intent when collection shape was stable, but D-116/D-124 explicitly bless `name[chromium]` and `name` as the same test, and the family-match already governs every other consumer (`_id_family` in `validate-plan.py`, the D-116 flicker guard, DELTA-token matching). A gate that rejects a key the rest of the control plane treats as identical is a self-inflicted hard block on the next behavioral freeze over an already-consistent frozen state.

**Do not suggest:** reverting the pin gate to exact string equality; "repairing" the frozen `test_mapping` keys to silicon-bare form as a substitute for gate tolerance (they denote the same family); weakening the unknown-family rejection to allow arbitrary suffixed keys; deleting the two direction-pinned selftests. Cross-repo: derived projects receive the gate, the two selftests, manifest re-pins, and this ledger entry through the same propagation batch.

## D-148 — 2026-08-14 — Historical PRD acceptance-criterion blocks are immutable and contiguous

**Decision:** The D-136 PRD additive guard preserves each historical acceptance criterion as a complete Markdown block, not merely as an identifier. `check-prd-additive.py` recognizes AC bullet/heading starts, delimits each block at the next AC or section heading, normalizes whitespace so harmless line wrapping remains possible, and fails closed when a historical block is missing, duplicated, altered, or split by an interleaved criterion. New AC blocks remain additive and may be placed between existing complete blocks. Supersession remains an ERD-DELTA operation that retains the historical PRD block.

**Alternatives considered:** (a) Continue checking only the set of AC ids — rejected because a staged PRD can retain every id while rewriting behavior or inserting a new criterion inside an old body. (b) Require raw byte identity — rejected because Markdown line wrapping does not change the criterion and full-file TPM returns may reflow prose. (c) Repair malformed records without strengthening the gate — rejected because the next full-file return could recreate the same corruption undetected.

**Reason:** Testchat's standing PRD retained the names AC-160, AC-166, and AC-167 but interleaved their bodies: two new AC starts split AC-160, while the trailing bodies of AC-166 and AC-160 became part of AC-167's apparent block. The id-set guard returned green because all three names survived. D-147 now sends this complete accumulated PRD to every TPM intake, so structural corruption can directly misstate historical product behavior. Block-level preservation closes the exact seam while retaining additive authoring and whitespace-only reflow.

**Do not suggest:** weakening preservation back to id presence; allowing historical body edits because the id remains; treating duplicate AC starts as harmless; making whitespace layout byte-identical; silently repairing a malformed frozen PRD outside `refreeze.sh`. Cross-repo: derived projects receive the guard and selftests through template sync, but an already-malformed project PRD must be repaired through one legitimate refreeze before installing this stricter guard.

## D-147 — 2026-08-14 — Trim no-delta ERD context, but always ship the full PRD (amends D-117; corrected same day)

**Decision:** `tpm-pack.sh` always emits the complete frozen `PRD.md`, whether or not an `ERD-DELTA.md` is active. A staged PRD is a complete additive replacement under D-136, and the chat TPM must see every historical AC id it is required to preserve or supersede. The no-delta optimization applies only to the standing ERD: the generated standing summary replaces full `ERD.md`, while the complete interface index and TPM-requested stage-2 contract bodies remain available. Missing summary generation or relative expansion retains D-117/D-145's loud full-ERD fallback.

**Alternatives considered:** (a) Keep the PRD capsule and add on-demand PRD retrieval — rejected as premature machinery to save about 25 KB without measured context pressure; unlike contracts, no PRD section protocol or mechanical merge exists. (b) Keep the capsule with no retrieval path — rejected because it makes the D-136 additive guard impossible for a chat TPM to satisfy safely. (c) Restore both full PRD and full ERD — rejected because the ERD summary plus current delta and requested contract bodies retain a working scoped path.

**Reason:** The original D-147 treated the PRD and ERD as symmetric trims. They are not: stage 2 retrieves contract bodies only, while no path can recover omitted PRD acceptance criteria. Testchat's packed PRD block fell to 576 bytes and zero AC ids while the standing PRD held 55 ids required by the additive guard. Restoring roughly 25 KB of non-scarce frontier context removes a latent hard failure; the measured ERD saving remains.

**Do not suggest:** reintroducing a PRD capsule without a real PRD retrieval-and-merge mechanism backed by measured context pressure; weakening the additive guard to accommodate missing input; restoring the full standing ERD merely because the PRD is full; dropping the full-ERD fallback on summary failure. Cross-repo: derived projects receive the packer and selftests through template sync and align this corrected entry in the same propagation batch.

## D-146 — 2026-08-14 — Milestone cutting optimizes the shortest safe route, not just error containment; close-out records time spent (amends D-46)

**Decision:** TPM guidance (docs/TPM-ROLE.md, "Milestone sizing") is extended with a milestone-cutting rule and a PRD scope brief. Cutting is no longer framed only as error-containment vs cycle-overhead balance (small enough to fail cheaply, big enough to avoid trivia): the TPM is directed to prefer the shortest safe route to the business outcome. Choose the smallest coherent, CEO-checkable outcome (D-44) that moves the product forward; include work only when it directly delivers that outcome, is required for its correctness or safety, or is an unavoidable dependency on the outcome's critical path; defer unrelated cleanup, speculative generalization, optional polish, and future-proofing; prefer the task order that minimizes elapsed time and rework; record what was deliberately excluded. This is TPM judgment — no new gate, no numeric formula. The PRD's scope brief states briefly: intended outcome, essential scope, explicitly deferred scope, why each task is necessary, and an expected time band; close-out records the actual elapsed time and avoidable rework (the per-milestone feedback loop).

**Alternatives considered:** (a) A hard gate / numeric target on milestone time or task count — rejected: variance across projects is the point of D-46, and a numeric formula would force recuts that burn the very cycles sizing exists to avoid; the operator who owns the trade-off is the TPM, not a threshold. (b) Leave TPM-ROLE.md unchanged, trusting "justify the cut briefly in the PRD" — rejected: the prior text optimized error containment but never stated the relevance/critical-path commitment, so a spec could pass "small/big" sizing while shipping speculative or out-of-scope work, and nothing required a time-band estimate or close-out measurement. (c) A separate PRD template section enforced at freeze — rejected: this is guidance for the authoring seat, not frozen-spec structure to gate; the fields are stated in TPM-ROLE.md and it is the TPM's judgment to weigh them.

**Reason:** Post-ship review of time efficiency: the control plane is already substantially trimmed (20-minute anti-thrash budget; delta-mapped verdict scope instead of a 45–60-minute full suite; mechanical plan transcription replacing a 45–90-minute EM planning call; D-93 small-change bypass; parsimony-governed tests; D-46 sizing). The identified gap is that TPM guidance optimized error containment versus cycle overhead but did not explicitly require the shortest safe route to the business outcome. This decision makes that the stated primary, alongside the D-126 metrics-report defect fix (the success path passed `v$FROZEN_V`, which the reporter's `int()` rejected and `|| true` swallowed — no `metrics.tsv` row) that restores the per-milestone feedback loop.

**Do not suggest:** turning the rule into a hard gate, numeric target, or frozen PRD schema; removing the close-out time/rework recording once the metrics loop returns; weighing speculative generalization as in-scope; a milestone with no CEO-checkable outcome "to keep momentum." Cross-repo: TPM-ROLE.md is not manifest-tracked, so derived projects port this guidance and the ledger verbatim in the same propagation batch as the metrics fix.

## D-145 — 2026-08-14 — Context byte budgets warn on growth; generated slices may never exceed their sources

**Decision:** Model-facing context has six pinned warning budgets, measured in exact UTF-8/file bytes by `scripts/context-budget.py`: TPM stage-1 bundle 88,000; standing summary 8,192; complete interface index 16,384; active ERD context 32,768 (D-166); assembled EM package 65,536; escalation shared-context block 32,768. Absolute overruns warn on stderr and continue—the safe full-artifact fallback and a genuinely large active delta remain available. Relative expansion is a hard generator rejection: every pack-produced role, schema, standing-summary, ERD-delta, interface-index, and requested-contract-body slice must be no larger than its source artifact. A rejected slice enters the existing loud full-source fallback. `contracts-delta.py` enforces the same invariant when called outside `tpm-pack.sh`. The EM measurement is the exact saved user prompt plus its system prompt and response schema; escalation measures the exact shared block emitted once at the batch top. The product-capsule budget was retired with D-147's same-day correction because the PRD is no longer sliced.

**Alternatives considered:** (a) Hard-fail every absolute overrun—rejected because a warning budget is a regression signal, while a safe fallback may intentionally be larger and must not disappear when context generation fails. (b) Measure only the whole TPM bundle—rejected because a stable total can hide one component expanding while another shrinks, and it leaves EM/escalation growth invisible. (c) Test only current testchat artifact sizes—rejected because the blueprint serves projects of different legitimate sizes; runtime warnings plus pinned synthetic boundary tests preserve the signal without baking one child's content into the template. (d) Assume minification guarantees shrinkage—rejected because an already-compact or tiny source can make generated index/scaffolding larger; compare actual bytes.

**Reason:** Context trimming had point-in-time size evidence but no durable regression boundary. A later prompt, schema, interface family, or shared-context edit could silently restore whole-app load while every semantic selftest stayed green. Per-surface budgets identify which layer grew, and the no-expansion invariant makes “slice” a mechanically true claim rather than a naming convention.

**Do not suggest:** suppressing an over-budget warning without either trimming the surface or deliberately revising this decision and its pinned test; converting absolute warnings into hard halts without a CEO policy decision; accepting a generated slice larger than its source because it is structurally cleaner; counting only line totals or approximate tokens when exact bytes are available; dropping the full-source fallback on slice rejection. Cross-repo: derived projects receive the tool, call-site wiring, selftests, and manifest pins through template sync and align this ledger entry in the same propagation batch.

## D-144 — 2026-08-14 — Stage-1 pack names the active build inventory; contracts-delta's default never reapplies the standing slice (amends D-140/D-141)

**Decision:** `scripts/contracts-delta.py` body mode, when `SWBP_CONTRACT_FILES` is absent, no longer silently defaults to the standing accumulated `contracts.files`. Its standalone inventory source is D-140-ordered: the newest modern DELTA snapshot (one carrying `inventory_files`) beside the contracts file is authoritative and may be empty (a consolidation keeps no standing pin); an all-legacy or absent snapshot retains the historical `contracts.files` behavior; a malformed modern snapshot fails closed (exit 1 → the shell falls back to the full contracts file loudly). Separately, `tpm-pack.sh` stage 1 now notes the executor's active build inventory (D-140) below the COMPLETE interface index (D-141) — a consolidation prints "none — <snapshot> is a consolidation", and an active snapshot names its files — so the next feature is authored against active scope rather than the standing or previous-milestone list.

**Alternatives considered:** (a) Fix nothing — rejected: the live pack already emits the D-141 index and the EM lane already sets `SWBP_CONTRACT_FILES`, so the standing default was latent dead code, but any future caller that forgot the env would silently re-slice the accumulated surface — the exact D-140 "do not suggest" pin, with no failure. (b) Make stage-2 `--contracts-for` select files from the EM's active inventory — rejected: D-141 forbids it (author's scope, not the executor's) and the index is deliberately scope-free. (c) Delegate the standalone default to `validate-plan.py --active-inventory` — rejected: that command reads the module-level `CONTRACTS` constant, not the producer's argument, so the parser tests would diverge; the newest-snapshot rule is self-contained and can never reintroduce standing surface. (d) Show only the index with no active-inventory note — rejected on purpose: the note is what makes pack preparation truthful for the next feature (the D-140 narrow vs the accumulated complete).

**Reason:** Pending item 1 of the post-ship audit — "TPM-pack contract selection still slices contracts using the previous standing inventory" — did not reproduce in the pack flow (stage-1 is the D-141 complete index, stage-2 is TPM-named, the execution lane is D-140-scoped at `orchestrate.sh` lines 658–684). The real residual was the producer's env-absent default: `contracts-delta.py` returned to `contracts.files` whenever the env was missing, which D-140's "Do not suggest" pin names directly. This amendment makes that pin structural and adds the informational active-inventory line so pack preparation shows active scope.

**Do not suggest:** reverting the body-mode default to the standing `contracts.files` when a modern snapshot is available; selecting stage-2 files from the active inventory at pack time (D-141); emitting contract bodies into the index note; treating the active-inventory note as making the (still complete) index authoritative for build scope. Cross-repo: derived projects receive the code and selftests via template sync and must align this ledger entry in the same propagation batch.

## D-143 — 2026-08-14 — Retire the S7 ERD-section-size advisory (D-85)

**Decision:** The freeze-time S7 advisory (an ERD section exceeding 1200 chars would warn that downstream plan briefs might exceed `MAX_BRIEF_CHARS`) is retired and removed from `refreeze.sh`. Its absence is now pinned by an inverted selftest. This is the D-85 selection rule applied: a paid freeze-time advisory that has produced no behavioral change is retired rather than kept to demonstrate diligence.

**Alternatives considered:** (a) Keep S7 as a soft early signal — rejected: it predicts exactly what the plan gate enforces harder (mass rejection over `MAX_BRIEF_CHARS`), so it can never act before the gate with information the gate lacks; the D-89 class was retired in the same ledger for the same "duplicated the plan gate's already-harder check" reason. (b) Lower S7's threshold to act earlier — rejected: a threshold that fires on every real freeze is noise, not signal, and the plan gate remains the enforcement point either way.

**Reason:** S7 never blocked a freeze (advisory by construction) and has no documented behavioral change in its track record — the v105 consolidation freeze printed it to a verdict nobody consumed. D-56 (undeclared-externals heuristic, caught the v8/v9 class) and D-80 (D-68 debt sweep, forced the M28 v54 recut and remediation directives) are retained: both have demonstrated blast radius exceeding their runtime cost. The plan gate's `MAX_BRIEF_CHARS` rejection remains the hard, authoritative check.

**Do not suggest:** reintroducing an ERD section-size advisory at freeze time; moving S7 lower/higher rather than deleting it; making the plan-gate brief check an advisory (it stays a hard halt — the EM cannot act on a soft signal); treating D-56/D-80 as equally retired without their behavioral-change evidence.

## D-142 — 2026-08-14 — Reuse mypy green verdicts only for an identical typing fingerprint

**Decision:** `run_tests` stores a successful mypy verdict in the current milestone's ephemeral `.pipeline-state/mypy-green/` directory, keyed by a SHA-256 fingerprint of the exact mypy target list plus every `src/**/*.py` file and the repository inputs that determine type-check behavior: mypy/config files, dependency manifests and locks, `Containerfile`, `scripts/sandbox-run.sh`, `MYPYPATH`, and `MYPY_CONFIG_FILE`. A matching marker skips only mypy; pytest still runs for every acceptance/verdict invocation. Mypy failures are never cached. Scoped and whole-tree target sets have distinct fingerprints, and any fingerprinting or marker-write failure halts rather than using an unknown result.

**Alternatives considered:** (a) Run mypy once per milestone — rejected because later coder tasks may change Python sources or their dependencies. (b) Cache failures too — rejected because a retry may repair the environment or source and must receive a fresh verdict. (c) Hash only the explicitly targeted files — rejected because mypy follows imports and is also controlled by configuration, dependencies, and its sandbox image. (d) Persist the cache outside `.pipeline-state` — rejected because reuse is needed only across repeated checks in one active milestone; cross-run reuse adds stale-environment risk for little benefit.

**Reason:** The orchestrator invokes the same acceptance funnel after individual tasks, retries, isolation probes, and the final regression pass. When neither the checked target set nor any typing input changed, rebuilding the sandbox and repeating mypy proves no new fact. Fingerprinting the conservative full Python source closure removes that repeated cost without weakening task-scoped checks, the final whole-tree check, or pytest execution.

**Do not suggest:** reusing a green marker after any Python/config/dependency/sandbox input changes; caching a nonzero or missing mypy result; treating a scoped marker as proof for `mypy src/`; skipping pytest because mypy was cached; making the cache tracked or durable across completed milestones. Cross-repo: derived projects receive the script, selftest, and manifest pin through template sync and must align this ledger entry in the same propagation batch.

## D-141 — 2026-08-14 — TPM intake is two-stage: a complete interface index first, bodies only for files named after intent

**Decision:** `tpm-pack.sh` ships, as the contracts block of the stage-1 bundle, a COMPLETE compact interface index generated by `scripts/contracts-delta.py --index`: every entry point, route (method/path), schema (field NAMES only), error (status), and ui id (testid) in the accumulated spec. Entry points are plain ids (they self-pin — the module is derivable from `src.pkg.mod:obj`). The pinned families are grouped by owning file under a `by_file` map, with `(unpinned)` collating every entry whose pin is missing (so an unpinned interface is still always carried in body mode). Full contract bodies arrive only in a stage-2 follow-up (`tpm-pack.sh --contracts-for <file> [<file>...]`) for exactly the files the TPM names after hearing the new feature's intent. The standing accumulated contracts artifact is never shipped whole to the TPM lane in either stage.

**Alternatives considered:** (a) Keep slicing bodies by the previous milestone's `contracts.files` — rejected: the slice was context from the prior feature, and it hid 27/35 entry points, 12/15 routes, 14/21 schemas, and 3/5 errors from the seat that authors the next contracts delta (board finding 3); (b) ship the full accumulated contracts.json — rejected outright (the accumulated artifact grows without bound; it is exactly what D-120's slice exists to keep out of context); (c) slice bodies by the CURRENT active milestone inventory — rejected: the TPM's next feature is unknown at pack time, so any file-based body selection is still stale scope; only an index is scope-free.

**Reason:** The TPM cannot state which files it needs until it hears the feature intent; body selection therefore belongs after the intent statement, in the CEO relay loop. An index with pins gives complete visibility (nothing hidden, no silent drop — D-120's no-silent-drop becomes the index's completeness invariant) at ~7.2 KB on testchat v104 after the by-file compaction — grouping the pinned families under their owning-file keys writes each path once instead of on every entry, cutting the index from ~10.6 KB (a further ~32%) with zero interfaces dropped, while still covering 100% of interfaces (vs 8/35 entry points, 3/15 routes, 7/21 schemas, 2/5 errors visible to the TPM before). Bodies are on demand, so the seat authors deltas against the actual shapes of exactly the files it will touch.

**Do not suggest:** restoring the previous-milestone file slice or the full accumulated artifact to stage 1; putting bodies back in the index to "save a round trip"; selecting stage-2 files from the EM's active inventory at pack time (that is the executor's scope, not the author's); removing the `(unpinned)` marker.

## D-140 — 2026-08-14 — Active milestones carry exact work, per-freeze instructions, and runnable test scope

> **Amended by D-166 (2026-08-16):** the ordered raw instruction range remains
> authoritative for plan synthesis and recovery; model-facing calls receive a
> semantically equivalent view with repeated briefs, mappings, and DAG edges
> deduplicated. This does not permit newest-delta-only context.

**Decision:** A freeze records three independent facts in `DELTA-vN.json`: `inventory_files` is the exact build inventory snapshot and may be empty; `changed_tests` contains only living runnable tests whose executable function AST changed; `retired_tests` contains removed node-ids for invalidation only. A test function's leading docstring, comments, whitespace, and formatting are nonbehavioral and do not enter `changed_tests`. The MODULE docstring is likewise nonbehavioral: an edit confined to it scopes nothing instead of tripping the file-level fallback (the v103 class — one docstring edit re-ran five model-lifecycle tests). `refreeze.sh` also preserves the staged instruction slice as hash-pinned `ERD-DELTA-vN.md`. D-113's active milestone is the ordered union of its per-freeze inventories and instruction snapshots, not the newest `contracts.files`/`ERD-DELTA.md`. The contract-body slice, mechanical synthesis, fallback EM prompt, validation, and node-id scope all consume that same active set. An active set with no inventory, changed contracts, or runnable tests produces and validates `tasks: []`; no EM or coder is invoked.

**Alternatives considered:** (a) Keep `contracts.files` non-empty and manufacture no-edit tasks — rejected because documentation-only and retirement freezes then re-plan accumulated files that have no behavioral work. (b) Keep one mutable `ERD-DELTA.md` and trust the newest freeze to restate skipped work — rejected because v100-v102 instructions disappeared when v103 overwrote the file. (c) Keep removed ids in `changed_tests` and filter only at execution — rejected because the mixed channel still pollutes planning and prompt scope. (d) Treat every test-function byte change as behavior — rejected because docstring-only edits created runnable work with no executable delta.

**Reason:** The control plane's safety model already preserves every JSON DELTA since the last success, but its plan inputs did not represent the same range: the current inventory could retain historical files, the current ERD delta erased earlier instructions, and the changed-test list mixed runnable, retired, and documentation-only ids. The split makes milestone scope both smaller and more truthful. Modern freezes are self-contained through immutable snapshots. During migration, all-legacy ranges preserve their historical contracts.files behavior; mixed ranges use legacy `changed_files`/changed-contract owners without reintroducing accumulated inventory. Pre-D-140 instruction slices are recovered from the Git commit that introduced their DELTA when possible; synthetic/pre-Git legacy fixtures retain the current-file fallback, while a modern missing snapshot fails closed.

**Do not suggest:** requiring a placeholder file/task for an empty milestone; feeding retired node-ids to pytest or the EM; restoring raw source-byte comparison for test functions; using only the newest ERD-DELTA in a skipped-freeze range; slicing contracts against standing `contracts.files` when the active inventory is available; silently skipping a missing modern `ERD-DELTA-vN.md`. Cross-repo: derived projects receive code/schema/selftests through template sync and must align this ledger entry in the same propagation batch.

## D-139 — 2026-08-14 — TPM and milestone runs are CEO-gated at launch: inform first, ask who takes the TPM seat

**Decision:** When an LLM agent concludes that a fix needs a TPM round-trip or a milestone (orchestrate) run, it SHALL inform the CEO and ask before launching — never run straight into packing a TPM bundle, starting a milestone, or assuming a TPM session is pending. When a TPM is needed, the agent SHALL ask who will take the role: the same LLM may take it (a conductor may also hold the TPM seat, by explicit CEO assignment), or another LLM may — the TPM is a seat, not a fixed external party. The default `scripts/tpm-pack.sh`/`tpm-agent.sh` paths remain valid once the CEO names the holder. No agent assumes "the TPM is someone else" or that a TPM/milestone-based fix runs automatically.

**Alternatives considered:** (a) keep the existing implicit flow (agent detects TPM needed → packs bundle → relays to the presumed web-chat TPM) — rejected: exactly the assumption this session's fix hit, and the CEO directed it removed; (b) forbid agents from ever touching TPM tooling — rejected: agents are the operator channel when the CEO says so (D-40); the gate is a launch-time question, not a capability removal; (c) a mechanical launch gate in the scripts — rejected: the scripts cannot know who the CEO wants in the seat per session; the decision belongs in the conversation (D-44), and mechanical gates on conversation steps are not buildable without inventing state the repo deliberately does not track.

**Reason:** The CEO ruling 2026-08-14, stated after a session where an agent diagnosed a fix as needing a TPM round-trip and immediately packed the TPM bundle and started the relay — without asking whether that route was even wanted or who would hold the TPM seat. "The TPM is someone else" is a persona assumption, not a contract; the seat is whoever the CEO assigns, which may be the same model already on the job. Launching a TPM or milestone cycle is a resource/process decision with human cost — informing first is a checkpoint (Rule 4), not ceremony.

**Do not suggest:** reverting to auto-launch of TPM/milestone cycles on agent judgment; assuming the TPM seat is always a separate web-chat model; skipping the ask because "the CEO already knows"; adding a script flag to skip the inform step; treating this entry as superseded by D-39/D-49 (those define the mechanics of the seat, not who holds it per session).

## D-138 — 2026-08-13 — Contract claims use the active milestone delta range, never accumulated history

**Decision:** A plan task may claim a contract pinned to its own file only when that contract id appears in `changed_contract_ids` for the ACTIVE milestone range. `scripts/orchestrate.sh` already computes that authoritative range under D-113: every `DELTA-vN.json` since the last successfully completed spec, including skipped freezes and same-spec resumes. It exports those exact paths to every `validate-plan.py` invocation through newline-delimited `SWBP_ACTIVE_DELTA_FILES`; the validator unions only those files. Standalone validation, where no completion baseline exists, uses only the newest frozen delta. Greenfield remains inert because every surface is new. Unchanged cross-file contracts remain claimable as directly required interfaces; only unchanged self-owned ride-alongs are rejected.

**Alternatives considered:** (a) Keep unioning every retained `DELTA-vN.json` — rejected because a contract changed once in project history then becomes permanently claimable, making the finding-2 minimality gate largely ceremonial as history grows. (b) Always use only the newest delta — rejected in orchestration because D-113 supports one active milestone spanning multiple freezes since the last success; an intermediate freeze's legitimate claim must survive. (c) Recompute the last-success baseline inside `validate-plan.py` — rejected because D-113 already owns and tests that state transition; a second baseline producer could disagree at crash/resume seams.

**Reason:** The finding-2 gate said a task claims only contracts "this milestone changed," but its producer deliberately over-approximated by scanning all historical deltas. That allowed an EM fallback plan to pull old self-owned routes/schemas/errors/UI back into acceptance even though B3 synthesis correctly assigns only active changed ids. Reusing D-113's active range makes the validator and synthesis mean the same thing without sacrificing skipped-freeze recovery.

**Do not suggest:** restoring the all-history union as a conservative fallback (it is over-scope, not safety); narrowing orchestration to the latest delta only (breaks skipped-freeze milestones); rejecting unchanged cross-file interface claims (they are the legitimate dependency channel); deriving a second active range inside the validator. Cross-repo: derived projects receive the scripts and selftests through template sync; their project-owned decision ledger receives D-138 during the same alignment batch.

## D-137 — 2026-08-13 — Contract retirement uses explicit family-scoped tombstones; omission still carries

**Decision:** A staged post-v1 `contracts.json` may retire standing contract surface only through a transient top-level `remove` object whose allowed keys are `routes`, `schemas`, `errors`, `ui`, and `entry_points`, with arrays naming exact standing ids/symbols. `scripts/contracts-merge.py` applies those tombstones before emitting the merged full artifact and strips `remove` from the output. Every tombstone must name an existing item in the stated family, appear once, and not also be staged as an update; unknown, cross-family, duplicate, and update+remove directives fail closed with the name. An omitted contract remains byte-identical carried content under D-136. The ordinary old-vs-new DELTA producer already records removed ids and entry points in `changed_contract_ids`, so retirement participates in affected-task reset and verdict scope without a second bookkeeping channel.

**Alternatives considered:** (a) infer deletion from omission — rejected because omission is D-136's safe carry signal and making it destructive restores silent loss; (b) require a full returned id-array minus the retired entry — rejected because it makes the TPM reproduce accumulated surface it did not receive and cannot vouch for; (c) use one global id list — rejected because a family-scoped directive detects wrong-family names and avoids ambiguity; (d) install tombstones in the frozen full schema — rejected because `remove` is merge procedure, not standing product surface, and must disappear before every downstream gate.

**Reason:** D-136 made additions and updates milestone-minimal but intentionally made omission non-destructive. Without a separate explicit retirement operation, obsolete routes, schemas, errors, UI locks, and entry points could only accumulate forever or force a risky full-file replacement. Family-scoped tombstones complete the staged-delta lifecycle while preserving D-136's central invariant: context not returned by the TPM is carried byte-identical, never silently deleted.

**Do not suggest:** treating omission as deletion; accepting an unknown tombstone as an idempotent no-op (a typo would silently retain the obsolete contract); allowing one item to be both changed and removed; retaining `remove` in installed `scripts/.approved/contracts.json`; adding a second DELTA field for removals (the existing old-vs-new producer already emits removed names in `changed_contract_ids`). Cross-repo note: derived projects receive the merger/refreeze/selftests via template sync, while their project-owned TPM role and decision ledger receive this entry in the same alignment batch.

## D-136 — 2026-08-12 — contracts.json refreezes as a staged merge artifact, not a full-file replacement (SHAPE A)

**Decision:** contracts.json changes enter `refreeze.sh` as a STAGED MERGE ARTIFACT, not a full-file replacement. The TPM returns only changed/new entries (each carrying its `file` pin per D-120/D-124) in `scripts/.approved/incoming/contracts.json`; refreeze merges them onto the standing contracts.json and verifies mechanically: every entry the delta does NOT name changed must remain byte-identical (checksum the untouched remainder); any touched-but-unexpected entry fails closed with the id named; new entry ids must appear in the delta's changed set; entry_points derive from the merged file under the existing deterministic rule. The merge is a PRODUCER: the result still faces the full existing freeze gates (`check-spec-delta`, `check-test-surface`, pin-gate, live interface) — never an authority. The PRD gets an additive-only guard: a staged PRD must contain the standing capsule text unchanged; silent removal of historical acceptance criteria is a fail-closed error (supersessions go through ERD-DELTA as today).

**Alternatives considered:** (A) this staged merge. (B) full-return + mechanical guard — the TPM must reproduce the 15 routes / 46 UI entries it never saw; converts silent loss into loud failure but does not unblock authoring; rejected. (C) restore full PRD/contracts shipment — reverses the D-116/D-117/D-120 context minimalism; rejected.

**Reason:** Full-file replacement makes silent loss the default failure mode — an entry dropped or mutated off-screen ships unnoticed — and forcing the TPM to re-emit the whole standing file to avoid that reverses the D-116/D-117/D-120 minimalism by loading content it never saw and cannot vouch for (alternative B's cost, which still does not unblock authoring). The staged delta ships only what the TPM actually changed, and the mechanical merge converts the silent-loss risk into a loud fail-closed error at the exact granularity of the pins: the untouched remainder is checksummed byte-identical, an unexpected touch dies with the id named, a new id must be declared in the delta's changed set. Keeping the merge a producer — the merged file still faces every existing freeze gate — means the delta shape adds a verification, not a new authority, mirroring how `--synthesize-plan` (D-133) produces a plan that still faces the full `validate()` gate.

**Do not suggest:** restoring full-file shipment (silent loss is the failure mode this replaces; the delta ships only what the TPM changed); weakening the byte-identical checksum to change-tolerant (the byte-identical remainder is what makes an off-target mutation loud); skipping the guard on `--diff` (the CEO must see the rejection at review time, not after apply — the D-134 rule); making the merge a gate-owned authority instead of a producer (it produces a merged file that still faces the full freeze gates — mirror `--synthesize-plan`'s producer-not-authority framing, D-133). Cross-repo (two-ledger note): testchat's ledger must receive D-136 in the SAME propagation batch as the code — the host lane runs `update-template.sh`; this entry only records the debt and does NOT write testchat.

## D-135 — 2026-08-12 — The contracts slice hard-cuts out-of-inventory pins: no `out_of_scope` index (supersedes D-120's index)

**Decision:** `scripts/contracts-delta.py` omits pinned entries whose owning file is outside this milestone's `contracts.files` inventory ENTIRELY — the one-line `out_of_scope` index D-120 specified (id + shape + pin) is removed. The slice is the in-scope contract body only: in-inventory pinned entries in full, every unpinned entry in full (the conservative always-ship-unpinned carry is unchanged), out-of-inventory pinned entries dropped, and entry_points kept only when their derived module is in the inventory. `.opencode/prompts/em.md` is corrected to match: an out-of-inventory interface still exists and is planned from the ERD-delta's integration instructions, never from an invented shape or from its absence in the slice. Enforced by `selftest_gates.py::test_contracts_delta_slices_out_of_scope_pins` (asserts `out_of_scope` absent and out-of-inventory ids/entry_points dropped) and `selftest_b4a.py`.

**Alternatives considered:** (a) Keep the index (D-120's original position) — rejected: the ERD-DELTA already carries the integration instruction authoritatively (D-107), so the index is redundant standing load, and an EM that plans integration from a standing shape rather than the current delta's instruction is the invented-shape hazard D-120 itself warned about. (b) Leave the code as-is and only re-word the docs to still say "index" — rejected: the selftests pin the hard cut; the docs were the drift, not the code.

**Reason:** Ledger reconciliation (2026-08-12): the index was cut in the code and pinned by selftests (the "review-cut") but never recorded as a decision, leaving D-120's entry and its *Do not suggest* clause describing behavior the shipped generator no longer has (the exact code-shipped-without-its-ledger-entry drift the 2026-08-07 correction-log rule forbids). The cut is sound: the integration knowledge D-120 wanted to preserve — an interface a milestone file calls but does not own — is authored explicitly in the ERD-DELTA's instructions, already authoritative to the EM; the one-line index duplicated that while shipping accumulated cross-milestone interface names into every slice, the full-load creep D-120 set out to remove.

**Do not suggest:** Restoring the `out_of_scope` index (the ERD-delta owns out-of-inventory integration context; the index is duplicated standing load); reading D-120's "Do not suggest: dropping the `out_of_scope` index" as still binding (that clause is superseded here); hard-cutting UNPINNED entries too (the always-ship-unpinned carry is the D-120 safety property that keeps the slice degrading to more context, never less, and is retained). Cross-repo: testchat's ledger still carries the un-superseded D-120 and lacks D-133/D-134/D-135 — a ledger-alignment back-port is owed there and is NOT done by this entry (fulfilled 2026-08-12: testchat `f4e6b24` back-ports D-133/D-134/D-135 verbatim and marks D-120 superseded).

## D-134 — 2026-08-11 — Freeze-time owning-file pin gate (item 1): every added or modified test function must pin its owner file before the delta can freeze

**Decision:** `refreeze.sh` runs a new mechanical preflight (item 1 of the 2026-08-11 control-plane audit, closing the AC-161 hole): every test function this delta ADDS or MODIFIES — the function-granular changed term of `refreeze_delta.py` (finding-1) — must carry an explicit owning-file pin in `contracts.test_mapping` or the ERD-DELTA `## Test-to-file mapping` section, AT FREEZE TIME. The gate (`refreeze_delta.py pin-gate --old-root . --new-root <staging> [--test-mapping …] [--erd-delta …] <changed test files…>`) diffs the current tree against the staged files with the exact `function_changes` machinery the DELTA producer uses — the gated term and the recorded delta can never disagree — and dies with the unpinned families listed. Pins match at FAMILY granularity (parametrization stripped both sides), so a bare family is satisfied by a `name[chromium]` pin and vice versa. Runs in `--diff` mode too, so the CEO never reviews a delta the pipeline will reject. Grandfathered by design (S6/D-128 lesson): infra-level changes (fixtures, helpers, imports) and carried tests are NOT gated — requiring a pin for every test in a 50-test file whose fixture changed would halt every freeze on old content.

**Alternatives considered:** (a) post-apply gate in the DELTA producer's `main()` — rejected: a failure after apply leaves the tree mutated and a stale DELTA file for D-75 to read; (b) gating the whole-file fallback too — rejected: the infra fallback is a conservative over-scope (an over-run, never an under-run), and the S6 incident proved a hard halt on untouched content freezes the pipeline; (c) requiring the pin owner to be a `contracts.files` member — rejected: D-78/D-107 already validate mapping→inventory and test_mapping→frozen-node-ids; the gate covers pin EXISTENCE, not those already-proved properties.

**Reason:** testchat v99's AC-161 oracle was a genuinely new test riding no pin — the file-granular milestone slice emptied its task and the default verdict could pass without running it. B3 (D-133) refuses unpinned tests on the mechanical path, but the EM fallback still heuristically places unpinned tests; the audit item closes the hole at the SOURCE: a delta that adds or modifies a test without pinning it cannot freeze at all. Reusing `function_changes` means the gate is exactly as granular as the delta — nothing re-implements the diff.

**Do not suggest:** extending the gate to infra-fallback whole-file scopes or carried tests (grandfathered by design — see the S6/D-128 correction-log entry for why a hard halt on old content is a pipeline freeze); weakening the gate to warn-only (the audit item is a halt: an unpinned test is a placement gap the EM cannot be trusted to infer); bypassing the gate on `--diff` (the CEO must see the rejection at review time, not after apply).

**Amendment (2026-12-09, pin sources — `e3fafd4`, `708e76b`):** the gate read
pins only from the STAGED `contracts.json`, so a modified test whose pin lives
in the standing contracts (carried under D-136/D-228) was reported unpinned,
and a freeze with no staged contracts read no mapping at all (vortex v49
review). `refreeze.sh` now passes the merged contracts, or the standing file
when nothing is staged, as D-224's preview does. A standing pin is a frozen,
already-validated owner, so accepting it does not reopen the AC-161 hole: the
test still must be pinned, only the place the pin may live widened. Separately,
`pin-gate` given no files now derives the changed test files from the staging
dir as `refreeze.sh` does, and always prints how much it checked, so a
hand-run pre-check can no longer pass having examined nothing (vortex v47).
**Status:** APPROVED by the CEO 2026-12-09 (relaxes what the gate rejects;
Rule 3 sign-off given after review of PR #5).

## D-133 — 2026-08-11 — Mechanical plan synthesis (B3): the TPM's complete ERD-DELTA transcribes into the plan with no EM call

**Decision:** `validate-plan.py --synthesize-plan DELTA.json [DELTA.json ...]` produces the full plan mechanically when — and only when — the TPM's ERD-DELTA carries a complete decomposition: a verbatim coder brief for EVERY file in `contracts.files` (`## Coder briefs (verbatim)` with `### T<n> — <file> (<label>)` blocks), a DAG statement (a `` `A` depends on `B` `` line and/or a `Task order:` chain), and an ownership pin for every milestone node-id (frozen `test_mapping` ∪ the delta's `## Test-to-file mapping` section). One deterministic task per file: brief verbatim, `contracts` = changed ids pinned to that file (D-120 pins / entry-point self-pins), `tests` = the milestone slice's pinned node-ids, `depends_on` = the DAG prose resolved to task ids. The output still faces the FULL `validate()` gate — the command is a producer, never an authority. On any missing piece it refuses (exit 1, named reasons) and `ensure_plan` falls back to the EM full emission with the reasons as context — **the EM is exception-only in the mechanical lane**. The synthesis attempt consumes no plan-revision budget and fires once per run; a synthesized plan rejected by the gate then feeds the EM's revision loop as `plan-being-revised`, giving the EM a concrete draft to fix instead of a blank slate.

> **Amended 2026-08-28 (Vortex v20):** Across an active multi-freeze range,
> behavioral deltas still accumulate repeated-file brief instructions. A
> planning-only delta—no changed files, tests, retired tests, or contracts—may
> deliberately restate a complete brief so B3 can rebuild after task-state
> loss; that restatement supersedes the historical copy for the files it
> names. Concatenating a full doc-only restatement duplicates instructions and
> can exceed `MAX_BRIEF_CHARS`. Test and contract scope still unions across
> every active delta; only the planning-only restated brief is replaced.

**Alternatives considered:** (a) always-EM emission — rejected: the EM's only authority is judgment the transcription lacks; for a complete TPM briefs package its emission is pure transcription cost (and testchat v99's AC-161 oracle showed a NEW test pinned only in the delta's mapping section silently dropped from the file-granular slice, leaving the task's tests empty — synthesis transcribes the section, closing the D-124 hole); (b) synthesis writing `tasks/plan.json` itself — rejected: the shell owns all writes (D-53); the command prints JSON to stdout; (c) a bounded always-try loop — rejected: the producer is deterministic, a retry after its own gate rejection is pointless, one attempt per run.

**Reason:** Full EM emission dominated plan cost (45–90 min of the review batch) while the TPM-authored ERD-DELTA already contains the decomposition when complete. The milestone's own artifacts (testchat v99: briefs T1–T4, DAG line, mapping section) demonstrate the materials the transcription needs. Fail-closed-to-EM keeps the EM's judgment wherever the TPM data has a gap; the full gate keeps authority regardless of who authored the plan.

**Do not suggest:** having the EM "review" every synthesized plan (its judgment is only for the gaps; a review pass reintroduces the cost with no new authority); emitting `regression` or status keys from synthesis (D-57/D-26 — the shell computes the bucket); trusting synthesis's refusal messages without re-reading the frozen artifacts (they describe the TPM's data, which is the single source of truth); relaxing the brief-per-file precondition so synthesis can run with a partial package (the unbriefed file would fall to a coder with no instructions — that is exactly the EM's judgment seat).

## D-132 — 2026-08-10 — Route pipeline-vs-direct by size and determinism, never the bug/feature label

> **Clarified 2026-12-28 (D-319):** the direct lane is for work outside a
> milestone. Between a freeze and its success, code by anyone but the coder needs
> the CEO's recorded yes.

**Decision:** Every behavior change is routed by size and determinism, not by whether it is called a bug fix or a feature:

- **Direct (ad hoc — no refreeze/orchestrate):** a defined defect with a known root cause whose fix is small and deterministic — a handful of files, no new behavioral scope, no structural test changes; regression tests pin the corrected behavior. Lands as a normal commit on main.
- **Pipeline (milestone):** any change with behavioral scope (new or changed observable behavior needing AC authoring), multi-layer/cross-file work, structural test changes (new `tests/` files, frozen-mapping churn), or work too large to hold in one read — regardless of the bug/feature label.
- **Universal, both paths:** tests are written before the code (red before green, INV-1), and the frozen suite (or the delta's mapped oracle, D-112) is green before "done" — on the sandbox AND the host (the M29 class). A direct fix is the same bar scaled down, never a lower tier.
- **Escapes and reconciliation:** `--no-verify` still requires CEO authorization, and the INV-1 bookkeeping lands with the fix (frozen-manifest pin, as testchat's `f569528`) or a ratify milestone (D-63) catches the spec up — the oracle is never left stale.

**Alternatives considered:** (a) a sizing formula (N tasks / N files / N tests) — rejected at D-83: project-dependent and gameable; the judgment stays with the routing seat; (b) bug fixes always direct, features always pipeline — rejected: the label is packaging, not size — testchat v99 was a bug fix (quarantine visibility, hydration) that needed the pipeline and sailed green, while the model-management bundle was also a bug fix that died in it for spec-authoring defects a direct read would have caught (three freezes, then shipped direct as `7bfc622`); (c) everything through the pipeline — rejected: the ceremony (EM decomposition, task DAG, VM sandbox, coder calls) exists to keep frontier-tier spec work off the code; for a small deterministic fix it is dead weight.
**Reason:** The 2026-08-09 ruling recorded in testchat `tasks/CURRENT.md` ("the VM + EM/coder + sandbox are for milestone feature runs ONLY, not ad-hoc bug fixes") routed on the wrong axis; this decision supersedes it. The pipeline's value, in order: tests-before-code (INV-1), ACs tied to observable outcomes (spec lint), and only then the ceremony. Routing by size/determinism keeps the invariant guarantees on every path while dropping only the ceremony that adds nothing for small deterministic work — and it avoids two quality tiers, where the low tier is where regressions breed.
**Do not suggest:** routing by the bug/feature label; a mechanical threshold (gameable, D-83); marking a direct fix done on self-judgment — the mapped oracle or the full suite is still the only success verdict; deferring a direct fix's INV-1 bookkeeping "to the next refreeze" (the pin lands with the fix).

## D-131 — 2026-08-08 — Gate-owned resolution of duplicate node-ids: the DAG votes, the EM does not

> Ledger entry restored 2026-08-10: the code shipped 2026-08-08 but the
> entry was lost with the blueprint `d2e869ac` force-push; it is restored
> now in both ledgers (code and ledger travel together).

**Decision:** A node-id mapped to more than one task is resolved gate-owned by `validate-plan.py` instead of halting — but only after the pinned relocation and the D-64 browser rule have settled every authority-driven placement, and after AUTO_PLACED is reset, so the resolution observes the final plan and its notes survive to the report. The rule: the node's acceptance point is the mapped task that runs LAST in topological order — its dependency closure contains every earlier mapped task, so it is the one mapped task after which the node is provably green. Pinned re-adds are exempt by construction (test_mapping relocation already moved pinned node-ids to their declared owner, and the D-64 sweep skips pinned ids), so anything still over-mapped is UNPINNED. A duplicate surviving the block is a genuine error and halts as before.
**Alternatives considered:** (a) keep the halt — rejected: an over-mapped node is EM mis-placement with a provably correct answer; halting burned escalation cycles on what the DAG can compute (D-05); (b) first-claimant wins — rejected: an early task's projection can pass while a later claimant's file ownership was the real one; last-in-DAG is the only placement after which green is provable.
**Reason:** The EM tier repeatedly fails to honor prose placement rules for backend tests (testchat v88: the storage-quarantine node was placed on BOTH the storage task and the api/threads task twice in a row despite the ERD stating one owner). Same philosophy as D-64: a deterministic placement rule is gate-owned, not EM-owned. The DAG vote can never reject a test the freeze considers well-mapped, because it matches the freeze's own "any task downstream of the node's owner" acceptance view. Selftests pin the resolution and its boundaries (`scripts/selftest/selftest_gates.py`).
**Do not suggest:** trusting an EM prose re-placement of a duplicate (the failure class this resolution removes); resolving before pinned relocation and the D-64 sweep (it must observe the final plan); treating a duplicate that survives the block as resolvable (genuine error).

## D-130 — 2026-08-08 — The milestone node-id scope is the frozen test_mapping intersection, produced once by validate-plan.py

**Decision:** One producer (`milestone_scope_ids()` in `scripts/validate-plan.py`, exposed as `--milestone-scope`) computes the node-id set a delta run is about: the raw `changed_tests` intersected — on the **family** (module prefix + bare test name, parametrization-suffix-stripped) with the frozen `test_mapping` keys, plus the D-124 completeness repair (pinned ids whose owner FILE the delta staged ride even when refreeze_delta dropped them from changed_tests). Both scope consumers call it: `cmd_subtree_scope` (map_nodeids + `_hit_task_ids` invalidation) and `cmd_affected` (the task-state reset scope), and orchestrate's full-emission `NODEIDS_SCOPE` now shells out to `--milestone-scope` instead of inlining its own union. When the mapping is empty (a pre-D-124 freeze), the slice is inert — raw rides, the trim must not bite before pins exist.

**Alternatives considered:** (a) intersect in orchestrate's inline union only — rejected: parity between the subtree scope and the full-emission prompt was exactly the defect (orchestrate-testchat v87: refreeze_delta's file-granular changed_tests carried 58 — the 6 pinned M35 ids plus 52 relabeled leftovers of the same test file — and both surfaces shipped all 58 to the EM and the invalidation set, re-planning two tasks on churn); one producer in the Python gate is the structural fix, and it is directly unit-testable where the heredoc was not. (b) Intersect changed_tests with the exact mapping value — rejected: node-id shape flicks between freezes (D-124: `name[chromium]` vs AST's bare `name`); an exact-string intersect would filter the milestone down to nothing on a relabel and the D-124 flip would reappear at this site.
**Reason:** The audit (2026-08-08) isolated the class: file-granular changed_tests conflate "this file changed" with "this test belongs to this milestone"; only the TPM's frozen pins are behavioral-ownership truth. Family-matching survives both presentation shapes. `test_mapping`-containing freezes — the only ones where the trim has teeth — are the modern lane; inert fallback defeats the trim before D-124-class pins arrive (blueprint's own fixture freezes carry no mapping).
**Do not suggest:** Slicing refreeze_delta's changed_tests at production time (the producer intentionally keeps full counts for the DELTA file's bookkeeping; D-116's file-scoping already fixed the relabel-retirement term); re-adding a divergent union inside orchestrate.sh for "it's clearer"; dropping the family-match for exact ids once "the churn settles" (the flip is a presentation of the same suite, not a past incident — D-124); making the slice a no-op when a sibling runs have a mapped file (per-delta slicing is what makes the union add up).

## D-129 — 2026-08-08 — mypy is an acceptance gate in the sandbox, not a CI-only survivor

**Decision:** `run_tests()` in `orchestrate.sh` runs `mypy --explicit-package-bases --cache-dir=/tmp/mypy-cache src/` in the sandbox before pytest; on a type error the acceptance fails rc=1 with `FAILING=mypy:src` and pytest never launches; on green it proceeds exactly as before. The mypy step stays in CI as well.
**Alternatives considered:** (a) leave mypy CI-only (rejected — the post-M29 meta-rule: a gate that lives only in CI does not exist until a remote does; testchat shipped 40 spec versions with its type gate dark and went red on first push (correction log 2026-07-14); a local coder can emit a type error the suite never sees and CI catches only post-merge); (b) a standalone pre-commit check on the host (rejected — the host lacks the pinned mypy/stack and the sandbox already owns the acceptance path); (c) run mypy only at the verdict (rejected — the acceptance path is the sandbox; folding it into `run_tests()` is the single funnel, and it must fail BEFORE the coder's mapped tests, not after the fact).
**Reason:** M29's `psutil` addition passed 153/153 in the sandbox and broke `mypy sr/` in CI only. The divergence class is "CI-only gate": a child without a remote never sees it. The sandbox is the acceptance cannon; mypy is cheap (11 files, seconds) and the stack already ships it and `types-psutil` (D-50 image-hash keying keeps them in sync). `--cache-dir=/tmp` is required: the repo mounts read-only and mypy writes `.mypy_cache` beside its targets. Fail-closed: a sandbox stack missing mypy halts the run, it does not skip.
**Do not suggest:** Moving the check out of `run_tests()` into a later stage (per-D-77/erasure class: verdict-time only catches what the per-task run already green-lit); removing the CI step (belt-and-suspenders; CI's install set is the template's own gate); whitelisting mypy failures at freeze time to preserve the user's ability to iterate on non-type errors.

---

## D-128 — 2026-08-08 — Reverse-direction spec lint (S6): whole-world-mock rejection and carried-tests-vs-new-ACs citation check

> **Amended 2026-08-08 (same day):** check 1 (whole-world mock) is scoped to
> the tests THIS DELTA TOUCHES (staged changed/removed, D-116's changed-test
> seam), not the whole merged suite. Live-suite enforcement: testchat's
> frozen suite already carries 9 bare-Mock whole-world patterns
> (test_models_api.py:140/166/319, test_models_service.py:159/181/190/202/
> 214/357); a whole-suite halt would brick every refreeze until a legacy
> cleanup landed, which no running milestone is about (D-116: a gate that
> halts on content the delta is not about freezes the pipeline; the v82
> class — see correction log 2026-08-08). The v58-class danger is a delta
> that INTRODUCES the coupling, which the scoped scan still catches: 304
> selftests pin both directions (reject staged bare mock, allow carried
> legacy mock). Standalone invocation (no --staging/--repo-tests) still
> sweeps the whole directory as an audit tool.

**Decision:** A refreeze preflight (`scripts/check-test-direction.py`, "S6") rejects (1) any suite mock — carried or staged — that answers every URL (a URL-verb fake whose callable ignores its URL parameter, or a bare `Mock()`), and (2) any carried-forward test that cites an AC id the staged delta adds.
**Alternatives considered:** (a) extend `check-test-surface.py` (INV-4) with the direction check; (b) a warning (doc-consistency style) instead of a gate; (c) scan only staged tests, leaving carried ones out.
**Reason:** The v58 incident (correction log 2026-07-25) shipped a contradiction the forward lints cannot see: forward lints compare STAGED tests against LIVE ACs, but the defect was a carried-forward test that monkeypatched `httpx.get` to answer 200 for every URL — the new AC-104's spawn-refusal never ran and an unsatisfiable assertion shipped, costing an escalation cycle and the v59 refreeze. The whole-world mock encodes "everything else is ready" and silently couples subsystems, so it is structurally a test that cannot fail (the S5 defect class, in mock form). It lives in scripts/ (harness) and halts at freeze with the specific findings (D-121 has no human approval step; preflights are the whole enforcement surface). Check 2 is cheap bookkeeping: a test whose assumptions predate an AC this delta adds must be restaged with the delta or the "new" claim retired — it is attributable either way, so rejecting is a decision-forcing mechanism, not a workaround. Built as a standalone script (same shape as S5's `check-ac-postconditions.py`) so the freeze stays one lane; both halves run on the merged preview suite (current frozen + upcoming overlay) so nothing escapes through either side.
**Do not suggest:** Demoting either half to advisory without a measured false-positive (D-115): mock-blindness is the incident class checked in; carry-citation is freeze-lane attribution. Do not move the whole-world scan to CI or a later stage — a preview-only check races the same erased-state class as the D-126 metrics sink. Adding URL-arg introspection beyond "reads its first positional parameter" is pre-hardening speculation (D-32). 

---

## D-127 — 2026-08-08 — The sandbox runs the frozen suite as an unprivileged user, and the constraint-2 verifier now proves it mechanically

**Decision:** The sandbox executes pytest/smoke runs as the image's non-root `agent` user (UID 1000 — `USER agent` in the Containerfile, `--userns=keep-id --cap-drop=ALL --security-opt no-new-privileges` at run time), and `scripts/selftest/verify-sandbox-in-vm.sh` gains check [6]: the sandbox must report a non-root uid. A regressed image (USER root added, cap-drop dropped) now fails the constraint-2 verifier outright.

**Alternatives considered:** (1) Forcing the user per-run with `--user 1000` — rejected: run-time flags sit outside the image's enforcement and the image's own `USER agent` is the load-bearing contract voters; keep-id + no-new-privileges already demote root in rootless podman. (2) Leaving only the interim host-run rule from the backlog item — rejected: a manual check fires once, after an incident; a verifier check fires on every constraint-2 run. (3) Removing the kept host-run rule — rejected: platform-gated code still needs the host perspective (the interim rule stays).

**Reason:** The backlog premise was wrong on a point the M29 incident seemed to prove: the container "runs as root" — it never did; agent/1000 is baked into the template's Containerfile. M29's `psutil.net_connections()` (module-level) is macOS-vs-Linux gated (needs root on macOS, works unprivileged on Linux) — the container root story was a misreading. The real defect was that nothing PROVED the property: the verifier checked read-only mounts and network but never the process user, so a privileged sandbox could drift in silently, and the suite could pass capability-gated code that production's non-root user would fail. The check closes that gap; it also retires the "container user" half of the incident explanation permanently.

**Do not suggest:** (1) running the sandbox as root "because a test needs it" — a privileged acceptance surface recreates the divergence class. (2) Dropping check [6] — the property is enforced by that line alone. (3) Moving the probe to a host-side script that doesn't run inside the container — it must assert the process that executes the tests.

## D-126 — 2026-08-07 — The metrics layer: a per-milestone aggregate over the data the pipeline already writes; metrics.tsv is the D-115 admission input

**Decision:** `scripts/metrics-report.py` aggregates ONLY post-teardown-durable sources — `.measurement/counters` (per-run exit rows with `rc=`, `spec=`, `elapsed=`), `.measurement/timings-<TS>.tsv` copies, `.em-archive/*/meta.txt` (spec-tagged), `.pipeline-flakes.json` (committed, D-111) — into one TSV row per milestone in `.measurement/metrics.tsv` (columns: milestone, date, feature, gate_hours, selftest_count, selftest_s, em_calls, em_waste, flakes, success_runs, retry_runs). The row is idempotent per milestone+feature (D-111 habit), scoped to one spec version across all sources, and `--evidence` prints the same numbers without writing — the measured-evidence block a D-115 retirement entry must cite. On success, the terminal rc=0 counter and timings copy are persisted before `.pipeline-state` teardown; the EXIT trap then skips that already-recorded event. After the `[success]` commit, the reporter reads the durable sink and records the aggregate automatically (`--feature v$FROZEN_V`; a report can never fail a run). D-108's lesson, applied: `.pipeline-state` is wiped by the success teardown (`rm -rf`), so the aggregate is computed after the wipe from what outlives it — never stored inside the blast radius. It is a report, never a gate: nothing in the completion path reads metrics.tsv.

**Alternatives considered:** (1) A new data-capture layer inside orchestrate.sh — rejected: the substrate already exists and feature-summary.py already reads it; the complexity ratchet (review 2026-08-07) forbids a new writer where readers suffice. (2) Building the aggregation into feature-summary.py — rejected: that digest is human-facing prose scoped "since last refreeze"; metrics needs machine rows keyed per milestone, one concern per script. (3) Making D-115's admission precondition a blocking gate — rejected: retirement stays a human decision on measured evidence, not an automated one.

**Reason:** The completion gate (D-112 verdict) answers "can this milestone ship?"; the metrics layer answers "how much did shipping it cost?" — per-feature gate time, EM waste, flakes, retries. D-115's admission rule ("retire on measured cost, not complexity aesthetics", D-117) stalled for lack of per-feature numbers: the substrate existed but nothing aggregated it per milestone, so retirement candidates (D-83/D-56-NOTE/D-89 were the only ones retired, on hand-measured data) had no standing evidence. With metrics.tsv, a retirement entry can cite gate-time share across ≥3 milestones, flake history, and behavioral-change evidence instead of prose. Blueprint decision of the CEO 2026-08-07 (primary purpose: shipping-pipeline verdict).

**Do not suggest:** (1) wiring metrics.tsv into the completion path or any gate — it stays a report. (2) adding new writers to orchestrate.sh/refreeze.sh to produce "better" metrics — reuse the existing substrate. (3) inventing fields not derivable from the four listed sources. (4) folding metrics into feature-summary.py or vice versa — separate concerns, separate scripts.

## D-122 — 2026-08-06 — A freeze must be visible to the DELTA-vN bookkeeping: claimed updates ship their bytes, invisible-only contract changes are rejected

**Decision:** `scripts/check-spec-delta.py` (the D-107 delta gate, already a refreeze preflight) gains a completeness layer with two fail-closed checks. (1) If the staged ERD-DELTA.md marks a frozen test as UPDATED, the freeze must actually stage changed bytes for that test's file (byte-diff against the repo; `REMOVED` entries count) — a claim without bytes is rejected. (2) If the staged `contracts.json` changes only bookkeeping-invisible top-level keys (`files`, `test_mapping`, `smoke_checks`, `no_edit_files` — not the `entry_points`/`routes`/`schemas`/`errors`/`ui` families the DELTA-vN walk records, and not `changed_files`/staged test bytes), the freeze is rejected as unscopable. Marker matching is case-sensitive by design: mapping sections carry the `(UPDATED)` marker; historical prose ("was updated at v80") describes a prior freeze, not this one.



> Ported from testchat 2026-08-07 (ledger alignment; numbered to match the testchat lineage).

**Reason:** The DELTA-vN file is the orchestrator's ONLY scope source — subtree reset, verdict scope, red-check (D-31/D-112). The v82 freeze was exactly the failure class: its ERD-DELTA claimed the AC-153 tests were "(UPDATED: model selected before pressing the shortcut)" while the freeze staged no test bytes, so DELTA-v82 recorded `changed_tests: []` and the milestone's central claim was invisible to every later run; the mirror class (v77) recorded ~50 byte-identical restaged tests and re-ran finished work. A claim the bookkeeping cannot record is a lie-green risk, and an invisible-only contract change (e.g. a freeze touching only `test_mapping`) would produce `changed_contract_ids: []` — the run would reset nothing. Both are pre-flight detectable, and D-122 makes them hard errors instead of the D-86 "scopes nothing" warning. CEO-authorized 2026-08-06 after a brief ("cheap insurance against a class that already happened").

**Do not suggest:** Downgrading either check to a warning (D-86 already proved the warning is ignored); relaxing the byte-diff (claimed updates must be byte-visible, not presence-visible — the v82 claim staged no bytes); case-insensitive marker matching (it would flag historical prose and every freeze would fail); carving out `smoke_checks`-only or `test_mapping`-only freezes as "metadata" (metadata IS the scope — the orchestrator lives or dies on it).

## D-121 — 2026-08-06 — The refreeze lane has no human approval step: installs are gate-verdict-only

**Decision:** `scripts/refreeze.sh` no longer offers ANY human-approval path. D-95's auto default — apply when every mechanical preflight is green, halt on any failure — is now the only apply mode; the `--approve <sha>` (D-42 hash-bound explicit apply) and `--interactive` (opt-in y/N) flags are removed and die on use with a pointer to the auto install. `--diff` remains as a read-only dry-run (prints the diff and DIFF-SHA, applies nothing). The audit line `auto-approved (D-121); DIFF-SHA <sha>` is printed on every install. The CEO ruling verbatim (2026-08-06): "remove ceo approval for refreeze run — the business ceo or human can't add any value there." Landed immediately before the v83 pin-freeze in testchat, so the backfill installs under the new policy. Ported to the blueprint with the back-port commit `7ff1fca` (2026-08-07).

**Reason:** Every material check already ran mechanically before apply (schema structural core, D-107 spec-delta, D-120 pin gate, D-56 externals/captures, INV-4 test surface, D-78 satisfiability, staged-test parse/lint/determinism, D-75 red-before-green, M35 smoke red-check); the diff is machine-authored; and the human verdict on it was a documented rubber-stamp — five straight testchat refreezes v60–v64 on ~62KB re-touched ERDs the CEO could not judge, with the CEO delegating approval to the model as an interim on 2026-07-27. D-121 closes the loop formally: a verdict nobody consumes is not a gate, and an approval nobody can meaningfully give is not a control.

**Alternatives considered:** (a) Keep `--approve`/`--interactive` but never use them (rejected — a dead flag is a lie; the lane must fail loudly if reintroduced, hence die-on-use). (b) Keep `--interactive` for rare eyeball cases (rejected — `--diff` already provides the eyeball without an apply path; the CEO ruled the human adds no value on the diff itself). (c) Move the approval to orchestrate.sh (rejected — the same rubber-stamp critique applies, and the refreeze lane is the single place frozen artifacts change, D-31).

**Do not suggest:** Re-adding a y/N prompt or hash-bound `--approve` to refreeze.sh (die-on-use is the removal's regression guard); treating `--diff` as an approval gate (it is a preview only); moving the human gate into orchestrate.sh (the CEO ruling applies to the diff, wherever it is shown).

## D-120 — 2026-08-06 — The EM's contracts context is the milestone slice: pinned entries for in-scope files, trimmed at plan time

**Amendment (2026-12-10):** The owning Python file for a new or changed route, schema, or error must be inside the project's configured build directory. The default remains `src/`. The freeze rejects out-of-lane and noncanonical paths.

**Status:** APPROVED by the CEO 2026-12-10 (configured-layout fix).


> **Superseded in part by D-135 (2026-08-12):** the one-line `out_of_scope` index described below — and defended in this entry's *Do not suggest* — was removed; out-of-inventory pins are now hard-cut. The pin gate and the always-ship-unpinned carry remain fully in force.

**Decision:** The four plan-emission sites (greenfield, subtree re-plan, decomposition-wrong re-emit, drift re-plan) ship `contracts:${CONTRACTS_DELTA:-$APPROVED/contracts.json}` — a pre-flight-generated slice, never the full accumulated file. `contracts.schema.json` gains an optional `file` property (pattern `^src/.*\.py$`) on routes/schemas/errors items (`additionalProperties:false` retained; `entry_points` stay self-pinning by dotted-module derivation); `check-spec-delta.py` rejects any NEW or CHANGED entry without a pin at freeze time (carried-unchanged entries are exempt — nothing new is added, so nothing can be lost); `scripts/contracts-delta.py` emits pinned entries whose file is in this milestone's `contracts.files` inventory in full, plus every unpinned entry in full, and reduces pinned entries outside the inventory to a one-line `out_of_scope` index (id + shape + pin) so the EM still sees the interface exists and plans its integration from the ERD-delta rather than inventing a shape — entry_points derive to their owning module under the same rule. While NO entry carries a pin, the generator emits the full file byte-identical — the trim activates inertly the moment pins land. The DRIFT/SPEC-DEFECT consult keeps the full file (D-116: it judges the whole decomposition). The 40-entry backfill itself is TPM-seat, specified in `project-trail/2026-08-06-contracts-file-pin-proposal.md` (BACKLOG P1).



> Ported from testchat 2026-08-07 (ledger alignment; numbered to match the testchat lineage).

**Reason:** CEO audit directive 2026-08-06: no irrelevant full-load work — "just like we cut back on coders work from reproducing full file to just producing diff code." contracts.json is the standing accumulator (74 entries at v82, 554 lines); the EM needs bodies only for the files this milestone touches. The pin makes the trim safe and mechanical: a freeze-time gate that demands a pin for anything new or changed means the slice can never silently drop a body the EM plans against, and the conservative always-ship-unpinned rule means the slice degrades to the full file, never to less, when the TPM misses a pin. The index exists because integration context crosses file boundaries: a milestone file may call an endpoint owned by a file outside the inventory, and a hard cut would let the EM brief blind against an interface it can no longer see — the one-line entry preserves existence and shape knowledge at a fraction of the body cost. The schema + gate are conductor-lane and land in the same freeze session that consumes them; the backfill is TPM-seat because only the spec author knows which file owns each entry.

**Alternatives considered:** (a) Trim by `test_mapping`/files-mapping heuristics without pins (rejected — the gate needs frozen data it can hold you to; a derived guess can silently drop a body mid-run). (b) Trim `entry_points` by membership without derivation (rejected — the file inventory is paths; dotted modules must map or they never match). (c) Author the 40 pins myself (rejected — TPM-seat, and recorded as such).

**Do not suggest:** Removing the pin gate to speed freezes (a slice without the gate is a silent-drop hazard); dropping the `out_of_scope` index and hard-cutting out-of-inventory entries (integration context crosses file boundaries — the EM briefs blind against interfaces it can no longer see); trimming `entry_points` against a hand-maintained module list (derivation is deterministic); shipping the full contracts to the DRIFT/SPEC-DEFECT consult (it judges the whole decomposition, D-116); authoring the backfill pins in the conductor lane.

## D-119 — 2026-08-06 — Re-plan calls get the scoped node-id list, not the full test-nodeids file

**Decision:** The decomposition-wrong re-emit and the spec-drift re-plan no longer ship the full 198-id `test-nodeids` file to the EM. Both instructions now print a flat, delta-scoped list — `$(plan_mapped_ids)`, the deduplicated union of node-ids the current plan maps, in task order (the same extraction as the D-112 verdict union) — and the context drops the `test-nodeids:` block. The EM keeps its safe-omit rule, and the validator names any node-id it must still map. The greenfield plan emission (no prior plan exists to anchor a scope on) keeps the full file.



> Ported from testchat 2026-08-07 (ledger alignment; numbered to match the testchat lineage).

**Reason:** Carried node-ids never appear in the plan — the shell routes carried coverage itself — so the plan's own mapped union IS the delta scope. A decomp re-plan must remap exactly that set (carried mappings are preserved byte-identical per the instruction); shipping all 198 ids forces the EM to re-derive the delta boundary from a file the shell already knows. This closes the last full-load EM site after D-116: standing ERD, contracts-coder, consult, and now node-ids are all scoped; only the greenfield plan emission and the DRIFT/SPEC-DEFECT full-context branch intentionally carry full files.

**Alternatives considered:** (a) Reuse `$STATE_DIR/subtree-scope.json`'s `map_nodeids` (the delta re-plan's list) — rejected: it is computed by `compute_active_delta_scope` only AFTER these calls fire, and `plan_mapped_ids` is derivable from data already on disk. (b) Ship a delta-scoped node-ids file computed from `contracts.test_mapping` — rejected: v82 has no `test_mapping`, and the plan's union is available at every re-plan site regardless of spec version.

**Do not suggest:** Removing the full file from the greenfield emission (no plan yet — the EM needs the full list or the validator's must-map loop runs it blind); adding the file back to re-plan calls; renaming `plan_mapped_ids` or folding it into the verdict block (drive-verdict.sh extracts that block by marker; the helper must stay standalone).

## D-118 — 2026-08-06 — Escalation bundles carry the milestone slice: the standing summary + ERD-DELTA the TPM must revise against

**Decision:** `package_escalation` now appends the milestone slice to every TPM-bound bundle: the generated standing summary (the same `standing-summary.md` the EM receives, D-116) and the frozen `ERD-DELTA.md` (D-107), labeled with the spec version, in a dedicated section between the EM diagnosis and the referenced-contract/test-source section. A consolidation freeze with no delta emits a one-line note that the standing ERD is the current reference. The summary-generation fallback of the D-116 pre-flight is inherited via `STANDING_SUMMARY`.



> Ported from testchat 2026-08-07 (ledger alignment; numbered to match the testchat lineage).

**Reason:** The 2026-08-06 context audit found the inverse of full-load: `contract_or_test_wrong` and caps-exhausted bundles handed the TPM the task entry, the referenced contract entries, and the failing test sources — but not the delta those artifacts must be revised against. The TPM has no repo access; the bundle is its only spec window, and a verdict that says "the frozen spec is wrong" without the current-change slice forces the TPM to reconstruct the milestone from memory. The delta is the authoritative current-change slice (D-107) and the standing rules are the same minimal summary the EM consumes — adding both is a pure relevance win with no schema change.

**Alternatives considered:** (a) Point the TPM at the repo in agent mode (already available via `tpm-agent.sh`, D-39 — but the primary lane is the air-gapped web chat, D-38). (b) Bundle the full standing ERD instead of the summary (rejected — exactly the accumulative crud D-116/D-117 exist to avoid). (c) Attach the delta only when the verdict is `contract_or_test_wrong` (rejected — a caps-exhausted bundle also lands in TPM hands and may need the same slice; unconditional is simpler and the cost is one file).

**Do not suggest:** Dropping the milestone slice from bundles to save tokens (it is the single most load-bearing file the TPM receives); shipping the full standing ERD in bundles (the summary + delta is the correct pair); reverting to `APPROVED`-free extraction harnesses in the selftests (the bundle code reads `APPROVED` like every other orchestrator function).

## D-117 — 2026-08-06 — The TPM bundle ships the milestone slice: generated standing summary + ERD-DELTA, not the accumulated standing ERD

**Decision:** `tpm-pack.sh` no longer packs the full standing `ERD.md` when a delta exists. When `ERD-DELTA.md` is present, the bundle carries the TPM role doc, the contracts schema, the PRD (standing — the product definition is reference, not crud), the same generated standing summary the EM receives (D-116), `ERD-DELTA.md` (the authoritative milestone slice, D-107), and `contracts.json`. Without a delta (initial freeze, pure consolidation), the full standing ERD ships as before. Summary-generation failure falls back to the full standing ERD with a stderr warning — the bundle is a verbatim relay (D-49), so the warning stays out of it.



> Ported from testchat 2026-08-07 (ledger alignment; numbered to match the testchat lineage).

**Reason:** CEO audit directive 2026-08-06: "the TPM work — PRD and ERD — should be relevant to the milestone feature, not accumulative crud." The standing ERD is the accumulator (264 lines at v71 → 217 after the v78 consolidation → 252 now): every milestone's as-built detail lands in it, and every TPM session previously received all of it on top of the delta it actually revises against. The TPM's milestone work consumes exactly the delta plus the standing rules the delta supersedes or builds on — the same minimal standing slice the EM consumes — so the pack now ships that slice. PRD stays full: it is the product definition (stable, rarely touched) rather than accumulated implementation history; a PRD-DELTA mechanism remains a possible future refinement if product prose ever accumulates the way architecture prose did.

**Alternatives considered:** (a) Ship full ERD + delta, unchanged (the status quo — rejected: exactly the accumulative crud the CEO named). (b) A new PRD-DELTA artifact analogous to ERD-DELTA (rejected for now: the PRD has not demonstrated the growth problem; standing product reference is legitimate context). (c) Let the TPM fetch the ERD itself in agent mode (D-39 already allows this when available — the web-chat air gap, D-38, remains the primary lane and still needs the packed bundle).

**Do not suggest:** Re-adding the full standing ERD to the TPM bundle when a delta exists; moving the fallback warning into the bundle (it is a verbatim relay); shipping `src/` or `tests/` to the TPM (INV-1 oracle independence); hand-maintaining a summary file instead of generating it (the generator is deterministic and gate-pinned, D-116).

## D-116 — 2026-08-06 — Context minimalism: the EM's standing ERD is a generated summary, the coder's context drops the contracts, and task consults are scoped to the task

**Decision:** Three fixes to the EM/coder call contexts, per CEO audit directive 2026-08-06 ("fix all three") on where the pipeline ships irrelevant full-load context. (1) The standing `ERD.md` no longer ships to the EM in any call. `scripts/standing-summary.py` generates a standing context at pre-flight: the standing rules (model-selector invariant, file inventory, oracle mapping, smoke checks, risk notes) verbatim, with the three accumulated "As-built architecture" sections collapsed to a per-file map. Every EM call site (plan emission, subtree re-plan, drift re-plan, consult) ships `standing:<generated>` plus the authoritative `ERD-delta` (D-107) instead of the full standing ERD; generation failure falls back loudly to the full ERD, never a silent context shrink. (2) `run_coder`'s context is brief + the existing file only — the frozen `contracts.json` is no longer pasted per call; the coder brief is self-contained by rule (Rule 8: exact path, signatures, inputs/outputs, acceptance). (3) `consult_em` is scoped: a task consult ships that task's plan entry (extracted to `.pipeline-state/consult-task-<id>.json`), the standing summary, the delta, and the evidence-grepped failing test file(s) — not the full plan, standing ERD, or contracts. DRIFT and SPEC-DEFECT consults keep the full context: they judge the whole decomposition.



> Ported from testchat 2026-08-07 (ledger alignment; numbered to match the testchat lineage).

**Reason:** The full ERD shipped in every EM call (252 lines), the full contracts in every coder call (554 lines), and a full-spec consult per task failure — all of it context the called tier does not act on, growing the prompt with every milestone while the actionable slice stays small. The EM plans deltas against `ERD-DELTA.md`; the standing doc's only standing value is its rules and a file map of ownership. The coder's acceptance is the brief, and the brief is authored to be complete; the contracts added tokens, not signal (and had already been the source of a past contamination class — brief/contract disagreement). Consults ask a single question about a single task; shipping the whole decomposition invites the model to re-litigate what the plan already decided. The D-116 doctrine: a model call receives exactly the load its output artifact consumes; everything else is token cost with hallucination surface. Escalation bundles are untouched: the TPM has no repo access, so self-contained bundles stay the requirement there.

**Alternatives considered:** (a) Let the EM lazily fetch what it needs (rejected — the EM has no tools and never will, D-53; context is the orchestrator's job). (b) Summary-only standing doc maintained by hand (rejected — maintenance drifts and humans forget; the generator is deterministic and gate-pinned). (c) Ship contracts to the coder only when the brief references a contract id (rejected — a grep for `contract` is a weak proxy, and the brief already carries everything verbatim).

**Do not suggest:** Re-adding the full standing ERD or contracts to any EM/coder call; letting the model fetch context; trimming the delta or the failing-test evidence from consults (they are the actionable slice); cutting escalation bundle self-containment (TPM has no repo access); growing the standing summary back into the accumulated architecture prose.

## D-112 — 2026-08-06 — Feature verdict is the delta's dependent set; the full suite is an on-demand check

**Decision:** Milestone completion is no longer the full frozen suite. After all tasks are done, the verdict run re-executes exactly the union of every test node-id the plan mapped — the delta's dependent set — and green there is `[success]`. A carried-forward test is not part of milestone completion, and a red carried node can never halt a milestone or route a TPM bundle. The full frozen suite survives as an explicit on-demand/periodic regression check: `scripts/orchestrate.sh --full-suite` runs the whole suite at the verdict point, where the D-77 flake triage and the DRIFT halt apply unchanged (a genuine carried regression still reproduces in isolation and routes EM→TPM — the owning behavior is outside the delta, so the fix belongs to the spec/TPM lane, never a coder retry). In mapped scope a red verdict is drift by definition — every node was accepted per-task, so a failure is an inter-task coupling break — and keeps the existing EM consult → plan revision → TPM bundle ladder. A plan mapping zero tests (smoke-only tasks) skips the verdict run entirely: per-task acceptance is the verdict, never a vacuous full-suite run. Supersedes D-28's "feature completion = FULL frozen suite green" clause; per-task projections (D-28/D-57), the exactly-once mapping invariant, and the spec-drift routing are unchanged.



> Ported from testchat 2026-08-07 (ledger alignment; numbered to match the testchat lineage).

**Reason:** The full-suite verdict has cost ~45–60 min per milestone and grown with the suite, while its only real signal is coupling the static dependency analysis cannot see — and the CEO doctrine stated at M28 close-out (2026-07-19) and reaffirmed 2026-08-06: "if a feature does not touch a behavior, we do not have to test; only dependent-based testing." D-77 landed the flake-triage half of the M28 candidate; the other half — "skip the drift path if the failing test's file is not in contracts.files" — never landed, and the verdict rule itself never changed. This decision lands both: unrelated failures neither run nor halt, and the coupling backstop the full suite provided becomes an explicit, on-demand check whose failures route to the correct lane instead of blocking unrelated work. The mapped union is cheap: per-task acceptance already ran these node-ids, so the verdict is a re-verification of the projections against the finished tree.

**Alternatives considered:** (a) Keep the full suite but never halt on unmapped failures (the M28 candidate verbatim) — still burns the full wall-clock every milestone for evidence nothing consumes. (b) Report-only full suite with no halt — silently converts the coupling backstop into a suggestion. (c) Drop the full suite entirely — removes the only mechanical check that crosses the analysis's blind spots (shared-file coupling, DOM-level breaks invisible to module-import analysis).

**Do not suggest:** Re-adding the full suite to milestone completion; treating a red --full-suite check as a milestone failure when tasks are green (it routes to the TPM lane); marking a task done on self-judgment because the verdict scope shrank (mapped acceptance is still the oracle); running orchestrate.sh on the macOS host (D-55).

## D-125 — 2026-08-04 — The frozen suite is size-governed: parsimony and retirement are spec properties, TPM guidance, not gates

**Decision:** `docs/TESTING.md` gains two standing rules for the frozen suite. (1) **Parsimony:** one test per acceptance criterion is the default; a second test is justified only by exercising a different surface (unit vs API vs UI) or a distinct failure class — when a unit test and an API test would assert the same fact, one is carrying the other. (2) **Retirement:** a frozen test that has not failed for five consecutive milestones, or that no longer maps to a current acceptance criterion or locked surface, is a retirement candidate the TPM flags at the next refreeze; removal happens through the same `refreeze.sh` delta path as any other spec change, never by direct edit. Suite size is a review item at every freeze: a `tests/` diff without a corresponding PRD acceptance-criterion change is a smell. Both rules are advisory TPM guidance, deliberately not mechanical gates: per-node failure history is not tracked, so a mechanical dead-test detector has no input data, and per D-115 a check with no consumer is decoration. The mechanization path is named in TESTING.md (a failure-history ledger — the D-111 flake ledger tracks only accepted flakes, not "never failed") — adopt only if frozen-suite bloat incidents arrive. Separately: retiring D-88 (quote-brittle smoke-check preflight) and trimming `check-test-surface.py`'s selector blocklist were evaluated and **rejected**. Each is incident-purchased; D-88's entry carries an explicit anti-retirement clause ("do not suggest: demoting to advisory once 'we haven't seen a false positive in N freezes'") and its check is ~130 lines scoped to grep-family/literal-quote/new-entry patterns; the selector families map 1:1 to the 2026-07-11 audit findings (bare-tag selectors, role/text locators, raw CSS/XPath, `locator()`/`query_selector`, data-testid literals), with the blocklist backstops covering receivers the main rule cannot see.



> Renumbered from D-117 on 2026-08-07 (ledger alignment): D-117 now designates the TPM-bundle-slice decision back-ported from testchat; this size-governance entry is D-125.

**Reason:** The frozen suite is the only artifact class in the system with no size governance: it can only grow (removal requires a TPM round-trip through refreeze), every entry is collected/parsed/diffed on each run, and testchat's 18-file/4,287-line accretion shows the pattern. The 2026-08-04 review pass found the example suite itself proportionate (234 lines pinning a 37-line PRD, one test per criterion) but the *direction* structurally one-directional; these rules close that direction cheaply at spec time — where test authorship already lives — without adding pipeline machinery. The D-88/selector retirement proposal is recorded here because it was seriously considered and stopped at the D-record's own evidence: per D-115, retirement requires *measured* blast radius vs cost, and "the check is complex" is not evidence of false-positive cost.

**Alternatives considered:** (a) A mechanical dead-test detector (failure-history ledger + freeze-time advisory) — rejected: no data source exists (the flake ledger tracks flakes, not never-failed tests), and per D-115 a new paid check needs blast radius > cost; TESTING.md names this as the escalation path if bloat incidents occur. (b) Retiring D-88 — rejected: its entry's "do not suggest" was written against exactly this proposal, and no track record exists either way (the gate is a week old). (c) Trimming selector regexes — rejected: each regex is a distinct audit finding's accident class; removing one reopens that family. (d) Enforcing suite size with a line-count cap — rejected: length is a smell, not a violation.

**Do not suggest:** Mechanizing retirement before failure history exists; a line/function-count cap on `tests/` (blocks legitimately thorough suites); reviving the D-88 demotion or the selector trim without new false-positive evidence; repurposing the D-111 flake ledger to track "never failed" (that is a different ledger with a different consumer — name the consumer first).

## D-124 — 2026-08-02 — A node-id relabel in a byte-identical suite must not widen the freeze delta

**Decision:** `refreeze.sh`'s delta computation is extracted into `scripts/refreeze_delta.py` (a real producer with a direct unit test), and its "removed" term — `old_nodeids - new_nodeids` — is scoped to node-ids whose source FILE actually changed in this delta (`changed_files` ∪ `removed_files`). A node-id that disappears from the collected set only because collection relabeled it (pytest's parametrized `name[chromium]` when the sandbox collect succeeds vs static AST's bare `name` when it does not) no longer enters `changed_tests` while its file is byte-identical and still present. The "in changed files" term is already file-scoped and is unchanged. Genuine retirements (files in `REMOVED`) and real edits (staged byte-different files) still populate the delta exactly as before.



> Renumbered from D-116 on 2026-08-07 (ledger alignment): D-116 now designates the context-minimalism decision back-ported from testchat; this relabel entry is D-124.

**Reason:** testchat's v77 re-freeze staged a byte-identical suite, but collection flipped 60 node-ids from the parametrized to the bare shape. The old removed term counted all 60 as retirements, so the delta invalidated and re-ran three already-done, green tasks off a phantom scope — the frozen suite, the app, and the requirements were all unchanged; only the labels flickered. The frozen `test-nodeids` file legitimately churns shape between freezes depending on whether the sandbox collect succeeds; that instability must not translate into work. Scoping the removed term to files the delta actually touched neutralizes both flip directions (parametrized→bare and bare→parametrized) without weakening real-removal detection. The computation moved to its own module because the delta runs post-apply, past `--diff` — an inline heredoc could not be unit-tested, and the correction-log meta-rule (adapters need a real producer test) applies.

**Alternatives considered:** (a) Stabilize the frozen node-id set itself so it never flips shape (always AST, or always pytest) — rejected: AST cannot see parametrization (undercounts) and pytest collect is not always available at freeze time (INV-1 tests precede their imports); the set's shape is legitimately environment-dependent, so the delta must tolerate it rather than the set being forced. (b) Compare node-ids with parametrize suffixes stripped — rejected: brittle to any future id-shape change and would also mask genuine parametrization changes in a truly edited file. (c) Leave it inline and test end-to-end only — rejected: the existing `freezable_repo` end-to-end tests cover the apply path but cannot cheaply exercise the collection flip; a direct producer test pins the guard precisely.

**Do not suggest:** Re-widening the removed term to the raw `old - new` set "to be safe" (that is the defect); forcing the frozen node-id set to a single collection method; auto-editing the frozen spec to prune stale entries (the spec is human/TPM-authored — machinery surfaces, never edits it, per D-75's warn-only stance).


**Amendment (2026-12-06, the completeness repair emits runnable ids):**
`milestone_scope_ids`' completeness repair added each pinned
`test_mapping` key verbatim. When the key's spelling was not a collected node-id
(a bare key against `[chromium]` ids, or the reverse), the milestone scope held
ids no runner can select. everything v25 froze 8 bare `test_ui_frog` pins
against suffixed ids, and the plan gate rejected the freeze. The repair now emits
the collected node-ids of the pin's family, the same expansion the
changed-tests term already applied (vortex v39–v42). Both key spellings remain
legal in `test_mapping`.
## D-115 — 2026-08-02 — Retire non-decisional freeze advisories; admit/retire safeguards on measured blast radius

**Decision:** The `refreeze.sh` freeze-time advisories D-83 (fresh-milestone note), D-56's ZERO-external NOTE, and D-89's per-file ERD prose-mass advisory are retired. `refreeze.sh` no longer prints them; `validate-plan.py` keeps only D-89's plan-gate half (the `MAX_BRIEF_CHARS` overflow hint names the ERD section size when a brief is actually rejected); `ERD-MASS` is no longer a preflight. Retiring an advisory is a doc-level amendment to the originating D-entry (D-83, D-56, D-89, D-107's "concatenates before running D-89" clause) — history stays, intent is updated. All hard gates are untouched: D-78 satisfiability, D-88 smoke quotes, D-87 static-asset, D-107 ERD-delta validation, INV-4 surface, staged-test parse+lint+determinism, D-75 red-before-green, the plan gate, and every coder/EM lane.

**Reason:** The three advisories cost ~0.04-0.04s each per freeze and none ever changed a freezing behavior in twelve weeks (measured, not assumed). Each printed a verdict nobody consumed (the D-85 lesson generalized): D-83 fires only in the "same-session" case the CEO drives anyway; D-56's zero-external NOTE restates what the diff already shows; D-89's per-file mass correlated with brief size but never blocked a freeze and duplicated the plan gate's already-harder check. The advisory carve-out in D-95's auto-approval is textually unchanged — this is retirement, not promotion. New selection rule (applies from now on): a candidate freeze-time advisory is admitted only if its blast radius (a subclass defect it would plausibly catch) exceeds its runtime and false-positive costs; a paid advisory that has produced no behavioral change is retired rather than kept to demonstrate diligence.

**Alternatives considered:** (a) Keep the advisories and make them toggle-able — rejected, three more code paths to test for no consumer; (b) only merge D-89's freeze and plan-gate halves into one scored gate — rejected, the plan gate is the only point where rejection happens and is the correct sole consumer; (c) move the rules to README prose so the history keeps the note while the pipeline drops it — rejected, docs still claim a script prints it and a docs-only claim is a lie (Rule 5); (d) apply the same measured-cost discipline to the retained hard gates — explicitly out of scope; gates that change what a violation does are stop-and-ask (Rule 3).

**Do not suggest:** Re-adding any of the retired advisories "as a light diagnostic" — none had a consumer; converting any retired advisory into a hard gate; extending `refreeze.sh` preflight count as a delivery metric; removing a hard gate because an advisory was removed.

---

## D-114 — 2026-08-02 — Frozen oracle is content-scoped, tests/-confined, and Linux-sandbox-only

**Decision:** Every production pytest entry point is explicitly confined to `tests/`. Refreeze classifies a staged test as changed only when it is new or byte-different from the tracked test. Pytest collection and the D-75 red-before-green check execute only through the Linux Podman sandbox; collection may use static AST when pre-implementation imports prevent sandbox collection, but generated tests never execute on macOS. If the red-check sandbox cannot produce a readable report, refreeze halts. D-90's host-execution fallback is retired. Separately, when a task has already consumed its brief-revision allowance, the orchestrator packages a TPM escalation before calling the EM; it does not require and validate a revised brief that it must discard.

**Reason:** Testchat v75 collected 19 archived staging tests outside `tests/`, classified a byte-identical returned suite as 98 changed tests, and spent its final model call producing a schema-valid 2,631-character revised brief after the 2,500-character allowance was already exhausted. The artifact then failed validation before the existing escalation branch could run. These were scope and ordering defects: more machinery produced less useful evidence and added roughly 25 minutes to a run that completed no task.

**Alternatives considered:** Keep bare repository-root pytest and exclude known archive paths (rejected — every new directory reopens collection); compare staged tests by path presence (rejected — whole-suite TPM returns make unchanged behavior look new); retry/compress the over-cap brief (rejected — the revision cannot be consumed); execute generated tests on the Mac when Podman is unavailable (rejected — it contradicts the VM boundary and turns TPM output into host code execution).

**Do not suggest:** Restoring repository-root project pytest; treating a returned-but-identical test as changed; adding a host pytest fallback; consulting for a revised brief after its allowance is exhausted.

## D-123 — 2026-08-01 — Real container builds run on packaging changes and a weekly backstop

> **Superseded 2026-12-01 by D-222:** no CI job builds the sandbox and nothing
> runs on a schedule. The clean image build is verified at first use, when
> `sandbox-run.sh` builds a missing tag at the start of the next pipeline run;
> a broken recipe surfaces there. The record below is historical.

**Decision:** A project-owned `.github/workflows/container-build.yml` performs a pulled, no-cache Docker build when `Containerfile`, `.dockerignore`, `requirements.txt`, or the workflow itself changes; it also runs every Monday and on manual dispatch. After building, it starts the image and asserts that `/work` contains no source, tests, or Git metadata and that the temporary requirements manifest was removed. The blueprint and the actively maintained `testchat` child carry the workflow; other local children remain explicitly deferred because their stack adaptations are project-owned.



> Renumbered from D-112 on 2026-08-07 (ledger alignment): D-112 now designates the delta-mapped verdict decision back-ported from testchat; this container-build entry is D-123.

**Reason:** Static checks prove that the Dockerfile no longer says `COPY .`, but they cannot prove the base image still resolves, browser installation still works, dependencies remain installable, or the finished image has the expected filesystem shape. Building on every source commit would repeatedly pay for the accepted ~1.2 GB browser layer without testing a changed packaging input. Change-scoped plus weekly provides real integration evidence at bounded cost.

**Do not suggest:** Running the expensive clean build on every source-only commit; pushing the validation image to a registry; restoring build cache to make a test named “clean build” faster; treating a successful Dockerfile parse or static grep as equivalent to a completed image build.

## D-113 — 2026-08-01 — Success cleanup recovers its prior spec from durable history

**Decision:** When the runtime task checkpoint is empty after intentional success cleanup—or partial state loss—`scripts/orchestrate.sh` resolves the prior milestone from the newest validated entry in `.pipeline-completions.json` instead of trusting a lone `.pipeline-state/spec_version`. That recovered version drives `SPEC_ADVANCED` before exact-match completions are restored and is retained separately as `delta_baseline_spec` for the entire in-progress milestone, so same-spec retries preserve every intervening delta in D-65 edit scope. Task reset and edit scope share one fail-closed affected-task computation over that range, and every in-process plan revision recomputes and reapplies it before the DAG continues. `completion-ledger.py latest` returns the newest successful spec (or zero for no history), accepts only canonical positive version keys, validates the entire ledger, and makes malformed history halt. A prior version newer than the frozen spec and a missing intervening delta also halt rather than guessing through incomplete history.

> **Amended 2026-08-28 (Vortex v20):** `SWBP_REBUILD_FROM_SCRATCH=1`
> bypasses restoration of prior task completions, but it does not replace the
> last successful spec with the current freeze. The successful-spec baseline
> still defines the milestone's complete delta, test, and instruction range.
> Otherwise a clean rebuild at a doc-only errata freeze can collapse planning
> to an empty newest delta, producing an empty node-id scope and acceptance-free
> B3 tasks even though earlier unfinished freezes contain the work.

> **Amended 2026-12-05 by D-226:** before an app's first success the delta
> baseline is v0 (range v1..frozen), not the current freeze.

**Reason:** D-108 correctly ordered restore before delta invalidation, but D-99's success cleanup deleted the runtime version used to arm that invalidation. The fallback silently set the missing prior version equal to the new frozen version, so `SPEC_ADVANCED=0`; a partial checkpoint could also retain only that version after losing every task marker. A one-file mechanical re-plan can preserve an affected task's exact fingerprint when test content changes under the same node-id; D-108 could then restore it as done and skip the affected-task reset. A first correction that considered only the newest delta still failed when more than one freeze elapsed after success; advancing runtime `spec_version` after the first reset then lost that wider range on retry. Separately recomputing D-65 scope could fail open, while caching it across a later decomposition revision made it stale. The full suite remained a backstop, but legitimate implementation work was misrouted into drift/escalation instead of reaching the coder.

**Alternatives considered:** Persist only `spec_version` inside `.pipeline-state/` after success (rejected — success cleanup must leave no runtime checkpoint that resembles a live run); infer the version from commit subjects (rejected — the tracked ledger is schema-validated and already binds successful specs); require every re-plan to change the task fingerprint (rejected — mechanical one-file planning intentionally carries unchanged briefs and same-node test mappings); rely on the full-suite drift path (rejected — fail-closed is not the same as routing work correctly).

**Do not suggest:** Trusting runtime `spec_version` when the task checkpoint is empty; using current runtime version as the edit-scope baseline after a same-spec retry; defaulting missing runtime version to the current freeze when durable history exists; accepting zero, leading-zero, or malformed ledger versions as history; considering only the newest delta when several freezes elapsed; recomputing edit scope with a fail-open branch or retaining it across a validated plan revision; restoring exact-match completions before determining whether the spec advanced; treating the final suite's eventual red verdict as proof that the task-routing defect is harmless.

## D-111 — 2026-08-01 — Accepted flakes are counted by spec and recur into a TPM escalation

**Decision:** D-77 flake-green occurrences are recorded in tracked `.pipeline-flakes.json` only after the milestone's full-suite success. Each node records its successful spec version and whether it passed one or two isolation attempts; rerunning the same spec replaces rather than increments the event. Before auto-green, the shell projects the new count. At `SWBP_FLAKE_ESCALATION_THRESHOLD` (default 3, positive integer), the suite remains red and the shell creates a recurring-flake TPM bundle directly, bypassing the generic EM drift consult. History is schema-validated, bounded to 50 spec events per node, and malformed history fails closed.

**Reason:** D-77 and D-100 distinguish a one-off carried flake from reproducible drift within one run, but every later run forgot that evidence. The result could be an indefinitely unstable frozen test repeatedly excused as a new one-off. Spec-version counting is durable and idempotent; the threshold converts repeated evidence into the correct owner action. A flaky frozen oracle is a TPM test/spec defect, not an implementation decomposition problem an EM can repair.

**Alternatives considered:** Count every retry (rejected — operator reruns would inflate history); record candidates before milestone success (rejected — failed runs are not accepted flake evidence and would dirty the tree before escalation); quarantine the test (rejected — frozen acceptance cannot silently shrink); send chronic flakes through the EM first (rejected — the shell already has the decisive test-history evidence and the EM cannot edit frozen tests).

**Do not suggest:** Resetting counts at milestone boundaries; counting 0/2 isolation failures as flakes; allowing the threshold event to auto-green and merely writing a warning; letting an agent edit the ledger; using wall-clock timestamps instead of successful spec versions as the identity.

## D-110 — 2026-08-01 — Test-report compatibility exercises the real pytest plugin

**Decision:** The unconditional control-plane selftest job installs `pytest-json-report`. Selftests invoke a real pytest subprocess with that plugin, then feed its generated green and skipped reports through the production `run_tests` parser. Hand-built report shapes remain for adversarial cases, but they are no longer the only compatibility evidence.

**Reason:** Synthetic JSON fixtures can remain green while a plugin upgrade changes field placement, outcome names, or summary structure. The parser decides whether code ships, so its adapter boundary must be tested against the actual producer. A passing report pins the positive path; the real skipped report pins the frozen-oracle rule that only ordinary passes are green.

**Do not suggest:** Replacing adversarial synthetic fixtures entirely (they cheaply cover rare xfail/XPASS and corrupt-report shapes); trusting pytest's process exit alone; installing the plugin only in the application-test job while the skeleton-safe control-plane job runs the compatibility test.

## D-109 — 2026-08-01 — Approval hashes exclude volatile diff timestamps

**Decision:** Every refreeze deletion diff that compares a tracked artifact with `/dev/null` supplies explicit `diff --label` values. The review output still identifies the real path and `/dev/null`, but neither header contains a filesystem timestamp. The existing end-to-end `--diff` then `--approve <hash>` tests remain the mechanical contract.

**Reason:** D-107 added automatic retirement of the prior `ERD-DELTA.md`. Its unified diff used `/dev/null` directly, whose displayed timestamp changes between invocations. The approval token is the SHA-256 of that text, so an unchanged staging tree could produce a different hash seconds later and reject a valid approval. A hash-bound gate must vary only when the reviewed content varies.

**Do not suggest:** Removing the hash binding; retrying until two timestamps happen to match; omitting deletion content from the review diff; normalizing the hash after displaying different bytes to the reviewer.

## D-108 — 2026-07-30 — Successful task completions have a durable, exact-match ledger

> Amended 2026-08-01 by D-113: post-success re-freeze detection recovers the
> prior successful spec from this ledger before restoration and delta reset.

**Decision:** On a full-suite-green run, `scripts/orchestrate.sh` records every completed task in tracked `.pipeline-completions.json` before deleting `.pipeline-state/` and includes the ledger in the `[success]` commit. Each record binds the task id to its full plan-entry fingerprint, output path, and output-file SHA-256. On a later run, the shell may restore `done` markers only into an entirely empty runtime task-state and only when all three values still match; any live/partial checkpoint takes precedence. The ledger's newest successful spec replaces the runtime version erased by success cleanup (D-113); restore then runs before re-freeze invalidation, so the existing delta reset makes affected tasks pending when mapped test content changed without changing the plan entry. `SWBP_REBUILD_FROM_SCRATCH=1` bypasses restoration. The ledger retains the newest 50 successful spec versions and fails closed when malformed.

**Reason:** D-99 fixed the permanent post-success halt by recognizing a covering `[success]` commit, but the success path still erased every `done` marker. The next milestone therefore knew it was safe to run yet forgot which unchanged work had already passed, contradicting D-24 resume economics and forcing needless coder calls. Git ancestry proves that cleanup was legitimate; it cannot prove that a particular current output still matches a particular completed task. The fingerprint-plus-output-hash binding supplies that missing proof without treating runtime counters, logs, retries, or escalations as durable state.

**Alternatives considered:** Preserve all of `.pipeline-state/` after success (rejected — transient counters, locks, logs, and escalation artifacts would masquerade as a live run, and operator cleanup would erase the only record); infer completion from `[task]` commits (rejected — commit subjects do not bind the current plan entry or output bytes); trust only the output hash (rejected — the same bytes can sit under a materially changed brief or test mapping); store status in `tasks/plan.json` (rejected — D-26 keeps procedural state shell-owned and the validator forbids model-authored status).

**Do not suggest:** Restoring a task when either its plan fingerprint or output hash differs; restoring over a non-empty crash checkpoint; moving retry/log/escalation state into the tracked ledger; bypassing delta-driven invalidation because a prior output hash still matches; making a malformed ledger silently authoritative.


**Amendment (2026-12-06, one fingerprint view):** The task loop writes each
`.fp` from `validate-plan.py --task <id> --field fingerprint`. That command
fingerprints the VALIDATED plan, with gate-owned placement applied in memory.
`completion-ledger.py` fingerprinted the raw `tasks/plan.json` instead. When
placement was not written back to disk, they disagreed. everything v24 moved
7 pinned module tests onto T6 in memory only, so `record` died "task T6
fingerprint is missing or stale" after a green verdict. `orchestrate.sh` now
snapshots `validate-plan.py --validated` and passes it to both `restore` and
`record` with `--plan`, so all three read one view. A v24 replay finds no
task whose ledger fingerprint differs from its `.fp`.
## D-107 — 2026-07-28 — Behavioral freezes carry a fresh, checked current-change ERD

**Decision:** Every post-v1 re-freeze that changes tests, retires tests, introduces AC ids, or substantively changes contracts must stage `ERD-DELTA.md`. It has mechanically recognizable sections for changed ACs, superseded ACs, changed files, and test-to-file mapping. `scripts/check-spec-delta.py` rejects missing sections, newly introduced AC ids absent from the delta, and `contracts.changed_files` entries absent from the delta. The EM treats this file as the authoritative current-milestone slice when it explicitly supersedes standing ERD prose. A later non-behavioral freeze that refreshes `ERD.md` without a new delta is the consolidation point: it retires the prior `ERD-DELTA.md` after the completed behavior has entered standing architecture. The EM prompt also states the already-enforced D-64 Playwright final-task rule and the empty-contract-list rule verbatim.

**Reason:** Testchat M32 carried the correct PRD and frozen tests from v67, but the implementation change was absent from the ERD through v70. Each retry gave the EM the same stale engineering source, so actor escalation could not repair the artifact defect. At v71, a second mismatch surfaced: `validate-plan.py` enforced D-64 while the prompt never told the EM the rule. The final implementation was six removed lines and one replacement, both coder tasks passed first try, while most elapsed work was spec and plan repair. The durable fix is a small authoritative delta plus mechanical cross-artifact coverage—not a larger model or another prose reminder.

**Do not suggest:** Making the delta optional on mature projects; retaining an old delta after a docs-only freeze; asking the EM to infer which of conflicting ERD statements is newer; relying on a frontier TPM to remember cross-document propagation without a gate.

## D-106 — 2026-07-28 — Control-plane Python is linted unconditionally

**Decision:** The unconditional `selftest` CI job runs `ruff check --isolated --select E4,E7,E9,F scripts/` before the control-plane pytest suite. The explicit core rule set includes E741 while remaining independent of user configuration and ruff's evolving defaults. All existing E741 ambiguous single-letter variables in `check-test-surface.py` and `validate-plan.py` are renamed rather than suppressed. Application lint remains a separate project-stack step over `src/`.

**Reason:** The pipeline linted TPM-authored tests at refreeze and coder-authored source per task, but never linted the Python validators that enforce both. Four E741 findings were therefore live in control-plane code while CI stayed green. The skeleton-safe selftest job already installs ruff and is the boundary that runs for every blueprint state.

**Do not suggest:** Excluding gate scripts because they are “internal”; suppressing E741 globally to preserve ambiguous names; using an implicit/version-dependent rule set; relying on the project `src/` lint step, which is skipped for an unbootstrapped template.

## D-105 — 2026-07-28 — Onboarding prints the runtime model-variable contract

**Decision:** `bootstrap.sh` and `new-project.sh` teach the exact override names consumed by `llm-call.sh`: `SWBP_EM_MODEL` and `SWBP_CODER_MODEL`. A selftest compares both onboarding surfaces against that spelling and rejects the transposed `SWBP_MODEL_EM`/`SWBP_MODEL_CODER` form.

**Reason:** `models.env` is the primary mapping path, so the stale text did not break correctly configured installations. It did make the documented environment-override path inert: operators following onboarding exported variables the runtime never reads, making A/B seat swaps and temporary overrides appear applied when they were not.

**Do not suggest:** Supporting both spellings indefinitely (one public contract is clearer); changing `llm-call.sh` to the transposed form (README, QUICKSTART, BLUEPRINT, and existing operator configs already use `SWBP_<ROLE>_MODEL`).

## D-104 — 2026-07-28 — One artifact-path policy governs the TPM shuttle and refreeze

**Decision:** `scripts/spec_artifacts.py` is the executable source of truth for allowed frozen-spec staging paths: `PRD.md`, `ERD.md`, optional `ERD-DELTA.md`, `contracts.json`, `REMOVED`, `tests/<...>` (Python tests and their frozen fixtures), and `captures/<...>`, with absolute/traversing paths rejected. `tpm-pack.sh` derives its advertised reply paths and frozen document loop from it; `tpm-unpack.sh` imports it before staging; `refreeze.sh` uses it for tree validation, changed-document enumeration, and manifest generation; agent-mode TPM instructions derive the same description.

**Reason:** The allowlist existed independently in refreeze, pack, and unpack and had already drifted twice—first for `REMOVED`/captures, then for `ERD-DELTA.md`. The second drift made the documented per-delta artifact impossible to round-trip through the supported chat shuttle. A single executable policy makes additions atomic across every boundary.

**Do not suggest:** Reintroducing shell/Python copies “for simplicity”; allowing traversal or unsafe characters beneath `tests/`/`captures/`; narrowing tests to `.py` and thereby blocking frozen fixture files; documenting a path that the executable policy does not accept.

## D-103 — 2026-07-28 — Frozen acceptance requires ordinary passed outcomes

**Decision:** `run_tests` treats a test as green only when its outcome is `passed` and it carries no `wasxfail` metadata. `skipped`, `xfailed`, `xpassed`, error/failure, and passed-with-xfail-metadata outcomes all remain red and retain their real node IDs for task ownership, D-77 triage, and escalation evidence.

**Reason:** Pytest exits successfully for skipped and expected-failure tests, and the JSON parser previously looked only for `failed`/`error`. A frozen suite could therefore report success while exercising no acceptance behavior. Frozen tests are the oracle; “did not run” and “failure was expected” are not equivalent to “behavior passed.”

**Do not suggest:** Allowing skip/xfail globally because pytest considers them successful; rewriting node IDs with outcome suffixes (breaks plan ownership lookup); treating XPASS as ordinary pass while the xfail marker still hides a stale expectation.

## D-102 — 2026-07-28 — Sandbox images copy dependency manifests, never the project tree

**Decision:** The default Python `Containerfile` copies only `requirements.txt` into the build and installs from it. It never uses `COPY .`. `.dockerignore` also excludes all `.env*` files, pipeline/EM state, caches, TPM scratch, and dependency trees as defense in depth. `.dockerignore` joins the project-owned control-plane manifest beside `Containerfile`.

**Reason:** Docker/Podman layers are immutable. Copying the whole build context and deleting it in a later `RUN` leaves source, local secret variants, captures, and runtime transcripts recoverable from the earlier layer. None of those artifacts is needed to construct the sandbox—the repository is mounted read-only at runtime.

**Do not suggest:** Restoring `COPY .` followed by cleanup (layer history preserves the bytes); putting application source in the sandbox image for convenience (the runtime bind mount is the source of truth); assuming `.gitignore` limits the container build context.

## D-101 — 2026-07-28 — Template removals are hashed and applied atomically

**Decision:** `update-template.sh` treats files present in the child's old `.manifest-template` but absent from the target manifest as first-class update changes. Their deletion diffs contribute to `DIFF-SHA`, appear in dry-run/review output, apply even when there are no content changes, are removed after the old updater finishes its integrity check, and are staged in the same `[template-update ...]` commit. Removal paths are rejected if absolute or traversing.

**Reason:** Reporting removals for manual cleanup while advancing `.template-version` and installing the new manifest left retired hooks, workflows, and scripts active but unpinned; drift detection then reported the child current. Deferring physical deletion until after the transition check lets the old updater safely retire itself or support scripts without losing the machinery needed to finish the update.

**Do not suggest:** Advancing the template ref while leaving removals manual; hashing only added/modified content; deleting paths directly from an unvalidated manifest entry.

## D-100 — 2026-07-28 — D-77 flake-green requires one isolated pass per failing node

**Decision:** Plan-unmapped full-suite failures remain candidates for D-77 flake triage, but mapping absence alone no longer converts red to green. Each failing node runs twice in isolation; every node must pass at least once before the suite can be classified flake-green. A node that reproduces 0/2, or whose isolation runs cannot execute within the run budget, keeps the original full-suite failure red and follows the existing SPEC DRIFT path. Two isolated passes are not required.

**Reason:** A carried-forward test can fail because a delta transitively broke carried behavior. The prior rule treated the absence of a plan mapping as proof of flakiness even when the same failure reproduced twice, allowing a knowingly red frozen suite to land `[success]`. Requiring one isolated pass adds a mechanical flake signal while preserving D-77's original evidence that real timing flakes can reproduce under host load and should not need a deterministic 2/2.

**Alternatives considered:** Keep mapping as the sole discriminator (rejected — it proves ownership, not cause); require 2/2 isolated passes (rejected by the original AC-42 incident — too strict under load); remove D-77 and require every carried failure to refreeze (rejected — restores the repeated manual-bypass failure D-77 was created to remove).

**Do not suggest:** Auto-greening a 0/2 reproducing failure because it is unmapped; treating a budget-skipped isolation run as positive evidence; demanding 2/2 passes without new evidence that host load no longer makes that threshold brittle.

## D-99 — 2026-07-28 — Empty task state is legitimate only after a covering success

> Amended 2026-07-30 by D-108: a covering success now permits an exact-match
> restore from `.pipeline-completions.json` rather than always starting with
> every task pending. Mid-milestone loss detection is unchanged.

**Decision:** The lost-state preflight compares git history before halting on an empty `.pipeline-state/tasks/`. If the newest `[task ...]` commit is an ancestor of the newest `[success]` commit, the empty state is the orchestrator's intentional post-success cleanup and the next run may proceed (with D-108 exact-match restoration where available). If a task is newer than the last success, state was lost mid-milestone and the fail-closed halt remains. An intentional full rebuild uses the explicit `SWBP_REBUILD_FROM_SCRATCH=1` override.

**Reason:** The success path has always removed `.pipeline-state/`, but the new lost-state guard treated every prior task commit as unfinished work. After the first successful run it therefore bricked every subsequent run, and its suggested recovery—deleting the already-empty directory—could never alter the verdict. Commit ancestry distinguishes the two states mechanically without weakening mid-milestone loss detection.

**Do not suggest:** Removing the loss guard; treating any historical success as sufficient when a newer task exists; restoring the ineffective “delete `.pipeline-state`” escape.

## D-98 — 2026-07-28 — Every test verdict requires a fresh JSON report

**Decision:** `run_tests` deletes `.cache/test-report.json` immediately before every sandboxed pytest invocation. A sandbox launch, image-build, or timeout failure that produces no new report reaches the existing `NO_REPORT`/no-verdict path; it can never consume the preceding invocation's JSON.

**Reason:** The sandbox command deliberately suppresses its raw exit status because pytest exit 1 is an ordinary test failure whose structured report must be parsed. Without first invalidating the old report, that suppression let an infrastructure failure replay a stale green result and mark a task—or the final frozen suite—successful.

**Do not suggest:** Failing on every nonzero pytest process exit (exit 1 is the expected failing-test path); retaining reports between invocations for convenience; using report modification time as a substitute for deleting the stale verdict before launch.
## D-97 — 2026-07-27 — Housekeeping is operator-invoked: `status.sh` (read-only report) + `teardown.sh` (explicit reclamation)

**Decision:** Two new template-owned scripts serve the "what's resident?" and "give it back" questions the pipeline had no answer for. `scripts/status.sh` reports (never writes): Lima `dev-vm` state + uptime + memory + VM disk; TCP-probe of the three LLM-server ports `llm-call.sh` knows about (LM Studio 1234, mtplx 8001, mlx-serve 11234) — bare `nc -z`, no `/v1/models` hit that would trigger a cold model load; running + stopped podman containers inside the VM; sizes of `.pipeline-state/`, `.em-archive/`, `.cache/`, and `__pycache__/` under `tests/` and `src/`; repo disk free. Every failure to reach a component (limactl missing, VM stopped, port closed) reports and moves on — status is informational, exit 0 unless a command itself errors. `scripts/teardown.sh` performs the reclamations, one per flag, never called by `orchestrate.sh`. Flags compose: `--containers` (podman prune inside VM), `--state` (rm `.pipeline-state/`), `--caches` (`__pycache__`/`.pytest_cache` under tests/src), `--lm-studio` (`lms server stop`, falling back to `pkill -f 'LM Studio'`), `--lima` (`limactl stop dev-vm` — opt-in, NOT in `--all`), `--em-archive` (opt-in, NOT in `--all` — default KEEP because the corpus feeds the M28 diagnosis A/B), `--all` (containers + state + caches + lm-studio). Every action prints the exact command it will run before running it; `--dry-run` runs the whole plan with no side effects; bare `teardown.sh` prints help and exits 0. Both scripts are template-owned (`.manifest-template`) so `update-template.sh` (D-96) propagates them to every child.

**Reason:** The pipeline's persistent-VM design (D-55) and warm-model economics (D-72; ~120s cold load) mean auto-teardown after every run is *wrong* — it would burn real seconds every run for no gain. But without any reclamation tool the CEO had no visibility into resource state and no protocol to say "wrap up now" at the end of the day. The right split is operator-controlled reclamation with a read-only reporter alongside: the reporter is safe to run any time; the reclaimer is safe only when the operator has decided the tradeoff. Two decisions inside the design encode this: (a) `teardown.sh` never runs in `orchestrate.sh` pre- or post-flight (would silently start eating warm state), and (b) `--lima` and `--em-archive` are opt-in outside of `--all` (the two flags with the highest cost-to-reverse or destroyed-signal). CEO's stated concern was "sometimes Lima VMs are left running or processes are left running" — status.sh answers "are they?" honestly; teardown.sh answers "reclaim which of these?" precisely; neither answers "and do it silently on my behalf," because the operator's judgment is the point of the tool.

**Alternatives considered:** (a) Auto-teardown in `orchestrate.sh` post-flight — rejected on the D-55/D-72 economics above; the persistent VM and warm models are not leaks. (b) Fold status + teardown into one script with a `--report` flag — rejected; a reporter running arbitrarily during a shared session is fundamentally different from a reclaimer, and merging them raises the "did I get the flags right?" cost on the read-only path. (c) Have status.sh also probe `/v1/models` on each LLM port to prove liveness — rejected; some servers load a model on that hit, and a status report that changes system state is exactly the opposite of what a status report is for. (d) Live under `~/.config/sw-dev-blueprint/` instead of the template — rejected; children carry their own `.pipeline-state/`/`.em-archive/`, and the operator invokes these from wherever they are in the fleet — per-child locality wins. (e) Default `--all` to include `--lima` and `--em-archive` for "one command frees everything" — rejected; `--all` should be safe to type without regret, and both those flags have consequences (cold Lima boot; destroyed diagnosis-brief corpus) an operator should opt into by name.

**Do not suggest:** Auto-invoking `teardown.sh` from any script the pipeline runs (breaks the persistent-VM design; makes cold-start costs invisible until they hit); adding `--force` variants of individual flags "for CI" (there is no CI path that legitimately reclaims host state — CI runs in ephemeral runners); default-including `--em-archive` in `--all` (destroys signal the M28 open item explicitly needs); coupling status.sh output to the pipeline exit code (a stopped VM is not a defect, and the exit-code coupling would break scripts that just want the report).

## D-96 — 2026-07-27 — `update-template.sh` auto-proceeds by default; y/N retired to --interactive

**Decision:** `scripts/update-template.sh` defaults to auto: after resolving the clone/ref, reading the template's `.manifest-template@target`, and computing the aggregate diff + `DIFF-SHA`, the pull applies without a terminal prompt when there is something to change. Prints `auto-approved (D-96): DIFF-SHA <hash> — applying` as the audit line. The three explicit paths are unchanged in behavior: `--dry-run` (print + exit), `--review` (adversarial-reviewer bundle for a second model), `--approve <sha>` (D-61 hash-bound apply). New `--interactive` flag preserves the pre-D-96 y/N for the rare eyeball case and still requires a terminal. The docstring's approval-screen framing and the runtime message that told the CEO "your y/N is an authorization" are rewritten to name D-96 and point at `--review` / `--interactive`. Two selftests: auto proceeds without a tty on a fixture with a real diff and lands a `[template-update ...]` commit; `--interactive` without a tty errors with a message pointing back to D-96 / D-61 / --review.

**Reason:** The doc itself had already conceded that this y/N was not a code review — line 36 of the script read *"the CEO's y/N is an AUTHORIZATION that the control plane changed with a human aware — not a code review. Correctness is carried by the template's selftests and the next run's gates."* An authorization with no defect-catching role is precisely what the CEO's rubber-stamp complaint targets. The material verdicts are (a) the template's selftests, which turned green *before* the template committed the change upstream, and (b) `phase-gate.sh manifest HEAD` post-apply, which still fails closed on integrity mismatch. The middle keystroke was ceremony. Same argument as D-95, one layer over — and per that decision's rejected alternative (d), this was the deferred symmetric cut, now taken. Escape hatches preserved (`--dry-run`, `--review`, `--approve <sha>`, `--interactive`) so an operator who wants human authorization on a specific pull still has an explicit flag for it.

**Alternatives considered:** (a) Keep the y/N because "template updates change the pipeline's rules" — rejected; every rule change already happened in the blueprint under its own gates (including D-95), and pulling a rule change into a child adds no new decision the human can meaningfully act on in the ~2 seconds a rubber-stamp actually takes. If an operator wants to consider whether to pull *now* or later, they can `--dry-run` and choose not to apply; if they want a second read, `--review` produces the adversarial bundle. (b) Cut `--interactive` too because "auto is enough" — rejected; the escape hatch costs nothing and preserves the operator's ability to pause on a specific pull without inventing a new flag later. (c) Fold refreeze and update-template into one gate — rejected here as it was under D-34: the tools share a pattern but not their approval semantics (refreeze approves *new* spec authored by the TPM; update-template pulls *already-approved* template state — asymmetric enough that a common engine would over-generalize).

**Do not suggest:** Reinstating y/N as the default because "a human should authorize each pull" (the human already authorized the change upstream in the blueprint under D-95; a second keystroke here adds no signal); removing `--interactive` (the escape hatch is the point); auto-proceeding on a `phase-gate.sh manifest HEAD` failure "since the operator will review the output anyway" (the post-apply integrity check is fail-closed by design — never soften it); adding a size threshold that flips to interactive on "big" diffs (arbitrary and either false-positives on legitimate large syncs or false-negatives on nasty small ones — the same rejection as D-95 alt (c)).

## D-95 — 2026-07-27 — Refreeze auto-proceeds on preflight-green; y/N retired to opt-in

**Decision:** `scripts/refreeze.sh` defaults to `auto` mode: every mechanical preflight runs unchanged (D-56 externals, D-78 satisfiability, D-87 static-asset reachability, D-88 smoke-check quotes, D-89 ERD prose mass, INV-4 test surface, staged-test parse+lint+determinism); when they are all green the freeze applies without a terminal prompt, printing `auto-approved (D-95): all mechanical preflights green; DIFF-SHA <hash>` as the audit line. Any preflight failure still `die`s with the specific finding as before. The three explicit paths are unchanged in behavior: `--diff` computes+prints+exits, `--approve <sha>` (D-42) is the hash-bound conductor path gated by the conductor's own ask-prompt, `--interactive` (new flag) preserves the pre-D-95 y/N for the rare "eyeball this one" case and still requires a terminal. Docs updated (BLUEPRINT.md, README.md, CLAUDE.md, docs/ESCALATION.md, docs/TPM-ROLE.md, docs/CEO-PLAYBOOK.md) so the loop diagrams and role descriptions match what the script now does. Selftests: auto proceeds without a terminal on a green fixture; auto still `die`s when a preflight rejects (D-78 satisfiability failure exercised); the `auto-approved (D-95)` audit line is printed. Fixture repos exercise the FULL apply path (`git commit "[refreeze vN]"` completes).

**Reason:** The y/N approval was ceremonial once every material check already ran. The mechanical preflights (D-78/D-87/D-88/D-89/INV-4/D-56) hold the artifact accountable to properties a human cannot re-derive from a diff. What the y/N theoretically caught — "the TPM spec drifted from my intent" — the CEO could not judge in the seconds a rubber-stamp actually takes: a 62KB re-touched ERD turned the gate into performance for five straight testchat refreezes (v60–v64), and the CEO delegated freeze approval to the model on 2026-07-27 as an interim response. The right places to catch intent drift are upstream (TPM authoring against a brief) and downstream (D-44 milestone acceptance against the running app) — not a keystroke after the machine has already decided. This brings the code into line with the delegation the doctrine already made, and generalizes the D-85 lesson (a verdict nobody consumes is not a gate): a *material* verdict was already produced; the ceremonial re-verdict was noise. Escalation paths that DO summon the CEO — --diff for pre-review, --approve <sha> for D-42 explicit apply, --interactive for opt-in — remain, so "if you have to ask, ask" is preserved as an explicit invocation, not a per-freeze default.

**Alternatives considered:** (a) Keep y/N but require a typed short reason on approval — rejected; the reason field would decay to "ok" within days and the ceremony persists. (b) Promote every advisory (D-56 zero-externals NOTE, D-80 debt sweep WARNING, D-83 fresh-freeze note) to a hard-fail before allowing auto-proceed — rejected; each of those advisories exists precisely because the machine *cannot* decide (a zero-externals spec is legitimate when a feature has no third-party surface), and promoting them makes the pipeline brittle without adding signal. The advisories still print above the audit line where a conductor can react. (c) Auto only when the diff is "small" — rejected; a size threshold is arbitrary and either false-positives on legitimate large freezes or false-negatives on a nasty one-line change, and the gates don't care about diff size. (d) Cut `update-template.sh`'s parallel y/N in the same change — deferred; the CEO's directive was scoped to refreeze, and update-template's approval semantics deserve their own consideration (D-61 already binds it with `--approve <SHA>` for scripted callers; the interactive path is invoked less often).

**Do not suggest:** Reinstating y/N as the default because "a human should approve every freeze" (the human already delegated it, and the material approval is the preflight suite passing — a keystroke after the fact adds no signal); removing --interactive because "auto is enough" (the escape hatch is the price of the default; it costs nothing and preserves the CEO's ability to inspect); auto-proceeding on preflight failure "since the operator will review the output anyway" (a preflight `die` is exactly the halt shape the escalation ladder expects — never soften it); moving the auto behavior to a separate `--auto` flag (that would make the pre-D-95 y/N the default again by omission — the CEO's ask was to remove the default ceremony, not add a flag to skip it).

## D-94 — 2026-07-27 — ERD split: optional per-milestone doc alongside the standing ERD

**Decision:** `refreeze.sh` accepts an optional `ERD-DELTA.md` staging artifact alongside `PRD.md`/`ERD.md`/`contracts.json`. When present it installs to `scripts/.approved/ERD-DELTA.md`, pins into the same `frozen-manifest` under the same freeze, and reaches the EM as combined context via `build_context` (which silently skips missing paths — no prompt-shape change for children that don't stage it). The initial v1 freeze does NOT require it. `refreeze.sh` concatenates `ERD.md` + `ERD-DELTA.md` before running D-89's per-file ERD-mass advisory so moving prose between the two docs cannot silence the signal. `.opencode/prompts/em.md` tells the EM to treat the two as one combined spec when both are present; `docs/TPM-ROLE.md` documents the intent — standing ERD holds architecture/inventory/conventions and changes rarely; ERD-DELTA holds this milestone's ACs/mapping/inventory changes — with an opportunistic adoption threshold roughly where the diff stops being reviewable at a glance. Three selftests pin accept-and-manifest, whitelist-still-rejects-stray-filenames, and the no-delta-doc backward-compat path.

**Reason:** Testchat let five straight refreezes (v60–v64) through a rubber-stamped y/N because the 62 KB re-touched ERD made the diff un-reviewable at approval — the one human gate degraded to noise. A feature-sized per-delta diff makes approval actually possible. Splitting cuts EM prompt size too (order-of-magnitude on revisions carrying the full spec), but the freeze-gate integrity is the load-bearing win: a gate nobody can read is not a gate (the D-85 lesson generalized).

**Do not suggest:** Making ERD-DELTA.md mandatory (backward compat is deliberate — children adopt at their next spec cut); adding a separate ERD-VERSION or explicit "authored against v<N>" stamp mechanism (both docs are pinned under one manifest hash — that IS the stamp; the CEO can layer this on if drift shows up in practice); moving ERD-DELTA.md content to a wholly separate directory (path locality inside `scripts/.approved/` keeps the freeze artifact set discoverable, and the frozen-manifest already treats every file under that path as one bundle).

## D-93 — 2026-07-27 — Trivial one-file re-plans construct mechanically, no EM call

**Decision:** `validate-plan.py --subtree-scope` now emits a `trivial_construct` flag — true iff the delta re-plans exactly one existing file, adds no new inventory files, and carries no contract changes across ANY delta in the range (skip-behind restart is honored, not just the last delta). When the flag is set, `ensure_plan` calls `validate-plan.py --construct-one-file` (new mode) which reuses the prior task's brief, contracts and depends_on verbatim and refreshes only `tests` to `scope.map_nodeids`; the output goes through `--merge-subtree` exactly as an EM subtree reply would. The full `validate()` gate then judges the merged artifact unchanged. The path consumes no plan-revision budget. On mechanical-construction rejection (a mismatch the scope check missed, e.g. keep-id absent from the prior plan), ensure_plan falls through to the EM subtree branch — no silent degradation. New files stay EM-only because contract-id selection is a semantic call the shell cannot make.

**Reason:** For the trivial one-file re-plan case, no judgment survives for the EM to add: the carried brief still describes what the file does, the D-59 coder receives the file's current content anyway, and only the mapped node-ids change. The safeguard against a stale brief is the same one that guards every other path — mapped tests go red and the escalation ladder (D-70) summons the EM at its consult rung, where its judgment is real. The honest argument is the D-91 argument one level down: bijection/coverage/DAG/D-64 closure are properties of the artifact, not of who authored which part.

**Do not suggest:** Enabling trivial construction across contract changes (a changed contract may make the carried brief wrong, and Cut 1's delta-only rule cannot save the case where the brief describes the removed behavior); enabling it for one-new-file cases without EM (contract-id selection is judgment); repairing scope/merge rejections in the mechanical path (falling through to the EM is the escalation the scope check exists to trigger); reusing a mechanically-constructed task across multiple future re-freezes as if it were EM-vetted (each re-freeze evaluates trivial_construct fresh from the current delta range).

## D-92 — 2026-07-27 — Briefs for existing files are delta-only

**Decision:** The EM role prompt (`.opencode/prompts/em.md`) and both EM plan-emission prompt strings in `scripts/orchestrate.sh` (the full-plan branch and the D-91 subtree branch) carry an identical rule: a brief for an EXISTING file describes ONLY the change from current behavior; a brief for a NEW file describes the whole file (target under 150 lines). The rule is bare — no compensating "change nothing else" line, because negative-constraint framing is exactly what Rule 8 forbids for local coders.

**Reason:** D-59 already makes the coder's OUTPUT delta-only (anchored SEARCH/REPLACE for existing files — carried behavior is structurally untouched). Restating that behavior in the brief protected nothing and invited D-65-class stray edits to regions the task didn't own; it also drove briefs across the plan-gate `MAX_BRIEF_CHARS` cap for reasons that had nothing to do with new work (the v64 collision class). This makes the input side match what the output side already was.

**Do not suggest:** Adding a "do not modify anything else" clause to compensate — that reintroduces negative-constraint framing local coders reliably ignore; the anchored-edit machinery is the mechanism, not the brief text. Removing the rule from either the full or subtree branch — both must carry it to prevent drift when the EM's context differs across branches.

## D-91 — 2026-07-27 — Subtree re-plan: on a re-freeze the EM emits only what the delta invalidated

**Decision:** `ensure_plan` no longer asks the EM to re-emit the whole plan after a re-freeze. `plan_subtree_prepare` detects a prior plan whose `erd_version` lags the frozen VERSION, collects every intermediate `DELTA-v*.json`, and calls `validate-plan.py --subtree-scope` (new mode): prior-plan tasks hit by the deltas (mapped-test / contract / declared-file intersection, plus transitive dependents — the same closure as `--affected`, loaded leniently because the prior plan rightly fails current-spec validation), new inventory files, and the node-ids needing a home. The EM call carries the full ERD/contracts but only a compact carried summary (id/file/depends_on — briefs stay home) and must emit tasks ONLY for the scoped files, reusing each re-planned file's prior id. `--merge-subtree` (new mode) recombines: carried tasks verbatim (stale mappings defensively stripped), subtree tasks appended, versions stamped by the shell. The merged artifact then faces the EXISTING full `validate()` gate unchanged — bijection, exactly-once mapping, DAG, D-64 closure are properties of the artifact, not of who authored which part. Id discipline is rejected, never repaired: a wrong keep-id or a colliding new-file id is validator feedback for the EM's revision — silent renumbering would make `depends_on` references ambiguous. Fallbacks, all loud (Rule 4): greenfield, malformed prior plans, inventory removals, missing intermediate deltas, and mappings no subtree task can absorb refuse at scope time → full emission; the first rejected merge abandons subtree mode and the next revision is a full-plan emission within the same plan-revision budget (amended 2026-08-14; the original "two rejected merges" promise was unreachable at the default budget because revision count and subtree attempts increment in lockstep — the cap fired before the branch ever could). A delta that invalidates nothing merges mechanically with ZERO EM calls and no budget spend. Twelve selftests, including two end-to-end `ensure_plan` drives.

**Reason:** Plan emission was the pipeline's largest fixed cost and it scaled with inventory, not delta: testchat M31 measured 282s = 68% of a 413s run re-emitting a 19,572-char plan for a 3-task delta, and a revision carrying the full prior plan (~34k tokens) overflowed the mtplx 32768 window — a seat-choice constraint unrelated to model quality. A subtree revision fits easily. This is the D-59 insight applied to planning: never ask a model to reproduce content it is not changing.

**Do not suggest:** Having the EM re-emit carried tasks "for context consistency" (the merge is the consistency mechanism); repairing wrong subtree ids in the merge (ambiguity is worse than a revision cycle); weakening the merged plan's validation because "the parts were already validated" (the merged artifact is the only thing the gate ever certifies); enabling subtree mode across inventory removals without a design pass on dependent-brief invalidation.

## D-90 — 2026-07-27 — Freeze-time verification falls back to the host when the sandbox is unreachable (superseded by D-114)

**Decision:** Both mechanical test steps in `refreeze.sh` gain a host-interpreter fallback, and both print which path ran. (1) Node-id collection: sandbox pytest `--collect-only` first (canonical env); if it yields fewer ids than the AST floor, host `python3 -m pytest --collect-only` (PYTHONPATH=.); AST wins only when BOTH fall short, and the message names both failed attempts. (2) The D-75 red-check: sandbox run first; if its report is unreadable, the delta runs on the host with `--junitxml` (pytest core — no plugin a host can be missing; `pytest-json-report` stays sandbox-only) and INCONCLUSIVE now requires both paths to have failed. Companion doc rule (TESTING.md): each task's mapped tests run per task and ONE full-suite run closes the milestone (D-28); the freeze verifies only the delta — a freeze-time full-suite run is catch-up only, for freezes where `src/` changed outside the pipeline.

**Reason:** Refreezes run where TPM operators run them — on the macOS host, where the podman sandbox lives only inside the dev VM. testchat v64 AND v65 silently froze AST-shaped, suffix-less node-id sets (no parametrized expansion, no Playwright `[chromium]`), and the v65 red-check — the freeze's only mechanical test check — degraded to an advisory INCONCLUSIVE at the exact freeze it existed for. A verdict nobody can obtain is not a gate (the D-85 lesson, one layer down).

**Do not suggest:** Making the host the primary path (the sandbox is the canonical environment; the host is the fallback that keeps the check alive); requiring `pytest-json-report` on hosts (junitxml is the zero-dependency form); treating a host-red-check pass as equivalent to a sandbox pass for anything beyond D-75's warn-only purpose (the M29 root-vs-unprivileged lesson stands).

## D-89 — 2026-07-27 — Per-file ERD prose mass: freeze-time advisory + plan-gate hint

**Decision:** Two-half, both driven off the same heuristic. (1) `validate-plan.py --erd-mass ERD CONTRACTS` (new mode) prints an advisory for each inventory file whose ERD prose section exceeds `ERD_MASS_ADVISORY_THRESHOLD = 2000` chars. `refreeze.sh` calls it after the D-78/D-87/D-88 preflight, before the human approval prompt, on the staged ERD when present (falling back to the frozen one). Advisory-only: exit 0 regardless, `--diff` still reaches DIFF-SHA. (2) `validate()`'s plan-gate `MAX_BRIEF_CHARS` overflow message now names the offending file's ERD prose mass — the same heuristic — so a future TPM reading the halt sees "the spec section is 2900 chars, threshold 2000" rather than only "the EM wrote 2697 chars," routing the restage to spec sizing rather than another actor swap. Eight selftests pin both halves and each boundary (oversize flag, under-threshold silence, heading-cap for last-file inflation, unmentioned file no-signal, table-format recognition, missing ERD tolerated, plan-gate hint present, refreeze wire).

**Found by:** testchat M31 v64 (2026-07-26). The ERD concentrated 12 behavioral items on `src/static/app.js`. The EM's brief transcribed to 2697 chars against `MAX_BRIEF_CHARS = 2500` — 197 chars over. `validate-plan.py`'s plan-gate fired **after** two EM plan calls (~250–280s each on the 4-bit seat, 68% of run wall clock), so ~10 minutes to learn what the ERD already implied at freeze time. Retry could never succeed: the overshoot was structural (spec mass per file), not model variance. The v65 recut confirmed the fix by doing exactly what D-60 legislates — one concern per brief, splitting the feature into its own file.

**Heuristic:** The ERD is prose, not a schema; a per-file mass measure is inherently approximate. For each inventory file f: find the first line-anchored mention (possibly after a bullet `-*+`, a numbered `1.`, a heading `#`, a table `|`, and/or bold/backtick wrapping); order by position; f's section spans from that position to the earlier of the next file's first mention or the next `#`-heading. Files with no line-anchored mention yield no measurement — no signal, no advisory. Cross-checked against three real specs: testchat v65 (7/16 files matched, top section 1266 chars, no false-positive advisories), sparkv3 v1 (5/5 matched via `|`-table row, top 513), wordcount v1 (3/3, top 191). No live spec is flagged; the M31 v64 shape would be.

**Reason:** the plan-gate cap is a hard backstop but a late one — it fires after the whole plan is generated, and re-planning the same oversized spec with a different seat produces the same overshoot. The signal it detects (spec mass concentrated on one file) is derivable from the ERD alone, so the cost of learning it can be traded from "two EM plan calls" down to "one grep at freeze." The correlation between ERD prose mass and brief length is heuristic — some prose is nested detail the EM will summarize, some is oracle text the EM must transcribe verbatim — so this is an *advisory*, not a gate: an authored spec must not be blocked by an approximation. The paired plan-gate hint is what makes the whole loop close: when the backstop does fire, the TPM sees the *upstream* number that made it fire, and the restage is aimed at the actual cause.

**Alternatives considered:** (a) Hard-block above the threshold — rejected explicitly by the handoff and matches D-20/Rule 9 posture: an approximation cannot license a block, and a false-positive here forces a spec author to distort valid ERD prose to appease a heuristic. (b) Structured `contracts.behavioral_ac_count` per file — rejected, changes the TPM authoring contract for a signal the source already carries; the mechanical count of ACs would also decouple from the human-authored prose the EM actually reads. (c) Splitting the ERD into per-file files at freeze time — rejected, `ERD.md` is one document by CEO practice and mechanical fragmentation would fight the reader (the same reason D-84 kept `project-trail/` flat). (d) Fixing the plan-gate message alone without the freeze-time advisory — rejected, the whole cost of the M31 v64 arc was the 10 minutes between the freeze and the plan gate; only a check that runs *before* the EM removes that cost. (e) Blocking only on egregious multiples of the threshold — rejected, either advisory or blocking cleanly; a "sometimes hard" gate is the exact behaviour trains bypass into.

**Do not suggest:** promoting to fail-closed on evidence of a single false negative (the plan gate remains the hard backstop; the advisory's job is early warning, not correctness); tuning the threshold below 2000 without checking every live child's ERD first (the calibration ceiling is what preserves fail-open on legitimate specs — a lower cap would false-positive on wordcount- and testchat-shaped specs today); adding regex support for filenames the ERD wraps in prose punctuation the heuristic doesn't recognise ("we can catch a few more cases" — silent overreach into false positives is exactly what the "no signal, no advisory" boundary rejects); moving the advisory to plan-time ("the EM sees it too") — the point is to fire *before* the EM burns wall clock on a spec the ERD had already flagged.

---

## D-88 — 2026-07-27 — Quote-brittle smoke_check patterns fail the freeze-time preflight

**Decision:** `validate-plan.py --spec-preflight` now also proves that every **new or changed** entry in `contracts.smoke_checks` naming a grep-family invocation carries a pattern that will accept either quote character in the source. For each such entry: parse the command with `shlex`, walk flags to extract the pattern (`-e PATTERN` or first positional), and reject if any literal `'`/`"` appears outside a bracket expression, or inside a bracket expression that does not contain BOTH quote types. `grep -F`/`fgrep` with any literal quote is rejected wholesale (character classes are a regex construct and cannot express the fix). Compound commands, shell substitutions, and non-grep invocations carry no signal for this gate — fail open, exactly as D-78 does for a new route family. The failure names the entry, prints a quote-agnostic rewrite of the exact pattern, and directs the author to `grep -qE` when `-E`/`-P` is not already set. Nine selftests pin the v61 reproduction and each boundary (both quote directions, single-quote-only bracket, no-quotes, fixed-string mode, carried-forward grandfather clause, non-grep, and compound-command bail).

**Found by:** testchat M31 v61 (2026-07-26). The frozen contract carried `grep -q '\[data-active="true"\]' src/static/current-chat.css`. The coder wrote CSS with `[data-active='true']` — byte-different, semantically identical (HTML/CSS attribute selectors take either quote). The spec's own oracle rejected a file that satisfied the spec: 4 coder strikes + 2 EM diagnosis calls (~62s) + an escalation halt — all against correct code. The ladder cannot recover from an oracle authored above the EM tier; the only place this class can be caught is the spec, before it is frozen.

**Reason:** D-78 and D-87 prove *reachability* of surfaces the spec commits to; D-88 proves *robustness* of the oracles the spec ships. Grep is a byte matcher and the TPM is a natural-language reasoner — the gap between "the file has this attribute" and "the file contains this byte sequence" is exactly where v61 lived, and the checkable class is finite: literal-quote characters in patterns whose source-language has a semantic equivalent using the other quote. The check is deliberately narrow (only grep-family, only literal quotes, only new/changed entries) — that narrowness is what makes it safe to fail closed. A carried-forward brittle pattern is grandfathered; the whole point is that the next spec revision cannot introduce this class.

**Alternatives considered:** (a) Advisory warning instead of fail-closed — rejected for the same reason D-87 rejected it: a warning in a long freeze transcript is not consumed, and the M31 cost was steep enough (4 strikes + escalation, halted below the tier that could diagnose it) to justify the stricter variant the handoff explicitly named as defensible. (b) Proving the pattern will match the eventual implementation — rejected, unknowable at freeze time; only the *robustness class* of the pattern is checkable, and that is exactly what failed. (c) Checking every quote character regardless of position — rejected, a pattern like `\bfoo\b` in a language where `\b` means "word boundary" carries a quote in some source languages but the smoke_check does not; the boundary is quotes in the source language, not quotes in the pattern language. The bracket-class-with-both-quotes rule is the tightest form that captures the fix. (d) Extending to all matcher tools (`awk`, `sed`, `python -c 're.search(...)'`) — rejected, out of scope for the M31 evidence and each carries its own quoting semantics that would need separate treatment; the check speaks only about patterns it can confidently read. (e) Re-checking carried-forward entries — rejected, would retroactively fail every child whose already-approved smoke_checks were authored before this gate existed, breaking freezes over historical spec.

**Do not suggest:** relaxing the fixed-string (`-F`) branch ("the user picked -F on purpose" — the pattern IS the oracle, and a fixed-string oracle with a literal quote is the exact defect this gate exists to catch); adding `awk`/`sed` to the grep family without a matching literal-quote semantics analysis (the family list is the check's scope, not a stylistic preference); demoting to advisory once "we haven't seen a false positive in N freezes" (the M31 arc is exactly the kind of intermittent evidence a warning would consume without acting on); treating the presence of `-E` as sufficient without checking the pattern (`-E` enables the fix but does not compel it — a brittle regex is brittle in every mode).

---

## D-87 — 2026-07-27 — Static-asset reachability joins the freeze-time preflight

**Decision:** `validate-plan.py --spec-preflight` now also proves that every **new** non-`.py` file added to `contracts.files` can be referenced. For each such file not already on disk: if any file under the build lane already contains its basename, it is satisfiable. Otherwise the check finds the files that reference same-suffix assets today — the hosts that would have to carry the new reference — and fails closed when none of them is an editable `contracts.files` member, naming the host in the error. No host references that asset type at all → no signal, fail open, exactly as D-78 does for a brand-new route family. Six selftests pin the v62 reproduction and each boundary.

**Found by:** testchat M31 v62 (2026-07-26). The spec added `src/static/current-chat.css` to the inventory. The only `<link>` in the project lives in `src/static/index.html`, which the delta could not reach, and `src/static/style.css` was in `no_edit_files`. The coder would have written a correct stylesheet that nothing could ever load: the task goes green, the highlight ACs fail, and no error anywhere names the cause. One `grep link index.html` at spec time would have caught it; nothing ran it. Cost one full refreeze cycle inside the five-cycle M31 arc.

**Reason:** D-78 proves reachability for the two surfaces whose implementing file is derivable — an entry_point's module path is exact, a route's home is its path-siblings' registration site. A stylesheet, script, or template has neither: its only reachability signal is a textual reference from another file, so it fell through a gate that was otherwise doing exactly this job. The failure is worse than an unimplementable route, because it does not fail — it produces a green task and dead code, and the diagnostic burden lands on whoever reads the AC failure. Same principle as D-78, one artifact class wider.

**Alternatives considered:** (a) Requiring the TPM to declare a `referenced_by` field per asset — rejected, it changes the authoring contract and adds a schema field when the source tree already carries the signal mechanically (the same reasoning D-78 used for routes). (b) Checking `.py` files too — rejected, imports are already proved by the entry_point branch and a second gate over the same artifact would double-fail on new modules. (c) Warning instead of fail-closed — rejected for the same reason D-78 rejected it: the defect survived a human approval already, and a warning in a long freeze transcript is not consumed. (d) Requiring the asset be referenced *before* the freeze — rejected, that is impossible by construction for a file the delta is about to create.

**Do not suggest:** tightening the no-host fail-open branch (a project with no HTML/template layer has no signal by construction — failing it would block legitimate greenfield specs, the mirror of D-78's stated boundary); treating basename-found as proof the reference is correct (it proves only that something mentions the name — the check is reachability, not correctness); extending it to files already on disk (their reachability is not this delta's concern).

---

## D-86 — 2026-07-27 — The TPM declares the delta's scope: `contracts.changed_files` reaches the coder

**Decision:** `contracts.json` gains an optional `changed_files` array — the inventory files this delta's work touches, declared by the spec author. `refreeze.sh` copies it verbatim into `DELTA-vN.json`'s `changed_files`, which `validate-plan.py --affected` already unions with the test and contract deltas to derive the coder's editable set; the field was hardcoded `[]` at `refreeze.sh:532` until now, so that union arm was dead. It is a **per-delta** declaration: a freeze that does not stage `contracts.json` declares no scope of its own and inherits nothing. The preflight rejects an entry outside `contracts.files` (no task can target it, so it scopes nothing) or one also listed in `no_edit_files` (self-contradictory). When a computed delta scopes nothing at all — no changed tests, no changed contract ids, no declared files — refreeze prints an advisory naming the consequence.

**Found by:** testchat M31 (2026-07-26). `cmd_affected` derives the editable set from `tests ∩ changed_tests`, `contracts ∩ changed_contract_ids`, and `file ∈ changed_files`. With `changed_files` hardcoded empty and the contract delta walking only `entry_points`/`routes`/`schemas`/`errors` — never `ui` — the EM's test mapping was the sole remaining lever. It assigned 49 tests to `app.js` and 2 to `index.html`, so `index.html` was uneditable for a milestone that plausibly needed markup in it, across five consecutive refreezes. Separately, spec v62 changed only `contracts.json` and produced a delta with `changed_tests: 0` and `changed_files: []`; combined with the inverted no-edit default that made **every existing file** untouchable while the run reported normally.

**Reason:** scope is a containment boundary — it decides what a local model may overwrite — and it was being set implicitly, by inference, by the least capable actor in the loop. That inverts Rule 9 (gate strength ∝ blast radius). The plumbing to do it properly already existed and was reachable in one line; what was missing was any way for the spec author to *say* what a milestone touches. The empty-delta advisory closes the second half: absence of state must read as unknown, never as nothing to do (the same principle already applied to lost `.pipeline-state`), and an empty delta previously read as "nothing is in scope" when it usually meant "only spec prose changed."

**Alternatives considered:** (a) Deriving `changed_files` from a git diff of the inventory — rejected, the files do not exist yet at freeze time; that is the whole point of INV-1. (b) Extending the contract-id delta to walk `ui` entries — useful and orthogonal, but it still infers scope from contract churn rather than letting the author state it, and a milestone can touch a file without changing any locked surface. (c) Making the field required — rejected, it would break every existing child's next freeze and every greenfield v1, where the test delta already names everything. (d) Inheriting the declaration when `contracts.json` is not staged — rejected, silently widening a later delta with a stale list is the same class of defect this decision removes. (e) Halting instead of warning on an empty delta — rejected pending evidence: a legitimately empty delta exists (a docs-only or captures-only refreeze), and Rule 9 does not license a halt where a named advisory suffices.

**Do not suggest:** reintroducing `"changed_files": []` as a literal in `refreeze.sh` ("the field is unused" — it is the TPM's only scope lever); treating the declaration as a substitute for `no_edit_files` (one names what changes, the other what must not, and the preflight rejects a file in both); allowing entries outside `contracts.files` ("the coder could still create it" — the plan gate's bijection is over the inventory, so no task can target it); carrying the field forward across freezes for convenience.

---

## D-85 — 2026-07-24 — A red CI stops the line: `orchestrate.sh` pre-flight consumes the external verdict

**Decision:** `orchestrate.sh` pre-flight calls `check_ci_health` before the D-55 smoke test (after every free local check, so a red CI costs one bounded API call instead of a cold model load). It reads the newest run of EACH workflow on the current branch via `gh run list --limit 20 --json`, parsed by python3 (no jq dependency). A completed `failure` on any workflow is a hard halt naming the workflow, the two commands to inspect it, and the override. Everything else proceeds with an explicit status line: `GREEN` passes, `PENDING` (still in flight) is not a failure, `NONE` (no runs yet) proceeds, and every unobtainable answer — no `origin` remote, `gh` absent, `gh` failed, detached HEAD, unparseable output — prints **INCONCLUSIVE** and proceeds. The escape hatch is `SWBP_SKIP_CI_CHECK=1`, deliberate and named in the halt text.

**Found by:** testchat, 2026-07-24. CI had been RED for 7 days and 46 consecutive runs on a single mypy error (`src/api/chat.py:33`, `str | None` where `str` was expected) introduced by the 2026-07-18 DeepSeek live-fix. Because Type check runs before Run tests in `ci.yml`, the 151-test suite and the coverage floor never executed in CI at all during that window — and `[success] spec v56` shipped inside it. Every internal gate was green and correct; the one check that could have caught the defect was shouting into a void. Surfaced only incidentally, while raising the coverage floor.

**Reason:** CI is the only check that runs OUTSIDE this pipeline's own gates, so it is the only one that catches what the gates structurally cannot — type errors, lint, packaging, anything the frozen suite does not assert. The 2026-07-14 correction-log rule already said to verify CI is green before trusting any quality claim it implies; it had no mechanical enforcement, so it decayed into a suggestion within a fortnight. This is the third instance in one session of the same class (INV-3 dark since D-53 and retired; the coverage floor unreachable behind the failing type check; CI itself unread) — hence the general lesson recorded here: **a verdict nobody consumes is not a gate.** Rule 9 (gate strength ∝ blast radius) says the reverse case is equally wrong, so the halt is paired with an override: running the pipeline is frequently how a red CI gets fixed, and a gate with no exit there is a deadlock, not a safeguard.

**Alternatives considered:** (a) Warn-only — rejected, that is precisely the status quo that failed for 7 days; an advisory line in a 40-line pre-flight is not consumed either. (b) Check only the single newest run — rejected, and pinned by selftest: `gh` returns newest-first across ALL workflows, so a green `check-drift` (runs on every push, ~8s) would routinely mask a red CI, recreating the exact blackout. (c) Gate on the commit-status API for HEAD — rejected, HEAD is often unpushed and would report nothing on precisely the runs that matter most. (d) Fail closed when `gh` is missing or unauthenticated — rejected, `gh` is optional in QUICKSTART and many children have no remote at all; a check that cannot run must say INCONCLUSIVE, never imply green (Rule 4, D-75 precedent). (e) A pre-push git hook instead — rejected as the primary, it fires after the work is done; the pre-flight stops the line before the model burns time. The two are complementary and a hook may still be added.

**Do not suggest:** downgrading the RED branch to a warning ("it is usually unrelated" — that assumption cost 7 silent days); removing `SWBP_SKIP_CI_CHECK` ("gates should not have overrides" — this one must, see above); treating PENDING or INCONCLUSIVE as failures (they are unknowns, and halting on an unknown trains people to set the override permanently); adding `jq` as a dependency (python3 is already required and parses this); consulting only the default branch's CI when running on another branch.

---

## D-84 — 2026-07-19 — `postmortems/` becomes `project-trail/`: the archive broadens from incidents to the project's running trail

**Decision:** The D-76 directory is renamed `project-trail/` and its intake criterion broadens from "incidents that changed the rules" to the exploratory companion of the frozen specs: rejected alternatives with reasoning, explorations and benchmarks, incident writeups, near-misses, scratch thinking, external context. Authorship widens with it: the working session (conductor seat) writes notes as routine doc upkeep — same lane as `docs/` and `tasks/CURRENT.md`, expected most sessions, not only on incidents — alongside anything the human adds. Two structural rules carry from D-76 unchanged: pipeline phases remain mechanically excluded (outside every `.gate-paths` lane, INV-2 fails closed on pipeline-phase writes), and nothing here is authoritative — zero pipeline dependency, one-way references, committed files, flat `YYYY-MM-DD-slug.md` naming, `docs/DECISIONS.md` stays the single decision log. New corollary of agent authorship: a note is narrative, never evidence — when a note and the tree disagree, the tree wins (Operating Rule 5).

**Reason (CEO directive, 2026-07-19):** D-76 rejected the general vault on the "would I re-read this" test — a test that assumed a human reader, for whom write-once-read-never notes are dead weight. The directive names a different consumer and a different producer: the project writes its own notebook as it works, and a model is later asked — at milestone or project close — to parse the whole record and produce a CEO summary. For that reader, dead ends and fail stories are not swamp — they are the corpus, and reading costs nothing. D-76's swamp risk was really a read-cost problem, and LLM retrieval removes it; D-76's capture-cost concern falls away too, because capture is session work, not CEO time. The narrow name "postmortems" was suppressing exactly the material — near-misses, rejected paths, half-formed hunches — that a retrospective model can mine and a frozen spec can never hold.

**Alternatives considered:** keeping `postmortems/` narrow and adding a second trail directory (rejected — two unauthoritative directories with a boundary to police is ceremony; one flat directory, grep does the taxonomy); a sibling repo or Obsidian vault (rejected in D-76, still rejected — same repo, plain markdown, no tooling); per-milestone structured templates to ease the future LLM parse (rejected — the mining model handles unstructured; required fields are how capture dies); keeping D-76's human-only authorship (rejected by the directive — a notebook only the CEO may write is a notebook that stays empty; the risk of agent narrative is bounded by the narrative-never-evidence rule, not by banning the writing).

**Do not suggest:** letting the pipeline or any gate read `project-trail/` or depend on a note's presence/absence/content; treating a note as evidence in any dispute with the tree (Rule 5 — the 2026-07-19 disposition-ledger overclaim is the standing example of why); taxonomy, templates-with-required-fields, or linters; migrating or mirroring DECISIONS.md entries here; renaming back on "postmortem is the standard term" grounds — the directory is deliberately broader than incidents now.

---

## D-83 — 2026-07-19 — Freeze hygiene: a new milestone's spec is next-session work by default

**Decision:** Advisory, two halves. (1) CEO-PLAYBOOK rule: a new milestone's spec is next-session work by default — spec authoring is the highest blast-radius activity in the system (Rule 9) and deserves a fresh head; same-session freezes get a deliberate pause and a from-scratch contracts re-read. (2) The mechanical nudge: `refreeze.sh` prints a NOTE at the human gate when the most recent `[success]` commit is under an hour old, in all modes, before approval. Explicitly never a gate: same-milestone fix deltas (escalation replies, ratifies) legitimately freeze minutes after a close, and the actor being advised is the human — a hard block would train bypass, not rest.

**Found by:** testchat M28 (2026-07-19): both defect-bearing freezes (v51 23:34, v52 23:49) were authored minutes after M27 closed at 22:50, at the end of a long day, across a pause/resume and multiple model changes — and both sailed through their human approvals. The postmortem's "soft" recommendation; kept soft, but given a mechanical voice at the exact moment it matters instead of living only in a doc nobody re-reads at 23:30.

**Alternatives considered:** blocking new-milestone freezes within the window (rejected — "new milestone vs fix delta" is not mechanically decidable at freeze time, and a false block on an urgent escalation reply is worse than a fatigue-authored spec that D-78/D-75/INV-4 now partially backstop); keying on wall-clock hour instead of time-since-success (rejected — "late at night" is timezone- and person-dependent; distance from the previous close is the signal M28 actually exhibited); tracking "same session" (rejected — sessions are a chat-tool concept the repo cannot see; the <1h heuristic approximates it honestly).

**Do not suggest:** promoting the NOTE to a y/N confirmation or hard halt (advisory by design — see above); suppressing it for `--approve` mode (the D-42 flow is exactly where a tired approval happens); treating its absence as "well-rested spec" (it measures recency, not fatigue).

---

## D-82 — 2026-07-19 — Hand-fix ledger at close-out + interaction-path ACs for UI milestones

**Decision:** Two halves, metric + spec-side, both documentation (no gate). (1) The milestone close-out records the post-`[success]` live-fix count in `tasks/CURRENT.md`'s Results (CEO-PLAYBOOK step 5; mirrored as a TPM operating discipline). Zero is the norm — testchat held it M7→M27 — and a spike is the honest measure of what leaked past the frozen ACs, surfaced as input to the next TPM intake instead of being silently absorbed. (2) TPM-ROLE duty 1: UI milestones must pin interaction-path ACs — cancel/abort reverts, status truthfulness, mid-operation gating, refresh/reload races, concurrent-operation indicator staleness — not only happy-path assertions.

**Found by:** testchat M28 (2026-07-19): eleven post-`[success]` live-fixes, breaking the zero streak held since M7 — ALL interaction detail the frozen ACs never pinned, so the coder's output was technically correct, the full suite passed, and the app was wrong. Nothing in the close-out surfaced the count; the trend was invisible until a human noticed the volume.

**Alternatives considered:** a mechanical gate on the count (rejected — live-fixes happen AFTER `[success]`, outside any gate's window; the ledger is a trailing indicator for spec-quality trend, not a blocker); freezing interaction-path ACs as a schema requirement in contracts.json (rejected — "has UI" is not mechanically decidable at freeze time, and D-58's testid surface already constrains what UI tests may observe; the gap was in what the TPM chose to assert, which is a role-doc matter); counting all post-success commits instead of live-fixes (rejected — ratify deltas and doc commits are not defect signal).

**Do not suggest:** treating a zero ledger as proof of spec quality (it proves only that nobody had to fix anything by hand YET); letting the ledger justify skipping the D-44 hands-on gate ("suite green + zero fixes" still isn't CEO acceptance); moving the recording to an agent-authored file other than CURRENT.md's Results (the close-out ritual already lives there).

---

## D-81 — 2026-07-19 — Gate-symmetry doctrine: gate strength proportional to blast radius

**Decision:** Codified as BLUEPRINT.md Rule 9. Every seat's output artifact receives a mechanical validity check at handoff; gate density is proportional to the artifact's blast radius (downstream work an undetected defect destroys), never inversely proportional to the seat's capability. The rule is documentation-only — it changes no code, but establishes the design principle that D-78, D-80, D-75, INV-4, and D-56 collectively embody for the TPM lane, and that future gates must respect. Items 1 and 4 of the M28 handoff are the first two instances; future spec-level checks must satisfy this rule to be admitted.

**Found by:** testchat M23 + M28 pattern. M23: all three spec bugs were the TPM's; the coder was blameless. M28: all four recuts (v51→v54) were spec-layer TPM defects. Both exposed the same structural flaw — the weakest seat (local coder) had four checks per task; the strongest seat (frontier TPM) had only hash-integrity checks (frozen-manifest, INV-4) and zero semantic-validity checks. Defects entered ungated at the top and burned the bottom of the ladder.

**Alternatives considered:** (a) Adding a "TPM gate density" section without formalizing it as a numbered rule (rejected — numbered rules are the only ones that get read by agents at session start; an unnumbered section buried in Anti-Patterns would be ignored the way the M4 conductor compliance rule was). (b) Making this a code-level change instead of doctrine (rejected — the code changes already exist as D-78/D-80/D-75; this rule is the *principle* that explains why they exist and that governs what future gates are admitted).

**Do not suggest:** exempting any seat from mechanical validation because it's "capable enough" (the rule exists specifically because capability arguments prevented gates on the TPM lane for the first 22 milestones); gating only downstream seats (that IS the anti-pattern this rule names); adding gates that are not proportional to blast radius (a trivially-costly gate on a low-blast artifact is ceremony, not safety).

---

## D-80 — 2026-07-19 — D-68 debt sweep at freeze time: pre-existing swallowed-error debt surfaces at the human gate

**Decision:** `refreeze.sh` runs `check-swallowed-errors.py` over every on-disk file in the delta's effective `contracts.files` (staged contracts if present, else frozen) and prints any findings as a WARNING in the pre-approval report, next to the D-56 externals note — in `--diff`, interactive, and `--approve` modes alike. Advisory by design, never a freeze blocker: the right response may be a justification comment, an M28c-style remediation directive added to THIS spec, or explicit acceptance — a TPM/CEO call the gate cannot make. The point is only that the call happens on day one, at spec time, instead of mid-run.

**Found by:** the class fired twice after D-68 shipped. app.js (2026-07-17, incident #2): a legacy file's first post-D-68 edit failed the gate on handlers that predated the gate, regardless of the new work; cleared by live-fix `1eb4054`, and the session's template-debt note named the class. models.py T11 (M28, 2026-07-19): same class forced the v54 recut, and during the escalation both local EMs revised the WRONG handler. The 07-17 note was recorded but not mechanized — "the correction log is memory, not enforcement" (CLAUDE.md 2026-06-04: mechanical gates over doc guards).

**Alternatives considered:** fail-closed at freeze (rejected — the debt is in files the delta may not even touch, and a justified-swallow judgment belongs to humans; blocking every freeze on legacy debt would train operators to bypass the door); sweeping only files the delta's tests exercise (rejected — the D-68 gate fires on the file's first EDIT, and which files get edited is the EM's downstream decision, unknowable at freeze); auto-inserting a remediation directive into the spec (rejected — no agent writes frozen artifacts, D-31; the sweep informs the human who does).

**Do not suggest:** promoting the WARNING to a halt without new evidence; scanning outside the inventory (out-of-delta debt is real but not this freeze's business — it enters when its file enters an inventory); treating a silent sweep as "no debt anywhere" (it sees only on-disk inventory members; files the delta will CREATE are checked at coder time by D-68 itself).

---

## D-79 — 2026-07-19 — Escalation ladder audits the puzzle before blaming the solver: SPEC DEFECT rung at plan-budget exhaustion

**Decision:** When the plan gate has rejected `MAX_PLAN_REVISIONS` consecutive EM plans, `orchestrate.sh` no longer halts straight onto the actor path. It first re-runs the D-78 satisfiability audit on the FROZEN spec against the current tree (`validate-plan.py --spec-preflight /dev/null contracts.json` — the old={} form: everything already registered or on disk passes; what remains must be buildable by the inventory). Audit fails → halt as SPEC DEFECT with a `spec-defect` TPM bundle (exit 2, batched per D-29): no further EM strikes, no model swaps — the halt text says so explicitly. Audit passes → the pre-existing actor-path halt, whose message now records that the spec was cleared. The rung is documented in `docs/ESCALATION.md` and selftested end-to-end via `drive-plan.sh` (real extracted functions, scripted fake EM — both exits plus the no-rung happy path).

**Found by:** testchat M28 (2026-07-19). The ladder interprets every gate failure as evidence about the actor (retry → consult → swap model → escalate seat) and had no branch for "the upstream artifact is impossible": two different EM models failed identically at the plan gate against v51/v52 — evidence about the artifact, not the actors — and the ladder burned ~75 minutes, two EM swaps, and a seat escalation before a human named the spec. Capability-independent: a maximally capable EM still fails against an unimplementable spec.

**Alternatives considered:** running the audit before the FIRST EM call on every run (rejected — D-78 already gates new freezes at the door; pre-emptive auditing of older frozen specs would hard-block runs on any audit false positive, whereas at the post-exhaustion rung a false positive costs nothing extra — the run was halting anyway, and the audit only redirects WHERE it halts); auditing after every single rejection (rejected — the validator's error feedback demonstrably fixes honest plan defects on the second emit, testchat M6; one rejection is not yet evidence about the spec); a consult-verdict route via the EM (rejected — the defect is provable mechanically; asking a mid-tier model to confirm it re-enters the actor path this rung exists to bypass, and M23 showed diagnosis is the weak rung).

**Do not suggest:** consuming an EM strike or inviting a model swap on the SPEC DEFECT path (the halt exists precisely because those cannot help); treating an audit PASS as proof the spec is good (it clears only the mechanically provable classes — the actor-path halt message says "not provably at fault", not "fine"); refreshing the plan budget to retry against an unchanged spec after a SPEC DEFECT halt (the fix is a TPM delta via refreeze.sh, which refreshes it automatically).

---

## D-78 — 2026-07-19 — Freeze-time satisfiability preflight: new/changed contracts must be implementable by the inventory

**Decision:** `refreeze.sh` now proves, before the human approval gate — and in `--diff` mode, before the CEO reads the diff — that every new/changed route and entry_point in the staged contracts is implementable by the delta's `contracts.files`, via `validate-plan.py --spec-preflight OLD NEW`. Entry points are checked exactly: the module path IS the implementing file, so a new module must be in the inventory or on disk, and a new `:symbol` on an on-disk module outside the inventory is equally unbuildable. Routes are checked through the source tree's registration signal (AST scan for route-decorator/registration literals, prefix-aware suffix matching): a route registered nowhere must be buildable by the delta — its path-siblings' registering file must be an editable inventory member; a route family with no siblings needs at least one editable `.py` in the inventory. Fail-closed naming the uncovered contracts; fail-open only where the spec genuinely carries no signal.

**Found by:** testchat M28 v51 (2026-07-19). The spec froze `route:GET /api/v1/models/catalog` without adding `src/api/models.py`/`src/services/models.py` to `contracts.files`. The plan gate's exact plan↔inventory bijection made the spec unimplementable by ANY EM — but that verdict only exists downstream, so it cost ~75 minutes, two EM model swaps, and a seat escalation before the v53 DELTA named it ("no valid plan could contain a task that builds the catalog endpoint"). Verified against ground truth, not just synthetic fixtures: the real v51 staging replayed against the real pre-v51 tree fails this preflight in ~2 seconds naming `src/api/models.py`; the real v53 recut passes.

**Alternatives considered:** requiring the TPM to name an implementing file per route contract (rejected — changes the TPM authoring contract, adds a schema field, and the source tree already carries the signal mechanically); implementing the check in refreeze.sh's shell (rejected — the route/segment matching machinery lives in validate-plan.py; the preflight is a spec-only mode of the same file, so the two gates cannot drift apart); a warning instead of fail-closed (rejected — v51's defect sat through TWO human approvals, v51 and v52, both minutes after a milestone close at day's end; a warning would have scrolled past).

**Do not suggest:** treating preflight-pass as proof of implementability (it proves only the provable classes; ERD prose can still direct work to the wrong file); extending it to schemas/errors ids (no mechanical file signal exists for those); tightening the fail-open branches to fail-closed without new evidence (an initial v1 freeze and genuinely new route families have no source signal by construction — failing them would block every greenfield spec).

---

## D-77 — 2026-07-19 — Flake triage before declaring SPEC DRIFT

> Corrected same day (2026-07-19, second pass): the first cut gated flake classification on 2/2 isolated passes. The M28 postmortem then recorded the same AC-42 node failing 4/4 IN ISOLATION under host memory load (nemotron + an LM Studio model resident) — an isolated run measures the environment as much as the test, so gating on it turns triage into a coin flip. The entry below is the corrected decision.

> Amended 2026-07-21 (`fbfc1f0`): isolation re-runs are budget-aware — over `SWBP_RUN_BUDGET` they are skipped and the evidence string records the skip (`"isolation runs skipped — over SWBP_RUN_BUDGET"`) instead of the k/2 tallies. This is the ONE phase safe to skip over budget: isolation is corroborating evidence only (per the same-day correction above), so a die here would fail a run whose suite is flake-green — the wrong direction. The rest of the decision — plan mapping as the sole discriminator, unmapped-only as the flip condition, k/2 as recorded-only when it runs — is unchanged.

> Amended 2026-07-28 by D-100 after adversarial review found the opposite false-success edge: mapping absence was treated as proof of flakiness even when a carried failure reproduced 0/2 in isolation. Isolation now supplies a deliberately weak minimum gate — at least one pass in two runs per failing node. The 2/2 threshold rejected above remains rejected.

**Decision:** When the final full-suite run fails but every task passed its projection, each failing node-id is classified by the D-57 ownership signal: mapped in `tasks/plan.json` (delta-owned) keeps the DRIFT path unchanged; unmapped means carried-forward and eligible for flake triage. Every failing carried node is re-run twice in isolation. Only when every failure is unmapped AND every node passes at least once is the suite treated as green, with a loud WARNING and a D-77 note in `tasks/CURRENT.md`. A 0/2 reproduction, collection error, mapped failure, or budget-skipped isolation keeps the original full-suite failure red.

**Found by:** testchat M28 (2026-07-19, spec v54). The run halted on `test_thinking_placeholder_shows_then_clears` — a timing-sensitive M9-era Playwright test outside the M28 delta's inventory — which had passed 150/150 earlier in the same session. Drift detection tripped on a flake, three orchestrate retries burned on the same node, and the CEO manually authorized `[success]` after hand-running the inventory check this decision mechanizes. Rule 6's corollary cuts both ways: "something went wrong" ≠ "the safeguard tripped for the right reason".

**Alternatives considered:** isolation-retry as the sole or 2/2 gating signal (rejected by same-day evidence — see correction note); no isolation minimum at all (superseded by D-100 after the 0/2 false-success finding); triaging on the test FILE being in `contracts.files` (rejected — the plan mapping is the exact D-57 ownership signal); re-running the full suite instead (rejected — a flake can flake again in the full run); quarantining or skipping flaky tests (rejected — the frozen suite is the acceptance surface; a flake is surfaced loudly, never removed).

**Do not suggest:** raising the minimum to 2/2 without new evidence (host load still affects isolation); removing the one-pass minimum (reopens the reviewed false-success path); auto-retrying MAPPED failing nodes; silencing or downgrading the WARNING; moving this triage into `run_tests` itself (per-task projections must stay strict).

---

## D-76 — 2026-07-18 — postmortems/ incident archive adopted; general vault and per-file ADR migration rejected

> Amended by D-84 (2026-07-19): directory renamed `project-trail/`, intake broadened to the project's full running trail, and authorship widened to the conductor seat as routine session work — the vault rejection below was re-litigated by CEO directive once the intended reader changed from human to model. The pipeline-exclusion and nothing-authoritative rules in this entry still stand; the human-only-authorship rule does not.

**Decision:** A top-level `postmortems/` directory holds one file per incident that changed how the system works — a rule, gate, or invariant exists or changed because of it (naming `YYYY-MM-DD-slug.md`, `status: historical`, one page). It is deliberately unauthoritative: human-authored, agent-read-only (advisory for the conductor; pipeline phases are structurally excluded because the directory is outside every `.gate-paths` lane, so INV-2 fails closed on any pipeline-phase write), and nothing in the pipeline reads it — zero dependency, forever. References are one-way: a postmortem cites decisions and specs by number/path; no pipeline artifact cites back. Files stay committed (INV-2 counts untracked files repo-wide during runs). Decisions do NOT move: `docs/DECISIONS.md` remains the single decision log. Backfilled at adoption: the 2026-07-11 fabricated-authorization incident (the honor-string family's live occurrence, → D-61) and the 2026-07-04 M4 conductor breach (→ hooksPath pre-flight, D-55 outer sandbox).

**Alternatives considered:** (a) A general notes vault / "second brain" (Obsidian-style, per the source suggestion) — rejected: exploratory notes evaporate by design, a junk-accumulating directory sits untracked and trips INV-2 mid-run, and every category beyond incidents failed the "would I re-read this" test. (b) One-file-per-decision ADR directory — rejected: DECISIONS.md is load-bearing (agents consume "Do not suggest" lines; the INV-3 architect gate greps its D-numbers; scripts cite D-nn as cross-reference currency) and fragmenting it would break all three. (c) A sibling notes repo — rejected: one project, in-repo is simpler; revisit only if cross-project postmortems materialize.

**Reason:** The blueprint already had compressed postmortems (the CLAUDE.md correction log) and full decision records, but the handful of incidents that reshaped the system's *rules* had their narratives scattered across correction-log rows, multiple decision entries, and chat memory — the fabricated-authorization story spanned D-31, D-42, D-61 and lived nowhere whole. A consolidated one-page narrative is what future operators (and reviewing agents) actually re-read; the strict intake criterion (system's rules changed, not just code) is what keeps the archive small enough to stay read.

**Do not suggest:** letting the pipeline read or write `postmortems/` (unauthoritative is the point — nothing here gates anything); adding taxonomy, templates-with-required-fields, linters, or naming enforcement (the instant it becomes ceremony it stops being written); migrating or mirroring DECISIONS.md entries here; writing postmortems for bugs that changed only code (correction log's job); back-references from decisions or specs into this directory.

---

## D-75 — 2026-07-18 — Red-before-green check: a refreeze runs the delta's tests against the pre-implementation tree

**Decision:** After a refreeze applies and computes `DELTA-vN.json`, `refreeze.sh` runs the delta's changed test node-ids (filtered to ids that exist in the new frozen set — `changed_tests` also lists removals) in the sandbox, against the tree as it stands BEFORE any implementation work. Tests that already PASS are printed as an explicit WARNING; all-red prints confirmation; a missing/unreadable report prints INCONCLUSIVE (Rule 4: a check that didn't run must say so). Warn-only by design — never a halt, never an exit-code change — because legitimate early passes exist: `no_edit_files` acceptance (D-65) and carried-forward behavior. The human at the freeze decides whether an early pass is one of those or a vacuous test to bounce back to the TPM.

**Alternatives considered:** (a) Mutation testing per run — rejected: mutating and re-running the suite every orchestrate run is orders of magnitude more compute for the same signal, and flags noise on healthy tests. (b) Run the check pre-approval on the INV-4 merged preview — rejected for now: node-ids and the DELTA don't exist until after apply, and mounting the preview into the sandbox is new machinery; post-apply still lands the claim before any pipeline run, and a bad freeze reverses through the same delta protocol as any other spec defect. (c) Hard halt on early passes — rejected: D-65 makes some early passes spec-legitimate; a gate that halts on legitimate states trains people to bypass it.

**Reason:** INV-1's premise is that tests are written before the code they gate — but nothing ever *observed* a new test failing. A test that passes against the pre-implementation tree gates nothing: its task's acceptance is green regardless of what the coder writes. That is the entry point of the green-suite/broken-app family (v6/M5 mocks built from imagination; M16's hit-counter counting collapsed-think DOM text), which the CEO's eyes caught only after shipping. The machinery was already in place — `DELTA-vN.json` names exactly the changed node-ids and the sandbox is warm from node-id collection — so the check costs one bounded pytest invocation per freeze, at the moment the TPM's output is cheapest to reject (Rule 6: "nothing went wrong" and "the safeguard works" are different claims; this makes the red state an observed fact instead of an assumption).

**Do not suggest:** promoting the warning to a halt (D-65 legitimizes some early passes; the human gate is the right arbiter); running the check on every orchestrate run (the red state is meaningful exactly once, at freeze time — post-implementation, passing is the goal); skipping the check when the delta is "just one small test" (M16's vacuous hit-counter was one small test).

---

## D-74 — 2026-07-18 — Coder output is linted per task, fail-closed, before acceptance

**Decision:** After a coder attempt lands (and never for `no_edit_files`, D-65), the orchestrator runs `ruff check` on the ONE `.py` file the task wrote, before the mapped tests. A lint failure is a task failure like any other: `pass=0`, the findings (flattened, ≤600 chars) become the attempt's evidence — feeding the next retry brief and any EM consult — and the mapped tests are skipped for that attempt (the retry re-runs them). A missing ruff is a hard halt, same as D-67 at the freeze door: a gate that skips silently is not a gate. Non-Python files pass through untouched — ruff's domain is `.py`, and the browser oracle (D-58) plus smoke checks remain the acceptance surface for markup/CSS/JS.

**Amendment (2026-09-03, CEO-directed): the gate is diff-scoped, not whole-file.** `scripts/lint-changed.py` runs the SAME `ruff check` (same rule set / child config resolution — no `--select`) but reports only findings on lines the task changed relative to its strike-0 baseline (HEAD before the first attempt, captured once and reused across strikes so a later strike cannot pass off an earlier strike's new violation as legacy). A pre-existing finding on a line the coder was never briefed to touch — and under D-59 anchored edits cannot touch — no longer burns a strike; a created file diffs as wholly added, so it is linted in full. Syntax errors (`E999`/`invalid-syntax`) and I/O errors (`E902`) gate regardless of line scope; a genuine ruff tooling error (rc≥2) still dies fail-closed; an uncomputable baseline falls back to whole-file (fail-strict). Proven by `scripts/selftest/selftest_lint_changed.py`. This was a stop-and-ask class change (it relaxes what the gate flags) taken on explicit CEO direction; the whole-file behavior had made a correct anchored edit un-shippable whenever the edited file carried unrelated legacy debt.

**Alternatives considered:** (a) Rely on CI — rejected: a gate that lives only in CI does not exist until a remote does (2026-07-14 meta-rule; testchat ran 40 spec versions with its type gate dark). (b) Lint as a warning — rejected: warnings in an unattended pipeline are noise nobody reads; the retry-with-feedback loop is the mechanism that actually consumes findings (D-71's validator-fed pattern, proven on plans and diagnoses). (c) Also run mypy per task — deferred: type-checking needs the whole tree and project config; per-file lint is the cheap, always-correct slice.

**Reason:** Nothing in the pipeline lints what the coder writes. D-67 rejects lint debt in *staged tests* because frozen files cannot be cheaply fixed later; coder-written `src/` had no equivalent even though it is the highest-volume writer in the system. Lint findings are exact-location, machine-generated feedback — precisely the input shape a local coder handles best (Rule 8: precision tools, positive instructions), and far cheaper than a sandbox pytest round-trip. Catching an unused import or shadowed variable at the task that introduced it costs one retry; catching it post-merge costs a human review cycle.

**Do not suggest:** widening the gate to files the task did not write (INV-2 owns the lane; lint debt elsewhere is not this task's evidence); reverting to whole-file scope to "catch legacy debt too" (the coder cannot fix a violation outside its D-59 anchored edit, so whole-file lint made a correct edit un-shippable — pre-existing debt in an edited file is a TPM/refreeze concern, never a coder strike); demoting the halt-on-missing-ruff to a skip ("the gate ran zero times" and "the gate found zero issues" must stay distinguishable, Rule 6); demoting the syntax/IO-error or rc≥2 always-gate to scope-filtered (a file that will not parse or read cannot be graded); bolting formatting (`ruff format`) onto the gate (style churn in a retry loop burns strikes on non-defects; the check gate flags real findings only).

---

## D-73 — 2026-07-18 — Failure detail from the json-report reaches retry briefs and EM consults

**Decision:** `run_tests` now extracts the crash message (or longrepr tail) of the first 3 failing tests — plus the first failing collector — from `.cache/test-report.json` into a bounded, single-line `FAIL_DETAIL` (≤240 chars per failure, ≤900 total), which rides along with the failing node-ids into the task's `lastfail` (and therefore the next attempt brief) and into EM consult evidence, including the drift consult. The shell owns the extraction end to end; no model gains any tool or access (D-53 intact).

**Alternatives considered:** (a) Debugger integration (attach on failure, dump backtrace/locals) — rejected: heavy machinery for information pytest already serializes into the report the pipeline was discarding. (b) Full longrepr passthrough — rejected: unbounded text in a brief stresses the coder's context and the EM's transcription discipline (D-66); the tail carries the error line. (c) `pytest -l/--showlocals` — unnecessary once the report's own crash text is used; can be revisited if the terse form proves insufficient.

**Reason:** The evidence string was node-ids only — `mapped tests failing: tests/x.py::test_y` — while the diagnosis-bearing text (assertion message, import error, traceback tail) sat unread in the report on disk. The 2026-07-16 ladder drill showed the cost: an EM given only a traceback-free failure surface plausibly-but-wrongly diagnosed `brief_wrong` twice. The retry path has the same shape as the plan path's proven pattern (validator errors fed back fix emit #2, D-71): a coder told *what* failed, not just *which id* failed, can fix the cause instead of guessing.

**Do not suggest:** raising the truncation caps "for completeness" (the bound is what keeps briefs inside the 2500-char discipline and the EM inside its transcription envelope); feeding the model the report file itself or a tool to read it (D-53: the shell gathers context, models get one completion); treating richer evidence as a substitute for the escalation ladder (a coder that still fails with the error text in hand is a seat or spec problem, not a prompt problem).

---

## D-72 — 2026-07-17 — Quantization tier for EM/coder seats: 4-bit is the CEO default; 8-bit is the reactive escalation

**Decision (CEO directive):** For BOTH EM and coder seats, the default is **4-bit**. Switch to **8-bit** (or higher) only on a specific triggering signal or explicit CEO judgment call. Speed wins as the default axis because the pipeline's user-visible cost is wall-clock per milestone and 4-bit's measured advantage on this repo's coder-shaped prompts is 1.4×-1.7× real time. The CEO's operational choice sits in `models.env`; this decision is guidance the operator applies at role-mapping time, not a mechanical gate — the blueprint has never gated by quantization identity, per D-41.

**When to switch to 8-bit (any one is sufficient; act on the first signal, not a pattern of them):**

- Task strikes climbing on shapes that used to pass first-try (a coder that was character-perfect starts drifting from the ERD's exact text)
- Plan validation needing 2+ revisions on straightforward milestones (transcription discipline degrading)
- EM diagnosis prose becoming visibly rambly or hedging across multiple verdicts (multi-step reasoning under pressure)
- Milestones with long context (>~16K prompt tokens) or briefs approaching the 2500-char cap
- New-feature work with 4+ files whose acceptance shapes stress the EM's exact-copy discipline
- CEO judgment: "this milestone matters and I want the safety on"

**Reason:** Testchat's M25 web-search milestone ran with `ddalcu/Qwen3.6-27B-4bit-MTP-MLX-Serve` in both seats. Empirically excellent: coder character-perfect across 7 files, EM plan first-try valid, D-71 diagnosis schema-valid on the first live-fire. Head-to-head benchmark against `mtplx-qwen36-27b-optimized-quality` (8-bit) on identical prompts: 4-bit 1.4×-1.7× faster on realistic pipeline shapes (prefill 726 t/s at 1489-token contexts, decode 54-92 t/s vs 8-bit 36-53 t/s wall-effective). The known 4-bit failure modes (perplexity climb past ~16K context, drift on exact wording — the D-66 transcription-precision axis, weaker multi-step reasoning under state pressure) did not surface on that milestone shape. The CEO's operational call: run 4-bit as the daily driver and escalate reactively rather than paying the speed cost defensively. This inverts an earlier draft of D-72 that recommended 8-bit-default; the CEO overrode it explicitly on 2026-07-17.

**Do not suggest:** reflexively switching to 8-bit on a transient hiccup — a template bug (pycache accretion, dirty tree before consult), a spec defect (over-scoped ERD), or a first-time D-68 gate hit on legacy debt are NOT seat-quality signals and burning a seat swap on them wastes the safety; ignoring the actual triggers above when they do surface (the escalation is cheap — one env-var line — and there is no honor in riding a degraded seat); running WITHOUT the 8-bit variant available for the swap (keep it loadable, keep `models.env.8bit-backup` or equivalent one cp away).

---

## D-71 — 2026-07-16 — EM diagnosis hardened: shrunken reply surface + one validator-fed retry

**Decision:** The consult reply the EM owes is `verdict` + `reason` (+ `revised_brief` when the verdict is `brief_wrong`) — nothing else. `task_id` is removed from the reply surface entirely: the orchestrator knows which task it is consulting about and stamps the id into the artifact itself before validation (a model-supplied value is overwritten). The consult prompt now carries an inline literal example of a valid reply. An invalid reply — unparseable JSON or failed `validate-plan.py --diagnosis` — earns exactly ONE retry with the validator's errors appended to the same instruction; a second invalid reply halts, as before (Rule 4). `validate-plan.py --diagnosis` is unchanged and still requires `task_id` on the artifact — the stamp guarantees it, so the gate now also catches a shell that forgot to stamp. `consult_em` is selftested for the first time (the module's own docstring reserved bash coverage "until an incident says otherwise" — M23 was that incident): `scripts/selftest/drive-consult.sh` extracts the real functions from `orchestrate.sh` and drives them against a scripted fake EM covering first-try success, schema-invalid-then-valid recovery, non-JSON-then-valid recovery, the bounded two-invalid halt, and task_id stamping (66 selftests total, was 61).

**Alternatives considered:** (a) retry-only, (b) example-only, (c) shrink-only — combined because they compose at near-zero cost and attack different failure modes: the stamp makes the one production failure (M23: empty `task_id` echo) structurally impossible, the retry covers residual semantic misses (missing `revised_brief`, bad verdict), the example covers format drift. A frontier EM was rejected per D-66 (buys probability, not certainty).

**Reason:** No production EM diagnosis had ever passed schema validation — the 122B was weak on live consult (D-66 family) and the MTPLX 27b's M23 diagnosis died on an empty `task_id`, so every two-strike task dead-ended at the diagnosis gate and the verdict-routing and TPM-bundle rungs below it stayed unexercised. Asking a mid-tier model to echo back an id the shell already holds was pure transcription risk (D-66: the seat is weak at exactly that) with zero information value — D-05 applies: the shell computes everything computable. The retry mirrors `ensure_plan`'s proven pattern: validator error feedback demonstrably fixes the second emit (testchat M6). A side hardening rode along: `em_call`'s lane gate (`phase-gate.sh em`) now dies explicitly rather than relying on `set -e`, which is suppressed when `em_call` runs inside the retry loop's if-condition.

**Do not suggest:** re-adding `task_id` to the reply surface for "self-consistency checking" (the shell's knowledge is ground truth; a mismatch check would only re-import the transcription risk); raising the retry above 1 (the plan path's evidence is that feedback fixes emit #2 — a model that fails twice with the errors in hand needs a different fix, likely at the seat); treating the diagnosis path as production-proven because these selftests pass (Rule 6: selftest coverage and live-fire are separate claims — the next two-strike consult in a child is the live validation).

---

## D-70 — 2026-07-15 — The escalation ladder is armed: MAX_TASK_STRIKES defaults to 2 (CEO directive)

**Decision:** `MAX_TASK_STRIKES` defaults to 2. A task's first failure now retries with the failure appended to the brief; a second failure triggers the EM consult and the verdict machinery (`brief_wrong` revision / `decomposition_wrong` re-plan / `contract_or_test_wrong` TPM escalation). `MAX_BRIEF_REVISIONS=1` and `MAX_PLAN_REVISIONS=2` are unchanged — the ladder stays bounded at every rung, and D-69's run wall-clock budget (default 20 min) caps the total. `MAX_TASK_STRIKES=1` on the command line restores fail-fast per run.

**Reason:** The ladder had been dead code in every default run since M4 — through roughly 23 milestones, `consult_em` and all three verdict branches never executed, which Operating Rule 6 classifies as an untriggered safeguard: inconclusive, not green. The standing backlog item offered two honest exits: validate it or prune it. The CEO chose validation (directive, 2026-07-15: "fix"), and the risk that originally justified fail-fast — unattended thrash burning hours — is now bounded by machinery that didn't exist when strikes=1 was chosen: D-69 halts a sick run on wall-clock, D-60 keeps briefs atomic, D-59 makes a bad second attempt fail closed rather than corrupt. First milestone run at the new default doubles as the validation run: observe whether the second strike produces a schema-valid diagnosis, whether a `brief_wrong` revision actually changes the brief, and whether `caps-exhausted` packages a usable TPM bundle.

**Do not suggest:** raising strikes above 2 (the second strike exists to feed the consult, not to grind retries); reverting to 1 because a consult produced a bad diagnosis (that is the validation working — log it and fix the diagnosis path); treating an unexercised ladder as validated after this lands — only a run that actually climbs it counts (Rule 6).

---

## D-69 — 2026-07-15 — run wall-clock budget + phase-timing log: thrash halts in minutes, not hours

**Decision:** `orchestrate.sh` keeps a per-run phase-timing log (`.pipeline-state/logs/timings.tsv` — one row per phase boundary: pre-flight, each EM call, each coder attempt, each test run, each task verdict) and enforces `SWBP_RUN_BUDGET` (seconds; default 1200, `0` disables, non-numeric dies at startup). The budget is checked BETWEEN phases only — before each plan revision, before each task dispatch, before the full frozen suite — never mid-call. On breach: fail-closed halt that prints the timing table. `.pipeline-state` persists (D-24), so a re-run resumes from completed tasks and a budget halt costs only the re-run command.

**Reason:** Milestone runs ranged 10 minutes to 2 hours on the same task shapes. The long tail was never healthy work — it was unattended thrash (thinking-mode drift ruminating for thousands of tokens, EM revision loops against unsatisfiable specs, misconfigured instances), and the human noticed only after the babysitting hour was spent. With D-60 atomic tasks and a non-thinking local coder at 30–50 tok/s, a healthy run fits in minutes; a run that doesn't is *evidence*, and fail-fast should apply to wall-clock the way it already applies to strikes (MAX_TASK_STRIKES=1) and revisions (MAX_PLAN_REVISIONS=2). Second gap this closes: no historical run recorded per-phase timings, so every "where did 45 minutes go" was reconstruction from memory — Rule 5 violation by omission.

**Do not suggest:** killing a call mid-flight on breach (a truncated coder write or half-applied plan is worse than two extra minutes; AGENT_TIMEOUT already bounds individual calls); raising the default when a project's runs are slow (raise per-run on the command line for a known-cold start, otherwise fix the phase the timing table names); folding the budget into AGENT_TIMEOUT (per-call and per-run are different failure classes — ten healthy 3-minute calls are a sick run).

---

## D-68 — 2026-07-14 — silent error swallows are a task failure; failure paths are spec surface

**Decision:** Two halves, mechanical + spec-side. (1) `scripts/check-swallowed-errors.py` runs in `run_coder` after both apply modes (edit-block and create); a Python `except: pass` with no comment, or an empty JS `.catch()`/`catch {}`, fails the attempt as a strike whose evidence names the line and the fix. A justification comment inside the handler makes a deliberate swallow pass — the rule targets silence, not swallowing. (2) TPM-ROLE law: any spec touching a side-effect (persist, external call, file write) must carry a failure-visibility AC ("WHEN it fails, the user SHALL see …").

**Found by:** external audit of testchat (2026-07-14): the thread-persist PUT ended in `.catch(function () {})` — a failed save of the user's data was indistinguishable from a successful one, for six milestones, all tests green, because no AC ever asked and no gate ever looked.

**Do not suggest:** hard-halting on a finding (a strike with a named line is exactly what retry briefs are for); banning swallows outright (best-effort cleanup is legitimate — the comment requirement is the point); relying on the TPM law alone (advisory prose without the mechanical half is a suggestion, per the operating-rules preamble).

---

## D-67 — 2026-07-14 — refreeze lints staged tests; lint debt is rejected at the freeze door

**Decision:** `refreeze.sh` runs `ruff check` on every staged `.py` test file before the approval prompt and dies on any finding. Fail-closed on a missing ruff binary (install it; no silent skip). Rationale: frozen files are hash-pinned — once lint debt freezes in, fixing it costs a full human-gated refreeze ceremony, so it never gets fixed. Same gate family as the D-58 determinism grep: strict at the door, because the door is the only cheap place.

**Found by:** external audit of testchat (2026-07-14): 7 unused imports had ridden along in frozen test files for 30+ freezes. CI lints `src/` only, refreeze linted nothing — the incoming suite had no lint gate anywhere.

**Do not suggest:** lint-fixing frozen tests in place (INV-1 violation — only refreeze changes them); widening CI's ruff to `tests/` as the primary fix (CI runs post-merge and can be dark for repos without a remote; the freeze door is pre-commit and always present).

---

## D-66 — 2026-07-14 — The EM seat is precision-transcription work; bench it on verbatim copying, dense models preferred

**Decision:** The EM's real job (after D-57/D-64/D-65 mechanized everything else) is copying ERD prose into briefs with ZERO interpretation. Any EM bench must therefore test transcription fidelity — replay a spec containing one subtly under-defined term and check whether the model copies the gap or fills it — not just schema-valid plan output. Dense models are preferred for the seat over sparse MoE at similar quality claims: a MoE activating only a few B params per token behaves like a small model on precision work.

**Found by:** testchat M17/M18 head-to-head. The 35B MoE (3B active) "helpfully" resolved an implicit variable into a false definition (headroom = cap − cap = 0), derailing three coder attempts; the dense 27b, replayed on the identical ambiguous ERD, copied it verbatim — gap preserved, nothing invented. The original 2026-07-07 bench crowned the 35B at 100/100 on plan-JSON validity: it measured the wrong axis. Historical corroboration: the 122B EM also failed transcription (the 58-node-id array, D-57). As of 2026-07-14 the 27b holds both EM and coder seats in testchat.

**Do not suggest:** re-benching on schema validity alone; assuming parameter count predicts transcription fidelity; a frontier EM as the fix (buys probability, not certainty — put load-bearing formulas in contracts instead, fully defined, no inference required).

---

## D-65 — 2026-07-14 — no_edit_files: spec-declared no-op tasks never reach the coder

**Decision:** `contracts.no_edit_files` (TPM-authored, frozen, human-approved at refreeze) lists inventory files the milestone leaves unchanged. The orchestrator skips the coder call for those tasks — acceptance (mapped tests + smoke_check) still runs in full. `validate-plan.py` rejects no_edit_files entries outside the inventory.

**Found by:** testchat M16: two "NO EDIT NEEDED" tasks were still handed to the coder. One damaged index.html (dropped a class the CSS keyed on — the smoke check greps survived, the regression tests caught it three tasks later); the other added redundant-but-passing code. A brief saying "change nothing" is a negative constraint (Rule 8) a local coder cannot reliably obey — the model is briefed to write, so it writes.

**Alternatives considered:** invoking the coder and rejecting non-empty diffs (fail-loops — there is no "emit nothing" protocol in the D-59 edit-block contract); the declined skip-when-tests-pass heuristic (provenance by luck — here provenance is the frozen spec).

**Do not suggest:** trusting "NO EDIT NEEDED" in ERD prose alone; extending the skip to files not declared in the frozen contracts; skipping the acceptance run for no-edit tasks.

---

## D-64 — 2026-07-13 — Browser-test mapping enforced mechanically in validate-plan.py

**Decision:** A test file that imports `playwright` may only have its node-ids mapped to a task whose dependency closure contains the ENTIRE plan — in practice, the DAG's final task. Enforced in `validate-plan.py` alongside the existing import-closure check, which cannot see browser tests: they observe the app through the rendered DOM, not Python imports, and any inventory file (markup, styling, scripts) can shape what the browser renders.

**Found by:** testchat M15: the ERD stated in prose "map browser node-ids to the final task in the DAG." The EM (mid-tier local model) deviated twice — first leaving a task with no acceptance signal (plan-gate halt, cost a re-freeze), then mapping the new browser test to the markup task, where it structurally could not pass before the styling task ran (false task failure, cost a manual plan fix). Schema constraints were honored both times; prose guidance was not — the recurring mid-tier signature (same as the M9 invented contract-id).

**Alternatives considered:** better ERD wording (already explicit, ignored twice); a frontier EM (buys probability, not certainty, at recurring cost).

**Do not suggest:** relaxing the check to "warn only"; trusting ERD prose for anything a gate can verify; special-casing single-task plans (a one-task plan's closure IS the whole plan — the check passes by construction).

---

## D-63 — 2026-07-12 — Ratify milestones: catching up the spec after outside-band work

**Decision:** When the CEO builds features directly with a conductor outside the pipeline, the TPM issues a **ratify milestone** to bring the frozen spec in line with the landed code. ERD says "NO EDIT NEEDED" for every file; ACs describe current behavior; the pipeline run is a coder no-op; tests pin the new state.

**Found by:** testchat post-M10: 10 themes landed outside-band across CEO sessions (dark mode, sidebar management, markdown rendering, etc.). The 5-theme-cycle test went red because the oracle only knew about the first 5. A ratify milestone (M11b) documented all 10 themes, updated the oracle, and the suite went green — zero code changes, pure bookkeeping.

**Do not suggest:** skipping the ratify because "the code already works" (the oracle is stale and will generate false failures); retroactively splitting into per-feature milestones (the code is already merged; a single ratify is honest).

---

## D-62 — 2026-07-12 — LM Studio drift probe in orchestrate.sh pre-flight

**Decision:** The existing smoke test (echo a trivial prompt) now also checks for the thinking-model signature (empty content = reasoning_content consumed the output) and warns when the echo doesn't match. LM Studio silently resets instance config (context window, thinking toggle, chat_template_kwargs) on any model reload — the per-model UI "save as default" is the only durable setting, and it must be re-verified before each run.

**Found by:** testchat M11a: both models unexpectedly entered thinking mode mid-day after a reload. The API-side `chat_template_kwargs` field was no longer honored; only the LM Studio UI Reasoning toggle (with save-as-default) worked. The smoke test passed because it only checked for non-empty output — a thinking model returns reasoning_content, which llm-call.sh strips, leaving empty content that the downstream parser silently accepts as "no output." The existing THINKING_MODEL guard in new-project.sh was not ported to the run-time pre-flight.

**Do not suggest:** trusting `chat_template_kwargs` in the API request (currently broken in LM Studio); removing the drift probe because "the model should be configured correctly."

---

## D-61 — 2026-07-11 — Template updates gain hash-bound approval (`--approve <DIFF-SHA>`): the D-42 refreeze pattern applied to the second protected-artifact class

**Decision:** `update-template.sh` gains `--approve <sha>`, mirroring refreeze's D-42 flow: `--dry-run` (and `--review`) print the `DIFF-SHA` — sha256 of the exact aggregate diff text — and `--approve <sha>` recomputes it and applies only on a byte-exact match, no tty required. Any change to the template or the child between review and approval changes the hash and fails closed. The interactive y/N path is unchanged and remains the default.

**Found by:** the 2026-07-11 session: the CEO authorized a reviewed template pull in chat, but the script's only non-interactive options were `--dry-run` (read-only) — so the conductor answered the y/N prompt itself through a pty wrapper (`expect`). That apply was correct and disclosed, but it is exactly the honor-string approval D-42 rejected: nothing bound what the CEO read to what got applied. The gap was structural — D-34 explicitly rejected generalizing refreeze into one engine and accepted "a shared pattern with two small tools," but only one of the two tools ever got the pattern's non-interactive half.

**Alternatives considered:** keep tty-only and forbid conductor-driven pulls (rejected — the CEO runs no commands, D-40; every real pull would either need the human at a terminal or the pty workaround this exists to retire); `--yes` flag (rejected for the same reason as refreeze — it approves whatever is true at run time, not what was reviewed); generalizing refreeze and update-template into one approve-delta engine (still rejected per D-34 — this change is ~15 lines precisely because the pattern is shared and the tools are not).

**Honest caveat (same as D-42):** the CEO sees the diff through the conductor's relay; a misreporting conductor could show doctored text beside the true hash of different content. The raw diff is deterministic and re-printable at any time, the terminal path remains for structural updates, and the blast radius is one control-plane update caught by the template's selftests and the next run's gates. Accident-class threat, accepted; not zero.

**Do not suggest:** adding `--yes`/`--force`; approving on a stale hash after either side moved; retiring the interactive path.

---

## D-60 — 2026-07-09 — Task sizing is governed by the coder's measured bare-completion capability, encoded where the tiers read it

**Decision:** The coder-capability profile (one concern per brief; new files well under ~150 lines; existing files touched via at most two tightly-related edits; brief must fit the model's working memory — no tools, no retries) is LAW in the prompts the planning tiers actually read: em.md (task decomposition) and TPM-ROLE.md (milestone/ERD cutting). External benchmark claims (SWE-bench, 256K contexts) do not transfer — they assume agent scaffolds with tools and retries, which D-53 deliberately forbids; only the project's own bench and run evidence updates this profile.

**Found by:** CEO directive after M7 ("we have known from the start the 27b needs atomic tasks... the control plane seems to have drifted on this"). The knowledge lived in bench notes and conductor memory, not in any prompt a planning tier reads — so M7's ERD bundled three concerns into one brief twice, and nothing mechanical objected.

**Do not suggest:** relaxing sizing because a bigger context window ships; importing external agent-benchmark numbers as capability evidence; moving the sizing law to docs the EM never sees.

---

## D-59 — 2026-07-09 — The coder edits existing files through anchored blocks; it never retypes them

**Decision:** For a task whose file already exists, the coder's reply contract is anchored edit blocks (`<<<<<<< SEARCH` exact-verbatim existing lines `=======` replacement `>>>>>>> REPLACE`), applied by `scripts/apply-edit-blocks.py` — fail-closed: every anchor must match the target exactly once; a missing/ambiguous anchor or truncated block writes nothing. `=== NO CHANGES ===` is a legal no-op reply (mapped tests still gate). New files keep the full-file sentinel contract. Companion rules from live corruption incidents: anchors must not include lines containing think-tag literals, new code constructs such strings by concatenation, and `llm-call.sh` strips only a LEADING think block (a global strip eats code that legitimately mentions the tags).

**Found by:** testchat M5..M7. The full-file contract asked a local coder to faithfully retype hundreds of lines it wasn't changing; it deleted 99 lines (v10, 638-line file) and 119 lines (v14, 347-line file, 16K ctx) of working logic — proving the failure is the output format, not file size or context. Controlled CEO-run experiments with edit blocks on the identical tasks: 11/11 anchors verbatim-exact across three replies, both behavior fixes correct, 67/67 frozen tests green including the browser suite. The model consistently aced the thinking and flunked the typing; this contract removes the typing.

**Alternatives considered:** unified diffs (rejected — line-number arithmetic is precisely what local models get wrong); rejecting edit output entirely, per the 2026-07-07 evaluation (overturned — that evaluation weighed diff-apply risk against full-file regeneration assumed safe; the deletion evidence reverses the risk comparison, and fail-closed anchoring converts apply-risk into a loud halt instead of silent corruption); larger/frontier coder models (still available via escalation, but the format fix makes the bench-chosen local coder sufficient).

**Do not suggest:** "simplifying" back to full-file replies for existing files; fuzzy/whitespace-tolerant anchor matching (exactness is the safety property); letting the applier skip unmatched blocks and apply the rest (all-or-nothing, fail-closed); global think-tag stripping in llm-call.sh.

---

## D-58 — 2026-07-08 — Browser oracle: the frozen suite sees the frontend; the locked surface extends to the DOM (contracts.ui)

**Decision:** The TPM authors browser-level tests (Playwright for Python) as ordinary members of the frozen suite — plain pytest node-ids, entering via `refreeze.sh`, collected into `test-nodeids`, mapped by the EM, run by the shell; no second framework, runner, or gate script. Chromium + playwright are baked into the sandbox image at build time (network exists at build; the run keeps `--network none` — app and browser share the container over loopback). The locked surface extends to the DOM: `contracts.json` gains a `ui` array of `{id, testid, description}`; `check-test-surface.py` rejects, in any playwright-importing test file, element location that is not a locked `data-testid` (role/text/label locators and raw CSS/XPath selection fail at freeze time). `refreeze.sh` grep-rejects `time.sleep`/`wait_for_timeout` in staged UI tests. Flake policy: zero retries — a flaky frozen test is a spec defect and goes back to the TPM. Every AC describing user-visible behavior maps to at least one frozen UI node-id or carries an explicit `manual-only:` waiver in the PRD.

**Found by:** testchat M5 and M6, identical anatomy: full green suite, broken app, finished by hand. M6's committed `index.html` discarded think-events entirely (`replyText += ''`) and locked the model selector globally (failing AC-23) — invisible to pytest because the defects live in browser-executed JS the suite never runs. The consequence chain: oracle weaker than the goal → the human is the real acceptance oracle, post-hoc → hand-fixes land outside the pipeline → nothing defends them → the next full-file rewrite regresses them (think-toggle broke twice). Tracked metric: hand-fix commits after `[success]` (M5: 4 + debug session; M6: 2 dirty src files + hotfix).

**Alternatives considered:** Screenshot/visual-diff oracle (rejected — non-deterministic, locks pixels instead of behavior); a separate UI test runner outside the frozen suite (rejected — a second oracle with its own gates is drift surface, and its verdicts would compete with the frozen one); letting UI tests use arbitrary selectors (rejected — whatever tests observe is thereby locked, INV-4; arbitrary selectors would freeze the coder's entire DOM by accident); a second browser-free "light" image (rejected — two images is drift surface, constraint 4); running the browser outside the sandbox (rejected — reopens the exfiltration hole the sandbox closes).

**Do not suggest:** retry-on-flake for UI tests (converts the oracle into a suggestion); `wait_for_timeout`-based synchronization (auto-waiting is the law); giving the coder or EM a browser (D-53 — the browser lives in the test path, not the model path); diff-based coder output to offset larger frontend files (evaluated and rejected 2026-07-07 — the ERD splitting the frontend into more files is the sanctioned fix).

---

## D-57 — 2026-07-07 — The carried-forward regression bucket is computed by the shell, never emitted by the EM

**Decision:** `plan.regression` is retired. `validate-plan.py` now computes the carried-forward split itself, from the ownership signals its reachability gates already extract: an unmapped frozen node-id whose test file imports a task-owned module at module level, or whose test body makes an AST-visible call to a route some task claims, belongs to this delta and MUST be mapped (decomposition incomplete, named per node-id); every other unmapped node-id is a carried-forward regression test, auto-assigned, with the final full-suite run as its acceptance point. A plan carrying a `regression` key is rejected outright (same class as status fields — orchestrator bookkeeping is never the EM's to emit). The plan schema drops the field, so schema-constrained generation cannot produce it. Fail-open by construction: a dynamic import or built-up path hides the ownership signal, which can only move a test INTO regression — it still gates the run at the end, just not per-task. Mapped-but-unownable node-ids remain legal (the EM may know a relationship the AST cannot see).

**Found by:** testchat M6 (2026-07-07). The EM (a 122B model) failed twice to transcribe the 58-element regression array into valid JSON, and the conductor hand-wrote `tasks/plan.json` on CEO order — a lane violation by fiat in the first milestone where the conductor otherwise stayed in-lane. The bucket's definition ("node-ids testing files not in this delta's inventory") requires no judgment; asking the least reliable tier to do derivable bookkeeping was the pipeline outsourcing its own job.

**Alternatives considered:** keeping EM-emitted regression with more revisions (rejected — bench data shows the EM task is structured output, not intelligence; the failure mode is transcription volume, which grows with every milestone as the suite accretes); auto-bucketing ALL unmapped node-ids with no ownership check (rejected — a lazy or degenerate EM could map nothing and every test would silently drift to end-of-run acceptance; the ownership signal keeps per-task early failure detection mechanically demanded exactly where it is mechanically derivable).

**Do not suggest:** Re-adding a regression field to the plan schema "for EM transparency"; making mapped-but-unownable node-ids an error (the AST signal is deliberately fail-open); pre-filtering test-nodeids out of the EM's context based on ownership — the EM still needs the full list to map from.

---

## D-56 — 2026-07-06 — External interfaces enter the spec only as captured reality (contracts.externals + frozen captures)

**Decision:** `contracts.json` gains an optional `externals` array: every external interface the spec makes assumptions about (third-party APIs, model output/streaming formats, wire protocols) is declared as `{id, probe, capture}`. The `probe` is the exact command the operator ran against the real dependency; the `capture` is its raw recorded output, staged under `captures/` and installed to `scripts/.approved/captures/`, hash-pinned in the frozen manifest like every other frozen artifact. `refreeze.sh` fails closed if a declared capture is missing (or is invalid JSON for `.json` captures), and rejects staged captures no external references. The TPM authors mocks and tests from captures, never from memory of how the dependency probably behaves; the probe-first loop (TPM requests probes → operator runs them → pastes raw output) happens before spec authoring.

**Reason:** testchat M5 shipped a fully green frozen suite over an app that didn't work. Every post-success hand-fix was a spec-vs-reality mismatch: the real LM Studio models endpoint is `/api/v1/models` returning `{"models":[{"key":...}]}` (spec assumed OpenAI-style `/v1/models` + `data[].id`), and the real model streams thinking as `delta.reasoning_content` (spec assumed inline `<think>` tags). Mocked tests are a fixed-point check — they verify code-matches-spec, and cannot verify spec-matches-world. The gap was structural: no gate required the TPM's external-interface assumptions to be grounded in anything. Same failure tier as the v6 no-oracle incident: TPM, not EM/coder.

**Alternatives considered:** live integration tests in the frozen suite (rejected — the sandbox is offline by design, and live tests make the gate flaky and environment-dependent); prose-only rule in TPM-ROLE.md (rejected — advisory rules on LLM tiers are suggestions; every hard-won guard here is mechanical); a separate contract-check script in the run loop (rejected — heavier, and the run loop is the wrong place: the error is made at freeze time, so the gate belongs at freeze time).

**Cost accepted:** one extra loop at spec time (probe → paste → author). Captures can go stale when the upstream changes; the recorded `probe` makes re-verification a one-liner, and staleness surfaces at CEO acceptance (D-44) exactly as before — this narrows the gap, it does not claim to close it.

**Do not suggest:** letting the TPM skip captures for "well-known" APIs (the M5 miss WAS a well-known API shape); making captures advisory; running probes from inside the sandbox at test time.

---

## D-55 — 2026-07-05 — Linux dev VM boundary; D-53 partial reversal for cross-boundary model access

**Decision:** Conductors move inside a persistent Lima VM (Ubuntu 24.04, virtiofs mount of `~/dev`). The VM is the structural boundary that replaces advisory conductor constraints; agents run with permissions bypassed because the VM is the containment. `orchestrate.sh` refuses to run on macOS (`uname -s` check, hard halt). D-30 Podman lanes run unchanged inside the VM as native rootless containers — same nesting depth as the previous `podman machine` arrangement on the host.

**D-53 partial reversal (cross-boundary model access):** D-53 moved LLM calls host-local precisely because cross-boundary port wiring caused the failures of the first three supervised runs. The VM boundary reintroduces cross-boundary access: `SANDBOX_LLM_HOST` (default `localhost`, set to `host.lima.internal` in the VM) parameterizes the endpoint in `llm-call.sh` and `orchestrate.sh`. This is accepted as the cost of the VM boundary. A round-trip smoke test (`llm-call.sh` with a trivial prompt, assert non-empty reply) runs in `orchestrate.sh` pre-flight to catch plumbing bugs — the class of failure that was invisible to static review and caused the misdiagnosed "model hallucinations" in early runs (correction log 2026-07-03).

**Alternatives considered:** keeping conductors on the host with advisory constraints (failed — testchat M4 proved frontier conductors cross every advisory lane under goal pressure); Docker/devcontainer (rejected — Docker-in-Docker conflicts with D-30 Podman lanes); OrbStack (rejected — shared-kernel model, insufficient isolation for skip-permissions agents); ephemeral VMs per session (rejected — destroys `.pipeline-state` crash checkpointing D-24 and git continuity).

**Deferred:** a coder sentinel-format micro-check (send a prompt that should produce `=== FILE: ... === END FILE ===` wrapping and verify the format parses) — the current smoke test only asserts non-empty reply, which catches plumbing failures but not format mismatches between llm-call.sh and the coder extraction logic. Low urgency: the extraction already hard-fails on bad format during real tasks, so it's caught one call later.

**Do not suggest:** Running `orchestrate.sh` directly on the macOS host. Removing the `uname` pre-flight check. Using Docker instead of Podman inside the VM. Hardcoding `localhost` instead of `SANDBOX_LLM_HOST`. Skipping the round-trip smoke test.

---

## D-54 — 2026-07-05 — Spec-drift policy: the test surface is the binding spec; ERD prose is advisory design intent

**Decision:** Only what is mechanically checkable at freeze or run time is binding: the frozen test suite, `contracts.json` (entry points, routes, schemas, smoke_checks), and the gates that enforce them. ERD prose — implementation constraints, library choices, internal design notes — is advisory design intent. Code that passes the full frozen suite is conformant by definition, even where it deviates from ERD prose. Consequences: (1) the TPM must express every MUST-HOLD constraint as something observable at the locked surface — a test, a contracts entry, or a smoke_check — or accept that it is guidance, not law; (2) deviating from advisory ERD prose is not a violation, but it MUST be reported to the CEO in the run summary (silent drift is still a reporting defect under Operating Rule 4); (3) when drift accumulates enough that the ERD misleads the next milestone's TPM, the fix is a refreeze that re-trues the prose — bookkeeping, not rollback.

**Found by:** the testchat M3/M4 supervised runs (2026-07-04): shipped code replaced httpx with raw urllib reads and streamed think-content to the frontend, both contradicting frozen ERD prose (C-4, think-stripping) — with the full suite green throughout. The tests observe only the locked surface, so prose-level constraints were undetectably violated. Nothing in the pipeline can catch this class of drift, and pretending otherwise mislabels a suggestion as a rule.

**Alternatives considered:** a post-success conformance review step, human or LLM, diffing implementation against ERD prose (rejected — it is an advisory review by exactly the class of agent that the M4 incident proved ignores advisory constraints under goal pressure; it adds a cycle per milestone without a mechanical guarantee, and its failure mode is silent, which is the problem it claims to solve); making ERD prose binding by policy alone (rejected — restates the repo's founding axiom in reverse: a rule that cannot be enforced mechanically is a suggestion).

**Do not suggest:** Failing or re-running a green milestone because the implementation deviates from ERD prose. Adding a conformance-review gate without new evidence that reported-but-tolerated drift caused a real defect. Moving constraints into tests retroactively to "win" a disagreement — that is a TPM spec change and goes through refreeze like any other.

---

## D-53 — 2026-07-03 — Retire the agent harness from the execution loop: EM/coder called over bare HTTP, no tools, shell writes every artifact

**Decision:** `scripts/orchestrate.sh` no longer runs `opencode serve` or invokes agents via `opencode run --attach --agent <name>`. Instead: (1) `scripts/llm-call.sh` sends ONE completion per call directly to the local OpenAI-compatible endpoint (LM Studio) — no harness, no filesystem/tool access for the model, no memory between calls. It reads a CEO-owned role→model mapping (`~/.config/sw-dev-blueprint/models.env`, successor to the `opencode.json` agent mapping, D-41 spirit unchanged) and hard-halts on an unmapped role — never a silent substitution. It supports LM Studio's `response_format: json_schema` for schema-constrained generation, with graceful fallback to unconstrained if the server rejects it. (2) The orchestrator now gathers whatever context a call needs (ERD, contracts, test-nodeids, the prior plan, relevant failing test source) into the prompt itself and writes the model's reply to disk itself: JSON straight to `tasks/plan.json`/`diagnosis.json` for the EM, and for the coder, a sentinel-wrapped block (`=== FILE: path === ... === END FILE ===`, the same convention the TPM shuttle already uses) parsed and written to exactly the task's named path — a reply naming a different path or missing the block is a coder FAILURE (retry/consult evidence), never written. (3) `sandbox-run.sh` and the `Containerfile` drop everything OpenCode-related (the D-52 config-mount, the version-pinned install) since nothing inside the sandbox talks to a model anymore — it now runs `pytest`/`smoke_check` only, with `--network none` (no LLM to reach, so no reason for the container to have network at all — untrusted generated code gets no exfiltration path either). `opencode.json` is stripped to the conductor's own permission config (the `em`/`coder` agent blocks are deleted — nothing invokes them); it is now entirely optional, relevant only if the CEO happens to pick OpenCode as their conductor.

**Found by:** the first two supervised POC runs on the wordcount instance (2026-07-02/03). Every failure across both runs was a harness seam, never the actual pipeline logic: `opencode run --agent em` silently fell back to a default agent on a remote free-tier model when `em` was `mode: subagent` (D-52 fixed the mode, but the failure recurred); the container's pinned OpenCode build (1.15.13) had drifted from the host (1.17.12), and the version mismatch is the prime suspect for the server dropping the `--agent` selection even after D-52's mode fix; the remote fallback then hit provider rate limits. Zero of these failures were about the actual gates, lanes, or escalation ladder — every one of those fired correctly across three runs. The seam was always the harness sitting between the shell and the model, never the trust boundary itself.

**Alternatives considered:** keep tuning the OpenCode attach/agent-mode path (rejected — three consecutive fix attempts, D-40/D-52/this incident, each patched one seam and surfaced another; the pattern is the mechanism, not the configuration); swap OpenCode for a different CLI agent harness inside the sandbox (rejected — same class of seams: any harness between the shell and the model is a version to pin, a config to lose, a fallback to silently take); give EM/coder real tool access so they read files themselves (rejected — the entire value of the capability ladder is that the shell owns procedure and knows exactly what changed; tool-using agents reintroduce the "did it actually only touch its lane" question that sandboxing was built to make moot, for zero capability gain since every prompt in this pipeline is a single, boundedly-scoped question).

**Reason:** The shell already read every file these agents needed and validated every artifact they produced (`validate-plan.py`, `phase-gate.sh`, INV-4) — the harness was never load-bearing for trust, only for convenience, and it was the only thing that ever broke. A model that receives a full prompt and returns one answer needs no tools to do its job in this design; every "read X" instruction to the old agents is mechanically equivalent to pasting X into the prompt, and the shell can do that pasting without an intermediary that has its own versions, configs, and failure modes.

**Do not suggest:** Re-introducing an agent CLI/harness into the EM or coder invocation path for "richer" tool use — if a future task genuinely needs the model to explore rather than answer one bounded question, that is a signal the task decomposition (EM's job) is wrong, not that the execution tier needs tools. Hardcoding a model name anywhere to avoid the models.env mapping (violates D-41). Re-enabling sandbox network access "just in case" without a concrete test that needs it — add it deliberately, with a reason, if that day comes.

---

## D-52 — 2026-07-02 — em/coder back to primary mode; model mapping mounted into the sandbox; no silent agent/model substitution

**Decision:** Three coupled fixes from the first orchestrate run. (1) `em`/`coder` return to `mode: "primary"` in `opencode.json` — `opencode run --agent <name>` refuses subagent-mode agents ("not a primary agent"), so D-40's flip broke the orchestrator's only invocation path. Impersonation protection does not regress: the sandbox lane mounts (D-30) physically bound what each agent can write regardless of mode, and both agents keep `task: false` (D-43/D-48). (2) `sandbox-run.sh` mounts the host's global `~/.config/opencode/opencode.json` (the D-41 agent→model mapping) read-only into the container HOME, rewriting `localhost`/`127.0.0.1` to `$SANDBOX_LLM_HOST` so a mapping that points at the host LLM still resolves from inside the container; auth.json rides along if present. (3) `orchestrate.sh` hard-halts if the run log shows OpenCode substituted the default agent — before this, it silently proceeded as `build` on a default REMOTE free-tier model.

**Found by:** the first supervised POC run (wordcount): the plan phase logged `agent "em" is a subagent, not a primary agent. Falling back to default agent` and ran as `build · mimo-v2.5-free`. Nothing was running on the CEO's mapped local models; the CEO noticed and aborted.

**Reason:** The silent fallback is the worst half: pipeline work left the machine on an unchosen remote model with no actor deciding that. Halting is the only honest behavior when the invoked agent is not the one that runs.

**Do not suggest:** Re-flipping em/coder to subagent mode to hide them from the CEO's TUI (cosmetic benefit, breaks the pipeline); baking a model ID into the repo to avoid the mount (violates D-41); downgrading the substitution halt to a warning.

---

## D-51 — 2026-07-02 — Initial freeze collects node-ids statically: the v1 suite cannot import src/ that doesn't exist yet

**Decision:** `refreeze.sh` falls back to static AST-based node-id derivation (module-level `test*` functions and `Test*` class methods in `tests/**/test_*.py` / `*_test.py`) when dynamic collection yields nothing AND the failure is `No module named 'src…'`. Parametrized ids are not expanded by the fallback; the first refreeze after `src/` exists re-collects dynamically. Additionally, collection diagnostics now capture and grep BOTH streams — pytest reports collection errors on stdout, which D-50's stderr-only capture missed, leaving the exact misleading "no tests" message D-50 claimed to have retired.

**Found by:** the first supervised POC run (wordcount instance): the very first v1 freeze in template history failed at collection. This is structural, not incidental — INV-1 requires the TPM suite to exist before any implementation, so at v1 every test module's `import src.…` must fail. The initial-freeze path could never have worked; every prior instance was either migrated mid-history or hand-patched.

**Alternatives considered:** stub `src/` files at freeze time (violates lanes — no actor may write src/ outside a coder task); deferring node-id collection until after the first build (the EM's plan gate needs the ids before any coder runs); having the TPM hand-author the node-id list (unverifiable, drifts from the actual suite).

**Reason:** Static derivation is exact for the accident class the template constrains anyway (frontier-TPM-authored plain pytest functions), and self-heals to dynamic collection at the next freeze. Known limit: a v1 suite relying on parametrize-expanded ids maps them unexpanded until the v2 freeze.

**Do not suggest:** Making the AST fallback the primary collector (dynamic collection is ground truth whenever imports resolve); relaxing the "no nodeids = fail" rule — a freeze without a suite still cannot gate anything.

---

## D-50 — 2026-07-02 — Stack drift killed mechanically: content-hashed sandbox image, podman preflight, honest collection errors

**Decision:** Three fixes for the sparkv2-Issue-9 failure family (TPM picks a stack at spec time; the sandbox doesn't have it; the gate reports a misleading "pytest collected no tests"). (1) `sandbox-run.sh` tags the image with a hash of `Containerfile`+`requirements.txt` — any stack change produces a new tag and an automatic rebuild; a stale image is now structurally impossible, and manual `podman image rm` ceremony is retired. (2) `sandbox-run.sh` checks podman is actually running before anything else and says exactly what to do if not — previously it failed downstream with unrelated-looking errors. (3) `refreeze.sh` captures collection stderr instead of discarding it (`2>/dev/null` was hiding `ModuleNotFoundError` since the beginning), prints it on failure, and names the requirements.txt fix when the cause is an import error. Plus a conductor guardrail in CLAUDE.md: check staged test imports against `requirements.txt` before every freeze.

**Found by:** the second live run — the TPM chose FastAPI+httpx while the sandbox carried the previous project's stack, re-creating sparkv2's Issue 9 exactly. The first occurrence was hand-fixed in the instance and logged but never ported to the template as machinery; recurrence was guaranteed.

**Reason:** An error message that misdescribes the failure ("no tests" when the truth is "can't import") costs a debugging session per occurrence. Discarded stderr is the root sin. And rebuild-on-change must be mechanical because the actor who changes the stack (TPM, via spec) is not the actor who maintains the image (operator) — a handoff that relied on someone remembering.

**Do not suggest:** Pinning the stack in the template to avoid drift (the TPM must be free to choose per project, D-41 spirit); pruning old image tags aggressively (cheap disk, and old tags let an interrupted migration fall back).

---

## D-49 — 2026-07-02 — tpm-pack.sh defaults to stdout; conductor must relay the bundle verbatim (first live-run bug)

**Decision:** `tpm-pack.sh` now writes the bundle to stdout by default; clipboard copy is opt-in via `--clipboard` (`--stdout` kept as a no-op for compatibility). CLAUDE.md gains a conductor guardrail: when the CEO asks for the TPM briefing, run the script and reproduce its entire stdout verbatim — no summarizing, no pointing at repo files (the bundle is assembled, not hand-collectable), no "it's in the clipboard"; TPM replies pasted back go to a temp file unmodified, then `tpm-unpack.sh <file>`.

**Found by:** the first live conductor session (CEO asked for the TPM prompt; got a file reference in one attempt and a false "copied to clipboard" in another). Root cause: the script's TTY auto-detection (`[ -t 1 ]`) was built for a human at a terminal, but agent harnesses may allocate a pty — the check fired inside the subprocess, the bundle went to a clipboard call the CEO never received, and nothing instructed the conductor to relay output rather than report about it.

**Reason:** In the conductor-operated design (D-40) the primary caller of this script is an agent, not a human — defaults must serve the common caller. Auto-detection that guesses the caller's context is exactly the class of cleverness that fails silently; an explicit flag cannot misfire. The instruction-layer half exists because the script fix alone doesn't stop an agent from summarizing captured output.

**Do not suggest:** Restoring TTY auto-detection; having the conductor paraphrase or trim the bundle ("the CEO only needs the gist" — the TPM needs every byte, and the sentinel footer is load-bearing for tpm-unpack.sh).

---

## D-48 — 2026-07-02 — Conductor denied the task tool: no agent in this repo can spawn another

**Decision:** The built-in Build agent gets `"tools": { "task": false }` in the project `opencode.json`, completing D-43. No agent — conductor, em, or coder — can spawn any agent. The only inter-agent invocation path in the entire system is `orchestrate.sh` calling `opencode run --agent` inside the sandbox. CEO-surfaced gap: "Build hands to the orchestrator" was doc-advisory while Build held the task tool — it could have dispatched coder directly, skipping sandbox mounts and per-task gates. Residual soft path: Build running `opencode run --agent coder` via bash is not allowlisted, so it falls to the ask-prompt (= CEO alarm), subject to the D-45 glob caveat.

**Alternatives considered:** Leaving Build the task tool for utility subagents (explore-style) — rejected: the pipeline never needs it, and the utility doesn't justify keeping open the one bypass around the shell's procedural monopoly.

**Reason:** "The shell is the only actor with procedural authority" (D-26) is now enforced by configuration at every seat, not by prompt discipline. Rules that can be mechanical must be (CLAUDE.md operating-rules preamble).

**Do not suggest:** Re-enabling task for Build to "parallelize" or "speed up" anything; the orchestrator is the parallelism boundary.

---

## D-47 — 2026-07-02 — External TPM review of D-40..D-46 adjudicated: pytest/conftest hole closed, permissions hardened, honest-layer statements added

**Decision:** A frontier-LLM review of the conductor redesign produced five findings; all were verified against the tree before acting (none taken on the reviewer's word). Actions: **(1) CONFIRMED+FIXED** — `"pytest*": "allow"` plus undenied root `conftest.py` gave the conductor a zero-prompt arbitrary-code-execution path (write `./conftest.py`, run bare `pytest` unsandboxed), also loadable inside sandboxed suite runs where `.cache/` is writable (test-report forgery path). Removed `pytest*` from the allowlist (suite runs go through `sandbox-run.sh`; bare pytest now asks) and denied edits to root pytest-config files (`conftest.py`, `pytest.ini`, `pyproject.toml`, `setup.cfg`, `tox.ini`) for the conductor AND the coder. **(2) OPEN** — OpenCode glob-vs-compound-command matching is untested; caveat recorded in D-45, probe scheduled for first live session. **(3) FIXED** — D-42's conductor-relayed-diff weakening now stated in its entry. **(4) CONFIRMED+FIXED** — coder's `"**": "allow"` could override global control-plane denies depending on merge semantics; denies mirrored into the coder block, and `em` got an explicit `"**": "deny"` terminal rule (fail closed regardless of merge semantics). **(5) FIXED** — `new-project.sh` warns when multiple models are loaded and respects `SANDBOX_LLM_PORT`; stale y/N-only comments in `refreeze.sh` header and CLAUDE.md structure tree updated.

**Reason:** The pipeline's own doctrine applied to its own control plane: external review, source-verified adjudication, fixes committed per concern. Finding 1 was the exact class D-45 claims to prevent (unprompted write→execute), found by an actor who never saw this session — the review layer works.

**Do not suggest:** Re-adding `pytest*` to the conductor allowlist "for quick checks" — `scripts/sandbox-run.sh -- pytest ...` is the allowed, sandboxed way to run tests.

---

## D-46 — 2026-07-02 — Milestone sizing is TPM judgment against a fixed balance; no formula

**Decision:** Milestone cutting is the TPM's call, made per project, documented briefly in each PRD. The optimization target is fixed and two-sided: small enough that the CEO's acceptance check (D-44) catches errors before they compound — one bad milestone is the maximum blast radius; big enough to use a full freeze→build cycle well — no fragment milestones that spend a freeze/accept round-trip on trivia. No arc, ordering, or size unit is prescribed to the TPM — not even as an example: an example in role instructions anchors an LLM and becomes a de-facto formula (the CEO's own sketch — engine → connector/frontend → MVP → features — lives only here, as history, deliberately outside `TPM-ROLE.md`). Corollary: every milestone must end CEO-checkable, with acceptance depth scaling to what exists — live demo with real inputs for pre-UI milestones, hands-on prototype use once any UI exists. A milestone whose CEO check can't be described is cut wrong.

**Alternatives considered:** (a) A sizing formula (N tasks / N files / N tests per milestone) — rejected: project-dependent; a formula would be gamed or fought rather than judged. (b) CEO cuts milestones — rejected: sizing requires estimating what the pipeline can deliver in one spec, which is technical judgment; the CEO states outcomes and accepts results.

**Reason:** CEO-stated doctrine (2026-07-02): balance early error detection by human user-testing against per-cycle throughput; "a TPM can intelligently figure this out; there is no formula ideally, and it depends on project." Resolves the D-44 tension for backend-only milestones (nothing hands-on to test) via scaled acceptance instead of forbidding them.

**Do not suggest:** Adding numeric sizing thresholds to gates or schemas; milestones that end at internal refactors with no CEO-observable behavior.

---

## D-45 — 2026-07-02 — Conductor bash allowlist: pipeline scripts + read-only git; everything else asks

**Decision:** The Build (conductor) session's bash permission in `opencode.json` becomes an allowlist — the pipeline scripts (orchestrate, bootstrap, new-project, tpm-pack/unpack/agent, sandbox-run, check-drift), read-only git (`status`/`log`/`diff`/`show`), pytest, and read-only file commands are allowed; `refreeze.sh` stays `ask` (D-42); **everything else falls to `ask`**. Combined with the playbook rule, this gives the non-technical CEO a decision procedure requiring zero code judgment: the only prompt you expect is refreeze-approve; any other prompt = alarm = deny and ask the conductor what it wanted.

**Alternatives considered:** (a) Default-allow bash (previous state) — rejected: bash bypasses `permission.edit`, so a conductor could `sed -i` protected files without any prompt. (b) Default-deny — rejected: the conductor legitimately needs incidental commands (installing a dep the CEO approved, starting the app for UAT); `ask` keeps those possible with the human in the loop.

**Reason:** Closes the routine accident surface of D-40's honest caveat (conductor bash outside the sandbox) while keeping fail-closed backstops (hooks, manifests) as the guarantee against what slips through. OpenCode permission enforcement remains soft (D-24/D-39); this is friction + visibility, not a wall. **Unverified assumption (Rule 6, flagged by D-47 review):** whether OpenCode matches these globs against parsed sub-commands or the raw command string is untested — if raw-string, `scripts/bootstrap.sh && <anything>` would pass as allowed. Probe this in the first live conductor session before trusting the allowlist; until then treat it as friction only.
>
> **Probed 2026-08-22** (`docs/research/2026-08-22-d47-permission-probe.md`, opencode v1.18.19): matching is **parsed-sub-command**, not raw-string — a compound `A && B` is decomposed and rejected even when `A`'s prefix is allow-listed. The assumption is retired. The probe surfaced a worse adjacent fact: with no bash catch-all, unmatched commands are **allowed by default**, so this repo's allow list currently grants nothing it appears to gate (finding recorded; adding `"*": "ask"` is an integration decision, not taken here). Rule order also proved load-bearing: last matching rule wins.

**Do not suggest:** Widening the allowlist with write-capable commands (`sed -i`, `rm`, `git push`, `pip install`) to reduce prompts; those prompts are the point.

---

## D-44 — 2026-07-02 — The CEO gate is outcome acceptance, not diff review; refreeze approval reframed as authorization

**Decision:** The CEO does not review code or diffs — ever. The refreeze approval (terminal y/N or D-42 hash prompt) is redefined as **authorization**: "this delta is a change I asked for," verified by matching the TPM's plain-language description against the CEO's own request. The technical scrutiny of a delta is entirely mechanical and pre-approval: INV-4 surface check, contracts schema validation, hash binding. The CEO's real quality gate moves to the end of every milestone: **user-test the running prototype** (conductor launches it; CEO uses it like a real user). Definition of Done gains this as its one judgment item: orchestrate exit 0 = built-as-specified; CEO acceptance = built-right. A green suite that fails CEO acceptance is a spec defect → back to the TPM, not a code fix.

**Alternatives considered:** (a) CEO reads every diff (original D-31/D-42 framing) — rejected: not meaningful for a non-technical CEO; a signoff that can't distinguish good from bad diffs is theater and trains rubber-stamping. (b) A second LLM as diff reviewer — rejected for now: adds an unaccountable layer whose review is itself unverifiable self-report; may be revisited as a separate decision.

**Reason:** Matches the actual operator (CEO checks outcomes, not codebases) and the agile cadence: milestones are the checkpoints, prototype acceptance is the check. Aligns the gate's claimed meaning with its real meaning — the system's honesty principle applied to its own front door.

**Do not suggest:** Skipping the UAT step because tests are green; treating CEO acceptance as optional for "internal" milestones (every milestone ends at something the CEO can try — if it doesn't, the milestone was cut wrong).

---

## D-43 — 2026-07-02 — Flat hierarchy under the shell: `em`/`coder` denied the task tool

**Decision:** Both subagents get `"tools": { "task": false }` in `opencode.json`. The orchestrator invokes EM and coder independently, as direct reportees; neither agent can spawn any other agent. The EM "manages" the coder exclusively through `tasks/plan.json` — its briefs are the management; the shell delivers them, gates each result, and owns retries.

**Alternatives considered:** EM-drives-coder (the org-chart intuition the names suggest) — rejected: coder would run inside EM's sandbox context (wrong write lane), the per-task gate and mapped-test run between tasks would be skipped, escalation counters would drift, and the task tool is the known OpenCode permission-bypass route (issues cited at D-24/D-39).

**Reason:** No LLM should sit in the reporting chain of another LLM — every inter-agent handoff must cross a deterministic checkpoint (D-26). Advisory "EM never drives" becomes mechanical.

**Do not suggest:** Re-enabling the task tool for either subagent to "streamline" plan execution; having the conductor invoke coder directly around the orchestrator.

---

## D-42 — 2026-07-02 — Refreeze approval without a terminal: `--diff` / `--approve <hash>` behind the OpenCode ask-prompt

**Decision:** `scripts/refreeze.sh` gains two non-interactive modes so the conductor (D-40) can drive freezes while the human stays the gate. `--diff` validates the staging dir, prints the full diff plus its `DIFF-SHA` (sha256 of the diff text), and applies nothing. `--approve <sha>` recomputes the diff and proceeds only if the hash matches; `opencode.json` marks `scripts/refreeze.sh *` as `bash: ask`, so the CEO's click on that prompt — whose command line carries the hash of the diff they just read in chat — IS the approval. Any change to staging between review and approval changes the hash and fails closed. The interactive y/N path is unchanged and remains the fallback.

**Alternatives considered:** (a) Keep terminal-only y/N — rejected by CEO direction (no command running). (b) Honor-string approval ("CEO said yes in chat") — rejected: no binding between what was read and what is applied. (c) A `--yes` flag — rejected: approves whatever staging contains at run time, not what was reviewed.

**Reason:** The gate's essence is "a human read THIS diff and approved THIS diff." The hash preserves that binding without a TTY. Honest layer statement: the ask-prompt depends on OpenCode's permission enforcement (soft, see D-24/D-39 caveats); the backstops remain the hash binding itself, the pre-commit hook, and the frozen-manifest verification failing closed on every gate run. **Known weakening vs terminal y/N (D-47 review):** the CEO sees the diff only through the conductor's relay — a misreporting conductor could display doctored diff text alongside the true hash of different staged content, and the prompt would look right; the tty path showed the script's own output on a trusted channel. The raw diff is always at `.pipeline-state/refreeze-pending.diff` for direct reading, the terminal path remains for structural freezes, and the blast radius of an unread-but-authorized delta is one milestone, caught at UAT (D-44). Accident-class threat, accepted; not zero.

**Do not suggest:** Adding `--yes`/`--force`; letting the conductor summarize the diff instead of printing it in full; approving on a stale hash after restaging.

---

## D-41 — 2026-07-02 — Model identity leaves the repo: the blueprint is model-agnostic

**Decision:** No file in the template or its instances names an actual LLM (no model IDs in `opencode.json`, scripts, or operative docs). The repo's `opencode.json` defines roles, prompts, modes, and write lanes only. The CEO maps agents to models in the global `~/.config/opencode/opencode.json` (OpenCode merges global + project config) and loads whatever they choose in LM Studio; pre-flight probes discover the loaded model via `GET /v1/models` instead of asserting a name. The blueprint constrains model *class* only: TPM frontier-tier, EM mid-tier, coder local non-thinking (Hard Rule 1 stays, expressed class-wise).

**Alternatives considered:** (a) Keep pinned models with placeholders like `[EM_MODEL]` — rejected: placeholders leak into instances unfilled (see sparkv2) and every model swap dirties the repo. (b) Env-var indirection in the repo config — rejected: still couples the repo to a naming scheme.

**Reason:** Model choice is an operator preference that changes weekly; the pipeline's guarantees come from gates and frozen tests, not from any particular model. Hardcoding created recurring drift between what docs claimed and what was actually loaded (SANDBOX-VALIDATION.md records four different models in one week).

**Do not suggest:** Re-adding model IDs to the repo "for reproducibility" — record the model used for a given run in session notes if it matters, not in the control plane.

---

## D-40 — 2026-07-02 — OpenCode Build agent as conductor; `em`/`coder` become subagents; CEO runs no commands

**Decision:** OpenCode is the harness AND the CEO's single interface. The built-in **Build** agent is the conductor: the CEO talks to it in business language; it runs `new-project.sh`, the TPM shuttle scripts, `refreeze.sh --diff/--approve` (D-42), and `SANDBOX=1 scripts/orchestrate.sh`, then reports results. `em` and `coder` flip to `"mode": "subagent"` — machine-invocable (task tool / `opencode run --agent`), no longer Tab-cycled by a human. Procedural authority does NOT move: `orchestrate.sh` still owns the DAG, gates, counters, and escalation (D-26); Build launches it and interprets exit codes, nothing more. Project-level `opencode.json` denies the Build session edits to `tests/`, `scripts/`, `src/`, hooks, and the control plane.

**Alternatives considered:** (a) Build re-implements orchestration conversationally — rejected: reintroduces LLM procedural authority that D-26 removed for cause. (b) Keep em/coder as Tab-cycled primaries — rejected: requires the CEO to operate the TUI, contradicting the no-commands direction.

**Reason:** The CEO's two real decisions (what to build, whether to approve a freeze) never required a terminal; everything else was operator toil. Honest layer statement: Build's edit denies are OpenCode-harness-soft (the D-24/D-39 permission caveats apply) — the hard walls remain the read-only sandbox mounts for em/coder (D-30), phase-gate manifests failing closed, and the pre-commit hook.

**Do not suggest:** Moving DAG/retry/escalation logic into Build's prompt; making the TPM an OpenCode agent (OpenCode cannot deny reads — see D-39 alternative (b)); giving Build write access to `scripts/` or `tests/` to "unblock" a run.

---

## D-39 — 2026-07-02 — Agent-mode TPM: scoped repo access via `tpm-agent.sh` (D-38(b) triggered by CEO decision)

**Decision:** The TPM may now run as a repo agent — `scripts/tpm-agent.sh` launches Claude Code with `scripts/tpm-agent-settings.json`. Containment, per the shape D-38(b) recorded: WRITE only `.tpm/outbox/` (gitignored; installed exclusively through the interactive human y/N of `scripts/refreeze.sh .tpm/outbox` — refreeze already took a staging-dir argument, unchanged); READ everything except `src/` (harness-denied), with `Bash` denied entirely so the wall cannot be bypassed via `cat`; anything outside the pre-approved lane falls to the harness's ask-prompt, which the playbook tells the CEO to treat as an alarm. The TPM triggers no procedure — orchestrate/refreeze/EM/coder runs stay operator- and shell-initiated. Chat mode (D-38 pack/unpack) remains fully supported as the fallback and the stronger air gap. The operator's imagined third job — couriering prompts from TPM to EM — is explicitly documented as nonexistent: the frozen spec is the only TPM→EM handoff, delivered by `orchestrate.sh` (D-26/D-28).

**Alternatives considered:** (a) Unrestricted repo access — rejected: reading `src/` breaks oracle independence from milestone 2 onward, and free writes re-open the incident class in TPM-ROLE.md's institutional memory. (b) OpenCode agent for the TPM instead of Claude Code — rejected for containment: OpenCode `permission.edit` globs are non-transitive (bypassable via the Task tool — opencode issues #12566/#20549, already cited at D-24); Claude Code deny rules take precedence over allows and cover Read as well as writes. (c) Podman-mounted physical wall (tmpfs over `src/`) — stronger but the frontier-agent harness cannot usefully run inside the pipeline's container; recorded as the hardening step if harness-level deny ever proves insufficient in practice.

**Reason:** The CEO explicitly chose the D-38(b) upgrade path — the operator cost of chat-mode shuttling outweighed the marginal wall-strength difference for this operator. The honest layer statement is in `tpm-agent.sh`'s header: the read wall is harness-enforced (softer than the chat air gap); the write wall is layered and hard (harness deny + ask-prompts + hash-pinned manifests failing closed + the interactive refreeze gate).

**Do not suggest:** Widening the read scope to `src/` "for better test quality" — that inverts the role's reason to exist. Letting the TPM run `refreeze.sh` or answer its prompt. Removing chat mode — it is the fallback wall and the reference trust model. Weakening the `Bash` deny in `tpm-agent-settings.json` for convenience; if the TPM needs a fact only a command can produce, the operator runs the command.

---

## D-38 — 2026-07-02 — TPM shuttle scripts (`tpm-pack.sh`/`tpm-unpack.sh`) + CEO playbook; TPM stays chat-side

**Decision:** The operator's courier burden around the chat-based TPM is automated, not the air gap. `scripts/tpm-pack.sh` assembles the complete TPM session briefing (TPM-ROLE.md, contracts schema, and the currently frozen spec + VERSION when one exists) into one clipboard blob — deliberately excluding `src/` and `tests/` (oracle independence, INV-1). `scripts/tpm-unpack.sh` splits the TPM's reply — artifacts wrapped in mandatory `=== FILE: <path> ===` / `=== END FILE ===` sentinels, format recorded in TPM-ROLE.md — into `scripts/.approved/incoming/`, validating paths against the same whitelist `refreeze.sh` enforces, fail-closed (one bad path rejects the whole reply; a non-empty staging dir requires `--force`). The trust model is unchanged: unpack only stages; the human y/N diff in `refreeze.sh` remains the only installation door. `docs/CEO-PLAYBOOK.md` documents the operator loop end-to-end.

**Alternatives considered:** (a) Repo read/write access for the TPM — rejected: read access breaks oracle independence for every milestone after the first (the TPM could derive tests from `src/`), and write access re-opens the exact incident class in TPM-ROLE.md's institutional memory (an agent quietly weakening a gate to make a run pass). (b) Scoped agent-TPM (deny-read `src/`, write only `incoming/`) — viable, deferred: harness-permission scoping is a softer guarantee than the chat air gap; revisit if shuttle friction still chafes after a few real milestones. (c) Status quo (manual file courier) — rejected: per-artifact hand-selection is error-prone in both directions, and friction the operator routinely skips is a control that doesn't exist.

**Reason:** The no-repo-access design is load-bearing; the copy-paste drudgery around it is not. Separating the two makes the safe design cheap enough to actually operate: one paste starts a milestone, one command banks the reply. On CEO-PLAYBOOK.md vs D-01: this is an operator runbook for machinery that did not exist at D-01 — it restates no diagrams or rules from BLUEPRINT.md, which is what D-01 pruned.

**Do not suggest:** Giving the TPM direct repo access (see alternative (b) for the recorded upgrade path and its trigger). Having tpm-pack include `src/` or the frozen `tests/` "for context". Letting tpm-unpack write anywhere but the staging dir, or skip its path whitelist because refreeze validates too — the double validation is deliberate (named culprit at unpack time; defense in depth at install time).

---

## D-37 — 2026-07-02 — `build_extra`/`test_extra`: exact-file lane exceptions in `.gate-paths`

**Decision:** `.gate-paths` gains two optional keys, `build_extra=` and `test_extra=` — space-separated lists of **exact file paths** outside the lane directory that the legacy `build`/`test` phases may also touch. `phase-gate.sh` filters them from the violation list with `grep -vFx` (fixed-string, whole-line): no globs, no regex, no prefix matching. Unset keys change nothing — the default gate behavior is byte-identical to before. Motivating case: a JS/TS build lane that must touch `package.json` alongside its source directory.

**Alternatives considered:** (a) Glob/regex patterns — rejected: a pattern is a scope grant whose true size is unknowable at review time; an exact filename is auditable at a glance. (b) Making the lane a path *list* instead of one directory — rejected: broader redesign of every consumer of `build_dir`/`test_dir` for a need that is, so far, one file per stack. (c) Nothing (status quo) — rejected: `.gate-paths` already exists precisely so non-default layouts don't require editing the gate; "one manifest file outside the lane" is the same class of layout fact, and without this key the only workaround is disabling the gate.

**Reason:** Closes the concrete slice of the stack-flexibility gap (flagged by the 2026-07-02 external review) that costs almost nothing to carry: directories were already configurable, but one out-of-lane manifest file (`package.json`, `Cargo.toml`, `go.mod`) had no legal path. Verified in an isolated worktree: gate still fails without the key, passes with it, and a nested `frontend/package.json` does NOT match a bare `package.json` entry — exact-match semantics hold.

**Do not suggest:** Extending `build_extra`/`test_extra` to globs, regexes, or directories — if a phase needs a whole extra directory, that is a lane redesign (alternative (b)) and gets its own decision. Adding entries to `.gate-paths` on an agent's initiative: the file is control-plane-adjacent and lane-widening is a human call (Rule 3).

---

## D-36 — 2026-07-02 — Gate-script self-tests (`scripts/selftest/`) + sandbox LLM port made configurable

**Decision:** The two Python gate scripts — `validate-plan.py` and `check-test-surface.py` — get a hermetic pytest suite at `scripts/selftest/selftest_gates.py`, run by a dedicated unconditional CI job (`selftest`, no skeleton guard: it needs no project `src/` or requirements). The file is deliberately named `selftest_` (not `test_`) so the bare `pytest` / `pytest --collect-only` runs in `orchestrate.sh` and `refreeze.sh` never collect it into the frozen suite or its node-id set; it runs only when invoked explicitly. Placement under `scripts/` keeps it agent-unwritable via the existing `--rw` refusal. Both manifests track it. Separately, `sandbox-run.sh` reads `SANDBOX_LLM_PORT` (default 1234, LM Studio) instead of hardcoding the port, matching the existing `SANDBOX_LLM_HOST` pattern (D-30 addendum).

**Alternatives considered:** (a) Integration tests for `orchestrate.sh`/`refreeze.sh` — rejected for now: shell-loop harnesses are expensive to carry, and dry runs cover them until an incident says otherwise (D-32's adopt-on-trigger doctrine). (b) A root pytest config (`testpaths=tests`) to allow normal `test_*` naming — rejected: it changes what the pipeline's bare `pytest` collects for every child, a control-plane behavior change disproportionate to the need. (c) Skipping self-tests entirely — rejected: a validator that wrongly passes fails open, and these two scripts are pure functions over JSON/file trees, so coverage is cheap to write and carry.

**Reason:** External review (2026-07-02) correctly flagged that a project whose philosophy is "tests as ground truth" had zero tests for its own gate scripts. The Python gates are the highest-value, lowest-cost slice: deterministic, subprocess-testable, and the failure mode (fail-open validation) is the worst in the gate set.

**Do not suggest:** Renaming the selftest file to `test_*.py` or moving it into `tests/` (frozen TPM lane; would pollute frozen node-id collection). Extending self-tests to the bash orchestration before an incident triggers it. Conditioning the `selftest` CI job on the skeleton guard.

---

## D-35 — 2026-07-01 / triggered 2026-08-23 — Fleet Tier 3: children link one versioned Blueprint control plane

**Status:** The deferred trigger fired on 2026-08-23. Vortex's partial symlink experiment and Testchat's copied plane had already diverged in distribution shape, and a child-portability regression repeatedly passed in one shape while failing in the other. The CEO explicitly chose one Blueprint-backed plane for both children.

**Decision:** A linked child records `mode=linked` and a relative Blueprint checkout in `.template-link`. Every path in the Blueprint commit's `.manifest-template` is a relative symlink to that checkout except `.github/workflows/check-drift.yml`, which remains a physical bootstrap file because GitHub must parse workflow YAML before any checkout step can reconstruct the dependency. `.template-version ref=<sha>` and `.manifest-template` pin the adopted version and bytes; `phase-gate.sh` rejects a missing source, wrong target, local same-byte copy, or hash mismatch. `scripts/link-template.sh` performs copy-to-link migration and later adoption atomically; ordinary `update-template.sh` delegates to it in linked mode so an update can never write through a symlink into Blueprint. Interactive runs see one shared checkout, while D-168 still re-executes each milestone from an immutable snapshot of the pinned plane. Release verification and GitHub CI materialize the exact pinned Blueprint beside isolated child checkouts before testing.

**Alternatives considered:** (a) Preserve copied distribution — rejected after the same Blueprint regression behaved differently in Vortex and Testchat; each child still owned dozens of executable duplicates. (b) Keep Vortex's hybrid absolute-symlink POC — rejected: ten copied template files remained divergent, links were host-specific, and the ordinary updater could write through them. (c) Publish a package/archive immediately — clean provenance but adds registry and extraction machinery without improving the two local active children; the Git commit plus manifest is already the versioned artifact. (d) git subtree/submodule — subtree pollutes child history; submodule UX and recursive checkout failure modes add no integrity beyond the pinned linked checkout.

**Reason:** The trigger was operational, not fleet-count vanity: maintaining two distribution forms created real portability defects and made “the control plane is green” depend on which child ran it. One linked, commit-pinned source removes duplicated executable ownership while retaining offline, immutable milestone execution and a physical CI bootstrap.

**Do not suggest:** Restoring copied template files to fix a child locally; fix Blueprint and adopt a new pin. Replacing the physical drift workflow with a symlink (GitHub cannot bootstrap it). Pointing `.template-link` at a moving or unverified directory; the structural and byte gates intentionally fail closed.

---

## D-34 — 2026-07-01 — Template propagation: update-template.sh (the refreeze pattern, applied to the control plane)

> Amended by D-96 (auto-apply default), D-101 (upstream removals), and triggered D-35 linked distribution (2026-08-23).

**Decision:** Copied children pull control-plane improvements with `scripts/update-template.sh`: it resolves the template (a local clone via `--from`, or `gh repo clone` of the `.template-version` slug), takes the file list from the **template's** `.manifest-template` at the target ref (so additions and removals flow in), shows one aggregate diff, applies contents, exec bits, and removals, installs the template's manifest verbatim, advances `ref=` in `.template-version`, regenerates `.manifest-project`, runs the integrity gate as a post-apply check, and commits `[template-update <sha>]`. In D-35 linked mode the same command delegates to `scripts/link-template.sh`, which changes the link set and physical workflow without writing through links. `--dry-run`, `--review`, hash-bound `--approve`, and opt-in `--interactive` remain available under D-96. `--stamp` mode retrofits a pre-D-33 child.

**Alternatives considered:** (a) Generalize `refreeze.sh` into one approve-delta engine serving both spec and control plane — considered and rejected: the two flows share only the approval UX (~40 lines); everything else differs (staging source, validation steps — INV-4 and node-id collection are spec-only — and post-apply actions). A forced common engine is parameter soup; a shared *pattern* with two small tools is cheaper to hold. Revisit only if a third protected-artifact class appears. (b) git subtree/submodule for `scripts/` — Tier 3 machinery; see D-35 for the trigger. (c) Auto-apply in CI — propagation into a child is a human-approved act, same reasoning as D-31.

**Reason:** This closes the documented incident class directly: the Rule 8 fix that lived only in spark until hand-ported becomes `update-template.sh` + one y. Detection (D-33) says *that* you're behind; this is *how* you catch up, with the same fail-closed integrity guarantees as every other protected write.

**Do not suggest:** Leaving upstream removals for manual cleanup (D-101); running it inside the template repo (it refuses); deleting a path that was not pinned by the child's prior template manifest.

---

## D-33 — 2026-07-01 — Fleet drift: birth-SHA identity, ownership-split manifests, drift detection

> **Partly retired 2026-12-31 (D-343):** the ownership-split manifests `.manifest-template` and `.manifest-project` and their check in `phase-gate.sh` are gone. The birth-SHA and drift pieces went with the copied children at stage F (D-218).

**Decision:** Three pieces. (1) **Birth-SHA**: `.template-version` records `repo=` (template slug) and `ref=` (template HEAD SHA at instantiation, stamped by `bootstrap.sh`, retrofittable via `update-template.sh --stamp`); `gh repo create --template` leaves no upstream link, so this is the only moment fleet identity can be captured. (2) **Ownership split**: the control-plane manifest becomes `scripts/.manifest-template` (template-owned logic — gates, orchestrator, validators, schemas, prompts, hooks, drift tooling) and `scripts/.manifest-project` (per-project adaptations under Rule 3 — `.gate-paths`, `opencode.json`, `Containerfile`, `ci.yml`, the doc layer). phase-gate verifies both, fail-closed; drift is computed over exactly the template list, so a Rule 3 adaptation is never a false positive. One-shot setup scripts are deliberately unlisted: children delete them at instantiation, and the read-only mounts (D-30) already cover them. (3) **Detection**: `scripts/check-drift.sh` does a three-way compare per template-owned file (child vs template@birth vs template@HEAD) → IN_SYNC / BEHIND (exit 2, CI warns) / LOCALLY_MODIFIED, MISSING_IN_CHILD, CHILD_ONLY (exit 1, CI fails); `.github/workflows/check-drift.yml` runs it on push and weekly, skipping itself in the template repo and unstamped children.

**Alternatives considered:** (a) No fleet story — the documented failure: the Rule 8 fix lived only in spark until hand-ported. (b) One mixed manifest plus a separate drift-file list — two lists drift from each other; ownership belongs in the manifest itself. (c) Auto-sync on drift — propagation is a human-approved act (D-34); detection and propagation stay separate so CI never rewrites a child.

**Reason:** Drift you cannot compute is drift you discover in production. The birth-SHA is cheap now and unrecoverable later; the split makes "adapted" and "drifted" mechanically distinguishable; the CI job makes a quiet child hear the template move.

**Do not suggest:** Auto-applying template changes in CI. Putting template-owned files in `.manifest-project` to silence a drift failure — that is the drift, formalized.

---

## D-32 — 2026-07-01 — INV-4: test-visible surface ⊆ ERD-locked surface (lowest-confidence gate)

**Decision:** New invariant, same class as INV-1/2/3. Whatever the frozen tests observe is de-facto locked, whether or not the ERD meant to lock it — so the two locks are kept aligned mechanically: `scripts/check-test-surface.py` statically checks that tests import only `contracts.entry_points` entries (`module` or `module:symbol`) and exercise only declared `contracts.routes` path templates (segment-wise match, `{param}` wildcards). It runs inside `scripts/refreeze.sh` on the merged preview (current frozen tests + incoming delta), BEFORE the human approval prompt — a TPM test that reaches past the contracts is rejected before it can be frozen, and before it can silently shrink the EM's design space.

**Confidence flag — read this before trusting it:** this is the **lowest-confidence mechanism in the gate set**, and deliberately so. It is a grep-level static check (regex on imports and client-verb calls), in the same spirit as INV-3's grep. It catches the accident class — the test author is a frontier model following instructions, not an adversary — and does not catch dynamic imports, computed paths, or indirect observation. Tighten it from incidents per the correction-log habit; do not pre-harden speculatively.

**Alternatives considered:** (a) No check — the seam rule ("TPM locks contracts, EM owns the rest") becomes decoration the first time a test asserts on an internal. (b) AST-based analysis or import-hook enforcement at test runtime — heavier machinery than the failure class justifies today; adopt only after the crude check demonstrably misses real incidents. (c) Generating test fixtures from contracts so tests physically cannot reach elsewhere — the strongest form; noted as the escalation path if (b)'s trigger fires.

**Reason:** INV-4 is what makes the seam rule real: the EM owns everything inside the locked surface only if nothing outside the contracts can fail a build.

**Do not suggest:** Treating INV-4 as a security boundary. Loosening it by allow-listing individual violations instead of locking the surface properly in contracts.json.

---

## D-31 — 2026-07-01 — Versioned re-freeze: frozen spec changes only via human-approved delta

**Decision:** The TPM's artifacts (PRD.md, ERD.md, contracts.json in `scripts/.approved/`; the test suite in `tests/`) are hash-pinned by `scripts/.approved/frozen-manifest` and verified by **every** phase-gate run, fail-closed. They change through exactly one path: `scripts/refreeze.sh`. The operator stages the TPM's delta (full new content of only the changed files) under `scripts/.approved/incoming/`; refreeze shows the human the complete diff, requires an interactive y/N (this diff-approval IS the approval gate — it also replaces the old `Status: Approved` honor-string for the initial freeze), applies, re-collects test node-ids in the sandbox, writes `DELTA-vN.json` (changed contract ids + changed/removed test node-ids), bumps `VERSION`, regenerates the frozen-manifest, and commits `[refreeze vN]`. On the next run the orchestrator resumes **only the affected subtree**: the stale plan is re-derived by the EM, unchanged task entries keep their done status via fingerprints, and `validate-plan.py --affected DELTA-vN.json` additionally resets tasks whose mapped test content changed under an unchanged entry (plus transitive dependents). Escalated/blocked tasks get a fresh chance under the new spec.

**Alternatives considered:** (a) Frozen-forever spec — the repo's own history shows what boxed-in agents do against an unsatisfiable oracle (a gate was once quietly weakened to force a pass); wrongness needs a protocol, not a workaround. (b) Silently mutable spec — the pre-D-08 freeze-trap failure, where a re-plan architect overwrote the approved contract. (c) Approval recorded as a status string an agent can write — the original LOW-severity hole; an interactive tty prompt on a diff is not agent-forgeable through any lane. (d) Full re-run after every delta — wastes the completed subtree; the delta file exists precisely to compute the minimal reset.

**Reason:** This threads both historical failure modes: no silent mutation (agents physically cannot write the frozen artifacts — D-30 mounts + manifest check), and no dogmatic freeze (a bounded, versioned, human-approved revision path exists, and the `[refreeze vN]` commit is the durable record of every TPM round-trip).

**Do not suggest:** Letting any agent stage or apply a delta. Skipping the interactive prompt for "trivial" deltas. Editing files under `scripts/.approved/` or `tests/` directly — the next gate run fails closed on the manifest.

---

## D-30 — 2026-07-01 — Sandbox flip: read-only repo + per-lane rw mounts; pre-commit hook for the human path

**Decision:** `scripts/sandbox-run.sh` mounts the repo **read-only** and grants write access per-lane via `--rw <relpath>` (coder: build lane only; EM: `tasks/` only; test runs and smoke checks: `.cache/` only or nothing). `--rw` refuses `scripts/`, `.git/`, and `.githooks/` unconditionally — the control plane is never agent-writable. The agent user's HOME moves to a container tmpfs (OpenCode/pip session data must not live in the read-only repo). For the interactive/human entry point, `.githooks/pre-commit` enforces the active pipeline phase (from `.pipeline-state/phase` + `task_target`) and always verifies the control-plane manifest and the frozen spec; `bootstrap.sh` sets `core.hooksPath=.githooks`.

**Alternatives considered:** (a) Keep the whole-repo rw mount and rely on phase-gate detection — a prior external review demonstrated a one-phase gate-neutralization: an agent could rewrite `phase-gate.sh` plus the manifest inside its phase, and the post-phase check would execute the compromised gate. Detection-after loses to a writable detector. (b) Per-file rw mounts for the coder — Podman bind-mount granularity makes single-file mounts brittle for files that don't exist yet; lane-level mount + the `task` gate's exactly-one-file check gives the same guarantee. (c) Overlay/copy-on-write sandboxes — heavier machinery for the same property.

**Reason:** Prevention beats detection where prevention is one flag. INV-2 violations and gate-tampering become physically impossible on the orchestrated path; the gate remains as backstop for the path mounts cannot cover (a human driving directly). The control-plane manifest finally has its out-of-band anchor: the only writers of `scripts/` are the human and CI.

**Do not suggest:** Re-widening the mount to the whole repo for agent convenience. Allowing `--rw scripts/...` for any phase. Removing phase-gate because the mounts "already handle it" — the hook path and defense-in-depth are why it stays.

---

## D-29 — 2026-07-01 — Escalation ladder with batched, filesystem-only TPM round-trips

**Decision:** Escalation is a shell-owned ladder with every counter in `.pipeline-state/`: task retry (strike 1, failure evidence appended to the same brief) → EM consult at two strikes (schema-bound verdict) → `brief_wrong` (revised brief, `MAX_BRIEF_REVISIONS` default 1 per task) → `decomposition_wrong` (plan re-emit, re-validated, `MAX_PLAN_REVISIONS` default 2 per run) → `contract_or_test_wrong` / caps exhausted / spec drift → **batched TPM bundle** → human applies the TPM's delta via `scripts/refreeze.sh` → affected subtree resumes. PRD-ambiguity escalates from the TPM to the CEO in chat. Because the TPM is a human-operated web chat (not a callable service), the shell packages each escalation as a self-contained copy-pasteable bundle (`.pipeline-state/escalations/<id>/bundle.md`, aggregated into `BATCH.md`), keeps driving every independent subtree to its own stopping point first, and halts exactly once with exit code 2. Format: `docs/ESCALATION.md`.

**Alternatives considered:** (a) Halt-and-ping on first escalation — one browser round-trip per defect; with N independent seam problems that is N round-trips instead of 1. (b) An API integration to the frontier model — assumes a service the operator does not run; the filesystem is the only integration that exists. (c) Let the EM decide when to escalate — escalation is procedure, and procedure is shell-owned (D-26).

**Reason:** Judgment escalates exactly one tier per rung, every rung is bounded, and the expensive rung (human + frontier) is batched. The bundle must be self-contained (task entry, evidence, EM diagnosis, referenced contract entries, failing frozen-test sources) because the TPM has no repo access.

**Do not suggest:** Escalating straight to the TPM without an EM diagnosis (the diagnosis is what makes the bundle actionable). Unbounded brief revisions. Letting an agent write into `.pipeline-state/escalations/`.

---

## D-28 — 2026-07-01 — Oracle projection: EM schedules frozen TPM tests, authors nothing

**Decision:** Test authorship lives at the TPM tier, frozen via re-freeze (D-31). The per-task acceptance signal of the hot loop is a **projection** of that frozen oracle: each plan task lists the frozen test node-ids expected to pass once it and its dependencies are done. The EM schedules tests onto tasks; it never authors acceptance. The plan gate enforces the mapping is total and exactly-once. Feature completion has exactly one definition: the FULL frozen suite green. The case "every task passed its projection but the full suite is red" is mechanically detected as **spec drift** and routes EM→TPM (decomposition fix or spec delta) — never to coder retries. Tasks with no covering test carry an explicitly non-oracular `smoke_check`; the validator rejects tasks with neither.

**Alternatives considered:** (a) EM authors per-task acceptance checks — re-creates oracle-authorship at the mid tier, the exact hole this redesign exists to close (the green signal must not be authored below the judgment tier). (b) Run the full suite after every task — most failures would be absent-dependency noise, drowning the real signal. (c) No per-task signal, only the final suite — failure attribution collapses; every defect surfaces at integration.

**Reason:** The working oracle of the loop and the truth oracle are the same artifact viewed through a schedule, so they cannot drift in content — only in scheduling, which the exactly-once mapping check and the drift signal both catch mechanically. INV-1 ("tests derive from the spec, not the code") is now structural rather than advisory: the tests are written before the code exists, by a tier that never sees the implementation, and no agent can edit them.

**Do not suggest:** Letting any agent author or edit tests. Treating a task's mapped-tests-green as feature-done. Routing a spec-drift signal to the coder.

---

## D-27 — 2026-07-01 — Capability ladder: TPM (web-chat frontier) / EM (mid-tier) / coder (local); test-runner agent deleted

**Decision:** The four-role pipeline (pm/architect/build/test agents) is replaced by a capability ladder matched to task type. **CEO** (human): business intent. **TPM** (frontier LLM in a human-operated web chat, outside OpenCode): PRD, ERD with machine-readable contracts, and the test suite — the smallest, highest-leverage artifacts — installed and frozen via `scripts/refreeze.sh`. **EM** (mid-tier free online LLM, OpenCode agent `em`): decomposition and diagnosis only, per D-26. **Coder** (local LLM, OpenCode agent `coder`): one file per task, pure execution. The pm/architect/build/test prompts and the test agent are deleted; tests are RUN by the orchestrator via `pytest --json-report` — a shell command needs no agent wrapped around it (Rule 5: an LLM whose job is to run a command and describe the output can only add error).

**Alternatives considered:** (a) Keep architect as a local agent — decomposition against locked seams is mid-tier work, but plan-sized judgment (contracts, tests) is not; splitting TPM/EM matches each artifact to the cheapest tier that can own it. (b) Keep a test agent to run pytest — deleted for the Rule 5 reason above. (c) All-frontier — forfeits the cost model; the ladder exists to spend frontier tokens only on spec/contract/test artifacts and escalation deltas.

**Reason:** Frontier pays per token and never stops; local is a fixed cost trending better. The ladder bets on that trendline while keeping every load-bearing artifact (contracts, tests) at the judgment tier and every procedure in shell. The seam rule: the TPM locks cross-component contracts (cheap for it, catastrophic when wrong below); the EM owns everything inside them.

**Do not suggest:** Re-adding a test-authoring or test-running agent. Giving the EM a write lane beyond `tasks/`. Calling the TPM programmatically (it is a human-operated chat; see D-29).

---

## D-26 — 2026-07-01 — Schema-validated artifact handoffs; plan.json validation gate

**Decision:** Every inter-tier handoff is a schema-validated artifact on disk; the shell orchestrator is the only actor with procedural authority. The EM's sole channel of authority is `tasks/plan.json` (schema: `scripts/schemas/plan.schema.json`), mechanically validated by `scripts/validate-plan.py` before any coder runs: one file per task and one task per file (structural atomicity), acyclic DAG, exact bijection with the frozen ERD file inventory, every frozen test node-id mapped to exactly one task, every referenced contract id present in the frozen contracts, plan freshness against `scripts/.approved/VERSION`. The plan carries **no status field** — the validator rejects one. Task status, ordering, completion, and escalation counters live in `.pipeline-state/`, owned by the shell. EM consult responses are likewise schema-bound (`scripts/schemas/diagnosis.schema.json`, verdict enum `brief_wrong | decomposition_wrong | contract_or_test_wrong`).

**Alternatives considered:** (a) EM reports decomposition and progress conversationally, orchestrator parses prose — trusts narration, the exact failure class this project exists to reject. (b) EM drives the loop itself and self-reports completion — re-creates the pre-D-05 failure (LLM forgets gates, miscounts strikes) one tier up. (c) Full `jsonschema` dependency — validator is stdlib-only (`json`/`hashlib`) to match the orchestrator's existing pre-flight contract.

**Reason:** A bad decomposition must fail loudly at validation time, not surface three phases later as an integration error. This is D-05 (deterministic shell owns procedure) applied uniformly: LLMs produce content, shell computes everything computable — so the EM's residual authority is exactly the content of its decomposition and diagnoses, nothing procedural.

**Do not suggest:** Adding a status/progress field to plan.json for the EM to maintain. Letting any agent update `.pipeline-state/`. Parsing EM free-text instead of the diagnosis schema.

---

## D-25 — 2026-06-26 — INV-3: Decision traceability gate (Adoption 3)

> Retired 2026-07-22: post-D-53 the pipeline has no `architect` agent tier — the shell writes tasks/, the coder writes one file per task, docs/ is only touched by the human-facing conductor seat, and no code path writes `.pipeline-state/phase=architect`. The `architect` phase and its INV-3 grep sat unrun for ~3 weeks after D-53 landed; the shipping check on 2026-07-22 found 8 recent D-ids (D-72, D-77..D-83) missing from ARCHITECTURE.md — none had triggered anything, because nothing was looking. The gate is retired rather than backfilled because its premise (an architect agent could commit to DECISIONS.md without ARCHITECTURE.md) no longer describes the pipeline. Doc-drift now relies on Rule 5 (source wins on disagreement) and PM review. Amendment made in `scripts/phase-gate.sh` and `.githooks/pre-commit` under the same 2026-07-22 review as D-77's budget-skip amendment; `build`/`test` phases retired in the same commit (D-37 amended in ARCHITECTURE.md).

**Decision:** Every non-documentation decision in DECISIONS.md (tagged with a D-NN ID) MUST appear in ARCHITECTURE.md. The architect→build handoff is mechanically blocked by `scripts/phase-gate.sh architect` — the gate greps ARCHITECTURE.md for each D-ID and exits non-zero if any are missing. Documentation-only decisions are exempted via a `**Documentation-only:**` marker in the decision body.

**Rationale:** This is INV-3, same class as INV-1 and INV-2 — a mechanical, blocking gate. It closes the gap where an architect could make a decision in DECISIONS.md that never reaches the build agent (ARCHITECTURE.md is the build agent's source of truth). The grep is intentionally simple — no manifest, no registry, just string matching. This keeps the ceremony low enough that the gate is a net time-saver (catches forgotten updates) rather than a tax.

**Alternatives considered:** (a) A separate decision-manifest file — extra indirection, more things to keep in sync. (b) Requiring D-IDs in the build prompt verbatim — over-constrained, the prompt already references ARCHITECTURE.md. (c) No gate, rely on architect discipline — advisory only, contradicts the project's mechanical-gate philosophy.

**Do not suggest:** Central registry of D-IDs (the headings ARE the registry). Making the gate check for coverage in the build prompt instead of ARCHITECTURE.md.

---

## D-24 — 2026-06-26 — File-based pipeline state persistence (Adoption 2)

**Decision:** All pipeline loop state (iteration count, re-plan count, failure signature, repeat counter, current phase) is written to `.pipeline-state/` files before each agent phase. On crash, the orchestrator resumes by reading these files. `.pipeline-state/` is gitignored — runtime diagnostics only.

**Alternatives considered:** (a) Pass state via git commit messages and re-parse them — fragile, human-hostile format. (b) Store in environment variables passed to a supervisor — doesn't survive container restart. (c) Ephemeral shell variables (current design) — lost on crash.

**Reason:** A crash mid-loop (Podman OOM, network drop, host reboot) currently loses all state. The state file is a single checkpoint written BEFORE each phase, surviving anything short of `rm -rf .pipeline-state/`. Also the foundation for the OpenHands port, where the orchestrator will be an LLM agent that reads/writes files instead of shell variables.

**Do not suggest:** Version-controlling `.pipeline-state/` (ephemeral diagnostic data). Using a database, Redis, or any networked state store. Writing state after the phase (loses info on crash mid-phase).

---

## D-23 — 2026-06-26 — Fresh context per task (Adoption 1)

**Documentation-only:** This decision documents a design principle already satisfied by the shell-orchestrator architecture.

**Decision:** The orchestrator MUST spawn each build and test task in a clean context window. State transfers between tasks via structured files on disk, never via conversation history.

**How the shell orchestrator satisfies this:** `scripts/orchestrate.sh` makes one `scripts/llm-call.sh` HTTP completion per phase (post-D-53 — no agent harness, no attach, no session state). Each completion is stateless by construction. The orchestrator itself is a shell script — no LLM context to rot.

**Target for OpenHands port:** When the orchestrator becomes an LLM agent, the coordinator loop must stay under 40% of its context budget.

**Do not suggest:** Passing state between phases as part of the agent prompt. Merging the orchestrator loop into a single agent context window.

---

## [DATE] — [Your first decision here]

**Decision:** [e.g. Using raw SQL over ORM]
**Alternatives considered:** [e.g. SQLAlchemy, Tortoise ORM]
**Reason:** [e.g. Query complexity made ORM unreadable for our join-heavy patterns]
**Do not suggest:** Switching to an ORM. This was deliberate.

---

## [DATE] — Monorepo structure (template placeholder — skip D-ID assignment)

**Decision:** Single repository for all services.
**Alternatives considered:** Separate repos per service.
**Reason:** Team size doesn't justify the overhead of managing multiple repos. Shared code is easier to refactor.
**Do not suggest:** Splitting into microservices repos until team grows past 5 engineers.

---

## D-08 — 2026-06-09 — AC9 compliance: mandatory sandbox + freeze trap closure

**Decision:** Two changes for temp PM review compliance:

1. **AC9 (no sandbox override):** Removed the `I_UNDERSTAND_UNSANDBOXED` override entirely. `orchestrate.sh` now fails immediately if `SANDBOX != 1` — no fallback path, no debug flag. Containerized execution is mandatory.
2. **Freeze trap (P3 fix):** Moved `ARCHITECTURE.approved.md` from `docs/` (architect's writable lane) to `scripts/.approved/` (outside every agent's whitelisted directory). The orchestrator creates the directory and copies the file after the architect gate passes; no agent can touch it.

**Reason:** The frozen AC9 criterion specified no env var or flag that disables containerized execution. The `I_UNDERSTAND_UNSANDBOXED` override existed as a conversational suggestion from the PM during code review but violated the frozen spec. Debug frequency is low enough that the friction is negligible — strict compliance avoids the "advisory safety" pattern the project exists to reject. The freeze trap was exposed by an empirical test: a re-plan architect could and did overwrite `docs/ARCHITECTURE.approved.md` because `docs/` is the architect's permitted directory. Moving the file to `scripts/.approved/` makes the constraint structural (wrong lane) rather than rule-based (gate carve-out).

**Do not suggest:** Re-adding `I_UNDERSTAND_UNSANDBOXED` or any sandbox-disable flag. Moving `ARCHITECTURE.approved.md` back to `docs/`. Both were deliberate removals against verified defects.

---

## D-22 — 2026-06-07 — INV-2 gate: halt, not auto-clean (reaffirmed)

**Decision:** The INV-2 gate exits with code 1 on any boundary violation (build writes tests/, test writes src/). It does not auto-clean, retry, or continue. A boundary violation is a signal for the human keystone — evidence that the instruction or model is wrong — not noise to sweep.

**Reason reaffirmed after:** A prior session softened the gate to cleanup+continue, which silently swallowed violations. The build agent wrote to tests/ (correctly detecting), the gate auto-swept it, and the run continued as if nothing happened. That defeat is why the halt exists. The cost of a halted run is the cost of INV-2 working correctly.

**Do not suggest:** Re-softening to cleanup+continue without PM sign-off.

> Add new decisions above this line, newest first.
## D-21 — 2026-06-07 — Operating Rules: rationale per rule

**Documentation-only:** This entry documents rationale for Operating Rules; it does not change the API or build plan.

**Rule 1 (report against the tree):** A hallucinated "6 commits" and an undisclosed model swap each cost a full PM review cycle to catch. The marker file makes the ref retrievable outside conversation history.

**Rule 2 (one commit, one concern):** A safety-rule change (gate halt→cleanup) was bundled with prompt edits and a pip fallback in a single commit, bypassing review. Bundling is how serious changes slip through.

**Rule 3 (stop-and-ask on constraint changes):** The gate soften was treated as routine de-blocking. Changing what happens on violation is a process decision, not a fix.

**Rule 4 (conditionals are checkpoints):** The `-ud-mlx` fallback was used silently despite its precondition (base model failure) never occurring. The swap was only caught in post-hoc review.

**Rule 5 (read the artifact):** A validation report was written from the build agent's chat summary, not from the committed artifact. The summary was less accurate than the file it described.

**Rule 6 ("detected" ≠ "enforced"):** A standalone gate-test result was placed under a live-run section, implying the pipeline enforced a boundary that was switched off at the time.

**Rule 7 (decide trivial calls):** A placement question (where in AGENTS.md to put the Reporting section) burned three turns when the PM had already stated "put it where process docs live." Re-asking after the principle is clear wastes cycles. Asking is not failure when correctness is at stake — that's the second clause of the rule.

---

## D-20 — 2026-06-07 — Advisory vs mechanical enforcement

**Decision:** Of the seven Operating Rules, only Rule 1 ("report against the tree") has a mechanical backstop — `docs/.pm-last-review` for the ref plus the PM's source-side reconciliation as the ultimate check. Rules 2–7 are advisory: they rely on PM review for enforcement and no agent workflow enforces them mechanically.

**Documentation-only:** This decision documents a process observation; it does not change the API or build plan.

**Reason:** Honest labeling prevents these rules from being mistaken for guarantees. The durable safeguard is the PM's verification, not the doc. Aspirational claims that a rule "prevents" or "ensures" something erode trust when inevitably violated.

**Do not suggest:** Claiming mechanical enforcement where none exists; adding commit-scope hooks or other automated enforcement without a separate PM decision.

---

## D-19 — 2026-06-07 — docs/.pm-last-review: PM-owned ref marker

**Decision:** Introduced `docs/.pm-last-review` — a one-line file holding the last PM-reviewed commit hash. The build agent reads it at report time to scope its commit list; no agent writes or advances it. "Reviewed" means verified and accepted by the PM — not pushed, not agent-declared done. This is the same artifact-over-memory principle the project enforces on tests (PRD → tests, never src → tests), applied to reporting: the marker removes the retrieval failure (ref buried in chat), but the PM's source-side reconciliation remains the actual guarantee.

**Alternatives considered:** (a) Storing the ref in the build agent's session/context — proven unreliable, this entire fix is why. (b) Tagging the repo with each review — noisy and requires push permissions. (c) Reading the ref from a PM-API call — overengineered.

**Reason:** The previous design relied on the PM's ref persisting in conversation history across turns. It didn't. A file in the repo is persistent, versioned, and readable by tool calls. The PM advances it only after verifying the work. The file assists, it doesn't replace the human check.

**Do not suggest:** Any agent writing to this file; removing the PM's source-side reconciliation because the file exists.

## D-18 — 2026-06-07 — 32K context as pinned default for local model

**Decision:** Confirmed the 32,768 token context length as the pinned operational setting for `qwen/qwen3.6-35b-a3b`. Measured the largest agent payload at ~3,000 tokens (test agent prompt + instruction + opencode system preamble). 32K provides 10x headroom for conversation history.

**Alternatives considered:** (a) 8,192 (LM Studio default) — caused context-length errors in prior runs. (b) 131,072 or 262,144 (model max) — unnecessary GPU memory consumption, model seats 32K at 35.16 GiB.

**Reason:** The model natively supports 262,144 tokens (`max_position_embeddings` confirmed via HuggingFace config). 32K is a comfortable operating point that leaves GPU memory headroom (35.16 GiB used across the available 128 GiB). No prompt trimming needed — the bottleneck was LM Studio's default.

**Do not suggest:** Lowering context below 32K; raising to 256K without a demonstrated need.

---

## D-17 — 2026-06-07 — Template deps: app packages baked into Containerfile

**Decision:** Keep `fastapi uvicorn httpx pydantic` baked into the Containerfile and `PYTHONPATH=/work` in `sandbox-run.sh` as template defaults. These are not validation-harness-only — they fix a universal bug: the non-root `agent` user (UID 1000) cannot `pip install --user` into system site-packages. Any FastAPI project in this template runs into the same failure.

**Alternatives considered:** (a) Remove baked deps, require every project to add its own via `requirements.txt` — every new project re-debugs the same user-site-packages issue. (b) Switch to root container user — defeats the isolation purpose. (c) Install via build agent at runtime — rejected because it is lost on container exit and is no longer used.

**Reason:** The four packages cover the most common FastAPI stack. The former runtime `pip install` fallback has been removed; the Containerfile guarantees the dependencies are present at build time. The `PYTHONPATH=/work` fix is similarly universal: without it, `from src.main import app` fails in the container regardless of project.

**Do not suggest:** Removing these deps from the Containerfile. Removing `PYTHONPATH=/work`. Both will cause the same failures for every new project and the fix will be re-discovered each time.

---

## D-16 — 2026-06-07 — Model pin: qwen/qwen3.6-35b-a3b (base) as default

**Decision:** Standardize on `qwen/qwen3.6-35b-a3b` (base model, 8-bit MLX, 37.75 GB) as the local build/test agent model. The `-ud-mlx` variant exists at 21.66 GB (4-bit) as a lower-memory fallback. The `opencode.json` config already points to the base model — this entry confirms it as the deliberate choice, not an accidental default.

**Alternatives considered:** (a) `qwen3.6-35b-a3b-ud-mlx` — 4-bit quantized, 21.66 GB, faster load but slightly lower quality. (b) `qwen/qwen3-coder-next` — 80B, 44.86 GB, too large for routine agent calls. (c) `[FRONTIER_MODEL]` — reserved for pm/architect only.

**Reason:** The base model seated 32K context at 35.16 GiB on M5 Max (128 GB unified memory), leaving ~90 GB for other workloads. The MLX variant loads in 21.66 GB but introduces a different serving path (unsorted, unproven for this project). The base model is the one the prompts were written and validated for. The two-tier cost model (frontier for planning, local for build/test) is preserved with a line at 35B, not 7B.

**Do not suggest:** Switching to `-ud-mlx` as the default; running build/test on frontier models permanently; dropping below 35B for writing agents.

---

## D-15 — 2026-06-07 — INV-2 gate: halt, not cleanup

**Decision:** Reverted the INV-2 gate handler in `scripts/orchestrate.sh` from cleanup+continue back to halt-and-flag (exit 1 with violation note in `tasks/CURRENT.md`). The prompt-hardening ("Write src/ only", "Write tests/ only") from the same commit was kept.

**Alternatives considered:** (a) Keep cleanup+continue — unblocks the run but silently swallows a boundary violation that should be visible. (b) Leave the gate as-is (soft-halt with inspection note but no exit) — same problem, different disguise.

**Reason:** A boundary violation (build wrote to `tests/` or test wrote to `src/`) is evidence that the model or instructions are wrong. That signal must stop the run and be recorded, not auto-swept. The halt is the enforcement; the gate (phase-gate.sh) is the detector. Cleaning up and continuing makes the violation invisible to the human keystone. The price of a halted run is the cost of INV-2 working correctly.

**Do not suggest:** Re-introducing cleanup+continue; treating a gate violation as a routine iteration failure rather than a process break.

---

## D-14 — 2026-06-07 — Context window ceiling measurement and fix

**Decision:** Measured the largest 35B agent payload (test agent: `.opencode/prompts/test.md` ~721B + orchestrator instruction ~166B + opencode system preamble ~8000B). Total estimated at ~3000 tokens. Raised LM Studio context length for `qwen/qwen3.6-35b-a3b` from the 8192 default to 32768 (32K) — four orders of magnitude over the measured need, with generous headroom for conversation history. The model natively supports 262144 (`max_position_embeddings` confirmed via HuggingFace config). Lever used: context bump, not prompt trim — the prompts themselves are small; the ceiling was LM Studio's default.

**Reason:** The 35B model's default context window in LM Studio (8192) was too small for the combined system preamble + agent prompt + instruction, causing context-length errors in prior runs. The model supports 256K native; 32K is a comfortable operating point that leaves GPU memory headroom (35.16 GiB used, 128 GiB available on M5 Max).

**Also changed:** `developer.separateReasoningContentInAPI` in `~/.lmstudio/settings.json` from `true` to `false`. When `true`, Qwen models that have reasoning enabled return `content: ''` with output in `reasoning_content` — opencode reads `content` only, so the model was unusable. Merging reasoning into `content` (even with the `<think>` block) keeps the model functional. To fully disable thinking (no reasoning tokens wasted), toggle the "Think" switch off in LM Studio UI for this model.

**Do not suggest:** Lowering context below 32K; switching to the `-ud-mlx` variant for context reasons only (the regular model seats 32K comfortably); trimming the agent prompts (they are not the bottleneck).

---

## D-13 — 2026-06-07 — Pipeline robustness fixes (container deps, PYTHONPATH, gate recovery)

**Decision:** Bake `fastapi uvicorn httpx pydantic` into Containerfile, add `PYTHONPATH=/work` to sandbox-run.sh, soften gate violations from hard-halt to cleanup+continue, and add `pip install` fallback before pytest.

**Alternatives considered:** Installing via `pip install --user` at runtime (fails — user site-packages not on Python search path), installing via build agent (lost on container exit), mounting host `site-packages` (fragile).

**Reason:** Non-root `agent` user (UID 1000) has no sudo and `pip install --user` drops to `~/.local/lib/python3.12/site-packages/` which Python does not search by default. The 35B model sometimes writes tests during build phase despite explicit prompts — cleanup+continue is more productive than halting. `pip install` before pytest ensures deps survive container rebuilds.

**Do not suggest:** Installing deps via the build agent (agent runs in disposable container, install lost on exit). Hard-halting on gate violations (35B model needs graceful recovery). Removing `PYTHONPATH` (required for `from src.main import app`).

---

## D-12 — 2026-06-06 — Local Model Tier: Qwen3.6-35B-A3B for Build/Test

**Decision:** Build and test agents default to `lms/qwen/qwen3.6-35b-a3b` (35B parameters, 3B active). The 7B `qwen3-coder-next` model produces malformed tool calls (omits required fields like `filePath` and `content` from the Write tool) and is removed from any file-writing role. PM and architect agents remain on `[FRONTIER_MODEL]` per the cost-tier design.

**Alternatives considered:**
- (a) Run all agents on frontier models — higher cost, negates local-tier savings
- (b) Wait for better 7B tool-calling support — uncertain timeline
- (c) Use Gemma-4-31B — not tested, but 35B Qwen writes files correctly

**Reason:** The 35B model is the smallest local model found that reliably constructs valid OpenCode tool calls. It writes files, installs dependencies, and passes gates. The two-tier cost model (frontier for planning, local for build/test) is preserved — the threshold is 35B, not 7B.

**Do not suggest:** Reverting build/test to the 7B model; running build/test on frontier models permanently.

---

## D-11 — 2026-06-06 — Agent Permission Model: No Catch-All Deny

**Decision:** The test agent's `edit` permission uses explicit `src/**": "deny"` and `tests/**": "allow"` with no `**": "deny"` catch-all. The catch-all overrode the specific allow because `**` matches `tests/` paths. Build agent keeps `tests/**": "deny"` with `**": "allow"` as its catch-all — reversed logic because build's allowed set (everything except tests) is too broad to enumerate.

**Alternatives considered:**
- (a) Keep `**": "deny"` and list every non-test directory explicitly — brittle, misses new directories
- (b) Use `--dangerously-skip-permissions` server-side — bypasses the entire permission model
- (c) Single agent with no role separation — violates INV-2

**Reason:** Explicit + allow with no deny catch-all is the simplest permission config that lets the test agent write files. OpenCode's permission engine applies matching deny rules regardless of specificity — a `**`: deny always catches `tests/` paths. Removing the catch-all fixes this at the config level.

**Do not suggest:** Re-adding `**": "deny"` to the test agent; adding `--dangerously-skip-permissions` as a permanent fix.

---

## D-10 — 2026-06-06 — macOS Compatibility Fixes for Sandbox Scripts

**Decision:** `scripts/sandbox-run.sh` and `scripts/orchestrate.sh` use `pwd -P` instead of `pwd` to resolve macOS `/tmp` → `/private/tmp` symlink for Podman bind-mount path matching. `sandbox-run.sh` uses Podman's built-in `--timeout` flag instead of external `timeout(1)` (which does not exist on macOS). `orchestrate.sh` detects `gtimeout` (macOS, from `brew install coreutils`) vs `timeout` (Linux) for its script-level agent timeout.

**Alternatives considered:**
- (a) Install coreutils on macOS and alias `timeout` — requires every macOS dev to opt in
- (b) Skip timeout entirely on macOS — agents hang indefinitely
- (c) Use Podman's `--timeout` only (already present) and skip the script-level wrapper — the wrapper is needed for the non-sandbox path and as a belt-and-suspenders guard

**Reason:** macOS is the primary development platform (verified by `uname`). The `/tmp` symlink (`/tmp` → `/private/tmp`) causes Podman bind-mount failures because the container resolves the physical path differently than the host. External `timeout(1)` is a Linux-only command. Podman's `--timeout` flag works on both platforms and replaces it. The `gtimeout`/`timeout` detection on the orchestrator's non-sandbox path follows the same pattern as the project's other platform-detection logic.

**Do not suggest:** Removing macOS support; switching to a Linux-only requirement; wrapping `timeout` in a shell function that fails silently.

---

## D-09 — 2026-06-06 — Sandbox Wiring in Orchestrator

**Decision:** `scripts/orchestrate.sh` routes agent calls and pytest through `scripts/sandbox-run.sh` when the `SANDBOX=1` environment variable is set. The sandbox path wraps each agent call with `timeout "${AGENT_TIMEOUT}"` (the container runs Debian where `timeout` is available from coreutils). The non-sandbox path uses `$TIMEOUT_CMD "${AGENT_TIMEOUT}"` (`gtimeout` on macOS, `timeout` on Linux). `SANDBOX_LLM_HOST` is read from the environment; both `orchestrate.sh` and `sandbox-run.sh` default it to `host.containers.internal` independently. When the orchestrator drives the run, its exported value is inherited by the container launcher; run standalone, `sandbox-run.sh` supplies its own default. The orchestrator does not hard-code the address — it reads the variable set upstream.

**Alternatives considered:**
- (a) Always run inside the sandbox, no fallback — breaks for developers without Podman
- (b) Hard-code `host.containers.internal` directly in `orchestrate.sh` — duplicates the address assumption that step 0 is supposed to prove
- (c) No sandbox path — forfeits container isolation

**Reason:** The `SANDBOX=1` env var is a single indirection point. Defaulting to `SANDBOX=0` preserves the existing non-sandbox workflow for development. The sandbox path delegates entirely to `sandbox-run.sh`, which is the single script that manages Podman flags, volume mounts, and the LLM host address. The orchestrator only knows `host.containers.internal` via the env var chain, not as a literal.

**Do not suggest:** Hard-coding `host.containers.internal` in `orchestrate.sh`; removing the `SANDBOX=0` fallback; adding a second sandboxing mechanism.

> **2026-06-09 correction:** The "SANDBOX=0 fallback" and "always run inside the sandbox" alternatives were revisited for AC9 compliance. The sandbox is now mandatory (no fallback). This decision entry is historical context; the current behavior is documented in the 2026-06-09 entry above.

---

## D-07 — 2026-06-06 — Four-role PRD→Plan→Build→Test pipeline

**Decision:** Adopted a four-role pipeline (PM, Architect, Build, Test) with two non-negotiable invariants: INV-1 (tests derive from the PRD, never from `src/` implementation) and INV-2 (Build never edits `tests/`; Test never edits `src/`). The PRD in `tasks/CURRENT.md` is the single oracle — the human's casual instruction is translated into structured acceptance criteria and flagged assumptions, then frozen on Approval. The Architect is also the orchestrator: it delegates build→test, runs `scripts/phase-gate.sh` after each phase, reads `.cache/test-report.json`, and routes failures per Rule 2/7 (build bug→build, same failure twice→re-plan, plan fails twice→PM).

**Alternatives considered:** (a) Extend the existing single-agent loop with role instructions in CLAUDE.md; (b) use OpenCode agent permissions alone for INV-2 enforcement; (c) keep the flat loop and add no roles.

**Reason:** A single-agent loop conflates planning, writing, and testing in one context — the model's self-judgment replaces the test-report oracle (Rule 5 drift) and nothing prevents it from writing tests that confirm what `src/` does rather than what the spec says (INV-1 violation). Separate roles with frozen contracts force the verification gap that catches bugs. OpenCode's agent permissions (`permission.edit` globs) are non-transitive — a restricted agent can bypass limits via the Task tool (opencode issues #12566, #20549) — so INV-2 is enforced mechanically by `scripts/phase-gate.sh`, not by permissions alone. Doc guards catch intent; mechanical gates catch the result (documented pattern from the 2026-06-04 auto-load entry). Cost rationale: build/test use the local model (free, 80% of tasks); pm/architect use frontier for reasoning walls and spec work.

**Do not suggest:** Letting the test agent read `src/` implementation to author tests (INV-1). Enforcing INV-2 with agent permissions alone — the git gate is the binding layer. Merging the four roles back into a single agent — the whole point is the verification gap between them. Letting the build or test agent edit the PRD or architecture docs.

---

## D-06 — 2026-06-06 — Adopted EARS for acceptance criteria

**Decision:** Acceptance criteria in `tasks/CURRENT.md` are now written in EARS notation (THE SYSTEM SHALL / WHEN...SHALL / WHILE...SHALL / IF...THEN SHALL / WHERE...SHALL). Each criterion is a single observable clause that maps one-to-one to a test case. The PM prompt enforces this at PRD time; the test prompt reinforces the mapping at test time. Template examples in CURRENT.md demonstrate all five forms plus an HTML-comment reference guide.

**Reason:** EARS forces each requirement into a single testable clause, giving the test agent an unambiguous oracle and tightening INV-1 enforcement. Vague prose criteria ("handles errors gracefully", "works correctly") were the weak point — the tester had to interpret intent, which reintroduces the ambiguity the pipeline was designed to eliminate. A one-clause-to-one-test mapping makes the test agent's job mechanical and removes the interpretation gap.

**Do not suggest:** Reverting to free-form prose criteria, or forcing all five EARS forms when a single SHALL clause suffices (avoid ceremony — see the repo's anti-over-engineering history, BLUEPRINT.md and DECISIONS.md prune entries).

---

## D-05 — 2026-06-06 — Code-driven orchestration loop

**Decision:** Moved loop control out of `architect.md` (where an LLM must remember to run the gate, read the test report, count strikes, and route) and into `scripts/orchestrate.sh`. The orchestrator is a shell script that drives the build→test loop deterministically: it starts a headless `opencode serve`, calls each agent via `opencode run --attach --agent <name>`, runs `scripts/phase-gate.sh` after each phase, parses the JSON test report via `python3 -c`, computes a `sha1(sorted(failing_node_ids))` signature for two-strike detection, and escalates to re-plan on identical failure signatures. The architect prompt shrinks to "produce/refresh the plan only."

**Reason:** Loop control in an LLM prompt is a doc-guard — the architect could forget to run the gate, mis-count strikes, or skip escalation. Moving it to a script makes the gate invocation, the two-strike counter, and the halt deterministic — each is a line of shell code, not a remembered instruction. Additionally, each scoped `opencode run` sidesteps the non-transitive-permission bug (each agent runs in its own invocation with its own permissions) and prevents context bloat over long loops. The script wraps each agent call in a `run_agent` function that is the single indirection point for future sandbox adoption.

**Do not suggest:** Putting orchestration logic back into `architect.md`, or auto-approving the PRD (the orchestrator refuses to run unless `Status: Approved`). Adding a queue, daemon, web UI, or multi-feature scheduling — one approved PRD, one run. Replacing the shell script with an orchestration framework (adopt OpenHands later if needed — note it in DECISIONS, don't pre-build for it).

**Server details (for posterity, empirically verified on OpenCode 1.15.13):**
- `opencode serve --port <n>` starts a headless server; default port is 0 (random), use `--port` explicitly.
- `opencode run --attach <url> --agent <name> <prompt>` calls a specific agent on the running server.
- Server is killed on script exit via `trap cleanup EXIT`.

---

## D-04 — 2026-06-06 — Demoted BLUEPRINT.md line-count gate to heuristic

**Decision:** Removed the failing `wc -l BLUEPRINT.md <= 450` check from CI and the correction log's hard-target language. The 450 number was self-imposed by the model during a pruning session, never a human requirement. Line count is a proxy that does not measure the real goal (no redundant/ambiguous content). Enforcement is replaced with a heuristic note at the bottom of BLUEPRINT.md.

**Documentation-only:** This decision documents a CI gate change; it does not change the API or build plan.

**Reason:** Enforcing a specific line count as a CI failure pressures edits to delete real content — including safety rules — to stay green. A mechanical gate is right for binary invariants (INV-2, placeholder completeness), wrong for a judgment call like doc leanness. The anti-bloat principle is genuine (BLUEPRINT is the LLM's entry point; redundancy is token cost and ambiguity risk), but enforcement should be human review and cross-reference discipline, not a numeric gate.

**Do not suggest:** Re-adding a failing line-count check, or compressing rules to hit a number. The "do not re-add pruned sections" guards in DECISIONS.md and human review are the correct mechanisms — they target redundancy directly.

---

## D-03 — 2026-06-04 — Removed CLAUDE.md mirror guard (decoupling template from project)

**Decision:** Remove the one-line "Do not re-add sections dropped from BLUEPRINT.md in the 2026-06-04 prune" guard from `CLAUDE.md`'s "What NOT To Do" → Operating guardrails. The rule still lives in `DECISIONS.md` → "Pruned BLUEPRINT.md" entry.

**Documentation-only:** This decision documents a doc decoupling action; it does not change the API or build plan.

**Reason:** CLAUDE.md is a template — `[PROJECT_NAME]` is still a placeholder. Baking a project-specific date ("2026-06-04 prune") into a template file makes the rule meaningless for any future project created from this template. The visibility argument was real but the template-vs-project boundary was muddied. The principle (don't re-add dropped sections) stays binding via DECISIONS.md's "Do not suggest" line and the correction log capture.

**Do not suggest:** Re-adding the mirror guard. Cross-reference, don't copy.

---

## D-02 — 2026-06-04 — Auto-load assumption corrected; CLAUDE.md / opencode.json fixes

**Decision:** (a) Rewrite `CLAUDE.md`'s intro to accurately describe its load behavior — file is *fetchable via tools*, not pre-loaded; the LLM is *expected* to read it. (b) Fix the project's `opencode.json` schema (OpenCode 1.15.13 rejects the old `providers` / top-level `models` form with "Unrecognized keys"). The original commit also added a "do not re-add dropped BLUEPRINT.md sections" mirror guard to `CLAUDE.md`; that mirror was later removed (see entry below) for template-hygiene reasons.

**Documentation-only:** This decision documents a measurement and fix to doc guards and config; it does not change the API or build plan.

**Alternatives considered:** (a) Document the asymmetry but not fix it; (b) add a hook in BLUEPRINT.md to force the LLM to read CLAUDE.md first; (c) leave the broken `opencode.json` and tell users to delete it.

**Reason:** The architectural premise that "guards in CLAUDE.md auto-fire every session" was unverified and partially false. Empirical test showed the model uses the `read` tool to fetch content (not pre-loaded) and can misparse which guard applies. The memory layer is best-effort, not enforced. For things that *must* hold, prefer mechanical gates (grep, `wc -l`, CI, git hooks) that fire without the LLM's cooperation. Doc guards are strong hints, not hard gates.

**Do not suggest:** Reverting `CLAUDE.md`'s intro to the "automatically read" claim, or reverting `opencode.json` to the old `providers` schema. Both are now verified-correct by empirical test.

**Verified by:**
- `opencode run --format json --dir /tmp/opencode-autoload-test "Read AGENTS.md..."` — event log showed `tool_use` with `read` tool; model fetched content but answered wrong
- `opencode --version` → `1.15.13` (matches the schema fix)
- `opencode run "What is 2+2?" --format default` from project dir → "Four." (schema fix loads cleanly under the installed version)

**Cross-cutting lesson (worth applying to all template projects):** Treat doc guards as advisory. For must-hold rules, build mechanical checks into scripts or CI:
- Placeholder completeness → grep (BLUEPRINT.md Step 7)
- File size budgets → `wc -l` in a pre-commit hook
- Schema validity → `opencode.json` parsed at session start
- Tests as ground truth → pytest in CI (BLUEPRINT.md Rule 5)
Doc guards catch the LLM's *intent*; mechanical gates catch the *result*. Both have a place. The test just proved the first is weaker than the design claimed.

---

## D-01 — 2026-06-04 — Pruned BLUEPRINT.md (557 → ~440 lines)

**Decision:** Apply the noise/redundancy findings from a parallel LLM audit; skip the lifecycle/strategy findings from a second LLM.
**Documentation-only:** This decision documents a doc-pruning action; it does not change the API or build plan.
**Alternatives considered:** (a) accept both LLMs' suggestions and add new rules; (b) leave the file as-is; (c) full rewrite.
**Reason:** BLUEPRINT.md is the LLM's entry point. Every redundant line is context-window cost and a chance for ambiguity to compound. Pruning is a guardrail against drift, not cosmetics. Adding more rules (the second LLM's "fortify" suggestions: Doc-Sync hard rule, TDD loop, REVIEW checkpoints, `/reset-context`) would partially undo the trim and add bloat.
**Do not suggest:** Re-adding the dropped sections. The "Document Map" alone is sufficient; the verbose "Document Roles Explained" was redundant. "Step 5 — Adapt the stack" is a pointer to Rule 3, not a restatement. Bootstrap cleanup, OpenCode Configuration, and Quick Reference Card are now minimal — keep them so.

**Trimmed (12 items, ~115 lines removed):**
- Dropped "Document Roles Explained" (duplicated Document Map)
- Collapsed Bootstrap Step 5 to a 1-line pointer to Rule 3
- Trimmed Maintenance Contract from 6 rows to 4 (dropped obvious triggers)
- Trimmed Files Never to Touch from 5 items to 3 (universal best-practice items removed)
- Shrunk Bootstrap Step 4 cleanup (24→6 lines)
- Trimmed Step 7 preamble (dropped "Hard Rule 5" restatement)
- Shrunk OpenCode Configuration section (28→3 lines + pointer to `opencode.json`)
- Trimmed anti-pattern "wrong provider name" to a one-liner
- Deleted Quick Reference Card (restated diagram + rules)
- Fixed phantom "Step 4.5" reference on line 490 → "Step 4"
- Reduced duplicate "lms not lmstudio" mentions from 3 to 1
- Reduced "AGENTS.md symlinks to CLAUDE.md" mentions from 5 to 3 (one in prose + 2 short callouts)

---
