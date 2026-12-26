"""Plan-contract predicate, gateway and effect-verification contracts."""

from __future__ import annotations

from types import SimpleNamespace

from modules import lazy_deviations
from modules.loop import plan_contract


class _Graph:
    def __init__(self):
        self._nodes = []
        self._seq = 0

    def add_node(self, kind, text, state="pending", priority=6, meta=None):
        self._seq += 1
        node = SimpleNamespace(node_id=self._seq, kind=kind, text=text, state=state, meta=dict(meta or {}))
        self._nodes.append(node)
        return node

    def list(self, kind=None, state=None):
        return [n for n in self._nodes if (kind is None or n.kind == kind) and (state is None or n.state == state)]


class _Activity:
    def __init__(self):
        self.events = []

    def emit(self, *args, **kwargs):
        self.events.append((args, kwargs))


def _world():
    return {
        "hosts": {
            "10.0.0.5": {
                "state": "exploited",
                "services": {"445": {"name": "smb", "product": "samba"}, "22": {"name": "ssh"}},
            },
            "10.0.0.6": {"state": "scanned", "services": {}},
        },
        "credentials": [{"value": "administrator:P@ss", "host": "10.0.0.5", "confirmed": True}],
    }


def test_predicates_evaluate_against_world_snapshot():
    world = _world()
    assert plan_contract.evaluate("host(10.0.0.5).state>=exploited", world)["ok"] is True
    assert plan_contract.evaluate("host(10.0.0.6).state>=exploited", world)["ok"] is False
    assert plan_contract.evaluate("cred(10.0.0.5,administrator)", world)["ok"] is True
    assert plan_contract.evaluate("cred(10.0.0.5,root)", world)["ok"] is False
    assert plan_contract.evaluate("session(10.0.0.5)", world)["ok"] is True
    assert plan_contract.evaluate("service(10.0.0.5,smb)", world)["ok"] is True
    assert plan_contract.evaluate("service(10.0.0.5,rdp)", world)["ok"] is False
    assert plan_contract.evaluate("garbage()", world)["ok"] is False


def test_validate_plan_reports_blocked_intents():
    intent_ok = SimpleNamespace(text="use smb", meta={"requires": ["service(10.0.0.5,smb)"]})
    intent_bad = SimpleNamespace(
        text="pivot", meta={"requires": ["host(10.0.0.6).state>=exploited", "cred(10.0.0.6,admin)"]}
    )
    report = plan_contract.validate_plan([intent_ok, intent_bad], _world())
    assert report["total"] == 2 and report["ok"] is False
    assert report["missing"] == 2
    assert report["blocked"][0]["intent"] == "pivot"


def test_gate_intent_shadow_allows_and_enforce_queues_subgoal(tmp_path, monkeypatch):
    monkeypatch.setattr(
        plan_contract,
        "_config",
        lambda: {"enabled": True, "mode": "shadow"},
    )
    planner = SimpleNamespace(graph=_Graph(), activity=_Activity(), task_id="t1")
    assert plan_contract.gate_intent(planner, _world(), "enumerate SMB", ["host(10.0.0.6).state>=exploited"]) == ""
    assert planner.graph.list("intent") == []
    assert planner.activity.events

    monkeypatch.setattr(
        plan_contract,
        "_config",
        lambda: {"enabled": True, "mode": "enforce"},
    )
    monkeypatch.setattr(lazy_deviations, "DEFAULT_LEDGER_PATH", tmp_path / "deviations.jsonl")
    refusal = plan_contract.gate_intent(
        planner, _world(), "pivot to 10.0.0.6", ["host(10.0.0.6).state>=exploited"], priority=7
    )
    assert "deferred" in refusal
    subgoals = planner.graph.list("intent")
    assert len(subgoals) == 1
    assert "10.0.0.6" in subgoals[0].text
    assert subgoals[0].meta.get("subgoal") is True
    ledger = (tmp_path / "deviations.jsonl").read_text(encoding="utf-8")
    assert "unmet precondition" in ledger


def test_verify_effects_records_deviation_and_replan_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(lazy_deviations, "DEFAULT_LEDGER_PATH", tmp_path / "deviations.jsonl")
    intent = SimpleNamespace(text="escalate to root", meta={"effects": ["host(10.0.0.5).state>=owned"]})
    result = plan_contract.verify_effects("t1", intent, _world(), _world())
    assert result["ok"] is False
    assert result["missing"][0]["predicate"] == "host(10.0.0.5).state>=owned"
    assert "re-plan" in plan_contract.replan_hint(result)
    ledger = (tmp_path / "deviations.jsonl").read_text(encoding="utf-8")
    assert "declared effect absent" in ledger
    ok = plan_contract.verify_effects(
        "t1",
        SimpleNamespace(text="scan", meta={"effects": ["host(10.0.0.6).state>=scanned"]}),
        _world(),
        _world(),
        record_deviation=False,
    )
    assert ok["ok"] is True
