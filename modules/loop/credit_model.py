"""Small interpretable model for campaign-level credit assignment.

Per-intent world-model rank deltas are sparse and noisy, so ranking uses a
shrinkage estimate grouped by action family and engagement phase with a
conservative prior. Pure functions over rows keep training offline and
testable without an ML runtime.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

DEFAULT_PRIOR_DELTA = 0.0
DEFAULT_PRIOR_WEIGHT = 5.0
MAX_ADJUSTMENT = 0.75
MIN_SAMPLES = 3
MODEL_SCHEMA = "lazyown.loop-credit-model/v1"


def _delta(row: Mapping[str, Any]) -> float:
    try:
        value = float(row.get("delta_rank", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) else 0.0


def _group_key(row: Mapping[str, Any]) -> tuple[str, str]:
    features = row.get("features") if isinstance(row.get("features"), Mapping) else {}
    family = str(features.get("action_family") or row.get("action_family") or "unknown")
    phase = str(features.get("phase") or row.get("phase") or "unknown")
    return family, phase


def shrinkage_estimate(
    deltas: Iterable[float],
    prior_mean: float = DEFAULT_PRIOR_DELTA,
    prior_weight: float = DEFAULT_PRIOR_WEIGHT,
) -> dict[str, Any]:
    """Return a Bayesian-style average shrunk toward the prior.

    Args:
        deltas: Observed per-intent rank changes.
        prior_mean: Prior expected rank delta.
        prior_weight: Pseudo-observation weight of the prior.

    Returns:
        Mapping with ``mean``, ``estimate``, ``samples`` and ``weight``.
    """
    values = [float(value) for value in deltas if isinstance(value, (int, float)) and math.isfinite(float(value))]
    count = len(values)
    if count == 0:
        return {"mean": 0.0, "estimate": float(prior_mean), "samples": 0, "weight": 0.0}
    raw_mean = sum(values) / count
    weight = count / (count + max(0.0, float(prior_weight)))
    estimate = weight * raw_mean + (1.0 - weight) * float(prior_mean)
    return {
        "mean": round(raw_mean, 4),
        "estimate": round(estimate, 4),
        "samples": count,
        "weight": round(weight, 4),
    }


def fit(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Fit action-family/phase shrinkage estimates from credit rows.

    Args:
        rows: Credit ledger rows carrying ``delta_rank`` and ``features``.

    Returns:
        JSON-ready model mapping keyed by ``"family::phase"``.
    """
    grouped: dict[str, list[float]] = defaultdict(list)
    total: list[float] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        family, phase = _group_key(row)
        grouped[f"{family}::{phase}"].append(_delta(row))
        total.append(_delta(row))
    groups = {key: shrinkage_estimate(values) for key, values in sorted(grouped.items())}
    return {
        "schema": MODEL_SCHEMA,
        "samples": len(total),
        "global": shrinkage_estimate(total),
        "groups": groups,
    }


def _lookup(model: Mapping[str, Any], family: str, phase: str) -> dict[str, Any]:
    """Return a group estimate with platform+phase and global fallbacks."""
    groups = model.get("groups") if isinstance(model.get("groups"), Mapping) else {}
    for key in (f"{family}::{phase}", f"{family}::unknown", f"unknown::{phase}"):
        entry = groups.get(key)
        if isinstance(entry, Mapping):
            return dict(entry)
    global_entry = model.get("global")
    return dict(global_entry) if isinstance(global_entry, Mapping) else {"estimate": 0.0, "samples": 0, "weight": 0.0}


def predict_delta(model: Mapping[str, Any], features: Mapping[str, Any]) -> dict[str, Any]:
    """Predict expected rank delta for one candidate intent.

    Args:
        model: Fitted model from :func:`fit`.
        features: Intent features (``action_family``, ``phase``).

    Returns:
        Mapping with ``delta``, ``samples`` and ``weight``.
    """
    family = str(features.get("action_family") or "unknown")
    phase = str(features.get("phase") or "unknown")
    entry = _lookup(model, family, phase)
    return {
        "delta": float(entry.get("estimate", 0.0) or 0.0),
        "samples": int(entry.get("samples", 0) or 0),
        "weight": float(entry.get("weight", 0.0) or 0.0),
    }


def adjustment_from_delta(delta: float, *, samples: int = 0) -> float:
    """Map predicted rank delta to a bounded priority adjustment.

    Args:
        delta: Predicted rank delta.
        samples: Number of supporting observations.

    Returns:
        Adjustment in ``[-MAX_ADJUSTMENT, MAX_ADJUSTMENT]``; zero under
        ``MIN_SAMPLES`` observations.
    """
    if samples < MIN_SAMPLES or not math.isfinite(float(delta)):
        return 0.0
    scaled = max(-1.0, min(1.0, float(delta) / 2.0))
    return round(scaled * MAX_ADJUSTMENT, 4)


def should_enforce(model: Mapping[str, Any], min_samples: int = 50) -> bool:
    """Return whether a fitted model has enough samples to enforce ranking."""
    try:
        return int(model.get("samples", 0) or 0) >= int(min_samples)
    except (TypeError, ValueError):
        return False


def rank_adjustments(
    model: Mapping[str, Any],
    summaries: Iterable[str],
    features_by_summary: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Predict adjustments for candidate summaries.

    Args:
        model: Fitted model.
        summaries: Candidate summary strings.
        features_by_summary: Optional explicit feature mapping.

    Returns:
        Summary -> prediction mapping including bounded ``adjustment``.
    """
    out: dict[str, dict[str, Any]] = {}
    for summary in summaries:
        features = dict((features_by_summary or {}).get(summary) or {})
        prediction = predict_delta(model, features)
        prediction["adjustment"] = adjustment_from_delta(prediction["delta"], samples=prediction["samples"])
        out[str(summary)] = prediction
    return out


__all__ = [
    "DEFAULT_PRIOR_DELTA",
    "DEFAULT_PRIOR_WEIGHT",
    "MAX_ADJUSTMENT",
    "MIN_SAMPLES",
    "MODEL_SCHEMA",
    "adjustment_from_delta",
    "fit",
    "predict_delta",
    "rank_adjustments",
    "should_enforce",
    "shrinkage_estimate",
]
