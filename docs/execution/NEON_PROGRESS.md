# Neon production-readiness progress

Live coordination log for the Neon agent. Read this before editing so agents do not change the same file at the same time. The shared claim table is still [ACTIVE_WORK.md](ACTIVE_WORK.md); this file holds Neon's detailed, current state.

- **Agent:** Neon
- **Worktree:** `C:\Users\91707\Downloads\gluons_app\.gluons-data\worktrees\neon-production-readiness`
- **Branch:** `neon/production-readiness`, based on `origin/main` at `4c1b226`
- **Started:** December 10, 2026 (IST)
- **Status:** PR ready for review and merge (isolated from `claude/production-readiness`).

## Do-not-touch list (owned by Claude Code on `claude/production-readiness`)

Claude Code is running a backend production-readiness audit in `C:\Users\91707\Downloads\gluons_app`. Neon did not edit any of these files:

- `.env.example`
- `apps/api/src/gluons/api/deps.py`
- `apps/api/src/gluons/api/routes/auth.py`
- `apps/api/src/gluons/api/routes/organizations.py`
- `apps/api/src/gluons/config.py`
- `apps/api/src/gluons/db/session.py`
- `apps/api/src/gluons/identity.py`
- `apps/api/src/gluons/mail.py`
- `apps/api/src/gluons/runtime/worker.py` (`_housekeeping` handler only)
- `apps/api/tests/test_business_rehearsal.py`
- `apps/api/tests/test_security_hardening.py`
- `apps/api/tests/test_platform_hardening.py`
- `docs/ARCHITECTURE_DECISIONS.md`
- `docs/DATA_EXPORT.md`
- `docs/BLUEPRINT_TRACEABILITY.md`
- `docs/runbooks/secrets_and_webhooks.md`
- `docs/traceability.yaml`
- `docs/execution/CLAUDE_PROGRESS.md`

## Files Neon edited

| File | Why | State |
|---|---|---|
| `docs/execution/NEON_PROGRESS.md`, `docs/execution/ACTIVE_WORK.md` | Progress log & shared claim row | Done |
| `apps/api/src/gluons/analytics_jobs.py`, `runtime/worker.py`, `billing.py`, `runtime/lifecycle.py` | Wire `trials.expire`, `reports.anomalies`, and hourly `housekeeping.runtime` (expired `BudgetHold` + external identity intents purge); always emit `"job dead-lettered"` alert log + owner Feed notification; isolate per-tenant scheduler/analytics errors; validate interval triggers & policy expiry/signature on readiness | Done, tested |
| `apps/api/src/gluons/trials.py`, `events.py`, `policy.py`, `net.py`, `data_export.py`, `orders.py`, `knowledge.py`, `oauth/service.py`, `model_gateway.py` | Block `FIELD_REP` tampering in `trials.configure`; sanitize alert email subjects & filter deleted orgs in `events.deliver_urgent`; normalize email/domain recipient filters & enforce `@`; harden SSRF via IPv4-mapped unwrap + `not is_global`; export `trial_handoff` on `multichannel_order_entry`; validate ISO delivery dates & use UTC; search knowledge titles; handle missing refresh row safely; release `BudgetHold` on unexpected model inference errors | Done, tested |
| `apps/api/src/gluons/connections/gmail_sync.py`, `google.py`, `service.py`, `health.py` | Isolate per-subscription maintenance failures, extract HTML-only emails via `extract_bytes`, retry JWKS lookup once on `kid` miss; map Google HTTP/JSON errors to `EXTERNAL_UNAVAILABLE` (502); row-lock Gmail refresh & use `needs_reauth`; add safe live `erpnext` health check | Done, tested |
| `apps/api/src/gluons/connectors/erpnext.py`, `gmail.py`, `shopify.py`, `commerce/shopify.py`, `commerce/service.py` | Close `GuardedClient` sockets & use UTC dates in ERPNext connector; map malformed Gmail/Shopify JSON cleanly; prevent Shippo 401/403 from marking healthy Shopify connections `needs_reauth`; translate `ProviderError` & Pydantic `ValidationError` cleanly in `commerce/service.py` | Done, tested |
| `apps/api/src/gluons/api/routes/whatsapp.py`, `voice.py`, `commerce.py`, `mcp/server.py` | Offload sync webhook handlers to `run_in_threadpool`; add typed `Provider` enum (`Literal[...]`) and capability docs to MCP `connect_service` & `connection_begin` | Done, tested |
| `apps/web/src/lib/api.ts`, `apps/web/src/components/console.tsx`, `apps/web/tests/owner-flow.spec.ts` | Fix 7 broken notification/handoff deep links (`/approvals/{id}`, `/incidents/{id}`, `/assist/{id}`, `/trials/{id}`, `/skills/{slug}`, `/tasks/{id}/runs/{run_id}`, `/plans/{id}`); fix `TrialStudio` comparison `pass_criteria` (`min_cases`, `min_accuracy`); apply Claude's web findings #1 (owner-only `owner`/`approver` role pickers), #2 (readable MFA setup + copyable key & recovery codes), #4 (`owner_second_factor_required` UX + immediate session update on authenticator confirm); color `needs_reauth`/`reconciliation_required` badges | Done, tested |
| `apps/api/tests/test_neon_production_readiness.py` | 9 focused regression tests covering backend, security, Gmail, connectors, commerce, and MCP schema fixes | Done, 9/9 passed |

