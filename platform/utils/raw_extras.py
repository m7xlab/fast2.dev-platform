"""Helpers for the ``kube-core/raw`` "extras" helm releases.

Several deployers render provider-specific manifests (ExternalSecrets,
ClusterIssuers, ...) into a values file and install them with the
generic ``kube-core/raw`` chart. Some providers need no extra objects
(e.g. Google Cloud DNS via Workload Identity), so the template renders
``manifests: []``. kube-core/raw cannot install an empty list (it fails
with ``.data.manifests: expected string``), so callers skip the release.
"""

from __future__ import annotations

import logging

import yaml

logger = logging.getLogger(__name__)


def raw_values_have_manifests(values_path: str) -> bool:
    """True if the rendered kube-core/raw values file has any manifest."""
    try:
        with open(values_path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        return False
    manifests = data.get("manifests") if isinstance(data, dict) else None
    has = bool(manifests)
    if not has:
        logger.info(
            "No extra manifests rendered in %s; skipping kube-core/raw release.",
            values_path,
        )
    return has
