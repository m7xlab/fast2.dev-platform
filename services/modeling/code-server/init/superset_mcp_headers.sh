#!/bin/sh

printf 'grant_type=client_credentials&client_id=%s&client_secret=%s' "$SUPERSET_MCP_CLIENT_ID" "$SUPERSET_MCP_CLIENT_SECRET" \
  | curl -fsS -X POST "$SUPERSET_MCP_TOKEN_URL" -H 'Content-Type: application/x-www-form-urlencoded' --data-binary @- \
  | python3 -c 'import json,sys; print(json.dumps({"Authorization": "Bearer " + json.load(sys.stdin)["access_token"]}))'
