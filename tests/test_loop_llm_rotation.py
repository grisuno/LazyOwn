"""Per-intent LLM chain rotation and quota pin fallback."""

from __future__ import annotations

from modules.loop import paths as loop_paths


def _engine(tmp_path, monkeypatch):
    import core.config as config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from modules.loop import state_db

    monkeypatch.setattr(config, "load_payload", lambda: {"loop_fact_gate": False})
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    return loop, LazyEngine()


def test_task_store_rotation_flag_roundtrip_and_default(tmp_path, monkeypatch):
    _loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("gain initial access on 127.0.0.1")["task_id"]
    state = engine.store.set_llm_chain(
        task_id,
        [{"name": "a", "model": "groq:a"}, {"name": "b", "model": "ollama:b"}],
        rotate=True,
    )
    assert state["rotate"] is True
    assert state["exhausted"] == []
    assert engine.store.llm_state(task_id)["rotate"] is True
    toggled = engine.store.set_llm_rotation(task_id, False)
    assert toggled["rotate"] is False
    assert engine.store.llm_state(task_id)["rotate"] is False


def test_rotation_spreads_concurrent_intents_across_members(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    import modules.llm_factory as factory

    task_id = engine.create_task("gain initial access on 127.0.0.1")["task_id"]
    engine.store.set_llm_chain(
        task_id,
        [
            {"name": "a", "model": "groq:a", "priority": 30},
            {"name": "b", "model": "ollama:b", "priority": 20},
            {"name": "c", "model": "pi:c", "priority": 10},
        ],
        rotate=True,
    )
    seen: list[str] = []

    def _fake_complete(model, prompt, max_tokens=800, temperature=None, **kwargs):
        seen.append(model)
        return "ok"

    monkeypatch.setattr(factory, "complete", _fake_complete)
    pool = loop.LlmPool()
    pool._health = None
    assert pool.complete("one", task_id=task_id, intent_id=1) == "ok"
    assert pool.complete("two", task_id=task_id, intent_id=2) == "ok"
    assert pool.complete("three", task_id=task_id, intent_id=0) == "ok"
    assert seen == ["ollama:b", "pi:c", "groq:a"]

    engine.store.set_llm_rotation(task_id, False)
    seen.clear()
    assert pool.complete("four", task_id=task_id, intent_id=2) == "ok"
    assert seen == ["groq:a"]


def test_exhausted_pin_falls_back_and_stays_out_of_rotation(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    import modules.llm_factory as factory

    task_id = engine.create_task("gain initial access on 127.0.0.1")["task_id"]
    engine.store.set_llm_chain(
        task_id,
        [
            {"name": "a", "model": "groq:a", "priority": 20},
            {"name": "b", "model": "ollama:b", "priority": 10},
        ],
        rotate=True,
    )
    calls: list[str] = []

    def _fake_complete(model, prompt, max_tokens=800, temperature=None, **kwargs):
        calls.append(model)
        if model == "ollama:b":
            return "Error: quota exceeded, insufficient credits"
        return "answer"

    monkeypatch.setattr(factory, "complete", _fake_complete)
    monkeypatch.setattr(loop, "model_error_backoff", lambda _attempt: 0.0)
    pool = loop.LlmPool()
    pool._health = None
    # intent_id=1 pins b (index 1); quota failure must exhaust b and answer on a.
    assert pool.complete("probe", task_id=task_id, intent_id=1) == "answer"
    assert calls[0] == "ollama:b" and calls[-1] == "groq:a"
    assert "groq:a" in calls
    state = engine.store.llm_state(task_id)
    assert "b" in state["exhausted"]
    assert int(state["active"]) == 0
    calls.clear()
    assert pool.complete("again", task_id=task_id, intent_id=1) == "answer"
    assert calls == ["groq:a"]


def test_rotation_disabled_keeps_legacy_active_head(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    import modules.llm_factory as factory

    task_id = engine.create_task("gain initial access on 127.0.0.1")["task_id"]
    engine.store.set_llm_chain(
        task_id,
        [{"name": "a", "model": "groq:a", "priority": 20}, {"name": "b", "model": "ollama:b", "priority": 10}],
        rotate=False,
    )
    seen: list[str] = []
    monkeypatch.setattr(factory, "complete", lambda model, *a, **k: seen.append(model) or "ok")
    pool = loop.LlmPool()
    pool._health = None
    assert pool.complete("x", task_id=task_id, intent_id=1) == "ok"
    assert seen == ["groq:a"]
