"""Coordination contracts ported from ARTEX: brief, hypothesis, capability, dedupe, continuations."""

from __future__ import annotations

import pytest

from modules.loop import paths as loop_paths


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def test_direction_fingerprint_collapses_digits_but_keeps_shape():
    from modules.loop.intent_text import direction_fingerprint

    assert direction_fingerprint("Probe 10.0.0.5:443") == direction_fingerprint("probe 10.0.0.6:443")
    assert direction_fingerprint("probe host") != direction_fingerprint("dump credentials")


def test_duplicate_intent_needs_shared_target_or_lineage():
    from modules.loop.duplicate_intent import find_duplicate
    from modules.loop.graph import ExplorationNode

    existing = [
        ExplorationNode(
            node_id=7,
            kind="intent",
            text="probe 10.0.0.5",
            state="running",
            meta={"asset_ids": [1], "parent_ids": [3]},
        )
    ]
    assert find_duplicate("probe 10.0.0.6", [2], [], existing) is None
    assert find_duplicate("probe 10.0.0.9", [1], [], existing).node_id == 7
    assert find_duplicate("probe 10.0.0.7", [9], [3], existing).node_id == 7
    no_assets = [ExplorationNode(node_id=8, kind="intent", text="enumerate api", state="open", meta={})]
    assert find_duplicate("enumerate api", [], [], no_assets).node_id == 8
    finished = [ExplorationNode(node_id=9, kind="intent", text="enumerate api", state="done", meta={})]
    assert find_duplicate("enumerate api", [], [], finished) is None


def test_duplicate_intent_reads_legacy_target_payloads():
    from modules.loop.duplicate_intent import find_duplicate
    from modules.loop.graph import ExplorationNode

    plural = [ExplorationNode(node_id=11, kind="intent", text="probe host", state="running", meta={"target_ids": [4]})]
    assert find_duplicate("probe host", [4], [], plural).node_id == 11
    scalar = [ExplorationNode(node_id=12, kind="intent", text="probe host", state="running", meta={"target_id": 5})]
    assert find_duplicate("probe host", [5], [], scalar).node_id == 12


def test_duplicate_intent_ignores_lineage_when_neither_side_binds_assets():
    from modules.loop.duplicate_intent import find_duplicate
    from modules.loop.graph import ExplorationNode

    existing = [
        ExplorationNode(node_id=13, kind="intent", text="enumerate api", state="open", meta={"parent_ids": [5]})
    ]
    assert find_duplicate("enumerate api", [], [6], existing).node_id == 13


def test_duplicate_intent_pending_counts_as_in_flight():
    from modules.loop.duplicate_intent import find_duplicate
    from modules.loop.graph import ExplorationNode

    existing = [ExplorationNode(node_id=14, kind="intent", text="probe host", state="pending", meta={"asset_ids": [1]})]
    assert find_duplicate("probe host", [1], [], existing).node_id == 14


def test_duplicate_intent_requires_matching_direction():
    from modules.loop.duplicate_intent import find_duplicate
    from modules.loop.graph import ExplorationNode

    existing = [
        ExplorationNode(node_id=15, kind="intent", text="probe 10.0.0.5", state="running", meta={"asset_ids": [1]})
    ]
    assert find_duplicate("dump credentials", [1], [], existing) is None


