"""dbt CLI runner.

Replaces ``services/governance/catalog/cron_dbt_docs.sh`` with an async
subprocess wrapper.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from minio import Minio

from app.config import settings

logger = logging.getLogger("control_plane.dbt_cli")


async def run_dbt_docs_generate(project_dir: Path) -> dict[str, Any]:
    """Run ``dbt deps`` then ``dbt docs generate`` in ``project_dir``."""
    project_dir = Path(project_dir)
    if not (project_dir / "dbt_project.yml").exists():
        raise FileNotFoundError(f"not a dbt project: {project_dir}")

    async def _run(cmd: list[str]) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(project_dir), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await proc.communicate()
        return proc.returncode, (stderr.decode() if proc.returncode else stdout.decode())

    rc, _ = await _run(["dbt", "deps", "--no-version-check"])
    if rc != 0:
        raise RuntimeError("dbt deps failed")

    rc, _ = await _run(["dbt", "docs", "generate", "--no-version-check"])
    if rc != 0:
        raise RuntimeError("dbt docs generate failed")

    manifest = (project_dir / "target" / "manifest.json").read_text()
    catalog = (project_dir / "target" / "catalog.json")
    catalog_text = catalog.read_text() if catalog.exists() else None
    return {"manifest": manifest, "catalog": catalog_text}


def _minio() -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key.get_secret_value(),
        secure=True,
    )


async def upload_to_minio(local_path: Path, project_id: str, kind: str) -> str:
    client = _minio()
    bucket = settings.minio_bucket_name
    if not await asyncio.to_thread(client.bucket_exists, bucket):
        await asyncio.to_thread(client.make_bucket, bucket)
    key = f"catalog/{project_id}/{kind}.json"
    await asyncio.to_thread(client.fput_object, bucket, key, str(local_path))
    return key


async def download_from_minio(object_key: str, dest: Path) -> Path:
    client = _minio()
    await asyncio.to_thread(client.fget_object, settings.minio_bucket_name, object_key, str(dest))
    return dest
