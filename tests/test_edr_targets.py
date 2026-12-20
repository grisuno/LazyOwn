"""Tests for Windows gym machine resolution and EDR command administration."""

from __future__ import annotations

from modules import edr_targets


def _machine(machine_id="winbox", ip="192.168.122.59", transport="winbox", **kwargs):
    return edr_targets.EdrMachine(id=machine_id, name=machine_id, ip=ip, transport=transport, **kwargs)


def test_discover_combines_winbox_and_ad_training_machines(monkeypatch):
    monkeypatch.setattr(edr_targets, "_winbox_machine", lambda: [_machine(active_gym=True, running=True)])
    monkeypatch.setattr(
        edr_targets,
        "_ad_training_machines",
        lambda: [
            _machine("brmkit-ws1", "192.168.56.50", "winrm", role="ws1", running=True, aliases=("ws1",))
        ],
    )
    monkeypatch.setattr(edr_targets, "_active_gym_annotations", lambda payload=None: [])
    monkeypatch.setattr(edr_targets, "_docker_machines", lambda: [])
    machines = edr_targets.discover({})
    assert {machine.id for machine in machines} == {"winbox", "brmkit-ws1"}


def test_resolve_machine_prefers_active_gym_and_supports_aliases(monkeypatch):
    winbox = _machine(active_gym=True, running=True, aliases=("winbox",))
    ws1 = _machine("brmkit-ws1", "192.168.56.50", "winrm", role="ws1", running=True, aliases=("ws1",))
    monkeypatch.setattr(edr_targets, "discover", lambda payload=None: [winbox, ws1])
    machine, error = edr_targets.resolve_machine("", {})
    assert machine == winbox and error == ""
    machine, error = edr_targets.resolve_machine("ws1", {})
    assert machine == ws1 and error == ""
    machine, error = edr_targets.resolve_machine("192.168.56.50", {})
    assert machine == ws1 and error == ""


def test_resolve_machine_reports_ambiguity_and_unknown(monkeypatch):
    one = _machine(active_gym=True, running=True)
    two = _machine("brmkit-ws1", "192.168.56.50", "winrm", active_gym=True, running=True)
    monkeypatch.setattr(edr_targets, "discover", lambda payload=None: [one, two])
    machine, error = edr_targets.resolve_machine("", {})
    assert machine is None and "multiple active" in error
    machine, error = edr_targets.resolve_machine("ghost", {})
    assert machine is None and "unknown" in error


def test_guest_exec_winbox_and_winrm_transports(monkeypatch):
    calls = []

    class FakeWinbox:
        def run_cli(self, args, timeout=300, **kwargs):
            calls.append(args)
            return {"ok": True, "output": "box-ok"}

    import modules.winbox_gym as winbox_gym

    monkeypatch.setattr(winbox_gym, "run_cli", FakeWinbox().run_cli)
    ok, out = edr_targets.guest_exec(_machine(), "sc query WinDefend", 60, {})
    assert ok is True and out == "box-ok"
    assert calls[0][0] == "exec"

    seen = {}

    def fake_winrm(target, user, password, command, timeout):
        seen.update({"target": target, "user": user, "command": command, "timeout": timeout})
        return True, "winrm-ok"

    monkeypatch.setattr("modules.lazy_handoff._handoff_credentials", lambda payload: ("admin", "secret"))
    monkeypatch.setattr("modules.lazy_handoff._winrm_exec", fake_winrm)
    ok, out = edr_targets.guest_exec(_machine("ws1", "192.168.56.50", "winrm"), "sc query WazSvc", 90, {})
    assert ok is True and out == "winrm-ok"
    assert seen["target"] == "192.168.56.50" and seen["command"] == "sc query WazSvc"


def test_guest_upload_winrm_uses_nxc_put_file(monkeypatch, tmp_path):
    local = tmp_path / "agent.msi"
    local.write_bytes(b"MSI")
    seen = {}

    class FakeCompleted:
        returncode = 0
        stdout = "successfully uploaded"
        stderr = ""

    def fake_safe(argv, **kwargs):
        seen["argv"] = argv
        return FakeCompleted()

    import modules.lazy_handoff as handoff

    monkeypatch.setattr(handoff, "_handoff_credentials", lambda payload: ("admin", "secret"))
    monkeypatch.setattr(handoff, "_password_file", lambda password: _ctx(str(tmp_path / "pw")))
    monkeypatch.setattr("modules.edr_targets.safe_run_argv", fake_safe)
    monkeypatch.setattr("modules.edr_targets.shutil.which", lambda name: "/usr/bin/nxc" if name == "nxc" else None)
    ok, _out = edr_targets.guest_upload(_machine("ws1", "192.168.56.50", "winrm"), local, r"C:\Windows\Temp\agent.msi", {})
    assert ok is True
    assert seen["argv"][0] == "/usr/bin/nxc"
    assert "--put-file" in seen["argv"]
    assert str(local) in seen["argv"]