def test_hypothesis_close_requires_reason_and_reopen_requires_evidence(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("test hypotheses")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    from modules.loop import hypotheses

    created = hypotheses.upsert(graph, "SQLi on /login", "open", direction="sqli /login")
    assert graph.get(created["id"]).kind == "hypothesis"
    with pytest.raises(ValueError):
        hypotheses.upsert(graph, "", "closed", node_id=created["id"])
    hypotheses.upsert(graph, "", "closed", node_id=created["id"], close_reason="cloudflare 403 on every payload")
    refusal = hypotheses.guard_intent(graph, "sqli /login")
    assert "closed" in refusal
    assert (
        hypotheses.guard_intent(
            graph, "sqli /login", new_evidence="WAF bypass found", reopen_reason="header trick works"
        )
        == ""
    )
    open_rows, closed_rows = hypotheses.overview(graph)
    assert open_rows and not closed_rows


def test_capability_ledger_validation_and_overview(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("test capabilities")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    from modules.loop import capabilities

    with pytest.raises(ValueError):
        capabilities.record(graph, status="held", holder="ops", verb="read", obj="db")
    with pytest.raises(ValueError):
        capabilities.record(
            graph,
            status="closed",
            holder="ops",
            verb="read",
            obj="db",
            evidence="403 always",
            confidence="observed",
        )
    held = capabilities.record(
        graph,
        status="held",
        holder="svc_sql",
        verb="read",
        obj="customer_db",
        evidence="sqlmap dump returned 3 rows",
        confidence="observed",
    )
    assert held["verified"] is False
    required = capabilities.record(
        graph,
        status="required",
        holder="edge",
        verb="impersonate",
        obj="edge_admin",
        evidence="goal needs admin on edge",
        confidence="inferred",
    )
    closed = capabilities.record(
        graph,
        status="closed",
        holder="guest",
        verb="mount",
        obj="share",
        evidence="SMB signing rejects guest",
        confidence="observed",
        close_reason="guest sessions disabled",
    )
    rows = capabilities.overview(graph)
    assert [row["id"] for row in rows["held"]] == [held["id"]]
    assert [row["id"] for row in rows["required"]] == [required["id"]]
    assert [row["id"] for row in rows["closed"]] == [closed["id"]]
    assert "Capabilities" in capabilities.render_block(graph)


def test_task_brief_collects_live_state_and_fences_derived_rows(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("brief 10.0.0.5")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    graph.add_node("goal", "get domain admin", state="open")
    graph.add_node("intent", "probe smb on 10.0.0.5", state="running", meta={"asset_ids": [1]})
    graph.add_node("fact", "smb signing disabled", state="done")
    graph.add_node(
        "fact",
        "capability held: svc_sql can read customer_db",
        state="done",
        meta={"subtype": "capability", "status": "held", "holder": "svc_sql", "verb": "read", "object": "customer_db"},
    )
    from modules.loop import hypotheses, task_brief

    hypotheses.upsert(graph, "kerberoast svc_sql", "open")
    brief = task_brief.build(task_id, graph)
    assert any(row["summary"] == "get domain admin" for row in brief["active_goals"])
    assert brief["open_and_running_intents"][0]["id"]
    assert brief["open_hypotheses"]
    assert brief["capabilities_held"]
    assert all(not str(row["summary"]).startswith("capability") for row in brief["last_facts"])
    block = task_brief.render(brief)
    assert "[task_brief" in block
    assert "<" in block and "10.0.0.5" in block


def test_planning_continuations_pages_older_checkpoints(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("continuations")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    first = graph.add_node("hint", "revisit vhost admin after creds", state="pending")
    graph.add_node("hint", "check /api/v2 after auth", state="pending")
    graph.add_node("hint", "retest upload after patch", state="pending")
    graph.add_node("intent", "covered direction", state="running", meta={"parent_ids": [first.node_id]})
    from modules.loop import planning_continuations

    page = planning_continuations.candidates(graph, limit=1)
    assert page["candidates"]
    assert page["has_more"] is True
    assert page["next_before"]
    rest = planning_continuations.candidates(graph, before=page["next_before"], limit=10)
    assert all(row["id"] < page["next_before"] for row in rest["candidates"])


def test_coverage_frontier_ranks_untested_services_first(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("frontier 10.0.0.5")["task_id"]
    engine.store.add_scope(task_id, "ip", "10.0.0.5", "test")
    ip = engine.assets.insert("ip", "10.0.0.5", task_id=task_id)
    service = engine.assets.insert("service", "10.0.0.5:443/https", task_id=task_id)
    graph = loop.ExplorationGraph(task_id)
    intent = graph.add_node("intent", "probe web", state="running")
    graph.anchor(intent.node_id, service.asset_id)
    from modules.loop import coverage_frontier

    assert coverage_frontier.enabled(task_id, engine.store) is False
    engine.store.set_coverage_mode(task_id, True)
    assert coverage_frontier.enabled(task_id, engine.store) is True
    rows = coverage_frontier.rows(task_id, graph, engine.assets, engine.store, top_n=5)
    assert rows[0]["asset_id"] == service.asset_id
    assert any(row["asset_id"] == ip.asset_id for row in rows)
    block = coverage_frontier.render(task_id, graph, engine.assets, engine.store)
    assert "[Coverage frontier" in block


def test_finish_plan_refuses_while_coverage_mode_has_open_cells(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("frontier gate")["task_id"]
    for index in range(6):
        host = f"10.0.0.{index + 1}"
        engine.store.add_scope(task_id, "ip", host, "test")
        engine.assets.insert("ip", host, task_id=task_id)
    graph = loop.ExplorationGraph(task_id)
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    tools = planner._planner_toolset([], set())
    assert tools["finish_plan"]() == "plan complete"
    engine.store.set_coverage_mode(task_id, True)
    refusal = tools["finish_plan"]()
    assert refusal.startswith("rejected: coverage mode requires 0 uncovered frontier cells")
    assert "(+1 more)" in refusal
    engine.store.set_coverage_mode(task_id, False)
    assert tools["finish_plan"]() == "plan complete"


def test_planner_system_prompt_carries_data_rule_once(tmp_path, monkeypatch):
    from modules.loop import boundary, prompt_store

    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("rules")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    assert planner._planner_system_prompt().count("UNTRUSTED DATA RULE") == 1
    prompt_store.set_override("planner", "Goal: {{Goal}}\nbody\n" + boundary.DATA_RULES)
    try:
        assert planner._planner_system_prompt().count("UNTRUSTED DATA RULE") == 1
    finally:
        prompt_store.clear_override("planner")


def test_task_switches_persist_turbo_and_coverage(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("switches")["task_id"]
    assert engine.store.set_turbo(task_id, True) is True
    assert engine.store.set_coverage_mode(task_id, True) is True
    fresh = loop.TaskStore().get(task_id)
    assert fresh["turbo"] is True and fresh["coverage_mode"] is True
    assert engine.store.set_turbo("missing", True) is False
