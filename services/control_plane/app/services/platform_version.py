"""Installed platform version compared with the releases published on GitHub."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.config import settings

logger = logging.getLogger("control_plane.platform_version")

_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_SECURITY_FIX_RE = re.compile(r"^\s*[*-]\s+\*\*security:\*\*", re.IGNORECASE)
_OUTDATED_RELEASES = 3
_OUTDATED_DAYS = 90
_ERROR_RETRY_SECONDS = 900


def parse_version(value: str | None) -> Optional[tuple[int, int, int]]:
    match = _TAG_RE.match((value or "").strip())
    if not match:
        return None
    return int(match[1]), int(match[2]), int(match[3])


def has_security_fix(body: str | None) -> bool:
    section = ""
    for line in (body or "").splitlines():
        if line.startswith("#"):
            section = line.lstrip("#").strip().lower()
            continue
        if section == "bug fixes" and _SECURITY_FIX_RE.match(line):
            return True
    return False


@dataclass
class Release:
    version: tuple[int, int, int]
    tag: str
    url: str
    published_at: Optional[datetime]
    security: bool


@dataclass
class _Cache:
    releases: list[Release] = field(default_factory=list)
    fetched_at: float = 0.0
    checked_at: Optional[datetime] = None
    error: Optional[str] = None


_cache = _Cache()
_lock = asyncio.Lock()


def _parse_time(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_releases(payload: list[dict[str, Any]]) -> list[Release]:
    releases = []
    for item in payload:
        if item.get("draft") or item.get("prerelease"):
            continue
        tag = item.get("tag_name") or ""
        version = parse_version(tag)
        if version is None or not tag.startswith("v"):
            continue
        releases.append(
            Release(
                version=version,
                tag=tag,
                url=item.get("html_url") or "",
                published_at=_parse_time(item.get("published_at")),
                security=has_security_fix(item.get("body")),
            )
        )
    releases.sort(key=lambda r: r.version, reverse=True)
    return releases


async def _fetch_releases() -> list[Release]:
    url = f"{settings.version_check_api_url.rstrip('/')}/repos/{settings.version_check_repo}/releases"
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            url,
            params={"per_page": 100},
            headers={"Accept": "application/vnd.github+json", "User-Agent": "fast2dev-control-plane"},
        )
        resp.raise_for_status()
        return parse_releases(resp.json())


async def _releases() -> _Cache:
    async with _lock:
        age = time.monotonic() - _cache.fetched_at
        ttl = _ERROR_RETRY_SECONDS if _cache.error else settings.version_check_ttl_seconds
        if _cache.fetched_at and age < ttl:
            return _cache
        try:
            _cache.releases = await _fetch_releases()
            _cache.error = None
            _cache.checked_at = datetime.now(timezone.utc)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("release check failed: %s", exc)
            _cache.error = "Could not reach the release server."
        _cache.fetched_at = time.monotonic()
        return _cache


def reset_cache() -> None:
    global _cache
    _cache = _Cache()


def evaluate(installed: str, releases: list[Release], now: datetime) -> dict[str, Any]:
    current = parse_version(installed)
    latest = releases[0] if releases else None
    result: dict[str, Any] = {
        "installed": installed or None,
        "latest": latest.tag.lstrip("v") if latest else None,
        "latest_url": latest.url if latest else None,
        "latest_published_at": latest.published_at.isoformat() if latest and latest.published_at else None,
        "behind": 0,
        "security": False,
        "level": "unknown" if current is None or latest is None else "current",
    }
    if current is None or latest is None:
        return result
    newer = [r for r in releases if r.version > current]
    result["behind"] = len(newer)
    if not newer:
        return result
    result["security"] = any(r.security for r in newer)
    oldest_missed = newer[-1].published_at
    days_behind = (now - oldest_missed).days if oldest_missed else 0
    if result["security"]:
        result["level"] = "security"
    elif len(newer) >= _OUTDATED_RELEASES or days_behind >= _OUTDATED_DAYS:
        result["level"] = "outdated"
    else:
        result["level"] = "update"
    return result


async def platform_version_status() -> dict[str, Any]:
    installed = settings.platform_version.strip().lstrip("v")
    base: dict[str, Any] = {
        "check_enabled": settings.version_check_enabled,
        "releases_url": f"https://github.com/{settings.version_check_repo}/releases",
        "checked_at": None,
        "error": None,
    }
    if not settings.version_check_enabled:
        return {**base, **evaluate(installed, [], datetime.now(timezone.utc))}
    cache = await _releases()
    base["checked_at"] = cache.checked_at.isoformat() if cache.checked_at else None
    base["error"] = cache.error
    return {**base, **evaluate(installed, cache.releases, datetime.now(timezone.utc))}
