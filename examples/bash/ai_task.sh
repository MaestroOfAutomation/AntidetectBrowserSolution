#!/usr/bin/env bash
# Give a task to the AI of the app and print the run with its result.
set -euo pipefail

API=http://127.0.0.1:8188/api
TOKEN="X-Token: ${ANTIDETECT_TOKEN:-}"
TASK='{
  "prompt": "Open https://example.com and tell the {part} of the page",
  "profiles": ["shop-1"],
  "values": {"part": "title"}
}'

# A refusal says what to do: {"detail":"Choose an AI first, …","code":"task_not_ready"}.
RUNS=$(curl -sS --fail-with-body -X POST -H "$TOKEN" -H 'content-type: application/json' -d "$TASK" "$API/runs") \
  || { echo "$RUNS"; exit 1; }
RUN_ID=$(sed -n 's/^\[{"run_id":"\([0-9a-f]*\)".*/\1/p' <<< "$RUNS")
# Answers when the run has ended or asks something: see "status", "result" and "question".
curl -sS --fail-with-body -H "$TOKEN" "$API/runs/${RUN_ID}/wait?timeout_s=600"
