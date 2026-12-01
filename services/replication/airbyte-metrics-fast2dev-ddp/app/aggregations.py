"""Per-source->destination aggregations computed with pandas."""
from __future__ import annotations

import logging
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)


def _safe_str(value: Any, default: str = "unknown") -> str:
    """Coerce a label value to a non-empty Prometheus-safe string."""
    if value is None:
        return default
    text = str(value).strip()
    return text[:200] if text else default


def compute_pair_aggregations(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate per-attempt rows into one record per source->destination pair.

    Returns: list of dicts with source_connector_name, destination_connector_name,
    total_attempts, succeeded, failed, success_rate, volume_rows, volume_bytes,
    duration_p50, duration_p95, duration_p99.
    """
    if not rows:
        return []

    frame = pd.DataFrame(rows)
    numeric_columns = [
        "attempt_succeeded",
        "attempt_succeeded_first",
        "attempt_failed",
        "attempt_running",
        "attempt_cancelled",
        "volume_rows",
        "volume_bytes",
        "attempt_duration",
    ]
    for column in numeric_columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce").fillna(0)

    frame["source_connector_name"] = frame.get("source_connector_name", "unknown").map(_safe_str)
    frame["destination_connector_name"] = frame.get("destination_connector_name", "unknown").map(_safe_str)
    frame["duration_quantile_input"] = frame["attempt_duration"].astype(float)

    grouped = frame.groupby(
        ["source_connector_name", "destination_connector_name"], dropna=False, as_index=False
    ).agg(
        total_attempts=("sync_unique_key", "count"),
        succeeded=("attempt_succeeded", "sum"),
        succeeded_first=("attempt_succeeded_first", "sum"),
        failed=("attempt_failed", "sum"),
        running=("attempt_running", "sum"),
        cancelled=("attempt_cancelled", "sum"),
        volume_rows=("volume_rows", "sum"),
        volume_bytes=("volume_bytes", "sum"),
    )

    quantiles = frame.groupby(
        ["source_connector_name", "destination_connector_name"], dropna=False
    )["duration_quantile_input"].quantile([0.5, 0.95, 0.99]).unstack(level=-1)
    quantiles.columns = [f"duration_p{int(q * 100)}" for q in [0.5, 0.95, 0.99]]
    quantiles = quantiles.reset_index()

    merged = grouped.merge(quantiles, on=["source_connector_name", "destination_connector_name"], how="left")
    totals = merged["total_attempts"].replace(0, pd.NA)
    merged["success_rate"] = (merged["succeeded"] / totals).fillna(0.0).clip(lower=0.0, upper=1.0)
    merged["success_rate_first"] = (merged["succeeded_first"] / totals).fillna(0.0).clip(lower=0.0, upper=1.0)

    output_columns = [
        "source_connector_name",
        "destination_connector_name",
        "total_attempts",
        "succeeded",
        "succeeded_first",
        "failed",
        "running",
        "cancelled",
        "volume_rows",
        "volume_bytes",
        "duration_p50",
        "duration_p95",
        "duration_p99",
        "success_rate",
        "success_rate_first",
    ]
    return [
        {
            "source_connector_name": _safe_str(row.get("source_connector_name")),
            "destination_connector_name": _safe_str(row.get("destination_connector_name")),
            "total_attempts": int(row.get("total_attempts", 0)),
            "succeeded": int(row.get("succeeded", 0)),
            "succeeded_first": int(row.get("succeeded_first", 0)),
            "failed": int(row.get("failed", 0)),
            "running": int(row.get("running", 0)),
            "cancelled": int(row.get("cancelled", 0)),
            "volume_rows": int(row.get("volume_rows", 0)),
            "volume_bytes": int(row.get("volume_bytes", 0)),
            "duration_p50": float(row.get("duration_p50", 0.0) or 0.0),
            "duration_p95": float(row.get("duration_p95", 0.0) or 0.0),
            "duration_p99": float(row.get("duration_p99", 0.0) or 0.0),
            "success_rate": float(row.get("success_rate", 0.0) or 0.0),
            "success_rate_first": float(row.get("success_rate_first", 0.0) or 0.0),
        }
        for row in merged[output_columns].to_dict(orient="records")
    ]