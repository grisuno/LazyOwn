"""LlmPool per-member slot semaphore bounds concurrent local model calls."""

from __future__ import annotations

import threading
import time

import pytest

from modules.loop import llm_pool


@pytest.fixture(autouse=True)
def _clean_slots():
    llm_pool.reset_slot_semaphores()
    yield
    llm_pool.reset_slot_semaphores()


def _member() -> dict:
    return {"name": "local", "model": "llamacpp:qwen-14b", "base_url": "http://slot-test", "priority": 1}


def test_slot_semaphore_caps_concurrent_holders(monkeypatch):
    monkeypatch.setattr(llm_pool, "_server_slot_count", lambda member, timeout=0.5: 2)
    pool = llm_pool.LlmPool()
    lock = threading.Lock()
    state = {"active": 0, "max": 0, "entered": 0}
    barrier = threading.Barrier(6)

    def worker() -> None:
        barrier.wait()
        with pool.slot(_member(), timeout=2.0):
            with lock:
                state["active"] += 1
                state["entered"] += 1
                state["max"] = max(state["max"], state["active"])
            time.sleep(0.03)
            with lock:
                state["active"] -= 1

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5.0)
    assert state["entered"] == 6
    assert state["max"] <= 2


def test_slot_timeout_when_server_saturated(monkeypatch):
    monkeypatch.setattr(llm_pool, "_server_slot_count", lambda member, timeout=0.5: 1)
    pool = llm_pool.LlmPool()
    acquired = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with pool.slot(_member(), timeout=1.0):
            acquired.set()
            release.wait(2.0)

    thread = threading.Thread(target=holder)
    thread.start()
    assert acquired.wait(1.0)
    with pytest.raises(TimeoutError):
        with pool.slot(_member(), timeout=0.05):
            pass
    release.set()
    thread.join(timeout=2.0)


def test_slot_count_from_props_or_slots_endpoints(monkeypatch):
    calls: list[str] = []

    def fake_http(url, timeout):
        calls.append(url)
        if url.endswith("/props"):
            return {"default_generation_settings": {"n_parallel": 2}}
        return [{"id": 0}, {"id": 1}]

    monkeypatch.setattr(llm_pool, "_http_json", fake_http)
    monkeypatch.setattr(llm_pool, "_slot_base_url", lambda member: "http://unit-test")
    assert llm_pool._server_slot_count({"model": "llamacpp:x"}) == 2
    assert calls == ["http://unit-test/props"]

    calls.clear()
    llm_pool.reset_slot_semaphores()
    monkeypatch.setattr(llm_pool, "_http_json", lambda url, timeout: (_ for _ in ()).throw(OSError("down")) if url.endswith("/props") else [{"id": 0}, {"id": 1}, {"id": 2}, {"id": 3}])
    assert llm_pool._server_slot_count({"model": "llamacpp:x"}) == 4
    assert calls == []


def test_complete_holds_slot_only_around_model_call(monkeypatch):
    monkeypatch.setattr(llm_pool, "_server_slot_count", lambda member, timeout=0.5: 2)
    events: list[str] = []

    class _SpySlot:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            events.append("slot-enter")
            return self._inner.__enter__()

        def __exit__(self, *exc):
            events.append("slot-exit")
            return self._inner.__exit__(*exc)

    pool = llm_pool.LlmPool()
    monkeypatch.setattr(pool, "_health", None)
    original_slot = pool.slot

    def spy_slot(member, timeout=None):
        return _SpySlot(original_slot(member, timeout=timeout))

    monkeypatch.setattr(pool, "slot", spy_slot)

    def fake_complete(model_spec, prompt, max_tokens=0, temperature=None):
        events.append("llm-call")
        return "ok"

    import modules.llm_factory as llm_factory

    monkeypatch.setattr(llm_factory, "complete", fake_complete)
    monkeypatch.setattr("modules.loop.llm_scheduler.shared_scheduler", lambda: type("S", (), {"acquire": lambda self, *a, **k: __import__("contextlib").nullcontext()})())
    out = pool.complete("hi", max_tokens=10, members=[_member()])
    assert out == "ok"
    assert events == ["slot-enter", "llm-call", "slot-exit"]
