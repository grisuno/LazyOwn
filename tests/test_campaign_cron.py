"""Persistent campaign cron: schedules, claims, executors and scheduler."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _reset_cron_scheduler():
    from modules import campaign_cron

    campaign_cron.stop_scheduler()
    campaign_cron._SCHEDULER = None
    yield
    campaign_cron.stop_scheduler()
    campaign_cron._SCHEDULER = None


def test_parse_schedule_and_next_run_variants():
    from modules import campaign_cron

    asserted = datetime(2026, 1, 1, 10, 7, 0).timestamp()
    nxt = campaign_cron.next_run_for("*/15 * * * *", asserted)
    assert datetime.fromtimestamp(nxt) == datetime(2026, 1, 1, 10, 15, 0)
    assert campaign_cron.next_run_for("every:90", 1000.0) == 1090.0
    daily = campaign_cron.next_run_for("30 02 * * *", asserted)
    assert datetime.fromtimestamp(daily) == datetime(2026, 1, 2, 2, 30, 0)
    assert campaign_cron.parse_schedule("23:45")["type"] == "cron"
    with pytest.raises(ValueError):
        campaign_cron.parse_schedule("not a schedule")
    with pytest.raises(ValueError):
        campaign_cron.parse_schedule("every:0")
    with pytest.raises(ValueError):
        campaign_cron.parse_schedule("99 * * * *")


def test_add_list_update_toggle_remove():
    from modules import campaign_cron

    job = campaign_cron.add_job(
        "nightly_recon",
        "every:3600",
        kind="command",
        payload={"command": "lazynmap"},
        now=1000.0,
    )
    assert job["name"] == "nightly_recon"
    assert job["next_run"] == 4600.0
    assert campaign_cron.get_job("nightly_recon")["kind"] == "command"
    updated = campaign_cron.add_job(
        "nightly_recon",
        "every:120",
        kind="task",
        payload={"goal": "recon the lab"},
        now=2000.0,
    )
    assert updated["kind"] == "task"
    assert updated["next_run"] == 2120.0
    assert campaign_cron.set_enabled("nightly_recon", False, now=2000.0) is True
    disabled = campaign_cron.get_job("nightly_recon")
    assert disabled["enabled"] is False and disabled["next_run"] == 0.0
    assert campaign_cron.set_enabled("nightly_recon", True, now=2100.0) is True
    assert campaign_cron.get_job("nightly_recon")["next_run"] == 2220.0
    assert campaign_cron.remove_job("nightly_recon") is True
    assert campaign_cron.get_job("nightly_recon") is None


def test_validation_rejects_bad_jobs():
    from modules import campaign_cron

    with pytest.raises(ValueError):
        campaign_cron.add_job("bad name!", "every:60", payload={"command": "x"})
    with pytest.raises(ValueError):
        campaign_cron.add_job("ok", "every:60", kind="nope", payload={"command": "x"})
    with pytest.raises(ValueError):
        campaign_cron.add_job("ok", "every:60", payload={})
    with pytest.raises(ValueError):
        campaign_cron.add_job("ok", "every:60", kind="chain", payload={})
    with pytest.raises(ValueError):
        campaign_cron.add_job("ok", "every:60", kind="task", payload={})
    with pytest.raises(ValueError):
        campaign_cron.add_job("ok", "every:60", payload={"command": "x"}, misfire="weird")


def test_legacy_mcp_cron_imports_once(tmp_path, monkeypatch):
    from modules import campaign_cron

    legacy = tmp_path / "scheduled.json"
    legacy.write_text(
        json.dumps([{"id": "abc12345", "time": "23:59", "command": "whoami", "args": "-a"}]),
        encoding="utf-8",
    )
    monkeypatch.setattr(campaign_cron, "LEGACY_MCP_CRON_FILE", legacy)
    jobs = campaign_cron.list_jobs()
    imported = [job for job in jobs if job["name"] == "legacy-abc12345"]
    assert imported
    assert imported[0]["payload"]["command"] == "whoami -a"
    assert imported[0]["created_by"] == "legacy-mcp"
    legacy.write_text(
        json.dumps(
            [
                {"id": "abc12345", "time": "23:59", "command": "whoami", "args": "-a"},
                {"id": "deadbeef", "time": "01:00", "command": "id"},
            ]
        ),
        encoding="utf-8",
    )
    names = {job["name"] for job in campaign_cron.list_jobs()}
    assert "legacy-abc12345" in names
    assert "legacy-deadbeef" not in names


def test_run_due_claims_once_and_records_run():
    from modules import campaign_cron

    campaign_cron.add_job("cmd_one", "every:60", payload={"command": "echo hi"}, now=1000.0)
    calls: list[str] = []

    def executor(command: str) -> str:
        calls.append(command)
        return f"ran {command}"

    first = campaign_cron.run_due(1060.0, executor=executor)
    assert [row["name"] for row in first] == ["cmd_one"]
    assert first[0]["status"] == "ok"
    assert calls == ["echo hi"]
    again = campaign_cron.run_due(1060.0, executor=executor)
    assert again == []
    assert calls == ["echo hi"]
    job = campaign_cron.get_job("cmd_one")
    assert job["last_run"] == 1060.0
    assert job["next_run"] == 1120.0
    runs = campaign_cron.recent_runs("cmd_one")
    assert runs and runs[0]["status"] == "ok"


def test_misfire_skip_records_missed_and_run_once_executes():
    from modules import campaign_cron

    campaign_cron.add_job("skip_job", "every:60", payload={"command": "echo skip"}, now=1000.0, misfire="skip")
    campaign_cron.add_job("once_job", "every:60", payload={"command": "echo once"}, now=1000.0, misfire="run_once")
    calls: list[str] = []

    def executor(command: str) -> str:
        calls.append(command)
        return "done"

    results = campaign_cron.run_due(1241.0, executor=executor)
    assert [row["name"] for row in results] == ["once_job"]
    assert calls == ["echo once"]
    missed = [row for row in campaign_cron.recent_runs("skip_job") if row["status"] == "missed"]
    assert missed


def test_command_failure_status_is_recorded():
    from modules import campaign_cron

    campaign_cron.add_job("bad_cmd", "every:60", payload={"command": "nope"}, now=1000.0)
    results = campaign_cron.run_due(1060.0, executor=lambda command: "execution failed: denied")
    assert results[0]["status"] == "failed"
    assert campaign_cron.recent_runs("bad_cmd")[0]["status"] == "failed"


def test_task_job_uses_task_creator():
    from modules import campaign_cron

    campaign_cron.add_job(
        "task_job",
        "every:60",
        kind="task",
        payload={"goal": "enumerate smb", "description": "scheduled"},
        now=1000.0,
    )
    seen: list[tuple[str, str]] = []

    def creator(goal: str, description: str) -> dict:
        seen.append((goal, description))
        return {"task_id": "t0042"}

    results = campaign_cron.run_due(1060.0, task_creator=creator)
    assert results[0]["status"] == "ok"
    assert "t0042" in results[0]["detail"]
    assert seen == [("enumerate smb", "scheduled")]


def test_chain_job_invokes_chain_runner(monkeypatch):
    from modules import campaign_cron

    campaign_cron.add_job(
        "chain_job",
        "every:60",
        kind="chain",
        payload={"chain": "demo", "target": "10.0.0.5"},
        now=1000.0,
    )
    captured: dict = {}

    class _FakeRunner:
        def __init__(self, chain, **kwargs):
            captured["chain"] = chain.name if hasattr(chain, "name") else chain
            captured["kwargs"] = kwargs

        def run(self):
            return SimpleNamespace(ok=True, run_id="run-1", reason="")

    import modules.chain_registry as chain_registry_module
    import modules.chain_runner as chain_runner_module

    monkeypatch.setattr(chain_registry_module, "get", lambda name: SimpleNamespace(name=name))
    monkeypatch.setattr(chain_runner_module, "ChainRunner", _FakeRunner)
    results = campaign_cron.run_due(1060.0, executor=lambda command: "unused")
    assert results[0]["status"] == "ok"
    assert captured["chain"] == "demo"
    assert captured["kwargs"]["tokens"]["target"] == "10.0.0.5"
    assert captured["kwargs"]["tokens"]["adaptive"] == "1"


def test_scheduler_start_and_stop():
    from modules import campaign_cron

    status = campaign_cron.start_scheduler(tick_sec=0.2)
    assert status["running"] is True
    assert status["backend"] in ("apscheduler", "thread")
    campaign_cron.stop_scheduler()
    assert campaign_cron.scheduler_status()["running"] is False


def test_cron_stage_registered_and_engine_hook(monkeypatch):
    from modules import orchestrator_config
    from modules.loop import engine_core

    orchestrator_config.reload()
    assert orchestrator_config.stages().get("cron", {}).get("enabled") is True
    monkeypatch.setattr("modules.campaign_cron.run_due", lambda shell=None: [{"name": "x"}])
    assert engine_core._run_campaign_cron(None) == [{"name": "x"}]
