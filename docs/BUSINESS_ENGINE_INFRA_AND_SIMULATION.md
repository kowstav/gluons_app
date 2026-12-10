# Business Engine Hosting, GitHub CI/Simulation, and Evidence Separation

## Architecture Split

1. **GitHub Actions = CI, Provider Doubles, and Full Business Simulations (Zero Cloud Spend)**
   - `.github/workflows/ci.yml` runs lint, traceability checks, PostgreSQL restricted-role pytest suites, Alembic reversible migration checks, Docker/Trivy image builds, secret scanning (`gitleaks`), and mocked-provider `terraform fmt` / `terraform validate` / `terraform test`.
   - `.github/workflows/simulation.yml` runs end-to-end stateful business simulations (`simulator` evidence class), including [`test_amazon_marketplace_simulation.py`](../apps/api/tests/test_amazon_marketplace_simulation.py) on GitHub without any AWS infrastructure or live provider accounts.
   - Outputs from CI and `simulation.yml` are validated by [`scripts/evidence_gate.py`](../scripts/evidence_gate.py) and stamped `evidence_class: "simulator"`, `aws_used: false`, `real_provider_sandbox_verified: false`.

2. **GCP = Staging and Production Application Hosting**
   - Terraform modules under [`infra/terraform/`](../infra/terraform/) provision GCP Secret Manager empty secret containers (mounted onto Cloud Run services only when listed in `populated_secrets`), Cloud Tasks rate-limited queues (`marketplace-sync`, `creator-campaign-sync`, `logistics-labels`), Pub/Sub webhook fan-out topics (`webhooks-payments`, `webhooks-commerce`, `webhooks-creator`, `webhooks-logistics`, `webhooks-marketplaces`), private GCS bucket `media-staging`, Cloud Armor webhook rate-limiting/method rules, optional Cloud NAT static egress (`enable_static_egress`), and webhook observability alerts.
   - Staging and production remain completely isolated GCP projects/states and require explicit owner authorization before `terraform apply`.

3. **Real Provider Sandboxes = Separate Manual Verification**
   - `.github/workflows/provider-sandbox.yml` runs ONLY on manual `workflow_dispatch` inside the `provider-sandbox` GitHub environment.
   - `scripts/evidence_gate.py` strictly forbids promoting `simulator` or `provider_double` outputs into `real_sandbox` or `production` manifests.

## Release 1 Non-AWS Scope (Amazon Marketplace Policy)

- **Zero AWS resources are provisioned in Release 1.**
- Amazon marketplace workflows (`ORDER_STATUS_CHANGE`, `ITEM_INVENTORY_EVENT_CHANGE`, `ANY_OFFER_CHANGED`, safety-floor quantity sync, and stockout auto-pause) run against the GitHub Actions simulator in `simulation.yml`.
- **Revisit criterion:** If live Amazon SP-API seller notifications are enabled in a later release, open an architecture/infra change to evaluate AWS SQS vs EventBridge specifically for the exact notification types required in production.
