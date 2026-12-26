"""Plan contracts: unmet preconditions queue subgoals; missing effects replan."""

from __future__ import annotations

from types import SimpleNamespace

from modules.loop import paths as loop_paths
from modules.loop import plan_contract


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)


class _Activity:
    def __init__(self):
        self.rows: list[tuple] = []

    def emit(self, *args, **kwargs):
        self.rows.append((args, kwargs))


class _Planner:
    def __init__(self, graph):
        self.graph = graph
        self.activity = _Activity()
        self.task_id = graph.task_id if hasattr(graph, "task_id") else "t1"


def test_unmet_precondition_queues_prerequisite_subgoal_not_intent(monkeypatch, tmp_path):
    import modules.lazy_loop as loop

    monkeypatch.setattr(plan_contract, "enabled", lambda: True)
    monkeypatch.setattr(plan_contract, "enforcing", lambda: True)
    task_id = loop.TaskStore().create("backchain test").task_id
    planner = _Planner(loop.ExplorationGraph(task_id))
    planner.task_id = task_id
    world = {"hosts": {"10.0.0.5": {"state": "scanned", "services": {}}}, "credentials": []}
    refusal = plan_contract.gate_intent(
        planner, world, "exploit smb for shell", ["host(10.0.0.5).state>=exploited"], priority=7
    )
    assert "deferred" in refusal and "subgoal" in refusal
    intents = planner.graph.list("intent")
    assert len(intents) == 1
    assert intents[0].meta.get("subgoal") is True
    assert "satisfy prerequisite host 10.0.0.5" in intents[0].text
    assert planner.activity.rows
    again = plan_contract.gate_intent(
        planner, world, "exploit smb for shell", ["host(10.0.0.5).state>=exploited"], priority=7
    )
    assert "deferred" in again
    assert len(planner.graph.list("intent")) == 1
    satisfied = plan_contract.gate_intent(
        planner,
        {"hosts": {"10.0.0.5": {"state": "exploited"}}, "credentials": []},
        "exploit smb for shell",
        ["host(10.0.0.5).state>=exploited"],
    )
    assert satisfied == ""
    assert len(planner.graph.list("intent")) == 1


def test_shadow_mode_reports_without_subgoal(monkeypatch, tmp_path):
    import modules.lazy_loop as loop

    monkeypatch.setattr(plan_contract, "enabled", lambda: True)
    monkeypatch.setattr(plan_contract, "enforcing", lambda: False)
    task_id = loop.TaskStore().create("shadow test").task_id
    planner = _Planner(loop.ExplorationGraph(task_id))
    planner.task_id = task_id
    refusal = plan_contract.gate_intent(planner, {"hosts": {}}, "needs creds", ["cred(10.0.0.5,admin)"])
    assert refusal == ""
    assert planner.graph.list("intent") == []
    assert any("shadow precondition miss" in str(row[0]) for row in planner.activity.rows)


def test_missing_declared_effect_records_deviation_and_replan_hint(monkeypatch, tmp_path):
    _isolate(tmp_path, monkeypatch)
    intent = SimpleNamespace(
        text="exploit samba for shell",
        meta={"effects": ["host(10.0.0.5).state>=exploited", "service(10.0.0.5,smb)"]},
    )
    before = {"hosts": {"10.0.0.5": {"state": "enumerated"}}}
    after = {
        "hosts": {
            "10.0.0.5": {
                "state": "enumerated",
                "services": {"445": {"name": "microsoft-ds", "product": "samba"}},
            }
        }
    }
    verdict = plan_contract.verify_effects("t1", intent, before, after)
    assert verdict["ok"] is False
    assert any("host(10.0.0.5)" in row["predicate"] for row in verdict["missing"])
    hint = plan_contract.replan_hint(verdict)
    assert "declared effect(s) not observed" in hint
    from modules.lazy_deviations import DeviationLedger

    rows = DeviationLedger().list(scope="loop:t1")
    assert rows and any(getattr(row, "source", "") == "plan_contract" for row in rows)
