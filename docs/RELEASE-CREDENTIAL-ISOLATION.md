# Production Credential Isolation Proposal (Deferred — Requires CEO Approval)

**Status:** Proposal only. No live credentials, Wrangler profiles, or production access configurations have been modified.

## 1. Problem Statement

On the current single-user macOS workstation, AI agents and Night Manager execute as the same OS user (`arc.elixir`) who holds interactive Cloudflare/Wrangler credentials (`~/.wrangler` / OAuth tokens / API tokens). As a result:

- Inside managed Blueprint and Night Manager workflows (`swbp deploy`, `manager/release.py`), deployment is **technically gated** by `release_eligibility.py` (exact-commit readiness seal, role-integrity audit, `origin/main` alignment, commit-bound HMAC CEO approval, and mandatory live asset verification).
- Outside managed workflows, any agent with shell access can still invoke raw `wrangler deploy` or Cloudflare REST APIs directly using the ambient user credentials.

## 2. Recommended Architecture Options

### Option A (Strongest — Recommended): GitHub Actions Protected-Branch Deployment
Move Cloudflare production deployment credentials **off the workstation entirely** and into a GitHub Actions `production` environment:
1. Store `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` strictly in GitHub Actions `production` environment secrets (never on the local Mac).
2. Restrict the GitHub Actions workflow to trigger only on pushes to protected `main` (which already require `.githooks/pre-push` + CI `guard` + `test` checks) or explicit `workflow_dispatch` with required reviewer approval.
3. Run `scripts/release_eligibility.py --require-origin-main` inside the GitHub runner, stage assets from the checked-out `main` commit, deploy via Wrangler, and verify live served asset SHA-256 hashes.
4. **Enforcement boundary:** Local agents cannot deploy to Cloudflare under any circumstance, even with unrestricted local shell access, because no production token exists on the Mac.

### Option B (Local Workstation Boundary): Dedicated Non-Interactive Deploy User + `sudoers` Wrapper
If local deployment from the Mac must remain available:
1. Create a dedicated local macOS service account (e.g., `_swbp_deploy`) owning a `0600` token file (`/etc/swbp/cloudflare-everything.token`) and `WRANGLER_CONFIG_DIR`.
2. Remove interactive Wrangler login (`wrangler logout`) from the `arc.elixir` user profile.
3. Allow `arc.elixir` via `/etc/sudoers.d/swbp-deploy` to execute **only** the immutable root-owned wrapper `/usr/local/libexec/swbp-deploy-wrapper <app> <commit>` (no arbitrary arguments or shell pass-through), which runs `scripts/release_deploy.py` with `isolate_credentials: true` and `cloudflare_token_file` pointing at the `_swbp_deploy`-owned token.
4. **Enforcement boundary:** Agents running as `arc.elixir` cannot read the token file or call raw `wrangler`; every deploy must pass `release_deploy.py` and `release_eligibility.py`.

## 3. CEO Approval Key Isolation (`SWBP_CEO_APPROVAL_KEY`)

Similarly, store the HMAC key used by `swbp approve-release` / `release_eligibility.py` outside agent-readable paths (for example, in macOS Keychain with Touch ID / interactive confirmation or a root/CEO-only file passed at approval time) so an agent cannot forge `.measurement/ceo-release-approval.json`.

## 4. Migration & Rollback Plan (After Explicit CEO Approval)

1. Provision a scoped Cloudflare API token (Workers Scripts: Edit, D1: Edit if needed, restricted to the specific account/zone).
2. Configure Option A (GitHub Actions `production` environment) or Option B (`_swbp_deploy` wrapper), leaving the existing local token intact during dry-run verification.
3. Run one verified dry-run + live test release through the isolated path and confirm live asset SHA-256 verification succeeds.
4. Revoke/remove the ambient `~/.wrangler` session from `arc.elixir`.
5. **Rollback:** Re-authenticate `wrangler login` interactively as `arc.elixir` if emergency manual recovery is ever required (recorded as a governance exception).