class _ctx:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, *args):
        return False


def test_edr_start_targets_selected_machine_and_sets_active(monkeypatch, tmp_path):
    from cli.commands.edr import EdrCommandSet
    from modules import orchestrator_config

    machine_obj = _machine("ws1", "192.168.56.50", "winrm")
    resolved = []
    monkeypatch.setattr(
        "modules.edr_targets.resolve_machine",
        lambda selector, payload=None: (resolved.append(selector) or machine_obj, ""),
    )
    monkeypatch.setattr(EdrCommandSet, "_payload", lambda self: {"lhost": "10.0.0.1"})
    monkeypatch.setattr(EdrCommandSet, "_download", lambda self, profile, local: True)
    uploads = []
    execs = []
    monkeypatch.setattr(
        EdrCommandSet,
        "_guest_upload",
        lambda self, machine, local, guest: uploads.append((machine, guest)) or True,
    )
    monkeypatch.setattr(
        EdrCommandSet,
        "_guest_exec",
        lambda self, machine, command, timeout: execs.append((machine, command)) or (True, "ok"),
    )
    monkeypatch.setattr(orchestrator_config, "edr_config", lambda: {"active": ""})
    monkeypatch.setattr(orchestrator_config, "set_edr", lambda **kwargs: kwargs)
    cmd = EdrCommandSet()
    cmd.do_edr("start defender ws1")
    assert resolved == ["ws1"]
    assert uploads and uploads[0][0] == machine_obj
    assert execs and "WindowsDefenderATPLocalOnboardingScript.cmd" in execs[0][1]


def test_edr_machines_lists_active_machine(monkeypatch):
    from cli.commands.edr import EdrCommandSet

    monkeypatch.setattr(EdrCommandSet, "_payload", lambda self: {})
    monkeypatch.setattr(
        "modules.edr_targets.discover",
        lambda payload=None: [_machine(active_gym=True, running=True, state="running")],
    )
    cmd = EdrCommandSet()
    cmd.do_edr("machines")


def test_beacon_mutate_resolves_active_gym_machine(monkeypatch):
    from cli.commands.beacon_mutation import BeaconMutationCommandSet

    monkeypatch.setattr(
        "modules.edr_targets.resolve_machine",
        lambda selector, payload=None: (_machine(active_gym=True, running=True), ""),
    )
    cmd = BeaconMutationCommandSet()
    target = cmd._resolve_target("", {"rhost": "192.168.56.10"})
    assert target == "192.168.122.59"


def test_winbox_command_argv_encodes_powershell_pipeline():
    import base64

    argv = edr_targets.winbox_command_argv(
        'powershell -NoProfile -Command "Get-MpThreatDetection | Select-Object -First 5"'
    )
    assert argv[0] == "powershell"
    assert "-EncodedCommand" in argv
    encoded = argv[argv.index("-EncodedCommand") + 1]
    script = base64.b64decode(encoded).decode("utf-16-le")
    assert "Get-MpThreatDetection | Select-Object -First 5" in script


def test_prepare_payload_for_machine_relays_unreachable_c2(monkeypatch):
    calls = []
    monkeypatch.setattr(edr_targets, "_route_source_ip", lambda target: "192.168.122.1")
    monkeypatch.setattr(
        "modules.c2_relay.ensure_forwarder",
        lambda local_host, local_port, upstream_host, upstream_port: calls.append(
            (local_host, local_port, upstream_host, upstream_port)
        ),
    )
    machine = _machine("winbox", "192.168.122.59", "winbox")
    payload = {
        "c2_bind_address": "192.168.56.1",
        "lhost": "192.168.56.1",
        "c2_port": 4444,
        "http_port": 8080,
    }
    adjusted = edr_targets.prepare_payload_for_machine(machine, payload)
    assert adjusted["c2_bind_address"] == "192.168.122.1"
    assert payload["c2_bind_address"] == "192.168.56.1"
    assert (("192.168.122.1", 4444, "192.168.56.1", 4444)) in calls
    assert (("192.168.122.1", 8080, "192.168.56.1", 8080)) in calls


