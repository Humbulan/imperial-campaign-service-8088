import hashlib
import hmac
import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

DB_PATH = os.getenv(
    "CAMPAIGN_DB_PATH",
    os.path.expanduser("~/imperial_network/campaigns_8088.db"),
)
WEBHOOK_SECRET = os.getenv("WEBHOOK_HMAC_SECRET", "change-me-webhook-secret")
ADMIN_KEY = os.getenv("CAMPAIGN_ADMIN_KEY", "change-me-admin-key")

app = FastAPI(title="Imperial Campaign Queue Service", version="1.1.0")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                channel TEXT NOT NULL,
                payload TEXT NOT NULL,
                source_url TEXT,
                status TEXT NOT NULL DEFAULT 'PENDING_APPROVAL',
                reviewer_note TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS webhook_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                raw_body TEXT NOT NULL,
                received_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


@app.on_event("startup")
def on_startup() -> None:
    init_db()


class CampaignCreate(BaseModel):
    title: str = Field(..., min_length=1)
    channel: str = Field(default="whatsapp", min_length=1)
    payload: str = Field(..., min_length=1)
    source_url: Optional[str] = None


class ApprovalAction(BaseModel):
    note: Optional[str] = None


def require_admin(x_admin_key: Optional[str]) -> None:
    if not x_admin_key or not hmac.compare_digest(x_admin_key, ADMIN_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Admin-Key")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "bind": "0.0.0.0:8088", "db": DB_PATH}


@app.post("/campaigns", status_code=201)
def create_campaign(item: CampaignCreate) -> dict:
    now = utc_now()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO campaigns (title, channel, payload, source_url, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'PENDING_APPROVAL', ?, ?)
            """,
            (item.title, item.channel, item.payload, item.source_url, now, now),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return dict(row)


@app.get("/campaigns")
def list_campaigns(status: Optional[str] = None) -> dict:
    with get_conn() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM campaigns WHERE status = ? ORDER BY id ASC",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM campaigns ORDER BY id DESC"
            ).fetchall()
    return {"count": len(rows), "campaigns": [dict(r) for r in rows]}


@app.post("/campaigns/{campaign_id}/approve")
def approve_campaign(
    campaign_id: int,
    body: ApprovalAction,
    x_admin_key: Optional[str] = Header(default=None),
) -> dict:
    require_admin(x_admin_key)
    now = utc_now()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Campaign not found")
        conn.execute(
            """
            UPDATE campaigns
            SET status = 'READY_FOR_PUBLISH', reviewer_note = ?, updated_at = ?
            WHERE id = ?
            """,
            (body.note, now, campaign_id),
        )
        conn.commit()
        updated = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
    return dict(updated)


@app.post("/campaigns/{campaign_id}/reject")
def reject_campaign(
    campaign_id: int,
    body: ApprovalAction,
    x_admin_key: Optional[str] = Header(default=None),
) -> dict:
    require_admin(x_admin_key)
    now = utc_now()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Campaign not found")
        conn.execute(
            """
            UPDATE campaigns
            SET status = 'REJECTED', reviewer_note = ?, updated_at = ?
            WHERE id = ?
            """,
            (body.note, now, campaign_id),
        )
        conn.commit()
        updated = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
    return dict(updated)


@app.post("/campaigns/{campaign_id}/publish")
def publish_campaign(
    campaign_id: int,
    body: ApprovalAction,
    x_admin_key: Optional[str] = Header(default=None),
) -> dict:
    require_admin(x_admin_key)
    now = utc_now()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Campaign not found")
        note = body.note or existing["reviewer_note"] or "Published via queue worker"
        conn.execute(
            """
            UPDATE campaigns
            SET status = 'PUBLISHED', reviewer_note = ?, updated_at = ?
            WHERE id = ?
            """,
            (note, now, campaign_id),
        )
        conn.commit()
        updated = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
    return dict(updated)


@app.post("/webhook/events")
async def receive_webhook(
    request: Request,
    x_signature_sha256: Optional[str] = Header(default=None),
) -> dict:
    raw_bytes = await request.body()
    expected_sig = hmac.new(
        WEBHOOK_SECRET.encode("utf-8"),
        raw_bytes,
        hashlib.sha256,
    ).hexdigest()

    provided_sig = (x_signature_sha256 or "").removeprefix("sha256=").strip()
    if not provided_sig or not hmac.compare_digest(provided_sig, expected_sig):
        raise HTTPException(status_code=401, detail="Invalid HMAC signature")

    raw_text = raw_bytes.decode("utf-8", errors="replace")
    parsed = None
    try:
        parsed = json.loads(raw_text)
        event_type = str(parsed.get("event", "generic.event"))
    except Exception:
        event_type = "raw.event"

    now = utc_now()
    created_campaign_id = None

    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO webhook_events (event_type, raw_body, received_at)
            VALUES (?, ?, ?)
            """,
            (event_type, raw_text, now),
        )
        event_id = cur.lastrowid

        if isinstance(parsed, dict) and parsed.get("enqueue_campaign") is True:
            title = str(parsed.get("title") or f"Webhook: {event_type}")
            channel = str(parsed.get("channel") or "whatsapp")
            payload_str = str(parsed.get("payload") or raw_text)
            source_url = parsed.get("source_url")
            camp_cur = conn.execute(
                """
                INSERT INTO campaigns (title, channel, payload, source_url, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'PENDING_APPROVAL', ?, ?)
                """,
                (title, channel, payload_str, source_url, now, now),
            )
            created_campaign_id = camp_cur.lastrowid

        conn.commit()

    return {
        "status": "verified",
        "event_id": event_id,
        "event_type": event_type,
        "created_campaign_id": created_campaign_id,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "campaign_service_8088:app",
        host="0.0.0.0",
        port=8088,
        reload=False,
    )
