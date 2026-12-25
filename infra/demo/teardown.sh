#!/usr/bin/env bash
# Remove what infra/demo/deploy.sh created. It touches only resources named gluons-demo*.
set -euo pipefail
PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-us-central1}"
if [ -z "$PROJECT" ]; then echo "Set a project first: gcloud config set project YOUR_PROJECT_ID"; exit 1; fi
echo "This removes the Gluons demo services, images, secrets and budget alert in ${PROJECT}."
read -r -p "Type yes to remove them: " ANSWER
if [ "$ANSWER" != "yes" ]; then echo "Nothing was removed."; exit 0; fi

for service in gluons-demo-web gluons-demo-api; do
  gcloud run services delete "$service" --project "$PROJECT" --region "$REGION" --quiet || true
done
gcloud artifacts repositories delete gluons-demo --location "$REGION" --project "$PROJECT" --quiet || true
for name in gluons-demo-signing-key gluons-demo-vault-kek; do
  gcloud secrets delete "$name" --project "$PROJECT" --quiet || true
done
BILLING="$(gcloud billing projects describe "$PROJECT" --format='value(billingAccountName)' 2>/dev/null | sed 's#billingAccounts/##')"
if [ -n "$BILLING" ]; then
  for budget in $(gcloud billing budgets list --billing-account "$BILLING" --filter='displayName=gluons-demo' --format='value(name)' 2>/dev/null); do
    gcloud billing budgets delete "$budget" --quiet || true
  done
fi
echo "The Gluons demo is removed. The APIs it turned on stay on and cost nothing by themselves."
