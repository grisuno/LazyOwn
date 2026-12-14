"""BDD for the no-repeat and evidence-hygiene contracts.

Given a weak completion model and a multi-round loop, when a natural-language
intent is planned, then it is not executed as a fake verb, a completed action
family is not re-queued, and the operator dashboard never becomes a finding.
"""

from __future__ import annotations

from modules.loop import paths as loop_paths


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


def test_natural_language_run_action_is_not_a_command():
    from modules.lazy_loop import _explicit_action_intent

    assert not _explicit_action_intent(
        "run action: initial access with harvested credential worker-1 against 192.168.56.10"
    )
    assert not _explicit_action_intent("run action: bloodhound_zip_export 192.168.56.10")
    assert _explicit_action_intent("run action: bloodhound 192.168.56.10")


def test_action_family_collapses_wording_and_tools():
    from modules.loop.command_sanitize import action_family

    assert action_family("bloodhound-python -u a -p b -d redlab.local") == "bloodhound"
    assert action_family("run action: bloodhound 192.168.56.10") == "bloodhound"
    assert action_family("collect BloodHound ZIP via alternate tooling") == "bloodhound"
    assert action_family("Sharphound.exe -c all") == "bloodhound"
    assert action_family("run action: initial access with harvested credential") == "initial_access"
    assert action_family("lazynmap 192.168.56.10") == "nmap"


def test_dashboard_noise_is_stripped_before_evidence_analysis():
    from modules.loop.command_sanitize import strip_loop_ui_noise

    noise = (
        "PING 192.168.56.10 (192.168.56.10) 56(84) bytes of data.\n"
        "[+] Try... ping -c 1 192.168.56.10  [+]\n"
        "+---------------------------------------------------- suggestions ---+\n"
        "|    explore: infinitycore_signal CVE-2026-98256 signal LPE           |\n"
        "Kill chain: [x]recon [x]exploit [>]privesc\n"
        "Current phase: PRIVESC\n"
        "recon    ########## 100%\n"
        "+--------------------------------------------------------------------+\n"
    )
    cleaned = strip_loop_ui_noise(noise)
    assert "CVE-2026-98256" not in cleaned
    assert "privesc" not in cleaned.lower()
    assert "PING 192.168.56.10" in cleaned


def test_ping_with_dashboard_noise_creates_no_finding(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("evidence hygiene")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    intent = graph.add_node("intent", "run action: ping 192.168.56.10", state="running")
    worker = object.__new__(loop.Worker)
    worker.name = "worker-1"
    worker.task_id = task_id
    worker.graph = graph
    worker.assets = engine.assets
    worker.activity = loop.ActivityLog(task_id)
    worker.store = engine.store
    worker.traffic = loop.TrafficLog(task_id)
    output = (
        "PING 192.168.56.10 56 bytes\n"
        "64 bytes from 192.168.56.10: ttl=128 time=0.4 ms\n"
        "[+] Try... ping -c 1 192.168.56.10  [+]\n"
        "+---------------------------------------------------- suggestions ---+\n"
        "|    explore: infinitycore_signal CVE-2026-98256 signal LPE           |\n"
        "Kill chain: [x]recon [x]exploit [>]privesc\n"
        "Current phase: PRIVESC\n"
        "+--------------------------------------------------------------------+\n"
    )
    wrote = worker._writeback(intent, [("ping 192.168.56.10", output)])
    assert wrote["findings"] == 0


def test_completed_bloodhound_family_blocks_reworded_repeat(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("bloodhound goal")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    done = graph.add_node("intent", "run action: bloodhound 192.168.56.10", state="done")
    graph.add_node("intent", "collect BloodHound ZIP via alternate tooling", state="pending")
    worker = object.__new__(loop.Worker)
    worker.name = "worker-1"
    worker.task_id = task_id
    worker.graph = graph
    worker.assets = engine.assets
    worker.activity = loop.ActivityLog(task_id)
    worker.store = engine.store
    worker.traffic = loop.TrafficLog(task_id)
    families = worker._attempted_families(exclude_intent=done.node_id + 1)
    assert "bloodhound" in families


def test_bloodhound_zip_credits_the_goal(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("collect BloodHound ZIP")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    goal = graph.add_node("goal", "collect BloodHound ZIP", state="pending")
    intent = graph.add_node("intent", "run action: bloodhound 192.168.56.10", state="running")
    worker = object.__new__(loop.Worker)
    worker.name = "worker-1"
    worker.task_id = task_id
    worker.graph = graph
    worker.assets = engine.assets
    worker.activity = loop.ActivityLog(task_id)
    worker.store = engine.store
    worker.traffic = loop.TrafficLog(task_id)
    fact = graph.add_node("fact", "bloodhound zip collected", state="done")
    worker._credit_goal_from_evidence(
        intent, "bloodhound 192.168.56.10", "Compressing output into 20261206232038_bloodhound.zip", fact.node_id
    )
    assert graph.get(goal.node_id).state == "done"


def test_family_retryable_after_one_rejected_attempt(tmp_path, monkeypatch):
    """One attempt leaves the family retryable; two attempts retire it."""
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("family retry")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    activity = loop.ActivityLog(task_id)
    planner = loop.Planner(task_id, engine.assets, graph, activity, engine.store)
    activity.emit("worker-1", "tool", "[allow] automsf -h 192.168.56.10")
    assert "automsf" not in planner._attempted_family_map()
    activity.emit("worker-1", "tool", "[allow] automsf -host 192.168.56.10")
    assert "automsf" in planner._attempted_family_map()


def test_family_retired_by_terminal_intent(tmp_path, monkeypatch):
    """A terminal intent retires its family after a single attempt."""
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("family intent")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    activity = loop.ActivityLog(task_id)
    planner = loop.Planner(task_id, engine.assets, graph, activity, engine.store)
    graph.add_node("intent", "bloodhound 192.168.56.10", state="done")
    assert "bloodhound" in planner._attempted_family_map()
