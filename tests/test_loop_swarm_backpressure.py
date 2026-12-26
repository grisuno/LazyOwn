"""Swarm backpressure: queue reading, deterministic downgrade and admission pause."""

from __future__ import annotations

from modules.loop import swarm_backpressure


def _enabled_payload() -> dict:
    return {"orchestrator": {"swarm": {"enabled": True}}}


def test_normal_deterministic_and_pause_thresholds(monkeypatch):
    monkeypatch.setattr(swarm_backpressure, "server_slot_snapshot", lambda payload=None, now=None: {})
    normal = swarm_backpressure.evaluate(
        {"waiting": 0, "inflight": 1, "slots": 2}, payload=_enabled_payload()
    )
    assert normal["action"] == "normal" and swarm_backpressure.llm_allowed(verdict=normal)
    deterministic = swarm_backpressure.evaluate(
        {"waiting": 2, "inflight": 2, "slots": 2}, payload=_enabled_payload()
    )
    assert deterministic["action"] == "deterministic"
    assert swarm_backpressure.llm_allowed(verdict=deterministic) is False
    assert swarm_backpressure.worker_role("codegen", verdict=deterministic) == "scout"
    paused = swarm_backpressure.evaluate(
        {"waiting": 8, "inflight": 2, "slots": 2}, payload=_enabled_payload()
    )
    assert paused["action"] == "pause"
    assert swarm_backpressure.admission_paused(verdict=paused) is True
    assert swarm_backpressure.worker_role("planner", verdict=paused) == "planner"


def test_flag_disabled_is_normal(monkeypatch):
    monkeypatch.setattr(swarm_backpressure, "server_slot_snapshot", lambda payload=None, now=None: {})
    verdict = swarm_backpressure.evaluate({"waiting": 99, "slots": 1}, payload={})
    assert verdict["action"] == "normal"
    assert swarm_backpressure.admission_paused(verdict=verdict) is False


def test_server_slots_saturation_triggers_deterministic(monkeypatch):
    monkeypatch.setattr(
        swarm_backpressure,
        "server_slot_snapshot",
        lambda payload=None, now=None: {"slots": 2, "busy": 2, "source": "server-slots"},
    )
    verdict = swarm_backpressure.evaluate({"waiting": 0, "inflight": 0, "slots": 2}, payload=_enabled_payload())
    assert verdict["action"] == "deterministic"
    assert verdict["busy"] == 2 and verdict["source"] == "server-slots"


def test_server_slot_snapshot_parses_and_caches(monkeypatch):
    swarm_backpressure.reset_cache()
    calls: list[str] = []

    def fake_http(url, timeout):
        calls.append(url)
        return [
            {"id": 0, "is_processing": True},
            {"id": 1, "is_processing": False},
            {"id": 2, "is_processing": True},
        ]

    monkeypatch.setattr("modules.loop.llm_pool._slot_base_url", lambda member: "http://slot-test")
    monkeypatch.setattr("modules.loop.llm_pool._http_json", fake_http)
    snap = swarm_backpressure.server_slot_snapshot(now=100.0)
    assert snap == {"slots": 3, "busy": 2, "source": "server-slots"}
    again = swarm_backpressure.server_slot_snapshot(now=101.0)
    assert again == snap and calls == ["http://slot-test/slots"]
    swarm_backpressure.reset_cache()


def test_worker_llm_ready_honours_backpressure(monkeypatch):
    from types import SimpleNamespace

    from modules.loop import worker_core

    monkeypatch.setattr(
        "modules.loop.worker_core._host",
        lambda: SimpleNamespace(live_llm_allowed=lambda: True, task_llm_chain=lambda *a, **k: [{"name": "m"}], LlmPool=lambda: SimpleNamespace(members=lambda: [])),
    )
    monkeypatch.setattr("modules.loop.swarm.enabled", lambda payload=None: True)
    monkeypatch.setattr(
        "modules.loop.swarm_backpressure.llm_allowed",
        lambda: False,
    )
    worker = object.__new__(worker_core.Worker)
    worker.store = object()
    worker.task_id = "t1"
    assert worker_core.Worker._llm_ready(worker) is False
    monkeypatch.setattr("modules.loop.swarm_backpressure.llm_allowed", lambda: True)
    assert worker_core.Worker._llm_ready(worker) is True


def test_admission_check_pauses_on_backpressure(monkeypatch):
    from modules.lazy_engine import LazyEngine

    engine = LazyEngine()
    task_id = engine.create_task("backpressure admission test")["task_id"]
    monkeypatch.setattr("modules.loop.swarm.enabled", lambda payload=None: True)
    monkeypatch.setattr(
        "modules.loop.swarm_backpressure.evaluate",
        lambda *a, **k: {"action": "pause", "reason": "llm queue waiting=9"},
    )
    decision = engine.admission_check(task_id)
    assert decision["admitted"] is False
    assert decision["reason"] == "backpressure"
    assert "waiting=9" in decision["detail"]
