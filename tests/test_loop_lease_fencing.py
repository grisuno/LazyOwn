"""Lease fencing tokens prevent stale workers from settling new claims."""

from __future__ import annotations

import time

from modules.loop.leases import LeaseStore


def test_reclaim_increments_token_and_stale_worker_is_fenced(tmp_path) -> None:
    store = LeaseStore(db_path=str(tmp_path / "leases.db"))
    old = store.try_claim("t1", 7, "old-worker", ttl_sec=0.0)
    assert old is not None and old.token == 1
    time.sleep(0.01)
    new = store.try_claim("t1", 7, "new-worker", ttl_sec=60)
    assert new is not None and new.token == 2
    assert store.heartbeat("t1", 7, ttl_sec=60, token=old.token) is False
    assert store.settle("t1", 7, token=old.token) is False
    assert store.release("t1", 7, token=old.token) is False
    assert store.heartbeat("t1", 7, ttl_sec=60, token=new.token) is True
    assert store.settle("t1", 7, token=new.token) is True


def test_tokenless_calls_keep_legacy_behavior(tmp_path) -> None:
    store = LeaseStore(db_path=str(tmp_path / "leases.db"))
    lease = store.try_claim("t1", 3, "worker")
    assert lease is not None and lease.token == 1
    assert store.heartbeat("t1", 3) is True
    assert store.settle("t1", 3) is True


def test_existing_database_migrates_token_column(tmp_path) -> None:
    import sqlite3

    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE loop_leases (
            task_id TEXT NOT NULL,
            node_id INTEGER NOT NULL,
            worker TEXT NOT NULL DEFAULT '',
            created REAL NOT NULL,
            expires_at REAL NOT NULL,
            settled INTEGER NOT NULL DEFAULT 0,
            settled_at REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (task_id, node_id)
        );
        """
    )
    conn.commit()
    conn.close()
    store = LeaseStore(db_path=str(db))
    lease = store.try_claim("t1", 7, "worker")
    assert lease is not None and lease.token == 1
    assert store.settle("t1", 7, token=lease.token) is True
