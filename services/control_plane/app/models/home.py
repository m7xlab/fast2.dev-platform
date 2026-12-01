"""Landing page layout per user.

``user_home_layouts``  one row per user: the order of their tiles and the tiles they
                       switched off. No row means the default order with everything on.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class UserHomeLayout(Base):
    __tablename__ = "user_home_layouts"
    __table_args__ = {"schema": SCHEMA_NAME}

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey(f"{SCHEMA_NAME}.users.id", ondelete="CASCADE"), primary_key=True
    )
    tile_order: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    hidden: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


__all__ = ["UserHomeLayout"]
