"""
Deployment state persistence.

The :class:`DeploymentState` object holds everything the 6-phase
deployer needs to know to resume an interrupted deployment: the
collected config, the path to the kubeconfig, which phases have
completed, and per-service deployment metadata.

State is saved to ``cli/state/deployment_state.json`` (git-ignored)
so that ``python cli.py`` after a partial run can pick up where it
left off.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Final


# Legacy → current key renames for state files persisted by older deployers.
# Applied on load; idempotent; preserves deployment_info and deployed_at.
_LEGACY_DATA_SERVICE_RENAMES: Final[tuple[tuple[str, str], ...]] = (
    ("9.0_data_governance", "7.0_data_governance"),
)


def migrate_legacy_keys(state_data: dict) -> dict:
    """One-shot rename of legacy data_services keys. Idempotent."""
    if not isinstance(state_data, dict):
        return state_data
    deployed = state_data.get("deployed_services")
    if not isinstance(deployed, dict):
        return state_data
    data_services = deployed.get("data_services")
    if not isinstance(data_services, dict):
        return state_data
    for old_key, new_key in _LEGACY_DATA_SERVICE_RENAMES:
        if old_key in data_services and new_key not in data_services:
            data_services[new_key] = data_services.pop(old_key)
    return state_data


class DeploymentState:
    """Persistent state for an in-progress fast2.dev deployment.

    Attributes
    ----------
    config: dict
        The collected configuration (customer, cloud, domain, ...).
    kubeconfig_path: str | None
        Path to the kubeconfig file written by Phase 1.
    infrastructure_deployed / secrets_generated / repositories_configured
    / infra_services_deployed / data_services_deployed / deployment_finalized: bool
        Phase-completion flags, one per phase.
    deployed_services: dict
        Per-service metadata::

            {
                "infrastructure_services": {"cert-manager": {...}, ...},
                "data_services": {"airbyte": {...}, ...},
            }
    """

    PHASE_FLAGS = (
        "infrastructure_deployed",
        "secrets_generated",
        "repositories_configured",
        "infra_services_deployed",
        "data_services_deployed",
        "deployment_finalized",
    )

    def __init__(self, path: str = "cli/state/deployment_state.json", record_progress: bool = True) -> None:
        self.path = path
        self.record_progress = record_progress
        self.config: dict[str, Any] = {}
        self.kubeconfig_path: str | None = None
        self.infrastructure_deployed = False
        self.secrets_generated = False
        self.repositories_configured = False
        self.infra_services_deployed = False
        self.data_services_deployed = False
        self.deployment_finalized = False
        # Individual service deployment tracking
        self.deployed_services: dict[str, dict[str, dict[str, Any]]] = {
            "infrastructure_services": {},
            "data_services": {},
        }

    # ------------------------------------------------------------------ I/O

    def save_state(self, filename: str | None = None) -> None:
        """Save the state as JSON to ``filename``, or to the file it was loaded from.

        With ``record_progress`` off (generate-only), only the collected
        configuration is kept: phase flags, kubeconfig and per-service records
        stay empty so a later real deployment starts from phase 1.
        """
        filename = filename or self.path
        Path(filename).parent.mkdir(parents=True, exist_ok=True)

        state_data = {
            "config": self.config,
            "kubeconfig_path": self.kubeconfig_path,
            "infrastructure_deployed": self.infrastructure_deployed,
            "secrets_generated": self.secrets_generated,
            "repositories_configured": self.repositories_configured,
            "infra_services_deployed": self.infra_services_deployed,
            "data_services_deployed": self.data_services_deployed,
            "deployment_finalized": self.deployment_finalized,
            "deployed_services": self.deployed_services,
        }
        if not self.record_progress:
            state_data.update(
                {flag: False for flag in self.PHASE_FLAGS},
                kubeconfig_path=None,
                deployed_services={"infrastructure_services": {}, "data_services": {}},
            )
        with open(filename, "w") as f:
            json.dump(state_data, f, indent=2)

    def load_state(self, filename: str | None = None) -> None:
        """Load state from ``filename`` if it exists; otherwise keep defaults.

        Later ``save_state()`` calls without a filename write back to ``filename``.
        """
        filename = filename or self.path
        self.path = filename
        if not Path(filename).exists():
            return
        with open(filename, "r") as f:
            state_data = json.load(f)
        # Migrate legacy data-service keys (one-shot, idempotent).
        state_data = migrate_legacy_keys(state_data)
        self.config = state_data.get("config", {})
        self.kubeconfig_path = state_data.get("kubeconfig_path")
        self.infrastructure_deployed = state_data.get("infrastructure_deployed", False)
        self.secrets_generated = state_data.get("secrets_generated", False)
        self.repositories_configured = state_data.get("repositories_configured", False)
        self.infra_services_deployed = state_data.get("infra_services_deployed", False)
        self.data_services_deployed = state_data.get("data_services_deployed", False)
        self.deployment_finalized = state_data.get("deployment_finalized", False)
        self.deployed_services = state_data.get(
            "deployed_services",
            {"infrastructure_services": {}, "data_services": {}},
        )

    # ---------------------------------------------------------------- service metadata

    def mark_service_deployed(
        self,
        service_type: str,
        service_name: str,
        deployment_info: dict | None = None,
    ) -> None:
        """Mark a single service as deployed (records timestamp + info)."""
        if service_type not in self.deployed_services:
            self.deployed_services[service_type] = {}
        self.deployed_services[service_type][service_name] = {
            "deployed": True,
            "deployed_at": datetime.now().isoformat(),
            "deployment_info": deployment_info or {},
        }

    def mark_service_failed(self, service_type: str, service_name: str, reason: str = "") -> None:
        """Record that a service failed in this run, so a re-run retries it."""
        if service_type not in self.deployed_services:
            self.deployed_services[service_type] = {}
        self.deployed_services[service_type][service_name] = {
            "deployed": False,
            "failed": True,
            "failed_at": datetime.now().isoformat(),
            "error": reason[:500],
        }

    def mark_service_started(self, service_type: str, service_name: str) -> None:
        """Record an attempt before deploying; an interrupted run leaves it unfinished, not deployed."""
        self.mark_service_failed(service_type, service_name, "deployment started but did not finish")

    def is_service_failed(self, service_type: str, service_name: str) -> bool:
        """True if the service's last recorded run failed."""
        return bool(self.deployed_services.get(service_type, {}).get(service_name, {}).get("failed", False))

    def is_service_deployed(self, service_type: str, service_name: str) -> bool:
        """True if the given service was already marked deployed."""
        return bool(
            self.deployed_services.get(service_type, {})
            .get(service_name, {})
            .get("deployed", False)
        )


