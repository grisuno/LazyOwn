"""BDD for codegen model-size gating.

Given a local llama.cpp server tagged only ``local-model`` next to a tiny
ollama fallback, When the worker decides whether codegen is safe, Then it
probes the server's real parameter count (not the smallest tagged pool
member) and lets the big model drive codegen.
"""

from __future__ import annotations

from modules.loop import worker_lazymode as lm


class _Worker(lm.WorkerLazymodeMixin):
    def _lazymode_payload(self):
        return {}


def test_llamacpp_probe_wins_over_tiny_tagged_fallback(monkeypatch):
    monkeypatch.setattr(lm, "_llamacpp_loaded_size_b", lambda: 56.4)
    worker = _Worker()
    members = [
        {"name": "llamacpp-local", "model": "llamacpp:local-model"},
        {"name": "ollama-local", "model": "ollama:deepseek-r1:1.5b"},
    ]
    too_small, active, threshold = worker._model_too_small(worker._codegen_members(members))
    assert too_small is False
    assert active == 56.4
    assert threshold == 7.0


def test_only_tiny_member_still_skips_codegen(monkeypatch):
    monkeypatch.setattr(lm, "_llamacpp_loaded_size_b", lambda: None)
    worker = _Worker()
    too_small, active, _threshold = worker._model_too_small(
        worker._codegen_members([{"name": "ollama", "model": "ollama:deepseek-r1:1.5b"}])
    )
    assert too_small is True
    assert active == 1.5


def test_unknown_size_never_blocks_codegen(monkeypatch):
    monkeypatch.setattr(lm, "_llamacpp_loaded_size_b", lambda: None)
    worker = _Worker()
    too_small, active, _threshold = worker._model_too_small([{"name": "x", "model": "custom:whatever"}])
    assert too_small is False
    assert active is None


def test_codegen_members_orders_largest_first(monkeypatch):
    monkeypatch.setattr(lm, "_llamacpp_loaded_size_b", lambda: 56.4)
    worker = _Worker()
    members = [
        {"name": "ollama", "model": "ollama:deepseek-r1:1.5b"},
        {"name": "llamacpp", "model": "llamacpp:local-model"},
    ]
    ordered = worker._codegen_members(members)
    assert ordered[0]["name"] == "llamacpp"
    assert ordered[1]["name"] == "ollama"


def test_configured_backend_beats_a_bigger_cloud_tag(monkeypatch):
    monkeypatch.setattr(lm, "_llamacpp_loaded_size_b", lambda: 56.4)
    worker = _Worker()
    worker._lazymode_payload = lambda: {"llm_backend": "llamacpp"}
    members = [
        {"name": "groq", "model": "groq:openai/gpt-oss-120b"},
        {"name": "llamacpp", "model": "llamacpp:local-model"},
        {"name": "ollama", "model": "ollama:deepseek-r1:1.5b"},
    ]
    ordered = worker._codegen_members(members)
    assert [m["name"] for m in ordered][0] == "llamacpp"


def test_codegen_capable_members_drops_subfloor_and_other_backends(monkeypatch):
    monkeypatch.setattr(lm, "_llamacpp_loaded_size_b", lambda: 56.4)
    worker = _Worker()
    worker._lazymode_payload = lambda: {"llm_backend": "llamacpp"}
    members = [
        {"name": "llamacpp", "model": "llamacpp:local-model"},
        {"name": "ollama", "model": "ollama:deepseek-r1:1.5b"},
        {"name": "groq", "model": "groq:openai/gpt-oss-120b"},
    ]
    capable = worker._codegen_capable_members(worker._codegen_members(members), 7.0)
    assert [m["name"] for m in capable] == ["llamacpp"]


def test_failed_calibration_cannot_veto_a_known_large_model(monkeypatch):
    monkeypatch.setattr(lm, "_llamacpp_loaded_size_b", lambda: 56.4)
    monkeypatch.setattr("modules.model_trust.calibrated_codegen_allowed", lambda members: False)
    worker = _Worker()
    too_small, active, threshold = worker._model_too_small(
        [{"name": "llamacpp", "model": "llamacpp:local-model"}]
    )
    assert too_small is False
    assert active == 56.4
    assert threshold == 7.0


def test_size_floor_still_blocks_tiny_model_when_calibration_passes(monkeypatch):
    monkeypatch.setattr("modules.model_trust.calibrated_codegen_allowed", lambda members: True)
    worker = _Worker()
    too_small, active, threshold = worker._model_too_small(
        [{"name": "ollama", "model": "ollama:deepseek-r1:1.5b"}]
    )
    assert too_small is True
    assert active == 1.5
    assert threshold == 7.0


def test_unknown_size_never_blocks_even_when_calibration_fails(monkeypatch):
    monkeypatch.setattr("modules.model_trust.calibrated_codegen_allowed", lambda members: False)
    worker = _Worker()
    too_small, active, threshold = worker._model_too_small([{"name": "custom", "model": "custom:model"}])
    assert too_small is False
    assert active is None
    assert threshold == 7.0


def test_codegen_keeps_llama_even_when_groq_is_configured(monkeypatch):
    monkeypatch.setattr(lm, "_llamacpp_loaded_size_b", lambda: 56.4)
    worker = _Worker()
    worker._lazymode_payload = lambda: {"llm_backend": "groq"}
    members = [
        {"name": "groq", "model": "groq:openai/gpt-oss-120b"},
        {"name": "llamacpp", "model": "llamacpp:local-model"},
    ]
    ordered = worker._codegen_members(members)
    assert ordered[0]["name"] == "llamacpp"
    capable = worker._codegen_capable_members(ordered, 7.0)
    assert [m["name"] for m in capable] == ["llamacpp"]
