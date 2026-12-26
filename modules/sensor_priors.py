"""Lab-to-field sensor priors with fingerprint-keyed observation ledger.

Field campaigns keep observations in ``sessions/lazy/field_observations.jsonl``
so they never contaminate the lab matrix. Recall converts the target's sensor
profile into a bounded, fenced prompt block and a ranked recipe preference for
the Windows beacon handoff. Every path fails soft: without rows the feature is
a no-op.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl, read_jsonl
from modules.beacon_mutation.longevity import sensor_signature
from modules.beacon_mutation.matrix import collect_matrix_rows
from modules.beacon_mutation.priors import best_recipes, best_recipes_hint
from modules.loop import paths

FIELD_OBSERVATIONS_FILE = "field_observations.jsonl"


def _config() -> dict[str, Any]:
    """Return merged sensor-priors settings with conservative defaults."""
    defaults = {
        "enabled": True,
        "min_cluster_observations": 3,
        "max_recipes": 4,
        "min_success_rate": 0.5,
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("sensor_priors") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    for key in ("min_cluster_observations", "max_recipes"):
        try:
            defaults[key] = max(1, int(defaults.get(key, 0) or 0))
        except (TypeError, ValueError):
            defaults[key] = 3 if key == "min_cluster_observations" else 4
    try:
        defaults["min_success_rate"] = max(0.0, min(1.0, float(defaults.get("min_success_rate", 0.5))))
    except (TypeError, ValueError):
        defaults["min_success_rate"] = 0.5
    return defaults


def field_observations_path() -> Path:
    """Return the field observation JSONL path."""
    return paths.store_path(FIELD_OBSERVATIONS_FILE)


def lab_rows() -> list[dict[str, Any]]:
    """Load stored lab matrix rows without importing heavy dependencies."""
    try:
        from modules.beacon_mutation.recipes import RecipeStore

        return collect_matrix_rows(RecipeStore().reports_dir)
    except Exception:
        return []


def sensor_map(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract a stable sensor mapping from a profile or dimensions mapping."""
    data = dict(profile or {})
    dims = data.get("dimensions") if isinstance(data.get("dimensions"), Mapping) else data
    return {key: str(value) for key, value in dict(dims).items() if str(value or "").strip()}


