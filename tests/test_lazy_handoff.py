"""Tests for the foothold-to-beacon handoff and OS-aware beacon loop.

Covers:
    - :mod:`modules.lazy_handoff` gating, dedupe and worker start.
    - :mod:`modules.beacon_loop` OS-aware platform resolution from
      ``sessions/os.json`` (written by the ``ping`` command) and the
      progressive playbook ladder (awareness -> discovery -> privesc ->
      exfil, persistence goal-gated).
    - ``atomic_cli.default_platform_for_target`` os_id mapping.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules import lazy_handoff
from modules.atomic_cli import default_platform_for_target
from modules.beacon_loop import (
    PRIVESC_COMMAND,
    BeaconLoopConfig,
    _platform_from_os_json,
    _wire_command,
    heuristic_plan,
    playbook_ladder,
    run_beacon_loop,
)


class TestHandoffClientId:
    def test_ids_are_unique_and_target_scoped(self):
        first = lazy_handoff._handoff_client_id("192.168.56.10")
        second = lazy_handoff._handoff_client_id("192.168.56.10")
        assert first != second
        assert first.startswith("beacon_192_168_56_10_")
        assert first.replace("_", "").replace("-", "").isalnum()
        assert len(first) < 64


class TestHandoffGate:
    def test_disabled_under_pytest(self, monkeypatch):
        monkeypatch.setenv("PYTEST_CURRENT_TEST", "1")
        assert lazy_handoff.handoff_enabled({"loop_beacon_handoff": True}) is False

    def test_env_kill_switch(self, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setenv(lazy_handoff.HANDOFF_ENV, "0")
        assert lazy_handoff.handoff_enabled({"loop_beacon_handoff": True}) is False

    def test_flag_off(self, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        assert lazy_handoff.handoff_enabled({"loop_beacon_handoff": False}) is False

    def test_flag_on(self, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.delenv(lazy_handoff.HANDOFF_ENV, raising=False)
        assert lazy_handoff.handoff_enabled({"loop_beacon_handoff": True}) is True


class TestHandoffStart:
    def _enable(self, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setenv(lazy_handoff.HANDOFF_ENV, "1")
        monkeypatch.setattr("core.config.load_payload", lambda *a, **kw: {"loop_beacon_handoff": True})

    def test_starts_once_per_host(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.5", sessions_dir=tmp_path) is True
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.5", sessions_dir=tmp_path) is False
        assert len(spawns) == 1
        assert lazy_handoff.already_handed_off("10.0.0.5", sessions_dir=tmp_path)

    def test_failed_marker_allows_retry(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        lazy_handoff.maybe_beacon_handoff("10.0.0.7", sessions_dir=tmp_path)
        lazy_handoff._mark_status("10.0.0.7", tmp_path, "failed")
        assert not lazy_handoff.already_handed_off("10.0.0.7", sessions_dir=tmp_path)
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.7", sessions_dir=tmp_path) is True
        assert len(spawns) == 2

    def test_stale_pending_marker_rearms_when_beacon_is_dead(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        stale = (datetime.now(UTC) - timedelta(seconds=lazy_handoff.HANDOFF_INFLIGHT_S + 60)).isoformat()
        lazy_handoff._marker_path("10.0.0.9", tmp_path).write_text(
            json.dumps({"status": "pending", "updated_at": stale}), encoding="utf-8"
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": False)
        assert not lazy_handoff.already_handed_off("10.0.0.9", sessions_dir=tmp_path)
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.9", sessions_dir=tmp_path) is True
        assert len(spawns) == 1

    def test_stale_pending_marker_blocks_when_beacon_is_live(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        stale = (datetime.now(UTC) - timedelta(seconds=lazy_handoff.HANDOFF_INFLIGHT_S + 60)).isoformat()
        lazy_handoff._marker_path("10.0.0.9", tmp_path).write_text(
            json.dumps({"status": "pending", "updated_at": stale}), encoding="utf-8"
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
        assert lazy_handoff.already_handed_off("10.0.0.9", sessions_dir=tmp_path)
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.9", sessions_dir=tmp_path) is False
        assert not spawns

    def test_deployed_marker_rearms_when_beacon_is_dead(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        marker = lazy_handoff._marker_path("10.0.0.8", tmp_path)
        marker.write_text(
            json.dumps(
                {
                    "target": "10.0.0.8",
                    "status": "deployed",
                    "updated_at": "2020-01-01T00:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": False)
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.8", sessions_dir=tmp_path) is True
        assert len(spawns) == 1

    def test_live_beacon_starts_new_handoff_with_fresh_id(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        from modules import orchestrator_config

        monkeypatch.setattr(
            orchestrator_config,
            "handoff_config",
            lambda *a, **k: {"enabled": True, "on_live_beacon": "new_id", "rounds": 4, "extra_deploy_probability": 0.5},
        )
        marker = lazy_handoff._marker_path("10.0.0.9", tmp_path)
        marker.write_text(
            json.dumps(
                {
                    "target": "10.0.0.9",
                    "status": "deployed",
                    "client_id": "linux_beacon",
                    "updated_at": "2020-01-01T00:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
        monkeypatch.setattr(lazy_handoff, "_live_beacon_client", lambda host, sessions, client_id="": "linux_beacon")
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        lines = []
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.9", sessions_dir=tmp_path, log=lines.append) is True
        assert len(spawns) == 1
        assert "--live-client" not in spawns[0][0]
        state = json.loads(marker.read_text(encoding="utf-8"))
        assert state["status"] == "pending"
        assert state["replaced_client_id"] == "linux_beacon"
        assert any("fresh client_id" in line for line in lines)

    def test_live_beacon_reuse_policy_resumes_loop_without_redeploy(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        from modules import orchestrator_config

        monkeypatch.setattr(
            orchestrator_config,
            "handoff_config",
            lambda *a, **k: {"enabled": True, "on_live_beacon": "reuse", "rounds": 4},
        )
        marker = lazy_handoff._marker_path("10.0.0.9", tmp_path)
        marker.write_text(
            json.dumps(
                {
                    "target": "10.0.0.9",
                    "status": "deployed",
                    "client_id": "linux_beacon",
                    "updated_at": "2020-01-01T00:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
        monkeypatch.setattr(lazy_handoff, "_live_beacon_client", lambda host, sessions, client_id="": "linux_beacon")
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.9", sessions_dir=tmp_path) is True
        assert len(spawns) == 1
        assert "--live-client" in spawns[0][0]
        assert spawns[0][0][-1] == "linux_beacon"
        state = json.loads(marker.read_text(encoding="utf-8"))
        assert state["status"] == "deployed"
        assert state["loop_state"] == "starting"

    def test_task_id_reaches_worker_and_marker(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.11", sessions_dir=tmp_path, task_id="t0011") is True
        argv = spawns[0][0]
        assert "--task-id" in argv
        assert argv[-1] == "t0011"
        state = json.loads(lazy_handoff._marker_path("10.0.0.11", tmp_path).read_text(encoding="utf-8"))
        assert state["task_id"] == "t0011"

    def test_windows_target_flows_to_worker(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        monkeypatch.setattr("modules.lazy_osinfer.host_os_for_target", lambda target: "windows")
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.6", sessions_dir=tmp_path) is True
        assert spawns and "--target" in spawns[0][0]

    def test_noop_without_target(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        assert lazy_handoff.maybe_beacon_handoff("", sessions_dir=tmp_path) is False


class TestOsInference:
    def test_samba_banner_does_not_win_over_linux_markers(self):
        from modules.lazy_osinfer import infer_from_banner

        text = "139/tcp open netbios-ssn Samba smbd 3.X 445/tcp open netbios-ssn Linux"
        assert infer_from_banner(text)["os"] == "linux"

    def test_explicit_windows_still_wins(self):
        from modules.lazy_osinfer import infer_from_banner

        assert infer_from_banner("microsoft-ds Windows Server 2019 netbios-ssn")["os"] == "windows"

    def test_generic_smb_only_falls_back_to_windows(self):
        from modules.lazy_osinfer import infer_from_banner

        assert infer_from_banner("microsoft-ds smb netbios-ssn")["os"] == "windows"


class TestOsJsonPlatform:
    def test_list_schema(self, tmp_path):
        (tmp_path / "os.json").write_text(
            json.dumps([{"id": "1", "os": "Linux", "ttl": 64, "state": "active"}]),
            encoding="utf-8",
        )
        assert _platform_from_os_json(tmp_path) == "linux"

    def test_windows(self, tmp_path):
        (tmp_path / "os.json").write_text(
            json.dumps([{"id": "2", "os": "Windows", "ttl": 128, "state": "active"}]),
            encoding="utf-8",
        )
        assert _platform_from_os_json(tmp_path) == "windows"

    def test_missing(self, tmp_path):
        assert _platform_from_os_json(tmp_path) == ""


class TestPlaybookLadder:
    def test_linux_full_ladder(self):
        ladder = playbook_ladder("privesc and exfil", "linux")
        phases = [phase for phase, _ in ladder]
        assert phases == ["awareness", "discovery", "privesc", "exfil"]
        commands = dict(ladder)
        assert "escalatelin:" in commands["privesc"]
        assert commands["exfil"] == ["exfil:/etc/passwd", "exfil:/etc/shadow"]
        assert "persist:" not in [c for cmds in commands.values() for c in cmds]

    def test_persistence_goal_gated(self):
        ladder = dict(playbook_ladder("persist on reboot and exfil data", "windows"))
        assert "persist:" in ladder["persistence"]
        assert ladder["exfil"] == ["exfil:%USERPROFILE%\\Desktop"]

    def test_no_exfil_without_goal(self):
        ladder = playbook_ladder("just look around", "linux")
        assert [phase for phase, _ in ladder] == ["awareness", "discovery", "privesc"]


class TestHeuristicPlan:
    def test_ladder_progression(self, tmp_path):
        goal = "privilege escalation, situational awareness and exfiltration"
        first = heuristic_plan(goal, "linux", [], sessions_dir=tmp_path)
        assert first == ["id", "netconfig:", PRIVESC_COMMAND, "exfil:/etc/passwd"]
        seen = [
            {"command": c, "output": "ok"}
            for c in [
                "id",
                "uname -a",
                "hostname",
                "pwd",
                "ls -la /etc",
                "cat /etc/passwd",
                "netconfig:",
                "softenum:",
                "discover:",
                "portscan:",
                PRIVESC_COMMAND,
                "exfil:/etc/passwd",
            ]
        ]
        second = heuristic_plan(goal, "linux", seen, sessions_dir=tmp_path)
        assert second == ["exfil:/etc/shadow"]
        seen.append({"command": "exfil:/etc/shadow", "output": "ok"})
        third = heuristic_plan(goal, "linux", seen, sessions_dir=tmp_path)
        assert third == []

    def test_os_json_fallback(self, tmp_path):
        (tmp_path / "os.json").write_text(json.dumps([{"os": "Linux", "state": "active"}]), encoding="utf-8")
        plan = heuristic_plan("exfil", "other", [], sessions_dir=tmp_path)
        assert plan[:1] == ["id"]
        assert "escalatelin:" in plan


class TestRunBeaconLoopSessionsDir:
    def _history(self, sessions: Path, client: str, rows):
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / f"{client}.records.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
        )

    def test_loop_uses_sessions_dir_history(self, tmp_path):
        client = "handoff_beacon"
        self._history(tmp_path / "sessions", client, [{"client": "linux", "command": "id", "output": "uid=0"}])
        queued = []

        def fake_queue(client_id, command, sessions_dir=None):
            queued.append(command)
            return True

        import modules.beacon_loop as bl

        monkey = pytest.MonkeyPatch()
        monkey.setattr(bl, "queue_beacon_command", fake_queue)
        try:
            report = run_beacon_loop(
                BeaconLoopConfig(client_id=client, goal="exfil data", rounds=3, llm_enabled=False),
                log=lambda msg: None,
                sleep=lambda seconds: None,
                sessions_dir=tmp_path / "sessions",
            )
        finally:
            monkey.undo()
        assert report.records_seen == 1
        assert queued and queued[0] == "uname -a"

    def test_exfil_record_advances_killchain(self, tmp_path, monkeypatch):
        client = "exfil_beacon"
        self._history(
            tmp_path / "sessions",
            client,
            [
                {
                    "client": client,
                    "command": "cat /etc/passwd",
                    "output": "root:x:0:0",
                    "ips": "172.17.0.2",
                }
            ],
        )
        calls = []
        from modules.killchain import KillChain

        def fake_advance(new_phase, world_model_path=None, host=None, extras=None):
            calls.append((new_phase, world_model_path, host))
            return True

        monkeypatch.setattr(KillChain, "advance_phase", staticmethod(fake_advance))
        import modules.beacon_loop as bl

        monkeypatch.setattr(
            bl,
            "queue_beacon_command",
            lambda client_id, command, sessions_dir=None: False,
        )
        report = run_beacon_loop(
            BeaconLoopConfig(client_id=client, goal="exfil data", rounds=1, llm_enabled=False),
            log=lambda msg: None,
            sleep=lambda seconds: None,
            sessions_dir=tmp_path / "sessions",
        )
        assert (
            "exfil",
            tmp_path / "sessions" / "world_model.json",
            "172.17.0.2",
        ) in calls
        assert any("killchain advanced to exfil" in note for note in report.notes)

    def test_exfil_capability_uses_beacon_wire_command(self):
        assert _wire_command("exfil:/etc/passwd") == "cat /etc/passwd"
        assert _wire_command("exfil:%USERPROFILE%\\Desktop", "windows") == "exfil:%USERPROFILE%\\Desktop"
        assert _wire_command("id") == "id"


class TestShellNotification:
    def test_shell_proof_emits_loop_notification(self, monkeypatch):
        from types import SimpleNamespace

        import modules.atomic_exploit_bridge as bridge
        import modules.lazy_loop as loop
        import modules.outcome_bus as bus

        monkeypatch.setattr(bridge, "shell_output_evidence", lambda text: bool(text))
        events = []
        monkeypatch.setattr(bus, "record_event", lambda **kwargs: events.append(kwargs) or "event")
        emitted = []

        class FakeActivity:
            def __init__(self, task_id):
                self.task_id = task_id

            def emit(self, worker, kind, text, intent_id=0, tool_use_id=""):
                emitted.append((worker, kind, text, intent_id))

        monkeypatch.setattr(loop, "ActivityLog", FakeActivity)
        worker = loop.Worker.__new__(loop.Worker)
        worker.name = "worker-1"
        worker.task_id = "t0011"
        intent = SimpleNamespace(node_id=9)
        assert worker._publish_shell_proof(intent, "172.17.0.2", "id", "uid=0(root)") is True
        assert len(events) == 1
        assert emitted and emitted[0][1] == "shell"
        assert "172.17.0.2" in emitted[0][2]


class TestDefaultPlatform:
    def test_os_id_linux(self):
        assert default_platform_for_target({"os_id": "1"}) == "linux"

    def test_os_id_windows(self):
        assert default_platform_for_target({"os_id": "2"}) == "windows"

    def test_unknown(self):
        assert default_platform_for_target({}) == ""


class TestHookPlatformFilter:
    """Windows hooks never queue on Linux beacons and vice versa."""

    def _engine(self):
        from modules.conditional_hooks import HookEngine

        return HookEngine()

    def test_windows_only_blocked_on_linux(self):
        engine = self._engine()
        for command in ("whoami /priv", "net user", "wmic process list", "dir %USERPROFILE%"):
            assert (
                engine._platform_compatible({"type": "run_command", "command": command}, {"platform": "linux"}) is False
            ), command

    def test_linux_only_blocked_on_windows(self):
        engine = self._engine()
        for command in ("id", "uname -a", "chmod 777 /tmp", "ss -tlnp"):
            assert (
                engine._platform_compatible({"type": "run_command", "command": command}, {"platform": "windows"})
                is False
            ), command

    def test_dual_fallback_keeps_platform_fragment(self):
        engine = self._engine()
        assert (
            engine._platform_compatible({"type": "run_command", "command": "whoami /priv || id"}, {"platform": "linux"})
            is True
        )
        assert (
            engine._platform_compatible(
                {"type": "run_command", "command": "ipconfig /all || ifconfig || ip a"}, {"platform": "windows"}
            )
            is True
        )

    def test_zero_cooldown_rule_fires_once_per_beacon(self):
        from modules.conditional_hooks import HookRule

        engine = self._engine()
        rule = HookRule(
            name="test-once",
            trigger={"event": "beacon_connected"},
            actions=[{"type": "run_command", "command": "id"}],
            cooldown_seconds=0,
        )
        engine._rules = [rule]
        fired = []
        engine._execute_action = lambda action, ctx: fired.append(action) or None
        engine.fire("beacon_connected", {"client_id": "b1", "platform": "linux"})
        engine.fire("beacon_connected", {"client_id": "b1", "platform": "linux"})
        engine.fire("beacon_connected", {"client_id": "b2", "platform": "linux"})
        assert len(fired) == 2


class TestHandoffTaskResolution:
    def test_explicit_task_id_wins(self):
        assert lazy_handoff._resolve_task_id("t0042") == "t0042"

    def test_empty_falls_back_to_running_task(self, monkeypatch, tmp_path):
        from modules.lazy_loop import TaskStore

        store = TaskStore()
        monkeypatch.setattr(store, "_path", tmp_path / "tasks.json")
        store._raw = {
            "seq": 2,
            "tasks": {
                "t0001": {"task_id": "t0001", "status": "done", "updated": 1},
                "t0002": {"task_id": "t0002", "status": "running", "updated": 2},
            },
        }
        monkeypatch.setattr("modules.lazy_loop.TaskStore", lambda: store)
        assert lazy_handoff._resolve_task_id("") == "t0002"

    def test_empty_falls_back_to_newest_task(self, monkeypatch, tmp_path):
        from modules.lazy_loop import TaskStore

        store = TaskStore()
        monkeypatch.setattr(store, "_path", tmp_path / "tasks.json")
        store._raw = {
            "seq": 2,
            "tasks": {
                "t0001": {"task_id": "t0001", "status": "done", "updated": 1},
                "t0002": {"task_id": "t0002", "status": "exhausted", "updated": 2},
            },
        }
        monkeypatch.setattr("modules.lazy_loop.TaskStore", lambda: store)
        assert lazy_handoff._resolve_task_id("") == "t0002"

    @staticmethod
    def _enable(monkeypatch) -> None:
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setenv(lazy_handoff.HANDOFF_ENV, "1")
        monkeypatch.setattr("core.config.load_payload", lambda *a, **kw: {"loop_beacon_handoff": True})

    def test_marker_carries_resolved_task(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        monkeypatch.setattr(lazy_handoff, "_resolve_task_id", lambda value: "t0009")
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        lazy_handoff.maybe_beacon_handoff("10.0.0.4", sessions_dir=tmp_path)
        state = json.loads(lazy_handoff._marker_path("10.0.0.4", tmp_path).read_text(encoding="utf-8"))
        assert state["task_id"] == "t0009"
        assert "t0009" in spawns[0][0][-1]

    def test_run_separator_written(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        monkeypatch.setattr(lazy_handoff, "_resolve_task_id", lambda value: "t0009")
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: None)
        lazy_handoff.maybe_beacon_handoff("10.0.0.3", source="test", sessions_dir=tmp_path)
        log_text = (tmp_path / "beacon_handoff_10.0.0.3.log").read_text(encoding="utf-8")
        assert "beacon handoff run" in log_text
        assert "target=10.0.0.3" in log_text
        assert "task=t0009" in log_text


class TestBeaconLiveness:
    def test_live_only_skips_disk_fallback(self, monkeypatch, tmp_path):
        from modules import bof_delivery

        cfg = bof_delivery.BofDeliveryConfig(sessions_dir=tmp_path)
        (tmp_path / "linux_beacon.records.jsonl").write_text(
            json.dumps({"client_id": "linux_beacon", "ips": "172.17.0.2"}),
            encoding="utf-8",
        )

        def raising(*args, **kwargs):
            raise OSError("c2 down")

        monkeypatch.setattr(bof_delivery, "_c2_channel_base", lambda cfg, data: "https://127.0.0.1:1")
        monkeypatch.setattr(bof_delivery.time, "sleep", lambda *_: None)
        monkeypatch.setattr("modules.bof_delivery.urllib.request.urlopen", raising, raising=False)
        assert bof_delivery.recent_beacons(config=cfg, payload={}, live_only=True) == []
        assert bof_delivery.recent_beacons(config=cfg, payload={}) != []

    def test_last_seen_empty_when_c2_unreachable(self, monkeypatch, tmp_path):
        from modules import bof_delivery

        def raising(*args, **kwargs):
            raise OSError("c2 down")

        monkeypatch.setattr(bof_delivery, "_c2_channel_base", lambda cfg, data: "https://127.0.0.1:1")
        monkeypatch.setattr("modules.bof_delivery.urllib.request.urlopen", raising, raising=False)
        assert (
            bof_delivery.beacon_last_seen(
                "linux_beacon", config=bof_delivery.BofDeliveryConfig(sessions_dir=tmp_path), payload={}
            )
            == ""
        )

    def test_stale_last_seen_never_counts_as_live(self, monkeypatch, tmp_path):
        monkeypatch.setattr("core.config.load_payload", lambda: {"beacon_client_id": "linux_beacon"})
        history = tmp_path / "linux_beacon.records.jsonl"
        history.write_text(
            json.dumps({"client_id": "linux_beacon", "ips": "172.17.0.2", "timestamp": "2026-11-19T15:29:12+00:00"}),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "modules.bof_delivery.beacon_for_target", lambda target, config=None, payload=None: "linux_beacon"
        )
        monkeypatch.setattr(
            "modules.bof_delivery.beacon_last_seen",
            lambda client_id, config=None, payload=None: "",
        )
        assert lazy_handoff._beacon_is_live("172.17.0.2", tmp_path) is False

    def test_fresh_last_seen_counts_as_live(self, monkeypatch, tmp_path):
        monkeypatch.setattr("core.config.load_payload", lambda: {"beacon_client_id": "linux_beacon"})
        history = tmp_path / "linux_beacon.records.jsonl"
        history.write_text(
            json.dumps({"client_id": "linux_beacon", "ips": "172.17.0.2", "timestamp": "2026-11-19T15:29:12+00:00"}),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "modules.bof_delivery.beacon_for_target", lambda target, config=None, payload=None: "linux_beacon"
        )
        fresh = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
        monkeypatch.setattr(
            "modules.bof_delivery.beacon_last_seen",
            lambda client_id, config=None, payload=None: fresh,
        )
        assert lazy_handoff._beacon_is_live("172.17.0.2", tmp_path) is True

    def test_minutes_old_last_seen_counts_as_dead(self, monkeypatch, tmp_path):
        monkeypatch.setattr("core.config.load_payload", lambda: {"beacon_client_id": "linux_beacon"})
        history = tmp_path / "linux_beacon.records.jsonl"
        history.write_text(
            json.dumps({"client_id": "linux_beacon", "ips": "172.17.0.2", "timestamp": "2026-11-19T15:29:12+00:00"}),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "modules.bof_delivery.beacon_for_target", lambda target, config=None, payload=None: "linux_beacon"
        )
        stale = (datetime.now(UTC) - timedelta(minutes=27)).isoformat()
        monkeypatch.setattr(
            "modules.bof_delivery.beacon_last_seen",
            lambda client_id, config=None, payload=None: stale,
        )
        assert lazy_handoff._beacon_is_live("172.17.0.2", tmp_path) is False


class TestSkipReason:
    @staticmethod
    def _enable(monkeypatch) -> None:
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setenv(lazy_handoff.HANDOFF_ENV, "1")
        monkeypatch.setattr("core.config.load_payload", lambda *a, **kw: {"loop_beacon_handoff": True})

    def test_pending_marker_reason(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        lines = []
        lazy_handoff._marker_path("10.0.0.2", tmp_path).write_text(json.dumps({"status": "pending"}), encoding="utf-8")
        lazy_handoff._log_skip_reason("10.0.0.2", tmp_path, lines.append)
        assert any("in flight" in line for line in lines)

    def test_pending_marker_reason_names_live_beacon(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        lines = []
        lazy_handoff._marker_path("10.0.0.2", tmp_path).write_text(json.dumps({"status": "pending"}), encoding="utf-8")
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
        lazy_handoff._log_skip_reason("10.0.0.2", tmp_path, lines.append)
        assert any("still reporting" in line for line in lines)

    def test_live_beacon_reason(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        lines = []
        lazy_handoff._marker_path("10.0.0.2", tmp_path).write_text(
            json.dumps({"status": "deployed", "client_id": "linux_beacon"}), encoding="utf-8"
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
        lazy_handoff._log_skip_reason("10.0.0.2", tmp_path, lines.append)
        assert any("still reporting" in line for line in lines)

    def test_rearm_reason(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        lines = []
        lazy_handoff._marker_path("10.0.0.2", tmp_path).write_text(
            json.dumps({"status": "deployed", "client_id": "linux_beacon"}), encoding="utf-8"
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": False)
        lazy_handoff._log_skip_reason("10.0.0.2", tmp_path, lines.append)
        assert any("re-arm" in line for line in lines)

    def test_running_loop_skip_is_logged_not_silent(self, monkeypatch, tmp_path):
        self._enable(monkeypatch)
        lines = []
        spawns = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawns.append(a))
        lazy_handoff._marker_path("10.0.0.2", tmp_path).write_text(
            json.dumps(
                {
                    "status": "deployed",
                    "client_id": "linux_beacon",
                    "loop_state": "running",
                    "loop_started_at": datetime.now(UTC).timestamp(),
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
        monkeypatch.setattr(lazy_handoff, "_live_beacon_client", lambda host, sessions, client_id="": "linux_beacon")
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.2", sessions_dir=tmp_path, log=lines.append) is False
        assert spawns == []
        assert any("skipped" in line and "already running" in line for line in lines)


class TestC2Preflight:
    def test_reuses_runner_autostart_with_force(self, monkeypatch):
        calls = []

        def fake_start(params, force=False):
            calls.append((params, force))
            return True

        monkeypatch.setattr("modules.lazy_runner._maybe_start_c2", fake_start)
        lines = []
        assert lazy_handoff._ensure_c2_for_handoff({"c2_port": 4444}, lines.append) is True
        assert calls == [({"c2_port": 4444}, True)]
        assert any("c2 reachable" in line for line in lines)

    def test_failure_is_logged_and_blocks(self, monkeypatch):
        monkeypatch.setattr("modules.lazy_runner._maybe_start_c2", lambda params, force=False: False)
        lines = []
        assert lazy_handoff._ensure_c2_for_handoff({}, lines.append) is False
        assert any("not reachable" in line for line in lines)

    def test_exception_is_fail_soft(self, monkeypatch):
        def boom(params, force=False):
            raise RuntimeError("boom")

        monkeypatch.setattr("modules.lazy_runner._maybe_start_c2", boom)
        lines = []
        assert lazy_handoff._ensure_c2_for_handoff({}, lines.append) is False
        assert any("preflight failed" in line for line in lines)


class TestHandoffDeliveryOrder:
    def _patch_shell_probes(self, monkeypatch, sessions):
        from modules import atomic_exploit_bridge, bof_delivery

        monkeypatch.setattr("core.config.load_payload", lambda *a, **kw: {"lhost": "127.0.0.1"})
        monkeypatch.setattr(atomic_exploit_bridge, "open_shell", lambda target, lhost: None)
        pending = list(sessions)

        def _next_session(target, payload=None):
            return pending.pop(0) if pending else None

        monkeypatch.setattr(lazy_handoff, "_php2shell_session_for", _next_session)
        monkeypatch.setattr(lazy_handoff, "_webshell_session_for", lambda target, payload=None: None)
        monkeypatch.setattr(lazy_handoff.time, "sleep", lambda *_: None)
        monkeypatch.setattr(bof_delivery, "deploy_client", lambda *a, **kw: {"success": False, "reason": "test"})
        monkeypatch.setattr(lazy_handoff, "_mark_status", lambda *a, **kw: None)

    def test_exec_channel_is_verified_before_c2_and_deploy(self, monkeypatch, tmp_path):
        calls = []

        self._patch_shell_probes(monkeypatch, [None, object()])
        monkeypatch.setattr(lazy_handoff, "_ensure_c2_for_handoff", lambda payload, log: calls.append("c2") or True)
        from modules import bof_delivery

        monkeypatch.setattr(
            bof_delivery, "deploy_client", lambda *a, **kw: calls.append("deploy") or {"success": False}
        )
        log = []
        lazy_handoff._handoff_worker("10.0.0.5", "test", log.append, tmp_path, wait_s=10, rounds=1)
        assert calls.index("c2") == 0
        assert calls.index("deploy") == 1
        assert any("retrying" in line for line in log)

    def test_no_exec_channel_never_claims_c2_or_deploy(self, monkeypatch, tmp_path):
        calls = []

        self._patch_shell_probes(monkeypatch, [None])
        monkeypatch.setattr(lazy_handoff, "_ensure_c2_for_handoff", lambda payload, log: calls.append("c2") or True)
        from modules import bof_delivery

        monkeypatch.setattr(
            bof_delivery, "deploy_client", lambda *a, **kw: calls.append("deploy") or {"success": False}
        )
        log = []
        lazy_handoff._handoff_worker("10.0.0.5", "test", log.append, tmp_path, wait_s=0, rounds=1)
        assert calls == []
        assert any("cannot deliver beacon" in line for line in log)

    def test_deploy_without_c2_checkin_is_marked_failed(self, monkeypatch, tmp_path):
        from modules import bof_delivery

        self._patch_shell_probes(monkeypatch, [object()])
        monkeypatch.setattr(lazy_handoff, "_ensure_c2_for_handoff", lambda payload, log: True)
        monkeypatch.setattr(
            bof_delivery,
            "deploy_client",
            lambda *a, **kw: {"success": True, "client_id": "linux_beacon"},
        )
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": False)
        statuses = []
        monkeypatch.setattr(
            lazy_handoff,
            "_mark_status",
            lambda target, sessions, status, **kw: statuses.append(status),
        )
        log = []
        lazy_handoff._handoff_worker("10.0.0.5", "test", log.append, tmp_path, wait_s=1, rounds=1)
        assert statuses == ["failed"]
        assert any("beacon_loop NOT started" in line for line in log)

    def test_live_client_worker_runs_loop_without_deploy(self, monkeypatch, tmp_path):
        import modules.beacon_loop as beacon_loop
        from modules import bof_delivery

        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
        called = []
        monkeypatch.setattr(
            bof_delivery,
            "deploy_client",
            lambda *a, **kw: called.append("deploy") or {"success": False},
        )
        seen = []
        monkeypatch.setattr(
            beacon_loop,
            "run_beacon_loop",
            lambda config, *a, **kw: seen.append(config) or SimpleNamespace(verdict="success", commands_queued=[]),
        )
        monkeypatch.setattr(beacon_loop, "write_report", lambda *a, **kw: None)
        log = []
        lazy_handoff._handoff_worker(
            "10.0.0.5",
            "test",
            log.append,
            tmp_path,
            wait_s=0,
            rounds=1,
            live_client="linux_beacon",
        )
        assert called == []
        assert seen and seen[0].client_id == "linux_beacon"
        assert any("resuming live beacon linux_beacon" in line for line in log)
        state = json.loads(lazy_handoff._marker_path("10.0.0.5", tmp_path).read_text(encoding="utf-8"))
        assert state["loop_state"] == "finished"

    def test_windows_beacon_runs_loop_after_checkin(self, monkeypatch, tmp_path):
        import modules.beacon_loop as beacon_loop
        from modules import bof_delivery

        self._patch_shell_probes(monkeypatch, [])
        shell_spec = SimpleNamespace(platforms=["windows"], id="winbox_ssh_valid_accounts")
        monkeypatch.setattr("modules.atomic_exploit_bridge.open_shell", lambda *a, **kw: shell_spec)
        monkeypatch.setattr(lazy_handoff, "_target_os_is_windows", lambda *a, **kw: True)
        monkeypatch.setattr(lazy_handoff, "_ensure_c2_for_handoff", lambda payload, log: True)
        monkeypatch.setattr(lazy_handoff, "_deploy_windows_loader", lambda *a, **kw: True)
        monkeypatch.setattr(lazy_handoff, "_wait_for_beacon_client", lambda *a, **kw: "win_beacon")
        monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
        statuses = []
        monkeypatch.setattr(
            lazy_handoff,
            "_mark_status",
            lambda target, sessions, status, **kw: statuses.append(status),
        )
        calls = []
        monkeypatch.setattr(
            bof_delivery,
            "deploy_client",
            lambda *a, **kw: calls.append("deploy") or {"success": False},
        )
        report = SimpleNamespace(verdict="ok", commands_queued=["whoami"])
        seen_configs = []

        def _fake_loop(config, *args, **kwargs):
            seen_configs.append(config)
            return report

        monkeypatch.setattr(beacon_loop, "run_beacon_loop", _fake_loop)
        monkeypatch.setattr(beacon_loop, "write_report", lambda *a, **kw: None)
        log = []
        lazy_handoff._handoff_worker("10.0.0.5", "test", log.append, tmp_path, wait_s=1, rounds=1)
        assert statuses[-1] == "deployed"
        assert calls == []
        assert any("starting beacon_loop" in line for line in log)
        assert seen_configs and seen_configs[0].platform == "windows"


def test_target_os_is_windows_reads_os_json(tmp_path):
    """The Windows guard honours the os.json ping record."""
    sessions = tmp_path
    (sessions / "os.json").write_text('[{"id": "2", "os": "Windows", "ttl": 128}]', encoding="utf-8")
    assert lazy_handoff._target_os_is_windows("192.168.56.10", sessions) is True
    (sessions / "os.json").write_text('[{"id": "1", "os": "Linux", "ttl": 64}]', encoding="utf-8")
    assert lazy_handoff._target_os_is_windows("192.168.56.10", sessions) is False


def test_winrm_delivery_uses_bind_address_and_leaves_status_to_caller(tmp_path, monkeypatch):
    """The WinRM path fetches the loader from the C2 bind address, caller owns status."""
    calls = []

    def fake_exec(target, user, password, command, timeout):
        calls.append(command)
        if "tasklist" in command:
            return True, "Image Name\nloader4.exe"
        return True, "LOADER:2048"

    monkeypatch.setattr(lazy_handoff, "_winrm_exec", fake_exec)
    monkeypatch.setattr(lazy_handoff, "_winrm_exec_ps", fake_exec)
    monkeypatch.setattr(lazy_handoff, "_automated_beacon_needs_build", lambda *a, **k: False)
    monkeypatch.setattr(lazy_handoff, "_compressloader_stale", lambda *a, **k: False)
    monkeypatch.setattr(lazy_handoff, "_run_chain_prep", lambda *a, **k: True)
    monkeypatch.setattr(lazy_handoff, "_remote_loader_hash", lambda *a, **k: "")
    payload = {
        "start_user": "Administrator",
        "start_pass": "DomainAdminPassword.",
        "c2_bind_address": "192.168.122.1",
        "http_port": 8080,
        "c2_port": 4444,
    }
    (tmp_path / "loader4.exe").write_bytes(b"L" * 2048)
    (tmp_path / "payload.bin").write_bytes(b"P" * 16)
    ok = lazy_handoff._deploy_windows_loader_winrm(payload, lambda text: None, tmp_path, "192.168.56.10")
    assert ok is True
    assert len(calls) == 3
    fetch = calls[0]
    fire = calls[1]
    assert "http://192.168.122.1:8080/s/loader4.exe" in fetch
    assert "SkipCertificateCheck" not in fetch
    assert "curl.exe" in fetch
    assert "LOADER:" in fetch
    assert "/s/payload.bin" in fire
    assert "Start-Process" in fire
    assert not lazy_handoff._marker_path("192.168.56.10", tmp_path).is_file()


def test_winrm_delivery_falls_back_without_credentials(tmp_path, monkeypatch):
    """Missing credentials keep the operator-guidance contract."""
    monkeypatch.setattr(lazy_handoff, "_handoff_credentials", lambda payload: ("", ""))
    payload = {"c2_bind_address": "192.168.122.1"}
    ok = lazy_handoff._deploy_windows_loader_winrm(payload, lambda text: None, tmp_path, "192.168.56.10")
    assert ok is False


def test_undecryptable_sealed_pass_refuses_winrm_auth(tmp_path, monkeypatch):
    """A ciphertext start_pass never reaches netexec as a literal password."""
    from core.credential_vault import CredentialVaultError

    calls = []
    monkeypatch.setattr(
        lazy_handoff,
        "_winrm_exec",
        lambda target, user, password, command, timeout: calls.append(command) or (True, ""),
    )

    def boom(_sealed):
        raise CredentialVaultError("sealed value could not be decrypted")

    monkeypatch.setattr("core.credential_vault.unseal_value", boom)
    payload = {"start_user": "Administrator", "start_pass": "LAZYOWN_VAULT_V1:broken"}
    ok = lazy_handoff._deploy_windows_loader_winrm(payload, lambda text: None, tmp_path, "192.168.56.10")
    assert ok is False
    assert calls == []


def test_winrm_exec_never_carries_the_password_in_argv(monkeypatch):
    """The secret travels through an owner-only file, not the command line."""
    seen = {}

    def fake_run(argv, timeout=0, capture_output=False):
        seen["argv"] = argv
        seen["file"] = argv[argv.index("-p") + 1]
        seen["mode"] = os.stat(seen["file"]).st_mode & 0o777

        class Completed:
            returncode = 0
            stdout = "Executed command via netexec"
            stderr = ""

        return Completed()

    monkeypatch.setattr(lazy_handoff.shutil, "which", lambda tool: "/usr/bin/nxc")
    monkeypatch.setattr("core.safe_exec.safe_run_argv", fake_run)
    ok, output = lazy_handoff._winrm_exec("192.168.56.10", "Administrator", "S3cret!Pass", "tasklist", 30)
    assert ok is True
    argv = seen["argv"]
    assert "S3cret!Pass" not in " ".join(argv)
    assert argv[argv.index("-p") + 1].endswith(".pw")
    assert seen["mode"] == 0o600
    assert not os.path.exists(seen["file"])
    assert "Executed command" in output


def test_password_file_is_owner_only_and_self_cleaning():
    with lazy_handoff._password_file("TopSecret!123") as path:
        handle = pathlib.Path(path)
        assert handle.is_file()
        assert handle.stat().st_mode & 0o777 == 0o600
        assert handle.read_text(encoding="utf-8") == "TopSecret!123\n"
    assert not handle.exists()


def test_winrm_refuses_without_staged_loader(tmp_path, monkeypatch):
    """A missing local loader must never be replaced by a C2 404 body."""
    calls = []
    monkeypatch.setattr(lazy_handoff, "_handoff_credentials", lambda payload: ("Administrator", "pw"))
    monkeypatch.setattr(lazy_handoff, "_run_chain_prep", lambda *a, **kw: False)
    monkeypatch.setattr(
        lazy_handoff,
        "_winrm_exec",
        lambda *a, **kw: calls.append(a) or (True, "LOADER:9999"),
    )
    payload = {"c2_bind_address": "192.168.122.1", "http_port": 8080}
    assert lazy_handoff._deploy_windows_loader_winrm(payload, lambda text: None, tmp_path, "192.168.56.10") is False
    assert calls == []


def test_windows_delivery_requires_checkin_then_falls_back_to_cve(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("modules.winbox_gym.vm_status", lambda: {"ip": "10.0.0.99"})
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_loader_winrm", lambda *a, **kw: calls.append("winrm") or False)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_cve22077", lambda *a, **kw: calls.append("cve") or True)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_only", lambda *a, **kw: calls.append("direct") or False)
    monkeypatch.setattr(lazy_handoff, "_wait_for_beacon_client", lambda *a, **kw: "cid")
    assert lazy_handoff._deliver_windows_beacon({}, lambda text: None, tmp_path, "10.0.0.5", 1) == "cid"
    assert calls == ["winrm", "cve"]


def test_windows_delivery_falls_back_when_primary_has_no_checkin(monkeypatch, tmp_path):
    calls = []
    waits = iter(["", "cid"])
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_loader", lambda *a, **kw: calls.append("loader") or True)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_cve22077", lambda *a, **kw: calls.append("cve") or True)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_only", lambda *a, **kw: False)
    monkeypatch.setattr(lazy_handoff, "_wait_for_beacon_client", lambda *a, **kw: next(waits))
    assert lazy_handoff._deliver_windows_beacon({}, lambda text: None, tmp_path, "10.0.0.5", 1) == "cid"
    assert calls == ["loader", "cve"]


def test_windows_delivery_falls_back_to_beacon_only(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("modules.winbox_gym.vm_status", lambda: {"ip": "10.0.0.99"})
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_loader_winrm", lambda *a, **kw: calls.append("winrm") or False)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_cve22077", lambda *a, **kw: calls.append("cve") or False)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_only", lambda *a, **kw: calls.append("direct") or True)
    monkeypatch.setattr(lazy_handoff, "_wait_for_beacon_client", lambda *a, **kw: "cid")
    assert lazy_handoff._deliver_windows_beacon({}, lambda text: None, tmp_path, "10.0.0.5", 1) == "cid"
    assert calls == ["winrm", "cve", "direct"]


def test_cve_fallback_requires_payload_ps1(monkeypatch, tmp_path):
    monkeypatch.setattr(lazy_handoff, "_handoff_credentials", lambda payload: ("Administrator", "pw"))
    monkeypatch.setattr(lazy_handoff, "_run_headless_fallback", lambda *a, **kw: True)
    calls = []
    monkeypatch.setattr(lazy_handoff, "_winrm_exec", lambda *a, **kw: calls.append(a) or (True, ""))
    payload = {"c2_bind_address": "192.168.122.1", "http_port": 8080}
    assert lazy_handoff._deploy_windows_cve22077(payload, lambda text: None, tmp_path, "10.0.0.5") is False
    assert calls == []


def test_platform_from_os_json_rejects_other_target(tmp_path):
    """A Windows detection for another host must not misroute a Linux target."""
    (tmp_path / "os.json").write_text(
        '[{"id": "2", "os": "Windows", "ttl": 128, "target": "192.168.56.10"}]',
        encoding="utf-8",
    )
    assert _platform_from_os_json(tmp_path, target="172.17.0.2") == ""
    assert _platform_from_os_json(tmp_path, target="192.168.56.10") == "windows"


def test_linux_deploy_uses_target_scoped_client_id(monkeypatch, tmp_path):
    """The Linux beacon config must carry the handoff id, not a static payload id."""
    import modules.beacon_loop as beacon_loop
    from modules import bof_delivery

    shell_spec = SimpleNamespace(platforms=["linux"], id="vsftpd_backdoor")
    monkeypatch.setattr("core.config.load_payload", lambda *a, **kw: {"beacon_client_id": "lazyown_auto"})
    monkeypatch.setattr("modules.atomic_exploit_bridge.open_shell", lambda *a, **kw: shell_spec)
    monkeypatch.setattr(lazy_handoff, "_target_os_is_windows", lambda *a, **kw: False)
    monkeypatch.setattr(lazy_handoff, "_ensure_c2_for_handoff", lambda payload, log: True)
    monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda host, sessions, client_id="": True)
    monkeypatch.setattr(lazy_handoff, "_mark_status", lambda *a, **kw: None)
    captured = {}
    expected = "beacon_scope_test"
    monkeypatch.setattr(lazy_handoff, "_handoff_client_id", lambda target: expected)

    def fake_deploy(client, target, **kwargs):
        captured.update(kwargs.get("payload") or {})
        return {"success": True, "client_id": kwargs["payload"]["beacon_client_id"]}

    monkeypatch.setattr(bof_delivery, "deploy_client", fake_deploy)
    monkeypatch.setattr(
        beacon_loop,
        "run_beacon_loop",
        lambda *a, **kw: SimpleNamespace(verdict="success", commands_queued=[]),
    )
    monkeypatch.setattr(beacon_loop, "write_report", lambda *a, **kw: None)
    lazy_handoff._handoff_worker("10.0.0.5", "test", lambda *_: None, tmp_path, wait_s=1, rounds=1)
    assert captured["beacon_client_id"] == expected


class TestChainPrepStdin:
    """The detached chain-prep worker must never inherit the operator TTY."""

    def test_chain_prep_worker_gets_devnull_stdin(self, monkeypatch, tmp_path):
        captured = {}

        def fake_popen(args, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace()

        monkeypatch.setattr(subprocess, "Popen", fake_popen)
        monkeypatch.setattr(lazy_handoff, "_CHAIN_PREP_POLL_S", 0)
        monkeypatch.setattr(lazy_handoff, "_chain_artifacts_fresh", lambda *a, **k: True)
        assert lazy_handoff._run_chain_prep("10.0.0.5", tmp_path, lambda _m: None, force=True) is True
        assert captured.get("stdin") is subprocess.DEVNULL

    def test_handoff_worker_gets_devnull_stdin(self, monkeypatch, tmp_path):
        captured = {}

        def fake_popen(args, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace()

        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setenv(lazy_handoff.HANDOFF_ENV, "1")
        monkeypatch.setattr("core.config.load_payload", lambda *a, **kw: {"loop_beacon_handoff": True})
        monkeypatch.setattr(subprocess, "Popen", fake_popen)
        monkeypatch.setattr(lazy_handoff, "_resolve_task_id", lambda value: "")
        assert lazy_handoff.maybe_beacon_handoff("10.0.0.6", sessions_dir=tmp_path) is True
        assert captured.get("stdin") is subprocess.DEVNULL


class TestHandoffConfig:
    def test_default_policy_uses_reuse(self):
        from modules import orchestrator_config

        cfg = orchestrator_config.handoff_config({"loop_beacon_handoff": True})
        assert cfg["enabled"] is True
        assert cfg["on_live_beacon"] == "reuse"
        assert cfg["rounds"] == 16

    def test_payload_overrides_yaml_and_invalid_policy_falls_back(self):
        from modules import orchestrator_config

        cfg = orchestrator_config.handoff_config(
            {
                "loop_beacon_handoff": False,
                "orchestrator": {"handoff": {"enabled": True, "on_live_beacon": "skip", "rounds": 4}},
            }
        )
        assert cfg["enabled"] is True
        assert cfg["on_live_beacon"] == "skip"
        assert cfg["rounds"] == 4
        bad = orchestrator_config.handoff_config(
            {"loop_beacon_handoff": True, "orchestrator": {"handoff": {"on_live_beacon": "bogus"}}}
        )
        assert bad["on_live_beacon"] == "reuse"
