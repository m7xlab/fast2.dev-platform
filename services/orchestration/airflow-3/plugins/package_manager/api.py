"""FastAPI router for the package manager plugin."""
from __future__ import annotations

import logging
import os
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List

from fastapi import APIRouter, Body, HTTPException, status
from kubernetes import client, config
from kubernetes.client.rest import ApiException

from package_manager.auth import RequirePluginAdmin
from package_manager.k8s_rollout import rollout_restart, rollout_state, snapshot_components

# Cache the kubectl-derived rollout state so the frontend's 5s polling doesn't
# shell out to kubectl on every request.
_rollout_cache: Dict[str, Any] = {"data": None, "expires_at": 0.0}
ROLLOUT_CACHE_TTL_SECONDS = 5

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["package_manager"])

CONFIGMAP_NAME = "airflow-config-pypi"
NAMESPACE = os.getenv(
    "AIRFLOW__KUBERNETES_ENVIRONMENT_VARIABLES__AIRFLOW_NAMESPACE",
    "data-orchestration",
)

ANNOTATION_PREV_REQS = "fast2dev/previous-requirements"
ANNOTATION_MODIFIED_BY = "fast2dev/last-modified-by"
ANNOTATION_MODIFIED_AT = "fast2dev/last-modified-at"

TOKEN_TTL = timedelta(hours=1)
ALLOWED_OPERATIONS = ("add", "remove", "update", "rollback")

_operation_tokens: Dict[str, Dict[str, Any]] = {}


def _core_v1() -> client.CoreV1Api:
    try:
        config.load_incluster_config()
        return client.CoreV1Api()
    except Exception as exc:
        logger.error("Failed to initialise in-cluster Kubernetes client: %s", exc)
        raise HTTPException(status_code=500, detail="Cannot reach Kubernetes API") from exc


def _validate_package_name(pkg: str) -> bool:
    if not pkg or not isinstance(pkg, str):
        return False
    return len(pkg.strip()) > 0 and " " not in pkg


def _extract_package_name(pkg: str) -> str:
    return (
        pkg.split("==")[0].split(">=")[0].split("<=")[0].split(">")[0]
        .split("<")[0].split("~=")[0].split("!=")[0].strip()
    )


def _read_configmap(v1: client.CoreV1Api):
    try:
        return v1.read_namespaced_config_map(CONFIGMAP_NAME, NAMESPACE)
    except ApiException as exc:
        logger.error("ConfigMap read failed: %s", exc)
        raise HTTPException(status_code=404, detail=f"ConfigMap {CONFIGMAP_NAME} not found") from exc


def _parse_packages(configmap) -> List[str]:
    raw = (configmap.data or {}).get("requirements.txt", "")
    return [line.strip() for line in raw.split("\n") if line.strip()]


def _clean_expired_tokens() -> None:
    now = datetime.now()
    expired = [t for t, d in _operation_tokens.items() if d["expires_at"] <= now]
    for t in expired:
        _operation_tokens.pop(t, None)


def _issue_token(operation: str, package: str, user: str) -> str:
    _clean_expired_tokens()
    token = secrets.token_urlsafe(32)
    _operation_tokens[token] = {
        "operation": operation,
        "package": package,
        "user": user,
        "expires_at": datetime.now() + TOKEN_TTL,
    }
    logger.info("Issued %s token for '%s' to '%s'", operation, package, user)
    return token


def _consume_token(token: str, operation: str, package: str, user: str) -> None:
    data = _operation_tokens.pop(token, None)
    if data is None:
        raise HTTPException(status_code=403, detail="Invalid or expired token")
    if (
        data["operation"] != operation
        or data["package"] != package
        or data["user"] != user
        or data["expires_at"] <= datetime.now()
    ):
        raise HTTPException(status_code=403, detail="Token does not match operation")


def _commit_change(v1: client.CoreV1Api, configmap, packages: List[str]) -> Dict[str, Any]:
    previous_state = snapshot_components(NAMESPACE)
    previous_requirements = (configmap.data or {}).get("requirements.txt", "")

    annotations = configmap.metadata.annotations or {}
    annotations[ANNOTATION_PREV_REQS] = previous_requirements
    configmap.metadata.annotations = annotations

    if configmap.data is None:
        configmap.data = {}
    configmap.data["requirements.txt"] = "\n".join(packages)

    v1.patch_namespaced_config_map(CONFIGMAP_NAME, NAMESPACE, configmap)
    restarted = rollout_restart(NAMESPACE)

    return {
        "previous_requirements": [
            p.strip() for p in previous_requirements.split("\n") if p.strip()
        ],
        "previous_state": previous_state,
        "restarted": restarted,
    }


def _audit(operation: str, user: str, package: str) -> None:
    logger.warning("Package %s by '%s' (package='%s')", operation, user, package)


