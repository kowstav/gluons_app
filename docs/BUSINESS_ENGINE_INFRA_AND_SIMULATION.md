# Business Engine Hosting, GitHub CI/Simulation, and Evidence Separation

## Architecture Split (Release 1: GCP + GitHub Actions, Zero AWS)

1. **GitHub Actions = CI, Provider Doubles, and Full Business Simulations (Zero Cloud Spend)**
   - `.github/workflows/ci.yml` runs lint, traceability checks, PostgreSQL restricted-role pytest suites, Alembic reversible migration checks (`0022_discovery_sessions` onward), Docker/Trivy image builds, secret scanning (`gitleaks`), and mocked-provider `terraform fmt` / `terraform validate` / `terraform test`.
   - `.github/workflows/simulation.yml` runs end-to-end stateful business simulations (`simulator` evidence class), including [`test_amazon_marketplace_simulation.py`](../apps/api/tests/test_amazon_marketplace_simulation.py) on GitHub without any AWS infrastructure or live provider accounts.
   - Outputs from CI and `simulation.yml` are validated by [`scripts/evidence_gate.py`](../scripts/evidence_gate.py) and stamped `evidence_class: "simulator"`, `aws_used: false`, `real_provider_sandbox_verified: false`.

2. **GCP = Staging and Production Application Hosting**
   - Production startup uses `gluons-prod-launch` (`us-central1`, `gluons-prod-launch-tfstate`) with a saved 183-create baseline plan kept separate from PR #79's staging additions.
   - Combined ₹900 budget cap covers staging and production together; `credit_limited_pilot` (staging) and `private_pilot` (production) keep the HTTPS load balancer, Cloud Armor, and static Cloud NAT excluded.
   - PR #79 staging Terraform adds optional Secret Manager containers (never mounted until listed in `populated_secrets`), dedicated KMS encryption (`media-staging` key) on `media_staging` GCS bucket, Cloud Tasks rate-limited queues (`marketplace-sync`, `creator-campaign-sync`, `logistics-labels`), Pub/Sub webhook fan-out topics (`webhooks-*`), worker consumer subscriptions wired to `dead-letters` (5 attempts), and webhook monitoring alerts. No application code reads those subscriptions yet: the pull bridge was removed until it feeds the verified webhook path from #82, so keep `enable_business_engine_infra` off.

3. **Real Provider Sandboxes = Separate Manual Verification**
   - `.github/workflows/provider-sandbox.yml` runs ONLY on manual `workflow_dispatch` inside the `provider-sandbox` GitHub environment.
   - Completed targets: `erpnext_disposable` (disposable upstream container) and `stripe_test_sandbox` (`sk_test_*` inactive product create + `livemode=false` readback + 401 guard). All other providers are explicitly labeled `*_placeholder` and fail closed until their connectors and sandbox credentials exist.
   - `scripts/evidence_gate.py` strictly forbids promoting `simulator` or `provider_double` outputs into `real_sandbox` or `production` manifests.

## Release 1 Non-AWS Scope (Amazon Marketplace Policy)

- **Zero AWS resources are provisioned in Release 1.**
- Amazon marketplace events (`ORDER_STATUS_CHANGE`, `ITEM_INVENTORY_EVENT_CHANGE`, `ANY_OFFER_CHANGED`, safety-floor quantity sync, and stockout auto-pause) run against the GitHub Actions simulator in `simulation.yml` and stay labeled `simulator`.
- **Revisit criterion:** If live Amazon SP-API notifications are enabled in a later release, open a dedicated change to revisit AWS SQS or EventBridge requirements specifically for those events.
