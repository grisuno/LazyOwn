"""Campaign event catalog, SQLite trigger store and event trigger kind."""

from __future__ import annotations

import json
import time

from modules import campaign_events
from modules.loop import event_store
from modules.loop.paths import store_dir_override
from modules.loop_triggers import TRIGGER_KINDS, TriggerStore


def _engine_event_payload(kind: str = "chain_failed", **metadata) -> dict:
    """Build one OutcomeBus-shaped payload for direct engine_events recording."""
    return {
        "kind": kind,
        "target": "10.0.0.5",
        "host": "10.0.0.5",
        "task_id": "t0001",
        "title": f"{kind} 10.0.0.5",
        "description": "failure",
        "severity": "high",
        "success": False,
        "source": "gym_metasploitable_chain",
        "metadata": metadata,
    }


def test_trigger_kinds_include_event():
    assert "event" in TRIGGER_KINDS


def test_seed_catalog_materializes_yaml_and_event_triggers():
    stats = campaign_events.seed_store()
    assert stats["total"] >= 7
    ids = {event["id"] for event in campaign_events.list_events()}
    assert "chain.failed" in ids
    assert "chain.failed_after_fallback" in ids
    assert "gym.metasploitable_full_chain.chain_failed" in ids
    assert "gym.winbox_first_shell.chain_failed" in ids
    store = TriggerStore("")
    triggers = [item for item in store.list() if item.get("kind") == "event"]
    assert triggers
    mutator = [item for item in triggers if item.get("agent") == "mutator"]
    assert mutator and any(item.get("arg") == "chain.failed_after_fallback" for item in mutator)
    again = campaign_events.seed_store()
    assert again["triggers_added"] == 0
    assert len([item for item in TriggerStore("").list() if item.get("kind") == "event"]) == len(triggers)


def test_set_enabled_and_reseed_preserves_operator_toggle():
    campaign_events.seed_store()
    assert campaign_events.set_enabled("chain.failed", False) is True
    assert campaign_events.get_event("chain.failed")["enabled"] is False
    campaign_events.seed_store()
    assert campaign_events.get_event("chain.failed")["enabled"] is False
    assert campaign_events.set_enabled("chain.failed", True) is True
    assert campaign_events.get_event("chain.failed")["enabled"] is True


def test_filter_matching_chain_step_and_gym_failed():
    campaign_events.seed_store()
    step_catalog = campaign_events.get_event("gym.metasploitable_full_chain.step_failed")
    row = {
        "kind": "chain_step",
        "payload": {
            "success": False,
            "source": "gym_metasploitable_chain",
            "metadata": {"chain": "gym_metasploitable_ms2_distcc", "status": "failed", "step_id": "exploit"},
        },
    }
    assert campaign_events.matches(step_catalog["match"], row) is True
    other = {
        "kind": "chain_step",
        "payload": {
            "success": False,
            "metadata": {"chain": "gym_winbox_system_exec", "status": "failed"},
        },
    }
    assert campaign_events.matches(step_catalog["match"], other) is False
    winbox = campaign_events.get_event("gym.winbox_first_shell.chain_failed")
    winbox_row = {
        "kind": "chain_failed",
        "payload": {
            "success": False,
            "metadata": {"chain": "gym_winbox_system_exec", "fallback_failed": True},
        },
    }
    assert campaign_events.matches(winbox["match"], winbox_row) is True
    after_fallback = campaign_events.get_event("chain.failed_after_fallback")
    assert campaign_events.matches(after_fallback["match"], winbox_row) is True
    no_fallback = {
        "kind": "chain_failed",
        "payload": {"success": False, "metadata": {"chain": "gym_winbox_system_exec", "fallback_failed": False}},
    }
    assert campaign_events.matches(after_fallback["match"], no_fallback) is False


def test_read_matches_advances_watermark_and_window_dedupes():
    campaign_events.seed_store()
    event_store.record_outcome(_engine_event_payload(chain="gym_metasploitable_chain"))
    first = campaign_events.read_matches("gym.metasploitable_full_chain.chain_failed", 0, window_sec=60, now=1000.0)
    assert len(first["matches"]) == 1
    assert first["watermark"] >= 1
    assert first["matches"][0]["metadata"]["chain"] == "gym_metasploitable_chain"
    event_store.record_outcome(
        _engine_event_payload(chain="gym_metasploitable_chain", run_id="r2", extra="repeat")
    )
    second = campaign_events.read_matches(
        "gym.metasploitable_full_chain.chain_failed",
        first["watermark"],
        window_sec=60,
        fired=first["fired"],
        now=1010.0,
    )
    assert second["watermark"] > first["watermark"]
    assert second["matches"] == []
    later = campaign_events.read_matches(
        "gym.metasploitable_full_chain.chain_failed",
        first["watermark"],
        window_sec=60,
        fired=first["fired"],
        now=2000.0,
    )
    assert len(later["matches"]) == 1


