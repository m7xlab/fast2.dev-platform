"""Durable dbt config drafts — staged (unpublished) edits survive restarts.

Phase 1 kept drafts in memory only; a pod restart dropped unpublished
work. Phase 2 persists the *resulting file text* per
``(project, actor, file_id)`` in ``control_plane.dbt_drafts`` — the
write-through mirror of ``app.services.dbt_mgmt.drafts``'s cache.

Content is never a credential leak vector: staged content for secret
files is written by the tri-state editor and the API masks secret values
in every diff it returns (see ``config_files.mask_diff_lines``).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class DbtDraft(Base):
    __tablename__ = "dbt_drafts"
    __table_args__ = (
        UniqueConstraint("project", "actor", "file_id", name="uq_dbt_draft_key"),
        {"schema": SCHEMA_NAME},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project: Mapped[str] = mapped_column(String(255), index=True)
    actor: Mapped[str] = mapped_column(String(255), index=True)
    file_id: Mapped[str] = mapped_column(String(64))
    filename: Mapped[str] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text)
    base_sha: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(16), default="patches")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_ts: Mapped[Optional[float]] = mapped_column(default=0.0)
