# Gluons completion plan

Written December 25, 2026 against `claude/mvp-demo` at `b777a38` (which contains #82 at `d87141f`), `main` at `94141d4` and #79 at `f9d45fc`. It turns the owner's production handoff and staging handoff into ordered work. Claims in those files were checked against the code before they were used here.

## The plan on one screen

**Where Gluons stands.** The core is sound: 1,590 backend tests run here, and tenant isolation, approvals, spending limits and readback hold. No customer uses it, and no real mailbox, store or payment account has completed a flow.

**What comes first.**

1. **Investor demo in real ChatGPT on an iPhone.** Fix the in-chat card (item D-1), merge #82 and #83, deploy to the existing staging, refresh the plugin, record. Needs Kowstav for the merge, the staging window and the recording.
2. **The first live workflow, order email to ERP draft.** Four defects found while writing this plan come first: unclear order emails are misread, reconnecting an account does not restart waiting work, uncertain writes have no way out, and a write that never got confirmed is reported as a plain failure (items R-1 to R-4).
3. **A simulated pilot.** A fictional business and a seven-day trial run through the real code, with the measures the handoff asks for, labelled simulated everywhere.
4. **Drafts for the outside steps.** App review packs, pilot agreement, privacy policy, terms, and question lists for a lawyer and an accountant, all marked as unreviewed drafts.
5. **Breadth.** Sign-in, owner controls, providers and skills, one at a time, each closed by its own proof.

**What code cannot finish.** A real consenting business, provider accounts and their reviews, legal and tax sign-off, a real seven-day trial, and spending. Section 9 lists each with the point where it starts to block. The simulations stand in for them in a demo and never close them in the ledger.

**Five build tracks** can run side by side without sharing files (section 4).

## Built since this plan was written

Status on December 25, 2026. All of it is local and simulator proof. No live gate is closed by it.

| Item | State | Proof |
| --- | --- | --- |
| D-1 card | Merged (#86) | Browser tests against both host bridges |
| R-1 orders | Merged (#92), extended in #107 | 100+ messages, full workflow tests |
| R-2 to R-4 recovery | #96, extended in #107 | `test_recovery.py`, `test_outages.py` |
| R-5 pilot measures | #97, page in #102 | `test_canary.py` |
| R-6 test isolation | #104 | `test_security_hardening.py` |
| P0-03 | Fixed capability list and owner link in #104. Real consent still needs a mailbox. | Local |
| P0-04 | Labels, restarts, grant warnings in #104. Staging mailbox still needed. | Doubles |
| P0-06 | [Failure table](FAILURE_MATRIX.md), one test a row | Local, Simulator |
| P1-01 | `start_here`, business name in every setup answer | `test_entry.py` |
| P1-03 | `scripts/second_assistant.py` and the table in [assistant setup](../ASSISTANT_SETUP.md) | Local. ChatGPT and Claude on staging still needed. |
| P1-04 | Route, keyboard, zoom and slow network tests, [script for watching owners](OWNER_OBSERVATION.md) | Local. Nobody has been watched. |
| P1-05 | Confirmed orders start a shipping draft without any authority | `test_linked_work.py` |
| P1-06 | [Every alert and what to do](../runbooks/ALERTS.md), checked against the code | Local. Real inbox still needed. |

## 1. What was checked, and what differs from the handoff

| Handoff claim | What the code and CI show on December 25 |
|---|---|
| `main` is `94141d4`, deployed to staging on December 11 | Confirmed. Push CI, simulation, ERPNext sandbox and deploy runs all succeeded on that commit. Its last migration is `0021_alert_routing`. |
| #79, #82, #83 pass CI | Confirmed at `f9d45fc`, `d87141f`, `b777a38`. All three report no merge conflict with their base. #79 merged onto #83 conflicts only in `ACTIVE_WORK.md`. |
| Edited migrations `0002` and `0007` may need a repair migration | Not needed. The edit pins the table list each one already used, so existing databases keep the same schema. |
| Upgrade from the staging revision needs testing | Tested here: a database built and filled by the code at `94141d4` was upgraded to `0023`. No row counts changed, the models match the schema, all 43 tenant tables have forced row security, an unscoped query sees nothing, and downgrade to `0021` works. All 957 tests from `94141d4` also pass against the upgraded schema, so staging's current version can keep serving during a rollout. This is local proof; the staging database itself has not been touched. |
| New tables `0022` and `0023` need forced row security | Confirmed present on `discovery_sessions`, `provider_webhook_endpoints` and `provider_webhook_events`. The system role can only read the two webhook tables. |
| Backend suite passes | 1,589 of 1,590 pass when split into four groups. `test_urgent_notifications_reach_the_owner_once_and_info_stays_in_the_app` depends on test order: leftover alerts from other tests fill the 50-per-pass delivery limit. It passes in CI order. Fixed under R-6. |
| Data lifecycle covers the new tables | Export and deletion both list the three new tables. |
| 72 open requirement rows | Confirmed: 63 partial and 9 blocked of 86. Section 8 covers all 72. |
| Web follow-ups 1 to 9 from December 10 | 1, 2, 4, 6, 8 and 9 are done. **5** (approval limit control) and **7** (pending invitation list) are still missing in the web app. |

### Defects found while planning

| # | Defect | Where | Effect | Item |
|---|---|---|---|---|
| 1 | The in-chat card does not declare that it may call tools, or which site it may open. ChatGPT documents both settings as off by default. | `mcp/server.py` `_card` | Tapping an answer in ChatGPT may do nothing, which would stop the recording | D-1 |
| 2 | The card always draws the result it was first given. ChatGPT redraws cards when a chat is reopened or scrolled. | `mcp/widgets/card.html` | An owner can land back on question one, and the next tap fails with a version error | D-1 |
| 3 | An order line with no digit in it is dropped without a word. "Deliver Friday", "also send some olive oil", "ship to our new warehouse", "cancel the rice", "bill us in euros" and "we are tax exempt" all pass as clean orders. | `orders.parse_lines` | A wrong ERP draft that looks right to the approver | R-1 |
| 4 | With no readable date, the connector fills in tomorrow when it writes. The approver never sees that date, and the readback does not check it. | `connectors/erpnext._document` | The approved payload is not the written payload | R-1 |
| 5 | "Today" and "tomorrow" are counted from the processing time in UTC, not from when the email was sent in the business's time zone | `orders.parse_delivery_date` | Wrong date after an outage or in the evening | R-1 |
| 6 | Work paused by a lost connection is never restarted. Nothing wakes `waiting_external` runs after the owner reconnects. | `connections/service.py` | Orders wait forever although Gluons says "until you reconnect it" | R-2 |
| 7 | An ERPNext or key-based account that needs a new key cannot be given one. The owner is told to disconnect first, which detaches every automation and its signed policy. | `connections/service.py` | A routine key change means building the automation again | R-2 |
| 8 | A run in `reconciliation_required` has no exit. No route, tool or button checks the provider again. | `runtime/engine.py`, `gateway.py` | One uncertain write needs a database edit | R-3 |
| 9 | When retries run out on a write whose result is unknown, the run is marked failed. | `runtime/engine.py` | The owner may enter the order again and duplicate it | R-3 |
| 10 | A dead background job opens an incident with no retry. | `runtime/worker.py`, incidents route | An outage longer than the retries loses the email | R-4 |
| 11 | In #79, provider messages pulled from the cloud queue became `webhook.process` jobs, and no code handled that kind. They also skipped the signature check that #82's webhook path does. | `runtime/managed_queues.py` | Every such event would dead-letter. **Closed December 25:** the bridge was taken out of #79 before it merged. Its Terraform (topics, worker subscriptions, queues) stays behind `enable_business_engine_infra = false`. The bridge comes back only once a pulled message goes through the same verified path as #82, `provider_webhooks.receive`: raw signed body, per-endpoint secret, one `provider_webhook_events` row and the `provider_webhook.process` job. Until then nothing reads the subscriptions, so leave the flag off. | P0-01 |

## 2. Rules for evidence

Each item closes only with the proof class it names. A lower class never closes a higher gate.

| Class | Means | Can close |
|---|---|---|
| **Local** | Unit, database and browser tests on a developer machine or CI, with provider doubles | Code complete |
| **Simulator** | The real workflow against a labelled fictional provider or business | Behaviour rehearsed |
| **Sandbox** | The provider's own test system or upstream ERPNext | Connector proven |
| **Staging** | The deployed candidate on its real web address, real ChatGPT, a real phone | Hosted gate |
| **Live** | A consenting business's own accounts and data | Release gate |

Simulated and draft material carries the word "simulated" or "draft" wherever it appears. In `docs/traceability.yaml` simulator proof is recorded as simulator proof, and rows that need live proof stay partial or blocked.

## 3. Order and critical path

```text
D-1 card ──► P0-01 merge #82, #83 ──► deploy to staging ──► D-2 phone check ──► D-3 recording
                   │
R-1 orders ─┐      ├──► P0-03 Gmail consent ──► P0-04 real intake ─┐
R-2 reconnect ┼──► P0-06 failure matrix ───────────────────────────┼──► P0-07 owner journey ──► P0-08 production ──► P0-09 canary
R-3 uncertain ┤                                                    │
R-4 dead jobs ┘    P0-02 real business ──► P0-05 their ERP ────────┘
M-1 fictional business ──► M-2 seven-day simulation (stands in for P0-02 and P0-09 in demos only)
```

- **Critical path to the demo:** D-1, merge, deploy, phone check, recording.
- **Critical path to a live release:** R-1 to R-4, P0-03, P0-04, P0-02 and P0-05, P0-07, P0-08, P0-09. From P0-03 on, every step needs a person outside the code.
- **Off the critical path:** identity, providers, skills, drafts and the simulation. They can run in parallel.

## 4. Build tracks and file ownership

One owner per file. Migrations are numbered here in advance so two tracks cannot create the same one. The integration owner lands shared files.

| Track | Items | Owns | May not touch |
|---|---|---|---|
| **1. Assistant and demo** | D-1 to D-3, P1-01, P1-03, P1-04 | `mcp/`, `packages/assistant_guides/`, `archetypes/`, `question_chains/`, `discovery_sessions.py`, `web/src/components/{gluons-app,chat-demo,discover,blueprint}.tsx` | Runtime, connections |
| **2. Order workflow and recovery** | R-1 to R-6, P0-03 to P0-06, P1-05, P1-06 | `orders.py`, `skills/domain/orders*`, `gateway.py`, `queue.py`, `runtime/`, `connections/{service,health,gmail_sync,erpnext}.py`, `connectors/{erpnext,gmail}.py`, `events.py`, `api/routes/{oversight,automations,connections}.py`, new `web/src/components/recovery.tsx` | `mcp/server.py` (hands track 1 a function to register) |
| **3. Identity and owner web** | P1-02, P1-07, P0-07 web half | `identity.py`, `google_identity.py`, `external_identity_*`, `passkey*`, `api/routes/{auth,organizations}.py`, `web/src/components/{console,operations,setup-room}.tsx`, `web/tests/owner-flow.spec.ts` | Everything in tracks 1 and 2 |
| **4. Commerce, providers and skills** | P2-01 to P2-09, PV-01 to PV-10, S rows, P1-08 | `commerce/`, `launch.py`, `providers/`, all other `connectors/`, `connections/{keyed,etsy_oauth}.py`, `skills/domain/` except orders, `packages/skills/`, `model_gateway.py` | `gateway.py`, `actions.py` without track 2 review |
| **5. Simulated pilot and drafts** | M-1 to M-6 | New `apps/api/src/gluons/pilot/`, new `scripts/pilot_week.py`, `apps/api/tests/*simulat*`, `docs/evidence/`. Drafts and the investor pack stay in the private project folder, because this repository is public. | Product code. It reports defects to the owning track. |
| **Integration** (thread "Check gluons_app repo") | P0-01, P0-08 | `api/app.py`, `config.py`, `db/models.py`, `db/session.py`, `migrations/`, lock files, `.github/`, `infra/`, `docs/traceability.yaml` | |

**Migration numbers reserved:** `0024` track 2 (only if recovery needs a column), `0025` track 3 (Google sign-in links), `0026` track 4 (dispatch evidence), `0027` track 5 (none expected). Rebase in that order.

**Shared-file habit:** a track that needs one line in another track's file writes it in its pull request description and the owner adds it. Every pull request stacks on `claude/mvp-demo` until #82 and #83 merge, then retargets to `main`.

## 5. Investor demo in real ChatGPT (first)

### D-1 · Make the in-chat card work in ChatGPT and Claude
- **State:** the card renders through the MCP Apps standard and is covered by contract tests. It has never run in ChatGPT. Defects 1 and 2 above.
- **Build:** declare tool access and the allowed Gluons site on the resource and tools. Re-read the saved plan when a card is drawn again, and keep the last step in the host's card state. Tell the assistant which plan the owner is on after each tap. Replace the raw warning screen with working buttons. Skip the extra "matched" card so the first thing on screen is a question.
- **Files:** `mcp/server.py`, `mcp/widgets/card.html`, `packages/assistant_guides/{first_request,start_business}.md`, `tests/test_mcp_card.py`.
- **Depends on:** nothing. **Risk:** ChatGPT's behaviour differs from its documentation, so text answers must work without the card.
- **Tests:** metadata contract; the card run in a real browser engine against both host bridges, including redraw, stale version, refusal and slow answers.
- **Closes with:** Local for the code. Staging for the claim that it works in ChatGPT.

### D-2 · Staging candidate and phone check
- **State:** `docs/STAGING_REHEARSAL.md` and `infra/staging/window.sh` exist and were never run. Staging holds `94141d4`.
- **Build:** nothing new after D-1. Merge, start the database, run Deploy from `main` with every option off, refresh the plugin.
- **Needs Kowstav:** yes to merge, yes to open a paid window (about $0.04 an hour), refresh the plugin.
- **Tests:** release smoke, sign-in on the phone, one full pass of the shot list.
- **Closes with:** Staging, with commit, image digests, time and phone model recorded.

### D-3 · Recording
- **State:** a 1:57 concept video and an iPhone design set exist in the project folder with a drawn chat.
- **Build:** a shot list with exact prompts and a sample-data reset, then cut the real recording into the video.
- **Closes with:** Kowstav's recording. Sample data stays labelled on screen.

## 6. P0, the first supervised live workflow

### R-1 · Never guess an unclear order
- **State:** defects 3, 4 and 5. Customer, item, unit, quantity and stock checks are deterministic and good.
- **Build:** account for every line of the message. Anything that is not an order line, a greeting or a signature becomes a review reason naming the text. Recognise delivery days ("Friday", "12/30", "next week"), address changes, tax notes, other currencies, stated prices or totals that differ, cancellations, vague quantities and repeat orders. Count relative days from the sent time in the business's time zone. When no date is given, put the assumed date in the payload the owner approves and check it on readback.
- **Files:** `orders.py`, `skills/domain/orders_intake.py`, `connections/gmail_sync.py` (sent time), `connectors/erpnext.py`, contract version bump.
- **Risk:** too many reviews. Measured on the M-1 message set: clean orders must stay clean.
- **Tests:** a table of at least 60 messages with the expected result, property tests that no text is lost, existing order tests unchanged.
- **Closes with:** Local and Simulator. Real wording from the pilot business re-opens the table.

### R-2 · Reconnecting resumes the same work
- **State:** defects 6 and 7. Gmail keeps one connection record across reconnects. ERPNext and key-based accounts do not.
- **Build:** let the owner replace the key on an account that needs it when the provider reports the same identity, keep the connection and its policy, and ask for confirmation again. After confirmation, wake every run that waited on that account. Wake runs that stopped on a budget when the owner raises it.
- **Files:** `connections/service.py`, `runtime/lifecycle.py`, `api/routes/organizations.py` (one call).
- **Risk:** a different account behind the new key. The identity must match exactly, otherwise the old rule applies.
- **Tests:** revoked key mid-run, same identity, different identity, other tenant, unconfirmed account, double wake, budget raise.
- **Closes with:** Local and Sandbox (upstream ERPNext revocation run extended with a new key).

### R-3 · A way out of an uncertain write
- **State:** defects 8 and 9.
- **Build:** a read-only check that looks the record up at the provider and compares every approved field. A match completes the run. No match keeps it waiting and says so. A person can close it with a note, which never marks the write verified. When retries run out with an unknown result, the run goes to this state instead of failing. The periodic sweep makes a bounded number of these checks by itself.
- **Files:** `gateway.py`, `runtime/{engine,lifecycle,worker}.py`, `api/routes/automations.py`, `recovery.tsx`, one MCP tool through track 1.
- **Risk:** a second write. The check opens no write permit, and a test proves zero provider writes.
- **Tests:** record found and equal, found and different, absent, several, provider down, connection revoked, concurrent checks, paused business.
- **Closes with:** Local, Simulator and Sandbox.

### R-4 · Retry a dead job safely
- **State:** defect 10. Provider webhook events already have a retry.
- **Build:** retry from the incident for job kinds that are safe to repeat, once per incident, recorded in the audit trail. Send malformed emails to review at once instead of retrying a permanent error six times.
- **Files:** `queue.py`, `runtime/worker.py`, `tasks.py`, `api/routes/oversight.py`, `connections/gmail_sync.py`, `recovery.tsx`.
- **Closes with:** Local and Simulator.

### R-5 · Canary ledger
- **State:** `reports.operational` counts runs. Nothing computes the handoff's canary measures.
- **Build:** a report over a chosen automation and window that separates correct autonomous results, approved actions, correct exceptions, malformed inputs, corrections and failures, with numerators, denominators, days covered, duplicates suppressed, receipt completeness, support minutes and cost. It refuses to call a run a pass under 50 events or seven days, and it prints the evidence class.
- **Files:** new `canary.py`, `api/routes/business.py`. **Closes with:** Local, then used by M-2 and P0-09.

### R-6 · Test isolation
- Clear leftover alerts between tests, and add the staging-upgrade check and a rule that every table with a `tenant_id` is either in `TENANT_TABLES` or on a short documented list. **Closes with:** Local.

### The handoff's nine P0 items

| Item | State found | Work left | Needs a person | Closes with |
|---|---|---|---|---|
| **P0-01** Integration and release candidate | #82, #83, #79 green. Upgrade from staging tested here. Pillow exception expires January 31, 2027. | Merge #82, then #83. Hold #79's queue bridge off and give it a handler or remove it (defect 11). Rebuild and scan images on the merged commit. Rerun ERPNext sandbox and simulation. Evidence format: `scripts/evidence_gate.py` from #79. | Merge approval | Push CI on the exact commit, scanned digests, sandbox and simulation runs, rollback note |
| **P0-02** Pilot business | None chosen | M-1 supplies a fictional one. M-4 drafts the agreement. | A real consenting business | Live: signed agreement, named contacts, agreed scope |
| **P0-03** Gmail connection | Code complete with state, PKCE, browser binding, sealed return and exact labels. Staging client configured. No real consent ever completed. The December 10 `INVALID_ARGUMENT` came from the host: that text exists nowhere in Gluons. Provider names are now a fixed list in the tool schema, capabilities are still free text. | Make capabilities a fixed list. Return an owner link when the assistant lacks the scope. Rerun on the candidate. | A test mailbox and Google consent | Staging: one confirmed connection, one versioned label grant, refused after revocation |
| **P0-04** Durable intake | Polling, paging, history loss, duplicates, attachments, limits and push checks are tested with doubles | R-1, R-4, a test for removed labels and restart between pages, alert before the 90-day grant ends | Same mailbox | Staging: one email, one event, one run. Live after the pilot starts |
| **P0-05** ERP draft | Upstream ERPNext and a hosted fictional draft are proven. Ten duplicates gave one draft. | R-1 field checks, R-2 key change, mapping and tax notes per business | The business's ERP access and scope | Live: ten duplicates, one draft, independent read, writer revoked, count unchanged |
| **P0-06** Failure matrix | 71 runtime and policy tests cover crashes, leases, concurrency, revocation and stops | R-2, R-3, R-4. Then one table that maps each named failure to a test, with gaps filled: slow or mismatched readback after retries, role change while queued, pause across a worker restart. | None | Local, Simulator and Sandbox with zero duplicate effects |
| **P0-07** Hosted owner journey | Draft, shadow case and pause worked in hosted ChatGPT. No signed-in phone acceptance. | Journey script, missing web controls (P1-02), phone run | Kowstav's ChatGPT and phone | Staging, on desktop and a phone, with each step timed |
| **P0-08** Production operations | Production review gate exists, images were built once, nothing else ran. Terraform profile validated with mocks. | Inventory, cost plan, first apply, restore, alert, rollback. All prepared as commands, none run. | Budget, project owner, on-call person | Staging then Live: restored backup, alert received, old revision serving |
| **P0-09** Seven-day canary | Not started | R-5 ledger. M-2 rehearses it. | The business, a reviewer, seven real days | Live: 50 or more events, at least 95% correct result or correct exception, zero unauthorised or duplicate effects |

## 7. P1 and P2

### P1, repeatable onboarding and operations

| Item | State found | Build | Risk | Closes with |
|---|---|---|---|---|
| **P1-01** Chat-first entry, new and existing business | Both guided paths, corrections, resume and purpose-bound sharing exist. Discovery and guided setup are two systems. | One entry tool that routes to the right one. Show the selected business in every setup answer. Test abandon, expiry, business switch and resume in a second client. | Two flows drift apart | Local, then Staging in two chats |
| **P1-02** Identity and memberships | Email code, passkeys, authenticator, recovery, sessions, invitations and limits exist in the API | Web controls for approval limits and pending invitations. Owner second-factor route with recovery. Google sign-in routes on the existing protocol code, off by default. SMS codes only if chosen. | Locking an owner out | Local with a virtual passkey. Staging on a physical phone |
| **P1-03** Assistants and mobile | ChatGPT draft and resume proven on staging. Two-client test passes. Setup guide covers ChatGPT, Claude and Gemini. | Card fallbacks (D-1), a second-client script, supported-host table with dates | Host rules change | Staging in ChatGPT and Claude |
| **P1-04** Owner experience and #83 | Live, Feed and You, dark mode, sample data and an isolated public demo exist with CI screenshots | Release-route test for old links, keyboard, zoom, slow network and error checks. Script for watching 3 to 5 owners. | Demo data mistaken for real | Local, then Live observation of owners |
| **P1-05** Owner controls and composition | Two draft handoffs, interval schedule, pause, resume, cancel | R-2 to R-4, queue age, versioned handoff contracts, then order to shipping and stock to purchasing with per-step authority | A stopped step bypassed by a linked one | Local and Simulator |
| **P1-06** Notifications and support | Routing, quiet hours, escalation, acknowledgement and per-recipient delivery exist | A published matrix of every alert kind with a test that no kind is missing. Delivery failure surfaced to the owner. Support playbook. | Alert storms after an outage | Local, then Staging with a real inbox |
| **P1-07** Documents and data rights | Extraction limits, encrypted attachments, export, deletion with a grace period, retention purge | Test that every tenant table is exported or listed as excluded, and deleted. Provider privacy callbacks. Expiring downloads. | A new table forgotten | Local |
| **P1-08** Business records (ERP, CRM, POS) | ERPNext orders and stock only | One adapter contract and conformance tests. Further systems wait for a chosen customer. | Building for nobody | Local, then Sandbox of the chosen system |

### P2, commerce and provider breadth

| Item | State found | Build | Needs a person | Closes with |
|---|---|---|---|---|
| **P2-01** Storefront and launch | Shopify install, catalog drafts, publication and readiness exist. A storefront simulator covers partial batches. | Uninstall and scope-change rehearsal, tax and shipping evidence, go-live gate across REST, MCP and web | Development store | Simulator, then Sandbox |
| **P2-02** Fulfilment | The Shopify step refuses to run without a verified dispatch receipt. **Nothing in the product produces one**, only a test fixture does. | A dispatch producer from Shippo tracking: label, handover, movement and delivery as separate facts | Shippo test account | Simulator, then Sandbox |
| **P2-03** Customer payments | Stripe checkout and refund, Razorpay and Paddle connectors run on offline simulators | Shared money-state checks: capture, refund, dispute, settlement each with its own receipt | Merchant account, tax decision | Sandbox per provider |
| **P2-04** Suppliers, accounting, payouts | Quote comparison, purchase match and payout exist as fixtures. No payout provider in the product. | Purchase draft with receipt and invoice match. Payouts stay simulated. | Payment provider and bank checks | Simulator only in this plan |
| **P2-05** Digital, courses, services | Fixtures for course access and booking. Teachable, Circle and Cal.com connectors on simulators. | Plan-bound access and refund flow on those connectors | Accounts | Simulator, then Sandbox |
| **P2-06** Websites, creators, campaigns | Ghost, beehiiv and Klaviyo draft connectors on simulators | Consent and suppression checks before any send action | Accounts, audience | Sandbox drafts only |
| **P2-07** Phone, SMS, WhatsApp, voice | WhatsApp signup and ElevenLabs route code, tested with doubles | Regression only until a country and number are chosen | Meta and carrier approval | Live number test |
| **P2-08** Industry rules | Hard constraints and expert review triggers in code | Reviewer sign-off field per regulated skill | Qualified reviewers | Written review |
| **P2-09** Data governance | Export, deletion and retention exist | Processing record and retention table (M-5) | Lawyer | Reviewed documents |

### Provider queue

Every provider follows one checklist: exact redirect or owner-only key entry, identity read, second confirmation, least scope, rotation and revocation, signed events, duplicates, time window, rate limit, timeout and delayed readback, redaction. `GLUONS_KEYED_PROVIDERS` stays empty until a provider passes in its own test system.

| Row | Providers | Code today | Next step without an account | Blocked on |
|---|---|---|---|---|
| **PV-01** | Gmail, Google sign-in, ERPNext | Live path built, unproven for Gmail | R-1, R-2, Google routes | Mailbox, ERP |
| **PV-02** | Shopify, WhatsApp, ElevenLabs, telephony | Live path built, unproven | Uninstall and privacy callback rehearsal | Store, Meta and carrier review |
| **PV-03** | Stripe, Paddle, Razorpay | Connector and simulator | Failure pack (M-3) | Merchant accounts |
| **PV-04** | Cal.com, Klaviyo | Connector and simulator | Failure pack | Accounts |
| **PV-05** | Printful, Printify, CJdropshipping | Connector and simulator | Failure pack, store choice for Printful | Accounts, CJ endpoint answer |
| **PV-06** | Shippo, Shiprocket, Loop Returns | Connector and simulator. Shiprocket webhooks refused on purpose. | Dispatch producer, polling for Shiprocket | Accounts |
| **PV-07** | Teachable, Circle, Skool | First two have simulators. Skool is a manual bridge. | Failure pack. Skool stays manual. | Accounts |
| **PV-08** | beehiiv, Ghost | Connector and simulator | Failure pack | Accounts |
| **PV-09** | Etsy, TikTok Shop, Amazon | Etsy sign-in on a double. TikTok and Amazon simulator only. | One Amazon simulator across #79 and #82 | App approvals. Amazon live is out of this release. |
| **PV-10** | Resend, Twilio SMS, Slack, Telegram, Notion, Google Drive, Recharge, Zendesk, local courier, Lemon Squeezy, custom systems | Recommendation only, no connector | Test that setup screens and tools never offer them as connectable. Lemon Squeezy stays out. | A business that needs one |

### Skills

45 packages exist. `multichannel_order_entry` and `inventory_reorder` can act. The other 43 prepare drafts in shadow or replay only, and activation refuses them. Every one of these is a deliberate release decision:

| Row | Skills | Decision for this release |
|---|---|---|
| **S-1** Orders and commerce | `multichannel_order_entry`, `inventory_reorder` | Finish. First is P0. Second stays read-only until purchasing is chosen. |
| **S-2** Next in line | `outbound_shipping_management`, `ecommerce_returns` | Promote after P2-02 and Loop's test system |
| **S-3** Commerce drafts | `shopping_guidance`, `abandoned_cart_retention`, `restaurant_inventory_planning`, `restaurant_voice_ordering` | Draft only |
| **S-4** Finance and logistics | `bookkeeping_reconciliation`, `accounting_practice_operations`, `hardware_procurement`, `freight_order_to_cash` | Draft only. Nothing posts or pays. |
| **S-5** Field and property | `construction_estimates`, `field_inspection_reports`, `field_service_opportunity_detection`, `home_service_dispatch`, `property_maintenance`, `property_valuation_reports` | Draft only. Dispatch is the best second workflow. |
| **S-6** Growth, talent, discovery | `crm_reactivation_and_hygiene`, `lead_research_and_outreach`, `local_creator_campaigns`, `paid_ad_campaign_operations`, `social_media_operations`, `website_organic_growth`, `candidate_screening`, `workflow_discovery`, `custom_legacy_workflow` | Draft only. No outreach, spending or hiring decisions. |
| **S-7** Regulated | `commercial_insurance_submission`, `dental_reception_and_claims`, `legal_matter_intake`, `tax_return_preparation`, `title_closing_support` | Draft only, with a named professional before any use |
| **S-8** Expert packages | `agency_single_link_intake_and_retainer`, `apparel_techpack_and_sample_gate`, `course_cohort_lifecycle_ops`, `digital_product_mor_and_license_ops`, `dropship_margin_and_fraud_guard`, `food_catering_triage_and_cutoff`, `india_crossborder_export_compliance`, `local_service_dispatch_and_quote`, `marketplace_inventory_sync_and_killswitch`, `micro_saas_onboarding_and_dunning`, `newsletter_flywheel_and_sponsorship_ops`, `pod_seasonal_cutoff_and_compliance`, `subscription_box_bom_and_churn` | Draft only. `pod_seasonal_cutoff_and_compliance` supports the t-shirt demo. |
| **S-9** Promotion record | One page per promoted skill: outcome, sources, trigger, action and ceiling, readback, hard negatives, sandbox proof, cost, support, rollback | Template plus the record for `multichannel_order_entry` |
| **S-10** Models | Gateway, budgets, fallback and refusal of unevaluated models exist. Order parsing uses no model. | Held-out case format and a runner that needs an approved key and budget |
| **S-11** Economics and billing | Usage ledger and ROI report exist | R-5 adds support minutes and cost per result. Subscription billing waits for a pricing decision. |

### General availability

| Row | Left to hand over | Closes with |
|---|---|---|
| **GA-1** Security and privacy | Written: [threat model](../security/THREAT_MODEL.md), [lost sign-in](../security/LOST_SIGN_IN.md) | Independent review |
| **GA-2** Reliability | Written and run locally: [targets and load test](../runbooks/TARGETS.md) | Staging drill |
| **GA-3** Product and support | Written: [what is supported](../SUPPORTED.md), [owner's guide](../OWNER_GUIDE.md), [support guide](../runbooks/SUPPORT_GUIDE.md) | Staging, then owners observed |
| **GA-4** Release evidence | [Template](../evidence/RELEASE_RECORD.md) ready | Signed-off record |

## 8. Every open requirement

State is what the code and tests show today. "Closes with" is the proof still missing. Rows needing Staging or Live stay partial after the code work.

| ID | State today | Work | Closes with |
|---|---|---|---|
| ID-01 | Several businesses per owner, separate data, tested | Done: switching with an open approval is tested | Local, Staging |
| ID-02 | Roles and limits enforced on REST and MCP | P1-02 web controls | Local, Staging |
| ID-05 | Sessions listed and revoked, client address recorded | Revoke from two devices | Staging |
| ID-06 | 43 tables forced, upgrade tested | R-6 guard for new tables | Local, Staging roles |
| ID-07 | Hash chain, export and tamper test | Export check on a restored backup | Staging |
| ID-08 | Per-tenant encryption, moved ciphertext refused. No tool re-wraps keys. | Key rotation job and drill | Local, Staging KMS |
| AG-01 | Independent bindings and revocation tested | P1-03 second real host | Staging |
| AG-02 | PKCE, audience and code replay tested | Real host run | Staging |
| AG-03 | Dynamic registration live. Client metadata documents behind an allowlist. | Record which hosts use which | Staging |
| AG-04 | Rotation and family revocation tested | Long session in a real host | Staging |
| AG-05 | Both protocol versions tested with the SDK | Real host run | Staging |
| AG-07 | Guide covers three hosts | Recheck steps on the candidate | Staging |
| AG-09 | Saved intake, label handoff and shadow case tested | P1-01, P0-07 | Staging |
| AG-10 | Rules, supplier grouping and ERP stock read tested | Real stock source | Sandbox, Live |
| AG-11 | Two draft handoffs | P1-05 | Local, Simulator |
| CN-01 | Expiring sessions with state and PKCE | P0-03 | Staging |
| CN-02 | Setup link grants nothing, owner-bound | P0-03 | Staging |
| CN-04 | Built, blocked on consent | P0-03 | Staging, Google review for public use |
| CN-05 | Polling, resync and renewal on doubles | P0-04 | Staging |
| CN-06 | Intake, attachments and send on doubles | P0-04, R-1. Send stays off. | Staging, separate send proof |
| CN-07 | Built on doubles | P2-07 | Live, Meta approval |
| CN-08 | Window and template gate built | P2-07 | Live, Meta approval |
| CN-09 | Personal WhatsApp refused with an alternative | Check the message in a real host | Staging |
| CN-10 | Three route types modelled | P2-07 | Live number |
| CN-11 | Signed post-call events on doubles | P2-07 | Live number |
| CN-12 | Install, webhooks, catalog and fulfilment built | P2-01, P2-02 | Sandbox store |
| CN-13 | Shopify Payments status only | Merchant decision | Sandbox |
| CN-14 | Upstream and hosted fictional drafts proven | R-1, R-2, P0-05 | Live |
| RT-01 | Declared transitions with versions | R-3 adds the missing exit | Local |
| RT-02 | Crash cases tested here and on staging | R-3 | Sandbox |
| RT-03 | One run per event, concurrent | P0-04 | Staging |
| RT-04 | Backoff and dead letters. No retry. | R-4 | Local, Simulator |
| RT-05 | Honest reporting of finished effects | Pause across a restart | Local, Staging |
| RT-06 | Outbox and sweep. The sweep only reports. | R-3 | Local, Simulator |
| RT-07 | Adapter boundary with one working backend | Done: [boundary tests](../../apps/api/tests/test_release_rules.py) | Local |
| RT-08 | Interval and provider triggers | Done: a daily time in the business's time zone, clock changes included | Local |
| RT-09 | Facts only, shown as raw data | Done: cause and next step in words, with the facts one tap away | Local |
| PL-01 | Checked before every effect | P0-06 table | Local |
| PL-02 | Connection grants nothing | P0-07 | Staging |
| PL-03 | Signed, single use, exact payload | R-1 puts the date in the payload | Local, Staging |
| PL-04 | Two-person and no self-approval tested | P1-02 web | Local |
| PL-05 | Write permit never opens in shadow | R-3 check opens none | Local |
| PL-07 | Business stop and category pause tested | Stop from a phone | Staging |
| SK-01 | Contracts validated against the blueprint | Version upgrade test | Local |
| SK-02 | All registered, most draft only | S rows | Local, per skill |
| SK-03 | Shared failure cases run | Failure pack for acting skills | Local |
| SK-05 | Status derived, never typed in | Add simulator, sandbox and live labels | Local |
| SK-06 | 14-step launch plan | P2-01 | Sandbox |
| SK-07 | Never claims identity checks or ownership | P2-01 | Local, Sandbox |
| SK-08 | Optimiser with a separate checker | Real travel and job data | Live |
| SK-09 | Bounded extraction | Resource limits in the hosted worker | Staging |
| MD-01 | Request shapes tested without keys | S-10 | Provider run with a budget |
| MD-02 | Unevaluated models refused | S-10 | Provider run |
| MD-03 | Reserve, count and fall back | Reconcile with an invoice | Provider run |
| MD-04 | Failing candidate rejected | S-10 | Provider run |
| TR-03 | Enforced in `lifecycle.readiness`, no test listed | Done | Local |
| WB-01 | Sign-in, onboarding, business choice | P0-07 | Staging phone |
| WB-02 | Now the Live page | P1-04 | Staging |
| WB-03 | Explore and detail pages | P1-04 | Local |
| WB-05 | Trial studio uses raw JSON for expected results | Form instead of JSON | Local |
| WB-06 | Timeline and receipts, receipts shown as raw data | R-3 page, readable receipt | Local |
| WB-07 | Inbox with evidence and expiry | Show the assumed date and review reasons | Local, Staging |
| WB-09 | Text documents only | Done: correct, remove and see earlier versions | Local |
| WB-10 | Budgets and usage, ROI as raw data | Readable ROI | Local |
| WB-12 | Consent, limits and shadow only | Phone layout check | Staging |
| WB-13 | Discover, blueprint, launch detail | P2-01 | Local |
| WB-14 | Manifest only. No offline page or phone icons. | Done in Chromium. A physical phone is left. | Local, physical phone |
| WB-15 | Labels on connections and receipts | Done: approvals, tasks and orders lacked the label and now carry it | Local |
| IN-01 | Staging applied. Production planned only. | P0-08 | Live |
| IN-02 | Images build and scan. Compose not run end to end. | Done: a CI job follows one simulated order through every container | Local |
| IN-04 | Alert and restore proven on December 3 and 5 | Repeat on the candidate | Staging |
| IN-05 | Refuses unsafe settings, no test listed though some exist | Done | Local |

## 9. What only people can do

| What | Who | Latest point before it blocks | Stand-in until then |
|---|---|---|---|
| Yes to merge #82 and #83 | Kowstav | Before D-2 | None |
| Open a paid staging window, under the $10 total | Kowstav | Before D-2 | None |
| Refresh the plugin and record on the iPhone | Kowstav | D-3 | Concept video |
| A test mailbox and Google's consent screen | Kowstav | P0-03 | Provider double |
| A consenting business, its contacts and written scope | Kowstav and the business | P0-05 | M-1 fictional business |
| Access to that business's ERP, a writer and a separate reader | The business | P0-05 | Simulator, upstream ERPNext |
| Seven days of real orders with a reviewer | The business | P0-09 | M-2 simulated week |
| Production cloud project, budget, on-call person | Kowstav | P0-08 | Plan and commands |
| Google's review for wider Gmail use | Kowstav, Google | Beyond test users | M-4 draft |
| ChatGPT directory submission | Kowstav, OpenAI | Public listing | M-4 draft |
| Shopify, Meta, Etsy, TikTok reviews | Kowstav, providers | Each provider's first real user | M-4 drafts |
| Merchant accounts and identity checks | Kowstav or the merchant | P2-03 | Offline simulators |
| Privacy policy, terms, pilot agreement | A lawyer | Before any real customer data | M-5 drafts |
| Sales tax and who is the seller of record | A tax adviser | Before taking payments | M-5 question list |
| Reviewers for regulated skills | Qualified professionals | Before each skill is used | Draft only |
| Model provider key, data terms and test budget | Kowstav | S-10 | Rules without a model |
| Pricing and subscription model | Kowstav | S-11 | None |
| Second person for release, incident and restore | Kowstav | P0-08 | None |

## 10. Simulated pilot and drafts

Kowstav asked for the parts that need other people to be mocked or drafted end to end. This track does that. Nothing here is submitted, signed or presented as real.

| Item | Build | Honest limits | Closes with |
|---|---|---|---|
| **M-1** Fictional pilot business | A named fictional wholesaler with a catalog, customers, a mailbox and an ERP simulator. Clean orders, unclear orders, duplicates, late and out-of-order mail, bad attachments, a hostile message, an unknown sender. Expected results are written down before the run. | The messages are invented by the same people who wrote the parser, so accuracy here says little about real mail | Simulator |
| **M-2** Seven-day trial | The week replayed through real intake, matching, approvals, gateway and readback, with an outage, a revoked key, a lost response and a pause. R-5 produces the report from the database. Failures stay in the report. | Time is simulated. Support minutes are simulated and labelled. | Simulator |
| **M-3** Provider failure packs | One shared pack for every simulated provider: timeout before and after acceptance, rate limit, bad reply, revoked key, duplicate and late event, wrong amount | Built from documentation, not from the provider | Simulator |
| **M-4** Review packs | Drafts for the ChatGPT directory, Google restricted scopes, Shopify, Meta and Etsy: descriptions, scope reasons, test steps, data answers, and what is missing | Not submitted. Requirements are rechecked before use. | Draft |
| **M-5** Legal and tax drafts | Pilot agreement, privacy policy, terms, data processing record, question lists for a lawyer and a tax adviser | Not legal advice. Marked unreviewed on every page. | Draft |
| **M-6** Investor pack | One page and a results page that show simulated numbers as simulated | No customers, revenue or approvals implied | Draft |

## 11. First pull requests

| Order | Pull request | Contains | Base |
|---|---|---|---|
| 1 | This plan | This file and the tracker row | `claude/mvp-demo` |
| 2 | In-chat card | D-1 | `claude/mvp-demo` |
| 3 | Unclear orders | R-1 | `claude/mvp-demo` |
| 4 | Reconnect and recovery | R-2, R-3, R-4 | `claude/mvp-demo` |
| 5 | Upgrade and isolation checks | R-6 | `claude/mvp-demo` |
| 6 | Canary ledger and simulated week | R-5, M-1, M-2 | 3 and 4 |
| 7 | Drafts | M-4, M-5, M-6 | Private project folder, no pull request |
| 8 | Owner web controls | P1-02 web half, readable receipts | 4 |
| 9 | Dispatch producer | P2-02 | `claude/mvp-demo` |

**Done for an item** means: tests pass in CI, the requirement row names the proof and its class, the limits are written down, and the rollback is stated. Update this file when an item changes state.