def preferred_recipes(
    profile: Mapping[str, Any] | None = None,
    rows: list[dict[str, Any]] | None = None,
    *,
    config: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return field-gated recipe preferences for one sensor profile.

    Args:
        profile: Mapping from :func:`modules.loop.sensor_profile.build_sensor_profile`.
        rows: Optional lab matrix rows (loaded from reports when None).
        config: Optional settings override.

    Returns:
        Ranked recipe preference mappings (empty when disabled or gated out).
    """
    settings = dict(config or _config())
    if not settings.get("enabled", True):
        return []
    sensor = sensor_map(profile)
    return best_recipes(
        rows if rows is not None else lab_rows(),
        sensor or None,
        min_cluster_observations=int(settings.get("min_cluster_observations", 3)),
        min_success_rate=float(settings.get("min_success_rate", 0.5)),
        max_recipes=int(settings.get("max_recipes", 4)),
    )


def prompt_block(
    task_id: str = "",
    graph: Any = None,
    *,
    profile: Mapping[str, Any] | None = None,
    rows: list[dict[str, Any]] | None = None,
) -> str:
    """Render a bounded sensor-prior block for planner/worker prompts.

    Args:
        task_id: Loop task identifier.
        graph: Optional exploration graph used to persist the sensor fact.
        profile: Optional prebuilt sensor profile.
        rows: Optional lab matrix rows for tests.

    Returns:
        Fenced prompt block, or an empty string when no gated recipe exists.
    """
    settings = _config()
    if not settings.get("enabled", True):
        return ""
    try:
        from modules.loop import sensor_profile as _sensor_profile

        data = dict(profile or _sensor_profile.build_sensor_profile(task_id))
        if graph is not None:
            _sensor_profile.ensure_fact(graph, task_id, data)
    except Exception:
        data = dict(profile or {})
    source_rows = rows if rows is not None else lab_rows()
    hint = best_recipes_hint(
        source_rows,
        sensor_map(data) or None,
        min_cluster_observations=int(settings.get("min_cluster_observations", 3)),
        max_recipes=int(settings.get("max_recipes", 4)),
    )
    if not hint:
        return ""
    text = f"Sensor profile: {data.get('sensor_signature', '')} ({data.get('platform', 'unknown')})\n{hint}"
    try:
        from modules.loop.boundary import fence

        return fence("sensor_priors", text)
    except Exception:
        return text[:1600]


def _field_oracle(
    *,
    payload: Mapping[str, Any] | None = None,
    target: str = "",
    sessions_dir: Path | str | None = None,
    oracle: Any = None,
) -> Any:
    """Return the injected oracle or a LabOracle bound to the field target."""
    if oracle is not None:
        return oracle
    from modules.beacon_mutation.oracle import LabOracle

    root = Path(sessions_dir) if sessions_dir else Path("sessions")
    return LabOracle(
        target=str(target or ""),
        sessions_dir=root,
        payload=dict(payload or {}),
        sleep=lambda _seconds: None,
    )


def field_snapshot(
    *,
    payload: Mapping[str, Any] | None = None,
    target: str = "",
    sessions_dir: Path | str | None = None,
    oracle: Any = None,
    log: Any = None,
) -> dict[str, Any] | None:
    """Capture one field EDR detection snapshot, fail-soft.

    Args:
        payload: Live payload mapping (EDR profile selection).
        target: Victim address (machine resolution).
        sessions_dir: Sessions directory override.
        oracle: Injected oracle double (tests).
        log: Optional log callback.

    Returns:
        Parsed detection mapping, or ``None`` when telemetry is unavailable.
    """
    try:
        active = _field_oracle(payload=payload, target=target, sessions_dir=sessions_dir, oracle=oracle)
        snapshot = active.field_snapshot(log)
        return dict(snapshot) if isinstance(snapshot, Mapping) else None
    except Exception:
        return None


def dwell_clean(
    *,
    baseline: Mapping[str, Any] | None = None,
    payload: Mapping[str, Any] | None = None,
    target: str = "",
    sessions_dir: Path | str | None = None,
    oracle: Any = None,
    sleep: Any = None,
    log: Any = None,
) -> bool | None:
    """Return whether the post-deploy dwell window stayed clean per EDR telemetry.

    Args:
        baseline: Pre-deployment detection snapshot. When omitted the active
            oracle captures its own baseline before waiting.
        payload: Live payload mapping (EDR profile / dwell seconds).
        target: Victim address.
        sessions_dir: Sessions directory override.
        oracle: Injected oracle double (tests); must expose ``field_snapshot``,
            ``wait_dwell`` and ``dwell_sec``.
        sleep: Optional sleep override (tests).
        log: Optional log callback.

    Returns:
        ``True`` when telemetry was verified and no alert/block/telemetry
        event appeared, ``False`` on any new alert, block or telemetry
        observation, and ``None`` when the sensor signal is unavailable.
    """
    try:
        active = _field_oracle(payload=payload, target=target, sessions_dir=sessions_dir, oracle=oracle)
        before = dict(baseline) if isinstance(baseline, Mapping) else None
        if before is None:
            raw_before = active.field_snapshot(log)
            before = dict(raw_before) if isinstance(raw_before, Mapping) else None
        if before is None:
            return None
        if sleep is not None:
            sleep(float(getattr(active, "dwell_sec", 0.0) or 0.0))
        else:
            active.wait_dwell(log)
        raw_after = active.field_snapshot(log)
        after = dict(raw_after) if isinstance(raw_after, Mapping) else None
        if after is None:
            return None
        from modules.beacon_mutation.detection import (
            STATE_ABSENT,
            STATE_ALERTED,
            STATE_BLOCKED,
            STATE_TELEMETRY_ONLY,
            delta_detection,
        )

        delta = delta_detection(before, after)
        state = str(delta.get("state", "") or "")
        if state in (STATE_BLOCKED, STATE_ALERTED):
            return False
        if not delta.get("telemetry_verified"):
            return None
        if state == STATE_ABSENT:
            return True
        if state == STATE_TELEMETRY_ONLY:
            return False
        return None
    except Exception:
        return None


def record_field_observation(
    *,
    recipe_id: str,
    profile: Mapping[str, Any] | None = None,
    success: bool,
    task_id: str = "",
    note: str = "",
) -> dict[str, Any] | None:
    """Append one field observation keyed by recipe and sensor signature.

    Args:
        recipe_id: Recipe identifier deployed in the field.
        profile: Sensor profile or dimensions mapping.
        success: Whether the recipe achieved the intended field effect.
        task_id: Owning task id.
        note: Optional short note (redacted by callers).

    Returns:
        Persisted row, or None on failure.
    """
    try:
        dims = sensor_map(profile)
        row = {
            "ts": time.time(),
            "kind": "field_observation",
            "task_id": str(task_id or "")[:120],
            "recipe_id": str(recipe_id or "")[:120],
            "sensor_signature": sensor_signature(dims),
            "dimensions": dims,
            "success": bool(success),
            "note": str(note or "")[:240],
        }
        target = field_observations_path()
        append_jsonl(target, [row])
        paths.restrict_file(target)
        return row
    except Exception:
        return None


def read_field_observations(limit: int = 100) -> list[dict[str, Any]]:
    """Read recent field observations newest-last."""
    try:
        rows = [dict(row) for row in read_jsonl(field_observations_path()) if isinstance(row, Mapping)]
    except Exception:
        return []
    return rows[-max(1, int(limit or 100)) :]


def export_json(rows: list[dict[str, Any]] | None = None) -> str:
    """Return a JSON string of ranked recipes for reports."""
    return json.dumps(rows if rows is not None else preferred_recipes(), indent=2, sort_keys=True)


__all__ = [
    "FIELD_OBSERVATIONS_FILE",
    "dwell_clean",
    "export_json",
    "field_snapshot",
    "field_observations_path",
    "lab_rows",
    "preferred_recipes",
    "prompt_block",
    "read_field_observations",
    "record_field_observation",
    "sensor_map",
]
