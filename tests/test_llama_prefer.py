"""Local llama.cpp is always preferred over Groq when present."""

from __future__ import annotations

from modules.loop import llm_pool
from modules.loop import paths as loop_paths


def test_prefer_llamacpp_moves_local_first_stably():
    members = [
        {"name": "groq", "model": "groq:openai/gpt-oss-120b", "priority": 99},
        {"name": "llama-a", "model": "llamacpp:local-model", "priority": 1},
        {"name": "ollama", "model": "ollama:deepseek-r1:1.5b", "priority": 99},
        {"name": "llama-b", "model": "llamacpp:qwen", "priority": 0},
    ]
    assert [m["name"] for m in llm_pool.prefer_llamacpp(members)] == [
        "llama-a",
        "llama-b",
        "groq",
        "ollama",
    ]


def test_complete_calls_llama_first_even_with_explicit_groq_order(tmp_path, monkeypatch):
    import modules.llm_factory as factory

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    seen: list[str] = []
    monkeypatch.setattr(
        factory,
        "complete",
        lambda model, prompt, max_tokens=0, temperature=None: seen.append(model) or "ok",
    )
    pool = llm_pool.LlmPool()
    pool._health = None
    members = [
        {"name": "groq-cloud", "model": "groq:openai/gpt-oss-120b", "priority": 100},
        {"name": "llamacpp-local", "model": "llamacpp:local-model", "priority": 1},
    ]
    assert pool.complete("probe", members=members, honor_routing=False) == "ok"
    assert seen == ["llamacpp:local-model"]


def test_task_chain_orders_llama_first(monkeypatch):
    import core.config as core_config
    import modules.lazy_loop as loop

    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {})
    store = type(
        "_Store",
        (),
        {"llm_state": lambda self, task_id: {"members": [
            {"name": "groq", "model": "groq:gpt-oss-120b", "priority": 100},
            {"name": "llama", "model": "llamacpp:local-model", "priority": 1},
        ]}},
    )()
    chain = loop.task_llm_chain(store, "t1")
    assert [m["name"] for m in chain] == ["llama", "groq"]


def test_trust_filter_never_drops_local_llama(monkeypatch):
    from modules import model_trust

    monkeypatch.setattr(model_trust, "_config", lambda: {"enabled": True, "enforce": True})
    monkeypatch.setattr(model_trust, "load_report", lambda: {"enforce": True, "blocked_members": ["local", "groq"]})
    chain = [
        {"name": "local", "model": "llamacpp:local-model"},
        {"name": "groq", "model": "groq:gpt-oss-120b"},
    ]
    kept = model_trust.filter_members(chain)
    assert [m["name"] for m in kept] == ["local"]
