"""Data Quality → Notifications: global webhook + email settings (admin only).

One configuration applies to every f2dq project. Endpoints:

* ``GET  /api/f2dq/notifications``       — current settings (webhook URL masked).
* ``PUT  /api/f2dq/notifications``       — save settings.
* ``POST /api/f2dq/notifications/test``  — send a test message on one channel.

All three require the administrator role (``require_admin``) on top of the
``/api/f2dq`` Data Quality group policy.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.f2dq_notifications import F2dqNotificationSettings
from app.security.keycloak import Principal, require_admin
from app.services.quality import notifications as svc

logger = logging.getLogger("control_plane.f2dq.notifications.api")

router = APIRouter(prefix="/api/f2dq/notifications", tags=["f2dq"])

EventType = Literal["anomaly", "schema_change", "test"]
Channel = Literal["webhook", "email"]

_EMAIL_RE = r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$"


class WebhookIn(BaseModel):
    enabled: bool = False
    url: Optional[str] = Field(default=None, max_length=2048)
    clear_url: bool = False
    events: list[EventType] = Field(default_factory=list)

    @field_validator("url")
    @classmethod
    def _url(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not (v.startswith("https://") or v.startswith("http://")):
            raise ValueError("webhook URL must start with http:// or https://")
        return v


class EmailIn(BaseModel):
    enabled: bool = False
    recipients: list[str] = Field(default_factory=list, max_length=50)
    events: list[EventType] = Field(default_factory=list)

    @field_validator("recipients")
    @classmethod
    def _recipients(cls, v: list[str]) -> list[str]:
        import re

        out: list[str] = []
        for r in v:
            r = r.strip()
            if not r:
                continue
            if not re.match(_EMAIL_RE, r):
                raise ValueError(f"invalid email address: {r}")
            if r not in out:
                out.append(r)
        return out


class SettingsIn(BaseModel):
    webhook: WebhookIn
    email: EmailIn


class TestIn(BaseModel):
    channel: Channel


def _smtp_view() -> dict:
    smtp = svc.smtp_settings()
    if smtp is None:
        return {"configured": False, "host": None, "sender": None}
    return {"configured": True, "host": smtp.host, "sender": smtp.sender}


def _serialize(row: Optional[F2dqNotificationSettings]) -> dict:
    url = svc.decrypt_secret(row.webhook_url_encrypted) if row else None
    updated_at: Optional[datetime] = row.updated_at if row else None
    return {
        "webhook": {
            "enabled": bool(row and row.webhook_enabled),
            "url_configured": bool(url),
            "url_masked": svc.mask_url(url),
            "events": list(row.webhook_events or []) if row else list(svc.EVENT_TYPES),
        },
        "email": {
            "enabled": bool(row and row.email_enabled),
            "recipients": list(row.email_recipients or []) if row else [],
            "events": list(row.email_events or []) if row else list(svc.EVENT_TYPES),
        },
        "smtp": _smtp_view(),
        "event_types": [{"key": k, "label": svc.EVENT_LABELS[k]} for k in svc.EVENT_TYPES],
        "updated_at": updated_at.isoformat() if updated_at else None,
        "updated_by": row.updated_by if row else None,
    }


@router.get("")
async def get_settings(
    _admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    row = await db.get(F2dqNotificationSettings, svc.SETTINGS_ROW_ID)
    return _serialize(row)


@router.put("")
async def put_settings(
    body: SettingsIn,
    admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    row = await db.get(F2dqNotificationSettings, svc.SETTINGS_ROW_ID)
    if row is None:
        row = F2dqNotificationSettings(id=svc.SETTINGS_ROW_ID)
        row.webhook_url_encrypted = None
    if body.webhook.clear_url:
        row.webhook_url_encrypted = None
    elif body.webhook.url:
        row.webhook_url_encrypted = svc.encrypt_secret(body.webhook.url)
    if body.webhook.enabled and not row.webhook_url_encrypted:
        raise HTTPException(status_code=422, detail="webhook URL is required to enable the webhook channel")
    if body.email.enabled and not body.email.recipients:
        raise HTTPException(status_code=422, detail="at least one recipient is required to enable email")
    row.webhook_enabled = body.webhook.enabled
    row.webhook_events = sorted(set(body.webhook.events), key=svc.EVENT_TYPES.index)
    row.email_enabled = body.email.enabled
    row.email_recipients = body.email.recipients
    row.email_events = sorted(set(body.email.events), key=svc.EVENT_TYPES.index)
    row.updated_by = admin.username
    db.add(row)
    await db.commit()
    logger.info("f2dq notification settings updated by %s", admin.username)
    return _serialize(row)


@router.post("/test")
async def send_test(
    body: TestIn,
    _admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    row = await db.get(F2dqNotificationSettings, svc.SETTINGS_ROW_ID)
    sample = [
        {
            "type": "anomaly",
            "model": "example_schema.example_table",
            "message": "row_count is 42% below the expected value (test notification)",
            "value": None,
            "time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        }
    ]
    try:
        if body.channel == "webhook":
            url = svc.decrypt_secret(row.webhook_url_encrypted) if row else None
            if not url:
                raise HTTPException(status_code=400, detail="save a webhook URL first")
            payload = svc.build_webhook_payload("example_project", sample, test=True)
            await asyncio.to_thread(svc.send_webhook, url, payload)
        else:
            smtp = svc.smtp_settings()
            if smtp is None:
                raise HTTPException(status_code=400, detail="SMTP is not configured for the control plane")
            recipients = list(row.email_recipients or []) if row else []
            if not recipients:
                raise HTTPException(status_code=400, detail="save at least one recipient first")
            subject, html_body = svc.build_email("example_project", sample, test=True)
            await asyncio.to_thread(svc.send_email, recipients, subject, html_body, smtp)
    except svc.DeliveryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return {"ok": True, "channel": body.channel}
