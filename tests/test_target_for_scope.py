"""A stale asset anchor must never drive commands outside the task scope."""

from __future__ import annotations

from types import SimpleNamespace

import modules.lazy_loop as lazy_loop
from modules.lazy_loop import Worker


class _Graph:
    def __init__(self, anchors: list[int]) -> None:
        self._anchors = anchors

    def anchors_for(self, _node_id: int) -> list[int]:
        return list(self._anchors)


class _Assets:
    def __init__(self, values: dict[int, str]) -> None:
        self._values = values

    def get(self, asset_id: int):
        value = self._values.get(asset_id)
        return SimpleNamespace(value=value) if value is not None else None


def _worker(anchors: list[int], values: dict[int, str], in_scope: set[str]) -> Worker:
    worker = object.__new__(Worker)
    worker.graph = _Graph(anchors)
    worker.assets = _Assets(values)
    worker.task_id = "t1"
    worker.store = SimpleNamespace()
    return worker


def _patch_scope(monkeypatch, in_scope: set[str]) -> None:
    monkeypatch.setattr(
        lazy_loop,
        "scope_allows_target",
        lambda _task, _store, value: (value in in_scope, "" if value in in_scope else "outside"),
    )


def test_stale_anchor_falls_back_to_task_scope(monkeypatch):
    worker = _worker([1], {1: "192.168.56.10"}, in_scope={"192.168.122.59"})
    _patch_scope(monkeypatch, {"192.168.122.59"})
    monkeypatch.setattr(lazy_loop, "resolve_target", lambda *args, **kwargs: "192.168.122.59")
    assert Worker._target_for(worker, SimpleNamespace(node_id=5)) == "192.168.122.59"


def test_in_scope_anchor_is_honored(monkeypatch):
    worker = _worker([1, 2], {1: "192.168.56.10", 2: "192.168.122.59"}, in_scope={"192.168.122.59"})
    _patch_scope(monkeypatch, {"192.168.122.59"})
    monkeypatch.setattr(lazy_loop, "resolve_target", lambda *args, **kwargs: "should-not-be-used")
    assert Worker._target_for(worker, SimpleNamespace(node_id=5)) == "192.168.122.59"


def test_steps_for_uses_the_scoped_target(monkeypatch):
    worker = _worker([], {}, in_scope={"192.168.122.59"})
    worker.name = "worker-test"
    worker.shell = None
    worker._target_for = lambda _intent: "192.168.122.59"
    commands = Worker._steps_for(worker, SimpleNamespace(node_id=1, text="baseline recon"))
    assert commands
    assert all("192.168.56.10" not in command for command in commands)
    assert any("192.168.122.59" in command for command in commands)
