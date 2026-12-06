"""Tests for the GitHub-sourced AD training lab inventory."""

from __future__ import annotations

from pathlib import Path

from modules import ad_training_lab


def _write(root: Path, rel: str, text: str) -> None:
    path = root / "src" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_repo_url_points_at_upstream():
    assert ad_training_lab.repo_url() == "https://github.com/brmkit/ad-training-lab.git"


def test_machines_from_ludus_config(tmp_path):
    _write(
        tmp_path,
        "ludus/config.yml",
        """
ludus:
  - vm_name: TRAINING-DC01
    hostname: DC01
    template: win2022-server-x64-us-template
    vlan: 10
    ip_last_octet: 100
  - vm_name: TRAINING-monitoring
    hostname: monitoring
    template: ubuntu-24.04-x64-server-template
    vlan: 10
    ip_last_octet: 200
    linux: true
""",
    )
    rows = ad_training_lab.machines(tmp_path)
    assert [r["hostname"] for r in rows] == ["DC01", "monitoring"]
    assert rows[0]["group"] == "windows"
    assert rows[1]["group"] == "linux"
    assert rows[0]["ip_last_octet"] == 100


def test_machines_from_ludus_hosts(tmp_path):
    _write(
        tmp_path,
        "ludus/hosts.yml",
        """
windows:
  hosts:
    DC01:
      ansible_host: 10.LUDUSRANGENUMBER.10.100
    FS:
      ansible_host: 10.LUDUSRANGENUMBER.10.130
ubuntu:
  hosts:
    monitoring:
      ansible_host: 10.LUDUSRANGENUMBER.10.200
""",
    )
    rows = ad_training_lab.machines(tmp_path)
    assert [r["vm_name"] for r in rows] == ["DC01", "FS", "monitoring"]
    assert rows[2]["group"] == "ubuntu"


def test_machine_addresses_places_last_octet_in_subnet(tmp_path):
    _write(
        tmp_path,
        "ludus/config.yml",
        """
ludus:
  - hostname: DC01
    ip_last_octet: 100
  - hostname: ADCS
    ip_last_octet: 110
""",
    )
    assert ad_training_lab.machine_addresses("192.168.56.0/24", tmp_path) == [
        "192.168.56.100",
        "192.168.56.110",
    ]


def test_machine_addresses_uses_concrete_host(tmp_path):
    _write(
        tmp_path,
        "ludus/hosts.yml",
        """
windows:
  hosts:
    DC01:
      ansible_host: 192.168.56.10
""",
    )
    assert ad_training_lab.machine_addresses("", tmp_path) == ["192.168.56.10"]
