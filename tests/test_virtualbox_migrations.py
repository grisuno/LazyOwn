"""Tests for the VirtualBox compatibility layer of the GitHub AD lab."""

from __future__ import annotations

import subprocess
from pathlib import Path

from modules import ad_training_lab, virtualbox_migrations


def _completed(argv, code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(list(argv), code, stdout, stderr)


def _seed_source(root: Path) -> None:
    config = root / "src" / "ludus" / "config.yml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        """
ludus:
  - vm_name: TRAINING-DC01
    hostname: DC01
    template: win2022-server-x64-us-template
    vlan: 10
    ip_last_octet: 100
  - vm_name: TRAINING-WS1
    hostname: WS1
    template: win10-22h2-x64-enterprise-template
    vlan: 10
    ip_last_octet: 145
  - vm_name: TRAINING-ADCS
    hostname: ADCS
    template: win2022-server-x64-us-template
    vlan: 10
    ip_last_octet: 110
""",
        encoding="utf-8",
    )


class FakeVBox:
    def __init__(self, existing: dict[str, str] | None = None):
        self.existing = dict(existing or {})
        self.calls: list[list[str]] = []

    def __call__(self, argv, timeout):
        argv = list(argv)
        self.calls.append(argv)
        if argv[1] == "showvminfo":
            name = argv[2]
            if name not in self.existing:
                return _completed(argv, 1, "", "not found")
            return _completed(argv, 0, self.existing[name], "")
        if argv[1] == "createvm":
            self.existing[argv[argv.index("--name") + 1]] = ""
        if argv[1] == "modifyvm":
            self.existing.setdefault(argv[2], "")
        return _completed(argv, 0, "", "")


def test_select_machines_maps_vbox_addresses():
    rows = [{"hostname": "ADCS", "ip_last_octet": 110}]
    selected = virtualbox_migrations.select_machines(rows)
    assert [row["hostname"] for row in selected] == ["DC01", "WS1"]
    assert [row["address"] for row in selected] == ["192.168.56.10", "192.168.56.50"]


def test_render_inventory_contains_only_compat_hosts():
    text = virtualbox_migrations.render_inventory([])
    assert "DC01:" in text
    assert "WS1:" in text
    assert "ansible_host: 192.168.56.10" in text
    assert "ansible_host: 192.168.56.50" in text
    assert "ADCS" not in text


def test_render_ludus_config_has_two_machines():
    text = virtualbox_migrations.render_ludus_config([])
    assert text.count("vm_name:") == 2
    assert 'ip_last_octet: 10' in text
    assert 'ip_last_octet: 50' in text


def test_render_autounattend_targets_member_server():
    xml = virtualbox_migrations.render_autounattend()
    assert "Windows Server 2019 SERVERSTANDARD" in xml
    assert "<ComputerName>WS1</ComputerName>" in xml
    assert "bootstrap-ws1.cmd" in xml
    assert "Deploy123." in xml


def test_render_provision_script_has_join_and_winrm():
    script = virtualbox_migrations.render_provision_script()
    assert "08-00-27-DC-01-03" in script
    assert "192.168.56.50" in script
    assert "192.168.56.10" in script
    assert "Add-Computer -DomainName 'redlab.local'" in script
    assert "Enable-PSRemoting" in script
    assert "jacktest" in script
    assert "ItManSvc" in script


def test_render_bootstrap_schedules_task():
    batch = virtualbox_migrations.render_bootstrap()
    assert "schtasks /create /sc minute" in batch
    assert "provision-ws1.ps1" in batch


def test_iso_members_include_answer_files():
    members = virtualbox_migrations.iso_members()
    assert set(members) == {"autounattend.xml", "provision-ws1.ps1", "bootstrap-ws1.cmd"}


def test_apply_migrations_creates_profile_and_vm(tmp_path, monkeypatch):
    _seed_source(tmp_path)
    (tmp_path / "iso").mkdir()
    (tmp_path / "iso" / "windows-server-2019.iso").write_bytes(b"iso")

    class FakeVBoxWithIso(FakeVBox):
        def __call__(self, argv, timeout):
            argv = list(argv)
            if Path(argv[0]).name == "genisoimage":
                self.calls.append(argv)
                Path(argv[argv.index("-o") + 1]).write_bytes(b"answer-iso")
                return _completed(argv, 0, "", "")
            return super().__call__(argv, timeout)

    fake = FakeVBoxWithIso()
    ctx = virtualbox_migrations.CompatContext(root=tmp_path, runner=fake, boot=False)
    monkeypatch.setattr(virtualbox_migrations, "_iso_tool", lambda: "genisoimage")
    report = virtualbox_migrations.apply_migrations(ctx)

    assert report["source-checkout"]["status"] == "skipped"
    assert report["vbox-inventory"]["status"] == "applied"
    assert report["ws1-provision-script"]["status"] == "applied"
    assert report["ws1-answer-iso"]["status"] == "applied"
    assert report["ws1-vm"]["status"] == "applied"
    assert report["ws1-boot"]["status"] == "pending"
    assert (tmp_path / "provision-ws1.ps1").is_file()
    assert (tmp_path / "iso" / "ws1-autounattend.iso").is_file()
    assert any(call[1] == "createvm" for call in fake.calls)


def test_apply_migrations_second_pass_skips(tmp_path, monkeypatch):
    _seed_source(tmp_path)
    (tmp_path / "iso").mkdir()
    (tmp_path / "iso" / "windows-server-2019.iso").write_bytes(b"iso")
    info = (
        'VMState="poweroff"\n'
        'hostonlyadapter2="vboxnet0"\n'
        'SATA-0-0="ws1.vdi"\n'
        'IDE-0-0="windows-server-2019.iso"\n'
        'IDE-1-0="ws1-autounattend.iso"\n'
    )

    class FakeVBoxWithIso(FakeVBox):
        def __call__(self, argv, timeout):
            argv = list(argv)
            if Path(argv[0]).name == "genisoimage":
                Path(argv[argv.index("-o") + 1]).write_bytes(b"answer-iso")
                return _completed(argv, 0, "", "")
            return super().__call__(argv, timeout)

    fake = FakeVBoxWithIso(existing={"brmkit-dc01": info, "brmkit-ws1": info})
    ctx = virtualbox_migrations.CompatContext(root=tmp_path, runner=fake)
    monkeypatch.setattr(virtualbox_migrations, "_iso_tool", lambda: "genisoimage")
    virtualbox_migrations.apply_migrations(ctx)
    second = virtualbox_migrations.apply_migrations(ctx)
    for name in (
        "source-checkout",
        "vbox-inventory",
        "ws1-provision-script",
        "ws1-autounattend",
        "ws1-answer-iso",
        "dc-hostonly",
        "ws1-vm",
    ):
        assert second[name]["status"] == "skipped"


def test_config_adds_workstation_defaults(tmp_path, monkeypatch):
    payload = {"ad_training_lab": {"vm_name": "dc", "workstation": {"guest_ip": "192.168.56.150"}}}
    cfg = ad_training_lab.config(payload)
    assert cfg["workstation"]["enabled"] is True
    assert cfg["workstation"]["vm_name"] == "brmkit-ws1"
    assert cfg["workstation"]["guest_ip"] == "192.168.56.150"


def test_start_workstation_already_running(monkeypatch):
    monkeypatch.setattr(ad_training_lab, "vm_state", lambda name="", runner=None: "running")
    cfg = {"workstation": {"enabled": True, "vm_name": "ws1", "guest_ip": "192.168.56.50"}}
    result = ad_training_lab._start_workstation(
        cfg,
        run=lambda argv, timeout: _completed(argv, 0, "", ""),
        notify=None,
        probe=lambda ip: True,
    )
    assert result["vm"] == "ws1"
    assert result["already"] is True


def test_status_reports_both_machines(monkeypatch):
    monkeypatch.setattr(ad_training_lab, "vm_state", lambda name="", runner=None: "running")
    monkeypatch.setattr(ad_training_lab, "_reachable", lambda ip, ports=None: True)
    row = ad_training_lab.status(probe=lambda ip: True)
    assert row["workstation"]["ip"] == "192.168.56.50"
    assert [machine["role"] for machine in row["machines"]] == ["dc", "ws1"]
