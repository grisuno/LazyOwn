"""Target-native commands must never run on the operator host."""

from __future__ import annotations

import pytest

from modules.loop.host_command_guard import is_local_target_command, local_command_refusal


@pytest.mark.parametrize(
    "command",
    [
        "tasklist /svc",
        "whoami /all",
        "ipconfig /all",
        "powershell -NoProfile -Command Get-Process",
        "reg query HKLM\\Software",
        "cmd.exe /c dir C:\\Users",
    ],
)
def test_windows_target_commands_are_refused_locally(command: str) -> None:
    refusal = local_command_refusal(command, "windows", target="192.168.122.127")
    assert "operator host" in refusal
    assert "beacon_task" in refusal


def test_windows_ambiguous_commands_refused_for_windows_target() -> None:
    assert local_command_refusal("dir C:\\Users", "windows", target="192.168.122.127")
    assert local_command_refusal("net user", "windows", target="192.168.122.127")
    assert not local_command_refusal("dir /tmp", "linux", target="10.0.0.5")


def test_remote_identity_commands_refused_but_local_id_allowed() -> None:
    assert local_command_refusal("id", "linux", remote_target=True, target="10.0.0.5")
    assert local_command_refusal("hostname", "linux", remote_target=True, target="10.0.0.5")
    assert local_command_refusal("id", "linux", remote_target=False) == ""


def test_remote_clients_and_attack_tooling_stay_allowed() -> None:
    for command in (
        "nmap -sV -Pn 192.168.122.127",
        "evil-winrm -i 192.168.122.127 -u Administrator -p x -c whoami",
        "nxc smb 192.168.122.127 -u Administrator -p x",
        "curl -sk https://192.168.122.127/",
        "echo ok",
    ):
        assert local_command_refusal(command, "windows", target="192.168.122.127") == ""
        assert not is_local_target_command(command, "windows")


def test_wrapper_shell_c_is_unwrapped() -> None:
    assert is_local_target_command("bash -c 'tasklist /svc'", "windows")
    assert local_command_refusal("sh -c 'whoami'", "windows", target="192.168.122.127")


def _worker(tmp_path, monkeypatch):
    from modules import orchestrator_config as config
    from modules.loop import paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(config, "_PATH", tmp_path / "payload.json", raising=False)
    config._invalidate()
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine

    engine = LazyEngine()
    task_id = engine.create_task("gain initial access on 192.168.122.127")["task_id"]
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
    intent = graph.add_node("intent", "enumerate Windows target")
    return loop, worker, graph, graph.get(intent.node_id), engine


def test_worker_guard_blocks_windows_command_before_runner(tmp_path, monkeypatch) -> None:
    from modules import lazy_osinfer
    from modules.loop.command_pipeline import CommandPipeline

    monkeypatch.setattr(lazy_osinfer, "host_os_for_target", lambda _target: "windows")
    loop, worker, _graph, intent, _engine = _worker(tmp_path, monkeypatch)
    calls: list[str] = []

    output, status, detail = worker._guard_step_inner(
        intent,
        "tasklist /svc",
        executor=lambda cmd: calls.append(cmd) or "",
        budget=None,
        intercept=None,
        retry_state={},
    )
    assert status == "blocked"
    assert detail == "host-command"
    assert output == ""
    assert calls == []
    refusal = CommandPipeline(worker).preflight(intent, "whoami /all", check_binary=False)
    assert "host-command guard" in refusal
    worker.close()


def test_worker_guard_allows_remote_client_wrapping_whoami(tmp_path, monkeypatch) -> None:
    from modules import lazy_osinfer

    monkeypatch.setattr(lazy_osinfer, "host_os_for_target", lambda _target: "windows")
    loop, worker, _graph, intent, _engine = _worker(tmp_path, monkeypatch)
    refusal = worker._host_command_refusal(
        intent,
        "evil-winrm -i 192.168.122.127 -u Administrator -p x -c whoami",
    )
    assert refusal == ""
    worker.close()
