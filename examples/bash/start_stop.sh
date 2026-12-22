#!/usr/bin/env bash
# Start a profile without a window, print its state and stop it.
set -euo pipefail

PROFILE=http://127.0.0.1:8188/api/profiles/shop-1
TOKEN="X-Token: ${ANTIDETECT_TOKEN:-}"

curl -sS --fail-with-body -X POST -H "$TOKEN" "$PROFILE/start?headless=true"
echo
curl -sS --fail-with-body -X POST -H "$TOKEN" "$PROFILE/stop"
