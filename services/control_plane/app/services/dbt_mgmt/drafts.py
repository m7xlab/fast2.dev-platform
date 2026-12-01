"""Draft (staged edit) store for dbt config files.

Keyed by ``(project_name, actor_sub)`` — one draft set per user per
project. Each entry holds the *resulting file text* plus the ``base_sha``
of the file it was derived from so publish can do conflict detection
against the freshly pulled repo.

Phase 2 durability: the in-memory store is a cache mirrored into
``control_plane.dbt_drafts`` through a pluggable :class:`Persistence`
backend (installed at app startup; tests may use a fake or none).
``ensure_loaded`` re-hydrates the cache from the backend after a restart,
so unpublished edits survive a pod restart.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class Draft:
    file_id: str
    filename: str
    content: str  # resulting file text (after patches applied)
    base_sha: str  # sha of the file the edit was derived from
    mode: str  # "patches" | "raw"
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "filename": self.filename,
            "base_sha": self.base_sha,
            "mode": self.mode,
            "updated_at": self.updated_at,
        }


@dataclass
class DraftSet:
    project: str
    actor: str
    files: dict[str, Draft] = field(default_factory=dict)
    hydrated: bool = False


class Persistence(Protocol):
    """Async durable backend mirroring the cache."""

    async def load(self, project: str, actor: str) -> list[dict[str, Any]]: ...
    async def save(self, project: str, actor: str, draft: Draft) -> None: ...
    async def delete(self, project: str, actor: str, file_id: str) -> None: ...
    async def purge(self, project: str, actor: str) -> None: ...


_LOCK = threading.RLock()
_STORE: dict[tuple[str, str], DraftSet] = {}
_PERSISTENCE: Persistence | None = None


def set_persistence(backend: Persistence | None) -> None:
    """Install the durable backend (None = memory only, e.g. unit tests)."""
    global _PERSISTENCE
    _PERSISTENCE = backend


def _key(project: str, actor: str) -> tuple[str, str]:
    return (project, actor or "anonymous")


def put(project: str, actor: str, draft: Draft) -> None:
    with _LOCK:
        dset = _STORE.setdefault(_key(project, actor), DraftSet(project, actor))
        dset.files[draft.file_id] = draft
        dset.hydrated = True


def get(project: str, actor: str, file_id: str) -> Draft | None:
    with _LOCK:
        dset = _STORE.get(_key(project, actor))
        return dset.files.get(file_id) if dset else None


def all_for(project: str, actor: str) -> list[Draft]:
    with _LOCK:
        dset = _STORE.get(_key(project, actor))
        return list(dset.files.values()) if dset else []


def remove(project: str, actor: str, file_id: str) -> bool:
    with _LOCK:
        dset = _STORE.get(_key(project, actor))
        if not dset or file_id not in dset.files:
            return False
        del dset.files[file_id]
        return True


def clear(project: str, actor: str) -> None:
    with _LOCK:
        _STORE.pop(_key(project, actor), None)


def clear_all() -> None:
    """Drop every draft (used by tests / on-demand cache purge)."""
    with _LOCK:
        _STORE.clear()


def is_hydrated(project: str, actor: str) -> bool:
    with _LOCK:
        dset = _STORE.get(_key(project, actor))
        return bool(dset and dset.hydrated)


# ---------------------------------------------------------------------------
# durability (Phase 2) — write-through + lazy re-hydration
# ---------------------------------------------------------------------------

async def ensure_loaded(project: str, actor: str) -> None:
    """Re-hydrate the cache from the durable backend after a restart."""
    if _PERSISTENCE is None or is_hydrated(project, actor):
        return
    rows = await _PERSISTENCE.load(project, actor or "anonymous")
    with _LOCK:
        dset = _STORE.setdefault(_key(project, actor), DraftSet(project, actor))
        dset.hydrated = True
        for row in rows:
            dset.files[row["file_id"]] = Draft(**row)


async def persist_put(project: str, actor: str, draft: Draft) -> None:
    if _PERSISTENCE is not None:
        await _PERSISTENCE.save(project, actor or "anonymous", draft)


async def persist_remove(project: str, actor: str, file_id: str) -> None:
    if _PERSISTENCE is not None:
        await _PERSISTENCE.delete(project, actor or "anonymous", file_id)


async def persist_clear(project: str, actor: str) -> None:
    if _PERSISTENCE is not None:
        await _PERSISTENCE.purge(project, actor or "anonymous")
