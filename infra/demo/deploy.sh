#!/usr/bin/env bash
# Deploy the public Gluons demo to Google Cloud Run from Cloud Shell. Asks before it creates anything.
#
#   git clone -b claude/mvp-demo https://github.com/kowstav/gluons_app && cd gluons_app && bash infra/demo/deploy.sh
#
# Everything it makes is named gluons-demo*: two Cloud Run services that scale to zero (one instance
# at most each), one Artifact Registry repository, two Secret Manager secrets with generated keys,
# and a budget alert. The demo holds only fictional data. Each visitor gets a separate business,
# connections are offline simulators, and the database resets when the API instance stops after
# being idle. Remove everything with infra/demo/teardown.sh.
set -euo pipefail

PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-us-central1}"
BUDGET_USD="${BUDGET_USD:-10}"
TAG="${TAG:-$(git rev-parse --short HEAD 2>/dev/null || date +%s)}"
if [ -z "$PROJECT" ]; then echo "Set a project first: gcloud config set project YOUR_PROJECT_ID"; exit 1; fi

NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
BILLING="$(gcloud billing projects describe "$PROJECT" --format='value(billingAccountName)' 2>/dev/null | sed 's#billingAccounts/##')"
API_URL="https://gluons-demo-api-${NUMBER}.${REGION}.run.app"
WEB_URL="https://gluons-demo-web-${NUMBER}.${REGION}.run.app"
REPO="${REGION}-docker.pkg.dev/${PROJECT}/gluons-demo"

cat <<SUMMARY

Gluons public demo
  Project:          ${PROJECT} (${NUMBER})
  Region:           ${REGION}
  Billing account:  ${BILLING:-not found, so the budget alert step will be skipped}
  Web address:      ${WEB_URL}
  Assistant (MCP):  ${API_URL}/mcp

Expected cost: about \$0 to \$1 a month at demo traffic. Cloud Run bills only while a request is
running, and its free tier covers light use. Image storage is about \$0.10 to \$0.20 a month, and
builds use the Cloud Build free allowance. The worst case, with both services busy every hour of
the month, is about \$60 a month. A budget alert emails at 50%, 90% and 100% of \$${BUDGET_USD},
but alerts do not stop spending. Run infra/demo/teardown.sh when you're done.

SUMMARY
read -r -p "Create these resources in ${PROJECT}? Type yes to continue: " ANSWER
if [ "$ANSWER" != "yes" ]; then echo "Nothing was created."; exit 0; fi

echo "Turning on the APIs the demo needs..."
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com billingbudgets.googleapis.com --project "$PROJECT"

if ! gcloud artifacts repositories describe gluons-demo --location "$REGION" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud artifacts repositories create gluons-demo --repository-format docker --location "$REGION" \
    --project "$PROJECT" --labels app=gluons-demo --description "Gluons public demo images"
fi

RUNTIME_SA="${NUMBER}-compute@developer.gserviceaccount.com"
for name in gluons-demo-signing-key gluons-demo-vault-kek; do
  if ! gcloud secrets describe "$name" --project "$PROJECT" >/dev/null 2>&1; then
    gcloud secrets create "$name" --project "$PROJECT" --replication-policy automatic --labels app=gluons-demo
    openssl rand -base64 32 | tr -d '\n' | gcloud secrets versions add "$name" --project "$PROJECT" --data-file=-
  fi
  gcloud secrets add-iam-policy-binding "$name" --project "$PROJECT" --member "serviceAccount:${RUNTIME_SA}" \
    --role roles/secretmanager.secretAccessor >/dev/null
done

echo "Building the images (about 8 minutes)..."
gcloud builds submit --project "$PROJECT" --region "$REGION" --config infra/demo/cloudbuild.yaml \
  --substitutions "_REPO=${REPO},_TAG=${TAG},_API_URL=${API_URL}" .

echo "Deploying the API..."
gcloud run deploy gluons-demo-api --project "$PROJECT" --region "$REGION" --image "${REPO}/api:${TAG}" \
  --allow-unauthenticated --min-instances 0 --max-instances 1 --cpu 1 --memory 2Gi --concurrency 40 \
  --timeout 300 --cpu-boost --labels app=gluons-demo \
  --set-env-vars "GLUONS_PUBLIC_API_URL=${API_URL},GLUONS_PUBLIC_WEB_URL=${WEB_URL},GLUONS_ALLOWED_WEB_ORIGINS=${WEB_URL},GLUONS_TRUSTED_PROXY_HOPS=1" \
  --set-secrets "GLUONS_SIGNING_KEY_B64=gluons-demo-signing-key:latest,GLUONS_VAULT_KEK_B64=gluons-demo-vault-kek:latest"

echo "Deploying the web app..."
gcloud run deploy gluons-demo-web --project "$PROJECT" --region "$REGION" --image "${REPO}/web:${TAG}" \
  --allow-unauthenticated --min-instances 0 --max-instances 1 --cpu 1 --memory 512Mi --concurrency 80 \
  --port 3000 --labels app=gluons-demo

if [ -n "$BILLING" ]; then
  if ! gcloud billing budgets list --billing-account "$BILLING" --format='value(displayName)' 2>/dev/null | grep -qx gluons-demo; then
    gcloud billing budgets create --billing-account "$BILLING" --display-name gluons-demo \
      --budget-amount "${BUDGET_USD}USD" --filter-projects "projects/${PROJECT}" \
      --threshold-rule percent=0.5 --threshold-rule percent=0.9 --threshold-rule percent=1.0 \
      || echo "Couldn't create the budget alert, which needs Billing Account Administrator. Create one in Billing > Budgets."
  fi
fi

echo "Checking the live demo. The first request starts the database, which takes about 30 seconds..."
for attempt in $(seq 1 20); do
  if curl -fsS "${API_URL}/health" >/dev/null 2>&1; then break; fi
  sleep 6
done
curl -fsS "${API_URL}/health" && echo
curl -fsS -o /dev/null -w "Web app: HTTP %{http_code}\n" "${WEB_URL}/login"

cat <<DONE

Gluons demo is live.
  Open on your phone:   ${WEB_URL}/login   (tap "Open the Northline Tees demo")
  Chat demo:            ${WEB_URL}/try
  Add to assistants:    ${API_URL}/mcp     (see docs/ASSISTANT_SETUP.md)
  Turn it all off:      bash infra/demo/teardown.sh
DONE