@router.get("/packages")
def list_packages(user: RequirePluginAdmin) -> Dict[str, Any]:
    v1 = _core_v1()
    configmap = _read_configmap(v1)
    packages = _parse_packages(configmap)
    annotations = configmap.metadata.annotations or {}
    previous = annotations.get(ANNOTATION_PREV_REQS, "")
    return {
        "packages": packages,
        "previous_requirements": [p.strip() for p in previous.split("\n") if p.strip()],
        "last_modified_by": annotations.get(ANNOTATION_MODIFIED_BY, ""),
        "last_modified_at": annotations.get(ANNOTATION_MODIFIED_AT, ""),
    }


@router.get("/status")
def get_status(user: RequirePluginAdmin) -> Dict[str, Any]:
    now = datetime.now().timestamp()
    if _rollout_cache["data"] is not None and now < _rollout_cache["expires_at"]:
        return _rollout_cache["data"]
    data = rollout_state(NAMESPACE)
    _rollout_cache["data"] = data
    _rollout_cache["expires_at"] = now + ROLLOUT_CACHE_TTL_SECONDS
    return data


@router.post("/generate_token")
def generate_token(
    user: RequirePluginAdmin,
    operation: str = Body(..., embed=True),
    package: str = Body(..., embed=True),
) -> Dict[str, Any]:
    if operation not in ALLOWED_OPERATIONS:
        raise HTTPException(status_code=400, detail=f"Invalid operation: {operation}")
    if not _validate_package_name(package):
        raise HTTPException(status_code=400, detail="Invalid package name")
    token = _issue_token(operation, package, user)
    return {"token": token, "expires_in": int(TOKEN_TTL.total_seconds())}


@router.post("/add")
def add_package(
    user: RequirePluginAdmin,
    package: str = Body(..., embed=True),
    token: str = Body(..., embed=True),
) -> Dict[str, Any]:
    if not _validate_package_name(package):
        raise HTTPException(status_code=400, detail="Invalid package name")
    _consume_token(token, "add", package, user)

    v1 = _core_v1()
    configmap = _read_configmap(v1)
    packages = _parse_packages(configmap)
    if package in packages:
        raise HTTPException(status_code=400, detail="Package already installed")
    packages.append(package)
    _audit("added", user, package)
    result = _commit_change(v1, configmap, packages)
    return {"success": True, "message": f"Package {package} added; components restarting (rolling)", **result}


@router.post("/remove")
def remove_package(
    user: RequirePluginAdmin,
    package: str = Body(..., embed=True),
    token: str = Body(..., embed=True),
) -> Dict[str, Any]:
    if not _validate_package_name(package):
        raise HTTPException(status_code=400, detail="Invalid package name")
    _consume_token(token, "remove", package, user)

    v1 = _core_v1()
    configmap = _read_configmap(v1)
    packages = _parse_packages(configmap)
    if package not in packages:
        raise HTTPException(status_code=404, detail="Package not found")
    packages.remove(package)
    _audit("removed", user, package)
    result = _commit_change(v1, configmap, packages)
    return {"success": True, "message": f"Package {package} removed; components restarting (rolling)", **result}


@router.post("/update")
def update_package(
    user: RequirePluginAdmin,
    old_package: str = Body(..., embed=True),
    new_package: str = Body(..., embed=True),
    token: str = Body(..., embed=True),
) -> Dict[str, Any]:
    if not _validate_package_name(old_package) or not _validate_package_name(new_package):
        raise HTTPException(status_code=400, detail="Invalid package name")
    if _extract_package_name(old_package) != _extract_package_name(new_package):
        raise HTTPException(status_code=400, detail="Cannot change package name during update")
    _consume_token(token, "update", old_package, user)

    v1 = _core_v1()
    configmap = _read_configmap(v1)
    packages = _parse_packages(configmap)
    if old_package not in packages:
        raise HTTPException(status_code=404, detail="Package not found")
    packages[packages.index(old_package)] = new_package
    _audit(f"updated {old_package} -> {new_package}", user, old_package)
    result = _commit_change(v1, configmap, packages)
    return {
        "success": True,
        "message": f"Package {old_package} updated to {new_package}; components restarting (rolling)",
        **result,
    }


@router.post("/rollback")
def rollback(
    user: RequirePluginAdmin,
    token: str = Body(..., embed=True),
) -> Dict[str, Any]:
    _consume_token(token, "rollback", "requirements", user)

    v1 = _core_v1()
    configmap = _read_configmap(v1)
    previous = (configmap.metadata.annotations or {}).get(ANNOTATION_PREV_REQS)
    if previous is None:
        raise HTTPException(status_code=404, detail="No previous state to roll back to")
    packages = [line.strip() for line in previous.split("\n") if line.strip()]
    _audit("rolled back", user, "requirements")
    result = _commit_change(v1, configmap, packages)
    return {"success": True, "message": "Rolled back to previous requirements; components restarting (rolling)", **result}
