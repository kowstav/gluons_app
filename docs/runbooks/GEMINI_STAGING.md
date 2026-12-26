# Gemini for reading order emails, on staging

The owner agreed (December 26, 2026) to send the subject and body of order emails to Google's Gemini on Vertex AI, without
attachments or quoted mail, and to a first test limited to $0.15. Nothing below reads a real order. ADR-076 has the rules.

Run each block in Cloud Shell with the staging project selected. No copy of the repository is needed. Every model test,
including this first one, runs as the existing `gluons-staging-skills` job with its own arguments, under the worker's
identity, which can read the evidence bucket and record a result.

## 1. Switch Vertex on for the worker and record the price

Step 1 is a free check of whether us-central1 offers the model. If it doesn't, the block uses the global endpoint, where
Google may process the text outside the US. Note the `LOC=` line it prints.

```bash
P=gluons; R=us-central1; M=gemini-3.1-flash-lite; JOB=gluons-staging-skills
WORKER=$(gcloud run services describe gluons-staging-worker --project "$P" --region "$R" --format='value(spec.template.spec.serviceAccountName)')
# 1. Free check: does us-central1 offer the model? Counting tokens is not billed and sends only the word "hello".
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  -H 'Content-Type: application/json' -d '{"contents":[{"role":"user","parts":[{"text":"hello"}]}]}' \
  "https://$R-aiplatform.googleapis.com/v1/projects/$P/locations/$R/publishers/google/models/$M:countTokens")
if [ "$CODE" = 200 ]; then LOC=$R; IN=0.275; OUT=1.65; else LOC=global; IN=0.25; OUT=1.50; fi
echo "us-central1 answered $CODE, so Gemini will run in: $LOC"
# 2. Let the worker use Vertex AI. Nothing is charged until Gluons makes a call.
gcloud projects add-iam-policy-binding "$P" --member="serviceAccount:$WORKER" --role=roles/aiplatform.user --condition=None --quiet --format='value(etag)'
# 3. Record the model and its price. Gluons still won't use it until it passes the test.
gcloud run jobs execute "$JOB" --project "$P" --region "$R" --wait \
  --update-env-vars="GLUONS_GOOGLE_GENAI_PROJECT=$P,GLUONS_GOOGLE_GENAI_LOCATION=$LOC" \
  --args="model-register,--provider=google,--model=$M,--input-usd=$IN,--output-usd=$OUT,--price-source=https://cloud.google.com/model-garden/pricing,--data-region=$LOC"
gcloud logging read "resource.type=cloud_run_job AND resource.labels.job_name=$JOB" --project "$P" --freshness=15m --limit=3 --order=asc --format='value(textPayload,jsonPayload)'
echo "LOC=$LOC"
```

## 2. Price the first test, then run it

Upload the test file to Cloud Shell first (⋮ → Upload). Find the business id while signed in to staging, at
`/api/v1/organizations/current` on the web address. Set `LOC` to what block 1 printed. The first run only prices the test
and makes no call.

```bash
P=gluons; R=us-central1; M=gemini-3.1-flash-lite; JOB=gluons-staging-skills; LOC=us-central1
BUSINESS=PASTE_THE_ID_HERE
SUITE="gs://$P-gluons-staging-evidence/evidence/heldout/order-reading-tests.json"
gcloud storage cp order-reading-tests.json "$SUITE"
# Price only. No model call is made.
gcloud run jobs execute "$JOB" --project "$P" --region "$R" --wait \
  --update-env-vars="GLUONS_GOOGLE_GENAI_PROJECT=$P,GLUONS_GOOGLE_GENAI_LOCATION=$LOC" \
  --args="heldout,--suite=$SUITE,--business=$BUSINESS,--provider=google,--model=$M"
gcloud logging read "resource.type=cloud_run_job AND resource.labels.job_name=$JOB" --project "$P" --freshness=15m --limit=40 --order=asc --format='value(textPayload,jsonPayload)'
```

If the price shown under `most_it_can_cost_usd` is $0.15 or less, run the same `gcloud run jobs execute` line with
`,--budget-usd=0.15,--yes` added to the end of `--args`. The run refuses any limit above `GLUONS_EVALUATION_MAX_USD`
($0.15 unless changed), refuses before sending anything if the worst case is higher than the limit, and charges the
business's own monthly budget, which needs room for it. It records a pass or fail only if every case was answered.

## 3. Use it for orders

Only after a recorded pass: set `enable_vertex_ai = true` (and `vertex_ai_location = "global"` if block 1 chose it) in
staging's Terraform variables and apply, so the worker service gets `GLUONS_GOOGLE_GENAI_PROJECT`. Until then the product
never calls the model. An automation can still keep it out with `read_with_model: false`.