def test_prepare_payload_for_machine_no_relay_when_reachable(monkeypatch):
    calls = []
    monkeypatch.setattr(edr_targets, "_route_source_ip", lambda target: "192.168.56.1")
    monkeypatch.setattr("modules.c2_relay.ensure_forwarder", lambda *args: calls.append(args))
    machine = _machine("ws1", "192.168.56.50", "winrm")
    payload = {"c2_bind_address": "192.168.56.1", "c2_port": 4444, "http_port": 8080}
    assert edr_targets.prepare_payload_for_machine(machine, payload)["c2_bind_address"] == "192.168.56.1"
    assert calls == []


def test_verified_running_rejects_stopped_service_despite_transport_ok():
    profile = object()
    assert edr_targets.verified_running(profile, True, "STATE : 1 STOPPED") is False
    assert edr_targets.verified_running(profile, False, "STATE : 4 RUNNING") is True
    assert edr_targets.verified_running(profile, True, "OK") is True


def test_edr_status_reports_stopped_defender(monkeypatch, capsys):
    from cli.commands.edr import EdrCommandSet

    machine_obj = _machine("winbox", "192.168.122.59", "winbox")
    monkeypatch.setattr("modules.edr_targets.resolve_machine", lambda selector, payload=None: (machine_obj, ""))
    monkeypatch.setattr(EdrCommandSet, "_payload", lambda self: {})
    monkeypatch.setattr(EdrCommandSet, "_guest_exec", lambda self, machine, command, timeout: (True, "STATE : 1 STOPPED"))
    EdrCommandSet().do_edr("status defender winbox")
    out = capsys.readouterr().out
    assert "not running" in out.lower()


def test_docker_machine_discovery_marks_linux_container(monkeypatch):
    from modules import lab_runtime

    monkeypatch.setattr(lab_runtime, "running_containers", lambda: ["lazyown-lab-metasploitable"])
    monkeypatch.setattr(lab_runtime, "running_range_containers", lambda: [])
    monkeypatch.setattr(lab_runtime, "container_ip", lambda name: "172.17.0.2")
    monkeypatch.setattr(edr_targets, "_running_manual_docker_gyms", lambda: [])
    rows = edr_targets._docker_machines()
    assert len(rows) == 1
    machine = rows[0]
    assert machine.transport == "docker"
    assert machine.platform == "linux"
    assert machine.container == "lazyown-lab-metasploitable"
    assert machine.scenario == "metasploitable"
    assert "metasploitable" in machine.aliases
    assert "docker:metasploitable" in machine.aliases


def test_docker_machine_discovery_includes_manual_php2shell(monkeypatch):
    from modules import lab_runtime

    monkeypatch.setattr(lab_runtime, "running_containers", lambda: [])
    monkeypatch.setattr(lab_runtime, "running_range_containers", lambda: [])
    monkeypatch.setattr(lab_runtime, "container_ip", lambda name: "172.17.0.4")
    monkeypatch.setattr(edr_targets, "_running_manual_docker_gyms", lambda: ["php2shell-target"])
    rows = edr_targets._docker_machines()
    assert [row.container for row in rows] == ["php2shell-target"]
    assert rows[0].platform == "linux"
    assert "php2shell" in rows[0].aliases


def test_resolve_machine_platform_hint_prefers_linux_docker(monkeypatch):
    winbox = _machine("winbox", active_gym=True, running=True)
    docker = _machine(
        "lazyown-lab-metasploitable",
        "172.17.0.2",
        "docker",
        active_gym=True,
        running=True,
        platform="linux",
        container="lazyown-lab-metasploitable",
        aliases=("metasploitable", "docker:metasploitable"),
    )
    monkeypatch.setattr(edr_targets, "discover", lambda payload=None: [winbox, docker])
    machine, error = edr_targets.resolve_machine("", {"_edr_platform": "linux"})
    assert error == ""
    assert machine == docker
    machine, error = edr_targets.resolve_machine("", {"_edr_platform": "windows"})
    assert error == ""
    assert machine == winbox


