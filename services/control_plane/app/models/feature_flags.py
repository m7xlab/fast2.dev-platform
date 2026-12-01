"""Admin feature-flag store.

Replaces the earlier JSON-file store at
``/tmp/control-plane/feature_flags.json`` (per-pod, ephemeral, drifted
across replicas). Toggles now live in
``control_plane.admin_feature_flags`` so a ``PATCH /api/admin/flags``
on one replica is immediately visible to every other replica on the
next read.

Schema:

* ``key``         — TEXT primary key (e.g. ``enable_lightdash``,
                    ``operators/kubernetes``).
* ``value``       — JSONB. Always a JSON object for the categories the
                    admin router exposes (``{"flags": {...}}`` and
                    ``{"operators": {...}}``); the ``key`` is the
                    category name and the value holds the per-category
                    ``{flag_name: bool}`` dict.
* ``updated_at``  — TIMESTAMPTZ, server-default ``now()``.
* ``updated_by``  — TEXT, nullable (Keycloak sub of the last admin who
                    wrote the row).

Why JSONB and not one row per flag? Because the admin API is already
shaped around two flat ``{name: bool}`` dicts (``flags`` + ``operators``),
and storing them as a single JSONB blob per category keeps the wire
format identical to the JSON-file legacy. Reads are still indexed (we
key by ``key`` which is the PK), and writes are an idempotent
``INSERT ... ON CONFLICT DO UPDATE`` — no race between concurrent
admins.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class AdminFeatureFlag(Base):
    """Single row per feature-flag category, JSONB payload.

    ``key`` is the name the admin router writes — e.g. ``"flags"`` or
    ``"operators"``. The JSON ``value`` is the dict of toggles under
    that category.
    """

    __tablename__ = "admin_feature_flags"
    __table_args__ = {"schema": SCHEMA_NAME}

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


__all__ = ["AdminFeatureFlag"]
