"""Unit tests for the campaign spine store."""

from __future__ import annotations

import pytest

from modules.campaign_store import CampaignStore, Offset, default_db_path


def _event(event_id: str, **overrides):
    row = {
        "id": event_id,
        "ts": 100.0,
        "source": "events.jsonl",
        "kind": "command",
        "host": "10.0.0.5",
        "task_id": "t0001",
        "phase": "recon",
        "title": "nmap",
        "command": "nmap -sT 10.0.0.5",
        "artifacts": ["sessions/scan_10.0.0.5.nmap"],
        "success": True,
    }
    row.update(overrides)
    return row


@pytest.fixture
def store(tmp_path):
    instance = CampaignStore(tmp_path / "campaign.db")
    instance.initialize()
    yield instance
    instance.close()


def test_default_db_path_honours_env(monkeypatch, tmp_path):
    monkeypatch.setenv("LAZYOWN_CAMPAIGN_DB", str(tmp_path / "x.db"))
    assert default_db_path() == tmp_path / "x.db"


def test_insert_events_is_idempotent(store):
    assert store.insert_events([_event("a"), _event("b")]) == 2
    assert store.insert_events([_event("a"), _event("c")]) == 1
    assert store.stats()["events"] == 3


def test_insert_events_rejects_identityless_rows(store):
    with pytest.raises(ValueError):
        store.insert_events([{"ts": 1.0, "source": "events.jsonl"}])
    with pytest.raises(ValueError):
        store.insert_events([{"id": "x", "ts": 1.0}])


def test_query_filters_order_and_types(store):
    store.insert_events(
        [
            _event("a", ts=10.0, host="10.0.0.5"),
            _event("b", ts=20.0, host="10.0.0.6", kind="exploit"),
            _event("c", ts=30.0, host="10.0.0.5", task_id="t0002"),
        ]
    )
    rows = store.query(filters={"host": "10.0.0.5"})
    assert [row["id"] for row in rows] == ["a", "c"]
    assert rows[0]["success"] is True
    assert rows[0]["artifacts"] == ["sessions/scan_10.0.0.5.nmap"]
    assert [row["id"] for row in store.query(from_ts=15.0, to_ts=25.0)] == ["b"]
    assert [row["id"] for row in store.query(after_seq=rows[0]["seq"])] == ["b", "c"]
    assert [row["id"] for row in store.query(limit=1)] == ["a"]


def test_query_rejects_unknown_filter_and_order(store):
    with pytest.raises(ValueError):
        store.query(filters={"source = 1; --": "x"})
    with pytest.raises(ValueError):
        store.query(order="ts; DROP TABLE campaign_events")


def test_offsets_roundtrip(store):
    assert store.get_offset("events.jsonl") is None
    store.set_offset(Offset("events.jsonl", size=42, mtime_ns=7, last_line=3, updated_at=9.0))
    stored = store.get_offset("events.jsonl")
    assert stored == Offset("events.jsonl", 42, 7, 3, 9.0)
    store.set_offset(Offset("events.jsonl", size=84, mtime_ns=8, last_line=6, updated_at=10.0))
    assert store.get_offset("events.jsonl").size == 84


def test_world_frames_are_deduped_and_parsed(store):
    frame = {"ts": 5.0, "ip": "10.0.0.5", "kind": "port_opened", "port": 22, "after": {"service": "ssh"}, "detected": 5.0}
    assert store.insert_world_frames([frame]) == 1
    assert store.insert_world_frames([frame]) == 0
    rows = store.world_frames(until_ts=6.0)
    assert rows[0]["ip"] == "10.0.0.5"
    assert rows[0]["after"] == {"service": "ssh"}
    assert store.world_frames(until_ts=4.0) == []


def test_artifacts_upsert(store):
    entry = {"path": "sessions/a.json", "kind": "scan", "sha256": "one", "fused": False}
    store.upsert_artifact(entry)
    store.upsert_artifact({**entry, "sha256": "two", "fused": True})
    rows = store.artifacts()
    assert len(rows) == 1
    assert rows[0]["sha256"] == "two"
    assert rows[0]["fused"] is True
    assert store.artifact("sessions/a.json")["fused"] is True
    assert store.artifact("sessions/missing.json") is None


def test_prune_removes_old_rows(store):
    store.insert_events([_event("old", ts=1.0), _event("new", ts=100.0)])
    store.insert_world_frames([{"ts": 1.0, "ip": "10.0.0.5", "kind": "host_new", "detected": 1.0}])
    removed = store.prune(50.0)
    assert removed == {"events": 1, "world_frames": 1}
    assert store.stats()["events"] == 1


def test_prune_days_uses_clock(tmp_path):
    instance = CampaignStore(tmp_path / "c.db", clock=lambda: 10 * 86400.0)
    instance.initialize()
    instance.insert_events([_event("old", ts=1.0), _event("new", ts=9 * 86400.0)])
    removed = instance.prune_days(2)
    assert removed["events"] == 1
    instance.close()


def test_read_only_missing_database_is_empty(tmp_path):
    instance = CampaignStore(tmp_path / "missing.db")
    assert instance.query() == []
    assert instance.stats()["events"] == 0
    assert instance.max_seq() == 0
    instance.close()
