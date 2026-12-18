"""LoopContext explicit ports and legacy host adapter contract."""

from __future__ import annotations

from modules.loop.context import LoopContext, LoopPorts, LoopRuntime


def test_context_ports_delegate_store_helpers(tmp_path):
    calls = []
    ports = LoopPorts(
        store_path=lambda name: tmp_path / name,
        load_json=lambda path, default: {"from": "port"},
        save_json=lambda path, payload: calls.append((path, payload)),
        now=lambda: 123.0,
    )
    ctx = LoopContext.for_task("t0001", ports=ports)
    assert ctx.task_id == "t0001"
    assert ctx.store_path("x.json") == tmp_path / "x.json"
    assert ctx.load_json(tmp_path / "x.json", {}) == {"from": "port"}
    ctx.save_json(tmp_path / "x.json", {"ok": True})
    assert calls and calls[0][1] == {"ok": True}
    assert ctx.now() == 123.0


def test_legacy_host_adapter_preserves_existing_seams(monkeypatch):
    class _Host:
        VALUE = 42

        @staticmethod
        def _store_path(name):
            return f"store/{name}"

    ctx = LoopContext.for_host(host=_Host)
    assert ctx.VALUE == 42
    assert ctx._store_path("a.json") == "store/a.json"
    assert ctx.task_id == ""


def test_runtime_helpers():
    ctx = LoopRuntime.context("t0002")
    assert ctx.task_id == "t0002"
    assert LoopRuntime.deep_get({"a": {"b": 3}}, "a.b") == 3
    assert LoopRuntime.deep_get({"a": {}}, "a.b", 7) == 7
    assert LoopRuntime.dump({"b": 1, "a": 2}) == '{"a": 2, "b": 1}'


def test_llm_pool_uses_context_boundary():
    from modules.loop import llm_pool

    assert not hasattr(llm_pool, "_host")
    assert llm_pool._ctx()._legacy_host() is not None
