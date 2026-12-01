"""Streaming pipelines: one row per CDC job managed through the control plane.

Only non-secret settings are stored here; the source credentials live in Vault
under ``data-streaming/connections/<name>``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class StreamingPipeline(Base):
    __tablename__ = "streaming_pipelines"
    __table_args__ = {"schema": SCHEMA_NAME}

    name: Mapped[str] = mapped_column(String(63), primary_key=True)
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    source_type: Mapped[str] = mapped_column(String(32))
    source_config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    sink_type: Mapped[str] = mapped_column(String(32))
    sink_config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    job_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    desired_state: Mapped[str] = mapped_column(String(16), default="stopped")
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
