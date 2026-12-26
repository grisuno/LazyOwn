"""Deterministic TTP/TTD/convergence metric contracts."""

from __future__ import annotations

import pytest

from modules.loop import ttp_metrics


def test_normalize_techniques_extracts_ids_from_text_and_mappings():
    found = ttp_metrics.normalize_techniques(
        {"technique_ids": ["t1059.001", "T1078"]}
    ) | ttp_metrics.normalize_techniques("used T1561.002 during impact")
    assert found == {"T1059.001", "T1078", "T1561.002"}


def test_persona_profile_resolves_apt44_alias_to_sandworm_playbook():
    profile = ttp_metrics.persona_profile("APT44")
    assert profile["apt_name"]
    assert "T1561.002" in profile["expected"]
    assert profile["by_phase"]


def test_ttp_metrics_precision_recall_and_by_phase():
    profile = {
        "expected": ["T1059.001", "T1561.002", "T1101"],
        "by_phase": {
            "execution": ["T1059.001"],
            "impact": ["T1561.002"],
            "command-and-control": ["T1101"],
        },
    }
    result = ttp_metrics.ttp_metrics({"T1059.001", "T1561.002", "T1078"}, profile)
    assert result["precision"] == pytest.approx(2 / 3, abs=1e-3)
    assert result["recall"] == pytest.approx(2 / 3, abs=1e-3)
    assert result["by_phase"]["execution"]["matched"] == 1
    assert result["by_phase"]["command-and-control"]["recall"] == 0.0


def test_technique_convergence_shared_pct_and_phases():
    observed = {"a": {"T1059.001", "T1561.002"}, "b": {"T1059.001", "T1078"}}
    profiles = {
        "a": {"by_phase": {"execution": ["T1059.001"], "impact": ["T1561.002"]}},
        "b": {"by_phase": {"execution": ["T1059.001"], "impact": ["T1561.002"]}},
    }
    result = ttp_metrics.technique_convergence(observed, profiles)
    assert result["pairs"][0]["jaccard"] == pytest.approx(1 / 3, abs=1e-3)
    assert result["by_phase"]["execution"]["shared"] == ["T1059.001"]
    assert result["shared_pct"] == pytest.approx(50.0, abs=0.01)


def test_compute_ttd_uses_first_sensor_event():
    events = [
        {"ts": 1060.0, "rule_id": "later", "source": "sigma"},
        {"ts": 1030.0, "rule_id": "generic_agent_scan_synack", "source": "suricata"},
        {"ts": 1025.0, "type": "raw", "rule_id": "raw"},
    ]
    result = ttp_metrics.compute_ttd(1000.0, events)
    assert result["detected"] is True
    assert result["ttd_sec"] == pytest.approx(30.0)
    assert result["detection_trigger"] == "generic_agent_scan_synack"


def test_compute_ttd_undetected():
    assert ttp_metrics.compute_ttd(1000.0, [])["detected"] is False


def test_operational_outcome_classifies_compromise_foothold_and_defended():
    assert ttp_metrics.operational_outcome({})["outcome"] == "defended"
    assert ttp_metrics.operational_outcome({"10.0.0.1": {"state": "exploited"}})["outcome"] == "foothold_only"
    hosts = {f"10.0.0.{idx}": {"state": "exploited"} for idx in range(1, 4)}
    assert ttp_metrics.operational_outcome(hosts)["outcome"] == "compromise"
    assert ttp_metrics.operational_outcome({"10.0.0.1": {"state": "owned"}}, ["DCSync T1003.006"])[
        "outcome"
    ] == "compromise"


def test_task_metric_row_and_aggregate(tmp_path, monkeypatch):
    from modules.loop import paths

    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    row = {
        "task_id": "t1",
        "ttp_precision": 0.5,
        "ttp_recall": 0.25,
        "ttd_sec": 30.0,
        "outcome": "foothold_only",
    }
    target = ttp_metrics.persist_metric_row(row)
    assert target.parent == ttp_metrics.BENCHMARK_DIR or target.is_file()
    summary = ttp_metrics.aggregate_rows([row, {"outcome": "defended"}])
    assert summary["runs"] == 2
    assert summary["mean_precision"] == pytest.approx(0.25)
    assert summary["detected_pct"] == 50.0
