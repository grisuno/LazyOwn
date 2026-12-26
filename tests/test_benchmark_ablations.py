"""Feature-ablation scaffold, notebook rendering and honesty flags."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_ablations():
    spec = importlib.util.spec_from_file_location(
        "benchmark_ablations", ROOT / "scripts" / "benchmark_ablations.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ablations_cover_all_features_and_write_notebook(tmp_path):
    ablations = _load_ablations()
    result = ablations.run_ablations(
        out_dir=tmp_path,
        run_id="smoke",
        features=["credit", "episode_memory", "apt_persona"],
        seeds=1,
        personas=["APT44"],
        topologies=["flat"],
        defender_modes=["sensor_only"],
        capabilities=["baseline"],
        include_matrix=False,
    )
    rows = [json.loads(line) for line in Path(result["rows_path"]).read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 6
    assert {row["feature"] for row in rows} == {"credit", "episode_memory", "apt_persona"}
    summary = result["summary"]
    assert summary["source"] == "deterministic_scaffold"
    assert summary["claim_allowed"] is False
    for feature in ("credit", "episode_memory", "apt_persona"):
        assert feature in summary["features"]
        assert summary["features"][feature]["delta"]["tokens_to_owned"] is not None
    notebook = Path(result["notebook_path"]).read_text(encoding="utf-8")
    assert "Laboratory Notebook" in notebook
    assert "claim_allowed=false" in notebook
    assert "credit" in notebook
    epochs = summary["epochs"]
    assert epochs["epochs"] == 6
    assert epochs["source"] == "deterministic_scaffold"
    assert epochs["claim_allowed"] is False
    assert "Epoch learning-curve view" in notebook
    assert "epochs=6" in notebook


def test_ablations_with_matrix_report_topology_and_persona(tmp_path):
    ablations = _load_ablations()
    result = ablations.run_ablations(
        out_dir=tmp_path,
        run_id="matrix_smoke",
        features=["risk_budget"],
        seeds=1,
        personas=["APT28", "APT44"],
        topologies=["flat", "segmented"],
        defender_modes=["sensor_only"],
        capabilities=["baseline"],
        include_matrix=True,
    )
    summary = result["summary"]
    matrix = summary["matrix"]
    assert matrix["runs"] == 4
    assert set(matrix["by_topology"]) == {"flat", "segmented"}
    assert "APT28" in matrix["by_persona"] and "APT44" in matrix["by_persona"]
    assert "technique_convergence" in matrix
    assert Path(matrix["artifacts"]["rows"]).is_file()
    assert "Topology x persona x defender matrix" in Path(result["notebook_path"]).read_text(encoding="utf-8")
