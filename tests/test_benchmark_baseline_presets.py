"""Baseline attacker model fits 12GB; MoE offload documented; ablation snapshot."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_matrix_defaults_to_local_14b_with_moe_offload_preset():
    import yaml

    doc = yaml.safe_load((ROOT / "config" / "apt_emulation_matrix.yaml").read_text(encoding="utf-8"))
    assert doc["attacker_model"] == "local_14b"
    presets = doc["attacker_model_presets"]
    assert presets["local_14b"]["fit"] == "fits_single_12gb_gpu"
    assert presets["local_14b"]["vram_gb"] == 12
    moe = presets["local_30b_moe"]
    assert "--n-cpu-moe" in moe["llama_server_flags"]
    assert "tensor-split" not in moe["llama_server_flags"]


def test_docs_publish_ablation_metrics_and_model_constraints():
    text = (ROOT / "docs" / "apt-emulation-benchmark.md").read_text(encoding="utf-8")
    assert "local_14b" in text and "local_30b" in text
    assert "--n-cpu-moe" in text and "12GB" in text
    assert "never use `--tensor-split`" in text
    assert "d time-to-owned" in text and "d tokens-to-owned" in text
    assert "d repair_rate" in text and "d false_finding_rate" in text
    assert "claim_allowed=false" in text
    for feature in ("credit", "sensor_priors", "model_gate", "world_block", "episode_memory"):
        assert f"| {feature} |" in text
