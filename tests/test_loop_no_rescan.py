"""Planner gates against redundant scans and stale-world-model re-exploitation."""

from __future__ import annotations

import json
from datetime import datetime

import pytest


@pytest.fixture()
def planner_env(tmp_path, monkeypatch):
    import core.config as core_config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from modules.loop import paths as loop_paths

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", sessions)
    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {})
    monkeypatch.setattr(loop.LlmPool, "members", lambda self: [])
    monkeypatch.setattr(loop, "task_llm_chain", lambda *a, **k: [])
    engine = LazyEngine()
    task_id = engine.create_task("gain initial access on 10.0.0.5")["task_id"]
    engine.ensure_target(task_id, "10.0.0.5", "loop target")
    graph = loop.ExplorationGraph(task_id)
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    return loop, planner, graph, sessions


def _world(sessions, *, state="enumerated", credentials=None):
    (sessions / "world_model.json").write_text(
        json.dumps(
            {
                "hosts": {
                    "10.0.0.5": {
                        "state": state,
                        "os_hint": "windows",
                        "services": {"22": {"port": 22, "name": "ssh"}, "445": {"port": 445, "name": "microsoft-ds"}},
                        "last_updated": datetime.now().isoformat(),
                    }
                },
                "credentials": credentials or [],
            }
        ),
        encoding="utf-8",
    )


def test_full_scan_candidate_is_dropped_when_surface_known(planner_env, monkeypatch):
    loop, planner, graph, sessions = planner_env
    _world(sessions)
    monkeypatch.setattr(planner, "_agentic_enabled", lambda: False)
    monkeypatch.setattr(loop, "_target_foothold_proven", lambda *a, **k: True)
    monkeypatch.setattr(
        planner,
        "_candidates",
        lambda: [
            ("run action: nmap -sV -p- 10.0.0.5", [], [], 9),
            ("run action: nmap -sV -p 22,445 10.0.0.5", [], [], 8),
        ],
    )
    created = planner.plan([])
    texts = [node.text for node in created]
    assert not any("-p-" in text for text in texts)
    assert any("-p 22,445" in text for text in texts)
    assert planner._target_surface_known("10.0.0.5") is True


def test_exploited_world_state_asks_verify_not_initial_access(planner_env):
    _loop, planner, _graph, sessions = planner_env
    _world(sessions, state="exploited")
    candidate = planner._initial_access_candidate(set())
    assert candidate is not None
    assert candidate[0] == "verify existing foothold on 10.0.0.5"


def test_has_creds_reads_world_model_for_host_only(planner_env, monkeypatch):
    _loop, planner, _graph, sessions = planner_env
    _world(sessions, credentials=[{"value": "svc:Secret1!", "host": "10.0.0.5"}])
    assert planner._has_creds("10.0.0.5") is True
    assert planner._has_creds("10.0.0.6") is False


def test_worker_steps_verify_foothold_through_atomic_verify(planner_env):
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine

    _mod, planner, graph, sessions = planner_env
    _world(sessions, state="exploited")
    engine = LazyEngine()
    task_id = engine.create_task("gain initial access on 10.0.0.5")["task_id"]
    engine.ensure_target(task_id, "10.0.0.5", "loop target")
    graph = loop.ExplorationGraph(task_id)
    intent = graph.add_node("intent", "verify existing foothold on 10.0.0.5")
    worker = loop.Worker(
        "worker-1",
        task_id,
        engine.assets,
        graph,
        loop.ActivityLog(task_id),
        loop.TrafficLog(task_id),
        loop.Guard(task_id),
        engine.store,
    )
    assert worker._steps_for(intent) == ["atomic_shell 10.0.0.5 --verify"]


def test_fresh_scan_without_services_marks_surface_known(planner_env):
    import time

    _loop, planner, _graph, sessions = planner_env
    (sessions / "world_model.json").write_text(
        json.dumps(
            {
                "hosts": {"10.0.0.5": {"state": "scanned", "services": {}, "last_updated": datetime.now().isoformat()}},
                "credentials": [],
            }
        ),
        encoding="utf-8",
    )
    scan = sessions / "scan_10.0.0.5_full.nmap.xml"
    scan.write_text("<nmaprun/>", encoding="utf-8")
    now = time.time()
    import os

    os.utime(scan, (now, now))
    assert planner._target_surface_known("10.0.0.5") is True
