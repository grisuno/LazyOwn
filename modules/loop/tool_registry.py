"""Tool catalogue and lane resolution for the loop harness.

Handlers stay in code. This module owns the model-facing metadata (description
and JSON schema), the lane each built-in tool belongs to, scalar parameter
defaults, and the exception boundary. An operator may change prose and defaults;
the handler name and its behaviour are immutable.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from modules.loop import action_spec

LANES = ("goals", "planner", "worker", "mainagent", "reporter", "retester")


@dataclass(frozen=True)
class ToolSeed:
    """One built-in tool's model-facing snapshot.

    Attributes:
        key: Tool name, bound to the code handler and never renamed by config.
        desc: Top-level description shown to the model.
        schema: JSON-schema-like mapping; only ``description`` and scalar
            ``default`` values are operator-editable.
        agents: Lanes that receive the tool by default.
    """

    key: str
    desc: str = ""
    schema: Mapping[str, object] = field(default_factory=dict)
    agents: tuple[str, ...] = ()


def _seed(key: str, desc: str, agents: Iterable[str], **properties: object) -> ToolSeed:
    schema = {"type": "object", "properties": dict(properties)}
    return ToolSeed(key=key, desc=desc, schema=schema, agents=tuple(agents))


_PLANNER = ("planner",)
_WORKER = ("worker",)
_GOALS = ("goals",)
_READ = ("planner", "worker", "reporter", "retester")

DEFAULT_SEEDS: tuple[ToolSeed, ...] = (
    _seed("set_constraints", "Register an operating constraint.", _GOALS, constraints={"type": "array"}),
    _seed(
        "add_task_scope",
        "Register the authorized asset scope.",
        _GOALS + _PLANNER,
        kind={"type": "string"},
        value={"type": "string"},
        reason={"type": "string"},
    ),
    _seed("set_goals", "Submit the decomposed, verifiable goals.", _GOALS, goals={"type": "array"}),
    _seed("graph_overview", "Return the current exploration graph overview.", _PLANNER),
    _seed("get_situation", "Alias of graph_overview for the current situation.", _PLANNER),
    _seed("read_situation", "Alias of graph_overview for the current situation.", _PLANNER),
    _seed(
        "list_facts",
        "List recent exploration facts.",
        _READ,
        query={"type": "string", "default": ""},
        limit={"type": "integer", "default": 20},
    ),
    _seed("list_findings", "List findings with severity and status.", _READ, limit={"type": "integer", "default": 10}),
    _seed(
        "list_assets",
        "List scoped assets.",
        _READ,
        kind={"type": "string", "default": ""},
        limit={"type": "integer", "default": 20},
    ),
    _seed(
        "list_untested_assets",
        "List scoped assets with no coverage entry.",
        _PLANNER,
        kind={"type": "string", "default": ""},
        limit={"type": "integer", "default": 20},
    ),
    _seed("coverage", "Return the coverage ledger summary.", _PLANNER),
    _seed("list_goals", "List goals with state.", _PLANNER),
    _seed("node_detail", "Return one node with evidence and edges.", _READ, node_id={"type": "integer"}),
    _seed("todo_read", "Read the shared todolist.", _PLANNER),
    _seed("todo_write", "Replace the shared todolist.", _PLANNER, items={"type": "array"}),
    _seed(
        "list_worker_traces",
        "List executed intents that have a trace, with state and summary.",
        _PLANNER + _WORKER,
        q={"type": "string", "default": ""},
        limit={"type": "integer", "default": 50},
    ),
    _seed(
        "get_worker_trace",
        "Read one intent's step flow, filter it by keyword, or fetch step details.",
        _PLANNER + _WORKER,
        intent_id={"type": "integer"},
        q={"type": "string", "default": ""},
        step_ids={"type": "array"},
        limit={"type": "integer", "default": 50},
    ),
    _seed(
        "search_all_worker_traces",
        "Search every worker trace.",
        _PLANNER + _WORKER,
        query={"type": "string"},
        limit={"type": "integer", "default": 20},
    ),
    _seed(
        "get_intent_context",
        "Read the same-task intent's explicitly linked source facts/checkpoints, independently of the global graph window.",
        _WORKER,
        intent_id={"type": "integer", "default": 0},
        before={"type": "integer", "default": 0},
        limit={"type": "integer", "default": 16},
    ),
    _seed("get_worker_output", "Read one intent's captured output.", _PLANNER + _WORKER, intent_id={"type": "integer"}),
    _seed(
        "add_intent",
        "Queue one or more exploration directions.",
        _PLANNER,
        intents={"type": "array"},
        summary={"type": "string", "default": ""},
        priority={"type": "integer", "default": 6},
        asset_ids={"type": "array"},
    ),
    _seed(
        "steer_work",
        "Attach a steering message to one intent.",
        _PLANNER,
        intent_id={"type": "integer"},
        message={"type": "string"},
    ),
    _seed(
        "kill_work",
        "Stop one intent permanently.",
        _PLANNER,
        intent_id={"type": "integer"},
        reason={"type": "string", "default": ""},
    ),
    _seed(
        "report_planning_wait",
        "Record a validated prerequisite wait.",
        _PLANNER,
        reason={"type": "string", "default": ""},
        prerequisite={"type": "string", "default": ""},
        prerequisite_ids={"type": "array"},
        revisit_condition={"type": "string", "default": ""},
    ),
    _seed(
        "upsert_hypothesis",
        "Create, close or reopen a hypothesis; reopening needs new evidence and a reason.",
        _PLANNER,
        text={"type": "string"},
        status={"type": "string", "default": "open"},
        id={"type": "integer", "default": 0},
        direction={"type": "string", "default": ""},
        close_reason={"type": "string", "default": ""},
        new_evidence={"type": "string", "default": ""},
        reopen_reason={"type": "string", "default": ""},
    ),
    _seed("list_hypotheses", "List open and closed hypotheses.", _PLANNER),
    _seed(
        "record_capability",
        "Record an exploitation capability as held, required or closed.",
        _PLANNER,
        status={"type": "string", "default": "held"},
        holder={"type": "string"},
        verb={"type": "string"},
        object={"type": "string"},
        evidence={"type": "string"},
        confidence={"type": "string", "default": "inferred"},
        proving_ids={"type": "array"},
        asset_ids={"type": "array"},
        traffic_refs={"type": "array"},
        close_reason={"type": "string", "default": ""},
        precondition={"type": "string", "default": ""},
    ),
    _seed("list_capabilities", "List held, required and closed capabilities.", _PLANNER),
    _seed("task_brief", "Read the live task coordination snapshot.", _PLANNER + _WORKER),
    _seed(
        "lease_status",
        "List live intent claim leases for this task.",
        _PLANNER + _WORKER,
        intent_id={"type": "integer", "default": 0},
    ),
    _seed(
        "wait_for_lease",
        "Wait for one intent's claim lease, then claim it.",
        _WORKER,
        intent_id={"type": "integer"},
        max_wait_s={"type": "integer", "default": 120},
    ),
    _seed(
        "knowledge_lookup",
        "Look up ATT&CK, CWE or WSTG entries in the offline knowledge pack.",
        _PLANNER + _WORKER,
        source={"type": "string"},
        query={"type": "string"},
        limit={"type": "integer", "default": 5},
    ),
    _seed(
        "world_model_query",
        "Read-only navigation over the full world model and campaign SQLite stores.",
        _PLANNER + _WORKER,
        query={"type": "string", "default": ""},
        source={"type": "string", "default": "all"},
        target={"type": "string", "default": ""},
        limit={"type": "integer", "default": 10},
    ),
    _seed(
        "diff_identity",
        "Compare two captured exchanges made with different sessions.",
        _WORKER,
        baseline_id={"type": "string"},
        comparison_id={"type": "string"},
    ),
    _seed(
        "skill",
        "Load one named operator skill document.",
        _WORKER,
        name={"type": "string"},
        args={"type": "string", "default": ""},
    ),
    _seed(
        "ask_operator",
        "Ask the human operator for input and pause this intent until answered.",
        _WORKER,
        question={"type": "string"},
        url={"type": "string", "default": ""},
        image_path={"type": "string", "default": ""},
    ),
    _seed(
        "record_discovery_coverage",
        "Record the discovery checks required before declaring route exhaustion.",
        _PLANNER + _WORKER,
        host={"type": "string"},
        wordlist={"type": "string", "default": ""},
        entries_tested={"type": "integer", "default": 0},
        nested_paths={"type": "array"},
        parameters_tested={"type": "array"},
        method_matrix={"type": "array"},
        static_docs_js_reviewed={"type": "array"},
        surface={"type": "string", "default": ""},
    ),
    _seed(
        "discovery_coverage",
        "List stored discovery artifacts and missing checks.",
        _PLANNER,
        host={"type": "string", "default": ""},
    ),
    _seed(
        "list_planning_continuations",
        "List older incomplete planning checkpoints and blockers.",
        _PLANNER,
        before={"type": "integer", "default": 0},
        limit={"type": "integer", "default": 10},
        q={"type": "string", "default": ""},
    ),
    _seed(
        "report_finding",
        "Report a confirmed or suspected finding.",
        _PLANNER + _WORKER,
        name={"type": "string"},
        evidence={"type": "string"},
        severity={"type": "string", "default": "medium"},
    ),
    _seed(
        "prove_goal",
        "Mark a goal met with observed evidence.",
        _PLANNER,
        goal_id={"type": "integer"},
        evidence_id={"type": "integer"},
        evidence={"type": "string", "default": ""},
    ),
    _seed("finish_plan", "End this planning round.", _PLANNER, summary={"type": "string", "default": ""}),
    _seed("add_hint", "Record a hint for the next planner wake.", _PLANNER, text={"type": "string"}),
    _seed(
        "run_command",
        "Execute one command on the chosen surface: lazyown (cmd2 verb) or shell (one external argv program). "
        "All calls pass scope, guard and audit.",
        _WORKER,
        command={"type": "string"},
        surface={"type": "string", "description": "lazyown (cmd2 verb) or shell (one external argv program)"},
    ),
    _seed(
        "record_fact",
        "Write one exploration fact.",
        _WORKER,
        intent_id={"type": "integer", "default": 0},
        summary={"type": "string"},
        detail={"type": "string", "default": ""},
        evidence={"type": "string", "default": ""},
        confidence={"type": "string", "default": "observed"},
    ),
    _seed(
        "record_asset",
        "Register one scoped asset.",
        _WORKER,
        kind={"type": "string"},
        value={"type": "string"},
        detail={"type": "string", "default": ""},
    ),
    _seed(
        "record_coverage",
        "Record a coverage outcome for an asset and test.",
        _WORKER,
        asset={"type": "string"},
        test={"type": "string"},
        outcome={"type": "string"},
        evidence={"type": "string", "default": ""},
    ),
    _seed(
        "traffic_search",
        "Search captured traffic.",
        _WORKER,
        host={"type": "string"},
        query={"type": "string", "default": ""},
        limit={"type": "integer", "default": 3},
    ),
    _seed("traffic_get", "Read one traffic record.", _WORKER, id={"type": "integer"}),
    _seed(
        "traffic_signals",
        "List deterministic zero-LLM security leads from recorded HTTP traffic.",
        _WORKER,
        host={"type": "string", "default": ""},
        limit={"type": "integer", "default": 30},
    ),
    _seed("traffic_blob", "Read an oversized traffic body by hash.", _WORKER, hash={"type": "string"}),
    _seed("finish", "Finish the current worker run.", _WORKER),
) + tuple(
    ToolSeed(
        key=spec["key"],
        desc=spec["desc"],
        schema=spec["schema"],
        agents=tuple(spec["agents"]),
    )
    for spec in action_spec.seeds()
)


def default_seeds() -> tuple[ToolSeed, ...]:
    """Return the immutable built-in seed catalogue."""
    return DEFAULT_SEEDS


def seed_schema(key: str) -> Mapping[str, object] | None:
    """Return the schema declared by one built-in seed.

    Args:
        key: Tool name.

    Returns:
        The seed schema, or ``None`` when the tool is not a built-in.
    """
    for seed in DEFAULT_SEEDS:
        if seed.key == str(key or ""):
            return seed.schema
    return None


def seeds_for(agent: str) -> list[ToolSeed]:
    """Return the seeds bound to one lane.

    Args:
        agent: Lane key.

    Returns:
        The matching seeds, in catalogue order.
    """
    key = str(agent or "").strip().lower()
    return [seed for seed in DEFAULT_SEEDS if key in seed.agents]


def bindings_for(agent: str) -> set[str]:
    """Return the default tool-name bindings for one lane."""
    return {seed.key for seed in seeds_for(agent)}


def scalar_defaults(schema: Mapping[str, object] | None) -> dict[str, object]:
    """Extract scalar defaults from a schema's top-level properties.

    Args:
        schema: JSON-schema-like mapping.

    Returns:
        Mapping of property name to default for string, integer, number,
        and boolean properties.
    """
    from modules.tool_runtime import scalar_defaults as _scalar_defaults

    return _scalar_defaults(schema)


def inject_defaults(args: Mapping[str, object] | None, schema: Mapping[str, object] | None) -> dict[str, object]:
    """Merge scalar defaults into an argument mapping without overwriting values.

    Args:
        args: Model-supplied arguments.
        schema: Resolved tool schema.

    Returns:
        A new mapping with missing or empty scalar arguments filled in.
    """
    from modules.tool_runtime import apply_defaults

    return apply_defaults(args, schema)


def guarded(tool: Callable[..., object], schema: Mapping[str, object] | None = None) -> Callable[..., object]:
    """Wrap a tool handler with default injection and an exception boundary.

    Args:
        tool: Handler callable.
        schema: Resolved schema used for scalar defaults.

    Returns:
        A callable that never raises. Exceptions become a short ``error:``
        string so the model can recover instead of aborting the turn.
    """

    @functools.wraps(tool)
    def wrapper(*args: object, **kwargs: object) -> object:
        merged = inject_defaults(kwargs, schema)
        try:
            return tool(*args, **merged)
        except TypeError:
            try:
                return tool(*args, **kwargs)
            except Exception as exc:
                return f"error: {type(exc).__name__}: {exc}"[:500]
        except Exception as exc:
            return f"error: {type(exc).__name__}: {exc}"[:500]

    return wrapper


def resolve_tools(
    agent: str,
    tools: Mapping[str, Callable[..., object]],
    bindings: Iterable[str] | None = None,
    overrides: Mapping[str, Mapping[str, object]] | None = None,
) -> dict[str, Callable[..., object]]:
    """Filter and decorate a lane's tool mapping.

    Args:
        agent: Lane key.
        tools: ``{name: handler}`` assembled for the lane.
        bindings: Allowed names. ``None`` uses the lane's default bindings,
            falling back to every tool when the lane has no seeds.
        overrides: Optional ``{name: schema}`` replacements for descriptions
            and defaults.

    Returns:
        A new mapping containing only allowed tools, each wrapped by
        :func:`guarded`.
    """
    if bindings is None:
        lane = bindings_for(agent)
        bindings = lane if lane else None
    allowed = set(bindings) if bindings is not None else set(tools)
    schema_by_name = {seed.key: seed.schema for seed in DEFAULT_SEEDS}
    for name, schema in (overrides or {}).items():
        schema_by_name[str(name)] = schema
    resolved: dict[str, Callable[..., object]] = {}
    for name, tool in tools.items():
        if name not in allowed:
            continue
        resolved[name] = guarded(tool, schema_by_name.get(name))
    return resolved
