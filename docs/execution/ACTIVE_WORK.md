# Gluons shared work tracker

Updated December 3, 2026 (IST). Starting baseline `c5db6a9` on `main`.

## Current work

| Agent | Package and status | Files and acceptance |
|---|---|---|
| Codex | EX-03 · GitHub sandbox passed · `codex/erpnext-revocation-proof` | Removing the writer key blocked the next approved draft. A read-only ERPNext user verified that the original draft was still the only record. The proof files are available for the next claim after merge. A hosted write still needs an approved window. [PR #36](https://github.com/kowstav/gluons_app/pull/36) · [Provider sandbox run](https://github.com/kowstav/gluons_app/actions/runs/46887214056) |
| Gemini | EX-05 · Merged · `codex/ex05-chat-setup-resume` | Added `list_workflow_setups` resumption context, confirmed healthy accounts per setup area (`grants_authority: false`), fresh Passport country suggestion fallback, live `linked_state` and adjusted next tools for paused or cancelled automations and launch plans, and rejection of paused/cancelled launch plans when linking. Verified locally (84 tests) and on GitHub CI against real PostgreSQL and MCP socket fixtures (not hosted assistant/provider proof). Files `setup_guidance.py`, `setup_sessions.py`, `test_mcp_tools_contract.py`, `test_setup_sessions.py`, and `EX05_CHAT_FIRST_SETUP.md` are available for the next claim. [PR #40](https://github.com/kowstav/gluons_app/pull/40) · [CI](https://github.com/kowstav/gluons_app/actions/runs/46916757463) |
| Codex | EX-09 · Worker recovery merged | GitHub verified durable retries, approval wakeups and replacement-worker fencing. The real ERPNext sandbox verified duplicate delivery, readback after a lost response, and credential revocation. The runtime files are available for a new claim. [PR #38](https://github.com/kowstav/gluons_app/pull/38) · [CI](https://github.com/kowstav/gluons_app/actions/runs/46934537235) · [ERPNext proof](https://github.com/kowstav/gluons_app/actions/runs/46934697739) |
| Codex | EX-09 · Alert configuration prepared · `codex/ex09-observability-controls` | Terraform controls the worker schedule and its silence alert together. The test queue cleanup in `apps/api/tests/conftest.py` keeps delayed simulator work within its originating test. The hosted alert and restore were verified on December 3. The changed files are available for a new claim. [PR #39](https://github.com/kowstav/gluons_app/pull/39) · [Deployment status](../DEPLOYMENT_STATUS.md) |
| Codex | EX-05 / EX-07 · Gmail label intake · `codex/ex05-gmail-label-intake` | Chat saves Gmail labels against a linked order draft. The owner reviews the exact mailbox, task and labels on a focused page. GitHub checks versioned consent, separate write authority and fictional mailbox intake. The Gmail files are available for a new claim after merge. |
| Unassigned | EX-07 · Typed handoffs for additional providers | Follow the Gmail pattern for other supported setup areas while keeping each provider's consent and action authority separate. |
| Codex | EX-13 · Second assistant continuity fixture · `codex/ex13-assistant-continuity` | The GitHub contract test covers two independent OAuth/MCP connections operating on the same shadow task, current role enforcement, and selective access and refresh revocation. The test file is available for the next claim after merge. Live verification in a second assistant app remains open. |
| Codex | EX-09 · Hosted recovery verified | The hosted worker recovered one verified simulator draft after interruption. The owner confirmed one email alert and eleven checks passed against the isolated Cloud SQL restore. The staging window closed after 34 minutes and 24 seconds, and the file claim is released. [Deployment evidence](../DEPLOYMENT_STATUS.md) |

| Codex | EX-03 · Fictional Gmail to ERPNext · `codex/ex03-simulated-gmail-orders` | The GitHub fixture exercises scoped Gmail intake with a provider double, mandatory owner approval, and independent readback from disposable upstream ERPNext. The test files are available for the next claim after merge. |

| Codex | EX-08 · Fictional commerce and payment scenario · `codex/ex08-commerce-simulation` | The Northline fixture exercises signed store connection and confirmation, merchant review, checkout authorization and readback, a lost capture response, refund, settlement, and effective order scopes. The fixture and commerce read path are available for the next claim after merge. |

| Codex | EX-11 / EX-15 · Supplier discovery and quote simulation · `codex/ex11-supplier-simulation` | The fixture adds paginated discovery and conditional supplier replies. The Gluons draft worker applies quantity, currency, landed budget, lead time and expiry requirements to source-linked quotes. The files are available for the next claim after merge. |

| Codex | EX-12 · Fictional carrier and fulfillment · `codex/ex12-carrier-simulation` | The test-only dispatch action obtains independent carrier readback for the Gluons receipt. The fixture rejects label-only and malformed tracking states, requires a distinct approval for the Shopify record, and carries delivery as a separate event. The files are available for the next claim after merge. |

| Codex | EX-11 · Stateful storefront publication · `codex/ex11-storefront-simulation` | The fixture stages and independently reads back two drafts, recovers a lost publication response, rejects a changed description under its prior approval, and verifies publication after renewed approval. The files are available for the next claim after merge. |

| Codex | EX-11 · Fictional supplier payouts · `codex/ex11-payout-simulation` | The test-only payout transport exercises signed limits, changed destination and separate approval, a lost payout response, receipt reconciliation and a returned payment through the normal gateway. The files are available for the next claim after merge. |

| Codex | EX-09 · Business alert routing and acknowledgement · `codex/ex09-alert-simulation` | Claim `events.py`, `tasks.py`, `authz.py`, notification routes, the notification model and migration `0018`, data export, the alert MCP tool, the Gmail attachment-review producer, alert fixtures and the focused workflow. Validate role routing, quiet hours, fallback, independent acknowledgement and delivery replay using the local mail sink in GitHub. |

| Codex | EX-09 · Four-business release rehearsal · `codex/ex09-business-rehearsal` | Claim the versioned week fixture, rehearsal test, focused workflow summary and evidence docs. Check at least 50 unique events across seven business days, approved ERP drafts, dispatch, settlement and procurement reviews, retries and tenant separation without cloud spend. |

| Codex | EX-11 · Fictional digital checkout and learner access · `codex/ex11-digital-course` | Claim the payment fixture, digital course test, simulation workflow and current evidence. Verify paid checkout, exact approval for access, duplicate delivery, full refund and revocation against a separate fictional classroom. |

| Codex | EX-06 · Passkey sign-in and email recovery · `codex/ex06-passkey-sign-in` | Claim migration `0019`, identity and passkey services/routes, account recovery controls, Playwright identity check, and current identity evidence. Verify WebAuthn sign-in, single-use browser binding, recovery via fresh email proof and preserving separate policy approval. |

| Codex | EX-15 · Fieldstone service booking and draft invoicing · `codex/ex15-fieldstone-service` | Claim the service fixture, focused simulator workflow and evidence notes. Verify dispatch draft, accepted quote revision, owner-approved booking, separate customer acceptance of work, and independently read draft invoice. |

| Codex | EX-12 · One fictional checkout through delivery · `codex/ex12-checkout-delivery` | Claim the carrier test setup, physical checkout fixture, simulator workflow and current evidence. Check one store order from payment readback through carrier handoff, a verified plan-bound fulfillment and separately observed delivery. |

| Codex | EX-11 · Fictional independent website CMS · `codex/ex11-cms-publication` | Claim the versioned CMS fixture, focused simulator workflow and evidence notes. Verify draft preview, exact revision approval, separate authors and publisher scope, independent public readback, and recovery after a lost response. |

| Codex | EX-07 · Chat guidance and trial composition · `codex/ex07-assistant-guides` | Claim Gluons assistant guides, MCP guide tool, typed trial handoffs, focused MCP cases and current chat documentation. Verify guide scope, valid tool references and one linked draft-only shipping review per eligible order trial. |

| Codex | EX-11 · Fictional purchasing and payout match · `codex/ex11-purchase-match` | Claim the supplier payout simulator and current verification notes. Require an approved purchase order, full receipt and exact invoice revision before the fictional transfer, including separate warehouse and supplier actors. |

| Codex | EX-06 · Hosted sign-in hardening · `codex/ex06-hosted-sign-in` | Claim migration `0020`, identity session and MFA service and routes, API browser client, focused auth tests and current release notes. Forward-port the session-bound CSRF and single-use second factor changes from older PR #14 onto current main. |

| Codex | EX-05 / EX-07 · Reuse the confirmed ERPNext account from chat · `codex/ex05-erpnext-reuse` | Claim guided setup, MCP tool, owner guide, and the focused setup test. Bind an owner-selected and confirmed ERPNext account to the linked order draft without acquiring new provider grants. |

| Codex | EX-09 · Owner-configured operational alerts · `codex/ex09-alert-settings` | Claim migration `0021`, organization alert rules, delivery integration, MCP scope and tools, export and deletion, and local-outbox acceptance. Verify that the owner can route supported events with quiet hours and acknowledgement. |

| Codex | EX-09 · Low-cost private pilot profile merged | GitHub validated all Terraform roots and four mocked production plans. The Terraform and deploy files are available for the next claim. Actual costs, capacity and restore remain hosted acceptance checks. [PR #63](https://github.com/kowstav/gluons_app/pull/63) · [CI](https://github.com/kowstav/gluons_app/actions/runs/47399581955) |

| Codex | EX-07 · Guided field service trial merged | GitHub verified a typed chat trial, independent schedule constraints, replay protection, pause, and a trial emergency visible to the owner with zero email. The changed files are available for the next claim. [PR #64](https://github.com/kowstav/gluons_app/pull/64) · [Focused simulation](https://github.com/kowstav/gluons_app/actions/runs/47402247654) · [Full CI](https://github.com/kowstav/gluons_app/actions/runs/47402247656) |

| Codex | EX-09 · Concurrent supplier payout test merged | GitHub verified that a pending fictional payout counts against the monthly policy before provider acceptance. The competing approved request was denied and the first payout and return were reconciled. The files are available for the next claim. [PR #65](https://github.com/kowstav/gluons_app/pull/65) · [Simulation](https://github.com/kowstav/gluons_app/actions/runs/47403079222) |

| Codex | EX-03 / EX-09 · December 5 staging window closed · `codex/ex09-dec05-hosting` | Verified the `b9b339b` rollout, chat shadow trial, one separately approved fictional ERPNext draft with independent readback, writer revocation, rollback, and isolated restore. Cloud SQL is stopped, the worker schedule is paused and all temporary resources are removed. Staging is available for the next approved window. [Hosted rollout](https://github.com/kowstav/gluons_app/actions/runs/47424446946) · [Evidence](../DEPLOYMENT_STATUS.md#hosted-chat-and-recovery-rehearsal-on-december-5-2026) |

| Codex | EX-02 · Staging Gmail OAuth configured · `codex/ex02-staging-gmail-client` | Verified the exact caller and redirect at Google and the scoped configuration on the API, MCP and worker. Cloud SQL stayed stopped and the schedule stayed paused during configuration. Mailbox owner consent is the next step. [Evidence](../DEPLOYMENT_STATUS.md#staging-gmail-oauth-client-configured-on-december-5-2026) |

| Codex | EX-02 · Gmail callback deployed · `codex/ex02-gmail-consent-evidence` | Hosted smoke verified the encrypted return through the web origin and rejection without a signed-in owner. Cloud SQL is stopped and the recurring worker is paused. Owner mailbox consent and exact-label intake acceptance remain open. [PR #68](https://github.com/kowstav/gluons_app/pull/68) · [Evidence](../DEPLOYMENT_STATUS.md#gmail-callback-session-fix-on-december-5-2026) |

| Codex | EX-02 · December 10 staging window closed · `codex/ex02-dec10-staging-results` | Verified the rebuilt API and web images on all five staging services and the synthetic Gmail callback. The hosted assistant returned `INVALID_ARGUMENT` when asked to prepare a connection. No real OAuth callback was observed. Cloud SQL is stopped and the schedule is paused. The guided setup now provides an owner link even when the assistant has only planning scopes. [Patch](https://github.com/kowstav/gluons_app/pull/70) · [Evidence](../DEPLOYMENT_STATUS.md#staging-release-and-gmail-rehearsal-on-december-10-2026) |

| Codex | EX-09 · Isolate the production target · `codex/ex09-production-target-guard` | Configured a main-only GitHub production environment with the repository owner as required reviewer. Protect the deployment workflow, rollout script and related tests from a shared cloud project or public hostname. Production cloud provisioning still needs a separate approved target. |

| Codex | EX-07 / EX-05 · Feed-first workspace and assistant settings · `codex/ex07-feed-and-assistant` | Claim `console.tsx`, `workspace.tsx`, `workspace.css`, launch detail and owner browser tests, notification paging in `tasks.py` and `oversight.py`, run reporting in `reports.py`, and MCP guides and budget handoffs. Feed, Live, Insights and the hidden Advanced menu are implemented. `first_request` and `change_settings` use supported actions and owner approvals. The PR head is the handoff commit. Check its GitHub results and resolve any failing checks before merging. This file claim ends at merge. Verify the hosted app in the next approved staging window. [PR #73](https://github.com/kowstav/gluons_app/pull/73) |

| Codex | EX-07 / EX-09 · Redesign staging preview · `codex/ex09-redesign-staging-evidence` | All five staging services serve the scanned `4c1b226` redesign. The public pages, daily operational counts, $0 shadow fixture and focused Gmail owner link passed hosted checks. Codex operates the owner preview through the 17:45 IST cutoff and records shutdown. The worker schedule stays paused. Claude and Gemini can continue independent source work. [Deployment evidence](../DEPLOYMENT_STATUS.md#redesigned-workspace-staging-preview-on-december-10-2026) · [Coordination PR](https://github.com/kowstav/gluons_app/pull/74) |

| Codex | EX-09 · Redesign release smoke guard · `codex/ex09-redesign-smoke-guard` | Claim `scripts/cloud_run_rollout.py`, its offline tests and the deployment runbook. The staged Feed, Live, Insights and signed-out session checks are now covered by the normal deployment smoke path. Ten offline checks passed. Check CI in the separate PR. This file claim ends at merge. [PR #75](https://github.com/kowstav/gluons_app/pull/75) |

## Working together

- Codex, Claude and Gemini use this file as the shared handoff. Add or update your row before editing. Include your branch, file claim, latest commit or PR, checks and results, and the next step someone else can take. Release the claim when you hand off or merge.
- Read this file, check remote branches and open PRs, then write your claim with the package, branch, files, and expected check. Use separate worktrees and branches for implementation.
- If two claims need the same file, migration, or staging resource, agree which agent owns it here before either edits or operates it. Request a handoff or pick independent work while waiting.
- Keep each claim current. When opening or merging a PR, record the link and check results, then mark the files available for the next agent. Record the scope and evidence class of each test.
- Keep credentials, tenant data, and raw provider evidence out of this file and the repository. One named operator controls any staging window, budget and cleanup. Follow the release gates before activating real workflows. [Working agreement](05_AGENT_WORKING_AGREEMENT.md) · [Release gates](06_VERIFICATION_AND_RELEASE.md)

## Shared status and dependencies

- The December 5 window verified the current staging release, one hosted fictional ERPNext draft and separate readback. The worker schedule is paused and the staging database is stopped. Gmail consent and acceptance with a real business remain open. [Deployment evidence](../DEPLOYMENT_STATUS.md)
- Engineering owns further in-chat setup, reusable workflow composition, provider failure coverage, and operational acceptance. The business owner chooses the first consenting workflow and provider accounts, approves access and a bounded cloud window, and completes owner consent and physical passkey checks as needed. [Execution plan](03_EXECUTION_PLAN.md) · [Release audit](09_RELEASE_AUDIT_2026-11-28.md)
