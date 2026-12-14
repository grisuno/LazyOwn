"""Live OS probe (lazy_osinfer.probe_target_os): TTL classification,
banner fallback when ICMP is filtered, and the remember-everywhere
contract auto_pwn and the loop rely on."""

from __future__ import annotations

import json
from types import SimpleNamespace

from modules import lazy_osinfer
from modules.lazy_osinfer import (
    banner_evidence_for,
    infer_from_ping_output,
    merge_os,
    probe_target_os,
)


class _ProbeResult:
    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


def _patch_ping(monkeypatch, stdout: str) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(argv, timeout=10):
        calls.append(list(argv))
        return _ProbeResult(stdout)

    monkeypatch.setattr("core.safe_exec.safe_run_argv", fake_run)
    return calls


def test_infer_from_ping_output_ttl_classes():
    assert infer_from_ping_output("64 bytes from 10.0.0.1: icmp_seq=1 ttl=64 time=0.4 ms")["os"] == "linux"
    assert infer_from_ping_output("ttl=128 time=1 ms")["os"] == "windows"
    assert infer_from_ping_output("ttl=127")["os"] == "windows"
    assert infer_from_ping_output("ttl=30")["os"] == ""
    assert infer_from_ping_output("host unreachable")["ttl"] is None
    assert infer_from_ping_output("")["os"] == ""


def test_probe_uses_ping_ttl_and_remembers(monkeypatch, tmp_path):
    calls = _patch_ping(monkeypatch, "64 bytes: ttl=64 time=0.3 ms\n")
    remembered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        lazy_osinfer, "remember_host_os", lambda t, o, r="": remembered.append((t, o, r)) or True, raising=False
    )
    out = probe_target_os("10.0.0.7")
    assert calls and calls[0][:5] == ["ping", "-c", "1", "-W", "1"]
    assert out["os"] == "linux"
    assert out["ttl"] == 64
    assert "ping ttl 64" in out["reason"]
    assert out["remembered"] is True
    assert remembered == [("10.0.0.7", "linux", out["reason"])]


def test_probe_falls_back_to_banner_when_ping_has_no_ttl(monkeypatch, tmp_path):
    _patch_ping(monkeypatch, "From 10.0.0.1 icmp_seq=1 Destination Host Unreachable\n")
    monkeypatch.setattr(
        lazy_osinfer,
        "banner_evidence_for",
        lambda target: "openssh ssh microsoft-ds?",
        raising=False,
    )
    remembered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        lazy_osinfer, "remember_host_os", lambda t, o, r="": remembered.append((t, o)) or True, raising=False
    )
    out = probe_target_os("10.0.0.9")
    assert out["os"] == "windows"
    assert out["ttl"] is None
    assert "microsoft-ds" in out["reason"]
    assert remembered == [("10.0.0.9", "windows")]


def test_cross_platform_banner_alone_never_claims_a_family(monkeypatch, tmp_path):
    _patch_ping(monkeypatch, "From 10.0.0.1 icmp_seq=1 Destination Host Unreachable\n")
    monkeypatch.setattr(
        lazy_osinfer,
        "banner_evidence_for",
        lambda target: "OpenSSH 9.6p1 ssh",
        raising=False,
    )
    remembered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        lazy_osinfer, "remember_host_os", lambda t, o, r="": remembered.append((t, o)) or True, raising=False
    )
    out = probe_target_os("10.0.0.9")
    assert out["os"] in ("", lazy_osinfer.OS_UNKNOWN)
    assert remembered == []


def test_windows_host_running_openssh_stays_windows(monkeypatch, tmp_path):
    _patch_ping(monkeypatch, "From 10.0.0.1 icmp_seq=1 Destination Host Unreachable\n")
    monkeypatch.setattr(
        lazy_osinfer,
        "banner_evidence_for",
        lambda target: "OpenSSH for Windows 9.5, Microsoft Windows Server 2019",
        raising=False,
    )
    remembered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        lazy_osinfer, "remember_host_os", lambda t, o, r="": remembered.append((t, o)) or True, raising=False
    )
    out = probe_target_os("10.0.0.9")
    assert out["os"] == "windows"


def test_samba_product_keeps_linux(monkeypatch, tmp_path):
    _patch_ping(monkeypatch, "From 10.0.0.1 icmp_seq=1 Destination Host Unreachable\n")
    monkeypatch.setattr(
        lazy_osinfer,
        "banner_evidence_for",
        lambda target: "445/tcp microsoft-ds Samba smbd 4.15",
        raising=False,
    )
    out = probe_target_os("10.0.0.9")
    assert out["os"] == "linux"


def test_midrange_ttl_is_unknown_not_windows():
    assert lazy_osinfer.infer_from_ttl(100) in ("", lazy_osinfer.OS_UNKNOWN)
    assert lazy_osinfer.infer_from_ttl(127) == "windows"
    assert lazy_osinfer.infer_from_ttl(63) == "linux"


