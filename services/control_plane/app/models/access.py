"""Group-based resource access tables: ``user_groups`` and ``resource_access``."""
from __future__ import annotations

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, SCHEMA_NAME


class UserGroup(Base):
    __tablename__ = "user_groups"
    __table_args__ = (
        UniqueConstraint("group_name", name="uq_user_groups_name"),
        {"schema": SCHEMA_NAME},
    )

    group_id: Mapped[int] = mapped_column(primary_key=True)
    group_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)


class ResourceAccess(Base):
    __tablename__ = "resource_access"
    __table_args__ = {"schema": SCHEMA_NAME}

    access_id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA_NAME}.user_groups.group_id"), nullable=False, index=True
    )
    resource_id: Mapped[int] = mapped_column(nullable=False, index=True)
    access_type: Mapped[str] = mapped_column(String(32), nullable=False)

    group: Mapped[UserGroup] = relationship(lazy="joined")
