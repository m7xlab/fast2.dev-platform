"""DB-backed draft persistence (Phase 2 durability).

Implements :class:`app.services.dbt_mgmt.drafts.Persistence` on
``control_plane.dbt_drafts`` so staged config edits survive pod
restarts. Installed once at app startup via
``drafts.set_persistence(DbPersistence())``.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import select

from app.db import SessionLocal
from app.models.dbt_draft import DbtDraft
from app.services.dbt_mgmt.drafts import Draft


class DbPersistence:
    """Write-through mirror of the in-memory draft cache."""

    async def load(self, project: str, actor: str) -> list[dict[str, Any]]:
        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(DbtDraft).where(
                        DbtDraft.project == project, DbtDraft.actor == actor
                    )
                )
            ).scalars().all()
            return [
                {
                    "file_id": r.file_id,
                    "filename": r.filename,
                    "content": r.content,
                    "base_sha": r.base_sha,
                    "mode": r.mode,
                    "updated_at": r.updated_ts or 0.0,
                }
                for r in rows
            ]

    async def save(self, project: str, actor: str, draft: Draft) -> None:
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(DbtDraft).where(
                        DbtDraft.project == project,
                        DbtDraft.actor == actor,
                        DbtDraft.file_id == draft.file_id,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                row = DbtDraft(project=project, actor=actor, file_id=draft.file_id)
                session.add(row)
            row.filename = draft.filename
            row.content = draft.content
            row.base_sha = draft.base_sha
            row.mode = draft.mode
            row.updated_ts = draft.updated_at
            await session.commit()

    async def delete(self, project: str, actor: str, file_id: str) -> None:
        async with SessionLocal() as session:
            await session.execute(
                sa_delete(DbtDraft).where(
                    DbtDraft.project == project,
                    DbtDraft.actor == actor,
                    DbtDraft.file_id == file_id,
                )
            )
            await session.commit()

    async def purge(self, project: str, actor: str) -> None:
        async with SessionLocal() as session:
            await session.execute(
                sa_delete(DbtDraft).where(
                    DbtDraft.project == project, DbtDraft.actor == actor
                )
            )
            await session.commit()
