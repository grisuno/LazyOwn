"""Tests for content-addressed traffic blobs."""

from __future__ import annotations

import time

import pytest

from modules.traffic import blob_store
from modules.traffic_recorder import TrafficRecorder


def test_small_body_stays_inline(tmp_path):
    store = blob_store.BlobStore(tmp_path)
    ref = store.put(b"hello")
    assert ref["size"] == 5
    assert "inline" in ref
    assert store.get(ref) == b"hello"
    assert not list(tmp_path.rglob("*.bin"))


def test_large_body_spills_and_round_trips(tmp_path):
    store = blob_store.BlobStore(tmp_path)
    body = b"x" * (blob_store.INLINE_LIMIT + 10)
    ref = store.put(body)
    assert "path" in ref
    assert (tmp_path / ref["path"]).exists()
    assert store.get(ref) == body


def test_tampered_body_fails_closed(tmp_path):
    store = blob_store.BlobStore(tmp_path)
    ref = store.put(b"y" * (blob_store.INLINE_LIMIT + 10))
    path = tmp_path / ref["path"]
    path.write_bytes(b"z" * ref["size"])
    with pytest.raises(blob_store.BlobIntegrityError):
        store.get(ref)


def test_preview_is_bounded(tmp_path):
    store = blob_store.BlobStore(tmp_path)
    ref = store.put("abcdef" * 10)
    assert store.preview(ref, 3) == "abc"


def test_delete_spilled_body(tmp_path):
    store = blob_store.BlobStore(tmp_path)
    body = b"q" * (blob_store.INLINE_LIMIT + 1)
    ref = store.put(body)
    assert store.delete(ref["sha256"]) is True
    assert not (tmp_path / ref["path"]).exists()


def _age_exchange(recorder: TrafficRecorder, exchange_id: str, ts: int) -> None:
    with recorder._connect() as conn:
        conn.execute("UPDATE exchanges SET ts=? WHERE id=?", (int(ts), exchange_id))


def test_gc_keeps_blob_shared_by_remaining_exchange(tmp_path):
    body = b"z" * (blob_store.INLINE_LIMIT + 4096)
    recorder = TrafficRecorder(tmp_path / "traffic")
    old = recorder.record("GET", "http://a.example/1", 200, b"", body)
    live = recorder.record("GET", "http://b.example/2", 200, b"", body)
    ref = recorder.get_body(old.exchange_id)["resp_ref"]
    blob_path = recorder.blobs.root / ref["path"]
    assert blob_path.exists()

    _age_exchange(recorder, old.exchange_id, 1)
    _age_exchange(recorder, live.exchange_id, int(time.time()))

    summary = recorder.gc(older_than_sec=10)
    assert summary["removed"] == 1
    assert summary["blobs_removed"] == 0
    assert blob_path.exists()
    assert recorder.get_body(live.exchange_id)["resp_body"] == body.decode()


def test_gc_removes_blob_once_last_reference_is_gone(tmp_path):
    body = b"w" * (blob_store.INLINE_LIMIT + 4096)
    recorder = TrafficRecorder(tmp_path / "traffic")
    exchange = recorder.record("GET", "http://a.example/1", 200, b"", body)
    ref = recorder.get_body(exchange.exchange_id)["resp_ref"]
    blob_path = recorder.blobs.root / ref["path"]
    assert blob_path.exists()

    _age_exchange(recorder, exchange.exchange_id, 1)

    summary = recorder.gc(older_than_sec=10)
    assert summary["removed"] == 1
    assert summary["blobs_removed"] == 1
    assert not blob_path.exists()
