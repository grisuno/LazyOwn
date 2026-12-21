"""Lease fencing tokens prevent stale workers from settling new claims."""

from __future__ import annotations

from modules.loop.leases import LeaseStore


def test_reclaim_increments_token_and_stale_worker_is_fenced(tmp_path) -> None:
    now = [1000.0]
    store = LeaseStore(db_path=str(tmp_path / "leases.db"), clock=lambda: now[0])
    old = store.try_claim("t1", 7, "old-worker", ttl_sec=1.0)
    assert old is not None and old.token == 1
    now[0] += 2.0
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


def test_release_and_sweep_keep_tokens_monotonic(tmp_path) -> None:
    store = LeaseStore(db_path=str(tmp_path / "leases.db"))
    first = store.try_claim("t1", 7, "w1", ttl_sec=60)
    assert first is not None and first.token == 1
    assert store.release("t1", 7, token=first.token) is True
    second = store.try_claim("t1", 7, "w2", ttl_sec=0.0)
    assert second is not None and second.token == 2
    store.sweep(now=store._now() + 1)
    third = store.try_claim("t1", 7, "w3", ttl_sec=60)
    assert third is not None and third.token == 3
    assert store.heartbeat("t1", 7, token=first.token) is False
    assert store.settle("t1", 7, token=second.token) is False
    assert store.settle("t1", 7, token=third.token) is True


def test_injected_clock_controls_lease_expiry(tmp_path) -> None:
    now = [1000.0]
    store = LeaseStore(db_path=str(tmp_path / "leases.db"), clock=lambda: now[0])
    first = store.try_claim("t1", 7, "w1", ttl_sec=10)
    assert first is not None and first.token == 1
    assert store.try_claim("t1", 7, "w2", ttl_sec=10) is None
    now[0] += 11
    second = store.try_claim("t1", 7, "w2", ttl_sec=10)
    assert second is not None and second.token == 2


def test_tokenless_calls_are_deprecated_but_fenced_when_token_supplied(tmp_path) -> None:
    store = LeaseStore(db_path=str(tmp_path / "leases.db"))
    lease = store.try_claim("t1", 3, "worker")
    assert lease is not None and lease.token == 1
    assert store.heartbeat("t1", 3, token=lease.token) is True
    assert store.heartbeat("t1", 3, token=lease.token - 1) is False


def test_graph_persists_token_and_rejects_stale_transition(tmp_path, monkeypatch) -> None:
    import modules.lazy_loop as loop
    from modules.loop import paths as loop_paths
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path / "lazy")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop.db")
    graph = loop.ExplorationGraph("task-token")
    node = graph.add_node("intent", "collect", priority=1)
    assert graph.compare_and_claim(node.node_id) is True
    claimed = graph.get(node.node_id)
    assert claimed is not None and claimed.meta.get("lease_token") == 1
    stale = graph.get(node.node_id)
    assert stale is not None
    stale.meta["lease_token"] = 0
    graph.reload()
    assert graph.get(node.node_id).meta.get("lease_token") == 1
