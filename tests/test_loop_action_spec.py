"""Declarative action-tool catalogue contract."""

from __future__ import annotations

from modules.loop import action_spec, tool_registry


def test_every_declared_action_is_a_worker_seed():
    bindings = tool_registry.bindings_for("worker")
    for name in action_spec.names():
        seed = tool_registry.seed_schema(name)
        assert name in bindings, name
        assert seed is not None and seed.get("type") == "object"
    assert action_spec.by_key("beacon_deploy") is not None
    assert action_spec.by_key("missing") is None


def test_action_catalogue_is_json_safe_and_has_preflight_metadata():
    payload = action_spec.catalogue()
    assert payload["schema"] == "loop-actions/v1"
    rows = {row["key"]: row for row in payload["actions"]}
    assert rows["beacon_deploy"]["preflight"] == "remote"
    assert rows["beacon_task"]["preflight"] == "remote"
    assert rows["skill_plan"]["effects"] == ["read"]
    assert rows["install_tool"]["preflight"] == "command"
