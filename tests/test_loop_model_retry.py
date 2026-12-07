"""BDD for model-error backoff and quota-block bookkeeping.

Given a flaky or quota-exhausted model leg,
When the worker retries,
Then the delay grows exponentially under a cap and a quota hit records a
recoverable ``llm_quota`` blocked reason on the intent instead of losing it.
"""

from __future__ import annotations

import pytest

from modules.loop import paths as loop_paths


def _payload(monkeypatch, **values):
    import core.config

    monkeypatch.setattr(core.config, "load_payload", lambda: dict(values))


def test_model_error_policy_clamps_and_reads_payload(monkeypatch):
    import modules.lazy_loop as loop

    _payload(monkeypatch, model_error_retries=99, model_error_backoff_sec=2, model_error_backoff_max_sec=5)
    policy = loop.model_error_policy()
    assert policy["retries"] == 8
    assert policy["backoff"] == 2.0
    assert policy["backoff_max"] == 5.0


def test_model_error_backoff_is_exponential_and_capped(monkeypatch):
    import modules.lazy_loop as loop

    _payload(monkeypatch, model_error_backoff_sec=1.5, model_error_backoff_max_sec=5)
    assert loop.model_error_backoff(1) == pytest.approx(1.5)
    assert loop.model_error_backoff(2) == pytest.approx(3.0)
    assert loop.model_error_backoff(3) == pytest.approx(5.0)
    assert loop.model_error_backoff(9) == pytest.approx(5.0)


def test_task_store_round_trips_blocked_reason(tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    store = loop.TaskStore()
    task = store.create("blocked reason test")
    store.set_intent_blocked_reason(task.task_id, 7, "llm_quota")
    assert store.intent_blocked_reason(task.task_id, 7) == "llm_quota"
    assert store.intent_blocked_reason(task.task_id, 8) == ""


def test_mark_intent_quota_blocked_annotates_node_and_store(tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    store = loop.TaskStore()
    task = store.create("quota mark test")
    graph = loop.ExplorationGraph(task.task_id)
    intent = graph.add_node("intent", "probe the web tier")
    activity = loop.ActivityLog(task.task_id)
    loop.mark_intent_quota_blocked(store, graph, activity, task.task_id, intent.node_id, "quota exceeded")
    assert store.intent_blocked_reason(task.task_id, intent.node_id) == "llm_quota"
    assert graph.get(intent.node_id).meta["blocked_reason"] == "llm_quota"
    assert any(row.get("kind") == "quota" for row in activity.read(20))
