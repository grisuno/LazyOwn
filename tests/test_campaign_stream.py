"""Unit tests for the campaign SSE stream and tailer."""

from __future__ import annotations

import threading

from modules.campaign_ledger import SyncResult
from modules.campaign_store import CampaignStore
from modules.campaign_stream import CampaignTailer, event_frames, reset_tailer, shared_tailer, sse_frame


class _FakeLedger:
    def __init__(self) -> None:
        self.calls = 0
        self.done = threading.Event()

    def sync(self) -> SyncResult:
        self.calls += 1
        self.done.set()
        return SyncResult(events_inserted=1, sources_scanned=1)


def _store(tmp_path):
    store = CampaignStore(tmp_path / "campaign.db")
    store.initialize()
    store.insert_events(
        [
            {"id": "a", "ts": 1.0, "source": "events.jsonl", "kind": "command", "host": "10.0.0.5"},
            {"id": "b", "ts": 2.0, "source": "events.jsonl", "kind": "exploit", "host": "10.0.0.6"},
        ]
    )
    return store


def test_sse_frame_allowlists_event_name():
    frame = sse_frame("evil\ninjection", {"x": 1}, seq=7)
    assert frame.startswith("id: 7\nevent: event\ndata: ")
    assert frame.endswith("\n\n")
    assert "evil" not in frame.splitlines()[1]


def test_event_frames_replays_then_stops(tmp_path):
    store = _store(tmp_path)
    frames = list(event_frames(store=store, live=False, deadline_sec=2.0))
    assert [name for name, _ in frames] == ["event", "event"]
    assert [payload["id"] for _, payload in frames] == ["a", "b"]
    store.close()


def test_event_frames_resumes_after_seq_and_filters(tmp_path):
    store = _store(tmp_path)
    first = store.query(limit=1)[0]
    frames = list(event_frames(store=store, since=first["seq"], live=False, deadline_sec=2.0))
    assert [payload["id"] for _, payload in frames] == ["b"]
    filtered = list(event_frames(store=store, filters={"host": "10.0.0.5"}, live=False, deadline_sec=2.0))
    assert [payload["id"] for _, payload in filtered] == ["a"]
    store.close()


def test_event_frames_emits_heartbeats_until_deadline(tmp_path):
    store = _store(tmp_path)
    store.prune(100.0)
    now = [0.0]

    def clock() -> float:
        return now[0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    frames = list(
        event_frames(
            store=store,
            live=True,
            interval=0.2,
            deadline_sec=1.0,
            clock=clock,
            sleep=sleep,
        )
    )
    assert frames
    assert all(name == "heartbeat" for name, _ in frames)
    assert now[0] >= 1.0
    store.close()


def test_tailer_runs_once_and_stops():
    ledger = _FakeLedger()
    tailer = CampaignTailer(ledger, interval=0.01)
    assert tailer.start() is True
    assert tailer.start() is False
    assert ledger.done.wait(2.0)
    assert tailer.stop() is True
    assert tailer.is_running() is False
    stats = tailer.stats()
    assert stats["passes"] >= 1
    assert stats["events_inserted"] == 1
    assert stats["last_error"] == ""


def test_shared_tailer_is_a_singleton(tmp_path):
    store = CampaignStore(tmp_path / "campaign.db")
    store.initialize()
    reset_tailer()
    try:
        first = shared_tailer(store=store, sessions_dir=tmp_path)
        second = shared_tailer(store=store, sessions_dir=tmp_path)
        assert first is second
    finally:
        reset_tailer()
        store.close()
