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
    frame = {
        "ts": 5.0,
        "ip": "10.0.0.5",
        "kind": "port_opened",
        "port": 22,
        "after": {"service": "ssh"},
        "detected": 5.0,
    }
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


def test_query_tail_returns_newest_rows_in_order(store):
    store.insert_events([_event("a", ts=1.0), _event("b", ts=2.0), _event("c", ts=3.0)])
    assert [row["id"] for row in store.query(limit=2, newest_first=True)] == ["b", "c"]
    assert [row["id"] for row in store.query(limit=2)] == ["a", "b"]


def test_schema_migrates_v1_database(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE campaign_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL UNIQUE,
            ts REAL NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            intent_id TEXT NOT NULL DEFAULT '',
            worker TEXT NOT NULL DEFAULT '',
            host TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT '',
            phase TEXT NOT NULL DEFAULT '',
            mitre_id TEXT NOT NULL DEFAULT '',
            cve TEXT NOT NULL DEFAULT '',
            severity TEXT NOT NULL DEFAULT '',
            confidence REAL NOT NULL DEFAULT 0,
            success INTEGER NOT NULL DEFAULT 0,
            guard TEXT NOT NULL DEFAULT '',
            detection_prob REAL NOT NULL DEFAULT 0,
            title TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            command TEXT NOT NULL DEFAULT '',
            output_ref TEXT NOT NULL DEFAULT '',
            artifacts TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT '',
            line_offset INTEGER NOT NULL DEFAULT 0,
            provenance TEXT NOT NULL DEFAULT 'campaign',
            trust TEXT NOT NULL DEFAULT 'untrusted'
        );
        PRAGMA user_version=1;
        """
    )
    conn.execute("INSERT INTO campaign_events (id, ts, source) VALUES ('old', 1.0, 'events.jsonl')")
    conn.commit()
    conn.close()

    instance = CampaignStore(path)
    instance.initialize()
    rows = instance.query()
    assert rows[0]["id"] == "old"
    assert rows[0]["metadata"] == {}
    instance.insert_events([_event("new", metadata={"chosen": "bloodhound"})])
    assert instance.query()[-1]["metadata"] == {"chosen": "bloodhound"}
    instance.close()
