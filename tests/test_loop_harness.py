"""BDD for the loop harness contract.

The planner is the sole intent generator and emits exploration directions, the
worker agent owns tool choice, and a failed direction is exhausted instead of
being replayed as a keyword command.
"""

from __future__ import annotations

from modules.loop import paths as loop_paths


def _payload(monkeypatch):
    import core.config as config

    monkeypatch.setattr(config, "load_payload", lambda: {"loop_fact_gate": False})


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def _worker(loop, engine, task_id, graph):
    worker = object.__new__(loop.Worker)
    worker.name = "worker-1"
    worker.task_id = task_id
    worker.graph = graph
    worker.assets = engine.assets
    worker.activity = loop.ActivityLog(task_id)
    worker.store = engine.store
    worker.traffic = loop.TrafficLog(task_id)
    worker.shell = None
    worker._jobs = {}
    worker._ephemeral = False
    return worker


def test_lazyown_planner_falls_back_to_deterministic_direction(tmp_path, monkeypatch):
    _payload(monkeypatch)
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("lazyown planner on 192.168.56.10")["task_id"]
    planner = loop.Planner(
        task_id, engine.assets, loop.ExplorationGraph(task_id), loop.ActivityLog(task_id), engine.store
    )
    monkeypatch.setattr(planner, "_agentic_enabled", lambda: True)

    def _no_direction(goals, existing, triggers):
        planner._agentic_available = True
        return []

    monkeypatch.setattr(planner, "_agentic_plan", _no_direction)

    created = planner.plan(triggers=[{"kind": "heartbeat"}])

    assert created
    assert loop.ExplorationGraph(task_id).list("intent")


def test_lazyown_add_intent_rejects_commands_and_accepts_batch(tmp_path, monkeypatch):
    _payload(monkeypatch)
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("lazyown intents on 192.168.56.10")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    created: list = []
    tools = planner._planner_toolset(created, set())

    assert "exploration direction" in tools["add_intent"]("run action: ping 192.168.56.10")
    result = tools["add_intent"](
        intents=[
            {"summary": "Test SMB signing on the domain controller", "priority": 7},
            {"summary": "Check LDAP anonymous bind", "priority": 6},
        ]
    )
    assert '"ids"' in result
    assert [node.text for node in created] == [
        "Test SMB signing on the domain controller",
        "Check LDAP anonymous bind",
    ]
    assert all(not node.text.startswith("run action:") for node in created)


def test_lazyown_worker_falls_through_to_deterministic_after_llm_tiers(tmp_path, monkeypatch):
    _payload(monkeypatch)
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("lazyown worker on 192.168.56.10")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    asset = engine.assets.insert("ip", "192.168.56.10", task_id=task_id)
    intent = graph.add_node("intent", "gain initial access with harvested credentials", state="running")
    graph.anchor(intent.node_id, asset.asset_id)
    worker = _worker(loop, engine, task_id, graph)
    ran: list[str] = []

    monkeypatch.setattr(worker, "_llm_ready", lambda: True)
    steps_called: list[int] = []
    monkeypatch.setattr(worker, "_lazymode_try", lambda *a, **k: False)
    monkeypatch.setattr(worker, "_agentic_try", lambda *a, **k: False)
    monkeypatch.setattr(worker, "_text_tool_try", lambda *a, **k: False)
    monkeypatch.setattr(worker, "_steps_for", lambda node: steps_called.append(node.node_id) or [])

    outcome = worker.execute(intent, executor=lambda command, *a, **k: ran.append(command) or (0, "", ""))

    assert steps_called == [intent.node_id]
    assert ran == []
    assert outcome["state"] == "exhausted"
    assert graph.get(intent.node_id).state == "exhausted"


