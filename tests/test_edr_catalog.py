"""EDR catalogue + staged-beacon chains contract tests.

SDD: ``modules.edr_catalog`` is the single home for the ``edrs/`` YAML
catalogue (one file per EDR, zero code to add one). The two staged-beacon
chains must validate against the chain registry schema and the C2 stage
endpoint must serve the CompressLoader stage-1 artefacts.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from modules.chain_registry import validate_chain
from modules.edr_catalog import get, load_catalog, render_install

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def catalog_dir(tmp_path: Path) -> Path:
    return tmp_path / "edrs"


@pytest.fixture()
def valid_entry() -> dict:
    return {
        "name": "testedr",
        "description": "Lab fixture EDR",
        "platform": "windows",
        "agent_url": "https://example.test/agent.msi",
        "agent_installer": "agent.msi",
        "install_cmd": 'msiexec.exe /i agent.msi /q WAZUH_MANAGER="{manager_host}"',
        "service": "TestSvc",
        "verify_cmd": "sc query TestSvc",
        "uninstall_cmd": "msiexec.exe /x agent /q",
        "manager": {"image": "test/manager:1", "container_name": "edr-test", "ports": ["1514:1514"]},
        "processes": ["agent.exe"],
        "free_tier": True,
    }


class TestCatalog:
    def test_repo_catalog_loads_wazuh(self) -> None:
        catalog = load_catalog(REPO_ROOT / "edrs")
        assert "wazuh" in catalog
        wazuh = catalog["wazuh"]
        assert wazuh.platform == "windows"
        assert wazuh.service == "WazSvc"
        assert wazuh.manager_image
        assert "WAZUH_MANAGER" in wazuh.install_cmd

    def test_repo_catalog_loads_windows_and_linux_profiles(self) -> None:
        catalog = load_catalog(REPO_ROOT / "edrs")
        for name in (
            "sysmon",
            "osquery",
            "crowdsec",
            "wazuh-linux",
            "osquery-linux",
            "crowdsec-linux",
            "clamav-linux",
            "suricata-linux",
            "auditd-linux",
        ):
            assert name in catalog
        assert catalog["wazuh-linux"].platform == "linux"
        assert catalog["wazuh-linux"].manager_ports == ("1514:1514", "1515:1515")
        assert catalog["clamav-linux"].agent_url == "builtin://clamav"
        assert catalog["sysmon"].platform == "windows"

    def test_repo_catalog_has_expanded_windows_and_linux_oracle_profiles(self) -> None:
        catalog = load_catalog(REPO_ROOT / "edrs")
        for name in (
            "velociraptor",
            "winlogbeat",
            "suricata-windows",
            "sophos",
            "cortex-xdr",
            "trellix",
            "blackberry-cylance",
            "falco-linux",
            "tetragon-linux",
            "tracee-linux",
            "aide-linux",
            "rkhunter-linux",
            "snort-linux",
            "zeek-linux",
            "auditbeat-linux",
        ):
            assert name in catalog
            profile = catalog[name]
            assert profile.version
            assert profile.policy
            assert profile.cloud_connectivity != "unknown"
            assert profile.telemetry_cmd
            assert profile.telemetry_health_cmd
            assert profile.telemetry_patterns
            assert profile.telemetry_health_patterns
            assert profile.canary_patterns
        assert catalog["sophos"].cloud_connectivity == "saas"
        assert catalog["velociraptor"].canary_mode == "telemetry"
        assert catalog["sophos"].canary_mode == "detect"
        assert catalog["falco-linux"].platform == "linux"
        assert catalog["tetragon-linux"].platform == "linux"
        assert catalog["aide-linux"].platform == "linux"

    def test_auditd_profile_ships_required_linux_audit_rules(self) -> None:
        catalog = load_catalog(REPO_ROOT / "edrs")
        auditd = catalog["auditd-linux"]
        joined = "\n".join(auditd.rules)
        assert "execve,execveat -k exec_chain" in joined
        assert "memfd_create -k memfd" in joined
        assert "init_module,finit_module -k driver_load" in joined
        assert "auditctl -l" in auditd.telemetry_health_cmd
        assert "auditctl -s" in auditd.telemetry_health_cmd
        assert auditd.canary_mode == "telemetry"

    def test_linux_profiles_require_live_pipeline_and_specific_canary(self) -> None:
        catalog = load_catalog(REPO_ROOT / "edrs")
        falco = catalog["falco-linux"]
        assert "falco --modern-bpf" not in falco.install_cmd
        assert "LZ Lab Memfd Or Canary" in falco.install_cmd
        assert "container.id != host" in falco.install_cmd
        assert "falco --version" in falco.telemetry_health_cmd
        assert "FALCO_READY" in falco.telemetry_health_patterns
        assert "Critical" in falco.detect_cmd
        assert "lz_canar[y]" in falco.detect_cmd
        assert "/proc/[0-9]*/exe" in falco.ground_truth_cmd
        assert any("lz_canary_exec" in pattern for pattern in falco.canary_patterns)
        osquery = catalog["osquery-linux"]
        assert "osquery_events" in osquery.telemetry_health_cmd
        assert "process_events" in osquery.telemetry_health_cmd
        assert "connected to the server" in catalog["wazuh-linux"].telemetry_health_cmd.lower()
        assert all(
            "lz_canary" in " ".join(profile.canary_patterns)
            for profile in catalog.values()
            if profile.platform == "linux" and profile.name not in ("aide-linux", "clamav-linux", "rkhunter-linux")
        )

    def test_all_catalog_profiles_declare_oracle_measurement_metadata(self) -> None:
        catalog = load_catalog(REPO_ROOT / "edrs")
        for name, profile in catalog.items():
            assert profile.version, name
            assert profile.policy, name
            assert profile.cloud_connectivity != "unknown", name
            assert profile.telemetry_cmd, name
            assert profile.telemetry_patterns, name
            assert profile.telemetry_health_cmd, name
            assert profile.telemetry_health_patterns, name
            assert profile.canary_patterns, name
            assert profile.canary_mode in ("detect", "telemetry"), name
            assert profile.measurement_class == "catalogue", name

    def test_tenant_placeholders_are_detected_not_promotable(self) -> None:
        catalog = load_catalog(REPO_ROOT / "edrs")
        assert catalog["falcon"].has_unresolved_placeholders() is True
        assert catalog["sentinelone"].has_unresolved_placeholders() is True
        assert catalog["wazuh"].has_unresolved_placeholders() is False
        assert catalog["auditd-linux"].has_unresolved_placeholders() is False

    def test_measurement_class_parsed_with_catalogue_fallback(self, catalog_dir: Path, valid_entry: dict) -> None:
        catalog_dir.mkdir(parents=True)
        valid_entry["measurement_class"] = "oracle_measured"
        (catalog_dir / "testedr.yaml").write_text(yaml.safe_dump(valid_entry), encoding="utf-8")
        profile = get("testedr", catalog_dir)
        assert profile is not None and profile.measurement_class == "oracle_measured"

        valid_entry["measurement_class"] = "made-up"
        (catalog_dir / "testedr.yaml").write_text(yaml.safe_dump(valid_entry), encoding="utf-8")
        profile = get("testedr", catalog_dir)
        assert profile is not None and profile.measurement_class == "catalogue"

    def test_get_unknown_is_none(self, catalog_dir: Path) -> None:
        assert get("ghost", catalog_dir) is None

    def test_disabled_entry_skipped(self, catalog_dir: Path, valid_entry: dict) -> None:
        catalog_dir.mkdir(parents=True)
        valid_entry["enabled"] = False
        (catalog_dir / "testedr.yaml").write_text(yaml.safe_dump(valid_entry), encoding="utf-8")
        assert load_catalog(catalog_dir) == {}

    def test_missing_required_fields_skipped(self, catalog_dir: Path, valid_entry: dict) -> None:
        catalog_dir.mkdir(parents=True)
        del valid_entry["install_cmd"]
        (catalog_dir / "testedr.yaml").write_text(yaml.safe_dump(valid_entry), encoding="utf-8")
        assert load_catalog(catalog_dir) == {}

    def test_invalid_yaml_skipped(self, catalog_dir: Path) -> None:
        catalog_dir.mkdir(parents=True)
        (catalog_dir / "broken.yaml").write_text("name: [unclosed", encoding="utf-8")
        assert load_catalog(catalog_dir) == {}

    def test_invalid_platform_skipped(self, catalog_dir: Path, valid_entry: dict) -> None:
        catalog_dir.mkdir(parents=True)
        valid_entry["platform"] = "plan9"
        (catalog_dir / "testedr.yaml").write_text(yaml.safe_dump(valid_entry), encoding="utf-8")
        assert load_catalog(catalog_dir) == {}

    def test_render_install_binds_manager_host(self, catalog_dir: Path, valid_entry: dict) -> None:
        catalog_dir.mkdir(parents=True)
        (catalog_dir / "testedr.yaml").write_text(yaml.safe_dump(valid_entry), encoding="utf-8")
        profile = get("testedr", catalog_dir)
        assert profile is not None
        assert 'WAZUH_MANAGER="10.0.0.1"' in render_install(profile, "10.0.0.1")


class TestEdrConfig:
    def test_fallback_and_payload_precedence(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from modules import orchestrator_config

        monkeypatch.setattr(orchestrator_config, "_section", lambda: {"edr": {"active": "wazuh"}})
        config = orchestrator_config.edr_config()
        assert config["active"] == "wazuh"
        assert config["manager_host"] == ""

        monkeypatch.setattr(
            orchestrator_config, "_section", lambda: {"edr": {"active": "crowdsec", "manager_host": "10.1.1.1"}}
        )
        config = orchestrator_config.edr_config()
        assert config["active"] == "crowdsec"
        assert config["manager_host"] == "10.1.1.1"


class TestStagedBeaconChains:
    @pytest.mark.parametrize(
        ("chain_file", "name"),
        [
            ("apt_compressloader_beacon.yaml", "apt_compressloader_beacon"),
            ("apt_linux_blacksandbeacon.yaml", "apt_linux_blacksandbeacon"),
        ],
    )
    def test_chain_validates(self, chain_file: str, name: str) -> None:
        data = yaml.safe_load((REPO_ROOT / "chains" / chain_file).read_text(encoding="utf-8"))
        assert validate_chain(data, filename=name) == []

    def test_windows_chain_modes_are_exclusive(self) -> None:
        data = yaml.safe_load((REPO_ROOT / "chains" / "apt_compressloader_beacon.yaml").read_text(encoding="utf-8"))
        by_id = {step["id"]: step for step in data["steps"]}
        assert by_id["stage_wrap"]["when"] == "mode == 'two_stage'"
        assert by_id["deliver_upload"]["when"] == "deliver == 'winbox' and mode == 'two_stage'"
        assert by_id["deliver_winrm"]["when"] == "deliver == 'winrm'"

    def test_linux_chain_defaults_client(self) -> None:
        data = yaml.safe_load((REPO_ROOT / "chains" / "apt_linux_blacksandbeacon.yaml").read_text(encoding="utf-8"))
        assert data["defaults"]["client"] == "blacksandbeacon"
        ids = [step["id"] for step in data["steps"]]
        assert "deliver_auto" in ids and "bof_sweep" in ids


class TestC2StageEndpoint:
    def test_compressloader_stage_files_served(self) -> None:
        from lazyc2.phishing.stage_files import IMPLANT_STAGE_FILES

        for artifact in (
            "payload.bin",
            "loader.exe",
            "loader4.exe",
            "stub.exe",
            "beacon_windows.enc",
            "beacon_linux.enc",
        ):
            assert artifact in IMPLANT_STAGE_FILES


class TestDefaultCreds:
    def test_winbox_fixture_password_present(self) -> None:
        import json

        creds = json.loads((REPO_ROOT / "modules" / "credentials.json").read_text(encoding="utf-8"))
        assert "WinboxP@ss123" in creds["passwords"]
        assert "Administrator" in creds["usernames"]


class TestChildCredentialAdoption:
    def test_log_parse_ignores_stale_file_pair(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        import cli.commands.c2_session as c2s

        monkeypatch.setattr(c2s, "_BASE_DIR", tmp_path)
        (tmp_path / ".c2_credentials.txt").write_text("USERNAME=stale_user\nPASSWORD=stale_pass\n", encoding="utf-8")
        sessions = tmp_path / "sessions"
        sessions.mkdir()
        (sessions / "c2_server.log").write_text(
            "[+] Username: operator_live\n[+]     Password: live_pass\n", encoding="utf-8"
        )

        class FakeSrv:
            port = 4444
            user = ""
            password = ""

        srv = FakeSrv()
        monkeypatch.setattr(c2s, "_credentials_work", lambda _srv, user, password: user == "operator_live")
        c2s._adopt_child_credentials(srv)
        assert srv.user == "operator_live"
        assert srv.password == "live_pass"

    def test_log_parse_tolerates_missing_files(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        import cli.commands.c2_session as c2s

        monkeypatch.setattr(c2s, "_BASE_DIR", tmp_path)
        assert c2s._creds_from_credentials_file() == ("", "")
        assert c2s._creds_from_server_log() == ("", "")
