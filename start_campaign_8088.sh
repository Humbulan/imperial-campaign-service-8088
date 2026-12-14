#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
export CAMPAIGN_DB_PATH="$HOME/imperial-campaign-service-8088/campaigns_8088.db"
cd "$HOME/imperial-campaign-service-8088"
exec uvicorn campaign_service_8088:app --host 0.0.0.0 --port 8088
