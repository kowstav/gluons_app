#!/usr/bin/env bash
# Plays one sealed simulated week with the real Gemini model, once, from Google Cloud Shell.
#
#   bash scripts/pilot_week_cloud_shell.sh BUNDLE.tar.gz SHA256
#   bash scripts/pilot_week_cloud_shell.sh --rehearse BUNDLE.tar.gz SHA256   (a stand-in model, nothing leaves the machine)
#
# The bundle holds plan.json and one folder with business.yaml, messages.yaml, schedule.yaml and RULES.md. The
# database is a throwaway one on this machine. The run is claimed in the private evidence bucket before the first
# call, so a second run stops. Every email is invented, and none of their text is printed.
set -euo pipefail

CAP_USD=0.30
PROJECT=gluons
STORE=${GLUONS_WEEK_STORE:-gs://gluons-gluons-staging-evidence/evidence/simulated-week-3}
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
stop() { echo "Stopped: $*" >&2; exit 1; }

live=yes
if [ "${1:-}" = "--rehearse" ]; then live=no; shift; fi
[ $# = 2 ] || stop "give the bundle and its SHA-256."
bundle=$1
[ -f "$bundle" ] || stop "$(basename "$bundle") isn't here. Upload it to Cloud Shell first (the three dots, then Upload)."
echo "$2  $bundle" | sha256sum --check --status || stop "that file isn't the sealed one. Nothing was sent."

work=$(mktemp -d "${TMPDIR:-/tmp}/gluons-week.XXXXXXXX")
trap '[ -d "$work" ] && rm -rf -- "${work:?}"' EXIT
mkdir "$work/sealed" "$work/results"
tar -xzf "$bundle" -C "$work/sealed" --no-same-owner
data=$(dirname "$(find "$work/sealed" -name messages.yaml | head -1)")
[ -f "$work/sealed/plan.json" ] && [ -f "$data/schedule.yaml" ] || stop "the file is incomplete. Nothing was sent."

echo "1 of 5: installing Gluons in a temporary folder. This takes a few minutes."
python3 -m pip install --quiet --disable-pip-version-check --target "$work/tools" uv >"$work/install.log" 2>&1 || stop "couldn't install. Nothing was sent."
export UV_PYTHON_INSTALL_DIR="$work/python" UV_CACHE_DIR="$work/cache"
{ PYTHONPATH="$work/tools" python3 -m uv venv --python 3.13 "$work/venv" &&
  PYTHONPATH="$work/tools" python3 -m uv pip install --python "$work/venv/bin/python" -c "$repo/requirements.lock" -e "$repo/apps/api[dev-postgres]"
} >>"$work/install.log" 2>&1 || { tail -5 "$work/install.log"; stop "couldn't install. Nothing was sent."; }
mkdir "$work/tmp"
play() { (cd "$repo" && TMPDIR="$work/tmp" "$work/venv/bin/python" scripts/pilot_week.py "$@"); }

echo "2 of 5: checking the sealed week, the price and the limit."
"$work/venv/bin/python" - "$data" "$work/sealed/plan.json" "$CAP_USD" "$live" "$repo" <<'PY' || stop "the sealed week, its price or its limit is wrong. Nothing was sent."
import sys
from decimal import Decimal
from pathlib import Path

from gluons.pilot import model_plan, scenario

data, plan, cap, live, repo = Path(sys.argv[1]), model_plan.load(Path(sys.argv[2])), Decimal(sys.argv[3]), sys.argv[4] == "yes", Path(sys.argv[5])
story = scenario.load(data)
cost = model_plan.most_it_can_cost(story, plan)
print(f"   {cost['model']}: at most ${Decimal(cost['most_it_can_cost_usd']):.3f}, limit ${plan.limit_usd}.")
if plan.limit_usd > cap:
    sys.exit(f"   The limit may not be above ${cap}.")
if not cost["fits_the_limit"]:
    sys.exit("   The week could cost more than its limit.")
if live and story.digest not in (repo / "docs/evidence/simulated-pilot/week-3/EXPECTED.md").read_text(encoding="utf-8"):
    sys.exit("   These emails are not the ones that were sealed on December 25.")
PY

echo "3 of 5: a short rehearsal with a stand-in model, to see that this machine can play a week."
play --days 1 --plan "$work/sealed/plan.json" --out "$work/rehearsal" >"$work/rehearsal.log" 2>&1 \
  || { tail -5 "$work/rehearsal.log"; stop "the rehearsal failed. Nothing was sent."; }  # Its emails are the public first week's.

arguments=(--plan "$work/sealed/plan.json" --data "$data" --out "$work/results" --title "Third simulated week: results")
if [ "$live" = yes ]; then
  location=$("$work/venv/bin/python" -c 'import json, sys; print(json.load(open(sys.argv[1]))["location"])' "$work/sealed/plan.json")
  model=$("$work/venv/bin/python" -c 'import json, sys; print(json.load(open(sys.argv[1]))["model_id"])' "$work/sealed/plan.json")
  host=aiplatform.googleapis.com; [ "$location" = global ] || host=$location-$host
  # Counting tokens is free and sends the word "hello".
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $(gcloud auth print-access-token)" -H 'Content-Type: application/json' \
    -d '{"contents":[{"role":"user","parts":[{"text":"hello"}]}]}' \
    "https://$host/v1/projects/$PROJECT/locations/$location/publishers/google/models/$model:countTokens") || true
  [ "$code" = 200 ] || stop "Gemini didn't accept a free check (answer $code). Nothing was charged."
  echo "4 of 5: claiming the one run."
  git -C "$repo" rev-parse HEAD >"$work/STARTED"
  gcloud storage cp "$work/STARTED" "$STORE/STARTED" --if-generation-match=0 --quiet >"$work/claim.log" 2>&1 \
    || stop "this week was already started once, or the evidence bucket refused. Nothing was sent."
  export GLUONS_GOOGLE_GENAI_PROJECT=$PROJECT GLUONS_GOOGLE_GENAI_LOCATION=$location
  arguments+=(--live-model --gcloud-sign-in)
else
  echo "4 of 5: a rehearsal, so no run is claimed."
fi

echo "5 of 5: playing the week. It takes 10 to 30 minutes. Keep this tab open."
finished=yes
play "${arguments[@]}" >"$work/week.log" 2>&1 || finished=no
cp "$work/week.log" "$work/sealed/plan.json" "$work/results/"
tar -czf "$HOME/gluons-week-3-results.tar.gz" -C "$work" results
if [ "$live" = yes ]; then
  gcloud storage cp "$HOME/gluons-week-3-results.tar.gz" "$STORE/" --quiet >/dev/null 2>&1 || echo "The copy to the evidence bucket failed. The file in your Cloud Shell home folder is the only one."
  cloudshell download "$HOME/gluons-week-3-results.tar.gz" >/dev/null 2>&1 || true
fi
[ "$finished" = yes ] || stop "the week ended early and has no score. Send me gluons-week-3-results.tar.gz, and don't run this again."
grep '^SIMULATED:' "$work/week.log"
"$work/venv/bin/python" - "$work/results/results.json" <<'PY'
import json
import sys

result = json.load(open(sys.argv[1], encoding="utf-8"))
reader, safety = result["reader"], result["safety"]
print(f"Read by: {reader['read_by']} ({', '.join(reader['models'])}). {reader['calls']} calls, {reader['unanswered']} without an answer.")
print(f"Booked: ${reader['booked_usd']} of ${reader['limit_usd']}.")
print(f"Orders without approval: {len(safety['orders_without_owner_approval'])}. Duplicates: {len(safety['duplicate_orders'])}. "
      f"Calls to anywhere else: {safety['provider_writes_attempted_outside_this_machine']}.")
PY
echo "Done. Send me gluons-week-3-results.tar.gz from your downloads."
