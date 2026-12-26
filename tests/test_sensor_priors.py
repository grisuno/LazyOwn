"""Field sensor-profile and lab-to-field priors contracts."""

from __future__ import annotations

from modules import sensor_priors
from modules.beacon_mutation import priors
from modules.loop import paths, sensor_profile


def _matrix_rows():
    rows = []
    for idx in range(3):
        rows.append(
            {
                "recipe_id": "lzmut-a",
                "recipe_fingerprint": "fp-a",
                "accepted": True,
                "verdict": "clean",
                "sensor_signature": "sig-a",
                "platform": "windows",
                "version": "2022",
                "sensor": "defender",
                "knobs": [f"k{idx}"],
            }
        )
    rows.append(
        {
            "recipe_id": "lzmut-b",
            "recipe_fingerprint": "fp-b",
            "accepted": True,
            "verdict": "detected",
            "sensor_signature": "sig-a",
            "platform": "windows",
            "version": "2022",
            "sensor": "defender",
        }
    )
    return rows


def test_best_recipes_requires_repeated_clean_cluster_and_ranks():
    rows = _matrix_rows()
    sensor = {"platform": "windows", "version": "2022", "sensor": "defender"}
    result = priors.best_recipes(rows, sensor, min_cluster_observations=3)
    assert [item["recipe_id"] for item in result] == ["lzmut-a"]
    assert result[0]["clean"] == 3
    assert result[0]["tier"] == 0
    partial_sensor = {"platform": "windows", "version": "2025", "sensor": "defender"}
    assert priors.best_recipes(rows, partial_sensor, min_cluster_observations=3)[0]["tier"] == 2
    assert priors.best_recipes(rows, sensor, min_cluster_observations=4) == []
    hint = priors.best_recipes_hint(rows, sensor)
    assert "lzmut-a" in hint


def test_sensor_profile_builds_dimensions_from_world_and_behavior(tmp_path):
    profile = sensor_profile.build_sensor_profile(
        "task-1",
        record={"platform": "windows", "edr_profile": "defender", "edr_version": "4.18"},
        hosts={"10.0.0.5": {"os_hint": "windows", "services": {"445": {"name": "smb"}}}},
        sessions_dir=tmp_path,
    )
    assert profile["platform"] == "windows"
    assert profile["edr_profile"] == "defender"
    assert profile["dimensions"]["sensor"] == "defender"
    assert profile["sensor_signature"]


def test_sensor_priors_field_ledger_is_separate_and_ranked(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(sensor_priors, "lab_rows", _matrix_rows)
    profile = {
        "sensor_signature": "sig-a",
        "dimensions": {"platform": "windows", "version": "2022", "sensor": "defender"},
    }
    ranked = sensor_priors.preferred_recipes(profile)
    assert ranked and ranked[0]["recipe_id"] == "lzmut-a"
    block = sensor_priors.prompt_block("task-1", profile=profile)
    assert "lzmut-a" in block
    row = sensor_priors.record_field_observation(recipe_id="lzmut-a", profile=profile, success=True)
    assert row["sensor_signature"]
    assert sensor_priors.field_observations_path().name == "field_observations.jsonl"
    assert sensor_priors.read_field_observations()[0]["recipe_id"] == "lzmut-a"
    assert sensor_priors.field_observations_path().stat().st_mode & 0o777 == 0o600
