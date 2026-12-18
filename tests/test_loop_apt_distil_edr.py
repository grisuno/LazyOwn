"""apt_distil EDR and CTF capture feedback contracts."""

from __future__ import annotations

from modules import apt_distil, ctf_capture
from modules.apt_distil import sources, store


def test_ctf_capture_records_success_and_failure_in_isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv(store.ENV_DB, str(tmp_path / "unused.db"))
    sessions = tmp_path / "sessions"
    captured = ctf_capture.capture(
        "vsftpd_backdoor",
        "10.0.0.5",
        output="uid=0(root) gid=0(root)\n",
        sessions_dir=sessions,
    )
    assert captured["status"] == "captured"
    db_path = sessions / "apt_distil" / "experience.db"
    assert db_path.is_file()
    rows = store.list_attempts(path=db_path)
    assert rows and rows[0]["action_kind"] == "gym_vector"
    assert rows[0]["success"] == 1
    assert "vsftpd_backdoor" in rows[0]["action_id"]

    failed = ctf_capture.capture(
        "ms2_smtp_user_enum",
        "10.0.0.5",
        output="VRFY root -> 252 root@local\n",
        sessions_dir=sessions,
    )
    assert failed["status"] == "failed"
    rows = store.list_attempts(path=db_path, limit=10)
    assert any(row["success"] == 0 and "ms2_smtp_user_enum" in row["action_id"] for row in rows)


def test_winbox_eventlogs_feed_edr_detection_attempts(tmp_path, monkeypatch):
    db = tmp_path / "experience.db"
    monkeypatch.setenv(store.ENV_DB, str(db))
    text = "2026-12-17 Security Microsoft-Windows-Windows Defender alert: Trojan blocked and quarantined\n"
    result = sources.record_winbox_eventlogs(text, task_id="t0001", edr_profile="defender")
    assert result["detected"] is True
    assert result["recorded"] >= 1
    rows = store.list_attempts(task_id="t0001")
    assert rows and rows[0]["detected"] == 1
    assert rows[0]["detection_source"] == "winbox_eventlog"
    assert rows[0]["edr_profile"] == "defender"
    clean = sources.record_winbox_eventlogs("service started normally\n", task_id="t0001", edr_profile="defender")
    assert clean["detected"] is False


def test_edr_profile_participates_in_scenario_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setenv(store.ENV_DB, str(tmp_path / "experience.db"))
    ok = apt_distil.record_edr_observation(
        "t0001",
        activity="powershell -enc payload",
        detected=True,
        edr_profile="wazuh",
        context={"gym_id": "winbox_first_shell", "scenario": "winbox"},
    )
    assert ok is True
    rows = store.list_attempts(task_id="t0001")
    assert rows and rows[0]["edr_profile"] == "wazuh"
    assert rows[0]["scenario_key"].startswith("winbox_first_shell_wazuh:")


def test_set_edr_persists_active_profile(monkeypatch):
    from modules import orchestrator_config

    store_payload = {"orchestrator": {}}
    monkeypatch.setattr(orchestrator_config, "_payload", lambda: dict(store_payload))
    monkeypatch.setattr(orchestrator_config, "_save", lambda payload: store_payload.update(payload))
    monkeypatch.setattr(orchestrator_config, "profile_config", lambda: {})
    monkeypatch.setattr(orchestrator_config, "_section", lambda: store_payload.get("orchestrator") or {})
    config = orchestrator_config.set_edr(active="wazuh", manager_host="10.0.0.1")
    assert config["active"] == "wazuh"
    assert config["manager_host"] == "10.0.0.1"
    assert store_payload["orchestrator"]["edr"]["active"] == "wazuh"
