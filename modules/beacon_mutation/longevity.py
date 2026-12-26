"""Lineage and longitudinal measurement helpers for beacon mutation matrix rows.

A single clean row proves nothing about longevity: the same recipe must be
observed repeatedly on the same sensor/version/policy/runtime before its
behaviour can be treated as stable. This module gives each matrix observation
a stable lineage (recipe fingerprint, sensor signature, series id and
observation id), groups observations into series clusters and states the
lineage boundary caveat shared by JSON output, summaries and Markdown.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

LINEAGE_FIELDS = (
    "seed",
    "change_surfaces",
    "build_metadata",
    "recipe_fingerprint",
    "series_id",
    "observation_id",
    "parent_observation_id",
    "sensor_signature",
)
SENSOR_DIMENSIONS = (
    "technique",
    "sensor",
    "platform",
    "version",
    "policy",
    "cloud_connectivity",
    "runtime",
    "detection_surface",
)
LINEAGE_CLUSTER_BOUNDARY = (
    "lineage cluster: observations sharing recipe_fingerprint and sensor_signature form one "
    "series; judge longevity from the cluster, never from a single row"
)


def _digest(payload: Any, size: int = 16) -> str:
    """Return a stable short SHA-256 over a canonical JSON payload."""
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:size]


def sensor_signature(row: Mapping[str, Any] | None) -> str:
    """Return the stable sensor identity digest for one matrix row."""
    data = row or {}
    dimensions = {key: str(data.get(key, "") or "") for key in SENSOR_DIMENSIONS}
    if not any(dimensions.values()):
        return ""
    return _digest(dimensions)


def recipe_fingerprint(recipe_id: str, seed: str = "", mapping: Mapping[str, Any] | None = None) -> str:
    """Return a stable fingerprint for one recipe and seed identity."""
    if mapping:
        return _digest(dict(mapping), 16)
    return _digest({"recipe_id": str(recipe_id or ""), "seed": str(seed or "")}, 16)


def observation_id(
    run_id: str,
    candidate_id: str,
    attempt_index: int,
    fingerprint: str,
    measured_at: str = "",
) -> str:
    """Return a stable observation identifier for one matrix row."""
    return _digest(
        {
            "run_id": str(run_id or ""),
            "candidate_id": str(candidate_id or ""),
            "attempt_index": int(attempt_index or 0),
            "recipe_fingerprint": str(fingerprint or ""),
            "measured_at": str(measured_at or ""),
        },
        20,
    )


def series_id(fingerprint: str, sensor: str) -> str:
    """Return the series identifier for a recipe on one sensor identity."""
    return _digest({"recipe_fingerprint": str(fingerprint or ""), "sensor_signature": str(sensor or "")}, 16)


def lineage_fields(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the v2 lineage fields preserved from a record or derived safely.

    Args:
        record: Report candidate record containing optional ``decision.matrix``.

    Returns:
        Mapping with every key in :data:`LINEAGE_FIELDS`.
    """
    decision = record.get("decision") if isinstance(record.get("decision"), Mapping) else {}
    matrix = decision.get("matrix") if isinstance(decision.get("matrix"), Mapping) else {}
    evidence = decision.get("evidence") if isinstance(decision.get("evidence"), Mapping) else {}
    candidate_evidence = evidence.get("candidate") if isinstance(evidence.get("candidate"), Mapping) else {}
    recipe_id = str(record.get("recipe_id", "") or matrix.get("recipe_id", "") or "")
    seed = str(record.get("seed", "") or matrix.get("seed", "") or candidate_evidence.get("seed", "") or "")
    fingerprint = str(
        record.get("recipe_fingerprint", "")
        or matrix.get("recipe_fingerprint", "")
        or recipe_fingerprint(recipe_id, seed)
    )
    sensor = str(record.get("sensor_signature", "") or matrix.get("sensor_signature", "") or sensor_signature(matrix))
    run_id = str(record.get("run_id", "") or matrix.get("run_id", "") or "")
    candidate_id = str(record.get("candidate_id", "") or matrix.get("candidate_id", "") or "")
    attempt_index = record.get("attempt_index", matrix.get("attempt_index", 0))
    measured_at = str(matrix.get("measured_at", "") or record.get("measured_at", "") or "")
    return {
        "seed": seed,
        "change_surfaces": list(record.get("change_surfaces") or matrix.get("change_surfaces") or []),
        "build_metadata": dict(record.get("build_metadata") or matrix.get("build_metadata") or {}),
        "recipe_fingerprint": fingerprint,
        "sensor_signature": sensor,
        "series_id": str(record.get("series_id", "") or matrix.get("series_id", "") or series_id(fingerprint, sensor)),
        "observation_id": str(
            record.get("observation_id", "")
            or matrix.get("observation_id", "")
            or observation_id(run_id, candidate_id, int(attempt_index or 0), fingerprint, measured_at)
        ),
        "parent_observation_id": str(
            record.get("parent_observation_id", "") or matrix.get("parent_observation_id", "") or ""
        ),
    }


def lineage_clusters(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Group matrix rows by series id into lineage clusters.

    Args:
        rows: Matrix rows (v1 rows derive lineage fields on the fly).

    Returns:
        Clusters sorted by series id with observation, clean and promotable
        counts plus first/last measurement timestamps.
    """
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        fields = {key: row.get(key) for key in LINEAGE_FIELDS if row.get(key) not in (None, "")}
        if not fields.get("series_id"):
            fields = lineage_fields({"decision": {"matrix": dict(row)}, **dict(row)})
        key = str(fields.get("series_id", "") or "")
        bucket = buckets.setdefault(
            key,
            {
                "series_id": key,
                "recipe_fingerprint": str(fields.get("recipe_fingerprint", "") or ""),
                "sensor_signature": str(fields.get("sensor_signature", "") or ""),
                "observations": 0,
                "clean_observations": 0,
                "promotable_observations": 0,
                "candidate_ids": [],
                "first_measured_at": "",
                "last_measured_at": "",
            },
        )
        bucket["observations"] += 1
        if str(row.get("verdict", "") or "") == "clean":
            bucket["clean_observations"] += 1
        if row.get("accepted"):
            bucket["promotable_observations"] += 1
        candidate = str(row.get("candidate_id", "") or "")
        if candidate and candidate not in bucket["candidate_ids"]:
            bucket["candidate_ids"].append(candidate)
        measured = str(row.get("measured_at", "") or "")
        if measured:
            if not bucket["first_measured_at"] or measured < bucket["first_measured_at"]:
                bucket["first_measured_at"] = measured
            if not bucket["last_measured_at"] or measured > bucket["last_measured_at"]:
                bucket["last_measured_at"] = measured
    return [buckets[key] for key in sorted(buckets)]


def longevity_summary(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Return a bounded longitudinal summary over matrix rows."""
    materialized = list(rows)
    clusters = lineage_clusters(materialized)
    return {
        "observations": len(materialized),
        "series": len(clusters),
        "repeated_series": sum(1 for cluster in clusters if cluster["observations"] > 1),
        "clusters": clusters,
    }


__all__ = [
    "LINEAGE_CLUSTER_BOUNDARY",
    "LINEAGE_FIELDS",
    "SENSOR_DIMENSIONS",
    "lineage_clusters",
    "lineage_fields",
    "longevity_summary",
    "observation_id",
    "recipe_fingerprint",
    "sensor_signature",
    "series_id",
]
