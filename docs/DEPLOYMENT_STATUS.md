# Deployment status

## Redesigned workspace staging preview on December 10, 2026

The owner approved a bounded preview within the ₹900 staging cap. The window began at 17:05 IST with a shutdown request scheduled for 17:45 and a 17:50 deadline. GitHub built and scanned `4c1b226`. Staging promoted the exact API and web image digests on all five Cloud Run services and kept the prior traffic splits for rollback. The release reused the existing schema and skill records. [Exact main CI](https://github.com/kowstav/gluons_app/actions/runs/48532728904) · [Image publication and scans](https://github.com/kowstav/gluons_app/actions/runs/48536889042)

The hosted API health route and Feed, Live and Insights returned HTTP 200. The published web stylesheet contained the new workspace, notification cards, reporting layout and Advanced controls. The synthetic Gmail return reached the authenticated web proxy. The recurring worker schedule stayed paused.

Staging became ready at 17:14:34 IST. The authenticated ChatGPT connection returned the seven-day operational report with daily run counts, created a fictional inventory draft, saved its $0 ceiling and started a shadow trial. A separate task read confirmed the saved limit and trial state. Chat also persisted seven fictional Gmail intake answers and returned the focused read-only owner link without granting operating authority. The owner received both preview paths. GitHub separately verified one approved fictional draft against disposable upstream ERPNext with independent readback and rejection after revoking the writer. [ERPNext sandbox](https://github.com/kowstav/gluons_app/actions/runs/48538494079)

A separate $0 inventory shadow trial used explicit fictional reorder rules and a synthetic stock snapshot. Gluons recorded one queued run and the authenticated daily report included it. The sample automation was paused with zero actions in flight. The recurring worker remained paused, so the sample gives Insights a recorded run without provider execution.

The Live preview fixture was paused at the end of the window. Gluons reported zero actions in flight and a separate task read confirmed the paused state. Authenticated browser acceptance remains pending. The last chat readback showed the Gmail setup still waiting for the owner to connect a test mailbox. Exact-label approval and intake verification remain open.

The watchdog completed database shutdown at 17:45:59 IST. A separate Google Cloud inspection confirmed Cloud SQL activation policy `NEVER` and the recurring worker schedule `PAUSED`. The tagged redesign revisions remain deployed for the next approved window. This rehearsal did not verify the final billed amount.

The standard release smoke test now checks Feed, Live, Insights and the signed-out session boundary, including the same-origin web proxy. Existing rollback handles a failed check. GitHub passed the merged release guard on main. [Release smoke checks](https://github.com/kowstav/gluons_app/pull/75) · [Main CI](https://github.com/kowstav/gluons_app/actions/runs/48542647102)

## Protected production environment on December 10, 2026

GitHub has a `production` deployment environment with `kowstav`, the repository owner, as its required reviewer. A branch rule restricts deployment to `main`. The environment has no cloud target variables yet. The deployment workflow checks that production uses a different Google Cloud project and different public hosts from the staging job in the same release before it authenticates to Google Cloud. Provisioning and a supervised production canary still require an approved project and resource plan.

## Staging release and Gmail rehearsal on December 10, 2026

The first staging build stopped at the API image scan when it found an outdated glibc package in the pinned base. No workload changed during that run. Both Python runtime images now pin Debian's patched glibc. All checks passed on `6f9b202`, and GitHub built and scanned its staging API and web images. [Failed scan](https://github.com/kowstav/gluons_app/actions/runs/48487094743) · [Debian advisory](https://security-tracker.debian.org/tracker/DSA-6693-1) · [Main CI](https://github.com/kowstav/gluons_app/actions/runs/48488243579) · [Scanned images](https://github.com/kowstav/gluons_app/actions/runs/48488752817)

GitHub reran the fictional business suite and upstream ERPNext sandbox on `89efad6`. The sandbox verified one approved fictional draft through an independent reader and rejected a new draft after revoking the writer. The later release commit changes the runtime packages and tracking record. [Simulation](https://github.com/kowstav/gluons_app/actions/runs/48487303080) · [ERPNext sandbox](https://github.com/kowstav/gluons_app/actions/runs/48487295639)

All five staging Cloud Run services shifted to their exact `6f9b202` revisions after verifying that each container digest came from the corresponding scanned GitHub image. Staging reused the existing schema and skill set. The hosted synthetic callback returned the encrypted ticket to the web proxy, and that proxy required an authenticated owner session. The worker schedule stayed paused for the rehearsal.

The approved window ran from 11:54:26 to 12:20:20 IST with a ₹50 planning allowance. The database became ready at 12:15:57 IST. The hosted assistant's two connection-start calls returned `INVALID_ARGUMENT`, so the owner received the direct Gluons web handoff. The assistant could list connections, but returned no Gmail account during the window. The callback request count after database readiness was zero. The teardown watchdog stopped Cloud SQL, and a separate inspection verified activation policy `NEVER` and scheduler state `PAUSED`. Real Gmail consent, label-scoped intake, and billing reconciliation remain open.

## Gmail callback session fix on December 5, 2026

The consent-window preflight found that the Google callback on the API origin returned HTTP 401. The staging browser session belongs to the web origin, where the same-origin API proxy signs the owner in. The database was stopped early, and the worker schedule stayed paused. No test mailbox consent was completed in this window.

The fix keeps the registered Google callback and passes a short-lived encrypted return to the existing web proxy. Completion uses the same signed-in browser session, one-time OAuth state and PKCE. GitHub verified the two-host route, wrong-browser rejection, tampering, expiry and replay with a provider double. Actual Google mailbox consent and exact-label intake verification remain open. [Callback fix](https://github.com/kowstav/gluons_app/pull/68) · [Main CI](https://github.com/kowstav/gluons_app/actions/runs/47450596292)

GitHub built and scanned the `484cfea` API image. Staging promoted the four API-backed Cloud Run services to the verified image and retained the existing web proxy. A synthetic hosted callback returned HTTP 303 to the web proxy with an encrypted ticket, and the proxy returned HTTP 401 without an owner session. Cloud SQL was stopped and the recurring worker stayed paused through this smoke test. [Image build and scan](https://github.com/kowstav/gluons_app/actions/runs/47451046451)

## Staging Gmail OAuth client configured on December 5, 2026

The owner registered the Web OAuth client. Google directed the exact staging redirect URI to its account sign-in screen with the read-only Gmail scope. The API, MCP and worker now serve revisions with the client ID and the pinned Secret Manager reference. Cloud Run verified the revisions, and the API health and MCP OAuth discovery routes returned HTTP 200. The worker schedule remained paused and Cloud SQL remained stopped during configuration. The next verification is the owner's Google consent and callback with a dedicated test mailbox, followed by separate review of the exact intake labels. [Gmail connections](ACCOUNT_CONNECTIONS.md#gmail)

## Hosted chat and recovery rehearsal on December 5, 2026

GitHub deployed `b9b339b` to the existing staging environment after exact-commit push CI. The release built and scanned the API and web images, applied database migrations, synchronized skills, and routed each of the five services to the exact new revision. [Main CI](https://github.com/kowstav/gluons_app/actions/runs/47404013262) · [Hosted rollout](https://github.com/kowstav/gluons_app/actions/runs/47424446946)

The hosted Gluons MCP connection created a fictional existing-business handoff, saved seven answers, linked an order draft with no action authority, and retrieved it on a later call. One unknown-item order ran in shadow, routed to human review with zero verified provider writes, and the task was paused. The worker executed only that selected shadow run. The recurring worker schedule stayed paused.

The rollback rehearsal shifted staging traffic to the five previous revisions. API readiness, OAuth discovery, the unauthenticated MCP boundary, and the web response passed. The same checks passed after all five current revisions returned to full traffic. The first smoke probe used stale local origins. The successful rehearsal used the deployed HTTPS origins from the GitHub staging environment.

A disposable instance ran upstream ERPNext inside the staging network. A distinct read-only ERPNext account verified TLS, its identity, and an empty Sales Order list. After separate owner authorization for one fictional Sales Order draft, the hosted worker waited for the exact application approval. Duplicate intake returned the existing run. The independent ERPNext record matched the Gluons sandbox receipt, customer, currency, quantities, prices and draft status. After the upstream writer key was revoked, the next test received an authentication denial and Gluons waited for reauthorization. The same reader verified that the total remained one draft. The hosted proof used the deployed Cloud Run worker image. [Upstream GitHub sandbox](https://github.com/kowstav/gluons_app/actions/runs/47401431206)

During this rehearsal, staging had the Gmail API enabled and the Google Web OAuth client was still pending. At that point GitHub had only the staging environment. [Google OAuth client setup](https://developers.google.com/workspace/guides/create-credentials) · [Production promotion](runbooks/deployment.md#production-promotion)

The staging backup restored to a separate private `db-f1-micro` target. A one-shot job verified a TLS-encrypted, read-only connection as `gluons_app`, the alert-routing schema, forced tenant row-level security, and zero unscoped organization and receipt reads. The first verifier encountered the expected restriction on accessing Alembic's migration table. The corrected verifier checked the schema through the application role without widening its privileges. No application service used the restore target. [Cloud SQL restore](https://docs.cloud.google.com/sql/docs/postgres/backup-recovery/restoring)

The 90-minute window used a ₹250 planning allowance within the owner's ₹900 ceiling. At 03:10:27 IST, after about 39 minutes, an independent inventory confirmed Cloud SQL was stopped and the recurring worker schedule remained paused. The temporary VM, disk, ingress rules, Cloud Run jobs, scoped secret, isolated restore target and on-demand backup were absent. The Gluons fixture tenant was fenced before its credentials were removed. The estimate used published list prices and included headroom for startup, storage and restore. Posted charges were unavailable through the staging identity. [Cloud SQL pricing](https://cloud.google.com/sql/pricing) · [Cloud Run pricing](https://cloud.google.com/run/pricing)

## Hosted recovery, alert and restore pilot on December 3, 2026

GitHub built and scanned the exact staging release at `678b1b6`, applied migrations and synchronized skills. The existing ChatGPT connection retrieved saved setup sessions with the updated resumption fields. This verified chat continuity on staging. [Staging release](https://github.com/kowstav/gluons_app/actions/runs/47109519789)

An isolated Cloud Run job exercised the normal queue and worker against one fictional tenant under tenant row security. The first worker process exited after the loopback simulator accepted one approved draft. A replacement reclaimed the expired leases, found the same draft by reference and completed the run with one verified simulator receipt. The fixture signed into a local file outbox, and credentials and pending work were fenced afterward. Two fixture starts failed before database work because the app required its HTTPS origin configuration. A subsequent attempt exposed connector initialization in the child process. The corrected run passed.

Cloud Monitoring delivered one synthetic alert to a temporary private Pub/Sub subscription. The owner separately confirmed email delivery from the same alert. The temporary policy, metric, channels, topic and subscription were removed and checked absent. [Cloud Monitoring notification channels](https://docs.cloud.google.com/monitoring/support/notification-options)

Cloud SQL created an on-demand backup after the recovery receipt and restored it to a distinct, private, TLS-only target. Eleven checks passed. They confirmed the expected target, usable read-only application role, encrypted connection, forced tenant row-level security, cross-tenant and unscoped receipt isolation, matching migration revision, audit integrity, the verified simulator receipt, the retained signed policy, and the unexecuted queued run. The restored target never served application or worker traffic. [Cloud SQL restore](https://docs.cloud.google.com/sql/docs/postgres/backup-recovery/restoring)

The window closed at 18:54:06 IST after 34 minutes and 24 seconds. The staging database returned to activation policy `NEVER` and its worker schedule remained paused. An independent check confirmed that the three temporary Cloud Run jobs, restore instance and six alert resources were absent. The pilot backup was deleted and the existing automated backup was retained.

This pilot verifies hosted operational recovery using fictional data and the labelled simulator. The real ERPNext sandbox evidence remains in GitHub Actions. A hosted ERPNext action and a first consenting production workflow still need their own verification. [ERPNext sandbox](https://github.com/kowstav/gluons_app/actions/runs/46935422003)

## Worker recovery and alert configuration on December 2, 2026

Gluons now preserves an approval or delayed retry that arrives while the previous worker still holds the queue job. A late worker can no longer overwrite its replacement's job result or run checkpoint. The GitHub suite used real PostgreSQL and tested an interruption after a simulator write, scheduled retry, concurrent approval and expired leases. A separate run against disposable ERPNext verified one approved draft, recovery after a lost response, and no second write after credential revocation. [Worker recovery](https://github.com/kowstav/gluons_app/pull/38) · [Full CI](https://github.com/kowstav/gluons_app/actions/runs/46934537235) · [ERPNext sandbox](https://github.com/kowstav/gluons_app/actions/runs/46934697739)

A later CI run exposed pending jobs carrying over between tests that share the simulator and PostgreSQL. Test teardown now isolates the work queue so the restore fixture can continue checking the exact order count. [Initial failing run](https://github.com/kowstav/gluons_app/actions/runs/46935107232)

A read-only check found six enabled staging alert policies with no notification channels attached. Terraform now uses one switch for periodic worker wakeups and the worker silence alert. It requires a deployed service, a running database, and an alert destination when enabling the switch. Hosted worker recovery, alert delivery and an isolated Cloud SQL restore still need a staging window. [Deployment runbook](runbooks/deployment.md)

## Self-hosted ERPNext staging pilot on December 2, 2026

GitHub Actions ran the upstream ERPNext software on a disposable runner with fictional business data. Gluons waited for owner approval before creating a Sales Order draft. Ten duplicate deliveries used the same run. The test dropped the successful write response, then verified that a second worker recovered the draft by its reference without issuing another create request. An independent ERPNext query matched the draft and receipt. [Recovery test](https://github.com/kowstav/gluons_app/pull/33) · [Provider sandbox run](https://github.com/kowstav/gluons_app/actions/runs/46843988448)

A follow-up GitHub run revoked the draft writer's API key in ERPNext. A second approved fictional order paused for reauthorization and produced zero verified receipts. A separate read-only ERPNext account confirmed the original draft was still the only Sales Order. The fixture and database were removed from the runner afterward. [Revocation test](https://github.com/kowstav/gluons_app/pull/36) · [Provider sandbox run](https://github.com/kowstav/gluons_app/actions/runs/46887214056)

In the hosted ChatGPT staging connection, Gluons saved a fictional business handoff, linked its order-entry automation, and ran two shadow cases. An unknown customer was routed to review. A matching order previewed the intended draft with zero verified writes. Gluons kept the existing ChatGPT OAuth permissions and added a direct ERPNext owner setup page for provider credentials and account confirmation. GitHub verified the route on desktop and mobile and rolled the checked release to staging. [Owner setup change](https://github.com/kowstav/gluons_app/pull/32) · [Staging release](https://github.com/kowstav/gluons_app/actions/runs/46843364338)

The owner reported submitting the disposable pilot credentials on the staging ERPNext setup page before the pilot window closed. Before a hosted staging write and independent readback could be executed, the staging database stopped at 09:47 UTC and the disposable GCP ERPNext VM was automatically deleted at 09:47 UTC. Cleanup removed the temporary ERPNext origin from the staging API, confirmed `/health` returned HTTP 200 on the cleaned revision, deleted the two temporary pilot firewall rules, and independently confirmed that the retired pilot secret returned HTTP 404, zero Compute Engine instances or disks remained, the staging database activation policy was `NEVER`, and the worker scheduler remained paused.

A hosted staging ERPNext write and independent readback remain unverified. The release gate still requires a consenting business's own order source and record system, repeated supervised operations, provider revocation and interruption checks, hosted alerts, and an isolated Cloud SQL restore. Engineering owns those checks, the remaining in-chat setup and workflow composition, and compatibility testing on a second assistant. The business owner chooses the pilot workflow and provider accounts, authorizes their exact use, completes consent and physical device checks, and approves the production environment. [Release gates](execution/06_VERIFICATION_AND_RELEASE.md) · [Product audit](execution/09_RELEASE_AUDIT_2026-11-28.md)

## ChatGPT staging onboarding on November 27, 2026

During an owner-approved 30-minute window, the existing staging database started and the public API became ready. The OAuth discovery endpoints advertised the staging MCP resource and PKCE with S256. The owner confirmed browser email-code sign-in and connected the staging MCP server to ChatGPT. Owner-provided screenshots showed ChatGPT creating a business setup draft, saving the first answer and presenting the next question. A new ChatGPT conversation retrieved the saved draft and resumed at the target-market question. The screenshots are kept out of the repository. [Hosted release](https://github.com/kowstav/gluons_app/actions/runs/45626818067) · [Chat-first setup](ASSISTANT_SETUP.md)

This evidence covers draft setup on a real assistant host. Spending approval with a physical passkey, hosted alert delivery, isolated Cloud SQL restore and a consenting business workflow with independent provider readback remain on the release checklist.

The database was stopped and independently confirmed with activation policy `NEVER` after 23 minutes and 22 seconds. The worker scheduler remained paused.

## Hosted staging release and email delivery on November 26, 2026

GitHub built and scanned the staging images, ran the database migration and skill sync, and verified public readiness. Cloud Run confirmed the intended release on all five staging services. The rollout checks the exact candidate revision before shifting traffic. [Staging release](https://github.com/kowstav/gluons_app/actions/runs/45626818067) · [Rollout correction](https://github.com/kowstav/gluons_app/pull/22)

Staging accepted one sign-in code request through the owner site's same-origin route. Gmail accepted the message and the pilot owner confirmed it reached their inbox. A request for an address outside the approved list returned HTTP 403, and unauthenticated MCP still returned HTTP 401. Browser code redemption, real-device passkey approval, and OAuth through an actual assistant host still need verification. [Account mail runbook](runbooks/secrets_and_webhooks.md#staging-account-mail)

Production readiness also requires alert delivery, an isolated backup restore, and a consenting business trial with independently verified provider results.

## Account and spending release candidate on November 24, 2026

Email-code sign-in and passkey confirmation for eligible unattended spending allowances are merged. GitHub tested email code delivery through the file outbox, browser-bound one-time verification, and passkey enrollment and policy signing with Chromium's virtual authenticator on desktop and mobile. These changes still need a hosted SMTP and real-device test. [Email sign-in CI](https://github.com/kowstav/gluons_app/actions/runs/45411523731) · [Spending passkey CI](https://github.com/kowstav/gluons_app/actions/runs/45414930573)

At that checkpoint, staging still ran the earlier candidate when its database was active. Staging database activation was verified as `NEVER` after the pilot. Hosted owner sign-in and passkey testing were pending. [Account mail runbook](runbooks/secrets_and_webhooks.md#staging-account-mail)

## Credit-limited staging pilot on November 24, 2026

The approved pilot provisioned a private `db-g1-small` with a fixed 10 GiB SSD, a scoped GitHub federation identity, scale-to-zero Cloud Run services, and a private worker. Cloud SQL rejected the first retention settings. The corrected retry used two backups and two days of transaction logs and completed the eight remaining foundation resources. [Retention correction](https://github.com/kowstav/gluons_app/pull/16) · [Deployment runbook](runbooks/deployment.md#credit-limited-staging-pilot)

GitHub passed CI on the app release commit and built and scanned both published staging images. Terraform deployed their immutable digests. On Cloud Run, the PostgreSQL migration and skill synchronization jobs each succeeded. Hosted checks passed for PostgreSQL readiness, OAuth discovery, the MCP authorization boundary, and the same-origin web session route. One authenticated worker wake succeeded, and the recurring schedule was paused afterward. An automated backup was successful. The pilot database was stopped and its `NEVER` activation policy verified. [Release CI](https://github.com/kowstav/gluons_app/actions/runs/45351947684) · [Staging image scans](https://github.com/kowstav/gluons_app/actions/runs/45354270489)

Live owner sign-in delivery, an assistant authorization through a real host, a consenting business workflow with provider readback, alert delivery, and an isolated restore remain unverified. Production was outside the approved staging pilot.

## Release candidate check on November 21, 2026

The chat-first and inventory trial changes are on the local `codex/ex05-chat-first-setup` branch. The latest successful push CI found on GitHub is for `main` at `16dd6ac`. The repository Actions history shows zero manual workflow runs in the current check. This is evidence about this repository's workflow history. [Main CI](https://github.com/kowstav/gluons_app/actions/runs/42960424970)

Local release preparation updated the Python dependency pins flagged by the separate redesign branch and the web framework patch. The release workflow now requires green push CI for the exact `main` commit, scans both API and web images, restores previous traffic splits if rollout checks fail, and holds production at 10% pending candidate-specific review. The rollout behavior is exercised locally against simulated Cloud Run responses. [Redesign branch CI](https://github.com/kowstav/gluons_app/actions/runs/44881583990) · [Deployment runbook](runbooks/deployment.md)

Hosted sign-off still needs an approved staging project and exact resource plan, deployed image evidence, real TLS and OAuth callbacks, SMTP delivery, worker recovery, alert delivery, and an isolated restore. The fictional pilot proves local behavior. The live workflow gate needs a real consenting test account, explicit authority, and independent provider readback.

## Historical snapshot on November 7, 2026

> November 8: the table below is historical. Private `kowstav/gluons_app` is published; first CI built three images and passed functional/Terraform checks, but dependency/image security scans failed. Container runtime and deployment remain unverified. See the [current verification ledger](execution/06_VERIFICATION_AND_RELEASE.md).

Nothing is deployed. No cloud resources exist, no paid provider action was taken, and no real credentials were used.

| Check | State |
|---|---|
| `terraform fmt -check` and `validate` for dev, staging and prod | Passed with Terraform 1.14.0 and Google provider 7.46.2 |
| Provider locks | Committed per environment, with hashes for Linux, Windows and macOS |
| `terraform plan` or `apply` | Never run. Needs a project, credentials and owner approval. |
| Docker image builds | Never run. Docker Desktop did not start unattended on this machine. |
| `docker compose config` | Passed earlier, on the Compose file before the operations merge |
| GitHub Actions | Never run. There is no GitHub remote. Deploy is manual only. |
| Migrations | Applied on embedded PostgreSQL in every test run, never on Cloud SQL |
| Backups, restore, alerts | Configured in Terraform, never exercised |

Validation proves the configuration is well formed. It does not prove permissions, quotas, connectivity or a working application.

Terraform defines private Cloud SQL and VPC, Cloud Run API, web and worker, migration and skill jobs, a paused scheduler, KMS, Secret Manager references, private evidence storage, Pub/Sub, Cloud Tasks, Cloud Armor and alerts. Each environment has its own identities with least privilege. Follow `docs/runbooks/deployment.md`.

Budget alerts notify. They do not cap spending.

Cloud SQL has no superuser, so migration 0007 gives the worker explicit row level security policies and removes `BYPASSRLS`. Tenant isolation stays forced for the application role. Sources: [Cloud SQL role restrictions](https://docs.cloud.google.com/sql/docs/postgres/users), [scheduled Cloud Run jobs](https://docs.cloud.google.com/run/docs/execute/jobs-on-schedule).
