"""Compact full world-model serializer, prompt wiring and navigation tool."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from modules import world_model_compact
from modules.loop import campaign_query


def _state() -> dict:
    """Build a representative full world-model snapshot."""
    now = datetime.now().isoformat()
    return {
        "hosts": {
            "10.0.0.5": {
                "ip": "10.0.0.5",
                "state": "exploited",
                "os_hint": "windows",
                "services": {
                    "445": {"port": 445, "protocol": "tcp", "name": "microsoft-ds", "version": "Win 10", "state": "open"},
                    "80": {"port": 80, "protocol": "tcp", "name": "http", "version": "IIS 10", "state": "open"},
                },
                "notes": ["user: jdoe", "path: C:\\Shares"],
                "cloud_metadata": {"iam_role": "admin"},
                "last_updated": now,
            },
            "10.0.0.6": {
                "ip": "10.0.0.6",
                "state": "scanned",
                "os_hint": "linux",
                "services": {},
                "notes": [],
                "last_updated": (datetime.now() - timedelta(days=2)).isoformat(),
            },
        },
        "credentials": [
            {"value": "svc:TargetSecret1!", "host": "10.0.0.5", "service": "smb", "confirmed": True},
            {"value": "abc123hash", "host": "10.0.0.6", "service": "ssh", "confirmed": False},
        ],
        "vulnerabilities": [
            {
                "description": "Samba bad",
                "host": "10.0.0.5",
                "cve": "CVE-2020-0001",
                "severity": "HIGH",
            }
        ],
        "emails": [{"address": "jdoe@lab.local", "host": "10.0.0.5", "context": "AD"}],
        "domains": [{"domain": "lab.local", "host": "10.0.0.5", "context": "realm"}],
        "network_graph": {
            "nodes": ["host:10.0.0.5", "host:10.0.0.6"],
            "relations": [
                {"source": "host:10.0.0.5", "target": "host:10.0.0.6", "relation": "reaches", "weight": 1.0}
            ],
        },
        "phase": "exploit",
        "custom_section": {"a": 1},
    }


def _write_world(sessions: Path, state: dict) -> None:
    """Persist a world-model state file under the sessions directory."""
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "world_model.json").write_text(json.dumps(state), encoding="utf-8")


def test_render_compact_sections_secrets_and_deterministic_order(tmp_path):
    state = _state()
    text = world_model_compact.render_compact(state, budget=4000, target="10.0.0.5", sessions_dir=tmp_path)
    for section in ("[hosts]", "[services]", "[vulns]", "[creds]", "[notes]", "[emails]", "[domains]"):
        assert section in text
    assert ("[pivots]" in text) and ("[graph]" in text)
    assert "10.0.0.5\texploited\twindows" in text
    assert "80/tcp\thttp\tIIS 10\topen" in text
    assert "TargetSecret1!" not in text
    assert "withheld:password" in text
    assert "withheld:hash" in text
    assert "10.0.0.5" in text.splitlines()[0] and "target=10.0.0.5" in text.splitlines()[0]
    secret_text = world_model_compact.render_compact(
        state, budget=4000, include_secrets=True, sessions_dir=tmp_path
    )
    assert "svc:TargetSecret1!" in secret_text
    assert "abc123hash" in secret_text
    reordered = dict(reversed(list(state.items())))
    reordered["hosts"] = dict(reversed(list(state["hosts"].items())))
    assert (
        world_model_compact.render_compact(reordered, budget=4000, target="10.0.0.5", sessions_dir=tmp_path)
        == text
    )


def test_render_budget_and_empty_state(tmp_path):
    state = _state()
    assert len(world_model_compact.render_compact(state, budget=260, sessions_dir=tmp_path)) <= 260
    assert world_model_compact.render_compact({}, budget=300, sessions_dir=tmp_path / "missing") == ""
    text = world_model_compact.render_compact(state, budget=4000, include_artifacts=False, sessions_dir=tmp_path)
    assert "[artifacts]" not in text


def test_session_artifacts_sorted_and_skips_internal_dirs(tmp_path):
    root = tmp_path / "sessions"
    (root / "db").mkdir(parents=True)
    (root / "db" / "lazyown.db").write_bytes(b"x")
    (root / "t0001").mkdir()
    (root / "t0001" / "report.json").write_text("{}", encoding="utf-8")
    (root / "scan_10.0.0.5.nmap").write_text("x", encoding="utf-8")
    (root / ".hidden").write_text("x", encoding="utf-8")
    rows = world_model_compact.session_artifacts(root)
    paths = [rel for rel, _size in rows]
    assert paths == ["scan_10.0.0.5.nmap", "t0001/report.json"]
    assert all(isinstance(size, int) for _rel, size in rows)


def test_host_lines_compat_fresh_and_stale():
    fresh = world_model_compact.host_lines(_state()["hosts"]["10.0.0.5"], 3600.0)
    joined = "\n".join(fresh)
    assert joined.startswith("KNOWN TARGET STATE")
    assert "engagement_state=exploited" in joined
    assert "os_hint=windows" in joined
    assert "- 80/tcp http [IIS 10]" in joined
    assert "(FRESH)" in joined
    assert "cloud: iam_role=admin" in joined
    stale = world_model_compact.host_lines(_state()["hosts"]["10.0.0.6"], 3600.0)
    assert "(STALE: verify narrowly before relying on it)" in "\n".join(stale)


def test_campaign_query_navigates_sqlite_and_world(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules import campaign_cron, campaign_events
    from modules.loop import event_store

    sessions = tmp_path / "sessions"
    _write_world(sessions, _state())
    monkeypatch.setattr(loop, "SESSIONS_DIR", sessions)
    (sessions / "scan_10.0.0.5.nmap.xml").write_text("<nmaprun/>", encoding="utf-8")
    campaign_events.seed_store()
    event_store.record_outcome(
        {
            "kind": "chain_failed",
            "host": "10.0.0.5",
            "target": "10.0.0.5",
            "title": "chain failed for 10.0.0.5",
            "description": "boom",
            "severity": "high",
            "success": False,
            "source": "gym_metasploitable_chain",
            "metadata": {"chain": "gym_metasploitable_chain", "fallback_failed": True},
        }
    )
    campaign_cron.add_job("query_job", "every:60", payload={"command": "echo hi"}, now=1000.0)
    overview = campaign_query.query("", source="all", limit=20)
    assert "world_model hosts=2" in overview
    assert "query_job" in overview
    hosts = campaign_query.query("10.0.0.5", source="hosts", limit=5)
    assert "10.0.0.5" in hosts
    events = campaign_query.query("chain_failed", source="events", limit=5)
    assert "event#" in events and "gym_metasploitable_chain" in events
    cron = campaign_query.query("query_job", source="cron", limit=5)
    assert "cron query_job" in cron
    sessions_text = campaign_query.query("scan_10.0.0.5", source="sessions", limit=5)
    assert "artifact scan_10.0.0.5.nmap.xml" in sessions_text
    creds = campaign_query.query("smb", source="creds", limit=5)
    assert "withheld:password" in creds and "TargetSecret1!" not in creds
    assert "unknown source" in campaign_query.query("", source="bogus")
    assert campaign_query.tool("10.0.0.5", source="hosts", limit=3).startswith("[campaign_query source=hosts")
    bounded = campaign_query.query("host", source="world", limit=2)
    assert len(bounded.splitlines()) <= 3


def test_render_full_block_fenced_and_budget(tmp_path):
    sessions = tmp_path / "sessions"
    _write_world(sessions, _state())
    block = world_model_compact.render_full_block(target="10.0.0.5", sessions_dir=sessions, budget=500)
    assert block
    assert "world_model hosts=2" in block
    assert "<UNTRUSTED_DATA" in block
    assert "TargetSecret1!" not in block
    assert len(block) <= 900
    off = world_model_compact.render_full_block(sessions_dir=sessions)
    assert off and "world_model" in off


def test_build_prompt_context_includes_full_world_block(tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    sessions = tmp_path / "sessions"
    _write_world(sessions, _state())
    monkeypatch.setattr(loop, "SESSIONS_DIR", sessions)
    monkeypatch.setattr(loop, "_DEFAULT_PATH", sessions / "world_model.json", raising=False)
    task = loop.TaskStore().create("inspect world model")
    graph = loop.ExplorationGraph(task.task_id)
    context = loop.build_prompt_context(task.task_id, graph, loop.AssetGraph(), loop.TaskStore(), budget=3000)
    assert len(context) <= 3000
    assert "world_model hosts=2" in context or "KNOWN TARGET STATE" in context


def test_worker_lazymode_world_full_block_method(tmp_path, monkeypatch):
    from modules.loop import worker_lazymode as lm

    sessions = tmp_path / "sessions"
    _write_world(sessions, _state())
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop, "SESSIONS_DIR", sessions)

    class _W(lm.WorkerLazymodeMixin):
        pass

    block = _W()._world_full_block("10.0.0.5")
    assert block and "world_model hosts=2" in block
    assert "TargetSecret1!" not in block


def test_world_model_query_tool_registered_in_contexts():
    from modules.loop import tool_registry, triggered_agent

    keys = {seed.key for seed in tool_registry.default_seeds()}
    assert "world_model_query" in keys
    active: list[str] = []

    class _Activity:
        def emit(self, *args, **kwargs):
            active.append("emitted")

        def search_all(self, *args, **kwargs):
            return []

    class _Graph:
        def overview(self):
            return {}

        def list(self, *args, **kwargs):
            return []

        def add_node(self, kind, text, **kwargs):
            from types import SimpleNamespace

            return SimpleNamespace(node_id=1, kind=kind)

    tools = triggered_agent.build_tools("t1", _Graph(), _Activity(), None)
    names = {tool["name"] for tool in tools}
    assert "world_model_query" in names
    spec = next(tool for tool in tools if tool["name"] == "world_model_query")
    assert "[campaign_query" in spec["func"](query="", source="world", limit=3)
