"""MotherDuck preparation for streaming pipelines.

SeaTunnel creates the target tables but not their schemas, so the schemas are created here
before a pipeline starts.
"""
from __future__ import annotations

import asyncio

from app.services.stats.motherduck import connect


class MotherDuckError(RuntimeError):
    pass


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _ensure_schemas_sync(database: str, schemas: list[str]) -> None:
    con = connect(database)
    try:
        for schema in schemas:
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {_quote(schema)}")
    finally:
        con.close()


async def ensure_schemas(database: str, schemas: list[str]) -> None:
    try:
        await asyncio.to_thread(_ensure_schemas_sync, database, schemas)
    except Exception as exc:
        raise MotherDuckError(f"could not create the MotherDuck schemas {', '.join(schemas)}: {exc}") from exc
