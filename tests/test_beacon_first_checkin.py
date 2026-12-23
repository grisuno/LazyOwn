"""First-checkin is exactly-once per process and prune-independent."""

from __future__ import annotations

from types import SimpleNamespace


class _Store:
    def __init__(self, records: list[dict] | None = None) -> None:
        self.records = list(records or [])

    def read_records(self, client_id: str, limit: int | None = None):
        rows = list(self.records)
        return rows[-limit:] if limit else rows


def _runtime(records: list[dict] | None = None):
    return SimpleNamespace(store=_Store(records), config=SimpleNamespace())


def _stub_world(monkeypatch):
    calls: list[tuple[str, tuple]] = []
    import modules.killchain as killchain
    import modules.world_model as world_model

    fake_wm = SimpleNamespace(
        advance_host=lambda *args: calls.append(("advance", args)),
        add_note=lambda *args: calls.append(("note", args)),
    )
    monkeypatch.setattr(world_model, "get_world_model", lambda: fake_wm)
    monkeypatch.setattr(
        killchain.KillChain,
        "advance_phase",
        classmethod(lambda cls, *args, **kwargs: calls.append(("phase", args))),
    )
    return calls


def test_first_checkin_runs_once_per_process(monkeypatch):
    from lazyc2.beacons import service

    monkeypatch.setattr(service, "_FIRST_CHECKIN", set())
    calls = _stub_world(monkeypatch)
    rt = _runtime([{"ips": "10.0.0.5"}])

    service.first_checkin(rt, "beacon-1")
    service.first_checkin(rt, "beacon-1")

    assert len([call for call in calls if call[0] == "advance"]) == 1


def test_prune_then_recheckin_does_not_repeat_side_effects(monkeypatch):
    from lazyc2.beacons import service

    monkeypatch.setattr(service, "_FIRST_CHECKIN", set())
    monkeypatch.setattr(service, "_LAST_SEEN", {})
    calls = _stub_world(monkeypatch)
    rt = _runtime([{"ips": "10.0.0.5"}])

    service.first_checkin(rt, "beacon-1")
    connected = {"beacon-1"}
    results = {"beacon-1": {}}
    with service._LAST_SEEN_LOCK:
        service._LAST_SEEN["beacon-1"] = 0.0
    service.prune_stale(connected, results, ttl_sec=1)
    service.first_checkin(rt, "beacon-1")

    assert len([call for call in calls if call[0] == "advance"]) == 1


def test_mark_beacon_connected_is_once(monkeypatch):
    from lazyc2.beacons import service

    monkeypatch.setattr(service, "_CONNECTED_SEEN", set())
    assert service.mark_beacon_connected("beacon-9") is True
    assert service.mark_beacon_connected("beacon-9") is False


def test_register_poll_marks_liveness_and_first_checkin_once(monkeypatch):
    from lazyc2.beacons import service

    monkeypatch.setattr(service, "_FIRST_CHECKIN", set())
    monkeypatch.setattr(service, "_LAST_SEEN", {})
    calls = _stub_world(monkeypatch)
    rt = _runtime([{"ips": "10.0.0.5"}])
    rt.connected_clients = set()
    rt.results = {}

    assert service.register_poll(rt, "beacon-1") is True
    assert service.register_poll(rt, "beacon-1") is False

    assert "beacon-1" in rt.connected_clients
    assert len([call for call in calls if call[0] == "advance"]) == 1
