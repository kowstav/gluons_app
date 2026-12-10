# Claude production-readiness progress

Live coordination log for the Claude Code agent. Read this before editing so two agents do not change the same file at the same time. The shared claim table is still [ACTIVE_WORK.md](ACTIVE_WORK.md); this file holds Claude's detailed, current state.

- **Agent:** Claude Code (Opus 5.5)
- **Checkout:** `C:\Users\91707\Downloads\gluons_app` (the main checkout, not a Codex worktree)
- **Branch:** `claude/production-readiness`, rebased onto `origin/main` at `aec90f9` (after PRs #73 and #75)
- **Started:** December 10, 2026 (IST)
- **Status:** In review (December 10, IST). Committed and opened as a ready-for-review pull request into `main`; the PR link is in Claude's [ACTIVE_WORK.md](ACTIVE_WORK.md) row. The claims below end when it merges.

## Other agents (as of December 10)

- **ChatGPT/Codex:** PR #73 (Feed, Live, Insights) is merged, which ended its file claim on the web shell, feed, notifications and reports. Its current claim is the redesign staging preview on `codex/ex09-redesign-staging-evidence` (cloud operation; `DEPLOYMENT_STATUS.md`). Claude does not operate staging or edit that file.
- **Neon:** `neon/production-readiness` in `.gluons-data/worktrees/neon-production-readiness` claims the worker scheduler and dead-letter path (not `_housekeeping`), connectors, commerce, webhooks, `mcp/server.py` and the web app. It is taking the web-side items under "Findings for web owners" below. Claude does not edit those files. See [NEON_PROGRESS.md](NEON_PROGRESS.md) on that branch.

## Claude's scope

Backend and platform production-readiness: audit the API, worker, policy, gateway, identity and data-rights code for defects that stop a real owner from using Gluons end to end, fix them with focused tests, and keep CI green. No cloud apply, paid provider action, staging operation or real external message.

## Files Claude is editing

| File | Why | State |
|---|---|---|
| `docs/execution/CLAUDE_PROGRESS.md` | This log | Done |
| `docs/TEST_RESULTS.md` | Dated entry for this round | Done |
| `apps/api/tests/conftest.py`, `.gitleaksignore` | PR #77 CI fixes: keep rate limits off after a settings reload; reviewed ignore for the synthetic key in commit `605009e` | Done |
| `apps/api/src/gluons/db/session.py` | Pin every database session to UTC | Done, tested |
| `apps/api/src/gluons/identity.py` | Member management: tenant-bound ids, role validation, owner-only approval authority | Done, tested |
| `apps/api/src/gluons/api/routes/organizations.py` | Validate timezone and country on create/update | Done, tested |
| `apps/api/tests/test_platform_hardening.py` | New regression file for this audit | Done |
| `apps/api/src/gluons/api/deps.py`, `api/routes/auth.py` | Enforce `GLUONS_MFA_REQUIRED_FOR_OWNERS`; session reports `second_factor`; session IP uses the trusted-proxy address | Done, tested |
| `apps/api/tests/test_security_hardening.py` | Fix clock-boundary flake in `test_a_correct_code_clears_the_count` | Done |
| `docs/ARCHITECTURE_DECISIONS.md` | ADR-043 (approval authority), ADR-044 (owner second factor) | Done |
| `.env.example` | Comment for the owner second-factor flag; SMTP scheme note | Done |
| `apps/api/src/gluons/config.py`, `mail.py` | Hosted boot refuses file mail; `smtps://` implicit TLS support | Done, tested |
| `apps/api/src/gluons/runtime/worker.py` (housekeeping handler only) | Purge ended sign-ins and spent links after 30 days | Done, tested |
| `apps/api/tests/test_business_rehearsal.py` | Load-dependent flake in the lost-response check | Done, both timing paths tested |
| `docs/DATA_EXPORT.md`, `docs/runbooks/secrets_and_webhooks.md`, `docs/traceability.yaml`, `docs/BLUEPRINT_TRACEABILITY.md` | Retention note, SMTP note, link new tests | Done |

## Work log

| Time (IST) | Item | Result |
|---|---|---|
| Dec 10 | Read status docs, backlog, release audit, ChatGPT's uncommitted claim | Scope chosen to avoid web and feed files |
| Dec 10 | Baseline full backend suite on `main` (`GLUONS_TEST_CLUSTER=claude-readiness`, stop at first failure) | 1 failure: `test_alert_simulation.py::test_quiet_hours_and_acknowledgement_keep_dispatch_exceptions_distinct` |
| Dec 10 | Root cause: DB sessions inherited the server's local zone (IST on this machine), so a repeated acknowledgement serialised `+05:30` instead of `+00:00` | Fixed in `db/session.py` (`timezone=UTC` on all engines). Test passes |
| Dec 10 | Member management audit | Fixed: another business's membership id returned 500 (RLS `WITH CHECK` failure) instead of 404; unknown role returned 500 instead of 422; admin could grant or remove the approver role, which carries the owner's spend authority (blueprint doc 08: admin "cannot override owner legal/spend limits") |
| Dec 10 | Organization create/update audit | Fixed: PATCH accepted `timezone: null` (NOT NULL violation, 500) and any string as a time zone; onboarding stored lowercase countries that Passport confirmation later rejects. Countries are now upper-cased |
| Dec 10 | Probed every `/v1` route as a signed-in owner with empty, wrong-type and missing-id inputs | No 500s. Probe was temporary and removed |
| Dec 10 | `GLUONS_MFA_REQUIRED_FOR_OWNERS` was in `.env.example` but never read | Implemented (ADR-044). Default stays off |
| Dec 10 | `memberships.approval_tier_limit` was enforced on decisions but had no API to set it | `PATCH /v1/organizations/current/members/{id}` accepts `approval_tier_limit` (`R0`–`R4` or `null`), owner only, audited |
| Dec 10 | Sign-in sessions stored the proxy's socket address as the user's IP in hosted environments | Now uses the same trusted-hop address as rate limiting |
| Dec 10 | `test_security_hardening.py::test_a_correct_code_clears_the_count` flaked across a 30 s TOTP boundary (real-clock enrollment code, frozen Gluons clock) | Test now enrolls with the frozen clock, matching `test_email_sign_in.py` |
| Dec 10 | Full suite with fixes, run 2 (concurrent with focused runs) | All passed except `test_business_rehearsal.py::test_four_fictional_businesses_rehearse_a_week`. Passes alone. Cause: the lost-response retry is due 2.5 s later, so a slow `drain()` recovers it before the test looks for a `retrying` run. Test now finds the affected run by its `step.retry_scheduled` event; verified with normal and immediate retry timing |
| Dec 10 | Hosted mail audit | A hosted service could boot with `GLUONS_MAIL_TRANSPORT=file`, silently dropping sign-up and sign-in emails; now refused at boot (Terraform already sets `smtp` for every service and job). `smtps://` port 465 endpoints now work |
| Dec 10 | Retention audit | Expired or revoked sign-in sessions (IP address, browser string) and spent verification/reset links were never deleted. Hourly housekeeping now removes them 30 days after they end |
| Dec 10 | `ruff check apps/api`, `scripts/check_traceability.py` | Both clean (86 requirements, 0 problems) |
| Dec 10 | Invitation audit | Accepting an older invitation overwrote an active member's role, so a sole owner accepting a stale `viewer` invite left the business with no owner. Active members now keep their role; removed members rejoin with the invited role; the audit entry records the role actually held |
| Dec 10 | Expired verification link | Not a dead end (email-code sign-in verifies the mailbox), but the duplicate-registration email only said "You already have an account". It now points to `/login` and the email-code option. Tested end to end |
| Dec 10 | Invitation management | Pending invitations could not be listed or cancelled (valid for 7 days). Added `GET /v1/organizations/current/invitations` and `DELETE /v1/organizations/current/invitations/{id}`; tenant-bound, audited, and an admin cannot cancel an approver or owner invitation (ADR-043) |
| Dec 10 | Final full backend suite on the rebased work (`GLUONS_TEST_CLUSTER=claude-readiness`, embedded PostgreSQL as the restricted role) | **939 passed**, 0 failed, 0 skipped. Ruff clean; traceability 86 requirements, 0 problems |
| Dec 10 | Playwright (desktop Chromium and Pixel 7) against the real API | First start timed out: `.pgdata/web-e2e` was recovering from an unclean November 21 shutdown (finding 9). Rerun: **17 passed, 1 failed**. Desktop `Feed groups updates…` showed an empty Feed after Refresh; it passed 4 of 4 repeats and on mobile (finding 8) |
| Dec 10 | PR #77 CI | Two checks failed. **Secret scan:** gitleaks flagged the base64 signing-key test phrase in `test_platform_hardening.py` (same synthetic fixture already ignored for `test_core_identity.py`); the test now generates its key, and `.gitleaksignore` lists the reviewed finding in commit `605009e`, which cannot be rewritten without a force-push. **Python tests:** 4 failures (`429 RATE_LIMITED`, missing `csrf_token`). Root cause: `test_model_gateway.py` clears the settings cache, and the rebuilt settings re-enabled rate limits for every later test file; the new file's sign-ins then exceeded the shared test-client limit on CI's faster runner. `conftest.py` now disables limits through `GLUONS_RATE_LIMITS_ENABLED`, so a reload keeps them off. A check fails without the fix and passes with it; the seven affected files pass together locally |

## Findings for web owners

These are in web or MCP files owned by other agents (Neon has picked up 1, 2, 4 and 6), so Claude has not changed them.

1. **Role pickers** (`console.tsx`, Team panel): an admin now gets `403 FORBIDDEN` "Only an owner can grant or change approval authority" when choosing `approver` or changing an approver. Offer `owner` and `approver` only when `org.role === "owner"`, in both the invite and the per-member select, and disable the select on approver/owner rows for admins.
2. **Authenticator setup** (`console.tsx`, Account security): the enrollment response is rendered with `JsonView`, which shows the raw secret and `otpauth://` URI as JSON. Consider a QR code plus a copyable secret, and show recovery codes as a list.
3. **Country input** (onboarding form): the API now upper-cases the country, so the `pattern="[A-Za-z]{2}"` input is fine as-is. No change needed; noted so nobody adds client-side rejection.
4. **Owner second factor** (new API contract, ADR-044): `GET /v1/auth/session` now also returns `second_factor` (bool) and `owner_second_factor_required` (bool). When the deployment turns the requirement on, owner routes answer `403 SECOND_FACTOR_REQUIRED` until the owner signs in with a passkey or confirms an authenticator. The app should route an owner with `owner_second_factor_required && !second_factor` to passkey or authenticator setup instead of showing the raw error. Confirming an authenticator satisfies the current session immediately; enrolling a passkey does not (the session must come from a passkey sign-in), so after passkey enrollment prompt the owner to sign in again with it. The flag is off by default, so nothing changes until then.
5. **Approval limits** (new API contract): `PATCH /v1/organizations/current/members/{id}` accepts `{"approval_tier_limit": "R0".."R4" | null}` alone or together with `role`; `role` is now optional. Members already list `approval_tier_limit`. Owner-only. A small per-member select next to the role would expose it.
6. **MCP connection tools** (`mcp/server.py`, `connect_service` and `connection_begin`): `provider` and capabilities are free strings, so a host model can guess `"Gmail"` or `"read"` and get `PROVIDER_UNSUPPORTED`/`CAPABILITY_UNSUPPORTED`. Typing them as `Literal["gmail", "whatsapp_business", "shopify", "elevenlabs", "erpnext"]` and the four Gmail capability names (`connections/google.py` `CAPABILITIES`) would put the valid values in the tool schema. Claude has not edited `mcp/server.py` because ChatGPT's branch changes it.
7. **Pending invitations** (new API contract): `GET /v1/organizations/current/invitations` returns `{"invitations": [{id, email, role, invited_by, created_at, expires_at}]}` (pending only, no token data); `DELETE /v1/organizations/current/invitations/{id}` cancels one (`404` once accepted or cancelled). Both need `members:manage`. A "Pending invitations" list with a Cancel button under the Team panel's invite form would expose it.
8. **Feed refresh race** (`workspace.tsx`, `Feed.load`): responses are applied in arrival order, not request order. In development React runs the mount effect twice, and Refresh re-enables when the first request finishes while the second may still be in flight; a late empty response then replaces newer entries. The same can happen in production with Refresh, "Load older updates" and a business switch over a slow network. This caused one desktop Playwright failure (`toHaveCount(1)` on "New order" got 0). A request counter in a ref (ignore responses from superseded calls) or an `AbortController` would fix it.
9. **E2E database growth** (`apps/web/tests/start_api.py`): each Playwright run creates `gluons_web_e2e_<pid>` in `.pgdata/web-e2e` and never drops it (36 databases, 421 MB here), and the server is left running. After an unclean shutdown the next start spends over 90 seconds syncing and exceeds `pg_ctl`'s 60-second limit, so the web server fails to start. Dropping the database on exit, or stopping the server with `pg_ctl stop` after the run, would keep starts fast.

## Handoff

Template from [05_AGENT_WORKING_AGREEMENT.md](05_AGENT_WORKING_AGREEMENT.md#completion-and-handoff-template).

```text
Package / goal: Backend production-readiness audit: fix defects that stop a real owner from using Gluons end to end.
Base commit / branch / head commit: main aec90f9 / claude/production-readiness / the pull request head.
Result and user-visible behavior: Consistent UTC timestamps; admins can no longer hand out owner or approver authority;
  member ids resolve only in the current business; bad roles, countries and time zones give 422 instead of 500 or bad data;
  a stale invitation cannot demote an active member; pending invitations can be listed and cancelled; owners can set
  per-member approval limits; an optional owner second factor; real client addresses on sign-in sessions; ended sign-ins
  purged after 30 days; hosted services refuse file mail; smtps:// works; the duplicate sign-up email points to sign-in.
Changed files: see "Files Claude is editing" above.
Contract/schema changes: no migrations. New routes GET/DELETE /v1/organizations/current/invitations[/{id}].
  PATCH /v1/organizations/current/members/{id} takes role and/or approval_tier_limit. /v1/auth/session adds second_factor
  and owner_second_factor_required. New error SECOND_FACTOR_REQUIRED (only when GLUONS_MFA_REQUIRED_FOR_OWNERS=true).
  ADR-043, ADR-044.
Checks actually run: backend pytest 939 passed (embedded PostgreSQL, restricted role, Windows, Dec 10 ~17:31 IST);
  Playwright 17 passed / 1 failed (Feed race, finding 8), failing test then 4/4 on desktop; ruff passed;
  check_traceability 86 requirements, 0 problems; tsc --noEmit passed.
Provider evidence: none. SMTP scheme tests use a labelled provider double; no mail server, cloud or provider contacted.
Authorization/tenant/retry cases exercised: foreign membership and invitation ids (404), admin vs owner on
  owner/approver roles, limits and invitation cancel, last-owner protection, approval-limit enforcement on a decision,
  owner second factor across password, email-code, authenticator and passkey sessions, other roles unaffected.
Known limitations and untested paths: the web app does not yet use the new contracts (findings 1, 4, 5, 7);
  GLUONS_MFA_REQUIRED_FOR_OWNERS stays off until it does. No staging run. Docker and Terraform not run.
External blockers: none for this package.
Rollback: revert the commit; no schema change. Turning GLUONS_MFA_REQUIRED_FOR_OWNERS off disables the new 403.
Traceability/status update requested: done (traceability.yaml ID-02, ID-04; BLUEPRINT_TRACEABILITY.md regenerated; TEST_RESULTS.md).
Next package and receiving owner: web owners (ChatGPT/Codex, Neon) for findings 1-9.
```
