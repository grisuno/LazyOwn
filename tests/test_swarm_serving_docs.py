"""Swarm serving presets and flag defaults are documented and parseable."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_orchestrator_yaml_has_swarm_defaults_and_serving_presets():
    import yaml

    doc = yaml.safe_load((ROOT / "config" / "orchestrator.yaml").read_text(encoding="utf-8"))
    swarm = doc["swarm"]
    assert swarm["enabled"] is False
    assert swarm["roles"]["scout"]["llm"] is False
    assert swarm["roles"]["codegen"]["min_model_b"] == 7
    assert swarm["roles"]["verifier"]["min_model_b"] == 3
    main = swarm["serving"]["main"]
    small = swarm["serving"]["small"]
    assert main["gpu"] == 0 and small["gpu"] == 1
    assert main["flags"] == ["-np", "2", "-fa", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0", "-c", "16384"]
    assert small["flags"] == ["-np", "4", "-c", "8192"]
    assert small["max_params_b"] == 4


def test_swarm_serving_docs_cover_gpu_slots_moe_and_no_tensor_split():
    text = (ROOT / "docs" / "swarm-serving.md").read_text(encoding="utf-8")
    assert "CUDA_VISIBLE_DEVICES=0" in text and "CUDA_VISIBLE_DEVICES=1" in text
    assert "-np 2 -fa --cache-type-k q8_0 --cache-type-v q8_0 -c 16384" in text
    assert "-np 4 -c 8192" in text
    assert "--n-cpu-moe" in text
    assert "--tensor-split" in text
    assert "Do **not** use `--tensor-split`" in text
    assert "orchestrator.swarm.enabled" in text


def test_swarm_disabled_by_default_even_with_yaml(monkeypatch):
    from modules.loop import swarm

    monkeypatch.setattr("core.config.load_payload", lambda *a, **k: {})
    assert swarm.enabled() is False
    assert swarm.enabled({"orchestrator": {"swarm": {"enabled": True}}}) is True
