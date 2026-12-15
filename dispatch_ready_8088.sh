#!/usr/bin/env bash
export PATH="/data/data/com.termux/files/home/go/bin:/data/data/com.termux/files/usr/bin:$PATH"
set -euo pipefail

API_BASE="${CAMPAIGN_API_BASE:-http://127.0.0.1:8088}"
: "${CAMPAIGN_ADMIN_KEY:?CAMPAIGN_ADMIN_KEY must be set}"
: "${WACLI_TARGET:?WACLI_TARGET must be set (recipient phone or JID)}"
ADMIN_KEY="$CAMPAIGN_ADMIN_KEY"
WACLI_STORE="${WACLI_STORE_DIR:-$HOME/.wacli_imperial}"

command -v wacli >/dev/null 2>&1 || { echo "wacli not found in PATH" >&2; exit 1; }
command -v jq    >/dev/null 2>&1 || { echo "jq not found in PATH" >&2; exit 1; }

ITEMS_JSON=$(curl -sf "${API_BASE}/campaigns?status=READY_FOR_PUBLISH") || {
  echo "Failed to fetch READY_FOR_PUBLISH campaigns from ${API_BASE}" >&2
  exit 1
}
COUNT=$(printf '%s' "$ITEMS_JSON" | jq -r '.count // 0')

if [ "$COUNT" -eq 0 ]; then
  echo "No READY_FOR_PUBLISH campaigns."
  exit 0
fi

FAILED=0
while IFS= read -r row; do
  ID=$(printf '%s' "$row" | jq -r '.id')
  TITLE=$(printf '%s' "$row" | jq -r '.title')
  CHANNEL=$(printf '%s' "$row" | jq -r '.channel')
  PAYLOAD=$(printf '%s' "$row" | jq -r '.payload')

  if [ "$CHANNEL" != "whatsapp" ]; then
    echo "Skip campaign #${ID} (channel=${CHANNEL} not supported)" >&2
    continue
  fi

  if ! wacli --store "$WACLI_STORE" send text --to "$WACLI_TARGET" --message "[$TITLE] $PAYLOAD"; then
    echo "FAILED send campaign #${ID} (${TITLE}) — leaving READY_FOR_PUBLISH for retry" >&2
    FAILED=$((FAILED+1))
    continue
  fi

  if ! curl -sf -X POST "${API_BASE}/campaigns/${ID}/publish" \
      -H "Content-Type: application/json" \
      -H "X-Admin-Key: ${ADMIN_KEY}" \
      -d '{"note":"Published by dispatch_ready_8088.sh"}'; then
    echo "WARN sent campaign #${ID} but failed to mark PUBLISHED — manual cleanup needed" >&2
    FAILED=$((FAILED+1))
    continue
  fi

  echo "Published campaign #${ID} (${TITLE})"
done < <(printf '%s' "$ITEMS_JSON" | jq -c '.campaigns[]')

if [ "$FAILED" -gt 0 ]; then
  echo "Dispatcher finished with ${FAILED} failure(s)" >&2
  exit 1
fi