# ---------------------------------------------------------------------------
# Secrets store (per-customer, on disk, survives reboots)
# ---------------------------------------------------------------------------
# Anything secret-bearing that must survive a reboot of the deployer host
# lives under ``cli/state/secrets/`` (git-ignored). The directory is
# created with ``0o700``; every file written here is ``0o600``.
#
# Public surface
# --------------
# - :func:`vault_structure_path` — absolute path to the per-customer
#   vault structure JSON used by every deployer that reads generated
#   secrets.
# - :func:`scratch_path` — path for short-lived intermediates (Snowflake
#   keys, ...) that must survive a process
#   crash but should be cleaned up at deploy end.
# - :func:`record` / :func:`mark_phase_used` / :func:`cleanup` — tiny
#   manifest that tracks which files belong to which customer and which
#   phases still need them, so the final-phase cleanup can safely
#   delete them.
# - :envvar:`FAST2DEV_SECRETS_DIR` — overrides the secrets directory
#   (mostly for tests).


_HERE: Final[Path] = Path(__file__).resolve().parent


def _resolve_secrets_dir() -> Path:
    """Default: ``cli/state/secrets/``. Override with ``FAST2DEV_SECRETS_DIR``.

    Re-read each call so test runs (and rebind) work without module
    reload gymnastics.
    """
    override = os.environ.get("FAST2DEV_SECRETS_DIR")
    if override:
        return Path(override).expanduser()
    return _HERE / "state" / "secrets"