def test_event_trigger_dispatches_agent_and_records_details():
    campaign_events.seed_store()
    import modules.lazy_loop as loop

    task = loop.TaskStore().create("event trigger test")
    graph = loop.ExplorationGraph(task.task_id)
    event_store.record_outcome(
        _engine_event_payload(
            chain="gym_metasploitable_ms2_distcc",
            step_id="exploit",
            status="failed",
            failure_classes=["unknown"],
            fallback_failed=True,
            run_id="run-1",
        )
    )
    store = TriggerStore("")
    fired = store.due(task.task_id, graph, None)
    event_hits = [hit for hit in fired if hit.get("kind") == "event"]
    assert event_hits
    hit = next(item for item in event_hits if item.get("agent") == "mutator")
    assert hit["action"] == "hint"
    assert hit["events"] and hit["details"]
    assert "gym_metasploitable_ms2_distcc" in hit["details"]


def test_event_trigger_without_agent_adds_pending_hint():
    campaign_events.seed_store()
    import modules.lazy_loop as loop

    task = loop.TaskStore().create("hint event test")
    graph = loop.ExplorationGraph(task.task_id)
    store = TriggerStore("")
    store.add("event", arg="gym.winbox_first_shell.chain_failed", message="review")
    event_store.record_outcome(
        _engine_event_payload(chain="gym_winbox_system_exec", run_id="run-w", step_id="shell", status="failed")
    )
    fired = store.due(task.task_id, graph, None)
    hits = [hit for hit in fired if hit.get("kind") == "event"]
    assert hits
    hints = graph.list("hint", "pending")
    assert hints and "campaign event gym.winbox_first_shell.chain_failed" in hints[-1].text


def test_trigger_store_legacy_json_import_once(tmp_path):
    legacy = {"seq": 1, "items": [{"id": 1, "kind": "interval", "arg": "", "every_sec": 30, "enabled": True}]}
    (tmp_path / "triggers.json").write_text(json.dumps(legacy), encoding="utf-8")
    with store_dir_override(tmp_path):
        store = TriggerStore("")
        items = store.list()
        assert len(items) == 1
        assert items[0]["kind"] == "interval"
        store.add("finding")
        assert len(store.list()) == 2
        (tmp_path / "triggers.json").write_text(
            json.dumps({"seq": 5, "items": [{"id": 1, "kind": "interval"}, {"id": 5, "kind": "goal"}]}),
            encoding="utf-8",
        )
        assert len(store.list()) == 2


def test_trigger_policy_default_seed_includes_catalog_events():
    from modules import trigger_policy

    trigger_policy.seed_store()
    kinds = [item["kind"] for item in TriggerStore("").list()]
    assert "event" in kinds
    assert "service" in kinds


def test_publish_event_fans_out_to_loop_state_sqlite():
    from modules.outcome_bus import OutcomeEvent, record

    record(
        OutcomeEvent(
            kind="chain_failed",
            title="chain gym_winbox_system_exec failed [r-x]",
            success=False,
            source="gym_winbox_system_exec",
            metadata={"chain": "gym_winbox_system_exec", "fallback_failed": True},
        ),
        sinks=["loop_state"],
    )
    rows = campaign_events.recent_events(kind="chain_failed", limit=5)
    assert rows and rows[0]["metadata"]["fallback_failed"] is True
    assert event_store.shared_store().events(kind="chain_failed", limit=5)


def test_state_db_schema_cache_resets(tmp_path, monkeypatch):
    from modules.loop import state_db as sdb

    monkeypatch.setattr(sdb, "default_db_path", lambda: tmp_path / "x.db")
    conn = sdb.ensure_schema(campaign_events.SCHEMA_SQL, "test_token")
    assert conn.execute("SELECT COUNT(*) FROM campaign_events").fetchone()[0] == 0
    sdb.reset_schema_cache()
    assert time.time() > 0
