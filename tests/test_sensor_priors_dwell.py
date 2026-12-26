"""Field dwell gate: success only on verified clean sensor telemetry."""

from __future__ import annotations

from modules import sensor_priors


def _snapshot(*, alerts=None, verified=True) -> dict:
    return {
        "alerts": list(alerts or []),
        "blocked_alerts": [],
        "telemetry_lines": [],
        "telemetry_verified": verified,
    }


class _Oracle:
    dwell_sec = 0.0

    def __init__(self, before, after):
        self._snapshots = [before, after]
        self.waited = 0

    def field_snapshot(self, log=None):
        return self._snapshots.pop(0)

    def wait_dwell(self, log=None):
        self.waited += 1


def test_clean_dwell_returns_true():
    oracle = _Oracle(_snapshot(), _snapshot(verified=True))
    assert sensor_priors.dwell_clean(oracle=oracle) is True
    assert oracle.waited == 1


def test_early_alert_returns_false():
    oracle = _Oracle(_snapshot(), _snapshot(alerts=["Defender detected beacon"], verified=True))
    assert sensor_priors.dwell_clean(oracle=oracle, sleep=lambda _s: None) is False


def test_unverified_telemetry_returns_none():
    oracle = _Oracle(_snapshot(verified=False), _snapshot(verified=False))
    assert sensor_priors.dwell_clean(oracle=oracle, sleep=lambda _s: None) is None
    broken = _Oracle(None, None)

    class _Raising:
        dwell_sec = 0.0

        def field_snapshot(self, log=None):
            raise RuntimeError("no edr")

        def wait_dwell(self, log=None):
            pass

    assert sensor_priors.dwell_clean(oracle=_Raising(), sleep=lambda _s: None) is None
    del broken


def test_field_snapshot_without_edr_is_none(monkeypatch, tmp_path):
    class _Broken:
        def __init__(self, **kwargs):
            raise RuntimeError("no active EDR configured")

    import modules.beacon_mutation.oracle as oracle_module

    monkeypatch.setattr(oracle_module, "LabOracle", _Broken)
    assert sensor_priors.field_snapshot(payload={}, target="10.0.0.5", sessions_dir=tmp_path) is None


def test_deploy_records_failure_on_early_alert(monkeypatch, tmp_path):
    from modules import lazy_handoff

    recorded: list[dict] = []
    monkeypatch.setattr(
        "modules.beacon_mutation.service.run_windows_mutation_fallback",
        lambda *args, **kwargs: True,
    )
    monkeypatch.setattr(sensor_priors, "preferred_recipes", lambda profile: [{"recipe_id": "lzmut-a", "tier": "clean"}])
    monkeypatch.setattr(sensor_priors, "field_snapshot", lambda **kwargs: _snapshot())
    monkeypatch.setattr(sensor_priors, "dwell_clean", lambda **kwargs: False)
    monkeypatch.setattr(
        sensor_priors,
        "record_field_observation",
        lambda **kwargs: recorded.append(kwargs) or {"kind": "field_observation"},
    )
    payload = {"loop_windows_mutation_fallback": True}
    ok = lazy_handoff._deploy_windows_beacon_mutation(
        payload,
        lambda _text: None,
        tmp_path,
        "192.168.56.10",
        "beacon_x",
    )
    assert ok is True
    assert recorded and recorded[0]["success"] is False
    assert "early alert" in recorded[0]["note"]


def test_deploy_defers_when_telemetry_missing(monkeypatch, tmp_path):
    from modules import lazy_handoff

    recorded: list[dict] = []
    monkeypatch.setattr(
        "modules.beacon_mutation.service.run_windows_mutation_fallback",
        lambda *args, **kwargs: True,
    )
    monkeypatch.setattr(sensor_priors, "preferred_recipes", lambda profile: [{"recipe_id": "lzmut-a", "tier": "clean"}])
    monkeypatch.setattr(sensor_priors, "field_snapshot", lambda **kwargs: None)
    monkeypatch.setattr(sensor_priors, "dwell_clean", lambda **kwargs: True)
    monkeypatch.setattr(
        sensor_priors,
        "record_field_observation",
        lambda **kwargs: recorded.append(kwargs) or {"kind": "field_observation"},
    )
    logs: list[str] = []
    ok = lazy_handoff._deploy_windows_beacon_mutation(
        {"loop_windows_mutation_fallback": True},
        logs.append,
        tmp_path,
        "192.168.56.10",
        "beacon_x",
    )
    assert ok is True
    assert recorded == []
    assert any("observation deferred" in line for line in logs)
