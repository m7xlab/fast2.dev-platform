"""Data streaming (Apache SeaTunnel Zeta): availability gate shared by nav, modules and the API."""
from __future__ import annotations

from app.config import settings


def streaming_available() -> bool:
    return bool(settings.streaming_enabled) and bool(settings.seatunnel_internal_url)
