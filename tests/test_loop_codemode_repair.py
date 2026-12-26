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


def _extract(reply: str) -> str:
    from modules.lazy_loop import Worker

    return Worker._extract_script(reply)


def test_extract_script_complete_fence():
    assert _extract("```python\nx = 1\n```") == "x = 1"


def test_extract_script_plain_script_without_fence():
    reply = "import os\nresult = {'cwd': os.getcwd()}"

    assert _extract(reply) == reply


def test_extract_script_strips_truncated_opening_fence():
    reply = "```python\ntarget = '10.0.0.5'\nresult = {'target': target}"

    script = _extract(reply)

    assert script.startswith("target =")
    assert "```" not in script


def test_extract_script_handles_inline_fence_and_trailing_fence():
    reply = "```python target = '10.0.0.5'\nresult = {}```"

    assert _extract(reply) == "target = '10.0.0.5'\nresult = {}"


def test_extract_script_prefers_longest_complete_block():
    reply = "```python\nresult = {'a': 1}\n```\nand the real one:\n```python\nimport os\nresult = {'b': 2}\n```"

    script = _extract(reply)

    assert "import os" in script
    assert "```" not in script


def test_extract_script_rejects_prose_without_code():
    assert _extract("I could not produce a script") == ""


def test_reply_truncated_detects_unclosed_fence():
    from modules.lazy_loop import Worker

    assert Worker._reply_truncated("```python\nx = 1") is True
    assert Worker._reply_truncated("```python\nx = 1\n```") is False


def test_truncated_reply_raises_the_output_cap(worker_env, monkeypatch):
    import sdk.lazymode as lazymode

    loop, worker, _graph, intent, _tmp_path = worker_env
    caps: list[int] = []
    replies = ["```python\nresult = {'a': 1", "```python\nresult = {'a': 1}\n```"]

    def _complete(self, prompt, *a, **k):
        caps.append(k.get("max_tokens"))
        return replies.pop(0)

    monkeypatch.setattr(loop.LlmPool, "complete", _complete)
    monkeypatch.setattr(worker, "_codemode_max_tokens", lambda: 100)
    runs = {"n": 0}

    def _run(script, **kwargs):
        runs["n"] += 1
        if runs["n"] == 1:
            return _result(ok=False, error="SyntaxError: '[' was never closed")
        return _result(ok=True, result={"a": 1})

    monkeypatch.setattr(lazymode, "run", _run)
    outcome = {"facts": 0, "assets": 0, "findings": 0, "state": "done"}

    won = worker._lazymode_try(intent, outcome, [], None, loop.Budget(worker.store))

    assert won is True
    assert caps[0] == 100
    assert caps[1] > caps[0]


def test_next_token_cap_respects_the_safety_ceiling():
    from modules.lazy_loop import Worker

    assert Worker._next_token_cap(100, "x" * 40) == 522
    assert Worker._next_token_cap(10000, "x" * 400000) == 16384


def test_runtime_failure_resets_the_repair_counter(worker_env, monkeypatch):
    import core.config as core_config
    import sdk.lazymode as lazymode

    loop, worker, _graph, intent, _tmp_path = worker_env
    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {"loop_lazymode_repair_attempts": 1})
    calls = _patch_pool(
        monkeypatch,
        loop,
        [
            "```python\nresult = missing_one\n```",
            "```python\nresult = missing_two\n```",
            "```python\nresult = {'ok': True}\n```",
        ],
    )
    runs = {"n": 0}

    def _run(script, **kwargs):
        runs["n"] += 1
        if runs["n"] < 3:
            return _result(ok=False, error="NameError: name 'missing' is not defined")
        return _result(ok=True, result={"ok": True})

    monkeypatch.setattr(lazymode, "run", _run)
    outcome = {"facts": 0, "assets": 0, "findings": 0, "state": "done"}

    won = worker._lazymode_try(intent, outcome, [], None, loop.Budget(worker.store))

    assert won is True
    assert len(calls) == 3
    assert runs["n"] == 3


def test_runtime_failure_reset_is_bounded_by_the_hard_cap(worker_env, monkeypatch):
    import core.config as core_config
    import modules.loop.worker_lazymode as worker_lazymode
    import sdk.lazymode as lazymode

    loop, worker, _graph, intent, _tmp_path = worker_env
    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {"loop_lazymode_repair_attempts": 1})
    monkeypatch.setattr(worker_lazymode, "_MAX_REPAIR_ATTEMPTS", 2)
    calls = _patch_pool(
        monkeypatch,
        loop,
        [
            "```python\nresult = missing\n```",
            "```python\nresult = missing\n```",
            "```python\nresult = missing\n```",
        ],
    )
    monkeypatch.setattr(
        lazymode, "run", lambda script, **k: _result(ok=False, error="NameError: name 'missing' is not defined")
    )
    outcome = {"facts": 0, "assets": 0, "findings": 0, "state": "done"}

    won = worker._lazymode_try(intent, outcome, [], None, loop.Budget(worker.store))

    assert won is False
    assert len(calls) == 3


def test_codemode_lessons_key_by_toolchain_and_signature(worker_env):
    _loop, _worker, _graph, _intent, _tmp_path = worker_env
    codemode_lessons = __import__("modules.loop.codemode_lessons", fromlist=["x"])
    first = codemode_lessons.record_lesson(
        task_id="t1",
        intent="enumerate web",
        errors=["NameError: name 'x' is not defined"],
        solution="python fix",
        resolved=True,
        attempts=1,
        toolchain="python",
    )
    second = codemode_lessons.record_lesson(
        task_id="t1",
        intent="enumerate web",
        errors=["NameError: name 'x' is not defined"],
        solution="lua fix",
        resolved=False,
        attempts=2,
        toolchain="lua",
    )
    assert first is not None and second is not None
    assert codemode_lessons.lesson_key(first) != codemode_lessons.lesson_key(second)
    prompt = codemode_lessons.render_for_prompt("enumerate web", limit=5)
    assert "[python]" in prompt and "[lua]" in prompt
    sheet = (codemode_lessons._cheatsheet_path()).read_text(encoding="utf-8")
    assert "| python |" in sheet and "| lua |" in sheet


def test_budget_rechecked_each_repair_iteration(worker_env, monkeypatch):
    """Given a budget that is exhausted mid-loop, When repairs would continue, Then the loop stops."""
    import sdk.lazymode as lazymode

    loop, worker, _graph, intent, _tmp_path = worker_env
    calls = _patch_pool(
        monkeypatch,
        loop,
        [
            "```python\nresult = broken_one\n```",
            "```python\nresult = broken_two\n```",
            "```python\nresult = broken_three\n```",
        ],
    )
    monkeypatch.setattr(
        lazymode,
        "run",
        lambda script, **k: _result(ok=False, error="SyntaxError: invalid syntax"),
    )

    class _ExhaustingBudget:
        def __init__(self) -> None:
            self.checks = 0

        def check(self, task_id):
            self.checks += 1
            return {"ok": self.checks <= 2, "reason": "budget exhausted" if self.checks > 2 else ""}

    budget = _ExhaustingBudget()
    outcome = {"facts": 0, "assets": 0, "findings": 0, "state": "done"}
    assert worker._lazymode_try(intent, outcome, [], None, budget) is False
    assert len(calls) == 1
    assert budget.checks == 3
