"""Types for the dbt runner.

Kept in their own module so the runner module doesn't have to import
internals from `_child_entry` and vice versa.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class RunResult:
    """Outcome of a single dbt invocation, structured for the API."""

    run_id: str
    success: bool
    started_at: datetime
    finished_at: datetime
    duration_s: float
    error: str | None = None
    error_type: str | None = None
    nodes_run: int | None = None
    nodes_failed: int | None = None

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["started_at"] = self.started_at.isoformat()
        d["finished_at"] = self.finished_at.isoformat()
        return d

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RunResult:
        """Hydrate from the JSON sidecar written by the per-run child."""
        return cls(
            run_id=str(payload["run_id"]),
            success=bool(payload["success"]),
            started_at=datetime.fromisoformat(str(payload["started_at"])),
            finished_at=datetime.fromisoformat(str(payload["finished_at"])),
            duration_s=float(payload["duration_s"]),
            error=payload.get("error"),
            error_type=payload.get("error_type"),
            nodes_run=payload.get("nodes_run"),
            nodes_failed=payload.get("nodes_failed"),
        )
