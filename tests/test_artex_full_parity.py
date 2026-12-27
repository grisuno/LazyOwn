"""Full ARTEX-Ultra remaining parity tests: NoA, blackboard, archives, MCP, tools, clock, blobs, bundles."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules.loop import paths, state_db


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("LAZYOWN_LOOP_DB", str(tmp_path / "loop.db"))
    state_db.reset_schema_cache()
    from modules.loop import evidence_blobs

    monkeypatch.setattr(evidence_blobs, "BASE_DIR", tmp_path / "evidence_blobs")
    with paths.store_dir_override(tmp_path / "store"):
        yield tmp_path
    state_db.reset_schema_cache()


def test_noa_takeover_compress_archive_verify_restore_and_runner_hook(isolated, monkeypatch):
    from modules.loop import noa

    class EmptyPool:
        def members(self):
            return []

    noa.set_settings({"enabled": True, "max_chars": 200, "keep_recent": 2})
    messages = [
        {"role": "system", "content": "system contract"},
        {"role": "user", "content": "A" * 300},
        {"role": "assistant", "content": "B" * 300},
        {"role": "user", "content": "latest"},
    ]
    result = noa.compress_messages("n1", messages, session_id="intent_7", pool=EmptyPool())
    assert result["compacted"] is True
    assert result["archive"]["id"].startswith("n")
    assert result["messages"][0]["role"] == "system"
    assert result["messages"][0]["content"] == "system contract"
    archives = noa.list_archives("n1")
    assert archives and archives[0]["kind"] == "messages"
    raw = noa.get_archive("n1", result["archive"]["id"])
    assert raw["messages"] == messages
    assert noa.verify_archive("n1", result["archive"]["id"])["ok"] is True
    restored = noa.restore("n1", result["archive"]["id"], target="conversation")
    assert restored["restored"] is True
    from modules.lazy_agent import ConversationStore

    assert ConversationStore("n1").intent_messages(7) == messages
    text_result = noa.compress_text("n1", "token=supersecret " + "long line\n" * 100, pool=EmptyPool())
    assert text_result["id"]
    assert "supersecret" not in text_result["summary"]
    assert noa.context_block("n1")

    from modules.lazy_agent import ObservableAgentRunner

    monkeypatch.setattr(
        noa,
        "_model_summary",
        lambda task_id, text, limit, pool=None, session_id="": (noa.deterministic_summary(text, limit), "test"),
    )
    runner = ObservableAgentRunner(SimpleNamespace(model="dummy"), "system")
    runner.telemetry_task_id = "n1"
    runner.noa_session_id = "intent_8"
    events = []
    runner._on_event = lambda kind, name, text: events.append((kind, name, text))
    runner.conversation_history = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "X" * 500},
        {"role": "assistant", "content": "Y" * 500},
        {"role": "user", "content": "tail"},
    ]
    runner._noa_takeover()
    assert any(event[0] == "noa" for event in events)
    assert any("NOA context archived" in str(m.get("content")) for m in runner.conversation_history)


def test_blackboard_live_inheritance_and_render(isolated):
    from modules.lazy_loop import ExplorationGraph, TaskStore
    from modules.loop import blackboard

    store = TaskStore()
    parent = store.create("parent goal", "parent")
    child = store.create("child goal", "child")
    store.add_scope(parent.task_id, "ip", "10.0.0.5", "parent scope")
    blackboard.set_sources(child.task_id, [parent.task_id], store)
    parent_graph = ExplorationGraph(parent.task_id)
    parent_graph.add_node("fact", "parent fact one", state="done")
    view_one = blackboard.view(child.task_id, store)
    assert view_one["read_only"] is True
    assert view_one["sources"] == [parent.task_id]
    assert any("parent fact one" in row["text"] for row in view_one["facts"])
    parent_graph.add_node("finding", "parent live finding", state="pending", meta={"severity": "high"})
    view_two = blackboard.view(child.task_id, store)
    assert any("parent live finding" in row["text"] for row in view_two["findings"])
    assert any(row["value"] == "10.0.0.5" for row in view_two["scope"])
    rendered = blackboard.render(child.task_id, store)
    assert "LIVE READ-ONLY" in rendered
    assert "inherited finding" in rendered


def test_task_archive_package_jobs_restore_and_delete(isolated):
    from modules.lazy_loop import ActivityLog, ExplorationGraph, TaskStore, TrafficLog
    from modules.loop import evidence_blobs, evidence_store, task_archive_package

    store = TaskStore()
    task = store.create("archive package goal", "description")
    store.add_scope(task.task_id, "ip", "10.0.0.9", "scope")
    graph = ExplorationGraph(task.task_id)
    finding = graph.add_node("finding", "archived finding", state="confirmed", meta={"severity": "high"})
    ActivityLog(task.task_id).emit("worker", "step", "archived event")
    record = TrafficLog(task.task_id).record("bash", "echo hi", "hi there")
    vault = evidence_store.EvidenceStore(task.task_id)
    evidence = vault.add(finding.node_id, "poc", "evidence body " * 20)
    assert evidence.get("blob_sha256")
    job = task_archive_package.submit("archive", task_id=task.task_id, background=False)
    done = task_archive_package.run_job(job["id"])
    assert done and done["state"] == "done"
    package = Path(done["path"])
    assert package.exists() and package.name.endswith(".tar.zst")
    assert done["counts"]["nodes"] >= 1 and done["counts"]["traffic"] >= 1
    files, manifest = task_archive_package._read_package(package)
    assert "manifest.json" in files and manifest["task_id"] == task.task_id
    assert task_archive_package.verify_package_manifest(files, manifest)["verified"] >= 1
    restore_job = task_archive_package.submit("restore", archive_id=job["id"], background=False)
    restored = task_archive_package.run_job(restore_job["id"])
    assert restored and restored["state"] == "done"
    new_id = restored["result"]["new_task_id"]
    new_graph = ExplorationGraph(new_id)
    assert any("archived finding" == node.text for node in new_graph.list("finding"))
    assert any(row.get("command") == "echo hi" for row in TrafficLog(new_id).read(10))
    assert evidence_blobs.list_blobs(new_id)
    assert evidence_store.EvidenceStore(new_id).for_finding(finding.node_id)
    delete_job = task_archive_package.submit("delete", archive_id=job["id"], background=False)
    deleted = task_archive_package.run_job(delete_job["id"])
    assert deleted and deleted["state"] == "done"
    assert not package.exists()


def test_mcp_registry_validation_discovery_cache_and_agent_specs(isolated, monkeypatch):
    from modules.loop import mcp_registry

    with pytest.raises(ValueError):
        mcp_registry.normalize_server({"id": "bad", "transport": "stdio", "command": ""})
    with pytest.raises(ValueError):
        mcp_registry.normalize_server({"id": "bad2", "transport": "http", "url": ""})
    with pytest.raises(ValueError):
        mcp_registry.normalize_server({"id": "bad3", "transport": "websocket"})
    saved = mcp_registry.save_server(
        {"id": "lab", "name": "Lab MCP", "transport": "http", "url": "http://127.0.0.1:9999/mcp", "cache_ttl_sec": 60},
        discover=False,
    )
    assert saved["id"] == "lab"
    calls = {"n": 0}

    def fake_rpc(server, messages):
        calls["n"] += 1
        return [
            {"jsonrpc": "2.0", "id": 1, "result": {}},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "tools": [
                        {"name": "echo", "description": "Echo text", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}
                    ]
                },
            },
        ]

    monkeypatch.setattr(mcp_registry, "_rpc", fake_rpc)
    first = mcp_registry.discover_server("lab", force=True)
    assert first["cached"] is False and first["tools"][0]["name"] == "echo"
    second = mcp_registry.discover_server("lab")
    assert second["cached"] is True
    assert calls["n"] == 1
    specs = mcp_registry.agent_tool_specs()
    assert specs and specs[0]["name"] == "mcp__lab__echo"
    assert specs[0]["required"] == ["text"]
    assert mcp_registry.cached_tools()[0]["agent_name"] == "mcp__lab__echo"
    assert mcp_registry.stats()["tools"] == 1

    def fake_call(server, messages):
        return [{"jsonrpc": "2.0", "id": 1, "result": {}}, {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "pong"}]}}]

    monkeypatch.setattr(mcp_registry, "_rpc", fake_call)
    called = mcp_registry.call_tool("lab", "echo", {"text": "hi"})
    assert called["text"] == "pong"
    assert mcp_registry.set_enabled("lab", False)["enabled"] is False
    assert mcp_registry.remove_server("lab") is True


def test_custom_tools_crud_editor_fields_and_test_run(isolated):
    from modules import custom_tools

    entry = custom_tools.add_tool(
        "hello_tool",
        "script",
        "inline",
        description="prints hello",
        schema={"type": "object", "properties": {"name": {"type": "string"}}},
        agents=["worker"],
        code="print('hello ok')",
    )
    assert entry["schema"]["properties"]["name"]["type"] == "string"
    assert custom_tools.get_tool("hello_tool")["enabled"] is True
    result = custom_tools.test_tool(entry, params={"name": "x"})
    assert result["is_error"] is False and "hello ok" in result["output"]
    updated = custom_tools.update_tool("hello_tool", description="updated", enabled=False)
    assert updated["description"] == "updated" and updated["enabled"] is False
    assert "disabled" in custom_tools.run_tool("hello_tool")
    assert custom_tools.remove_tool("hello_tool") is True
    with pytest.raises(ValueError):
        custom_tools.validate_name("Bad Name")
    command = custom_tools.test_tool({"kind": "command", "target": "printf custom-{arg}"}, arg="ok")
    assert "custom-ok" in command["output"]


def test_openai_responses_provider_normalization_and_completion(isolated, monkeypatch):
    from modules import llm_factory
    from modules import openai_responses_model as responses

    assert responses.normalize_base_url("https://gw.example/v1/responses/") == "https://gw.example/v1"
    assert responses.extract_output_text({"output": [{"content": [{"text": "alpha"}, {"text": "beta"}]}]}) == "alpha\nbeta"

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit=-1):
            return json.dumps({"output_text": "responses reply"}).encode()

    captured = {}

    def fake_urlopen(request, timeout=0):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode())
        return FakeResponse()

    monkeypatch.setattr(responses.urllib.request, "urlopen", fake_urlopen)
    model = responses.OpenAIResponsesModel(api_key="sk-test", model="gpt-5", base_url="https://gw.example/v1/responses")
    assert model.complete("sys", "hello", max_tokens=50) == "responses reply"
    assert captured["url"] == "https://gw.example/v1/responses"
    assert captured["body"]["model"] == "gpt-5" and captured["body"]["input"] == "hello"
    assert captured["body"]["instructions"] == "sys"
    monkeypatch.setattr(
        llm_factory,
        "load_payload",
        lambda: {"openai_api_key": "sk-test", "openai_responses_base_url": "https://gw.example/v1/responses", "llm_model_openai_responses": "gpt-5"},
    )
    assert llm_factory.complete("openai-responses:gpt-5", "hello", max_tokens=50) == "responses reply"


def test_task_clock_clamp_worker_and_planner_budget(isolated):
    from modules.loop.deadline import clamp_duration, clamp_run_budget
    from modules.loop.tool_protocol import run_tool_loop

    class FakeStore:
        def __init__(self, deadline):
            self.deadline = deadline

        def get(self, _task_id):
            return {"deadline": self.deadline}

    now = time.time()
    store = FakeStore(now + 30)
    clamped = clamp_run_budget(store, "t1", own_budget_sec=0.0, now=now)
    assert clamped["timed"] is True and clamped["clamped"] is True
    assert 28 <= clamped["effective_sec"] <= 30
    unlimited = clamp_run_budget(FakeStore(0), "t1", own_budget_sec=12.0, now=now)
    assert unlimited["effective_sec"] == 12.0 and unlimited["clamped"] is False
    own_wins = clamp_run_budget(store, "t1", own_budget_sec=5.0, now=now)
    assert own_wins["effective_sec"] == 5.0 and own_wins["clamped"] is False
    near = clamp_run_budget(store, "t1", own_budget_sec=100.0, now=now + 29.5)
    assert near["clamped"] is True and near["effective_sec"] >= 1.0 and near["final"] is True
    assert clamp_duration(0, 9.0, now)[0] == 9.0

    calls = []

    class Pool:
        def complete(self, *args, **kwargs):
            calls.append(1)
            return '{"tool":"finish","args":{}}'

    result = run_tool_loop(
        pool=Pool(),
        members=[],
        system_prompt="sys",
        user_prompt="user",
        tools={},
        deadline=time.time() - 1,
    )
    assert calls == [] and result["deadline"] is True


def test_evidence_blob_store_checksums_ranges_and_archive_roundtrip(isolated):
    from modules.loop import evidence_blobs, evidence_store

    record = evidence_blobs.put("tblob", "raw body " * 50, kind="poc", source="test", finding_id=4)
    digest = record["sha256"]
    assert evidence_blobs.verify(digest)["ok"] is True
    listed = evidence_blobs.for_finding("tblob", 4)
    assert listed and listed[0]["sha256"] == digest
    chunk = evidence_blobs.read("tblob", digest, offset=0, length=12)
    assert chunk["chunk"] == ("raw body " * 50)[:12] and chunk["eof"] is False
    with pytest.raises(ValueError):
        evidence_blobs.put("tblob", "tampered", expected_sha256="0" * 64)
    linked = evidence_blobs.link_finding("tblob", digest, 9)
    assert 9 in linked["findings"]
    exported = evidence_blobs.export_task("tblob")
    assert f"{digest}.bin" in exported
    assert evidence_blobs.import_blob("tblob2", f"{digest}.bin", exported[f"{digest}.bin"]) == 1
    assert evidence_blobs.verify(digest)["ok"] is True
    vault = evidence_store.EvidenceStore("tblob")
    item = vault.add(4, "poc", "second body " * 40)
    assert item["blob_sha256"]
    raw = vault.raw(item["id"])
    assert raw["chunk"].startswith("second body")


def test_report_bundle_and_stale_report_warning(isolated):
    from modules.lazy_loop import ExplorationGraph, TrafficLog
    from modules.loop import report_bundles

    graph = ExplorationGraph("tbundle")
    traffic = TrafficLog("tbundle")
    record = traffic.record("bash", "curl /admin", "HTTP 200 admin panel")
    intent = graph.add_node("intent", "check admin", state="done")
    finding = graph.add_node(
        "finding",
        "admin exposed",
        state="pending",
        meta={
            "severity": "high",
            "evidence_version": 3,
            "report": "old report",
            "report_evidence_version": 1,
            "traffic_refs": [record["digest"]],
        },
    )
    graph.add_edge(intent.node_id, finding.node_id, "proves")
    graph.persist()
    warning = report_bundles.stale_warning(graph.get(finding.node_id).meta)
    assert "report stale" in warning
    bundle = report_bundles.finding_bundle("tbundle", finding.node_id)
    assert bundle["stale_warning"] == warning
    assert bundle["traffic"] and bundle["traffic"][0]["raw_sha256"]
    assert bundle["bundle_sha256"]
    manifest = report_bundles.export_bundle("tbundle", finding.node_id)
    assert Path(manifest["path"]).exists()
    from modules.lazy_loop import ActivityLog, TaskStore
    from modules.loop.finding_service import FindingService

    service = FindingService("tbundle", graph, ActivityLog("tbundle"), TaskStore())
    version = service.update_report(finding.node_id, "fresh report")
    assert version == 4
    refreshed = graph.get(finding.node_id)
    assert refreshed.meta["report_evidence_version"] == 4
    assert report_bundles.stale_warning(refreshed.meta) == ""


def test_new_loop_pages_templates_and_routes_registered():
    for name in ("loop_mcp.html", "loop_archives.html", "loop_context.html", "loop_tools.html"):
        assert Path("templates", name).is_file()
    from lazyc2.blueprints import loop_console_bp

    assert loop_console_bp.name == "loop_console"
    from flask import Flask

    from lazyc2.blueprints.loop_console import loop_console_bp

    app = Flask(__name__)
    app.register_blueprint(loop_console_bp)
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    for route in (
        "/loop/mcp",
        "/loop/archives",
        "/loop/context",
        "/loop/tools",
        "/api/loop/noa",
        "/api/loop/noa/settings",
        "/api/loop/noa/compress",
        "/api/loop/noa/restore",
        "/api/loop/task/<task_id>/blackboard",
        "/api/loop/tasks/spawn",
        "/api/loop/task-archives",
        "/api/loop/task-archives/archive",
        "/api/loop/task-archives/restore",
        "/api/loop/task-archives/delete",
        "/api/loop/mcp",
        "/api/loop/mcp/servers",
        "/api/loop/mcp/tools",
        "/api/loop/mcp/call",
        "/api/tools/custom",
        "/api/tools/custom/test",
        "/api/loop/task/<task_id>/wire/<digest>",
        "/api/loop/task/<task_id>/evidence/blobs",
        "/api/loop/task/<task_id>/evidence/blobs/<sha256>",
        "/api/loop/task/<task_id>/findings/<int:finding_id>/bundle",
        "/api/loop/task/<task_id>/clock",
    ):
        assert route in rules
