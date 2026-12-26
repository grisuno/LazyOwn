"""Beta priors over mutation recipes and knobs from stored matrix rows.

The LLM mutation planner proposes variations blindly when the lab already
recorded which recipes and knobs tend to clear the sensor. This module folds
matrix rows into Beta posteriors keyed by ``(sensor, recipe_id)`` and
``(sensor, surface, knob)``; ``_llm_proposal`` injects the bounded hint into
its prompt so history biases the next recipe without overriding the oracle.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

from modules.beacon_mutation.longevity import SENSOR_DIMENSIONS, sensor_signature

RECIPE_KEY_SEP = "::"
KNOB_KEY_SEP = "::"
PROMPT_HINT_CHARS = 800
LCB_Z = 1.0


def _lcb(value: Mapping[str, Any], z: float = LCB_Z) -> float:
    """Return the lower confidence bound of one Beta prior."""
    mean = float(value.get("mean", 0.0) or 0.0)
    observations = int(value.get("observations", 0) or 0)
    if observations <= 0:
        return 0.0
    margin = z * math.sqrt(max(0.0, mean * (1.0 - mean)) / (observations + 1.0))
    return mean - margin


def _fit_lines(lines: list[str], limit: int = PROMPT_HINT_CHARS) -> str:
    """Join whole lines while they fit within the character budget."""
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = len(line) + (1 if kept else 0)
        if used + cost > int(limit or PROMPT_HINT_CHARS):
            break
        kept.append(line)
        used += cost
    return "\n".join(kept)


def _recipe_knob_names(recipe: Any) -> list[str]:
    """Return the sorted knob labels a recipe touches."""
    data = recipe.to_mapping() if hasattr(recipe, "to_mapping") else dict(recipe or {})
    knobs: list[str] = []

    def _collect(prefix: str, value: Any) -> None:
        if isinstance(value, Mapping):
            for key in value:
                knobs.append(f"{prefix}.{key}")
        elif value not in (None, "", (), [], {}):
            knobs.append(prefix)

    for key, value in (data.get("params") or {}).items():
        _collect(f"params.{key}", value)
    for key in data.get("env") or {}:
        knobs.append(f"env.{key}")
    for patch in data.get("patches") or []:
        path = patch.get("path", "") if isinstance(patch, Mapping) else str(patch)
        if path:
            knobs.append(f"patch.{path}")
    return sorted(set(knobs))


def recipe_knobs(recipe: Any) -> list[str]:
    """Public wrapper returning sorted knob labels for one recipe."""
    return _recipe_knob_names(recipe)


def recipe_key(sensor: str, recipe_id: str) -> str:
    """Return the composite prior key for a recipe on one sensor."""
    return f"{sensor}{RECIPE_KEY_SEP}{recipe_id}"


def knob_key(sensor: str, surface: str, knob: str) -> str:
    """Return the composite prior key for a knob on one surface."""
    return f"{sensor}{KNOB_KEY_SEP}{surface}{KNOB_KEY_SEP}{knob}"


def _beta(successes: int, failures: int) -> dict[str, Any]:
    alpha = successes + 1
    beta = failures + 1
    observations = successes + failures
    return {
        "successes": successes,
        "failures": failures,
        "observations": observations,
        "alpha": alpha,
        "beta": beta,
        "mean": round(alpha / (alpha + beta), 4),
    }


def _row_success(row: Mapping[str, Any]) -> bool:
    return bool(row.get("accepted")) or str(row.get("verdict", "") or "") == "clean"


def build_priors(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """Fold matrix rows into recipe and knob Beta priors.

    Args:
        rows: Matrix rows carrying sensor dimensions and lineage fields.

    Returns:
        ``{"recipe": {key: beta}, "knob": {key: beta}}``.
    """
    recipe_counts: dict[str, list[int]] = {}
    knob_counts: dict[str, list[int]] = {}
    for row in rows:
        sensor = str(row.get("sensor_signature", "") or "") or sensor_signature(row) or "unknown"
        success = 1 if _row_success(row) else 0
        recipe_id = str(row.get("recipe_id", "") or "")
        if recipe_id:
            bucket = recipe_counts.setdefault(recipe_key(sensor, recipe_id), [0, 0])
            bucket[0] += success
            bucket[1] += 1 - success
        surfaces = list(row.get("change_surfaces") or [])
        if not surfaces:
            fallback = str(row.get("detection_surface", "") or "")
            if fallback and fallback != "unknown":
                surfaces = [fallback]
        knobs = list(row.get("knobs") or [])
        for surface in surfaces:
            for knob in knobs:
                bucket = knob_counts.setdefault(knob_key(sensor, surface, knob), [0, 0])
                bucket[0] += success
                bucket[1] += 1 - success
    return {
        "recipe": {key: _beta(value[0], value[1]) for key, value in sorted(recipe_counts.items())},
        "knob": {key: _beta(value[0], value[1]) for key, value in sorted(knob_counts.items())},
    }


def recipe_prior(priors: Mapping[str, Any], sensor: str, recipe_id: str) -> dict[str, Any] | None:
    """Return the Beta prior for ``(sensor, recipe_id)`` when observed."""
    return dict((priors.get("recipe") or {}).get(recipe_key(sensor, recipe_id)) or {}) or None


def knob_prior(priors: Mapping[str, Any], sensor: str, surface: str, knob: str) -> dict[str, Any] | None:
    """Return the Beta prior for ``(sensor, surface, knob)`` when observed."""
    return dict((priors.get("knob") or {}).get(knob_key(sensor, surface, knob)) or {}) or None


def prompt_hint(rows: Iterable[Mapping[str, Any]], sensor: str = "", limit: int = 4) -> str:
    """Render a bounded prompt hint from Beta priors for one sensor only.

    Rows without a sensor identity land in the excluded ``unknown`` bucket;
    an empty sensor never mixes every lab sensor into one hint.

    Args:
        rows: Matrix rows.
        sensor: Sensor signature to filter on; empty returns no hint.
        limit: Maximum recipe and knob rows included.

    Returns:
        Prompt text, or an empty string when no observations match.
    """
    sensor = str(sensor or "").strip()
    if not sensor or sensor.lower() == "unknown":
        return ""
    priors = build_priors(rows)
    prefix = f"{sensor}{RECIPE_KEY_SEP}"
    recipes = [
        (key[len(prefix) :], value)
        for key, value in (priors.get("recipe") or {}).items()
        if key.startswith(prefix)
    ]
    knob_prefix = f"{sensor}{KNOB_KEY_SEP}"
    knobs = [
        (key[len(knob_prefix) :], value)
        for key, value in (priors.get("knob") or {}).items()
        if key.startswith(knob_prefix)
    ]
    recipes.sort(key=lambda item: (-_lcb(item[1]), -item[1]["observations"], item[0]))
    knobs.sort(key=lambda item: (-_lcb(item[1]), -item[1]["observations"], item[0]))
    lines: list[str] = []
    if recipes:
        lines.append("Observed recipe priors (Beta lower confidence bound, higher is better):")
        for name, value in recipes[:limit]:
            lines.append(f"- {name}: mean={value['mean']} ({value['successes']}/{value['observations']})")
    if knobs:
        lines.append("Observed knob priors by surface (Beta lower confidence bound):")
        for key, value in knobs[:limit]:
            lines.append(f"- {key}: mean={value['mean']} ({value['successes']}/{value['observations']})")
    if not lines:
        return ""
    return _fit_lines(lines)


def _clean_row(row: Mapping[str, Any]) -> bool:
    """Return whether one matrix row is an accepted clean observation."""
    return bool(row.get("accepted")) and str(row.get("verdict", "") or "").lower() == "clean"


def _sensor_fields(row: Mapping[str, Any]) -> dict[str, str]:
    """Extract sensor dimension fields from a matrix row."""
    return {key: str(row.get(key, "") or "") for key in SENSOR_DIMENSIONS}


def _match_tier(row: Mapping[str, Any], sensor: Mapping[str, Any] | None) -> int | None:
    """Return 0 exact, 1 platform+version+sensor, 2 platform+sensor, or None."""
    if not sensor:
        return 0
    fields = _sensor_fields(row)
    if all(fields.get(key) == str(value) for key, value in sensor.items() if str(value or "") not in ("", "unknown")):
        return 0
    platform = str(sensor.get("platform", "") or "")
    sensor_name = str(sensor.get("sensor", "") or "")
    version = str(sensor.get("version", "") or "")
    if platform and sensor_name and fields.get("platform") == platform and fields.get("sensor") == sensor_name:
        if version and fields.get("version") == version:
            return 1
        return 2
    return None


def best_recipes(
    rows: Iterable[Mapping[str, Any]],
    sensor: Mapping[str, Any] | str | None = None,
    *,
    min_cluster_observations: int = 3,
    min_success_rate: float = 0.5,
    max_recipes: int = 4,
) -> list[dict[str, Any]]:
    """Return field-worthy recipes gated by repeated clean lab observations.

    Args:
        rows: Matrix rows (from stored lab reports).
        sensor: Sensor dimension mapping for the target, a sensor signature
            string, or None for an unfiltered summary.
        min_cluster_observations: Minimum accepted clean repeats in one
            ``(recipe_fingerprint, sensor_signature)`` cluster.
        min_success_rate: Minimum clean/attempt ratio for the cluster.
        max_recipes: Maximum recipes returned.

    Returns:
        Ranked recipe summaries with ``recipe_id``, ``tier``, ``clean``,
        ``attempts``, ``success_rate``, ``sensor_signature`` and ``knobs``.
    """
    sensor_map = dict(sensor) if isinstance(sensor, Mapping) else None
    wanted_signature = sensor if isinstance(sensor, str) else ""
    clusters: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        recipe_id = str(row.get("recipe_id", "") or "")
        if not recipe_id:
            continue
        signature = str(row.get("sensor_signature", "") or "") or sensor_signature(row)
        fingerprint = str(row.get("recipe_fingerprint", "") or "") or signature
        if wanted_signature and signature != wanted_signature and not sensor_map:
            continue
        tier = _match_tier(row, sensor_map)
        if tier is None:
            continue
        key = (fingerprint, signature)
        entry = clusters.setdefault(
            key,
            {
                "recipe_id": recipe_id,
                "recipe_fingerprint": fingerprint,
                "sensor_signature": signature,
                "clean": 0,
                "attempts": 0,
                "tier": tier,
                "knobs": [],
                "detection_surface": str(row.get("detection_surface", "") or "unknown"),
            },
        )
        entry["attempts"] += 1
        entry["clean"] += 1 if _clean_row(row) else 0
        entry["tier"] = min(int(entry["tier"]), tier)
        for knob in row.get("knobs") or []:
            if str(knob) not in entry["knobs"]:
                entry["knobs"].append(str(knob))
    min_clean = max(1, int(min_cluster_observations or 3))
    candidates: list[dict[str, Any]] = []
    for entry in clusters.values():
        attempts = max(1, int(entry["attempts"]))
        rate = float(entry["clean"]) / attempts
        if int(entry["clean"]) < min_clean or rate < float(min_success_rate):
            continue
        entry["success_rate"] = round(rate, 4)
        entry["lcb"] = round(_lcb(_beta(int(entry["clean"]), attempts - int(entry["clean"]))), 4)
        entry["knobs"] = sorted(entry["knobs"])[:12]
        candidates.append(entry)
    candidates.sort(
        key=lambda item: (
            int(item["tier"]),
            -float(item["lcb"]),
            -int(item["clean"]),
            -int(item["attempts"]),
            str(item["recipe_id"]),
        )
    )
    return candidates[: max(1, int(max_recipes or 4))]


def best_recipes_hint(
    rows: Iterable[Mapping[str, Any]],
    sensor: Mapping[str, Any] | str | None = None,
    *,
    min_cluster_observations: int = 3,
    max_recipes: int = 4,
) -> str:
    """Render the field-gated best recipes as a short prompt hint."""
    recipes = best_recipes(
        rows,
        sensor,
        min_cluster_observations=min_cluster_observations,
        max_recipes=max_recipes,
    )
    if not recipes:
        return ""
    lines = ["Field-gated lab priors (recipes with repeated clean observations):"]
    for item in recipes:
        lines.append(
            f"- {item['recipe_id']} tier={item['tier']} clean={item['clean']}/{item['attempts']} "
            f"rate={item['success_rate']} sensor={item['sensor_signature']}"
        )
    return _fit_lines(lines)


__all__ = [
    "PROMPT_HINT_CHARS",
    "best_recipes",
    "best_recipes_hint",
    "build_priors",
    "knob_key",
    "knob_prior",
    "prompt_hint",
    "recipe_key",
    "recipe_knobs",
    "recipe_prior",
]