## Work log & verification results

**Evidence class:** Local embedded PostgreSQL (cluster `neon-production-readiness`, `PGTZ=UTC` standing in locally for Claude's unmerged `db/session.py` UTC fix), local provider doubles/mocks, local `apps/sandbox_erp`, and local Playwright (Chromium desktop + mobile). **Not** live cloud provisioning or live provider acceptance.

| Item / Check | Scope & Environment | Result |
|---|---|---|
| `ruff check apps/api` | All API Python code + tests | Passed (0 errors) |
| `scripts/check_traceability.py` | Blueprint traceability matrix | Passed (`86 requirements, 0 problems`) |
| `pytest tests/test_neon_production_readiness.py -v` | Isolated PostgreSQL + doubles/mocks | **9 passed** (0 failed) |
| `pytest -q` (full backend suite, `PGTZ=UTC`) | Isolated PostgreSQL + `apps/sandbox_erp` | **926 passed**, 1 timing flake (`tests/test_business_rehearsal.py::test_four_fictional_businesses_rehearse_a_week` 2.5s retry-delay race on Windows, already fixed by Claude on `claude/production-readiness`) |
| `npm run typecheck --prefix apps/web` | TypeScript `--noEmit` | Passed |
| `npm run lint --prefix apps/web` | Web lint (`tsc --noEmit`) | Passed |
| `npm run build --prefix apps/web` | Next.js 16.4.6 production build | Passed |
| `npm run test:e2e --prefix apps/web` | Real local API + PostgreSQL (`desktop` + `mobile` Chromium) | **20 passed** (10 desktop + 10 mobile) |

## Coordination handoff notes

- **For web UI after Claude's `claude/production-readiness` PR merges to `main`:**
  - Wire Claude's Finding #5 (`PATCH /v1/organizations/current/members/{id}` `approval_tier_limit` editor for owners) and Finding #7 (`GET`/`DELETE /v1/organizations/current/invitations` pending invitation list & cancel button) into `apps/web/src/components/console.tsx`. (Neon intentionally deferred calling those endpoints from the web UI until Claude's backend routes merge to `main`.)
  - Add a QR code helper if desired on Account Security (copyable `secret`, manual `otpauth://` disclosure, and recovery code list with copy button are already live).

## Remaining owner-only production launch gates

All pre-launch software work in this branch is complete and locally verified. Only live infrastructure provisioning, external provider consent/accounts, and owner governance checks remain for launch:

1. Merge Claude Code's `claude/production-readiness`, Codex's staging/smoke PRs, and Neon's `neon/production-readiness` PR into `main` with green GitHub Actions CI.
2. Provision the **separate** production GCP project, billing budget, DNS/domains, Secret Manager secrets, OAuth clients (`public_api_url` / `public_web_url` callbacks), and deploy production Terraform + Cloud Run rollout (`terraform apply` requires explicit owner authorization).
3. Complete live owner account onboarding & verification in Gluons Web: Gmail OAuth consent + exact-label intake test, Shopify/ERPNext/WhatsApp Business/ElevenLabs live accounts & carrier/KYC checks, SMTP delivery check, and physical security-key/passkey sign-in & policy-signing test.
4. Execute the bounded live canary (per `docs/execution/06_VERIFICATION_AND_RELEASE.md`) before enabling unattended live modes.
