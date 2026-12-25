"""Beta priors over mutation recipes and knobs from stored matrix rows.

The LLM mutation planner proposes variations blindly when the lab already
recorded which recipes and knobs tend to clear the sensor. This module folds
matrix rows into Beta posteriors keyed by ``(sensor, recipe_id)`` and
``(sensor, surface, knob)``; ``_llm_proposal`` injects the bounded hint into
its prompt so history biases the next recipe without overriding the oracle.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from modules.beacon_mutation.longevity import sensor_signature

RECIPE_KEY_SEP = "::"
KNOB_KEY_SEP = "::"
PROMPT_HINT_CHARS = 800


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
        sensor = str(row.get("sensor_signature", "") or "") or sensor_signature(row)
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
    """Render a bounded prompt hint from Beta priors.

    Args:
        rows: Matrix rows.
        sensor: Sensor signature to filter on; empty keeps every sensor.
        limit: Maximum recipe and knob rows included.

    Returns:
        Prompt text, or an empty string when no observations match.
    """
    priors = build_priors(rows)
    prefix = f"{sensor}{RECIPE_KEY_SEP}" if sensor else ""
    recipes = [
        (key[len(prefix) :] if prefix and key.startswith(prefix) else key, value)
        for key, value in (priors.get("recipe") or {}).items()
        if not prefix or key.startswith(prefix)
    ]
    knobs = [
        (key, value)
        for key, value in (priors.get("knob") or {}).items()
        if not sensor or key.startswith(f"{sensor}{KNOB_KEY_SEP}")
    ]
    recipes.sort(key=lambda item: (-item[1]["mean"], -item[1]["observations"], item[0]))
    knobs.sort(key=lambda item: (-item[1]["mean"], -item[1]["observations"], item[0]))
    lines: list[str] = []
    if recipes:
        lines.append("Observed recipe priors (Beta mean, higher is better):")
        for name, value in recipes[:limit]:
            lines.append(f"- {name}: mean={value['mean']} ({value['successes']}/{value['observations']})")
    if knobs:
        lines.append("Observed knob priors by surface (Beta mean):")
        for key, value in knobs[:limit]:
            lines.append(f"- {key}: mean={value['mean']} ({value['successes']}/{value['observations']})")
    if not lines:
        return ""
    return "\n".join(lines)[:PROMPT_HINT_CHARS]


__all__ = [
    "PROMPT_HINT_CHARS",
    "build_priors",
    "knob_key",
    "knob_prior",
    "prompt_hint",
    "recipe_key",
    "recipe_knobs",
    "recipe_prior",
]
