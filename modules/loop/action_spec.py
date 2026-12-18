"""Declarative catalogue for loop worker action tools.

One definition owns tool name, description, JSON schema, lane, preflight
contract and operator surfaces. ``tool_registry`` derives its built-in seeds
from this table so a new action does not need a second hand-written spec.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


def _schema(properties: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": dict(properties)}


@dataclass(frozen=True)
class ActionSpec:
    """One action tool declared for the worker lane."""

    key: str
    summary: str
    schema: Mapping[str, Any] = field(default_factory=dict)
    lanes: tuple[str, ...] = ("worker",)
    preflight: str = "none"
    surface: str = "worker"
    effects: tuple[str, ...] = ()

    def seed_dict(self) -> dict[str, Any]:
        """Return the seed-shaped mapping consumed by ``tool_registry``."""
        return {
            "key": self.key,
            "desc": self.summary,
            "schema": self.schema,
            "agents": self.lanes,
        }


ACTION_SPECS: tuple[ActionSpec, ...] = (
    ActionSpec(
        "skill_plan",
        "Return enabled loop skill packs and grounded chain proposals.",
        _schema(
            {
                "phase": {"type": "string", "default": ""},
                "target": {"type": "string", "default": ""},
                "goal": {"type": "string", "default": ""},
                "lab": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 4},
            }
        ),
        effects=("read",),
    ),
    ActionSpec(
        "experiment_record",
        "Log one experiment with hypothesis, outcome and metric.",
        _schema(
            {
                "name": {"type": "string"},
                "hypothesis": {"type": "string", "default": ""},
                "outcome": {"type": "string", "default": ""},
                "metric": {"type": "string", "default": ""},
            }
        ),
        effects=("store:experiments",),
    ),
    ActionSpec(
        "capture_flag",
        "Extract and record flag-shaped tokens from evidence.",
        _schema(
            {
                "text": {"type": "string", "default": ""},
                "source": {"type": "string", "default": ""},
            }
        ),
        effects=("store:flags",),
    ),
    ActionSpec(
        "install_tool",
        "Install a missing allowlisted tool through scope, guard and approval.",
        _schema({"tool": {"type": "string"}, "name": {"type": "string"}}),
        preflight="command",
        effects=("command",),
    ),
    ActionSpec(
        "pivot_status",
        "Read recorded pivot nodes, chains and next suggestion.",
        _schema({}),
        effects=("read",),
    ),
    ActionSpec(
        "pivot_open",
        "Record one pivot node route in auto-pivot state.",
        _schema(
            {
                "ip": {"type": "string"},
                "access_type": {"type": "string", "default": "ssh"},
                "credential_id": {"type": "string", "default": ""},
                "hostname": {"type": "string", "default": ""},
            }
        ),
        effects=("store:pivots",),
    ),
    ActionSpec(
        "pivot_close",
        "Remove one recorded pivot node from auto-pivot state.",
        _schema({"ip": {"type": "string"}}),
        effects=("store:pivots",),
    ),
    ActionSpec(
        "beacon_deploy",
        "Start the guarded foothold-to-beacon handoff for one in-scope host.",
        _schema(
            {
                "target": {"type": "string", "default": ""},
                "wait_s": {"type": "number", "default": 0},
                "rounds": {"type": "integer", "default": 0},
            }
        ),
        preflight="remote",
        effects=("handoff",),
    ),
    ActionSpec(
        "beacon_status",
        "List known beacons or inspect one beacon's recent history.",
        _schema(
            {
                "client_id": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 10},
            }
        ),
        effects=("read",),
    ),
    ActionSpec(
        "beacon_task",
        "Queue one scope/guard-checked command for a beacon client.",
        _schema(
            {
                "client_id": {"type": "string"},
                "command": {"type": "string"},
            }
        ),
        preflight="remote",
        effects=("command",),
    ),
)


def seeds() -> list[dict[str, Any]]:
    """Return every action spec in seed mapping shape."""
    return [spec.seed_dict() for spec in ACTION_SPECS]


def by_key(key: str) -> ActionSpec | None:
    """Return one action spec by key, or None when unknown."""
    wanted = str(key or "")
    for spec in ACTION_SPECS:
        if spec.key == wanted:
            return spec
    return None


def names() -> tuple[str, ...]:
    """Return declared action tool names in catalogue order."""
    return tuple(spec.key for spec in ACTION_SPECS)


def catalogue() -> dict[str, Any]:
    """Return a JSON-safe action catalogue for API surfaces."""
    return {
        "schema": "loop-actions/v1",
        "actions": [
            {
                "key": spec.key,
                "summary": spec.summary,
                "lanes": list(spec.lanes),
                "preflight": spec.preflight,
                "surface": spec.surface,
                "effects": list(spec.effects),
            }
            for spec in ACTION_SPECS
        ],
    }


__all__ = ["ACTION_SPECS", "ActionSpec", "by_key", "catalogue", "names", "seeds"]
