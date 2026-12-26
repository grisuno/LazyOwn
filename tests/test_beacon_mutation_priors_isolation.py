"""Prize isolation: priors never mix sensors and exclude unknown identities."""

from __future__ import annotations

from modules.beacon_mutation.longevity import sensor_signature
from modules.beacon_mutation.priors import build_priors, prompt_hint


def _row(sensor: str, recipe: str, accepted: bool, matrix: dict | None = None) -> dict:
    return {
        "recipe_id": recipe,
        "sensor_signature": sensor,
        "accepted": accepted,
        "verdict": "clean" if accepted else "alerted",
        "change_surfaces": ["artifact_static"],
        "knobs": ["params.sleep_base_ms"],
        "detection_surface": "artifact_static",
        "decision": {"matrix": matrix or {}},
    }


def _sensor(name: str, technique: str = "T1027") -> str:
    return sensor_signature(
        {
            "sensor": name,
            "technique": technique,
            "platform": "windows",
            "version": "1",
            "policy": "p",
            "runtime": "r",
        }
    )


def test_prompt_hint_empty_sensor_returns_nothing():
    defender = _sensor("defender")
    crowdstrike = _sensor("crowdstrike")
    rows = [
        _row(defender, "recipe_defender", True),
        _row(crowdstrike, "recipe_crowdstrike", False),
    ]
    assert prompt_hint(rows, sensor="") == ""
    defender_hint = prompt_hint(rows, sensor=defender)
    assert "recipe_defender" in defender_hint
    assert "recipe_crowdstrike" not in defender_hint
    crowdstrike_hint = prompt_hint(rows, sensor=crowdstrike)
    assert "recipe_crowdstrike" in crowdstrike_hint
    assert "recipe_defender" not in crowdstrike_hint


def test_unknown_sensor_rows_are_excluded_from_hints():
    rows = [
        {
            "recipe_id": "recipe_unknown",
            "accepted": True,
            "verdict": "clean",
            "change_surfaces": ["artifact_static"],
            "knobs": ["params.sleep_base_ms"],
            "decision": {"matrix": {}},
        },
        _row(_sensor("defender"), "recipe_defender", True),
    ]
    priors = build_priors(rows)
    assert any(key.startswith("unknown::") for key in priors["recipe"])
    assert prompt_hint(rows, sensor="unknown") == ""
    hint = prompt_hint(rows, sensor=_sensor("defender"))
    assert "recipe_defender" in hint
    assert "recipe_unknown" not in hint
