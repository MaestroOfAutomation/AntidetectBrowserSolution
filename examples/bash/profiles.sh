#!/usr/bin/env bash
# Save two profiles with their proxies, list them, copy one and delete the copy.
set -euo pipefail

API=http://127.0.0.1:8188/api
HEADERS=(-H "X-Token: ${ANTIDETECT_TOKEN:-}" -H 'content-type: application/json')

call() {
  curl -sS --fail-with-body "${HEADERS[@]}" "$@"
  echo
}

# PUT creates a profile or changes the given fields of an old one, so the script can run again.
call -X PUT "$API/profiles/demo-1" -d '{"tags": ["demo"], "proxy": "socks5://user:pass@203.0.113.10:1080"}'
call -X PUT "$API/profiles/demo-2" -d '{"tags": ["demo"], "proxy": "203.0.113.11:8080:user:pass"}'
call "$API/profiles?tag=demo"
call "$API/proxies"

# The copy has the settings of demo-1, its own fingerprint and no cookies.
call -X POST "$API/profiles/demo-1/clone" -d '{"name": "demo-copy"}'
call -X DELETE "$API/profiles/demo-copy"
