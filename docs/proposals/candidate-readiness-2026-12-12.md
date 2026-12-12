# When is a candidate ready for product review?

**Design history · 12 December 2026 · Implemented as D-247. See docs/TESTING.md for operation and limitations.**

A successful milestone can be a useful engineering checkpoint even while
product verification is incomplete. D-242 already requires a clean full
run on the candidate before the CEO tries it. Make that distinction visible
without changing the meaning of an existing success commit.

**Recommended first step** — Add a read-only readiness check for the
conductor. Keep scoped runs fast. Block a positive readiness claim when the
evidence is incomplete. Keep the existing milestone exit codes, retry rules
and legacy suite policy. Product acceptance remains a human decision.

## What the conductor should see

| Candidate evidence | Display | Engineering action |
| --- | --- | --- |
| Only mapped tests and dependents passed | Full run needed | Run the full frozen suite on this candidate |
| Clean full run, current inputs, all required checks complete | Ready for product review | Offer a real task from the PRD |
| Accepted flake or a failed required check | Investigate | Resolve the cause and obtain a clean run |
| Product, tests, builder or relevant configuration changed | Evidence out of date | Verify the new candidate |
| Missing report, interrupted runner, failed finalization or unavailable required platform | Verification incomplete | Recover the missing evidence |
| New legacy failure or unexplained loss of legacy coverage | Engineering review needed | Compare with the baseline and record the disposition |

Show the specific reason and tested revision. A green result supports a
product demonstration. It grants no deployment, merge or publication rights.

## Evidence and invalidation

1. **Identify inputs before testing.** Capture the builder SHA, frozen
   manifest digest, validated plan, relevant product files and executable
   modes, dependency locks, sandbox image and test configuration. Start
   conservatively with all tracked inputs except an explicit list of
   bookkeeping outputs. Refuse a positive result on unexplained local
   changes. Never copy secrets, raw prompts, user files or chat data.
2. **Capture results at the point of execution.** Take the actual scope from
   the verdict path, including D-191 fallback. Record expected frozen IDs,
   executed cases, missing or unexpected cases, runner status, skips,
   failures, retries, accepted flakes and verification environment. Use
   D-189/D-223 matching for parameterized tests. Counts alone cannot prove
   coverage. Keep initial failures separate from successful reruns.
3. **Check completion.** Recompute the input identity after the run and
   after the success commit. Only publish a record after finalization
   succeeds. The bookkeeping commit must not invalidate its own evidence.
   Keep durable evidence outside the disposable task checkpoint. Use the
   existing VM-to-host evidence transfer path. Verify the landed inputs
   again on the host. Missing or damaged evidence never defaults to ready.
4. **Bind supplemental checks to the same inputs.** Declare required host
   checks with the product spec. For SoundRoom this could include macOS
   device changes. For Testchat it could include browser startup with
   history and model discovery arriving in either order. A Linux-only pass
   cannot supply a missing host result.
5. **Evaluate on read.** Compare the current inputs with the latest
   verification attempt for that candidate. A newer failed or interrupted
   full run supersedes an earlier pass. A later scoped run supplies no
   substitute for a full run. Record the current revision and the verified
   revision separately when only bookkeeping differs.

## Legacy tests

D-212 keeps pre-existing tests advisory. Preserve that distinction. A
partial legacy report containing one pass and runner exit 2 currently
prints “no regressions” in scripts/legacy-regression.py. Validate runner
status, report consistency and expected coverage before making that claim.
Distinguish no legacy suite from missing pinned tests. Report known failures
separately. A previously passing test that now fails warrants engineering
triage. Requiring that disposition before offering the candidate is the
new policy decision in this proposal.

## Proof before adoption

Exercise the real verdict, finalization and host transfer paths in fixtures.
A scoped pass, accepted flake, interrupted legacy run, missing required host
check, failed commit or changed source must each withhold readiness. A clean
full run with matching inputs must remain valid after its own bookkeeping
commit. Change a dependency lock, builder pin or test fixture independently
and show that each expires the result. Include a clean full run reached via
D-191 fallback. Confirm no existing milestone exit code changes.

Pilot in report-only mode on one Testchat enhancement. Compare its proposed
verdict with the conductor's independent D-242 decision and resolve any
disagreement before relying on it. Keep the D-238 module ownership and
compatibility work as a separate TPM design change.
