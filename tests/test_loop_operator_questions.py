"""Operator-question store, answer flow and stop signal."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from modules.agent_signal import split_stop, stop_result
from modules.loop import operator_questions


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def test_stop_signal_is_code_owned_and_stripped():
    marked = stop_result("pause now")
    assert marked.startswith("[[LAZYOWN_STOP]]")
    assert split_stop(marked) == ("pause now", True)
    assert split_stop("ordinary result") == ("ordinary result", False)


def test_agent_runner_stops_after_marked_tool_result():
    from modules.agent_runner import AgentRunner

    runner = AgentRunner(model=object())

    def halt():
        return stop_result("halt now")

    runner.register_tool_from_instance(halt)
    call = SimpleNamespace(id="1", function=SimpleNamespace(name="halt", arguments="{}"))
    runner._process_tool_call(call)
    assert runner.stop_requested is True
    assert runner.stop_message == "halt now"
    assert "halt now" in runner.conversation_history[-1]["content"]


def test_store_create_answer_cancel_and_expire(tmp_path, monkeypatch):
    _engine(tmp_path, monkeypatch)
    store = operator_questions.OperatorQuestionStore()
    first = store.create("t0001", 3, "solve the captcha", url="https://app.test/login")
    second = store.create("t0001", 4, "which host first?")
    assert first["id"] == "q0001" and second["id"] == "q0002"
    assert [row["id"] for row in store.pending("t0001")] == ["q0001", "q0002"]
    answered = store.answer("q0001", "done")
    assert answered["status"] == "answered"
    with pytest.raises(ValueError):
        store.answer("q0001", "again")
    cancelled = store.cancel("q0002")
    assert cancelled["status"] == "cancelled"
    third = store.create("t0001", 5, "otp")
    now = operator_questions.now_epoch()
    monkeypatch.setattr(operator_questions, "now_epoch", lambda: now + 10_000)
    assert store.expire(900) == 1
    assert store.get(third["id"])["status"] == "expired"


def test_answer_reopens_blocked_intent_and_resumes_paused_task(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("operator hand-off")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    intent = graph.add_node("intent", "log into the portal", state="blocked")
    engine.store.pause(task_id)
    store = operator_questions.OperatorQuestionStore()
    question = store.create(task_id, intent.node_id, "complete the login", url="https://app.test/login")
    result = operator_questions.answer_question(question["id"], "logged in")
    assert result["intent_reopened"] is True
    assert result["task_status"] == "running"
    graph.reload()
    assert graph.get(intent.node_id).state == "open"
    fresh = loop.TaskStore()
    assert "logged in" in fresh.steer_for(task_id, intent.node_id)
    assert fresh.get(task_id)["status"] == "running"


def test_browser_answer_reuses_synced_cookies_and_reports_no_values(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("browser hand-off")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    intent = graph.add_node("intent", "pass the captcha", state="blocked")
    import modules.browser_sync as browser_sync

    monkeypatch.setattr(browser_sync, "_SESSIONS_DIR", tmp_path)
    sync_dir = tmp_path / "browser_sync"
    sync_dir.mkdir()
    (sync_dir / "profile.json").write_text(
        json.dumps(
            {
                "synced_at": 1,
                "cookies": [
                    {
                        "domain": "app.test",
                        "name": "sid",
                        "value": "super-secret",
                        "path": "/",
                        "secure": True,
                        "hostOnly": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    store = operator_questions.OperatorQuestionStore()
    question = store.create(task_id, intent.node_id, "complete the captcha", url="https://app.test/login")
    result = operator_questions.answer_question(question["id"], "", require_browser_sync=True)
    assert result["browser_sync"]["synced"] is True
    assert result["browser_sync"]["cookies"] == 1
    assert "super-secret" not in json.dumps(result)
    assert "synced cookie" in result["question"]["answer"]
    assert "super-secret" not in result["question"]["answer"]


def test_browser_answer_is_refused_without_a_synced_session(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("browser hand-off")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    intent = graph.add_node("intent", "pass the captcha", state="blocked")
    import modules.browser_sync as browser_sync

    monkeypatch.setattr(browser_sync, "_SESSIONS_DIR", tmp_path)
    store = operator_questions.OperatorQuestionStore()
    question = store.create(task_id, intent.node_id, "complete the captcha", url="https://app.test/login")
    with pytest.raises(ValueError, match="no synced browser session"):
        operator_questions.answer_question(question["id"], "", require_browser_sync=True)
    assert store.get(question["id"])["status"] == "pending"


def test_text_tool_protocol_recognizes_ask_operator():
    from modules.loop.worker_agentic import _parse_text_tool

    assert _parse_text_tool('{"tool": "ask_operator", "question": "enter the OTP", "url": "https://app.test"}') == {
        "tool": "ask_operator",
        "question": "enter the OTP",
        "url": "https://app.test",
        "image_path": "",
    }
