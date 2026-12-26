"""Longevity lineage derivation must not collapse v1 rows into one series."""

from __future__ import annotations

from modules.beacon_mutation.longevity import lineage_clusters, longevity_summary


def _v1(recipe_id: str, sensor: str, seed: str) -> dict:
    """Build a v1 matrix row with change surfaces/seed but no series id."""
    return {
        "recipe_id": recipe_id,
        "seed": seed,
        "change_surfaces": ["import_table"],
        "verdict": "clean",
        "accepted": True,
        "candidate_id": f"{recipe_id}-{sensor}",
        "measured_at": "2026-01-01T00:00:00",
        "decision": {
            "matrix": {
                "recipe_id": recipe_id,
                "sensor": sensor,
                "technique": "T1027",
                "platform": "windows",
                "version": "1",
                "policy": "p",
                "runtime": "r",
                "state": "absent",
                "verdict": "clean",
            }
        },
    }


def test_v1_rows_derive_distinct_series_ids_instead_of_empty_bucket():
    rows = [
        _v1("recipe-a", "defender", "s1"),
        _v1("recipe-b", "defender", "s1"),
        _v1("recipe-a", "crowdstrike", "s2"),
    ]
    clusters = lineage_clusters(rows)
    assert len(clusters) == 3
    assert all(cluster["series_id"] for cluster in clusters)
    assert [cluster["series_id"] for cluster in clusters] == sorted(cluster["series_id"] for cluster in clusters)
    summary = longevity_summary(rows)
    assert summary["series"] == 3
    assert summary["observations"] == 3
    assert all(cluster["series_id"] != "" for cluster in summary["clusters"])
