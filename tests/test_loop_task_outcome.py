"""Task outcome baseline contracts."""

from __future__ import annotations

import json

from modules.loop import task_outcome


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import paths as loop_paths
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def test_outcome_counts_findings_intents_tokens_and_skills(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("outcome task")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    graph.add_node("intent", "probe login", state="done")
    graph.add_node("intent", "probe api", state="open")
    graph.add_node("finding", "SQLi login", meta={"severity": "high", "status": "verified"})
    graph.add_node("finding", "XSS search", meta={"severity": "medium", "status": "identified"})
    import modules.loop.tokens as tokens

    monkeypatch.setattr(tokens, "_shared_ledger", None)
    tokens.shared_ledger().charge(task_id, prompt_tokens=100, completion_tokens=20)
    import modules.loop.state_db as state_db
    from modules.loop import skill_usage

    monkeypatch.setattr(skill_usage, "thread_connection", lambda db_path=None: state_db.thread_connection(db_path))
    skill_usage.record("missing-skill", agent="worker-1", task_id=task_id, found=False)

    outcome = task_outcome.build(task_id)
    assert outcome["task_id"] == task_id
    assert outcome["findings"]["total"] == 2
    assert outcome["findings"]["by_severity"] == {"high": 1, "medium": 1}
    assert outcome["findings"]["by_status"] == {"identified": 1, "verified": 1}
    assert outcome["intents"]["total"] == 2
    assert outcome["intents"]["terminal"] == 1
    assert outcome["tokens"]["total"] == 120
    assert outcome["skills"]["misses"] == 1


def test_outcome_persists_and_reads_back(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("persisted outcome")["task_id"]
    saved = task_outcome.persist(task_id)
    assert saved["task_id"] == task_id
    assert task_outcome.latest(task_id)["task_id"] == task_id
    assert json.loads(task_outcome.render(task_id, persisted=True))["task_id"] == task_id


def test_unknown_task_keeps_zero_defaults(tmp_path, monkeypatch):
    _engine(tmp_path, monkeypatch)
    outcome = task_outcome.build("t9999")
    assert outcome["findings"]["total"] == 0
    assert outcome["tokens"]["total"] == 0
    assert task_outcome.latest("t9999") == {}
