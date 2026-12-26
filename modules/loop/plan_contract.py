"""Declarative plan contract: preconditions and effects over world state.

Intents may carry ``requires`` and ``effects`` predicates expressed in a tiny
read-only DSL:

    host(10.0.0.5).state>=exploited
    cred(10.0.0.5,administrator)
    session(10.0.0.5)
    service(10.0.0.5,smb)

A predicate is evaluated against the engagement world-model snapshot (never
against model prose). Preconditions that are not satisfied either pass through
in the default ``shadow`` mode or, under ``enforce``, turn into a prerequisite
subgoal intent instead of dispatching the dependent intent. Effects verified
after execution that did not materialize record a planned-versus-actual
deviation and queue a replan hint so the planner can revisit the direction.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

PREDICATE_RE = re.compile(r"^(host|cred|session|service)\((.*)\)$", re.IGNORECASE)
STATE_RE = re.compile(r"^(>=|<=|==|=|>|<)\s*([a-z0-9_]+)$", re.IGNORECASE)
STATE_RANK = {
    "unscanned": 0,
    "scanned": 1,
    "enumerated": 2,
    "exploited": 3,
    "owned": 4,
}
SERVICE_ALIASES = {
    "smb": ("smb", "microsoft-ds", "netbios-ssn", "cifs"),
    "ssh": ("ssh", "openssh"),
    "rdp": ("rdp", "ms-wbt-server", "terminal services"),
    "ldap": ("ldap", "ldaps"),
    "kerberos": ("kerberos", "kerberos-sec"),
    "http": ("http", "apache", "nginx", "iis", "tomcat"),
    "winrm": ("winrm", "wsman", "5985", "5986"),
}
MAX_PREDICATES = 16
DEFAULT_MODE = "shadow"
ENFORCE_MODE = "enforce"


@dataclass(frozen=True)
class Predicate:
    """One parsed plan-contract predicate.

    Attributes:
        raw: Original predicate text.
        kind: ``host``, ``cred``, ``session`` or ``service``.
        args: Positional arguments inside the parentheses.
        state_op: Comparison operator for ``host`` predicates.
        state_value: Expected state name for ``host`` predicates.
        error: Parse error text, empty when valid.
    """

    raw: str
    kind: str
    args: tuple[str, ...] = ()
    state_op: str = ""
    state_value: str = ""
    error: str = ""


def _config() -> dict[str, Any]:
    """Return merged plan-contract settings with shadow defaults."""
    defaults = {"enabled": True, "mode": DEFAULT_MODE}
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("plan_contract") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    mode = str(defaults.get("mode", DEFAULT_MODE) or DEFAULT_MODE).lower()
    defaults["mode"] = mode if mode in (DEFAULT_MODE, ENFORCE_MODE, "off") else DEFAULT_MODE
    return defaults


def enabled() -> bool:
    """Return whether plan-contract evaluation is active."""
    return bool(_config().get("enabled", True)) and _config().get("mode") != "off"


def enforcing() -> bool:
    """Return whether unmet preconditions gate dispatch."""
    return enabled() and _config().get("mode") == ENFORCE_MODE


def parse_predicate(raw: str) -> Predicate:
    """Parse one predicate expression.

    Args:
        raw: Predicate text such as ``host(10.0.0.1).state>=exploited``.

    Returns:
        Parsed :class:`Predicate`; ``error`` is non-empty when invalid.
    """
    text = str(raw or "").strip()
    if not text:
        return Predicate(raw=text, kind="", error="empty predicate")
    normalized = text.replace(" ", "")
    if normalized.lower().startswith("host("):
        close = normalized.find(")")
        if close == -1:
            return Predicate(raw=text, kind="host", error="missing ')' in host predicate")
        host = normalized[5:close].strip("'\"")
        tail = normalized[close + 1 :].lower()
        if not tail.startswith(".state"):
            return Predicate(raw=text, kind="host", args=(host,), error="host predicate requires .state comparison")
        match = STATE_RE.match(tail[len(".state") :])
        if not match:
            return Predicate(raw=text, kind="host", args=(host,), error="invalid state comparison")
        op, state = match.group(1), match.group(2).lower()
        if state not in STATE_RANK:
            return Predicate(raw=text, kind="host", args=(host,), error=f"unknown host state: {state}")
        if not host:
            return Predicate(raw=text, kind="host", error="host predicate needs a host")
        return Predicate(raw=text, kind="host", args=(host,), state_op=op, state_value=state)
    match = PREDICATE_RE.match(normalized)
    if not match:
        return Predicate(raw=text, kind="", error=f"unknown predicate syntax: {text[:60]}")
    kind = match.group(1).lower()
    args = tuple(part.strip("'\"") for part in match.group(2).split(",") if part.strip())
    if kind in ("cred", "service") and len(args) != 2:
        return Predicate(raw=text, kind=kind, error=f"{kind} predicate needs two arguments")
    if kind == "session" and len(args) != 1:
        return Predicate(raw=text, kind=kind, error="session predicate needs one host argument")
    if any(not arg for arg in args):
        return Predicate(raw=text, kind=kind, error="predicate arguments cannot be empty")
    return Predicate(raw=text, kind=kind, args=args)


def _snapshot_of(world: Any) -> dict[str, Any]:
    """Return a plain world snapshot from a mapping or model object."""
    if isinstance(world, Mapping):
        return dict(world)
    try:
        return dict(world.snapshot() or {})
    except Exception:
        return {}


def _host_entry(snapshot: Mapping[str, Any], host: str) -> Mapping[str, Any]:
    """Return the host mapping for *host*, tolerating case differences."""
    hosts = snapshot.get("hosts") if isinstance(snapshot.get("hosts"), Mapping) else {}
    wanted = str(host or "").strip().lower()
    for ip, entry in hosts.items():
        if str(ip).strip().lower() == wanted and isinstance(entry, Mapping):
            return entry
    return {}


def host_rank(host: str, snapshot: Mapping[str, Any]) -> int:
    """Return the numeric engagement rank of *host* in a snapshot."""
    entry = _host_entry(snapshot, host)
    state = str(entry.get("state", "") or "").lower()
    if state in STATE_RANK:
        return STATE_RANK[state]
    try:
        return int(state)
    except ValueError:
        return 0


def _compare(actual: int, op: str, expected: int) -> bool:
    """Evaluate an integer comparison operator."""
    return {
        ">=": actual >= expected,
        "<=": actual <= expected,
        ">": actual > expected,
        "<": actual < expected,
        "==": actual == expected,
        "=": actual == expected,
    }.get(op, False)


def _services(entry: Mapping[str, Any]) -> list[str]:
    """Return lowercased service names/products recorded on a host entry."""
    raw = entry.get("services")
    rows: list[Any] = []
    if isinstance(raw, Mapping):
        rows = list(raw.values())
    elif isinstance(raw, (list, tuple)):
        rows = list(raw)
    names: list[str] = []
    for item in rows:
        if isinstance(item, Mapping):
            text = " ".join(str(item.get(key, "") or "") for key in ("name", "product", "version"))
        else:
            text = str(item or "")
        if text.strip():
            names.append(text.lower())
    return names


def _cred_matches(snapshot: Mapping[str, Any], host: str, user: str) -> bool:
    """Return whether a credential for *user* on *host* is recorded."""
    wanted_host = str(host or "").strip().lower()
    wanted_user = str(user or "").strip().lower()
    creds = snapshot.get("credentials")
    rows = creds if isinstance(creds, (list, tuple)) else []
    for entry in rows:
        if isinstance(entry, Mapping):
            value = str(entry.get("value", "") or "")
            cred_host = str(entry.get("host", "") or "").strip().lower()
        else:
            value = str(entry or "")
            cred_host = ""
        ident = value.split(":", 1)[0].strip().lower()
        if ident == wanted_user and (not cred_host or not wanted_host or cred_host == wanted_host):
            return True
    if wanted_host:
        facts = snapshot.get("facts")
        candidates = facts.values() if isinstance(facts, Mapping) else (facts or [])
        for fact in candidates:
            text = str(fact.get("text", "") if isinstance(fact, Mapping) else fact or "").lower()
            if wanted_user in text and wanted_host in text and "cred" in text:
                return True
    return False


def evaluate(predicate: str | Predicate, world: Any) -> dict[str, Any]:
    """Evaluate one predicate against a world snapshot.

    Args:
        predicate: Raw predicate text or parsed :class:`Predicate`.
        world: World-model snapshot mapping or model object.

    Returns:
        ``{"ok", "predicate", "kind", "reason"}``; parse errors fail closed.
    """
    parsed = predicate if isinstance(predicate, Predicate) else parse_predicate(predicate)
    if parsed.error:
        return {"ok": False, "predicate": parsed.raw, "kind": parsed.kind, "reason": parsed.error}
    snapshot = _snapshot_of(world)
    if parsed.kind == "host":
        target_rank = STATE_RANK.get(parsed.state_value, 0)
        actual = host_rank(parsed.args[0], snapshot)
        ok = _compare(actual, parsed.state_op, target_rank)
        return {
            "ok": ok,
            "predicate": parsed.raw,
            "kind": parsed.kind,
            "reason": "" if ok else f"host {parsed.args[0]} rank {actual} does not satisfy {parsed.state_op}{parsed.state_value}",
        }
    if parsed.kind == "session":
        ok = host_rank(parsed.args[0], snapshot) >= STATE_RANK["exploited"]
        return {
            "ok": ok,
            "predicate": parsed.raw,
            "kind": parsed.kind,
            "reason": "" if ok else f"no session observed on host {parsed.args[0]}",
        }
    if parsed.kind == "service":
        entry = _host_entry(snapshot, parsed.args[0])
        wanted = parsed.args[1].lower()
        aliases = SERVICE_ALIASES.get(wanted, (wanted,))
        names = _services(entry)
        ok = any(alias in name for name in names for alias in aliases)
        return {
            "ok": ok,
            "predicate": parsed.raw,
            "kind": parsed.kind,
            "reason": "" if ok else f"service {parsed.args[1]} not observed on host {parsed.args[0]}",
        }
    if parsed.kind == "cred":
        ok = _cred_matches(snapshot, parsed.args[0], parsed.args[1])
        return {
            "ok": ok,
            "predicate": parsed.raw,
            "kind": parsed.kind,
            "reason": "" if ok else f"no credential for {parsed.args[1]} on host {parsed.args[0]}",
        }
    return {"ok": False, "predicate": parsed.raw, "kind": parsed.kind, "reason": "unsupported predicate"}


def _as_list(raw: Any) -> list[str]:
    """Normalize a predicate argument (string or iterable) to text rows."""
    if raw is None:
        return []
    if isinstance(raw, str):
        value = raw.strip()
        if not value:
            return []
        if value.startswith("["):
            try:
                import json

                loaded = json.loads(value)
                if isinstance(loaded, list):
                    return [str(item).strip() for item in loaded if str(item).strip()]
            except Exception:
                pass
        return [value]
    if isinstance(raw, (list, tuple, set, frozenset)):
        return [str(item).strip() for item in raw if str(item).strip()]
    return [str(raw).strip()] if str(raw).strip() else []


def intent_requirements(intent: Any) -> tuple[list[str], list[str]]:
    """Return ``(requires, effects)`` from an intent node or mapping."""
    meta = getattr(intent, "meta", None)
    if not isinstance(meta, Mapping):
        meta = intent.get("meta") if isinstance(intent, Mapping) else None
        meta = meta if isinstance(meta, Mapping) else {}
    requires = _as_list(meta.get("requires") or meta.get("preconditions"))
    effects = _as_list(meta.get("effects") or meta.get("postconditions"))
    return requires[:MAX_PREDICATES], effects[:MAX_PREDICATES]


def check_requirements(intent: Any, world: Any) -> dict[str, Any]:
    """Evaluate every precondition of one intent.

    Args:
        intent: Intent node or mapping with ``meta.requires``.
        world: World snapshot mapping or model object.

    Returns:
        ``{"ok", "checked", "missing": [evaluation rows]}``.
    """
    requires, _effects = intent_requirements(intent)
    rows = [evaluate(item, world) for item in requires]
    missing = [row for row in rows if not row["ok"]]
    return {"ok": not missing, "checked": len(rows), "missing": missing}


def validate_plan(intents: Iterable[Any], world: Any) -> dict[str, Any]:
    """Validate preconditions for a batch of intents.

    Args:
        intents: Intent nodes or mappings with ``text`` and optional meta.
        world: World snapshot mapping or model object.

    Returns:
        Mapping with ``total``, ``ok``, ``blocked`` per-intent rows and
        ``missing`` predicate count.
    """
    blocked: list[dict[str, Any]] = []
    count = 0
    for intent in intents or []:
        count += 1
        text = str(getattr(intent, "text", "") or (intent.get("text") if isinstance(intent, Mapping) else ""))
        verdict = check_requirements(intent, world)
        if not verdict["ok"]:
            blocked.append({"intent": text[:160], "missing": verdict["missing"]})
    return {
        "total": count,
        "ok": not blocked,
        "blocked": blocked,
        "missing": sum(len(row["missing"]) for row in blocked),
    }


def _subgoal_text(evaluation: Mapping[str, Any]) -> str:
    """Build a prerequisite subgoal summary for one unmet predicate."""
    parsed = parse_predicate(str(evaluation.get("predicate", "")))
    if parsed.kind == "host":
        return f"satisfy prerequisite host {parsed.args[0]} state {parsed.state_op}{parsed.state_value}"
    if parsed.kind == "cred":
        return f"obtain credential for {parsed.args[1]} on host {parsed.args[0]}"
    if parsed.kind == "session":
        return f"establish a session on host {parsed.args[0]}"
    if parsed.kind == "service":
        return f"confirm service {parsed.args[1]} on host {parsed.args[0]}"
    return f"satisfy prerequisite {str(evaluation.get('predicate', ''))[:120]}"


def _queue_subgoal(planner: Any, evaluation: Mapping[str, Any], priority: int) -> int:
    """Queue a prerequisite intent if absent, returning its node id or 0."""
    summary = _subgoal_text(evaluation)
    graph = planner.graph
    for node in graph.list("intent"):
        if node.text.strip().lower() == summary.lower() and node.state in ("pending", "open", "running"):
            return int(node.node_id)
    try:
        node = graph.add_node("intent", summary, priority=max(1, min(10, int(priority or 6))), meta={"subgoal": True})
    except Exception:
        return 0
    try:
        planner.activity.emit(
            "planner",
            "plan_contract",
            f"subgoal #{node.node_id} queued for unmet precondition: {evaluation.get('reason', '')[:120]}",
            intent_id=node.node_id,
        )
    except Exception:
        pass
    return int(node.node_id)


def gate_intent(planner: Any, world: Any, text: str, requires: Any, priority: int = 6) -> str:
    """Apply the contract to a candidate intent before it is queued.

    Args:
        planner: Planner object exposing ``graph`` and ``activity``.
        world: World snapshot or model object.
        text: Intent summary.
        requires: Raw predicate list/string.
        priority: Candidate priority used for any subgoal.

    Returns:
        Empty string when the intent may be queued; otherwise a model-facing
        refusal/subgoal message.
    """
    if not enabled():
        return ""
    predicates = _as_list(requires)[:MAX_PREDICATES]
    if not predicates:
        return ""
    evaluations = [evaluate(item, world) for item in predicates]
    missing = [row for row in evaluations if not row["ok"]]
    if not missing:
        return ""
    summary = "; ".join(str(row["reason"]) for row in missing[:3])
    if not enforcing():
        try:
            planner.activity.emit(
                "planner",
                "plan_contract",
                f"shadow precondition miss for {str(text)[:100]}: {summary[:180]}",
            )
        except Exception:
            pass
        return ""
    subgoals = [_queue_subgoal(planner, row, priority) for row in missing]
    created = [f"#{node_id}" for node_id in subgoals if node_id]
    try:
        from modules.lazy_deviations import DeviationLedger

        DeviationLedger().record(
            f"loop:{getattr(planner, 'task_id', '')}",
            str(text),
            f"subgoal {', '.join(created) or 'unavailable'}",
            f"unmet precondition: {summary[:200]}",
            source="plan_contract",
        )
    except Exception:
        pass
    return (
        f"deferred: prerequisite(s) unmet ({summary[:180]}); queued subgoal "
        f"{', '.join(created) or 'hint'} and retry after it settles"
    )


def verify_effects(
    task_id: str,
    intent: Any,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    *,
    record_deviation: bool = True,
) -> dict[str, Any]:
    """Verify that declared effects materialized after intent execution.

    Args:
        task_id: Loop task identifier.
        intent: Intent node or mapping carrying ``meta.effects``.
        before: World snapshot before execution (unused for absolute checks).
        after: World snapshot after execution.
        record_deviation: Also append a deviation and replan hint.

    Returns:
        ``{"ok", "checked", "missing"}``; no effects is trivially ok.
    """
    _requires, effects = intent_requirements(intent)
    if not effects:
        return {"ok": True, "checked": 0, "missing": []}
    snapshot = _snapshot_of(after)
    rows = [evaluate(item, snapshot) for item in effects]
    missing = [row for row in rows if not row["ok"]]
    result = {"ok": not missing, "checked": len(rows), "missing": missing}
    if missing and record_deviation:
        text = str(getattr(intent, "text", "") or (intent.get("text") if isinstance(intent, Mapping) else ""))
        try:
            from modules.lazy_deviations import DeviationLedger

            DeviationLedger().record(
                f"loop:{task_id}",
                f"effects {', '.join(effects)}",
                f"missing {', '.join(str(row['predicate']) for row in missing)}",
                f"declared effect absent after {text[:120]}",
                source="plan_contract",
            )
        except Exception:
            pass
    return result


def replan_hint(result: Mapping[str, Any]) -> str:
    """Render a bounded replan hint from a failed effect verification."""
    missing = result.get("missing") or []
    if not missing:
        return ""
    predicates = ", ".join(str(row.get("predicate", "")) for row in missing[:4])
    return f"plan contract: declared effect(s) not observed ({predicates}); re-plan this direction"


__all__ = [
    "DEFAULT_MODE",
    "ENFORCE_MODE",
    "MAX_PREDICATES",
    "Predicate",
    "check_requirements",
    "enabled",
    "enforcing",
    "evaluate",
    "gate_intent",
    "host_rank",
    "intent_requirements",
    "parse_predicate",
    "replan_hint",
    "validate_plan",
    "verify_effects",
]