def test_lazyown_planner_prompt_carries_shared_todolist(tmp_path, monkeypatch):
    _payload(monkeypatch)
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("lazyown todolist on 192.168.56.10")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    asset = engine.assets.insert("ip", "192.168.56.10", task_id=task_id)
    goal = graph.add_node("goal", "collect BloodHound ZIP", state="pending")
    graph.anchor(goal.node_id, asset.asset_id)
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    planner.todos.replace(["Enumerate the domain", {"text": "Collect BloodHound ZIP", "state": "in_progress"}])
    monkeypatch.setattr(planner, "_agentic_enabled", lambda: True)
    monkeypatch.setattr(planner, "_planner_model", lambda: (None, [{"model": "m"}]))
    captured: dict = {}

    def _fake_loop(**kwargs):
        captured.update(kwargs)
        return {"turns": 0}

    import modules.loop.tool_protocol as protocol

    monkeypatch.setattr(protocol, "run_tool_loop", _fake_loop)

    planner._agentic_plan([goal], set(), [{"kind": "heartbeat"}])

    assert "Shared todolist" in captured["user_prompt"]
    assert "Collect BloodHound ZIP" in captured["user_prompt"]
    assert "todo_write" in captured["system_prompt"]
    assert '"summary": "run action:' not in captured["system_prompt"]


def test_todo_store_replace_is_persistent(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    from modules.loop.stores import TodoStore

    TodoStore("t0001").replace(["first", {"text": "second", "state": "done"}])
    items = TodoStore("t0001").as_list()
    assert [item["text"] for item in items] == ["first", "second"]
    assert items[1]["state"] == "done"


def test_planner_todo_block_uses_status_marks_and_guidance():
    from modules.loop.planner_agent import render_todos

    block = render_todos(
        [
            {"id": 1, "text": "enumerate", "state": "done"},
            {"id": 2, "text": "exploit", "state": "in_progress"},
            {"id": 3, "text": "verify", "state": "pending"},
        ]
    )
    assert "✔ enumerate" in block
    assert "▶ exploit" in block
    assert "☐ verify" in block
    assert "Do not re-dispatch" in block
    assert render_todos([]) == "(empty)"
    assert "exploit" not in render_todos([{"text": "enumerate"}, {"text": "exploit"}], limit=1)


def test_lazyown_planner_exposes_worker_control_and_trace_tools(tmp_path, monkeypatch):
    _payload(monkeypatch)
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("lazyown tools on 192.168.56.10")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    intent = graph.add_node("intent", "Test SMB signing", state="running")
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    tools = planner._planner_toolset([], set())

    for name in (
        "todo_read",
        "todo_write",
        "list_worker_traces",
        "get_worker_trace",
        "search_all_worker_traces",
        "list_untested_assets",
        "add_task_scope",
        "coverage",
        "steer_work",
        "kill_work",
        "report_planning_wait",
    ):
        assert name in tools

    assert tools["steer_work"](intent.node_id, "try the other share") == "steer queued"
    assert engine.store.steer_for(task_id, intent.node_id) == "try the other share"
    assert tools["kill_work"](intent.node_id, "wrong direction") == "intent killed"
    assert engine.store.killed(task_id, intent.node_id) is True


def test_lazyown_text_tool_parser_recognizes_trace_and_asset_tools():
    from modules.loop.worker_agentic import _parse_text_tool

    assert _parse_text_tool('{"tool": "record_asset", "kind": "service", "value": "445/smb"}') == {
        "tool": "record_asset",
        "kind": "service",
        "value": "445/smb",
    }
    assert _parse_text_tool('{"tool": "search_all_worker_traces", "query": "signing"}') == {
        "tool": "search_all_worker_traces",
        "query": "signing",
    }
    assert _parse_text_tool('{"tool": "get_worker_trace", "intent_id": 3}') == {
        "tool": "get_worker_trace",
        "intent_id": 3,
    }


def test_lazyown_planning_wait_requires_existing_prerequisites(tmp_path, monkeypatch):
    _payload(monkeypatch)
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("lazyown wait on 192.168.56.10")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    fact = graph.add_node(
        "fact",
        "services enumerated",
        state="blocked",
        meta={"evidence": "nmap -sV 445/smb open", "revisit_condition": "creds captured"},
    )
    done_fact = graph.add_node("fact", "already settled", state="done")
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    tools = planner._planner_toolset([], set())

    assert "does not exist" in tools["report_planning_wait"]("waiting on creds", prerequisite_ids=[9999])
    assert "at least one existing prerequisite id" in tools["report_planning_wait"]("waiting on creds", [])
    assert "not a confirmed blocker" in tools["report_planning_wait"](
        "waiting on creds", prerequisite_ids=[done_fact.node_id], revisit_condition="creds captured"
    )
    assert "revisit_condition" in tools["report_planning_wait"]("waiting on creds", prerequisite_ids=[fact.node_id])
    assert tools["report_planning_wait"](
        "waiting on creds", prerequisite_ids=[fact.node_id], revisit_condition="creds captured"
    ).startswith("wait #")
    assert planner._planning_wait
    import time

    scheduled = graph.add_node("intent", "retry after window", state="open", meta={"not_before": time.time() + 600})
    assert tools["report_planning_wait"](
        "waiting on the retry window",
        prerequisite_ids=[scheduled.node_id],
        revisit_condition="window closed",
    ).startswith("wait #")
    assert "next check" in planner._planning_wait


def test_lazyown_planner_retries_once_then_records_stall(tmp_path, monkeypatch):
    _payload(monkeypatch)
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("lazyown stalled on 192.168.56.10")["task_id"]
    planner = loop.Planner(
        task_id, engine.assets, loop.ExplorationGraph(task_id), loop.ActivityLog(task_id), engine.store
    )
    calls: list = []

    def _fake_agentic(goals, existing, triggers):
        calls.append(list(triggers or []))
        planner._agentic_available = True
        return []

    monkeypatch.setattr(planner, "_agentic_enabled", lambda: True)
    monkeypatch.setattr(planner, "_agentic_plan", _fake_agentic)

    created = planner.plan(triggers=[{"kind": "heartbeat"}])
    assert created
    assert len(calls) == 2
    assert any(item.get("kind") == "planning_recovery" for item in calls[1])


def test_coverage_ledger_records_negative_results_and_gaps(tmp_path, monkeypatch):
    from modules.loop import coverage_ledger, paths

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)

    coverage_ledger.record("t0001", "/login", "sqli", "no_issue_found", evidence="fact #3")
    coverage_ledger.record("t0001", "/search", "xss", "ruled_out")
    text = coverage_ledger.render("t0001")
    assert "entries 2" in text
    assert "no_issue_found" in text
    assert "missing reason" in text

    wrap = coverage_ledger.render("t0001", wrapup=True)
    assert "remaining gaps at wrap-up" in wrap
    assert "/search [xss] ruled_out" in wrap


