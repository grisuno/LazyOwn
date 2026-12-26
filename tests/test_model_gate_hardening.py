"""Model gate: anti-calibrated Platt fails, small-n bins shrink, SFT includes repairs."""

from __future__ import annotations

from modules import model_gate


def test_anti_calibrated_platt_reports_gate_failure():
    rows = []
    for index in range(10):
        rows.append({"id": f"over{index}", "confidence": 0.9, "success": False})
        rows.append({"id": f"under{index}", "confidence": 0.1, "success": True})
    model = model_gate.fit_platt(rows)
    assert model["a"] < 0
    assert model["valid"] is False
    assert "anti-calibrated" in model["failure"]
    report = model_gate.calibration_report(rows, bins=10)
    verdict = model_gate.evaluate_gate(
        report, min_samples=5, max_ece=1.0, max_brier=1.0, platt=model
    )
    assert verdict["ok"] is False
    assert any("anti-calibrated" in failure for failure in verdict["failures"])


def test_small_sample_uses_fewer_bins():
    rows = [{"confidence": 0.2 + 0.07 * index, "success": index % 2 == 0} for index in range(10)]
    small = model_gate.calibration_report(rows, bins=10)
    assert 1 <= len(small.bins) <= 3
    assert sum(bin_.count for bin_ in small.bins) == 10
    larger = model_gate.calibration_report(rows * 4, bins=10)
    assert len(larger.bins) == 10


def test_export_sft_includes_resolved_repair_trajectories(tmp_path):
    rows = [
        {
            "id": "ok",
            "confidence": 0.8,
            "success": True,
            "thought": "t",
            "action": "nmap",
            "actual_outcome": "ports",
            "expected_outcome": "ports",
        },
        {
            "prompt": "REAL CODEGEN PROMPT",
            "rejected": "result = broken",
            "chosen": "result = fixed",
            "resolved": True,
            "error": "NameError",
        },
        {
            "prompt": "UNRESOLVED PROMPT",
            "rejected": "result = bad",
            "chosen": "result = still_bad",
            "resolved": False,
        },
    ]
    manifest = model_gate.export_sft(rows, tmp_path / "sft", val_ratio=0.0)
    assert manifest["total"] == 2
    text = (tmp_path / "sft" / "train.jsonl").read_text(encoding="utf-8")
    assert "REAL CODEGEN PROMPT" in text and "result = fixed" in text
    assert "UNRESOLVED PROMPT" not in text
