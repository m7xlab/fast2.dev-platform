"""Query in-cluster Prometheus for the control-plane home snapshot."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger("control_plane.prometheus")


class PrometheusClient:
    def __init__(self, base_url: str, timeout_seconds: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def query(self, expr: str) -> list[tuple[dict[str, str], float]]:
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            return await self._query_with(client, expr)

    async def query_many(self, exprs: dict[str, str]) -> dict[str, list[tuple[dict[str, str], float]]]:
        keys = list(exprs.keys())
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            semaphore = asyncio.Semaphore(6)

            async def _one(key: str) -> list[tuple[dict[str, str], float]]:
                async with semaphore:
                    try:
                        return await self._query_with(client, exprs[key])
                    except Exception as exc:
                        logger.warning(
                            "prometheus query failed expr=%s exception=%s",
                            exprs[key][:120],
                            exc.__class__.__name__,
                        )
                        return []

            results = await asyncio.gather(*[_one(key) for key in keys])
        return {key: rows for key, rows in zip(keys, results, strict=True)}

    async def _query_with(
        self,
        client: httpx.AsyncClient,
        expr: str,
    ) -> list[tuple[dict[str, str], float]]:
        url = f"{self.base_url}/api/v1/query"
        response = await client.get(url, params={"query": expr})
        response.raise_for_status()
        payload = response.json()
        if payload.get("status") != "success":
            raise RuntimeError(payload.get("error", "prometheus query unsuccessful"))
        rows: list[tuple[dict[str, str], float]] = []
        for item in payload.get("data", {}).get("result", []):
            metric = {str(k): str(v) for k, v in (item.get("metric") or {}).items()}
            raw = item.get("value", [None, None])[1]
            try:
                rows.append((metric, float(raw)))
            except (TypeError, ValueError):
                continue
        return rows

    async def query_range(
        self,
        expr: str,
        start: float,
        end: float,
        step: str = "1d",
    ) -> list[tuple[dict[str, str], list[tuple[float, float]]]]:
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            response = await client.get(
                f"{self.base_url}/api/v1/query_range",
                params={"query": expr, "start": start, "end": end, "step": step},
            )
            response.raise_for_status()
            payload = response.json()
        if payload.get("status") != "success":
            raise RuntimeError(payload.get("error", "prometheus query unsuccessful"))
        rows: list[tuple[dict[str, str], list[tuple[float, float]]]] = []
        for item in payload.get("data", {}).get("result", []):
            metric = {str(k): str(v) for k, v in (item.get("metric") or {}).items()}
            points: list[tuple[float, float]] = []
            for ts, raw in item.get("values") or []:
                try:
                    points.append((float(ts), float(raw)))
                except (TypeError, ValueError):
                    continue
            rows.append((metric, points))
        return rows


def scalar(rows: list[tuple[dict[str, str], float]] | None) -> float | None:
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0][1]
    return sum(value for _metric, value in rows)


def ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return max(0.0, min(1.0, numerator / denominator))
