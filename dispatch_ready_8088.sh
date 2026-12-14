#!/usr/bin/env bash
set -euo pipefail

API_BASE="${CAMPAIGN_API_BASE:-http://127.0.0.1:8088}"
ADMIN_KEY="${CAMPAIGN_ADMIN_KEY:-change-me-admin-key}"
WACL_CONFIG="${WACL_CONFIG:-$HOME/imperial_network/.wacli_imperial}"

ITEMS_JSON=$(curl -sf "${API_BASE}/campaigns?status=READY_FOR_PUBLISH")
COUNT=$(printf '%s' "$ITEMS_JSON" | jq -r '.count // 0')

if [ "$COUNT" -eq 0 ]; then
  echo "No READY_FOR_PUBLISH campaigns."
  exit 0
fi

printf '%s' "$ITEMS_JSON" | jq -c '.campaigns[]' | while IFS= read -r row; do
  ID=$(printf '%s' "$row" | jq -r '.id')
  TITLE=$(printf '%s' "$row" | jq -r '.title')
  CHANNEL=$(printf '%s' "$row" | jq -r '.channel')
  PAYLOAD=$(printf '%s' "$row" | jq -r '.payload')

  if [ "$CHANNEL" = "whatsapp" ] && [ -n "${WACLI_TARGET:-}" ] && command -v wacli >/dev/null 2>&1; then
    wacli --config "$WACL_CONFIG" send text --to "$WACLI_TARGET" --message "[$TITLE] $PAYLOAD" >/dev/null 2>&1 || true
  fi

  curl -sf -X POST "${API_BASE}/campaigns/${ID}/publish" \
    -H "Content-Type: application/json" \
    -H "X-Admin-Key: ${ADMIN_KEY}" \
    -d '{"note":"Published by dispatch_ready_8088.sh"}' >/dev/null

  echo "Published campaign #${ID} (${TITLE})"
done
