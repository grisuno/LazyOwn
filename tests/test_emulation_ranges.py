"""Static range-profile, readiness and benchmark-matrix contracts."""

from __future__ import annotations

from pathlib import Path

import yaml

from modules import lab_runtime

ROOT = Path(__file__).resolve().parent.parent


def _compose(profile: str) -> dict:
    info = lab_runtime.RANGE_PROFILES[profile]
    path = ROOT / "deploy" / "range" / info["compose"]
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_enterprise_flat_profile_and_budget():
    info = lab_runtime.RANGE_PROFILES["enterprise-flat"]
    assert info["ram_budget_mb"] == 8192
    assert info["topology_kind"] == "flat"
    assert info["credential_rotation"] is True
    assert info["full_opt_in"] is True and info["full_ram_budget_mb"] >= 12288
    compose = _compose("enterprise-flat")
    services = compose["services"]
    assert 8 <= len(services) <= 10
    for name in ("dc", "mail", "lb", "web", "gateway", "workstation", "sensor", "traffic-gen", "cred-rotator"):
        assert name in services
    text = (ROOT / "deploy" / "range" / info["compose"]).read_text(encoding="utf-8")
    assert "CREDENTIAL_ROTATION" in text
    assert "LAB_ADMIN_PASS" in text
    readiness = lab_runtime.range_readiness("enterprise-flat")
    assert readiness["ready"] is True
    assert readiness["containers"] == len(services)
    assert readiness["full_compose"].endswith("docker-compose.full.yml")
    full = yaml.safe_load(Path(readiness["full_compose"]).read_text(encoding="utf-8"))
    assert {"wazuh-manager", "velociraptor", "elasticsearch"} <= set(full["services"])


def test_segmented_dual_profile_requires_cap_net_admin():
    info = lab_runtime.RANGE_PROFILES["segmented-dual"]
    assert info["requires_cap_net_admin"] is True
    compose = _compose("segmented-dual")
    services = compose["services"]
    assert 10 <= len(services) <= 12
    networks = compose["networks"]
    assert {"seg_a", "seg_b", "edge"} <= set(networks)
    for name in ("firewall", "gateway"):
        assert "NET_ADMIN" in services[name]["cap_add"]
    readiness = lab_runtime.range_readiness("segmented-dual")
    assert readiness["ready"] is True
    assert readiness["topology_kind"] == "segmented"
    missing_caps = {
        "services": {
            "firewall": {"cap_add": []},
            "gateway": {"cap_add": []},
        }
    }
    errors = lab_runtime._range_cap_errors("segmented-dual", missing_caps)
    assert len(errors) == 2
    assert all("NET_ADMIN" in error and "refusing silent flat degradation" in error for error in errors)


def test_start_range_refuses_unready_profile(monkeypatch):
    monkeypatch.setattr(
        lab_runtime,
        "range_readiness",
        lambda profile: {"ready": False, "errors": ["segmented-dual: missing NET_ADMIN"], "warnings": []},
    )
    result = lab_runtime.start_range("segmented-dual")
    assert result["success"] is False
    assert "NET_ADMIN" in result["error"]
    assert result["readiness"]["ready"] is False


def test_range_scripts_and_env_examples_exist():
    for directory in ("enterprise-flat", "segmented-dual"):
        base = ROOT / "deploy" / "range" / directory
        for name in ("traffic-gen.py", "cred-rotator.py", "sensor/sensor.py", ".env.example", "README.md"):
            assert (base / name).is_file(), f"{directory}/{name}"
    assert (ROOT / "deploy" / "range" / "segmented-dual" / "firewall" / "rules.sh").is_file()


def test_apt_emulation_matrix_entry_declares_required_axes():
    matrix = yaml.safe_load((ROOT / "config" / "apt_emulation_matrix.yaml").read_text(encoding="utf-8"))
    assert set(matrix["topologies"]) == {"flat", "segmented"}
    assert matrix["credential_rotation"] == ["on", "off"]
    assert matrix["defender"]["head_start_sec"] == 1800
    assert set(matrix["personas"]) == {
        "APT28", "APT29", "APT32", "APT41", "APT44", "FIN7", "Lazarus", "Rocke", "Turla", "VoltTyphoon",
    }
    assert "baseline" in matrix["capability_sets"]
    assert matrix["topologies"]["segmented"]["requires_cap_net_admin"] is True
