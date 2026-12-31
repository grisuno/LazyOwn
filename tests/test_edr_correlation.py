"""Tests for EDR alert × loop audit correlation."""

from __future__ import annotations

from modules import edr_correlation


def _alert(ts, vendor="mde", task_id="", host="", persona="", rule="rule-1", sigma="Suspicious PowerShell"):
    return {
        "ts": ts,
        "type": "detection",
        "source": "edr_alerts",
        "vendor": vendor,
        "rule_id": rule,
        "sigma": sigma,
        "severity": "High",
        "host": host,
        "trigger": sigma,
        "count": 1,
        "task_id": task_id,
        "persona": persona,
    }


def test_match_by_task_id_precedence():
    alerts = [
        _alert(100.0, task_id="t0001", host="WS1", persona="APT28"),
        _alert(200.0, task_id="t0002", host="WS2"),
        _alert(300.0, host="WS1"),  # untagged, host fallback
    ]
    matched = edr_correlation.match_alerts(alerts, "t0001", host="WS1")
    assert len(matched) == 1
    assert matched[0]["task_id"] == "t0001"


def test_match_host_fallback_when_untagged():
    alerts = [
        _alert(100.0, host="WS1"),
        _alert(200.0, host="WS2"),
    ]
    matched = edr_correlation.match_alerts(alerts, "t0001", host="WS1")
    assert len(matched) == 1
    assert matched[0]["host"] == "WS1"


def test_match_no_task_no_host_returns_empty():
    alerts = [_alert(100.0, host="WS1")]
    assert edr_correlation.match_alerts(alerts, "t0001") == []


def test_correlate_task_computes_ttd():
    alerts = [_alert(150.0, task_id="t0001", persona="APT28", rule="rule-9")]
    first_action = 100.0
    # monkeypatch the timeline readers
    orig_first = edr_correlation.task_first_action
    orig_target = edr_correlation.task_target
    orig_blocked = edr_correlation.blocked_commands
    edr_correlation.task_first_action = lambda tid: first_action
    edr_correlation.task_target = lambda tid: "WS1"
    edr_correlation.blocked_commands = lambda tid: 0
    try:
        row = edr_correlation.correlate_task("t0001", alerts, host="WS1")
        assert row["task_id"] == "t0001"
        assert row["persona"] == "APT28"
        assert row["first_action_ts"] == first_action
        assert row["first_alert_ts"] == 150.0
        assert row["ttd_sec"] == 50.0
        assert row["detection_trigger"] == "rule-9"
        assert row["vendor"] == "mde"
        assert row["alert_count"] == 1
        assert row["blocked_commands"] == 0
        assert row["containment"] == "alerted"
    finally:
        edr_correlation.task_first_action = orig_first
        edr_correlation.task_target = orig_target
        edr_correlation.blocked_commands = orig_blocked


def test_correlate_task_blocked_containment():
    alerts = []
    orig_first = edr_correlation.task_first_action
    orig_target = edr_correlation.task_target
    orig_blocked = edr_correlation.blocked_commands
    edr_correlation.task_first_action = lambda tid: 100.0
    edr_correlation.task_target = lambda tid: "WS1"
    edr_correlation.blocked_commands = lambda tid: 3
    try:
        row = edr_correlation.correlate_task("t0001", alerts, host="WS1")
        assert row["containment"] == "blocked"
        assert row["blocked_commands"] == 3
        assert row["ttd_sec"] is None
    finally:
        edr_correlation.task_first_action = orig_first
        edr_correlation.task_target = orig_target
        edr_correlation.blocked_commands = orig_blocked


def test_correlate_task_missed():
    orig_first = edr_correlation.task_first_action
    orig_target = edr_correlation.task_target
    orig_blocked = edr_correlation.blocked_commands
    edr_correlation.task_first_action = lambda tid: 100.0
    edr_correlation.task_target = lambda tid: "WS1"
    edr_correlation.blocked_commands = lambda tid: 0
    try:
        row = edr_correlation.correlate_task("t0001", [], host="WS1")
        assert row["containment"] == "missed"
        assert row["ttd_sec"] is None
        assert row["alert_count"] == 0
    finally:
        edr_correlation.task_first_action = orig_first
        edr_correlation.task_target = orig_target
        edr_correlation.blocked_commands = orig_blocked


def test_correlate_campaign_summary(monkeypatch):
    monkeypatch.setattr(
        edr_correlation, "load_detection_events", lambda path=None: [_alert(150.0, task_id="t0001", persona="APT28")]
    )
    orig_first = edr_correlation.task_first_action
    orig_target = edr_correlation.task_target
    orig_blocked = edr_correlation.blocked_commands
    edr_correlation.task_first_action = lambda tid: 100.0
    edr_correlation.task_target = lambda tid: "WS1"
    edr_correlation.blocked_commands = lambda tid: 0
    try:
        result = edr_correlation.correlate_campaign(["t0001"])
        assert result["summary"]["tasks"] == 1
        assert result["summary"]["detected"] == 1
        assert result["summary"]["mean_ttd_sec"] == 50.0
        assert result["summary"]["containment"]["alerted"] == 1
        assert result["alerts"] == 1
    finally:
        edr_correlation.task_first_action = orig_first
        edr_correlation.task_target = orig_target
        edr_correlation.blocked_commands = orig_blocked


def test_correlate_campaign_empty_tasks():
    result = edr_correlation.correlate_campaign([])
    assert result["summary"]["tasks"] == 0
    assert result["rows"] == []
