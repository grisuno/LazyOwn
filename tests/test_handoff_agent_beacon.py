"""WinBox agent-beacon delivery and live-beacon detection."""

from __future__ import annotations

from pathlib import Path

from modules import lazy_handoff


def test_agent_beacon_stage_skips_non_winbox_target(monkeypatch):
    import modules.winbox_gym as winbox_gym

    monkeypatch.setattr(winbox_gym, "vm_status", lambda: {"ip": "10.0.0.1"})
    assert lazy_handoff._deploy_windows_beacon_agent({}, lambda _l: None, Path("sessions"), "10.9.9.9") is False


def test_beacon_checkin_accepts_a_differently_named_live_beacon(monkeypatch):
    import modules.beacon_history as beacon_history
    import modules.bof_delivery as bof_delivery

    def _records(client_id, config=None, limit=None):
        if client_id == "beacon_run":
            return [{"ips": "192.168.122.59", "timestamp": "2026-12-08T14:30:59+00:00", "client": "windows"}]
        return []

    monkeypatch.setattr(beacon_history, "read_records", _records)
    monkeypatch.setattr(bof_delivery, "beacon_for_target", lambda *a, **k: "beacon_run")
    monkeypatch.setattr(bof_delivery, "connected_clients", lambda *a, **k: [])
    monkeypatch.setattr(bof_delivery, "beacon_last_seen", lambda *a, **k: "")

    client, stamp = lazy_handoff._beacon_checkin(
        "192.168.122.59", Path("sessions"), {}, client_id="beacon_expected_other"
    )
    assert client == "beacon_run"
    assert stamp
