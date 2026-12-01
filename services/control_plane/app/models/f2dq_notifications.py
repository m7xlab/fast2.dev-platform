"""Data Quality (f2dq) notification settings + sent-alert ledger.

``f2dq_notification_settings`` is a single-row table (``id = 1``): one
global configuration that applies to every f2dq project. The webhook URL
is stored Fernet-encrypted and is never returned to the SPA in full.

``f2dq_sent_alerts`` records every alert already delivered per channel so
the same alert is not sent again on the next regeneration / CI sync.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class F2dqNotificationSettings(Base):
    __tablename__ = "f2dq_notification_settings"
    __table_args__ = {"schema": SCHEMA_NAME}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    webhook_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    webhook_url_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    webhook_events: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    email_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    email_recipients: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    email_events: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class F2dqSentAlert(Base):
    __tablename__ = "f2dq_sent_alerts"
    __table_args__ = (
        UniqueConstraint("project", "channel", "alert_key", name="uq_f2dq_sent_alerts_key"),
        {"schema": SCHEMA_NAME},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    alert_key: Mapped[str] = mapped_column(String(64), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


__all__ = ["F2dqNotificationSettings", "F2dqSentAlert"]
