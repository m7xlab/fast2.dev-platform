"""Custom branding logos (Admin → Appearance).

Lets an operator replace the default fast2.dev logos with their own
company logo. One row per logo slot:

* ``slot``        — ``"vertical"`` (login page) or ``"horizontal"``
                    (app header / sidebar). Primary key.
* ``data_b64``    — base64-encoded image bytes (PNG / JPEG / WebP
                    re-encoded through Pillow, or a sanitised SVG).
* ``mime``        — content-type served by ``GET /api/branding/logo/{slot}``.
* ``version``     — short sha256 of the stored bytes; used as the
                    ``?v=`` cache-buster and the HTTP ``ETag``.
* ``size_bytes``  — decoded byte length (informational, shown in the UI).
* ``updated_at``  — TIMESTAMPTZ, server-default ``now()``.
* ``updated_by``  — Keycloak username of the admin who uploaded it.

A missing row means "no custom logo for this slot"; the public read
endpoint then falls back to the other slot, and the SPA falls back to
the bundled fast2.dev assets when neither slot is set.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class BrandingLogo(Base):
    """Single custom logo image keyed by slot."""

    __tablename__ = "branding_logos"
    __table_args__ = {"schema": SCHEMA_NAME}

    slot: Mapped[str] = mapped_column(String(16), primary_key=True)
    # Deferred so metadata reads (``GET /api/branding``) skip the image.
    data_b64: Mapped[str] = mapped_column(Text, nullable=False, deferred=True)
    mime: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


__all__ = ["BrandingLogo"]
