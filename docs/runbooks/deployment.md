# Deployment

The [deployment status](../DEPLOYMENT_STATUS.md) records which checks have been exercised. Provision and deploy only against an explicitly approved environment and resource plan.

## Local staging access

Record the real staging project ID, region, and HTTPS origins in the local `.gluons-data/gcp/staging-access.env` file. The file is excluded from Git and Docker contexts. If the operator uses an ADC-compatible credential JSON, set `GOOGLE_APPLICATION_CREDENTIALS` to its absolute path. With user ADC, leave it blank and authenticate through the Google Cloud CLI on the workstation. Use the authenticated principal to check the selected project before preparing a cloud plan. GitHub deployment authenticates separately with Workload Identity Federation. [Application Default Credentials](https://cloud.google.com/docs/authentication/application-default-credentials)

## First environment

1. Create one Google Cloud project per environment, and a state bucket per project.
2. Copy `infra/terraform/environments/<env>/terraform.tfvars.example` to `terraform.tfvars`. It is git-ignored and holds no secrets.
3. Add secret versions to Secret Manager outside Terraform. `.env.example` lists every setting and says which ones are secrets.
4. From `infra/terraform/environments/<env>`, run `terraform init` with the backend configured, then `terraform plan`. Read the plan, then apply it.
5. Bootstrap the `gluons_app` and `gluons_system` database login roles. Migrations run as a third role, and that secret never reaches the API or worker.
6. Build images from the pinned Dockerfiles and push them to Artifact Registry.
7. Run the migration job, then the skills job.
8. Check `/ready`, then confirm that every table in `TENANT_TABLES` shows forced row level security in `pg_class` on the new database.
9. Set `alert_email` or use an approved existing `notification_channels` entry. After migrations, skill sync, and verified alert delivery, set `worker_wake_enabled = true` in the approved rollout. This enables the scheduler and its silence alert together.
10. Sign in once and check the logged client address against your own. If every request shows the load balancer's address, `GLUONS_TRUSTED_PROXY_HOPS` is wrong, and the per-address limits would treat all users as one.
11. Register the provider URLs in `docs/ACCOUNT_CONNECTIONS.md` with Google, Shopify, Meta and ElevenLabs.

## Credit-limited staging pilot

Set `credit_limited_pilot = true` in staging. For the first foundation apply, use `deploy_services = false` and `pilot_database_running = true` so Terraform can create the database while Cloud SQL is active. The profile uses a zonal `db-g1-small` in `us-central1`, 10 GiB of SSD with automatic growth disabled, two retained backups, and two days of transaction logs. Keep the bootstrap identity restricted to staging. Keep `worker_invoker_iam_check` enabled and leave the external load balancer, custom hosts, and Terraform-managed billing budget unset.

Before applying, record the approved run window, spending target, and teardown time. Require green build and scan checks on GitHub before starting the database window. After the foundation apply, use the `gluons.public_origins` output for the GitHub staging environment variables. Dispatch `Deploy` from `main` with `staging_images_only` for the first image publish. Use the scanned digests in the run summary to plan the initial services. The release builds the staging web image with the API origin and enables same-origin browser requests when the web origin ends in `.run.app`. This keeps session and CSRF cookies on the owner web origin. The assistant endpoint remains `/mcp` on the API origin. During the service phase, each Cloud Run revision scales to zero with a maximum of one instance. Keep the scheduler paused until testing worker wake and confirm the source address attribution before testing sign-in limits. Direct Cloud Run ingress starts with forwarded client address trust disabled.

At the end of the test window, pause the worker scheduler and stop the database. Confirm its activation policy is `NEVER`, then keep `worker_wake_enabled = false` and `pilot_database_running = false` when reviewing later plans. Stopping Cloud SQL suspends compute charges while retained storage can still accrue charges. Review teardown of disposable services, images, database storage, and retained backups against the approval. Keep the Terraform state bucket through teardown so it can be verified. [Cloud SQL start and stop](https://docs.cloud.google.com/sql/docs/postgres/start-stop-restart-instance) · [Cloud Run HTTPS URLs](https://docs.cloud.google.com/run/docs/triggering/https-request)

## Later releases

### Low-cost private pilot

Use GitHub Actions for images, API and workflow tests, and disposable upstream ERPNext with fictional records. Use the existing credit-limited staging stack for short hosted rehearsals and stop the database between windows.

The production root has an optional `private_pilot` profile for a separate private pilot project. It uses default Cloud Run HTTPS origins, scale-to-zero services capped at one instance, and a zonal `db-f1-micro` with 10 GiB of SSD and fixed storage. The profile retains seven backups and two days of recovery logs. Keep worker IAM enabled. The pilot database starts with its activation policy set to `NEVER`. Enable `pilot_database_running` for the approved window and pause the schedule before stopping it. Review the `deployment_profile` Terraform output and the projected cost before authorizing the rollout. GitHub exercises the profile with a mocked Google provider.

In Iowa at published list prices, `db-f1-micro` with 10 GiB of SSD comes to about $2.15 for seven days or $9.37 for a 730-hour month of continuous database operation. The `db-g1-small` used in staging comes to about $6.27 for seven days. These figures cover database compute and attached SSD. Calculate the all-in INR estimate for the approved window, including storage, networking, operational services, mail and any persistent ERPNext host. Google budget alerts only notify. Set an owner-managed INR alert below the ₹900 ceiling to account for reporting delay and track the scheduled stop. Both shared-core tiers come without a Cloud SQL SLA. Check migrations, workload headroom and isolated restore on the selected tier before the supervised pilot. [Cloud SQL pricing](https://cloud.google.com/sql/pricing) · [Cloud Run pricing](https://cloud.google.com/run/pricing) · [Cloud Billing budgets](https://docs.cloud.google.com/billing/docs/how-to/budgets)

Keep the fictional ERPNext site disposable on GitHub. A later live pilot can connect the business's own ERPNext or use a separately budgeted persistent ERPNext deployment. Retain backups, use owner approval for every ERPNext draft, and verify readback before marking an action complete.

### Bootstrap the separate production pilot from Cloud Shell

Open Google Cloud Shell as the Google account that can create the project and link the credited billing account. An organization-managed account needs Project Creator at the chosen parent if it does not already have project creation permission. Choose a globally unique project ID. These commands assume a project outside a Google Cloud organization. For an organization-owned project, add the approved `--folder` or `--organization` to `gcloud projects create`. The person linking billing needs Project Owner or Project Billing Manager on this project and Billing Account User or Billing Account Administrator on the selected billing account. The account running the budget command also needs Billing Account Costs Manager or Billing Account Administrator on that billing account. [Project creation](https://docs.cloud.google.com/sdk/gcloud/reference/projects/create) · [Billing permissions](https://docs.cloud.google.com/billing/docs/how-to/modify-project)

Confirm the active account and choose the billing account with the available credits. Run the bootstrap block once using the same shell. It creates the separate project and its private Terraform state bucket, and sets a production-only ₹700 alert on an INR billing account. The alert counts usage before credits and can arrive after charges accrue. Check combined staging and production usage against the ₹900 total ceiling before advanced provisioning. [Budget CLI](https://docs.cloud.google.com/sdk/gcloud/reference/billing/budgets/create) · [Budget behavior](https://docs.cloud.google.com/billing/docs/how-to/budgets) · [Terraform GCS backend](https://developer.hashicorp.com/terraform/language/backend/gcs)

```bash
gcloud auth list --filter='status:ACTIVE' --format='value(account)'
gcloud billing accounts list --filter='open=true' --format='table(name,displayName)'

read -rp 'New production project ID (gluons-prod-...): ' PROD_PROJECT
read -rp 'Credited billing account ID (without billingAccounts/): ' PROD_BILLING
PROD_REGION=us-central1
PROD_STATE="${PROD_PROJECT}-tfstate"

(
  set -euo pipefail
  [[ "$PROD_PROJECT" =~ ^gluons-prod-[a-z0-9]([a-z0-9-]*[a-z0-9])?$ && ${#PROD_PROJECT} -le 30 ]]
  [[ "$PROD_BILLING" =~ ^[A-Za-z0-9]{6}(-[A-Za-z0-9]{6}){2}$ ]]

  gcloud projects create "$PROD_PROJECT" --name='Gluons Production' --labels=app=gluons,environment=production
  gcloud billing projects link "$PROD_PROJECT" --billing-account="$PROD_BILLING"
  gcloud services enable cloudresourcemanager.googleapis.com billingbudgets.googleapis.com \
    --project="$PROD_PROJECT"
  PROD_NUMBER=$(gcloud projects describe "$PROD_PROJECT" --format='value(projectNumber)')

  gcloud billing budgets create --project="$PROD_PROJECT" --billing-account="$PROD_BILLING" \
    --display-name='Gluons production pilot' --filter-projects="projects/$PROD_NUMBER" \
    --budget-amount=700INR --credit-types-treatment=exclude-all-credits \
    --threshold-rule=percent=0.50 --threshold-rule=percent=0.85 --threshold-rule=percent=1.00

  gcloud storage buckets create "gs://$PROD_STATE" --project="$PROD_PROJECT" --location="$PROD_REGION" \
    --uniform-bucket-level-access --public-access-prevention
  gcloud storage buckets update "gs://$PROD_STATE" --project="$PROD_PROJECT" --versioning

  gcloud billing projects describe "$PROD_PROJECT" --format='value(billingEnabled)'
  printf 'Project ID: %s\nProject number: %s\nRegion: %s\nState bucket: gs://%s\n' \
    "$PROD_PROJECT" "$PROD_NUMBER" "$PROD_REGION" "$PROD_STATE"
)
```

If a command fails after project creation, correct the error and resume at the failed command using the same project ID. Check the billing account currency if Google rejects `700INR`. Review any replacement alert amount against the ₹900 total ceiling. Share the printed project ID, project number, region and bucket with the release operator. The billing account ID and any credentials can stay in Cloud Shell.

Use the owner’s Cloud Shell credentials for Terraform. Install Terraform 1.9 or later in the 1.x series if `terraform version` fails. In a fresh clone, prepare a plan for the private pilot with services, database activation and worker wake disabled. Stop for cost and resource review after the plan. The foundation apply creates billable resources even with these settings. [Cloud Shell changes](https://docs.cloud.google.com/shell/docs/release-notes) · [Terraform installation](https://developer.hashicorp.com/terraform/install) · [Cloud Shell Terraform authentication](https://docs.cloud.google.com/docs/terraform/authentication)

```bash
(
  set -euo pipefail
  : "${PROD_PROJECT:?Run the bootstrap block first}"
  git clone --single-branch --branch main https://github.com/kowstav/gluons_app.git gluons-production-plan
  cd gluons-production-plan
  git rev-parse HEAD
  terraform -chdir=infra/terraform/environments/prod init -backend-config="bucket=$PROD_STATE"
  terraform -chdir=infra/terraform/environments/prod plan -out=foundation.tfplan \
    -var="project_id=$PROD_PROJECT" -var="region=$PROD_REGION" \
    -var='private_pilot=true' -var='deploy_services=false' -var='pilot_database_running=false' \
    -var='worker_wake_enabled=false' -var='github_repository=kowstav/gluons_app'
)
```

The approved Terraform apply creates `gluons-deployer` and the GitHub OIDC pool. It binds the deployer to `kowstav/gluons_app`, `main`, the `production` environment and the manual release workflow. The deployer receives repository-scoped Artifact Registry write access, named Cloud Run deployment permissions and permission to act as the named workload accounts. Keep human project and billing access with the owner. Use separate production Secret Manager versions for database credentials, the signing key, SMTP and the Gmail OAuth client. Provide GitHub only the non-secret production environment variables from the `gluons` output and the configured project and region. [Workload Identity Federation](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines) · [GitHub deployment variables](../../.github/workflows/deploy-environment.yml)

The first service rollout needs scanned production-specific API and web image digests. Fill the `production` environment variables from the foundation outputs, then dispatch `Deploy` from a CI-verified `main` commit with `production_images_only=true` and the other switches disabled. The workflow checks the configured staging target without cloud authentication. The protected production job requires its configured review before using OIDC to build, publish and scan both digests. Use the source commit and digests in the run summary to review the initial production services plan. Cloud SQL can stay stopped during the image build. Use the protected canary workflow after staging acceptance.

### Production promotion

Dispatch `Deploy` from `main` after its exact commit passes push CI. Both application images are scanned before migrations. Keep migrations compatible with the current release, especially while the canary sends traffic to old and new code. Set up at least one required reviewer in the GitHub `production` environment before requesting a promotion. The workflow checks that this rule exists before staging starts for that promotion. GitHub enforces the review when the production job starts.

Set the production project and public origins on the protected GitHub environment. The production job compares these with the staging target from the same release run before authenticating to Google Cloud. It requires a distinct project and distinct API and web hosts. Migrations, skill synchronization and rollout use the checked project explicitly.

The rollout checks each exact candidate revision's `Ready` and `ContainerReady` conditions before shifting traffic. A revision with no traffic can be reported as `Retired` while the service still points to the previous serving revision. Staging then shifts all traffic to the candidates. The public smoke check requires healthy API readiness and HTTP 200 on Feed, Live and Insights. The signed-out session endpoint must return HTTP 401 on the API and also through the web proxy when it is enabled. Verify assistant OAuth, owner sign-in mail, worker wake and recovery, and restore separately in staging. On explicit production confirmation and environment approval, the workflow shifts 10% to the named candidate revisions. Public smoke checks on a mixed traffic split can confirm that the public routes still answer. Candidate-specific telemetry and workflow evidence are required before authorizing a further traffic change.

After a successful canary, use the revision names in the workflow log for an explicitly authorized promotion. Confirm that they are still the intended revisions and check their error, latency, worker, and receipt metrics. For each service, promote by exact name with `gcloud run services update-traffic SERVICE --project PROJECT --region REGION --to-revisions REVISION=100`. Keep the previous splits from the workflow log for recovery.

## Rollback

The workflow attempts to restore and verify the previous traffic split for each service it touched if the traffic update or smoke test fails. If the runner is interrupted or restoration fails, use the exact previous `REVISION=percent` pairs logged before the shift and verify the resulting split for every affected service. A traffic restore leaves database migrations in place. Repair an incompatible migration with a forward change.

Budget alerts are notifications, not a spending cap.
