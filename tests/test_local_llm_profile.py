"""Local llama.cpp/Qwen profile validation, resolution and server flags."""

from __future__ import annotations

import pytest

from modules import local_llm_profile as profile_mod


def test_defaults_are_profile_consistent():
    profile = profile_mod.LocalLlmProfile()
    assert profile.slots == 1
    assert profile.context_tokens == 65536
    assert profile.enable_thinking is False
    assert profile.kv_cache_type == "q4_0"
    assert profile.available_input_tokens() > 0
    assert profile.input_char_limit() == 12000
    flags = profile.server_flags()
    assert "--jinja" in flags and "-np" in flags and "65536" in flags
    assert flags[flags.index("--cache-type-k") + 1] == "q4_0"


def test_normalize_patch_bounds_and_rejects_bad_values():
    clean = profile_mod.normalize_patch(
        {
            "prompt_tokens": 999999,
            "response_tokens": 1,
            "enable_thinking": "off",
            "kv_cache_type": "q8_0",
            "temperature": "0.25",
        }
    )
    assert clean["prompt_tokens"] == 32768
    assert clean["response_tokens"] == 64
    assert clean["enable_thinking"] is False
    assert clean["kv_cache_type"] == "q8_0"
    assert clean["temperature"] == 0.25
    with pytest.raises(KeyError):
        profile_mod.normalize_patch({"nope": 1})
    with pytest.raises(ValueError):
        profile_mod.normalize_patch({"enable_thinking": "maybe"})
    with pytest.raises(ValueError):
        profile_mod.normalize_patch({"kv_cache_type": "bad"})
    with pytest.raises(ValueError):
        profile_mod.normalize_patch("not-a-mapping")


def test_resolve_honours_yaml_profile_payload_and_env(monkeypatch):
    monkeypatch.setattr(
        "modules.orchestrator_config.local_llm_config",
        lambda: {"slots": 2, "prompt_tokens": 4000, "context_tokens": 32768, "parallel_requests": 5},
    )
    monkeypatch.setattr("core.config.load_payload", lambda: {"llamacpp_host": "http://127.0.0.1:9090"})
    profile = profile_mod.resolve()
    assert profile.slots == 2
    assert profile.parallel_requests == 2
    assert profile.prompt_tokens == 4000
    assert profile.host == "http://127.0.0.1:9090"
    monkeypatch.setenv("LLAMACPP_CTX", "16384")
    monkeypatch.setenv("LLAMACPP_THREADS", "4")
    profile = profile_mod.resolve()
    assert profile.context_tokens == 16384
    assert profile.threads == 4


def test_save_patch_persists_through_orchestrator_config(monkeypatch):
    store = {"payload": {}}

    def _load(_target=None):
        return dict(store["payload"])

    def _save(data, _target=None):
        store["payload"] = dict(data)

    import core.config

    monkeypatch.setattr(core.config, "load_payload", _load)
    monkeypatch.setattr(core.config, "save_payload", _save)
    import modules.orchestrator_config as config

    config.reset()
    data = profile_mod.save_patch({"prompt_tokens": 2048, "kv_cache_type": "q8_0"})
    assert data["prompt_tokens"] == 2048
    assert data["kv_cache_type"] == "q8_0"
    assert store["payload"]["orchestrator"]["local_llm"]["prompt_tokens"] == 2048
    config.reset()
    config.reload()


def test_llamacpp_chat_uses_profile_sampling_and_caller_override(monkeypatch):
    from modules import ai_model

    captured = {}

    class _Resp:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}

    def _post(url, json=None, **kwargs):
        captured.update(json or {})
        captured["_url"] = url
        return _Resp()

    monkeypatch.setattr(
        "modules.local_llm_profile.resolve",
        lambda: profile_mod.LocalLlmProfile(enable_thinking=True, temperature=0.15, top_p=0.8, seed=3),
    )
    monkeypatch.setattr(ai_model.requests, "post", _post)
    model = ai_model.LlamaCppModel(model="local", host="http://127.0.0.1:8080")
    assert model.complete("sys", "user", max_tokens=77, temperature=0.4) == "ok"
    assert captured["max_tokens"] == 77
    assert captured["temperature"] == 0.4
    assert captured["top_p"] == 0.8
    assert captured["seed"] == 3
    assert captured["enable_thinking"] is True
    assert captured["chat_template_kwargs"] == {"enable_thinking": True}
    assert captured["_url"] == "http://127.0.0.1:8080/v1/chat/completions"
