"""Recipe digest and lineage fingerprint share one identity across v1/v2 rows."""

from __future__ import annotations

from modules.beacon_mutation.longevity import (
    lineage_clusters,
    lineage_fields,
    recipe_fingerprint,
    recipe_mapping_digest,
    series_id,
)
from modules.beacon_mutation.recipes import BeaconMutationRecipe


def _recipe() -> BeaconMutationRecipe:
    return BeaconMutationRecipe(
        id="windows_lab_baseline",
        description="baseline",
        params={"anti_analysis": {"skip_debugger": 1}},
    )


def _sensor() -> str:
    return "sensor-abc"


def test_recipe_digest_and_lineage_mapping_fingerprint_match():
    recipe = _recipe()
    mapping = recipe.to_mapping()
    assert recipe.digest() == recipe_mapping_digest(mapping)
    assert recipe_fingerprint(recipe.id, "seed", mapping=mapping) == recipe.digest()
    fields = lineage_fields(
        {
            "recipe_id": recipe.id,
            "seed": "s1",
            "recipe": mapping,
            "decision": {"matrix": {"sensor": "defender", "technique": "T1027"}},
        }
    )
    assert fields["recipe_fingerprint"] == recipe.digest()


def test_v2_row_fingerprint_matches_recipe_digest_and_bridges_v1():
    recipe = _recipe()
    digest = recipe.digest()
    sensor = _sensor()
    v2 = {
        "recipe_id": recipe.id,
        "seed": "s1",
        "recipe_fingerprint": digest,
        "sensor_signature": sensor,
        "verdict": "clean",
        "accepted": True,
        "candidate_id": "cand_02",
        "measured_at": "2026-01-02T00:00:00",
    }
    v1 = {
        "recipe_id": recipe.id,
        "seed": "s1",
        "sensor_signature": sensor,
        "verdict": "clean",
        "accepted": True,
        "candidate_id": "cand_01",
        "measured_at": "2026-01-01T00:00:00",
    }
    clusters = lineage_clusters([v1, v2])
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster["series_id"] == series_id(digest, sensor)
    assert cluster["recipe_fingerprint"] == digest
    assert cluster["observations"] == 2


def test_legacy_single_row_keeps_documented_boundary():
    row = {
        "recipe_id": "legacy_only",
        "seed": "deadbeef",
        "sensor_signature": _sensor(),
        "verdict": "clean",
    }
    clusters = lineage_clusters([row])
    assert len(clusters) == 1
    assert clusters[0]["series_id"]
    assert len(clusters[0]["recipe_fingerprint"]) == 16
    assert clusters[0]["recipe_fingerprint"] == recipe_fingerprint("legacy_only", "deadbeef")
