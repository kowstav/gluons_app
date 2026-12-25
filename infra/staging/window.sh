#!/usr/bin/env bash
# Open or close a staging test window from Cloud Shell. It starts or stops only the existing
# staging database; it creates nothing and keeps the recurring worker schedule paused.
#
#   bash infra/staging/window.sh status
#   bash infra/staging/window.sh start    # about $0.04 an hour, $0.90 a day, while the database runs
#   bash infra/staging/window.sh stop
#
# Costs are list prices for the db-g1-small staging database in us-central1 (compute and SSD).
# Cloud Run scales to zero and its free tier covers rehearsal traffic. Stored data and backups
# keep costing a few cents a day while the database is stopped.
set -euo pipefail
PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-us-central1}"
INSTANCE="${INSTANCE:-gluons-staging-postgres}"
SCHEDULE="${SCHEDULE:-gluons-staging-worker-wake}"
if [ -z "$PROJECT" ]; then echo "Set the staging project first: gcloud config set project YOUR_PROJECT_ID"; exit 1; fi

policy() { gcloud sql instances describe "$INSTANCE" --project "$PROJECT" --format='value(settings.activationPolicy)'; }
state() { gcloud sql instances describe "$INSTANCE" --project "$PROJECT" --format='value(state)'; }
schedule_state() { gcloud scheduler jobs describe "$SCHEDULE" --project "$PROJECT" --location "$REGION" --format='value(state)' 2>/dev/null || echo "none"; }

case "${1:-status}" in
  status)
    echo "Project ${PROJECT}: database ${INSTANCE} is $(policy) and $(state) (ALWAYS and RUNNABLE mean ready), worker schedule is $(schedule_state)."
    ;;
  start)
    echo "Starting ${INSTANCE} in ${PROJECT}. It costs about \$0.04 an hour until you run: bash infra/staging/window.sh stop"
    read -r -p "Type yes to start the database: " ANSWER
    if [ "$ANSWER" != "yes" ]; then echo "Nothing changed."; exit 0; fi
    gcloud sql instances patch "$INSTANCE" --project "$PROJECT" --activation-policy ALWAYS --quiet
    # The policy changes at once; the instance can take a few more minutes to accept connections.
    for _ in $(seq 1 40); do [ "$(state)" = "RUNNABLE" ] && break; echo "Waiting for the database to finish starting..."; sleep 15; done
    echo "Database ${INSTANCE} is $(policy) and $(state). Deploy only once it says RUNNABLE. The worker schedule stays $(schedule_state)."
    ;;
  stop)
    if [ "$(schedule_state)" = "ENABLED" ]; then
      gcloud scheduler jobs pause "$SCHEDULE" --project "$PROJECT" --location "$REGION" --quiet
    fi
    gcloud sql instances patch "$INSTANCE" --project "$PROJECT" --activation-policy NEVER --quiet
    echo "Database ${INSTANCE} is $(policy) (NEVER means stopped). Worker schedule: $(schedule_state)."
    ;;
  *)
    echo "Use: bash infra/staging/window.sh status|start|stop"; exit 1
    ;;
esac
