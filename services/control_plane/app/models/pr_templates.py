"""PR description templates for pull requests the control plane opens.

One row per PR kind (``config_change``, ``rename``, ``new_project``).
A missing row means "use the built-in default". ``mode`` decides how
the body is built:

* ``smart``  — fill the data-model repo's own
  ``.github/pull_request_template.md`` (summary + matching "type of
  change" checkbox); fall back to ``body_template`` when the repo has no
  template or nothing in it can be matched.
* ``stored`` — always use ``body_template``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class PrTemplate(Base):
    __tablename__ = "pr_templates"
    __table_args__ = {"schema": SCHEMA_NAME}

    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="smart")
    body_template: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


__all__ = ["PrTemplate"]
