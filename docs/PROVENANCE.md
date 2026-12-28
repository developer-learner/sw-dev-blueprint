# PROVENANCE.md — Git provenance: public tier (D-174 M1, D-184 M2a)

> Public tier: what a third party can verify, with what, and how the
> key lifecycle works. Machine tier (the private key, the pin file)
> never leaves the operator's machine.

## What is attested

Every pipeline commit (plan / task / success) is made by the trusted
commit broker (`scripts/git-provenance.sh` → `swbp_commit`), which:

1. **Authors** the commit as the model identity
   (`swbp-<role>-<model> <…@swbp.invalid>`) and **commits** as the
   ambient human identity — author ≠ committer is the model-specific
   split (D-174).
2. **Records trailers** on the commit: `Swbp-Role`, `Swbp-Model`,
   `Swbp-Run`, `Swbp-Plane`, `Swbp-Task`, `Swbp-Call-Id` (the LLM call's
   meta sidecar id), and `Swbp-Prompt-SHA256` / `Swbp-Reply-SHA256`.
3. **Commits the evidence in-tree**: the actual prompt, raw reply, and
   call metadata land at `.swbp-evidence/<run>/<entry>/` in the SAME
   commit — the signature covers the evidence.
4. **Signs** the commit with the provenance key (M2a). A commit without
   a signature is an M1-era commit: reported as `pre-m2`, out of gate
   scope.

## What a third party verifies

`scripts/check-provenance.py <range> [--gate]` — no network, no trust in
the machine:

- **Signature**: the commit's GPG signature is valid against the repo's
  public bundle `scripts/.provenance/pub.asc` (both the legacy trailing
  `gpgsig` block and the modern `gpgsig` header are read).
- **Pin**: the signing fingerprint is in the pinned list and NOT in the
  revocation list. **Revocation beats pinning** and is permanent.
- **The hole**: a pipeline-shaped subject (`[plan]` / `[task …]` /
  `[success …]`) with no `Swbp-Role` trailer is a non-broker pipeline
  commit — a failure by construction.
- **Trailers**: well-formed `Swbp-Role` / `Swbp-Model` / `Swbp-Run`.
- **Evidence**: the `Swbp-Prompt-SHA256` / `Swbp-Reply-SHA256` trailers
  recompute from the commit's OWN tree, and no later commit may modify
  the evidence paths (tamper check).

**In-scope boundary**: the first SIGNED broker commit (inclusive).
Earlier commits are `pre-m2`; non-pipeline commits are out of scope.
Report mode (default) always exits 0 and names every failure; `--gate`
exits 1 on any in-scope failure (the T1 flip, M2b).

## The key

- **Type**: Ed25519, sign-only, no passphrase (headless broker), 2-year
  expiry.
- **Home**: `~/.swbp/provenance/gnupg` (dedicated; never the user's
  `~/.gnupg`). Private backup: `~/.swbp/provenance/provenance-key.gpg`
  (mode 600).
- **Current anchor** (as of 2026-09-04, init):
  - uid: `swbp-provenance-20260904T023818Z-16274@swbp.invalid`
  - fingerprint: 346C7C0F2D471E68576CF9166E87DD78A1461240
  - expires: 2028-09-03
  - **Authoritative anchor**: `scripts/.provenance/pub.asc` in each repo
    (the bundle; it grows on rotation). This section is a convenience
    copy — the bundle is the truth.
- **Pin file** (machine tier, CEO-only writer):
  `~/.swbp/provenance/pinned-fingerprints`. Revocation list:
  `~/.swbp/provenance/revoked-fingerprints`.

## Lifecycle procedure

All commands: `scripts/git-provenance.sh <cmd>` (run on the machine that
makes pipeline commits).

