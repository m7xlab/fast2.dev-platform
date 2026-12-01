import asyncio
import time

from app.services import presence


def _run(coro):
    return asyncio.run(coro)


def test_counts_unique_people_seen_recently(monkeypatch):
    async def no_redis():
        return None

    monkeypatch.setattr(presence.cache, "_get_redis", no_redis)
    monkeypatch.setattr(presence, "_last_mark", {})
    monkeypatch.setattr(presence, "_local_seen", {})

    _run(presence.mark_seen("alice"))
    _run(presence.mark_seen("alice"))
    _run(presence.mark_seen("bob"))
    presence._local_seen["carol"] = time.time() - presence.ONLINE_WINDOW - 1

    assert _run(presence.online_count()) == 2
