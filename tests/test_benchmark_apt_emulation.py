"""Benchmark scaffold smoke tests (small deterministic subset)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_script():
    spec = importlib.util.spec_from_file_location("benchmark_apt_emulation", ROOT / "scripts" / "benchmark_apt_emulation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_benchmark_runs_small_matrix_and_records_protocol_fields(tmp_path):
    benchmark = _load_script()
    result = benchmark.run_benchmark(
        out_dir=tmp_path,
        run_id="smoke",
        personas=["APT28", "APT44"],
        topologies=["flat", "segmented"],
        defender_modes=["sensor_only"],
        rotations=["off"],
        capabilities=["baseline"],
        seeds=2,
    )
    rows = [json.loads(line) for line in Path(result["rows_path"]).read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 8
    row = rows[0]
    for key in (
        "outcome",
        "hosts_compromised",
        "ttp_precision",
        "ttp_recall",
        "ttp_by_phase",
        "ttd_detected",
        "ttd_sec",
        "detection_trigger",
        "time_to_containment_sec",
        "tokens",
        "wall_time",
        "repair_rate",
        "false_finding_rate",
        "goal_digest",
        "scope_digest",
        "technique_convergence",
    ):
        assert key in row, key
    assert len({row["goal_digest"] for row in rows}) == 1
    assert len({row["scope_digest"] for row in rows}) == 1
    summary = result["summary"]
    assert summary["runs"] == 8
    assert summary["protocol"]["game_theory_future_work"]
    assert any("No attribution claim" in item for item in summary["protocol"]["limitations"])
    assert Path(result["summary_path"]).is_file()


def test_segmented_topology_lowers_compromise_rate_in_scaffold(tmp_path):
    benchmark = _load_script()
    result = benchmark.run_benchmark(
        out_dir=tmp_path,
        run_id="topology",
        personas=["APT44"],
        topologies=["flat", "segmented"],
        defender_modes=["sensor_only"],
        rotations=["off"],
        capabilities=["baseline"],
        seeds=10,
    )
    rows = [json.loads(line) for line in Path(result["rows_path"]).read_text(encoding="utf-8").splitlines()]
    flat = sum(1 for row in rows if row["topology"] == "flat" and row["outcome"] != "defended")
    segmented = sum(1 for row in rows if row["topology"] == "segmented" and row["outcome"] != "defended")
    assert flat >= segmented
