"""Warehouse credential setup for dbt compile/run (the deploy SA, not the BI SA)."""
from __future__ import annotations

import os
from pathlib import Path

from .util import BIError, decode_secret, info, require_env, run

PLATFORMS = ("bigquery", "snowflake", "redshift", "fabric", "motherduck")
_REQUIRED = {
    "bigquery": ("GCP_SA_SECRET",),
    "snowflake": ("SNOWFLAKE_PRIVATE_KEY",),
    "redshift": ("REDSHIFT_HOST", "REDSHIFT_PORT", "REDSHIFT_USER", "REDSHIFT_PASSWORD", "REDSHIFT_DATABASE"),
    "fabric": ("FABRIC_SERVER", "FABRIC_DATABASE", "FABRIC_PORT", "FABRIC_USER", "FABRIC_PASSWORD"),
    "motherduck": ("MOTHERDUCK_TOKEN", "MOTHERDUCK_DATABASE"),
}

_prepared: str | None = None


def platform() -> str:
    value = os.environ.get("DATA_WAREHOUSE_PLATFORM", "").strip().lower()
    if value not in PLATFORMS:
        raise BIError(f"DATA_WAREHOUSE_PLATFORM must be one of {', '.join(PLATFORMS)} (got {value!r})")
    return value


def prepare(secrets_dir: Path = Path("/tmp/f2d-secrets")) -> str:
    """Validate credentials and export what dbt/gcloud expect. Idempotent per process."""
    global _prepared
    if _prepared:
        return _prepared
    dwh = platform()
    require_env(*_REQUIRED[dwh])
    secrets_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    if dwh == "bigquery":
        sa_path = secrets_dir / "sa.json"
        sa_path.write_bytes(decode_secret(os.environ["GCP_SA_SECRET"]))
        sa_path.chmod(0o600)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(sa_path)
        run(["gcloud", "auth", "activate-service-account", "--key-file", str(sa_path), "--quiet"], check=False, capture=True)
        if os.environ.get("GCP_PROJECT_NAME"):
            run(["gcloud", "config", "set", "project", os.environ["GCP_PROJECT_NAME"], "--quiet"], check=False, capture=True)
    elif dwh == "snowflake":
        key_dir = Path(os.environ.get("SNOWFLAKE_KEY_DIR", "/snowsql/secrets"))
        key_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_path = key_dir / "rsa_key.p8"
        key_path.write_text(os.environ["SNOWFLAKE_PRIVATE_KEY"])
        key_path.chmod(0o600)
        os.environ["SNOWFLAKE_PRIVATE_KEY_PATH"] = str(key_path)
        os.environ["SNOWSQL_PRIVATE_KEY_PASSPHRASE"] = os.environ.get("SNOWFLAKE_PASSPHRASE", "")

    info(f"warehouse credentials ready ({dwh})")
    _prepared = dwh
    return dwh


def reset() -> None:
    """Test helper: allow prepare() to run again."""
    global _prepared
    _prepared = None


def analysis_sa_raw() -> str:
    """Service account the BI tool itself should use (analysis SA, not dbt deploy)."""
    value = os.environ.get("GCP_DATA_ANALYSIS_SA_SECRET") or os.environ.get("GCP_SA_SECRET")
    if not value:
        raise BIError("GCP_DATA_ANALYSIS_SA_SECRET or GCP_SA_SECRET is required for the BI connection")
    return value
