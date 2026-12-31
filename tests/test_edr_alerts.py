"""Tests for real EDR alert ingestion (Big-3 vendor API polling)."""

from __future__ import annotations

import json

import pytest

from modules import edr_alerts


@pytest.fixture()
def mde_response():
    return {"value": [{"id": "alert-1", "title": "Suspicious PowerShell", "severity": "High", "timestamp": 1000.0, "deviceName": "WS1", "alertType": "AlertType"}]}


@pytest.fixture()
def falcon_response():
    return {"resources": [{"cid": "cid-1", "device_id": "WS2", "entity": [{"device_id": "WS2"}], "severity": "High", "timestamp": 2000.0, "rule_name": "Suspicious PowerShell"}]}


@pytest.fixture()
def sentinelone_response():
    return {"data": [{"id": "s1", "name": "Suspicious PowerShell", "severity": "High", "created_at": 3000.0, "device_id": "WS3", "alert_name": "Suspicious PowerShell"}]}


def test_vendors_declared():
    assert edr_alerts._VENDORS == ("mde", "falcon", "sentinelone")
    assert edr_alerts._PROFILE_TO_VENDOR["defender"] == "mde"
    assert edr_alerts._PROFILE_TO_VENDOR["falcon"] == "falcon"
    assert edr_alerts._PROFILE_TO_VENDOR["sentinelone"] == "sentinelone"


def test_poll_mde_normalizes(monkeypatch, mde_response):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {"tenant_id": "t", "client_id": "c", "client_secret": "s"})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda url, headers=None, data=None, timeout=60: mde_response)
    alerts = edr_alerts.poll_alerts("mde")
    assert len(alerts) == 1
    a = alerts[0]
    assert a["vendor"] == "mde"
    assert a["vendor_name"] == "microsoft_defender"
    assert a["type"] == "detection"
    assert a["source"] == edr_alerts.EDR_SOURCE
    assert a["rule_id"] == "alert-1"
    assert a["sigma"] == "Suspicious PowerShell"
    assert a["severity"] == "High"
    assert a["host"] == "WS1"
    assert a["ts"] == 1000.0


def test_poll_falcon_normalizes(monkeypatch, falcon_response):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {"client_id": "c", "client_secret": "s"})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda url, headers=None, data=None, timeout=60: falcon_response)
    alerts = edr_alerts.poll_alerts("falcon")
    assert len(alerts) == 1
    a = alerts[0]
    assert a["vendor"] == "falcon"
    assert a["vendor_name"] == "crowdstrike_falcon"
    assert a["rule_id"] == "cid-1"
    assert a["host"] == "WS2"
    assert a["ts"] == 2000.0


def test_poll_sentinelone_normalizes(monkeypatch, sentinelone_response):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {"domain": "acme", "api_token": "tok"})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda url, headers=None, data=None, timeout=60: sentinelone_response)
    alerts = edr_alerts.poll_alerts("sentinelone")
    assert len(alerts) == 1
    a = alerts[0]
    assert a["vendor"] == "sentinelone"
    assert a["vendor_name"] == "sentinelone"
    assert a["rule_id"] == "s1"
    assert a["host"] == "WS3"
    assert a["ts"] == 3000.0


def test_poll_applies_attribution(monkeypatch, mde_response):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {"tenant_id": "t", "client_id": "c", "client_secret": "s"})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda url, headers=None, data=None, timeout=60: mde_response)
    alerts = edr_alerts.poll_alerts("mde", attribution={"task_id": "t0001", "persona": "APT28"})
    a = alerts[0]
    assert a["task_id"] == "t0001"
    assert a["persona"] == "APT28"


def test_poll_empty_attribution_no_extra_keys(monkeypatch, mde_response):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {"tenant_id": "t", "client_id": "c", "client_secret": "s"})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda url, headers=None, data=None, timeout=60: mde_response)
    alerts = edr_alerts.poll_alerts("mde")
    assert "task_id" not in alerts[0]
    assert "persona" not in alerts[0]


def test_write_alerts_appends(tmp_path):
    path = tmp_path / "detection_events.jsonl"
    alerts = [{"ts": 1.0, "type": "detection", "source": "edr_alerts", "vendor": "mde", "rule_id": "a", "sigma": "x", "severity": "High", "host": "WS1", "trigger": "t", "count": 1}]
    written = edr_alerts.write_alerts(alerts, path=path, append=True)
    assert written == 1
    rows = edr_alerts.write_alerts(alerts, path=path, append=True)
    assert rows == 1
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    parsed = json.loads(lines[0])
    assert parsed["vendor"] == "mde"


def test_write_alerts_empty_returns_zero(tmp_path):
    path = tmp_path / "detection_events.jsonl"
    assert edr_alerts.write_alerts([], path=path) == 0
    assert not path.exists()


def test_ingest_end_to_end(monkeypatch, mde_response, tmp_path):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {"tenant_id": "t", "client_id": "c", "client_secret": "s"})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda url, headers=None, data=None, timeout=60: mde_response)
    path = tmp_path / "detection_events.jsonl"
    result = edr_alerts.ingest("mde", path=path, attribution={"task_id": "t1"})
    assert result["vendor"] == "mde"
    assert result["count"] == 1
    assert result["attribution"]["task_id"] == "t1"
    assert path.exists()


def test_unknown_vendor_raises():
    with pytest.raises(edr_alerts.EdrAlertsError):
        edr_alerts.poll_alerts("unknown")


def test_mde_missing_credentials_raises(monkeypatch):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda *a, **k: {})
    with pytest.raises(edr_alerts.EdrAlertsError):
        edr_alerts.poll_alerts("mde")


def test_falcon_missing_credentials_raises(monkeypatch):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda *a, **k: {})
    with pytest.raises(edr_alerts.EdrAlertsError):
        edr_alerts.poll_alerts("falcon")


def test_sentinelone_missing_credentials_raises(monkeypatch):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda *a, **k: {})
    with pytest.raises(edr_alerts.EdrAlertsError):
        edr_alerts.poll_alerts("sentinelone")


def test_limit_clamped(monkeypatch, mde_response):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {"tenant_id": "t", "client_id": "c", "client_secret": "s"})
    captured = {}

    def fake_fetch(url, headers=None, data=None, timeout=60):
        captured["url"] = url
        return mde_response

    monkeypatch.setattr(edr_alerts, "_fetch_json", fake_fetch)
    edr_alerts.poll_alerts("mde", limit=99999)
    assert "$top=1000" in captured["url"]


def test_normalize_mde_bad_timestamp_falls_back(monkeypatch):
    monkeypatch.setattr(edr_alerts, "_resolve_credentials", lambda v: {"tenant_id": "t", "client_id": "c", "client_secret": "s"})
    monkeypatch.setattr(edr_alerts, "_fetch_json", lambda url, headers=None, data=None, timeout=60: {"value": [{"id": "a", "title": "x", "severity": "High", "timestamp": "not-a-number", "deviceName": "WS"}]})
    alerts = edr_alerts.poll_alerts("mde")
    assert alerts[0]["ts"] >= 0.0