def test_guest_exec_and_upload_docker_use_docker_cli(monkeypatch, tmp_path):
    calls = []

    class FakeCompleted:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return FakeCompleted()

    monkeypatch.setattr(edr_targets, "safe_run_argv", fake_run)
    machine = _machine(
        "lazyown-lab-metasploitable",
        "172.17.0.2",
        "docker",
        platform="linux",
        container="lazyown-lab-metasploitable",
    )
    ok, output = edr_targets.guest_exec(machine, "id", 30, {})
    assert ok is True and output == "ok"
    assert calls[-1] == ["docker", "exec", "lazyown-lab-metasploitable", "sh", "-lc", "id"]
    local = tmp_path / "osquery.deb"
    local.write_bytes(b"DEB")
    ok, output = edr_targets.guest_upload(machine, local, "/tmp/osquery.deb", {})
    assert ok is True
    assert calls[-1] == ["docker", "cp", str(local), "lazyown-lab-metasploitable:/tmp/osquery.deb"]


def test_guest_upload_docker_rejects_relative_guest_path(tmp_path):
    local = tmp_path / "agent.bin"
    local.write_bytes(b"x")
    machine = _machine("c", "172.17.0.2", "docker", platform="linux", container="c")
    ok, error = edr_targets.guest_upload(machine, local, "tmp/agent.bin", {})
    assert ok is False and "absolute" in error


def test_verified_running_supports_linux_checks():
    assert edr_targets.verified_running(object(), True, "RUNNING") is True
    assert edr_targets.verified_running(object(), True, "STOPPED") is False
    assert edr_targets.verified_running(object(), True, "active") is True
    assert edr_targets.verified_running(object(), True, "inactive") is False
    assert edr_targets.verified_running(object(), True, "not running") is False


def test_edr_linux_builtin_profile_skips_download_and_upload(monkeypatch, capsys):
    from cli.commands.edr import EdrCommandSet
    from modules import orchestrator_config

    machine_obj = _machine(
        "lazyown-lab-metasploitable",
        "172.17.0.2",
        "docker",
        platform="linux",
        container="lazyown-lab-metasploitable",
        aliases=("metasploitable",),
    )
    monkeypatch.setattr("modules.edr_targets.resolve_machine", lambda selector, payload=None: (machine_obj, ""))
    monkeypatch.setattr(EdrCommandSet, "_payload", lambda self: {})
    downloads = []
    uploads = []
    execs = []
    monkeypatch.setattr(EdrCommandSet, "_download", lambda self, profile, local: downloads.append(profile.name) or True)
    monkeypatch.setattr(
        EdrCommandSet,
        "_guest_upload",
        lambda self, machine, local, guest: uploads.append(guest) or True,
    )
    monkeypatch.setattr(
        EdrCommandSet,
        "_guest_exec",
        lambda self, machine, command, timeout: execs.append(command) or (True, "ok"),
    )
    monkeypatch.setattr(orchestrator_config, "set_edr", lambda **kwargs: kwargs)
    EdrCommandSet().do_edr("start clamav-linux metasploitable")
    assert downloads == []
    assert uploads == []
    assert execs and "apt-get install -y clamav" in execs[0]


def test_edr_linux_download_uploads_to_tmp_path(monkeypatch, capsys):
    from cli.commands.edr import EdrCommandSet
    from modules import orchestrator_config

    machine_obj = _machine(
        "lazyown-lab-metasploitable",
        "172.17.0.2",
        "docker",
        platform="linux",
        container="lazyown-lab-metasploitable",
        aliases=("metasploitable",),
    )
    monkeypatch.setattr("modules.edr_targets.resolve_machine", lambda selector, payload=None: (machine_obj, ""))
    monkeypatch.setattr(EdrCommandSet, "_payload", lambda self: {})
    uploads = []
    monkeypatch.setattr(EdrCommandSet, "_download", lambda self, profile, local: True)
    monkeypatch.setattr(
        EdrCommandSet,
        "_guest_upload",
        lambda self, machine, local, guest: uploads.append(guest) or True,
    )
    monkeypatch.setattr(EdrCommandSet, "_guest_exec", lambda self, machine, command, timeout: (True, "ok"))
    monkeypatch.setattr(orchestrator_config, "set_edr", lambda **kwargs: kwargs)
    EdrCommandSet().do_edr("start osquery-linux metasploitable")
    assert uploads == ["/tmp/osquery.deb"]
