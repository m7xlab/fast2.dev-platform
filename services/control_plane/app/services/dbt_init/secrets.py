"""Warehouse-secret loader.

Originally ported from the warehouse-secret reader of the removed legacy dbt-init API.

Control-plane contract: ExternalSecrets mount credentials at
``/fast2dev/secrets/{platform_dwh}/`` (one file per secret key).
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger("control_plane.dbt_init.secrets")

# Prefer the live chart mount path; fall back to the /etc path for local/dev.
_SECRETS_ROOT_CANDIDATES = (
    "/fast2dev/secrets",
    "/etc/control-plane/secrets",
)

SECRET_MAPPINGS: dict[str, list[str]] = {
    "snowflake": [
        "SNOWFLAKE_ACCOUNT",
        "SNOWFLAKE_DATABASE",
        "SNOWFLAKE_USER",
        "SNOWFLAKE_WAREHOUSE",
        # SNOWFLAKE_PASSWORD — profiles use env_var; never load into Jinja context
    ],
    "redshift": [
        "REDSHIFT_USER",
        "REDSHIFT_HOST",
        "REDSHIFT_PORT",
        "REDSHIFT_DATABASE",
        # REDSHIFT_PASSWORD — env_var only
    ],
    "fabric": [
        "FABRIC_USER",
        "FABRIC_SERVER",
        "FABRIC_DATABASE",
        "FABRIC_PORT",
        "FABRIC_AUTHENTICATION",
        # FABRIC_PASSWORD / client_secret — env_var only
    ],
    "motherduck": [
        "MOTHERDUCK_DATABASE",
        # MOTHERDUCK_TOKEN — read by the DuckDB extension from env; never load into Jinja context
    ],
    # BigQuery uses the mounted SA JSON path (and env BQ_*); no per-key files required.
    "bigquery": [],
}


def _secrets_base(warehouse: str) -> Optional[Path]:
    override = os.getenv("WAREHOUSE_SECRETS_DIR")
    roots = (override,) if override else _SECRETS_ROOT_CANDIDATES
    for root in roots:
        if not root:
            continue
        candidate = Path(root) / warehouse
        if candidate.is_dir():
            return candidate
        flat = Path(root) / f"{warehouse}.yaml"
        if flat.is_file():
            return Path(root)
    return None


class WarehouseSecrets:
    """In-process cache for warehouse credentials."""

    _cache: dict[str, dict] = {}

    @classmethod
    async def load(cls, warehouse: str) -> dict:
        warehouse = (warehouse or "").lower().strip()
        if not warehouse:
            return {}
        if warehouse in cls._cache:
            return cls._cache[warehouse]

        def _read() -> dict:
            base = _secrets_base(warehouse)
            if base is None:
                logger.warning(
                    "no secrets directory for warehouse=%s under %s",
                    warehouse,
                    _SECRETS_ROOT_CANDIDATES,
                )
                return {}

            flat_yaml = base / f"{warehouse}.yaml"
            if flat_yaml.is_file():
                import yaml

                with open(flat_yaml, encoding="utf-8") as fh:
                    return yaml.safe_load(fh) or {}

            secrets: dict[str, str] = {}
            for secret_name in SECRET_MAPPINGS.get(warehouse, []):
                secret_path = base / secret_name
                if secret_path.is_file():
                    secrets[secret_name.lower()] = secret_path.read_text(encoding="utf-8").strip()

            # Do NOT dump every mount file (passwords / SA JSON) into the
            # dict — callers must use ``merge_template_safe_secrets`` for
            # Jinja context. For BigQuery, expose the SA JSON *path* only
            # when a known keyfile is present (templates use env_var / disk).
            if warehouse == "bigquery" and base.is_dir():
                for candidate in (
                    "sa.json",
                    "service_account.json",
                    "gcp_sa.json",
                    "keyfile.json",
                ):
                    sa_path = base / candidate
                    if sa_path.is_file():
                        secrets["gcp_sa_keyfile_path"] = str(sa_path)
                        break
            return secrets

        data = await asyncio.to_thread(_read)
        cls._cache[warehouse] = data
        return data

    @classmethod
    def get(cls, warehouse: str, key: str, default: Optional[str] = None) -> Optional[str]:
        return (cls._cache.get(warehouse) or {}).get(key, default)


# Keys templates may need as non-secret config defaults (profiles use
# env_var for passwords; SA stays on disk / gcp_sa_keyfile_path).
_TEMPLATE_SAFE_KEYS: dict[str, tuple[str, ...]] = {
    "snowflake": (
        "snowflake_account",
        "snowflake_user",
        "snowflake_warehouse",
        "snowflake_database",
    ),
    "redshift": (
        "redshift_user",
        "redshift_host",
        "redshift_port",
        "redshift_database",
    ),
    "fabric": (
        "fabric_user",
        "fabric_server",
        "fabric_database",
        "fabric_port",
        "fabric_authentication",
    ),
    "motherduck": ("motherduck_database",),
    "bigquery": ("gcp_sa_keyfile_path",),
}

# Never copy these into the Jinja render context.
_BLOCKED_SECRET_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "private_key",
    "sa_json",
    "service_account_json",
    "credentials_json",
)


def merge_template_safe_secrets(
    data: dict,
    secrets: dict,
    warehouse: str,
) -> None:
    """Copy only template-safe keys from ``secrets`` into ``data`` in-place.

    Skips passwords / SA JSON bodies. Form-provided values win over secrets.
    Maps ``snowflake_database`` → ``snowflake_db`` when the form field is empty.
    """
    allowed = _TEMPLATE_SAFE_KEYS.get((warehouse or "").lower(), ())
    for key in allowed:
        if key not in secrets:
            continue
        if any(frag in key for frag in _BLOCKED_SECRET_FRAGMENTS):
            continue
        value = secrets[key]
        if not value:
            continue
        if key == "snowflake_database":
            if not data.get("snowflake_db"):
                data["snowflake_db"] = value
            continue
        if key == "redshift_database":
            if not data.get("redshift_database"):
                data["redshift_database"] = value
            continue
        if key == "motherduck_database":
            if not data.get("motherduck_database"):
                data["motherduck_database"] = value
            continue
        if not data.get(key):
            data[key] = value
