"""Swarm SQLite claims: family dedupe, leases, heartbeat and reaper requeue."""

from __future__ import annotations

from modules import lazy_ledger
from modules.loop.swarm import SwarmClaimStore, family_for


def test_family_dedupe_uses_ledger_key_before_claim():
    store = SwarmClaimStore("t1", clock=lambda: 1000.0)
    command = "lazynmap 10.0.0.5"
    family = family_for(command, "10.0.0.5")
    assert family == lazy_ledger.key_from_command(command, "10.0.0.5")
    first = store.claim_next(
        [
            {"intent_id": "i1", "command": command, "target": "10.0.0.5"},
            {"intent_id": "i2", "command": command, "target": "10.0.0.5"},
        ],
        worker="scout-1",
        role="scout",
        now=1000.0,
    )
    assert first is not None and first["intent_id"] == "i1"
    assert first["family"] == family
    second = store.claim_next(
        [{"intent_id": "i2", "command": command, "target": "10.0.0.5"}],
        worker="scout-2",
        role="scout",
        now=1001.0,
    )
    assert second is None
    other_target = store.claim_next(
        [{"intent_id": "i3", "command": command, "target": "10.0.0.6"}], worker="scout-2", now=1001.0
    )
    assert other_target is not None and other_target["intent_id"] == "i3"
    other_family = store.claim_next(
        [{"intent_id": "i4", "command": "curl http://10.0.0.5", "target": "10.0.0.5"}], worker="scout-2", now=1001.0
    )
    assert other_family is not None and other_family["intent_id"] == "i4"
    assert other_family["family"] != family


def test_heartbeat_extends_and_dead_worker_is_requeued():
    now = {"ts": 2000.0}
    store = SwarmClaimStore("t1", clock=lambda: now["ts"])
    claimed = store.claim("i1", worker="w1", family="fam", target="10.0.0.5", ttl_sec=10.0, now=2000.0)
    assert claimed is not None
    assert claimed["lease_until"] == 2010.0
    assert store.heartbeat("i1", worker="w1", ttl_sec=10.0, now=2005.0) is True
    assert store.active(now=2006.0)[0]["lease_until"] == 2015.0
    assert store.heartbeat("i1", worker="w2", ttl_sec=10.0, now=2006.0) is False
    expired = store.reap(now=2016.0)
    assert [row["intent_id"] for row in expired] == ["i1"]
    assert store.active(now=2016.0) == []
    reclaimed = store.claim("i1", worker="w2", family="fam", target="10.0.0.5", ttl_sec=10.0, now=2016.0)
    assert reclaimed is not None and reclaimed["worker"] == "w2"


def test_expired_claim_is_taken_over_without_explicit_reap():
    store = SwarmClaimStore("t1")
    assert store.claim("i1", worker="w1", family="f", target="h", ttl_sec=5.0, now=100.0) is not None
    assert store.claim("i1", worker="w2", family="f", target="h", ttl_sec=5.0, now=104.0) is None
    takeover = store.claim("i1", worker="w2", family="f", target="h", ttl_sec=5.0, now=106.0)
    assert takeover is not None and takeover["worker"] == "w2"


def test_claim_same_intent_by_same_worker_renews_and_task_scope_isolated():
    store = SwarmClaimStore("t1")
    assert store.claim("i1", worker="w1", family="f", target="h", ttl_sec=5.0, now=100.0) is not None
    renewed = store.claim("i1", worker="w1", family="f", target="h", ttl_sec=5.0, now=103.0)
    assert renewed is not None and renewed["lease_until"] == 108.0
    assert store.claim("i2", worker="w1", task_id="t2", family="f", target="h", now=103.0) is not None
    assert len(store.active(now=103.0)) == 1
    assert len(store.active(now=103.0, task_id="t2")) == 1
    assert store.release("i1", worker="w2") is False
    assert store.release("i1", worker="w1") is True
    assert store.active(now=103.0) == []
    assert store.summary(now=103.0)["claims"] == 0


def test_default_swarm_is_disabled():
    from modules.loop import swarm

    assert swarm.enabled({}) is False
    assert swarm.enabled({"orchestrator": {"swarm": {"enabled": True}}}) is True