def test_lazyown_goal_closes_only_with_observed_evidence(tmp_path, monkeypatch):
    _payload(monkeypatch)
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("lazyown proof on 192.168.56.10")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    goal = graph.add_node("goal", "collect BloodHound ZIP", state="pending")
    fact = graph.add_node(
        "fact",
        "bloodhound zip collected",
        state="done",
        meta={"confidence": "observed", "evidence": "Compressing output into x.zip"},
    )
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    tools = planner._planner_toolset([], set())

    assert tools["prove_goal"](goal.node_id, evidence_id=fact.node_id) == "goal met"
    assert graph.get(goal.node_id).state == "done"
    assert graph.get(goal.node_id).meta["evidence_id"] == fact.node_id


def test_activity_log_bounds_and_keeps_structured_script_data(tmp_path, monkeypatch):
    from modules.loop.state import ACTIVITY_DATA_CHAR_LIMIT

    loop, _engine_instance = _engine(tmp_path, monkeypatch)
    record = loop.ActivityLog("t-data").emit(
        "worker-1",
        "script",
        "python script",
        data={"lang": "python", "script": "x" * (ACTIVITY_DATA_CHAR_LIMIT + 5000)},
    )

    assert record["data"]["lang"] == "python"
    assert len(record["data"]["script"]) <= ACTIVITY_DATA_CHAR_LIMIT
