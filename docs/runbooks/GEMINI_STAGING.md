# Gemini for reading order emails, on staging

The owner agreed (December 26, 2026) to send the subject and body of order emails to Google's Gemini on Vertex AI, without
attachments or quoted mail, and to a first test limited to $0.15. ADR-076 has the rules.

## Run the first test

One block in Cloud Shell, with no copy of the repository. Before pasting it:

1. Upload `order-email-reading.json` to Cloud Shell (⋮ → Upload). It never goes into the repository. The block moves it into
   the private evidence bucket and deletes the Cloud Shell copy.
2. The block finds the business from your Cloud Shell sign-in address, which must be the address you sign in to Gluons
   staging with and own exactly one business there. If it differs, run `export GLUONS_EMAIL=you@example.com` first.

The block then:

- checks for free whether us-central1 offers the model. Only a "not found" answer (404) moves it to the global endpoint,
  where Google may process the text outside the US; any other error stops before anything changes;
- lets the worker use Vertex AI;
- records the model with its sourced price;
- runs every case once with a $0.15 limit. Before any call it stops with a plain message if the business's monthly budget
  has no room for the worst case, or if the worst case is above the limit,
  and no run may be given more than `GLUONS_EVALUATION_MAX_USD` ($0.15 unless raised). It charges the business's own
  monthly budget, and records a pass or fail only if every case was answered.

Both steps run as the existing `gluons-staging-skills` job with their own arguments, under the worker's identity, which can
read the evidence bucket and record a result. The test step always ends its job as succeeded, so Cloud Run never retries,
and pays for, a finished run. What it prints holds no case text.

```bash
gemini_test() {
  local P=gluons R=us-central1 M=gemini-3.1-flash-lite JOB=gluons-staging-skills FILE=order-email-reading.json
  local EMAIL="${GLUONS_EMAIL:-$(gcloud config get-value account 2>/dev/null)}"  # Your Gluons sign-in address, if it differs
  if [ ! -f "$FILE" ]; then echo "Upload $FILE to Cloud Shell first (the ⋮ menu, then Upload). Nothing changed."; return 1; fi
  local WORKER CODE LOC IN OUT EXEC SUITE="gs://$P-gluons-staging-evidence/evidence/heldout/$FILE"
  WORKER=$(gcloud run services describe gluons-staging-worker --project "$P" --region "$R" --format='value(spec.template.spec.serviceAccountName)')
  # 1. Free check: does us-central1 offer the model? Counting tokens is not billed and sends only the word "hello".
  CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $(gcloud auth print-access-token)" \
    -H 'Content-Type: application/json' -d '{"contents":[{"role":"user","parts":[{"text":"hello"}]}]}' \
    "https://$R-aiplatform.googleapis.com/v1/projects/$P/locations/$R/publishers/google/models/$M:countTokens")
  # Only "not offered here" (404) moves the text to the global endpoint. Any other answer stops before anything changes.
  case "$CODE" in
    200) LOC=$R; IN=0.275; OUT=1.65 ;;
    404) LOC=global; IN=0.25; OUT=1.50 ;;
    *) echo "us-central1 answered $CODE, not 200 or 404, so nothing changed. Try again later, or send that number."; return 1 ;;
  esac
  echo "Gemini runs in: $LOC (us-central1 answered $CODE)"
  # 2. Let the worker use Vertex AI. Nothing is charged until a call is made.
  gcloud projects add-iam-policy-binding "$P" --member="serviceAccount:$WORKER" --role=roles/aiplatform.user --condition=None --quiet >/dev/null || return 1
  # 3. Move the test file into the private evidence bucket, and off Cloud Shell.
  gcloud storage cp "$FILE" "$SUITE" --quiet && rm -f "$FILE" || return 1
  # 4. Record the price. 5. Run the cases with a $0.15 limit. Before any call, the test stops with a plain message if the
  #    business's monthly budget has no room, or if the worst case is above the limit. Nothing printed holds case text.
  local ENV="GLUONS_GOOGLE_GENAI_PROJECT=$P,GLUONS_GOOGLE_GENAI_LOCATION=$LOC"
  for ARGS in "model-register,--provider=google,--model=$M,--input-usd=$IN,--output-usd=$OUT,--price-source=https://cloud.google.com/model-garden/pricing,--data-region=$LOC" \
              "heldout,--suite=$SUITE,--owner-email=$EMAIL,--provider=google,--model=$M,--budget-usd=0.15,--yes"; do
    EXEC=$(gcloud run jobs execute "$JOB" --project "$P" --region "$R" --wait --update-env-vars="$ENV" --args="$ARGS" --format='value(metadata.name)')
    sleep 20  # Logs arrive a little after the job ends.
    gcloud logging read "resource.type=cloud_run_job AND labels.\"run.googleapis.com/execution_name\"=$EXEC AND jsonPayload:*" \
      --project "$P" --freshness=1h --format=json | python3 -c '
import json, sys
for entry in json.load(sys.stdin):
    line = entry["jsonPayload"]
    if "error" in line: print("Stopped:", line["message"])
    elif "score" in line: print(("PASSED" if line["passed"] else "DID NOT PASS"), "score", line["score"], "of", line["minimum_score"], "needed,",
                                "spent $" + line["spent_usd"] + ",", "recorded" if line["recorded"] else "not recorded"); print(json.dumps(line))
    elif "model_id" in line: print("Price recorded for", line["model_id"])'
  done
}
gemini_test
```

### What it prints

The model step prints `{"id": ..., "provider": "google", "model_id": "gemini-3.1-flash-lite", "new": true, ...}`. The test
prints one line:

```json
{"purpose": "order_email_reading", "provider": "google", "model_id": "gemini-3.1-flash-lite", "score": "0.9556",
 "minimum_score": "0.9", "passed": true, "critical_misses": [], "missed_by_kind": {"ordinary": 1, "ambiguous": 1, "hard_negative": 0},
 "spent_usd": "0.0412", "mean_latency_ms": 1830, "recorded": true, "evidence": "held-out cases against the real provider",
 "earlier_runs_of_this_suite": 0}
```

The figures above only show the shape. A refusal or a stop prints `{"error": "...", "message": "...", "details": {...}}`, which
names at most a case id.

## Use it for orders

Only after a recorded pass: set `enable_vertex_ai = true` (and `vertex_ai_location = "global"` if the block chose it) in
staging's Terraform variables and apply, so the worker service gets `GLUONS_GOOGLE_GENAI_PROJECT`. Until then the product
never calls the model. An automation can still keep it out with `read_with_model: false`.
