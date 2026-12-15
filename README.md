# imperial-campaign-service-8088

FastAPI service on port 8088 that queues outbound messages behind a
human-approval step. Nothing reaches WhatsApp until a reviewer approves.

## Why it exists

Other services in `Humbulan/*` generate alerts (tender briefings, dawn reports,
SADC alerts). This service is the **gatekeeper**: those services POST a campaign
here, it sits in `PENDING_APPROVAL`, a human approves, and only then does the
dispatcher send it via WhatsApp.

## Architecture

- **FastAPI** on `0.0.0.0:8088`
- **SQLite** at `campaigns_8088.db` (tables: `campaigns`, `webhook_events`)
- **Dispatcher**: `dispatch_ready_8088.sh` — polls `/campaigns?status=READY_FOR_PUBLISH`, sends via `wacli`, then calls `POST /campaigns/{id}/publish`
- **Supervisor**: `runsv campaign_8088`
- **Auth**: `X-Admin-Key` on write endpoints; HMAC on `POST /webhook/events`

## Status flow

    PENDING_APPROVAL  ──approve──▶  READY_FOR_PUBLISH  ──dispatcher──▶  PUBLISHED
                      ──reject───▶  REJECTED

## Endpoints

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET  | `/health` | none | health check |
| POST | `/campaigns` | — | create campaign (starts in `PENDING_APPROVAL`) |
| GET  | `/campaigns?status=...` | — | list campaigns |
| POST | `/campaigns/{id}/approve` | X-Admin-Key | `PENDING_APPROVAL` → `READY_FOR_PUBLISH` |
| POST | `/campaigns/{id}/reject` | X-Admin-Key | → `REJECTED` |
| POST | `/campaigns/{id}/publish` | X-Admin-Key | `READY_FOR_PUBLISH` → `PUBLISHED` |
| POST | `/webhook/events` | HMAC | inbound webhook log |

## Tables

**campaigns**: `id, title, channel, payload, source_url, status, reviewer_note, created_at, updated_at`

**webhook_events**: `id, event_type, raw_body, received_at`

## Environment

| var | default | purpose |
|-----|---------|---------|
| `CAMPAIGN_DB_PATH` | `~/imperial_network/campaigns_8088.db` | overridden by start script to `~/imperial-campaign-service-8088/campaigns_8088.db` |
| `CAMPAIGN_ADMIN_KEY` | `change-me-admin-key` | X-Admin-Key — **set in prod** |
| `WEBHOOK_HMAC_SECRET` | `change-me-webhook-secret` | HMAC — **set in prod** |
| `CAMPAIGN_API_BASE` | `http://127.0.0.1:8088` | dispatcher → API |
| `WACLI_TARGET` | *(unset)* | dispatcher recipient — **must be set** |
| `WACLI_CONFIG` | `~/imperial_network/.wacli_imperial` | wacli store |

## Known issues

- Default `CAMPAIGN_ADMIN_KEY` / `WEBHOOK_HMAC_SECRET` are weak placeholders — must be set via env before exposing
- Double-send risk: if wacli succeeds but `POST /campaigns/{id}/publish` fails, the campaign stays in `READY_FOR_PUBLISH` and will re-send on next dispatcher run — watch for `WARN sent … but failed to mark PUBLISHED` in logs
- Dispatcher sends to a single `WACLI_TARGET` — no per-campaign recipient field yet

## Roadmap

- [ ] Web UI for approve/reject
- [ ] Fix dispatcher (`--store`, require `WACLI_TARGET`, remove `|| true`)
- [ ] Multi-channel (email, SMS)
- [ ] Scheduled send
- [ ] Templates
- [ ] Retry + delivery analytics
- [ ] Integrate tender briefing via `POST /campaigns`
