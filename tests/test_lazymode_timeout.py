"""Code-mode wall-clock alignment and no repair loop on timeout."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from sdk import facade


def test_cap_timeout_respects_enclosing_deadline(monkeypatch):
    monkeypatch.setenv(facade._LAZYMODE_DEADLINE_ENV, str(time.time() + 31.0))
    capped = facade._cap_timeout(600.0)
    assert 1.0 <= capped <= 31.0
    monkeypatch.setenv(facade._LAZYMODE_DEADLINE_ENV, str(time.time() - 10.0))
    with pytest.raises(TimeoutError):
        facade._cap_timeout(10.0)


def test_recon_nmap_narrows_full_scan_to_known_ports_and_caps_timeout(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "world_model.json").write_text(
        json.dumps(
            {
                "hosts": {
                    "10.0.0.5": {
                        "services": {
                            "22": {"port": 22, "name": "ssh"},
                            "445": {"port": 445, "name": "microsoft-ds"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    calls = []

    def runner(command, timeout):
        calls.append((command, timeout))
        return ""

    monkeypatch.setattr(facade, "is_binary_present", lambda name: True)
    monkeypatch.setenv(facade._LAZYMODE_DEADLINE_ENV, str(time.time() + 30.0))
    api = facade.ReconApi(sessions, runner, lambda command, target: None)
    api.nmap("10.0.0.5", flags="-sV -p-", timeout=600.0)
    command, timeout = calls[0]
    assert "10.0.0.5" in command
    assert "-p 22,445" in command
    assert "-p-" not in command
    assert 1.0 <= timeout <= 30.0


def _worker_env(tmp_path, monkeypatch):
    import core.config as core_config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from modules.loop import paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {"loop_lazymode_repair_attempts": 3})
    monkeypatch.setattr(loop, "task_llm_chain", lambda *a, **k: [{"name": "m", "model": "llamacpp:local-model"}])
    monkeypatch.setattr(loop.LlmPool, "members", lambda self: [{"name": "m", "model": "llamacpp:local-model"}])
    engine = LazyEngine()
    task_id = engine.create_task("enumerate web surface on 10.0.0.5")["task_id"]
    engine.ensure_target(task_id, "10.0.0.5", "loop target")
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
    intent = graph.add_node("intent", "enumerate the web surface on 10.0.0.5", state="open")
    return loop, worker, intent


def test_timeout_failure_does_not_repair_or_repeat_script(tmp_path, monkeypatch):
    import sdk.lazymode as lazymode

    loop, worker, intent = _worker_env(tmp_path, monkeypatch)
    calls = []
    runs = []

    def complete(self, prompt, *a, **k):
        calls.append(prompt)
        return "```python\nresult = lazy.recon.nmap('10.0.0.5')\n```"

    def run(script, **kwargs):
        runs.append(script)
        return SimpleNamespace(ok=False, result=None, stdout="", error="timeout after 180.0s", duration_s=180.0)

    monkeypatch.setattr(loop.LlmPool, "complete", complete)
    monkeypatch.setattr(lazymode, "run", run)
    outcome = {"facts": 0, "assets": 0, "findings": 0, "state": "done"}
    won = worker._lazymode_try(intent, outcome, [], None, loop.Budget(worker.store))
    assert won is False
    assert len(calls) == 1
    assert len(runs) == 1


def test_same_runtime_error_does_not_reset_repair_budget(tmp_path, monkeypatch):
    import sdk.lazymode as lazymode

    loop, worker, intent = _worker_env(tmp_path, monkeypatch)
    calls = []

    def complete(self, prompt, *a, **k):
        calls.append(prompt)
        return "```python\nresult = missing_name\n```"

    def run(script, **kwargs):
        return SimpleNamespace(ok=False, result=None, stdout="", error="NameError: name 'missing_name'", duration_s=0.1)

    monkeypatch.setattr(loop.LlmPool, "complete", complete)
    monkeypatch.setattr(lazymode, "run", run)
    outcome = {"facts": 0, "assets": 0, "findings": 0, "state": "done"}
    worker._lazymode_try(intent, outcome, [], None, loop.Budget(worker.store))
    assert len(calls) <= 5
