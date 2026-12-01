"""User ORM model.

Originally ported from the removed legacy User Console.

Differences from legacy:
  * ``follow_mode``, ``iframe_mode``, ``light_dark_mode`` columns are REMOVED — replaced
    by a single ``preferences`` JSONB that holds ``{theme, mode, ...}``.
  * ``keycloak_sub`` is the canonical lookup (replaces the legacy username-only row).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, LargeBinary, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class User(Base):
    __tablename__ = "users"
    __table_args__ = {"schema": SCHEMA_NAME}

    id: Mapped[int] = mapped_column(primary_key=True)
    keycloak_sub: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    preferred_username: Mapped[str] = mapped_column(String(64))
    first_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    avatar_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Raw avatar bytes. Small (<=5 MiB) per-user avatars live next to
    # the rest of the profile data. ``avatar_url`` holds the same-origin
    # proxy URL ``/api/profile/avatar/{id}`` which serves these bytes via the
    # GET handler in app/routers/avatar.py.
    avatar_data: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    avatar_mime: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    preferences: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default="{ }"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_login_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
