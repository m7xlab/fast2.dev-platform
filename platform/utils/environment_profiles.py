"""Sizing profiles per platform environment.

The deployer asks whether the platform is a ``production`` or a
``development`` environment. Each service deployer reads its block from
``cli/config/environment_profiles.yaml`` and exposes it to the chart
templates as ``size``.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

PRODUCTION = "production"
DEVELOPMENT = "development"
ENVIRONMENTS = (PRODUCTION, DEVELOPMENT)

PROFILES_PATH = Path(__file__).resolve().parent.parent / "cli" / "config" / "environment_profiles.yaml"


@lru_cache(maxsize=1)
def load_profiles() -> dict:
    with open(PROFILES_PATH, "r") as f:
        return yaml.safe_load(f) or {}


def resolve_environment(platform_environment: str | None, cloud_provider: str | None = None) -> str:
    """Return a valid environment name.

    Deployments created before the environment question existed have no
    value stored. They keep the sizing they were installed with:
    self-managed clusters were sized small, cloud clusters large.
    """
    if platform_environment:
        value = str(platform_environment).strip().lower()
        if value not in ENVIRONMENTS:
            raise ValueError(
                f"Unknown platform environment '{platform_environment}'. "
                f"Expected one of: {', '.join(ENVIRONMENTS)}"
            )
        return value
    if cloud_provider in ("self-managed", "onprem"):
        return DEVELOPMENT
    return PRODUCTION


def service_size(service: str, platform_environment: str | None, cloud_provider: str | None = None) -> dict:
    """Return the sizing block of ``service`` for the resolved environment."""
    environment = resolve_environment(platform_environment, cloud_provider)
    profiles = load_profiles()
    if service not in profiles:
        return {}
    block = profiles[service]
    if environment not in block:
        raise KeyError(f"Service '{service}' has no '{environment}' sizing profile in {PROFILES_PATH}")
    return dict(block[environment])