def secrets_dir() -> Path:
    """Live SECRETS_DIR — uses current env, not import-time capture."""
    return _resolve_secrets_dir()


def _vault_filename(customer: str) -> str:
    return f"{customer}_customer_vault_structure.json"


def vault_structure_path(customer: str) -> Path:
    """Absolute path of the per-customer vault structure JSON."""
    return secrets_dir() / _vault_filename(customer)


def scratch_path(name: str, customer: str | None = None) -> Path:
    """Path for short-lived intermediates under ``cli/state/secrets/``."""
    if customer:
        return secrets_dir() / f"{customer}_{name}"
    return secrets_dir() / name


def _manifest_path() -> Path:
    return secrets_dir() / "secrets_manifest.json"


_MANIFEST: Final[Path] = _manifest_path()

_PHASE_ORDER: Final[tuple[str, ...]] = (
    "infrastructure_deployed",
    "secrets_generated",
    "repositories_configured",
    "infra_services_deployed",
    "data_services_deployed",
    "deployment_finalized",
)


def _load_manifest() -> dict:
    mp = _manifest_path()
    if not mp.exists():
        return {}
    try:
        with mp.open("r") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_manifest(manifest: dict) -> None:
    mp = _manifest_path()
    secrets_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(
        str(mp),
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        0o600,
    )
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(manifest, f, indent=2)


def record(customer: str, file: Path, phases_remaining: list[str]) -> None:
    """Track a secrets file as still in use."""
    manifest = _load_manifest()
    manifest[str(file)] = {
        "customer": customer,
        "phases_remaining": list(phases_remaining),
    }
    _save_manifest(manifest)


def mark_phase_used(customer: str, current_phase: str, file: Path | None = None) -> None:
    """Drop ``current_phase`` from each tracked file's remaining list."""
    manifest = _load_manifest()
    changed = False
    for path, meta in manifest.items():
        if meta.get("customer") != customer:
            continue
        if file is not None and Path(path) != file:
            continue
        phases = meta.get("phases_remaining", [])
        if current_phase in phases:
            phases.remove(current_phase)
            meta["phases_remaining"] = phases
            changed = True
    if changed:
        _save_manifest(manifest)


def cleanup(customer: str, everything: bool = False) -> list[Path]:
    """Delete this customer's secret files whose phases are exhausted.

    ``everything`` deletes all of them, plus the generated secrets file, once a
    deployment is finalized or a new deployment starts."""
    manifest = _load_manifest()
    removed: list[Path] = []
    if everything:
        for meta in manifest.values():
            if meta.get("customer") == customer:
                meta["phases_remaining"] = []
        structure = vault_structure_path(customer)
        manifest.setdefault(str(structure), {"customer": customer, "phases_remaining": []})
    survivors: dict[str, dict] = {}
    for path_str, meta in manifest.items():
        if meta.get("customer") != customer:
            survivors[path_str] = meta
            continue
        remaining = meta.get("phases_remaining", [])
        if remaining:
            survivors[path_str] = meta
            continue
        p = Path(path_str)
        try:
            if p.exists():
                p.unlink()
                removed.append(p)
        except OSError:
            survivors[path_str] = meta
    _save_manifest(survivors)
    return removed


def init_secrets_dir() -> Path:
    """Ensure ``secrets_dir()`` exists with mode 0o700."""
    sd = secrets_dir()
    sd.mkdir(parents=True, exist_ok=True, mode=0o700)
    return sd
