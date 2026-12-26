"""BDD for beacon handoff liveness against fresh C2 poll state.

When a connected beacon keeps polling the C2 after its last command result,
a handoff must treat it as live even if the latest result record is older
than ``BEACON_LIVENESS_S``. The second run in the regression checked the
result timestamp instead of C2 connected membership and refused to start
``beacon_loop``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def test_connected_polling_beacon_refreshes_liveness_despite_old_result(tmp_path, monkeypatch):
    from modules import beacon_history, bof_delivery, lazy_handoff

    cid = "beacon_192_168_56_10_7c426d98b454"
    target = "192.168.56.10"
    old = (datetime.now(UTC) - timedelta(seconds=300)).isoformat()
    monkeypatch.setattr("core.config.load_payload", lambda: {"beacon_client_id": cid})
    monkeypatch.setattr(
        beacon_history,
        "read_records",
        lambda *a, **k: [{"client": cid, "ips": f"{target}, 10.0.2.15", "timestamp": old}],
    )
    monkeypatch.setattr(bof_delivery, "connected_clients", lambda *a, **k: {cid})

    found, stamp = lazy_handoff._beacon_checkin(target, tmp_path, {"beacon_client_id": cid}, cid)
    assert found == cid
    assert lazy_handoff._checkin_is_live(stamp)
    assert lazy_handoff._live_beacon_client(target, tmp_path, cid) == cid
    assert lazy_handoff._beacon_is_live(target, tmp_path, cid) is True


def test_connected_beacon_without_result_record_matches_target(tmp_path, monkeypatch):
    from modules import bof_delivery, lazy_handoff

    cid = "beacon_192_168_122_59_7394fda8caaf"
    monkeypatch.setattr("core.config.load_payload", lambda: {"beacon_client_id": "lazyown_auto"})
    monkeypatch.setattr(bof_delivery, "connected_clients", lambda *a, **k: {cid, "beacon_10_0_0_9_other"})
    found, stamp = lazy_handoff._beacon_checkin("192.168.122.59", tmp_path, {}, "beacon_192_168_122_59_new")
    assert found == cid
    assert lazy_handoff._checkin_is_live(stamp)
    assert lazy_handoff._live_beacon_client("192.168.122.59", tmp_path, "") == cid


def test_disconnected_recent_result_does_not_count_as_live(tmp_path, monkeypatch):
    from modules import beacon_history, bof_delivery, lazy_handoff

    cid = "beacon_192_168_56_10_dead"
    target = "192.168.56.10"
    recent = (datetime.now(UTC) - timedelta(seconds=100)).isoformat()
    monkeypatch.setattr("core.config.load_payload", lambda: {"beacon_client_id": cid})
    monkeypatch.setattr(
        beacon_history,
        "read_records",
        lambda *a, **k: [{"client": cid, "ips": f"{target}, 10.0.2.15", "timestamp": recent}],
    )
    monkeypatch.setattr(bof_delivery, "connected_clients", lambda *a, **k: set())
    found, stamp = lazy_handoff._beacon_checkin(target, tmp_path, {"beacon_client_id": cid}, cid)
    assert found == cid
    assert lazy_handoff._checkin_is_live(stamp) is False
    assert lazy_handoff._live_beacon_client(target, tmp_path, cid) == ""
    assert lazy_handoff._beacon_is_live(target, tmp_path, cid) is False


def test_dead_stale_record_does_not_skip_beacon_exe_fallback(tmp_path, monkeypatch):
    from modules import lazy_handoff

    old = (datetime.now(UTC) - timedelta(seconds=100)).isoformat()
    calls: list[str] = []

    def fail(name):
        def _deploy(*args, **kwargs):
            calls.append(name)
            return False

        return _deploy

    def beacon_exe(*args, **kwargs):
        calls.append("beacon.exe")
        return True

    monkeypatch.setattr("core.config.load_payload", lambda: {"beacon_client_id": "beacon_dead"})
    monkeypatch.setattr(lazy_handoff, "_handoff_client_id", lambda target: "beacon_dead")
    monkeypatch.setattr(lazy_handoff, "_beacon_checkin", lambda *a, **k: ("beacon_dead", old))
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_agent", fail("agent_beacon"))
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_loader", fail("compressloader"))
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_cve22077", fail("CVE"))
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_only", beacon_exe)
    monkeypatch.setattr(lazy_handoff, "_wait_for_beacon_client", lambda *a, **k: "")
    result = lazy_handoff._deliver_windows_beacon({}, lambda line: None, tmp_path, "192.168.56.10", 1.0)
    assert result == ""
    assert calls[-1] == "beacon.exe"
    assert calls == ["agent_beacon", "compressloader", "CVE", "beacon.exe"]


def test_compressloader_wait_covers_slow_first_checkin():
    from modules import lazy_handoff

    assert lazy_handoff._COMPRESSLOADER_CHECKIN_WAIT_S >= 420.0


def test_handoff_requires_live_beacon_but_uses_connected_poll_state(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from modules import beacon_loop, lazy_handoff

    monkeypatch.setattr(lazy_handoff, "_target_os_is_windows", lambda *a, **k: True)
    monkeypatch.setattr(lazy_handoff, "_handoff_credentials", lambda payload: ("Administrator", "pw"))
    monkeypatch.setattr(lazy_handoff, "_ensure_c2_for_handoff", lambda payload, log: True)
    monkeypatch.setattr(lazy_handoff, "_deliver_windows_beacon", lambda *a, **k: "beacon_dead")
    monkeypatch.setattr(lazy_handoff, "_beacon_is_live", lambda *a, **k: False)
    monkeypatch.setattr(lazy_handoff, "_mark_status", lambda *a, **k: None)
    monkeypatch.setattr("core.config.load_payload", lambda *a, **k: {"lhost": "10.0.0.1"})
    calls: list[str] = []
    report = SimpleNamespace(verdict="success", commands_queued=["whoami"])
    monkeypatch.setattr(beacon_loop, "run_beacon_loop", lambda *a, **k: calls.append(a[0].client_id) or report)
    monkeypatch.setattr(beacon_loop, "write_report", lambda *a, **k: None)
    log: list[str] = []
    lazy_handoff._handoff_worker("10.0.0.5", "test", log.append, tmp_path, wait_s=1, rounds=1)
    assert calls == []
    assert any("not live in the C2" in line for line in log)


def test_new_handoff_expectation_ignores_old_live_beacon(tmp_path, monkeypatch):
    from modules import beacon_history, bof_delivery, lazy_handoff

    old = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    monkeypatch.setattr(bof_delivery, "connected_clients", lambda *a, **k: {"beacon_old"})
    monkeypatch.setattr(
        beacon_history,
        "read_records",
        lambda cid, *a, **k: [{"client": cid, "ips": "192.168.122.59", "timestamp": old}] if cid == "beacon_old" else [],
    )
    found, stamp = lazy_handoff._expected_beacon_checkin("192.168.122.59", tmp_path, {}, "beacon_new")
    assert (found, stamp) == ("", "")
    assert lazy_handoff._expected_beacon_live("192.168.122.59", tmp_path, {}, "beacon_new") == ""
    assert lazy_handoff._expected_beacon_live("192.168.122.59", tmp_path, {}, "beacon_old") == "beacon_old"