| Command | Effect |
|---|---|
| `init` | Create the key, pin it, print the public bundle (commit it to `scripts/.provenance/pub.asc` in every repo that runs the pipeline). |
| `active` | Show the active fingerprint. |
| `rotate` | Create a NEW key (unique uid), make it active, pin it, back up the old private key. **Overlap**: both keys verify until the old one is retired — commit the GROWN bundle (old + new) to every repo. |
| `revoke <fpr>` | Move a fingerprint to the permanent revocation list (beats pinning). Use for compromise. |
| `retire <fpr>` | Same mechanism, benign marker — use after a clean cycle on the successor key. |

**Rotation discipline**: rotate → commit the grown bundle everywhere →
run one clean cycle on the new key → `retire` the old fingerprint.
Commits made by the old key during the overlap still verify (it is
pinned, not revoked).

## What this is NOT

- Not model-side signing (D-127 stands: models get no git access).
- Not a keyserver / no network in verification.
- Not retroactive: pre-M2 history is `pre-m2`, never re-attested.
- Not a replacement for the release gate: provenance verifies WHO/WHAT
  made a pipeline commit; the release gate verifies the SUITE is green.

## Who wrote the code: what the checks can and cannot say (D-319, D-320)

`scripts/authorship.py` compares each file the coder wrote with what its prompts
held. `scripts/finished_code.py` judges a brief before the coder sees it. Both
compare text. Neither proves authorship or intent.

**Tuning set** (568 first-attempt briefs of four apps, each once; "measured" is what
authorship.py found in the finished file): 161 of 201 supplied briefs refused, 6 of
244 independent ones wrongly refused, 0 of 10 approved prototypes.

**Unseen evaluation 1** (rules frozen at `b45e7d8`, run once; `docs/evaluation/finished-code-unseen.py`):

| Material | Should be | Result |
|---|---|---|
| independent briefs | accepted | 5 of 200 refused (false alarms 2.5%) |
| supplied briefs, 3 lines or more | refused | 50 of 57 (missed 12%) |
| supplied briefs, under 3 lines | below the limit | 5 of 37 refused |
| real functions, 3 statements up, 6 layouts the tests know | refused | 221 of 258 (missed 14%) |
| the same in 10 layouts the tests did not know | refused | 48 of 258 (missed 81%) |
| document sections | accepted | 45 of 377 refused; 44 held a code block, 1 held none |

The layouts were then improved on tuning material only, and frozen again at `d3037f5`.

**Unseen evaluation 2** (other repositories, new draw, ten layouts thought up after
the freeze, run once): known layouts 179 of 194 refused (missed 8%); unknown layouts 51 of
194 (missed 74%); document sections 27 of 348 refused, all holding real code. The briefs of
evaluation 1 gave almost the same counts again, which is a regression check, not validation.

So the check before the build stops careless and habitual supplying. **It does not
stop someone who disguises code on purpose.** After the build, authorship.py compares
the file with the prompt line by line. On 198 functions it recognised 15 of 16
layouts every time, and code written as JSON strings 105 times. It cannot see code told in
prose, or copied with other names.

## Enforced, reported, or left to the agent (D-319 to D-329)

| Protection | Kind |
|---|---|
| Finished code in spec, plan or revised brief | enforced before the build, for recognised layouts |
| Code by another role in an open milestone | enforced: the build stops without a recorded yes |
| A success without evidence that checks ran | enforced |
| App guidance that recommends supplying code | enforced at the freeze, for known wording |
| A confirmed breach without the CEO's yes, or an audit that did not finish | enforced: no acceptance (`--gate`), no publication (guard before a push and in CI) |
| Tests and rules as two verdicts | recorded in `.pipeline-adherence.json`; printed at the end of a build, at landing and first in the closing report |
| A closing report confirmed false, about another revision, or missing for a milestone built since D-333 | enforced: no publication until a true one is recorded |
| Supplied code in disguise, cosmetic freezes, edits inside a coder commit, a report with a second reading, an earlier milestone without one | reported by the audit, not stopped |
| Which model held a seat | reported when given; else "not recorded" |
| Asking the CEO first, quoting their words truthfully, reporting a local failure at once, obeying the order of instructions | depends on the agent |
| Forged commits, approvals, evidence, or edits to Blueprint itself | not prevented: everything runs as one user |
