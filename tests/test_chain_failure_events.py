"""Chain failure events, fallback-failed metadata and gym event matching."""

from __future__ import annotations

import pytest

from modules.chain_registry import Chain, ChainStep
from modules.chain_runner import ChainRunner


def _capture(monkeypatch) -> list[tuple[dict, list[str]]]:
    """Replace the OutcomeBus record path with a capture list."""
    captured: list[tuple[dict, list[str]]] = []

    def fake_record(event, sinks=None):
        captured.append((event.to_dict(), list(sinks or [])))
        return {}

    import modules.outcome_bus as outcome_bus_module

    monkeypatch.setattr(outcome_bus_module, "record", fake_record, raising=False)
    return captured


def _fail_denied(command: str) -> str:
    """Executor that fails with a permission-classified error."""
    raise RuntimeError("access denied")


def _fail_plain(command: str) -> str:
    """Executor that fails with an unclassified error."""
    raise RuntimeError("boom")


def test_failed_step_reaches_sqlite_sink_and_chain_failed_publishes(monkeypatch):
    captured = _capture(monkeypatch)
    chain = Chain(name="demo_fail", steps=[ChainStep(id="a", run="a"), ChainStep(id="b", run="b")])
    result = ChainRunner(
        chain,
        tokens={"task_id": "t0001", "target": "10.0.0.5"},
        executor=_fail_plain,
        retry_backoff=0,
    ).run()
    assert result.ok is False
    failed_steps = [row for row, _sinks in captured if row["kind"] == "chain_step" and row["metadata"]["step_id"] == "a"]
    assert failed_steps
    assert "loop_state" in failed_steps[0]["sinks"]
    chain_failed = [row for row, _sinks in captured if row["kind"] == "chain_failed"]
    assert len(chain_failed) == 1
    row = chain_failed[0]
    assert row["success"] is False
    assert row["metadata"]["chain"] == "demo_fail"
    assert row["metadata"]["failed_steps"]
    assert row["metadata"]["failure_classes"]
    assert row["metadata"]["fallback_failed"] is False


def test_successful_chain_emits_chain_finished_only(monkeypatch):
    captured = _capture(monkeypatch)
    chain = Chain(name="demo_ok", steps=[ChainStep(id="a", run="a")])
    result = ChainRunner(
        chain,
        tokens={"task_id": "t0001", "target": "10.0.0.5"},
        executor=lambda command: "ok",
        retry_backoff=0,
    ).run()
    assert result.ok is True
    assert [row for row, _ in captured if row["kind"] == "chain_failed"] == []
    finished = [row for row, _ in captured if row["kind"] == "chain_finished"]
    assert len(finished) == 1 and finished[0]["success"] is True


def test_primary_and_fallback_failure_sets_fallback_failed(monkeypatch):
    captured = _capture(monkeypatch)
    fallback = Chain(name="fallback_demo", steps=[ChainStep(id="fb", run="fb")])
    chain = Chain(
        name="primary_demo",
        steps=[ChainStep(id="a", run="a")],
        fallback="fallback_demo",
    )
    ChainRunner(
        chain,
        tokens={"task_id": "t0001", "target": "10.0.0.5"},
        executor=_fail_denied,
        retry_backoff=0,
        fallback_loader=lambda name: fallback if name == "fallback_demo" else None,
        max_fallback_depth=1,
    ).run()
    primary = [
        row for row, _ in captured if row["kind"] == "chain_failed" and row["metadata"]["chain"] == "primary_demo"
    ]
    assert len(primary) == 1
    meta = primary[0]["metadata"]
    assert meta["fallback_used"] == "fallback_demo"
    assert meta["fallback_configured"] is True
    assert meta["fallback_failed"] is True
    assert "permission" in meta["failure_classes"]
    from modules import campaign_events

    campaign_events.seed_store()
    catalog = campaign_events.get_event("chain.failed_after_fallback")
    engine_row = {"kind": "chain_failed", "payload": primary[0]}
    assert campaign_events.matches(catalog["match"], engine_row) is True


def test_adaptive_armed_eligible_failure_marks_fallback_failed(monkeypatch):
    captured = _capture(monkeypatch)
    chain = Chain(name="gym_metasploitable_chain", steps=[ChainStep(id="exploit", run="exploit")])
    ChainRunner(
        chain,
        tokens={"task_id": "t0001", "target": "10.0.0.5", "adaptive": "1"},
        executor=_fail_denied,
        retry_backoff=0,
    ).run()
    rows = [row for row, _ in captured if row["kind"] == "chain_failed"]
    assert len(rows) == 1
    meta = rows[0]["metadata"]
    assert meta["adaptive_armed"] is True
    assert meta["fallback_failed"] is True
    assert "permission" in meta["failure_classes"]
    from modules import campaign_events

    campaign_events.seed_store()
    catalog = campaign_events.get_event("gym.metasploitable_full_chain.chain_failed")
    assert campaign_events.matches(catalog["match"], {"kind": "chain_failed", "payload": rows[0]}) is True


def test_winbox_chain_failure_matches_catalog(monkeypatch):
    captured = _capture(monkeypatch)
    chain = Chain(name="gym_winbox_system_exec", steps=[ChainStep(id="exploit", run="exploit")])
    ChainRunner(
        chain,
        tokens={"task_id": "t0001", "target": "10.0.0.5", "gym_id": "winbox_first_shell", "scenario": "winbox"},
        executor=_fail_plain,
        retry_backoff=0,
    ).run()
    rows = [row for row, _ in captured if row["kind"] == "chain_failed"]
    assert len(rows) == 1
    assert rows[0]["metadata"]["gym_id"] == "winbox_first_shell"
    assert rows[0]["metadata"]["scenario"] == "winbox"
    from modules import campaign_events

    campaign_events.seed_store()
    catalog = campaign_events.get_event("gym.winbox_first_shell.chain_failed")
    assert campaign_events.matches(catalog["match"], {"kind": "chain_failed", "payload": rows[0]}) is True


def test_dry_run_emits_nothing(monkeypatch):
    captured = _capture(monkeypatch)
    chain = Chain(name="demo_dry", steps=[ChainStep(id="a", run="a")])
    ChainRunner(chain, tokens={"task_id": "t0001"}, dry_run=True).run()
    assert captured == []


@pytest.mark.parametrize("status", ["failed", "timeout"])
def test_step_failure_status_catalog_matches(status):
    from modules import campaign_events

    campaign_events.seed_store()
    catalog = campaign_events.get_event("chain.step_failed")
    row = {
        "kind": "chain_step",
        "payload": {"success": False, "metadata": {"chain": "apt_x", "status": status}},
    }
    assert campaign_events.matches(catalog["match"], row) is True
