# Neon Business Infrastructure & CI Progress

- **Agent:** Neon
- **Worktree:** `.gluons-data/worktrees/neon-business-infra-ci`
- **Branch:** `neon/business-infra-ci` (from `origin/main`)
- **Scope:** GCP Terraform expansion (no AWS in v1), GitHub Actions CI & simulations, Amazon marketplace GitHub simulator, strict `simulation` vs `real_sandbox` evidence gate (`scripts/evidence_gate.py`), docs/runbook updates. Zero edits to Claude's application/web/archetype files or `gluons_blueprint/`.

## Deliverables Completed

1. **GCP Terraform Hosting (`infra/terraform/`) — Staging & Production Ready (Not Applied):**
   - `modules/security/main.tf`: Added 42 empty optional Secret Manager shells (`stripe-connect`, `paddle`, `lemon-squeezy`, `razorpay`, `calcom`, `klaviyo`, `printful`, `printify`, `cjdropshipping`, `loop-returns`, `shiprocket`, `shippo`, `teachable`, `circle`, `skool-bridge`, `beehiiv`, `etsy`, `tiktok-shop`). Explicitly excludes AWS/Amazon secrets in Release 1.
   - `modules/messaging/main.tf`: Added rate-limited Cloud Tasks queues (`marketplace-sync`, `creator-campaign-sync`, `logistics-labels`) and Pub/Sub webhook fan-out topics (`webhooks-payments`, `webhooks-commerce`, `webhooks-creator`, `webhooks-logistics`, `webhooks-marketplaces`).
   - `modules/storage/main.tf`: Added KMS/IAM-scoped `media_staging` GCS bucket with configurable retention (`media_staging_retention_days`).
   - `modules/network/main.tf`: Added opt-in Cloud NAT static egress IP (`enable_static_egress = false` by default).
   - `modules/edge/main.tf`: Added Cloud Armor method-enforcement + dedicated webhook ingress rate-limit rule (`webhook_rate_limit_per_minute`).
   - `modules/observability/main.tf`: Added `gluons-webhook-signature-rejected` log metric/alert, `webhooks_errors` 5xx alert, and `marketplace_sync_retries` alert.
   - `modules/gluons_stack/*` & `environments/{dev,staging,prod}/main.tf` + `environments/staging/business-infra.tftest.hcl`.
2. **GitHub Actions Amazon Marketplace Simulator & Evidence Gate:**
   - `scripts/evidence_gate.py` & `scripts/test_evidence_gate.py`: Enforces strict separation between `provider_double`, `simulator`, `real_sandbox`, and `production`, rejects secret leakage, and rejects live Amazon notification claims in v1.
   - `apps/api/tests/fixtures/amazon_marketplace_events.json`, `apps/api/tests/amazon_marketplace_simulator.py`, and `apps/api/tests/test_amazon_marketplace_simulation.py`: Stateful GitHub simulation exercising HMAC ingest, duplicate/stale suppression, safety-floor pause, dropped-504 recovery via `lookup()`, PostgreSQL RLS, and evidence classification.
3. **GitHub Workflows:**
   - `.github/workflows/ci.yml`: Added `neon/**` push triggers, runs `scripts/test_*.py`, and executes `terraform test -filter=business-infra.tftest.hcl` on staging.
   - `.github/workflows/simulation.yml`: Runs `test_amazon_marketplace_simulation.py` and emits validated `simulator` evidence manifest.
   - `.github/workflows/provider-sandbox.yml`: Isolated manual `workflow_dispatch` real-sandbox runner kept strictly separate from simulations.
