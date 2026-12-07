"""Write-back contract: one fact per intent, no UI noise."""

from __future__ import annotations

from modules.loop import worker_agent


def test_one_fact_per_intent_is_the_default():
    counts = worker_agent.WriteCounts()
    counts.add("facts")
    assert counts.facts == 1
    assert counts.findings == 0


def test_explored_without_writes_is_not_persisted():
    assert worker_agent.WriteCounts().persisted is False


def test_assets_and_findings_are_separate_counters():
    counts = worker_agent.WriteCounts()
    counts.add("assets")
    counts.add("findings")
    assert counts.as_dict() == {"facts": 0, "assets": 1, "findings": 1}
