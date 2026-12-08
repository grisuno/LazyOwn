"""A failing model member is retried before failover to a lower tier."""

from __future__ import annotations

from modules import lazy_loop, llm_factory


def _pool(monkeypatch):
    pool = lazy_loop.LlmPool()
    pool._health = None
    monkeypatch.setattr(pool, "_record", lambda *a, **k: None)
    monkeypatch.setattr(pool, "_record_raw", lambda *a, **k: None)
    monkeypatch.setattr(pool, "_record_ai_outcome", lambda *a, **k: None)
    monkeypatch.setattr(lazy_loop, "model_error_backoff", lambda _attempt: 0.0)
    return pool


def test_error_reply_retries_the_same_member_three_times(monkeypatch):
    calls: list[str] = []

    def _fake_complete(model, prompt, max_tokens=800, temperature=None, **kwargs):
        calls.append(model)
        return "[llm error]"

    monkeypatch.setattr(llm_factory, "complete", _fake_complete)
    pool = _pool(monkeypatch)
    out = pool.complete(
        "hello",
        members=[{"name": "fake", "model": "fake:model"}],
        honor_routing=False,
    )
    assert out == ""
    assert len(calls) == lazy_loop.LLM_MEMBER_RETRIES


def test_error_reply_then_success_stops_retrying(monkeypatch):
    replies = iter(["[llm error]", "hello world"])

    def _fake_complete(model, prompt, max_tokens=800, temperature=None, **kwargs):
        return next(replies, "hello world")

    monkeypatch.setattr(llm_factory, "complete", _fake_complete)
    pool = _pool(monkeypatch)
    out = pool.complete(
        "hello",
        members=[{"name": "fake", "model": "fake:model"}],
        honor_routing=False,
    )
    assert out == "hello world"


def test_retry_budget_is_at_least_three():
    assert lazy_loop.LLM_MEMBER_RETRIES >= 3