def test_learn_from_transcripts_only_trusts_targeted_recon():
    poisoned = [
        ("curl http://x", "this exploit only works on windows"),
        ("hydra -l a -p b", "samba detected here too"),
        ("ping -c 1 10.0.0.9", "64 bytes: ttl=63 time=0.1 ms"),
    ]
    out = lazy_osinfer.learn_from_transcripts("10.0.0.9", poisoned)
    assert out["os"] == "linux"
    assert out["ttl"] == 63


def test_learn_from_transcripts_prefers_explicit_nmap_os_lines():
    transcripts = [
        (
            "nmap -sV 10.0.0.9",
            "Service Info: OS: Linux; CPE: cpe:/o:linux:linux_kernel\n80/tcp open http Apache",
        ),
        ("ping -c 1 10.0.0.9", "ttl=127"),
    ]
    out = lazy_osinfer.learn_from_transcripts("10.0.0.9", transcripts)
    assert out["os"] == "linux"


def test_probe_windows_via_445_only_when_linux_markers_absent(monkeypatch):
    _patch_ping(monkeypatch, "unreachable\n")
    monkeypatch.setattr(lazy_osinfer, "banner_evidence_for", lambda t: "microsoft-ds ms-wbt-server", raising=False)
    monkeypatch.setattr(lazy_osinfer, "remember_host_os", lambda t, o, r="": True, raising=False)
    out = probe_target_os("10.0.0.8")
    assert out["os"] == "windows"


def test_probe_inconclusive_remembers_nothing(monkeypatch):
    _patch_ping(monkeypatch, "no reply\n")
    monkeypatch.setattr(lazy_osinfer, "banner_evidence_for", lambda t: "", raising=False)
    remembered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        lazy_osinfer, "remember_host_os", lambda t, o, r="": remembered.append((t, o)) or True, raising=False
    )
    out = probe_target_os("10.0.0.5")
    assert out["os"] == ""
    assert out["remembered"] is False
    assert remembered == []


def test_banner_evidence_reads_world_model_services(monkeypatch, tmp_path):
    from modules.world_model import WorldModel

    wm = WorldModel(tmp_path / "world_model.json")
    host = wm.add_host("10.0.0.42")
    host.services = {"22": {"port": 22, "name": "ssh", "product": "OpenSSH", "version": "4.7"}}
    monkeypatch.setattr(
        "modules.world_model.read_state_dict",
        lambda path: json.loads(
            json.dumps({"hosts": {"10.0.0.42": {"services": {"22": {"name": "ssh", "product": "OpenSSH"}}}}})
        ),
        raising=False,
    )
    evidence = banner_evidence_for("10.0.0.42")
    assert "openssh" in evidence.lower()


def test_merge_os_prefers_confident_values():
    assert merge_os("linux", "windows") == "windows"
    assert merge_os("windows", "") == "windows"
    assert merge_os("", "") == ""
    assert merge_os("", "linux") == "linux"


def test_auto_pwn_runs_probe_before_profiling(monkeypatch):
    import io
    from contextlib import redirect_stdout

    from cli.commands.pwn import PwnCommandSet

    cmd = PwnCommandSet()
    probes: list[str] = []
    monkeypatch.setattr(
        "modules.lazy_osinfer.probe_target_os",
        lambda target, timeout=4.0: (
            probes.append(target) or {"os": "linux", "ttl": 64, "reason": "ping ttl 64", "remembered": True}
        ),
        raising=False,
    )
    monkeypatch.setattr("modules.loop_preflight.lab_state_for", lambda target: None, raising=False)

    class _FakeProfile:
        open_ports = [22]

    class _FakeEngine:
        def __init__(self) -> None:
            pass

        @classmethod
        def get_instance(cls) -> _FakeEngine:
            return cls()

        def enable_stealth(self, level: str) -> None:
            pass

        def profile(self, target: str) -> _FakeProfile:
            return _FakeProfile()

        def full_auto_pwn(self, target: str, **kwargs):
            return {"exploit_results": [], "shell_obtained": False, "error": ""}

    import modules.autonomous_exploit_engine as engine_module

    monkeypatch.setattr(engine_module, "AutonomousExploitEngine", _FakeEngine, raising=False)
    monkeypatch.setattr(cmd, "_scope_check", lambda name, target="", force_offensive=False: True, raising=False)
    monkeypatch.setattr(cmd, "_resolve_shell", lambda: SimpleNamespace(params={"rhost": "10.0.0.3"}), raising=False)

    buf = io.StringIO()
    with redirect_stdout(buf):
        summary = cmd._run_auto_pwn_target("10.0.0.3", False, False, False, "low")
    out = buf.getvalue()
    assert probes == ["10.0.0.3"]
    assert "OS inference: linux" in out
    assert summary["target"] == "10.0.0.3"
