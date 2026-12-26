"""Priors: LCB ranking, clean hint keys, whole-line truncation and per-run cache."""

from __future__ import annotations

from modules.beacon_mutation.longevity import recipe_fingerprint, sensor_signature
from modules.beacon_mutation.priors import (
    PROMPT_HINT_CHARS,
    best_recipes,
    best_recipes_hint,
    prompt_hint,
)


def _sensor() -> str:
    return sensor_signature(
        {
            "sensor": "defender",
            "technique": "T1027",
            "platform": "windows",
            "version": "1",
            "policy": "p",
            "runtime": "r",
        }
    )


def _rows(recipe: str, successes: int, failures: int, sensor: str) -> list[dict]:
    rows = []
    for index in range(successes + failures):
        accepted = index < successes
        rows.append(
            {
                "recipe_id": recipe,
                "recipe_fingerprint": recipe_fingerprint(recipe, "seed"),
                "sensor_signature": sensor,
                "accepted": accepted,
                "verdict": "clean" if accepted else "alerted",
                "change_surfaces": ["artifact_static"],
                "knobs": ["params.sleep_base_ms"],
                "detection_surface": "artifact_static",
            }
        )
    return rows


def test_small_sample_does_not_outrank_large_sample():
    sensor = _sensor()
    rows = _rows("recipe_one", 1, 0, sensor) + _rows("recipe_many", 19, 11, sensor)
    hint = prompt_hint(rows, sensor=sensor, limit=4)
    assert hint.index("recipe_many") < hint.index("recipe_one")
    assert sensor not in hint
    assert "- artifact_static::params.sleep_base_ms:" in hint
    best = best_recipes(rows, sensor=None, min_cluster_observations=1, min_success_rate=0.0, max_recipes=4)
    names = [item["recipe_id"] for item in best]
    assert names == ["recipe_many", "recipe_one"]
    assert best[0]["lcb"] > best[1]["lcb"]
    knobs_line = [line for line in hint.splitlines() if line.startswith("- ")][-1]
    assert not knobs_line.startswith(f"- {sensor}")


def test_hint_truncates_only_on_whole_lines():
    sensor = _sensor()
    rows: list[dict] = []
    for index in range(30):
        rows.extend(_rows(f"recipe_{index:02d}_" + "x" * 20, 3, 0, sensor))
    hint = prompt_hint(rows, sensor=sensor, limit=4)
    assert len(hint) <= PROMPT_HINT_CHARS
    lines = hint.splitlines()
    assert lines and lines[0].startswith("Observed recipe priors")
    for line in lines[1:]:
        assert (line.startswith("- ") and line.endswith(")")) or line.endswith("):")
    field_hint = best_recipes_hint(rows, sensor=None, min_cluster_observations=1, max_recipes=12)
    assert len(field_hint) <= PROMPT_HINT_CHARS
    for line in field_hint.splitlines()[1:]:
        assert line.endswith(f"sensor={sensor}")


def test_mutation_engine_reads_matrix_rows_once_per_run(monkeypatch, tmp_path):
    from modules.beacon_mutation import service

    calls: list[int] = []

    def _fake_collect(path, run_id=""):
        calls.append(1)
        return []

    monkeypatch.setattr(service, "collect_matrix_rows", _fake_collect)
    engine = service.MutationEngine(store=service.RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds"))
    assert engine._prior_rows() == []
    assert engine._prior_rows() == []
    assert calls == [1]
    engine._prior_rows_cache = None
    engine._prior_rows()
    assert calls == [1, 1]
