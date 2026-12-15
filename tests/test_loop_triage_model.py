"""Advisory duplicate-finding triage contract."""

from __future__ import annotations

import json

from modules.loop import triage_model


class _Pool:
    def __init__(self, duplicate_id: int, confidence: float):
        self.reply = json.dumps({"duplicate_id": duplicate_id, "confidence": confidence, "reason": "same endpoint"})

    def members(self):
        return [{"member_id": "fake"}]

    def complete(self, *args, **kwargs):
        return self.reply


def _node(node_id: int, text: str):
    from modules.loop.graph import ExplorationNode

    return ExplorationNode(node_id=node_id, kind="finding", text=text, state="pending", meta={"severity": "high"})


def _enable(monkeypatch, enabled=True, threshold=0.5):
    monkeypatch.setattr(
        "modules.orchestrator_config.loop_intel_config",
        lambda name: {"enabled": enabled, "min_confidence": threshold},
    )


def test_disabled_returns_no_opinion(monkeypatch):
    _enable(monkeypatch, enabled=False)
    verdict = triage_model.classify_text("SQLi on /login", [_node(1, "sqli")])
    assert verdict["duplicate"] is False and verdict["reason"] == ""


def test_confident_duplicate_names_existing_id(monkeypatch):
    _enable(monkeypatch)
    verdict = triage_model.classify_text("SQLi on /login", [_node(7, "sql injection login")], pool=_Pool(7, 0.9))
    assert verdict["duplicate"] is True and verdict["node_id"] == 7


def test_low_confidence_or_unknown_id_is_not_a_duplicate(monkeypatch):
    _enable(monkeypatch)
    assert triage_model.classify_text("x", [_node(7, "y")], pool=_Pool(7, 0.2))["duplicate"] is False
    assert triage_model.classify_text("x", [_node(7, "y")], pool=_Pool(99, 0.99))["duplicate"] is False


def test_malformed_reply_falls_back_to_no_opinion(monkeypatch):
    _enable(monkeypatch)

    class _Bad:
        def members(self):
            return [{"member_id": "fake"}]

        def complete(self, *args, **kwargs):
            return "not json"

    verdict = triage_model.classify_text("x", [_node(1, "y")], pool=_Bad())
    assert verdict["duplicate"] is False
    assert verdict["reason"] == "unparseable"
