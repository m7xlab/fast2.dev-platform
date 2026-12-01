"""Warm manifest lifecycle: load once, share across forks, swap atomically."""

from __future__ import annotations

import gc
import os
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dbt_api_server.errors import ManifestNotReadyError, ProjectError
from dbt_api_server.logging import get_logger

if TYPE_CHECKING:
    from dbt.contracts.graph.manifest import Manifest

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ManifestInfo:
    """Provenance of the currently loaded manifest."""

    node_count: int
    source: str
    loaded_at: datetime
    dbt_version: str
    git_sha: str | None = None
    artifact_bytes: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """Render for the /v1/project endpoint."""
        return {
            "node_count": self.node_count,
            "source": self.source,
            "loaded_at": self.loaded_at.isoformat(),
            "dbt_version": self.dbt_version,
            "git_sha": self.git_sha,
            "artifact_bytes": self.artifact_bytes,
        }


def _dbt_version() -> str:
    """Installed dbt-core version."""
    from dbt.version import __version__

    return str(__version__)


def read_artifact(path: Path) -> Manifest:
    """Deserialize a manifest from a msgpack artifact."""
    from dbt.contracts.graph.manifest import Manifest

    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise ProjectError(f"cannot read manifest artifact at {path}", path=str(path)) from exc

    started = datetime.now(UTC)
    manifest = Manifest.from_msgpack(payload)
    elapsed = (datetime.now(UTC) - started).total_seconds()
    log.info(
        "manifest artifact loaded",
        path=str(path),
        bytes=len(payload),
        seconds=round(elapsed, 3),
    )
    return manifest


def write_artifact(manifest: Manifest, path: Path) -> int:
    """Serialize a manifest to a msgpack artifact, replacing it atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = manifest.to_msgpack()
    tmp.write_bytes(payload)
    # Rename is atomic within a filesystem, so readers never see a partial file.
    os.replace(tmp, path)
    log.info("manifest artifact written", path=str(path), bytes=len(payload))
    return len(payload)


def parse_project(
    project_dir: Path,
    *,
    profiles_dir: Path | None = None,
    profile: str | None = None,
    target: str | None = None,
) -> Manifest:
    """Parse a dbt project from source into a Manifest."""
    from dbt.cli.main import dbtRunner, dbtRunnerResult

    kwargs: dict[str, Any] = {
        "project_dir": str(project_dir),
        "send_anonymous_usage_stats": False,
        # Suppress artifact writes; dbt has no `write_manifest` flag despite
        # what the old code passed, and unknown kwargs are silently ignored.
        "write_json": False,
    }
    if profiles_dir is not None:
        kwargs["profiles_dir"] = str(profiles_dir)
    if profile:
        kwargs["profile"] = profile
    if target:
        kwargs["target"] = target

    started = datetime.now(UTC)
    result: dbtRunnerResult = dbtRunner().invoke(["parse"], **kwargs)
    elapsed = (datetime.now(UTC) - started).total_seconds()

    if not result.success:
        if result.exception is not None:
            raise ProjectError(
                f"dbt parse failed: {result.exception}", project_dir=str(project_dir)
            ) from result.exception
        raise ProjectError("dbt parse failed", project_dir=str(project_dir))

    manifest = result.result
    if manifest is None:
        raise ProjectError("dbt parse returned no manifest", project_dir=str(project_dir))

    # dbtRunnerResult.result is a Union[Manifest | RunExecutionResult | ...];
    # we asked for `parse` so this is always a Manifest in practice.
    if not hasattr(manifest, "nodes"):
        raise ProjectError(
            f"dbt parse returned unexpected type {type(manifest).__name__}",
            project_dir=str(project_dir),
        )

    log.info(
        "project parsed",
        project_dir=str(project_dir),
        seconds=round(elapsed, 2),
        nodes=len(getattr(manifest, "nodes", {})),
    )
    return manifest  # type: ignore[return-value]


def freeze_for_fork() -> None:
    """Move surviving objects out of GC reach so forked children share them.

    Without this, the collector touches refcounts on the manifest during normal
    operation, which dirties pages and turns copy-on-write sharing into N private
    copies. Call after the manifest is loaded and before any worker forks.
    """
    gc.collect()
    gc.freeze()
    log.info("gc frozen for copy-on-write sharing", frozen_objects=gc.get_freeze_count())


def node_count(manifest: Manifest) -> int:
    """Total addressable nodes, matching what dbt's selector sees."""
    return sum(
        len(getattr(manifest, attr, {}) or {})
        for attr in ("nodes", "sources", "exposures", "metrics", "saved_queries", "unit_tests")
    )


class ManifestStore:
    """Process-wide holder for the warm manifest."""

    def __init__(self) -> None:
        self._manifest: Manifest | None = None
        self._info: ManifestInfo | None = None
        # Serializes writers only. Readers rely on assignment being atomic, so
        # an in-flight refresh never exposes a half-swapped manifest.
        self._write_lock = threading.Lock()

    @property
    def ready(self) -> bool:
        """True once a manifest is loaded."""
        return self._manifest is not None

    @property
    def info(self) -> ManifestInfo | None:
        """Provenance of the loaded manifest, if any."""
        return self._info

    def get(self) -> Manifest:
        """Return the warm manifest, or raise if not loaded yet."""
        manifest = self._manifest
        if manifest is None:
            raise ManifestNotReadyError("no manifest loaded")
        return manifest

    def set(self, manifest: Manifest, info: ManifestInfo) -> None:
        """Atomically replace the current manifest."""
        with self._write_lock:
            self._manifest = manifest
            self._info = info
        log.info("manifest swapped", **info.as_dict())

    def load_artifact(self, path: Path, *, git_sha: str | None = None) -> ManifestInfo:
        """Load from a msgpack artifact and make it current."""
        manifest = read_artifact(path)
        info = ManifestInfo(
            node_count=node_count(manifest),
            source="artifact",
            loaded_at=datetime.now(UTC),
            dbt_version=_dbt_version(),
            git_sha=git_sha,
            artifact_bytes=path.stat().st_size,
        )
        self.set(manifest, info)
        return info

    def load_parsed(
        self,
        project_dir: Path,
        *,
        profiles_dir: Path | None = None,
        profile: str | None = None,
        target: str | None = None,
        git_sha: str | None = None,
    ) -> ManifestInfo:
        """Parse from source and make the result current."""
        manifest = parse_project(
            project_dir, profiles_dir=profiles_dir, profile=profile, target=target
        )
        info = ManifestInfo(
            node_count=node_count(manifest),
            source="parsed",
            loaded_at=datetime.now(UTC),
            dbt_version=_dbt_version(),
            git_sha=git_sha,
        )
        self.set(manifest, info)
        return info


STORE = ManifestStore()
