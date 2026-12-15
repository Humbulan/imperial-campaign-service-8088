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


# ===== Web UI: approve/reject from phone browser =====
from fastapi.responses import HTMLResponse, RedirectResponse
import html as _html
import urllib.request as _uu_req
import urllib.error as _uu_err

_UI_CSS = """
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 14px; background: #f0f2f5; color: #111; -webkit-text-size-adjust: 100%; }
h1 { font-size: 1.4em; margin: 0 0 14px; }
h2 { font-size: 1.05em; margin: 0 0 6px; }
.section { margin-bottom: 22px; }
.section-title { font-size: 0.75em; font-weight: 700; color: #666; text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 8px; }
.card { background: #fff; border-radius: 10px; padding: 14px; margin-bottom: 10px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }
.meta { font-size: 0.8em; color: #666; margin-bottom: 8px; }
.payload { background: #f6f8fa; border-radius: 6px; padding: 10px; font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 0.82em; white-space: pre-wrap; word-break: break-word; max-height: 340px; overflow-y: auto; }
.actions { display: flex; gap: 8px; margin-top: 12px; }
.actions a { flex: 1; padding: 13px; text-align: center; text-decoration: none; border-radius: 8px; font-weight: 600; font-size: 0.95em; }
.approve { background: #16a34a; color: #fff; }
.reject { background: #dc2626; color: #fff; }
.empty { color: #888; text-align: center; padding: 24px; background: #fff; border-radius: 8px; }
.pill { display: inline-block; padding: 2px 7px; border-radius: 4px; font-size: 0.72em; font-weight: 700; }
.pill-pub { background: #dcfce7; color: #166534; }
.pill-rej { background: #fee2e2; color: #991b1b; }
.pill-ready { background: #fef3c7; color: #92400e; }
a.back { display: inline-block; margin-bottom: 12px; color: #2563eb; text-decoration: none; }
"""

def _esc(v):
    return _html.escape(str(v) if v is not None else "", quote=True)

def _ui_render(pending, ready, recent):
    out = [
        "<!DOCTYPE html>",
        "<html><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>Campaign Approval</title>",
        f"<style>{_UI_CSS}</style></head><body>",
        "<h1>Campaign Queue</h1>",
    ]
    out.append("<div class='section'><div class='section-title'>Pending approval</div>")
    if pending:
        for row in pending:
            src = ""
            if row["source_url"]:
                src = f"<div class='meta'>Source: <a href='{_esc(row['source_url'])}'>{_esc(row['source_url'])}</a></div>"
            out.append(
                f"<div class='card'>"
                f"<h2>#{row['id']} — {_esc(row['title'])}</h2>"
                f"<div class='meta'>Created {_esc(row['created_at'])}</div>"
                f"{src}"
                f"<div class='payload'>{_esc(row['payload'])}</div>"
                f"<div class='actions'>"
                f"<a class='approve' href='/ui/approve/{row['id']}'>Approve</a>"
                f"<a class='reject' href='/ui/reject/{row['id']}'>Reject</a>"
                f"</div></div>"
            )
    else:
        out.append("<div class='empty'>No campaigns waiting for approval.</div>")
    out.append("</div>")

    if ready:
        out.append("<div class='section'><div class='section-title'>Ready for publish (dispatcher pending)</div>")
        for row in ready:
            out.append(
                f"<div class='card'>"
                f"<h2>#{row['id']} — {_esc(row['title'])}</h2>"
                f"<div class='meta'><span class='pill pill-ready'>READY_FOR_PUBLISH</span> · {_esc(row['updated_at'])}</div>"
                f"</div>"
            )
        out.append("</div>")

    if recent:
        out.append("<div class='section'><div class='section-title'>Recent</div>")
        for row in recent:
            cls = "pill-pub" if row["status"] == "PUBLISHED" else "pill-rej"
            out.append(
                f"<div class='card'>"
                f"<h2>#{row['id']} — {_esc(row['title'])}</h2>"
                f"<div class='meta'><span class='pill {cls}'>{row['status']}</span> · {_esc(row['updated_at'])}</div>"
                f"</div>"
            )
        out.append("</div>")

    out.append("</body></html>")
    return "\n".join(out)

@app.get("/ui", response_class=HTMLResponse)
def ui_list():
    conn = get_conn()
    try:
        pending = conn.execute(
            "SELECT id, title, payload, source_url, created_at FROM campaigns "
            "WHERE status='PENDING_APPROVAL' ORDER BY created_at DESC"
        ).fetchall()
        ready = conn.execute(
            "SELECT id, title, updated_at FROM campaigns "
            "WHERE status='READY_FOR_PUBLISH' ORDER BY updated_at DESC LIMIT 5"
        ).fetchall()
        recent = conn.execute(
            "SELECT id, title, status, updated_at FROM campaigns "
            "WHERE status IN ('PUBLISHED','REJECTED') ORDER BY updated_at DESC LIMIT 5"
        ).fetchall()
    finally:
        conn.close()
    return HTMLResponse(_ui_render(pending, ready, recent))

def _ui_call(campaign_id, action, note):
    key = ADMIN_KEY
    if not key:
        return 500, "ADMIN_KEY not set"
    url = f"http://127.0.0.1:8088/campaigns/{campaign_id}/{action}"
    body = json.dumps({"note": note}).encode()
    req = _uu_req.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Admin-Key", key)
    try:
        with _uu_req.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except _uu_err.HTTPError as e:
        return e.code, e.read().decode()[:300]
    except Exception as e:
        return 500, str(e)

@app.get("/ui/approve/{campaign_id}", response_class=HTMLResponse)
def ui_approve(campaign_id: int):
    code, msg = _ui_call(campaign_id, "approve", "Approved via /ui")
    if code >= 400:
        return HTMLResponse(
            f"<a class='back' href='/ui'>&larr; back</a>"
            f"<h1>Error {code}</h1><p>{_esc(msg)}</p>",
            status_code=code,
        )
    return RedirectResponse(url="/ui", status_code=303)

@app.get("/ui/reject/{campaign_id}", response_class=HTMLResponse)
def ui_reject(campaign_id: int):
    code, msg = _ui_call(campaign_id, "reject", "Rejected via /ui")
    if code >= 400:
        return HTMLResponse(
            f"<a class='back' href='/ui'>&larr; back</a>"
            f"<h1>Error {code}</h1><p>{_esc(msg)}</p>",
            status_code=code,
        )
    return RedirectResponse(url="/ui", status_code=303)

# campaign_ui_installed
