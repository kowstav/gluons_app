# Neon Business Infrastructure & CI Progress

- **Agent:** Neon
- **Worktree:** `.gluons-data/worktrees/neon-business-infra-ci`
- **Branch:** `neon/business-infra-ci` ([PR #79](https://github.com/kowstav/gluons_app/pull/79))
- **Scope:** GCP Terraform staging additions (no AWS in Release 1, separate from `gluons-prod-launch` startup plan), GitHub Actions CI & simulations, Amazon marketplace GitHub simulator, first external real-sandbox workflow (`stripe_test_sandbox`) + labeled placeholders, strict `simulator` vs `real_sandbox` evidence gate (`scripts/evidence_gate.py`), and docs/runbook reconciliation. Zero edits to Claude's active checkout (`claude/business-engine`) or `gluons_blueprint/`.

## Launch & Budget Context Recorded

- Production project `gluons-prod-launch` created in `us-central1`, billing enabled with ₹700 alert, private versioned bucket `gluons-prod-launch-tfstate` created.
- Saved startup plan has `183` creates, `0` changes, `0` deletes (starts one small Cloud SQL instance briefly for DB init; Cloud Run and worker schedule stay off), awaiting owner approval.
- Combined **₹900** cap covers staging + production together (Billing showed **₹187** before credits). PR #79 remains a **separate staging plan**.
- Coordinate webhook routes and migration checks with Claude (`0022_discovery_sessions.py` landed; `providers/webhooks.py` landed; upcoming `0023` webhook migration).

## Reconciled Part A & Sandbox Deliverables

1. **GCP Terraform (`infra/terraform/`):**
   - `modules/security/main.tf`: Added 42 empty optional Secret Manager shells + dedicated `media-staging` KMS key with GCS service-agent encrypter/decrypter grant; zero AWS secrets in Release 1.
   - `modules/storage/main.tf`: Added `encryption { default_kms_key_name = var.media_kms_key_id }` to `media_staging` GCS bucket + `media_staging_encrypted` output.
   - `modules/messaging/main.tf`: Added rate-limited Cloud Tasks queues (`marketplace-sync`, `creator-campaign-sync`, `logistics-labels`), 5 Pub/Sub webhook topics, **and 5 worker pull subscriptions (`${prefix}-webhooks-*-worker`) wired to `dead-letters` (`max_delivery_attempts = 5`)** with worker + pubsub_agent IAM grants.
   - `modules/network/main.tf` & `edge/main.tf` & `observability/main.tf`: Opt-in `enable_static_egress = false`, full-LB Cloud Armor webhook guards, webhook metrics/alerts.
   - `environments/{staging,prod}/main.tf` & `tftest.hcl`: `credit_limited_pilot` and `private_pilot` enforce `!enable_load_balancer && !enable_static_egress`, keeping Load Balancer, Cloud Armor, and static NAT out of budget pilots.
2. **Real Provider Sandbox Workflows & Placeholders (`.github/workflows/provider-sandbox.yml`):**
   - **Working:** `erpnext_disposable` (create, readback, and writer revocation proof) + **`stripe_test_sandbox`** (`apps/api/tests/stripe_provider_sandbox.py` + offline guard test `test_stripe_sandbox_guards.py` failing closed on live keys).
   - **Placeholders:** `paddle_sandbox_placeholder` .. `beehiiv_placeholder` fail closed without faking proof.
3. **Feature-Gated Terraform & Durable Managed Queue Bridge (`enable_business_engine_infra = false`, `managed_queues.py`):**
   - Added `enable_business_engine_infra` (default `false`) across `gluons_stack` and `dev`/`staging`/`prod` so `private_pilot` and baseline plans carry zero business-engine infrastructure delta until enabled in a separate staging plan.
   - Implemented `apps/api/src/gluons/runtime/managed_queues.py` (`WebhookSubscriptionConsumer` + `CloudTasksWakeDispatcher`) wired into `/internal/worker/wake` after OIDC verification, enforcing tenant-bound message checks, PostgreSQL `webhook.process` job deduplication, 5-attempt dead-letter incident + owner notification routing, and per-provider Cloud Tasks rate quotas (`apps/api/tests/test_managed_queues.py`).
4. **GitHub Actions Simulation & Evidence Gate (`simulation.yml`, `scripts/evidence_gate.py`):**
   - Amazon marketplace events (`test_amazon_marketplace_simulation.py`) stay strictly `evidence_class: "simulator"` with `aws_used: false`, separated from `real_sandbox`.
