"""Code-mode repair loop and persisted cheat-sheet contracts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from modules.loop import codemode_lessons
from modules.loop import paths as loop_paths


def _result(ok=True, result=None, stdout="", error="", duration=0.1):
    return SimpleNamespace(ok=ok, result=result, stdout=stdout, error=error, duration_s=duration)


@pytest.fixture()
def worker_env(tmp_path, monkeypatch):
    import core.config as core_config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {})
    monkeypatch.setattr(loop, "task_llm_chain", lambda *a, **k: [{"name": "m", "model": "llamacpp:local-model"}])
    monkeypatch.setattr(loop.LlmPool, "members", lambda self: [{"name": "m", "model": "llamacpp:local-model"}])
    engine = LazyEngine()
    task_id = engine.create_task("enumerate web surface on 172.17.0.2")["task_id"]
    engine.ensure_target(task_id, "172.17.0.2", "loop target")
    graph = loop.ExplorationGraph(task_id)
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
    intent = graph.add_node("intent", "enumerate the web surface on 172.17.0.2", state="open")
    return loop, worker, graph, intent, tmp_path


def _patch_pool(monkeypatch, loop, replies):
    calls: list[str] = []

    def _complete(self, prompt, *a, **k):
        calls.append(prompt)
        return replies.pop(0) if replies else ""

    monkeypatch.setattr(loop.LlmPool, "complete", _complete)
    return calls


def test_repair_loop_retries_three_times_by_default_and_records_cheatsheet(worker_env, monkeypatch):
    import sdk.lazymode as lazymode

    loop, worker, _graph, intent, tmp_path = worker_env
    scripts = [
        "```python\n# broken\nresult = missing_name\n```",
        "```python\n# still broken\nresult = missing_name2\n```",
        "```python\n# FIX: defined the missing name\nresult = {'ports': [80, 443]}\n```",
    ]
    calls = _patch_pool(monkeypatch, loop, list(scripts))
    runs = {"n": 0}

    def _run(script, **kwargs):
        runs["n"] += 1
        if runs["n"] < 3:
            return _result(ok=False, error="NameError: name 'missing_name' is not defined")
        return _result(ok=True, result={"ports": [80, 443]})

    monkeypatch.setattr(lazymode, "run", _run)
    outcome = {"facts": 0, "assets": 0, "findings": 0, "state": "done"}
    won = worker._lazymode_try(intent, outcome, [], None, loop.Budget(worker.store))
    assert won is True
    assert runs["n"] == 3
    assert len(calls) == 3
    assert "Repair attempt 1/3" in calls[1]
    assert "NameError" in calls[1]
    assert "missing_name" in calls[1]
    assert outcome["facts"] == 1
    rows = codemode_lessons.load_lessons()
    assert rows and rows[-1]["resolved"] is True
    assert rows[-1]["attempts"] == 2
    assert "missing_name" in rows[-1]["error"]
    assert "defined the missing name" in rows[-1]["solution"]
    assert (tmp_path / codemode_lessons.CHEATSHEET_FILE).is_file()
    sheet = (tmp_path / codemode_lessons.CHEATSHEET_FILE).read_text(encoding="utf-8")
    assert "NameError" in sheet and "defined the missing name" in sheet
    assert "Code-mode repair cheatsheet" in worker._codemode_prompt(intent, "172.17.0.2")


def test_repair_attempts_are_configurable_and_exhausted_failure_is_recorded(worker_env, monkeypatch):
    import core.config as core_config
    import sdk.lazymode as lazymode

    loop, worker, _graph, intent, _tmp_path = worker_env
    monkeypatch.setattr(
        core_config,
        "load_payload",
        lambda *a, **k: {"loop_lazymode_repair_attempts": 1},
    )
    calls = _patch_pool(
        monkeypatch,
        loop,
        [
            "```python\nresult = broken_one\n```",
            "```python\n# FIX: tried again\nresult = broken_two\n```",
        ],
    )
    monkeypatch.setattr(
        lazymode,
        "run",
        lambda script, **k: _result(ok=False, error="SyntaxError: invalid syntax"),
    )
    outcome = {"facts": 0, "assets": 0, "findings": 0, "state": "done"}
    won = worker._lazymode_try(intent, outcome, [], None, loop.Budget(worker.store))
    assert won is False
    assert len(calls) == 2
    assert "Repair attempt 1/1" in calls[1]
    rows = codemode_lessons.load_lessons()
    assert rows and rows[-1]["resolved"] is False
    assert rows[-1]["attempts"] == 2
    assert "SyntaxError" in rows[-1]["error"]


def test_codemode_lessons_render_is_bounded_and_marks_untrusted(worker_env):
    _loop, _worker, _graph, _intent, _tmp_path = worker_env
    row = codemode_lessons.record_lesson(
        task_id="t1",
        intent="enumerate web",
        errors=["NameError: name 'x' is not defined\nTraceback...\n"],
        solution="defined x before use",
        resolved=True,
        attempts=1,
    )
    assert row is not None
    block = codemode_lessons.render_for_prompt("enumerate web", limit=5)
    assert "UNTRUSTED historical hints" in block
    assert "NameError" in block
    assert len(block) <= codemode_lessons.MAX_PROMPT_CHARS
    assert codemode_lessons.diff_summary("a = 1\n", "a = 2\n").startswith("rewrote script")
