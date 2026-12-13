"""List the tables of a source database for the pipeline wizard."""
from __future__ import annotations

import asyncio
from typing import Any

import asyncpg

from app.services.streaming import connectors

_TIMEOUT_SECONDS = 15
_MAX_TABLES = 5000
_POSTGRES_TYPES = (
    "bool", "int2", "int4", "int8", "float4", "float8", "numeric", "money",
    "bpchar", "varchar", "text", "bytea", "uuid", "json", "jsonb", "xml",
    "date", "time", "timetz", "timestamp", "timestamptz", "interval",
    "inet", "cidr", "macaddr", "macaddr8", "geometry", "geography",
    "_bool", "_int2", "_int4", "_int8", "_float4", "_float8", "_bpchar", "_varchar", "_text",
)

_POSTGRES_TABLES = """
SELECT n.nspname AS schema_name,
       c.relname AS table_name,
       c.relreplident::text AS replica_identity,
       COALESCE(
           array_agg(a.attname || ' (' || t.typname || ')' ORDER BY a.attnum)
               FILTER (WHERE t.typtype <> 'e' AND t.typname <> ALL($1::text[])),
           '{}'
       ) AS unsupported
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_type t ON t.oid = a.atttypid
WHERE c.relkind IN ('r', 'p')
  AND c.relpersistence = 'p'
  AND NOT c.relispartition
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_%'
GROUP BY n.nspname, c.relname, c.relreplident
ORDER BY n.nspname, c.relname
LIMIT $2
"""


class DiscoveryError(Exception):
    pass


def _row(schema: str, table: str, unsupported: list[str], replica_identity: str = "f") -> dict[str, Any]:
    reason: str | None = None
    if not connectors._IDENT.match(schema) or not connectors._IDENT.match(table):
        reason = "the name contains characters a pipeline cannot use"
    elif unsupported:
        reason = "unsupported column type: " + ", ".join(unsupported)
    elif replica_identity != "f":
        reason = f'replica identity is not FULL; run ALTER TABLE "{schema}"."{table}" REPLICA IDENTITY FULL'
    return {"schema": schema, "table": table, "name": f"{schema}.{table}", "blocked": reason}


async def _connect(host: str, port: int, database: str, username: str, password: str) -> asyncpg.Connection:
    try:
        return await asyncpg.connect(
            host=host,
            port=port,
            database=database,
            user=username,
            password=password,
            timeout=_TIMEOUT_SECONDS,
            command_timeout=_TIMEOUT_SECONDS,
            server_settings={"application_name": "fast2dev-streaming-wizard", "default_transaction_read_only": "on"},
        )
    except (asyncpg.PostgresError, OSError, asyncio.TimeoutError) as exc:
        raise DiscoveryError(f"could not connect to the database: {str(exc) or type(exc).__name__}"[:300]) from exc


async def _postgres(host: str, port: int, database: str, username: str, password: str) -> list[dict[str, Any]]:
    conn = await _connect(host, port, database, username, password)
    try:
        rows = await conn.fetch(_POSTGRES_TABLES, list(_POSTGRES_TYPES), _MAX_TABLES)
    except (asyncpg.PostgresError, asyncio.TimeoutError) as exc:
        raise DiscoveryError(f"could not list the tables: {str(exc) or type(exc).__name__}"[:300]) from exc
    finally:
        await conn.close(timeout=5)
    return [_row(r["schema_name"], r["table_name"], list(r["unsupported"]), r["replica_identity"]) for r in rows]


async def list_tables(
    source_type: str, cfg: dict[str, Any], username: str, password: str
) -> list[dict[str, Any]]:
    src = connectors.SOURCES.get(source_type)
    if src is None:
        raise connectors.InvalidPipeline(f"unsupported source type '{source_type}'")
    if source_type != "postgresql":
        raise connectors.InvalidPipeline(f"listing tables is not available for {src.label} yet; enter them by hand")
    host = connectors._host(cfg.get("host"))
    port = connectors._port(cfg.get("port"), src.default_port)
    database = connectors._ident(cfg.get("database"), "database")
    return await _postgres(host, port, database, username, password)


async def blocked_tables(
    source_type: str, cfg: dict[str, Any], username: str, password: str
) -> list[dict[str, Any]] | None:
    """Chosen tables the engine cannot read, or None when the check could not run."""
    if source_type != "postgresql":
        return None
    try:
        found = await list_tables(source_type, cfg, username, password)
    except (DiscoveryError, connectors.InvalidPipeline):
        return None
    chosen = set(cfg.get("tables") or [])
    return [t for t in found if t["blocked"] and t["name"] in chosen]


def _check(key: str, label: str, status: str, detail: str) -> dict[str, str]:
    return {"key": key, "label": label, "status": status, "detail": detail}


_POSTGRES_FACTS = """
SELECT current_setting('server_version_num')::int AS version,
       current_setting('wal_level') AS wal_level,
       pg_is_in_recovery() AS in_recovery,
       current_setting('max_replication_slots')::int AS max_slots,
       (SELECT count(*) FROM pg_replication_slots) AS used_slots,
       (SELECT rolreplication OR rolsuper FROM pg_roles WHERE rolname = current_user) AS can_replicate
"""

_POSTGRES_PUBLICATION = """
SELECT p.puballtables,
       (SELECT count(*) FROM pg_publication_tables t WHERE t.pubname = p.pubname) AS tables
FROM pg_publication p WHERE p.pubname = $1
"""

_POSTGRES_SLOT = """
SELECT plugin, slot_type, database, active, wal_status,
       pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)::bigint AS retained
FROM pg_replication_slots WHERE slot_name = $1
"""

