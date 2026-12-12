"""BDD contract for the LazyBox aggregation surface.

Given every gym and lab source LazyOwn knows (docker scenarios, ranges,
VM and external labs, YAML/embedded gym families),
When the catalogue snapshot is built,
Then all of them appear in one payload with internal/external classification
and aggregate totals that match the rows.
"""

from __future__ import annotations

import pytest


def _catalogue():
    from modules.lazybox import catalogue

    return catalogue()


def test_catalogue_lists_every_lab_kind() -> None:
    """Given the lab registry, When catalogue runs, Then docker, range and VM rows exist."""
    data = _catalogue()
    scenarios = {row["scenario"]: row for row in data["scenarios"]}
    kinds = {row["kind"] for row in scenarios.values()}
    assert {"docker", "range", "vm"} <= kinds
    from modules.lab_runtime import LAB_SCENARIOS, RANGE_PROFILES

    for name in LAB_SCENARIOS:
        assert name in scenarios, f"lab scenario missing from LazyBox: {name}"
    for name in RANGE_PROFILES:
        assert name in scenarios, f"range profile missing from LazyBox: {name}"
    assert "winbox" in scenarios
    assert "voidbox" in scenarios


def test_catalogue_lists_every_gym_family() -> None:
    """Given the gym modules, When catalogue runs, Then every family is present once."""
    data = _catalogue()
    families = {row["family"]: row for row in data["families"]}
    for expected in ("yaml-gym", "metasploitable", "winbox", "ad-lab", "voidbox", "exploitgym"):
        assert expected in families, f"gym family missing from LazyBox: {expected}"
    assert any(name.startswith("range-") for name in families)
    sources = {row["source"] for row in data["families"]}
    assert sources == {"internal", "external"}


def test_totals_match_rows() -> None:
    """Given the snapshot, When totals are read, Then they equal the row counts."""
    data = _catalogue()
    totals = data["totals"]
    assert totals["scenarios"] == len(data["scenarios"])
    assert totals["challenges"] == len(data["challenges"])
    assert totals["families"] == len(data["families"])
    assert totals["families_internal"] == sum(1 for row in data["families"] if row["source"] == "internal")
    assert totals["families_external"] == sum(1 for row in data["families"] if row["source"] == "external")
    assert totals["scenarios_running"] == sum(1 for row in data["scenarios"] if row["running"])


def test_no_duplicate_scenario_rows_for_one_ip() -> None:
    """Given a bound external lab on an already-listed VM ip, Then it is deduped."""
    data = _catalogue()
    seen: dict[str, str] = {}
    for row in data["scenarios"]:
        for ip in str(row.get("ip", "")).split(", "):
            if not ip:
                continue
            assert ip not in seen, f"{ip} listed twice: {seen[ip]} and {row['scenario']}"
            seen[ip] = row["scenario"]


def test_family_rows_carry_classification() -> None:
    """Given one family row, When inspected, Then the shared shape is complete."""
    data = _catalogue()
    required = {"family", "source", "lab", "description", "count", "ready", "running", "hint", "items", "by_severity"}
    for row in data["families"]:
        assert required <= set(row), row["family"]
        assert row["source"] in ("internal", "external")
        assert isinstance(row["count"], int)


@pytest.mark.parametrize("family", ["metasploitable", "winbox", "ad-lab"])
def test_matrix_families_report_their_catalogue(family: str) -> None:
    """Given a matrix gym family, When catalogue runs, Then it reports vulnerabilities."""
    data = _catalogue()
    row = next((item for item in data["families"] if item["family"] == family), None)
    assert row is not None
    assert row["count"] > 0
    assert row["by_severity"]
