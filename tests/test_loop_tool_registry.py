"""Tests for the harness tool catalogue and lane resolution."""

from __future__ import annotations

from modules.loop import tool_registry


def test_lane_bindings_separate_planner_and_worker():
    planner = tool_registry.bindings_for("planner")
    worker = tool_registry.bindings_for("worker")
    assert "add_intent" in planner
    assert "run_command" not in planner
    assert "run_command" in worker
    assert "add_intent" not in worker


def test_scalar_defaults_are_injected_without_overwriting():
    schema = tool_registry.seed_schema("list_facts")
    assert schema is not None
    assert tool_registry.inject_defaults({}, schema)["limit"] == 20
    assert tool_registry.inject_defaults({"limit": 5}, schema)["limit"] == 5


def test_guarded_tool_never_raises():
    def boom(_value: str) -> str:
        raise RuntimeError("bad input")

    wrapped = tool_registry.guarded(boom)
    assert wrapped("x").startswith("error: RuntimeError")


def test_resolve_tools_filters_by_lane():
    tools = {"add_intent": lambda **_: "ok", "run_command": lambda **_: "ok"}
    resolved = tool_registry.resolve_tools("planner", tools)
    assert "add_intent" in resolved
    assert "run_command" not in resolved


def test_lease_tools_are_bound_by_lane():
    planner = tool_registry.bindings_for("planner")
    worker = tool_registry.bindings_for("worker")
    assert "lease_status" in planner
    assert "wait_for_lease" not in planner
    assert {"lease_status", "wait_for_lease"} <= set(worker)