_POSTGRES_NO_IDENTITY = """
SELECT count(*) FROM pg_publication_tables t
JOIN pg_namespace n ON n.nspname = t.schemaname
JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = t.tablename
WHERE t.pubname = $1
  AND c.relreplident <> 'f'
"""


def postgres_checks(
    facts: dict[str, Any],
    publication: dict[str, Any] | None,
    slot: dict[str, Any] | None,
    no_identity: int | None,
    *,
    database: str,
    publication_name: str,
    slot_name: str,
) -> list[dict[str, str]]:
    out = [_check("login", "Login", "ok", "Connected with the given user and password.")]
    version = int(facts["version"])
    out.append(
        _check(
            "version",
            "PostgreSQL version",
            "ok" if version >= 100000 else "fail",
            f"Version {version // 10000}." + ("" if version >= 100000 else " pgoutput needs PostgreSQL 10 or newer."),
        )
    )
    out.append(
        _check("primary", "Primary server", "fail", "This is a read replica. Change capture needs the primary.")
        if facts["in_recovery"]
        else _check("primary", "Primary server", "ok", "Connected to the primary.")
    )
    out.append(
        _check("wal_level", "Logical replication", "ok", "wal_level is logical.")
        if facts["wal_level"] == "logical"
        else _check(
            "wal_level",
            "Logical replication",
            "fail",
            f"wal_level is {facts['wal_level']}. Set it to logical and restart PostgreSQL.",
        )
    )
    out.append(
        _check("role", "Replication permission", "ok", "The user may open replication connections.")
        if facts["can_replicate"]
        else _check("role", "Replication permission", "fail", "The user lacks the REPLICATION attribute.")
    )
    if publication is None:
        out.append(
            _check(
                "publication",
                "Publication",
                "fail",
                f"{publication_name} does not exist in {database}. The pipeline does not create it.",
            )
        )
    elif publication["puballtables"]:
        out.append(_check("publication", "Publication", "ok", f"{publication_name} covers all tables."))
    else:
        count = int(publication["tables"])
        out.append(
            _check(
                "publication",
                "Publication",
                "ok" if count else "fail",
                f"{publication_name} covers {count} table{'' if count == 1 else 's'}. Only those can be streamed.",
            )
        )
    if publication is not None and no_identity:
        out.append(
            _check(
                "identity",
                "Replica identity",
                "warn",
                f"{no_identity} published table{'' if no_identity == 1 else 's'} do not have REPLICA IDENTITY "
                "FULL. Run ALTER TABLE ... REPLICA IDENTITY FULL on each before streaming it.",
            )
        )
    free = int(facts["max_slots"]) - int(facts["used_slots"])
    if slot is None:
        out.append(
            _check("slot", "Replication slot", "ok", f"{slot_name} is free and will be created on first start.")
            if free > 0
            else _check(
                "slot",
                "Replication slot",
                "fail",
                f"{slot_name} does not exist and all {facts['max_slots']} replication slots are in use.",
            )
        )
    elif slot["slot_type"] != "logical" or slot["plugin"] != "pgoutput":
        out.append(_check("slot", "Replication slot", "fail", f"{slot_name} exists but is not a pgoutput slot."))
    elif slot["database"] != database:
        out.append(
            _check("slot", "Replication slot", "fail", f"{slot_name} belongs to the database {slot['database']}.")
        )
    elif slot["active"]:
        out.append(_check("slot", "Replication slot", "fail", f"{slot_name} is in use by another consumer."))
    elif slot["wal_status"] == "lost":
        out.append(
            _check("slot", "Replication slot", "fail", f"{slot_name} was invalidated. Drop it and start again.")
        )
    else:
        retained = int(slot["retained"] or 0) // (1024 * 1024)
        out.append(
            _check("slot", "Replication slot", "ok", f"{slot_name} exists and is free ({retained} MB of WAL waiting).")
        )
    return out


async def check_connection(source_type: str, cfg: dict[str, Any], username: str, password: str) -> list[dict[str, str]]:
    src = connectors.SOURCES.get(source_type)
    if src is None:
        raise connectors.InvalidPipeline(f"unsupported source type '{source_type}'")
    if source_type != "postgresql":
        raise connectors.InvalidPipeline(f"the connection test is not available for {src.label} yet")
    host = connectors._host(cfg.get("host"))
    port = connectors._port(cfg.get("port"), src.default_port)
    database = connectors._ident(cfg.get("database"), "database")
    names = connectors.SOURCES["postgresql"].extra(cfg, "check")
    slot_name = names["slot.name"]
    publication_name = names["debezium"]["publication.name"]
    try:
        conn = await _connect(host, port, database, username, password)
    except DiscoveryError as exc:
        return [_check("login", "Login", "fail", str(exc))]
    try:
        facts = dict(await conn.fetchrow(_POSTGRES_FACTS))
        publication = await conn.fetchrow(_POSTGRES_PUBLICATION, publication_name)
        slot = await conn.fetchrow(_POSTGRES_SLOT, slot_name)
        no_identity = await conn.fetchval(_POSTGRES_NO_IDENTITY, publication_name) if publication else None
    except (asyncpg.PostgresError, asyncio.TimeoutError) as exc:
        return [
            _check("login", "Login", "ok", "Connected with the given user and password."),
            _check("checks", "Server checks", "fail", f"{str(exc) or type(exc).__name__}"[:300]),
        ]
    finally:
        await conn.close(timeout=5)
    return postgres_checks(
        facts,
        dict(publication) if publication else None,
        dict(slot) if slot else None,
        int(no_identity or 0) if no_identity is not None else None,
        database=database,
        publication_name=publication_name,
        slot_name=slot_name,
    )
