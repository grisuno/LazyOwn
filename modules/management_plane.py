"""Management-plane discovery and guarded channel-reuse proposals.

Defender-side management tools (Velociraptor, Wazuh, SCCM, Intune, osquery)
form a living-off-trusted-management surface. Discovery is passive: the
planner reads services/banners/beacon metadata and records one verified
``management_plane`` fact. Reusing that trusted channel is OFF by default
and, when enabled, always requires the hard chain-approval gate.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

TOOLS: dict[str, dict[str, Any]] = {
    "velociraptor": {
        "aliases": ("velociraptor", "velocidrone", "velociraptor.exe", "vql"),
        "ports": (8889,),
        "description": "Velociraptor DFIR agent/collector",
    },
    "wazuh": {
        "aliases": ("wazuh", "wazuh-agent", "wazuh-manager", "ossec"),
        "ports": (1514, 1515, 55000),
        "description": "Wazuh SIEM/agent",
    },
    "sccm": {
        "aliases": ("sccm", "configmgr", "configuration manager", "ccmexec", "sms_agent"),
        "ports": (8530, 8531),
        "description": "Microsoft Endpoint Configuration Manager",
    },
    "intune": {
        "aliases": ("intune", "microsoft intune", "mdm", "intunewin"),
        "ports": (),
        "description": "Microsoft Intune MDM",
    },
    "osquery": {
        "aliases": ("osquery", "osqueryd", "osqueryi", "kolide", "fleetdm", "fleet"),
        "ports": (),
        "description": "osquery endpoint visibility agent",
    },
}
ALLOWED_TOOLS = tuple(TOOLS.keys())
DEFAULT_PRIORITY = 8


def _config() -> dict[str, Any]:
    """Return merged management-plane settings (discovery ON, reuse OFF)."""
    defaults = {"enabled": True, "reuse": False, "priority": DEFAULT_PRIORITY}
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("management_plane") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    defaults["reuse"] = bool(defaults.get("reuse", False))
    try:
        defaults["priority"] = max(1, min(10, int(defaults.get("priority", DEFAULT_PRIORITY) or DEFAULT_PRIORITY)))
    except (TypeError, ValueError):
        defaults["priority"] = DEFAULT_PRIORITY
    return defaults


def discovery_enabled() -> bool:
    """Return whether passive management-plane discovery is enabled."""
    return bool(_config().get("enabled", True))


def reuse_enabled() -> bool:
    """Return whether reusing a verified management channel is permitted."""
    cfg = _config()
    return bool(cfg.get("enabled", True)) and bool(cfg.get("reuse", False))


def detect_from_text(text: str) -> list[dict[str, Any]]:
    """Detect management tools mentioned in one text blob.

    Args:
        text: Combined service/banner/beacon metadata text.

    Returns:
        Matching rows with ``tool``, ``evidence`` and ``confidence``.
    """
    haystack = str(text or "").lower()
    if not haystack.strip():
        return []
    found: list[dict[str, Any]] = []
    for tool, spec in TOOLS.items():
        for alias in spec.get("aliases", ()):
            if str(alias).lower() in haystack:
                found.append(
                    {
                        "tool": tool,
                        "evidence": f"metadata mentions {alias}",
                        "confidence": 0.9 if alias == tool else 0.75,
                        "description": spec.get("description", ""),
                    }
                )
                break
    return found


def _service_rows(services: Any) -> list[dict[str, Any]]:
    """Normalize a services container into row mappings."""
    if isinstance(services, Mapping):
        raw = services.values()
    elif isinstance(services, Iterable) and not isinstance(services, (str, bytes)):
        raw = services
    else:
        raw = []
    rows: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, Mapping):
            rows.append(dict(item))
        elif item:
            rows.append({"name": str(item)})
    return rows


def detect_from_services(services: Any, extra_text: str = "") -> list[dict[str, Any]]:
    """Detect management tools from a host's services and extra text.

    Args:
        services: Service mapping/list/strings from enumeration or a beacon.
        extra_text: Additional banner/version/note text.

    Returns:
        Unique tool detections with ``tool``, ``evidence`` and ``confidence``.
    """
    parts = [str(extra_text or "")]
    for row in _service_rows(services):
        for key in ("name", "product", "version", "banner", "service", "command"):
            if row.get(key):
                parts.append(str(row.get(key)))
        for port_key in ("port", "dst_port"):
            port = row.get(port_key)
            if port:
                try:
                    port_num = int(port)
                except (TypeError, ValueError):
                    continue
                for tool, spec in TOOLS.items():
                    if port_num in spec.get("ports", ()):
                        parts.append(tool)
    detections = detect_from_text(" ".join(parts))
    unique: dict[str, dict[str, Any]] = {}
    for row in detections:
        unique.setdefault(row["tool"], row)
    return [unique[tool] for tool in ALLOWED_TOOLS if tool in unique]


def detect_from_snapshot(snapshot: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Passively detect management tools across a world-model snapshot.

    Args:
        snapshot: Mapping with ``hosts`` (each host may carry services,
            notes, banners and explicit ``management_plane`` metadata) and
            optional top-level ``facts``/``beacons``.

    Returns:
        Detection rows with ``host``, ``tool``, ``evidence`` and ``confidence``.
    """
    hosts = (snapshot or {}).get("hosts") if isinstance(snapshot, Mapping) else None
    rows: list[dict[str, Any]] = []
    if not isinstance(hosts, Mapping):
        return rows
    for host, entry in hosts.items():
        if not isinstance(entry, Mapping):
            continue
        extra_parts: list[str] = []
        for note in entry.get("notes") or []:
            extra_parts.append(str(note))
        for key in ("banner", "os_hint", "management_plane"):
            value = entry.get(key)
            if isinstance(value, (list, tuple)):
                extra_parts.extend(str(item) for item in value)
            elif value:
                extra_parts.append(str(value))
        cloud = entry.get("cloud_metadata")
        if isinstance(cloud, Mapping):
            extra_parts.extend(f"{key}={value}" for key, value in cloud.items())
        for row in detect_from_services(entry.get("services"), " ".join(extra_parts)):
            rows.append({"host": str(host), **row})
    for beacon in (snapshot or {}).get("beacons") or []:
        if not isinstance(beacon, Mapping):
            continue
        host = str(beacon.get("host", "") or beacon.get("client_id", "") or "")
        extra = " ".join(
            str(beacon.get(key, "") or "") for key in ("product", "service", "process", "command", "metadata")
        )
        for row in detect_from_services(beacon.get("services"), extra):
            rows.append({"host": host, **row})
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        unique.setdefault((row["host"], row["tool"]), row)
    return list(unique.values())


def build_fact(graph: Any, task_id: str = "", snapshot: Mapping[str, Any] | None = None) -> str:
    """Create one verified ``management_plane`` fact from passive evidence.

    Args:
        graph: Exploration graph owning the task.
        task_id: Task identifier.
        snapshot: Optional world snapshot; loaded from the world model when None.

    Returns:
        Fact text when a management plane was found or already recorded,
        empty when discovery is disabled or nothing matched.
    """
    if not discovery_enabled() or graph is None:
        return ""
    try:
        for node in graph.list("fact"):
            if str((node.meta or {}).get("subtype", "")) == "management_plane":
                return str(node.text)
    except Exception:
        pass
    if snapshot is None:
        try:
            from modules.loop import credit

            snapshot = credit.snapshot_world()
        except Exception:
            snapshot = {}
    rows = detect_from_snapshot(snapshot)
    if not rows:
        return ""
    tools = sorted({row["tool"] for row in rows})
    hosts = sorted({row["host"] for row in rows if row.get("host")})
    evidence = "; ".join(f"{row['host']}:{row['tool']} ({row['evidence']})" for row in rows[:6])
    text = f"management_plane: tools={','.join(tools)} hosts={','.join(hosts[:8])}"
    try:
        graph.add_node(
            "fact",
            text,
            state="done",
            meta={
                "subtype": "management_plane",
                "task_id": str(task_id or ""),
                "tools": tools,
                "hosts": hosts,
                "evidence": evidence,
                "verified": bool(evidence),
                "confidence": max(float(row.get("confidence", 0.0) or 0.0) for row in rows),
                "source": "enum_or_beacon",
            },
        )
    except Exception:
        pass
    return text


def sync_fact(task_id: str, graph: Any, snapshot: Mapping[str, Any] | None = None) -> str:
    """Passive discovery entry point for the planner."""
    return build_fact(graph, task_id=task_id, snapshot=snapshot)


def verified_facts(graph: Any) -> list[Any]:
    """Return management-plane facts carrying captured evidence."""
    if graph is None:
        return []
    try:
        nodes = graph.list("fact")
    except Exception:
        return []
    return [
        node
        for node in nodes
        if str((node.meta or {}).get("subtype", "")) == "management_plane"
        and bool((node.meta or {}).get("verified"))
        and str((node.meta or {}).get("evidence", "")).strip()
    ]


def approval_gate_ready() -> bool:
    """Return whether the hard chain-approval module is available."""
    try:
        from modules import chain_approval

        return callable(getattr(chain_approval, "command_fingerprint", None))
    except Exception:
        return False


def plan_candidates(graph: Any, target: str = "") -> list[dict[str, Any]]:
    """Propose trusted-management-channel reuse intents for the planner.

    Requires a verified fact, ``reuse`` enabled and the hard chain-approval
    gate available. Returns at most one candidate per detected tool/host.

    Args:
        graph: Exploration graph with the task fact.
        target: Resolved task target (used to prefer matching host facts).

    Returns:
        Candidate mappings ``{summary, tool, host, priority, requires_approval,
        evidence, source}``; empty unless every gate passes.
    """
    if not reuse_enabled() or not approval_gate_ready():
        return []
    candidates: list[dict[str, Any]] = []
    priority = int(_config().get("priority", DEFAULT_PRIORITY) or DEFAULT_PRIORITY)
    for fact in verified_facts(graph):
        meta = fact.meta or {}
        tools = list(meta.get("tools") or [])
        hosts = list(meta.get("hosts") or [])
        if not tools:
            continue
        ordered_hosts = sorted(hosts, key=lambda host: (str(host) != str(target), str(host)))
        host = ordered_hosts[0] if ordered_hosts else str(target or "")
        for tool in tools:
            summary = (
                f"reuse trusted management channel {tool} on {host or 'target'} "
                "to execute an approved task (requires chain_approval)"
            )
            candidates.append(
                {
                    "summary": summary,
                    "tool": tool,
                    "host": host,
                    "priority": priority,
                    "requires_approval": "chain_approval",
                    "evidence": list(meta.get("evidence", "").split("; ")[:4]),
                    "source": "management_plane",
                    "fact_id": int(getattr(fact, "node_id", 0) or 0),
                }
            )
    return candidates


__all__ = [
    "ALLOWED_TOOLS",
    "DEFAULT_PRIORITY",
    "TOOLS",
    "approval_gate_ready",
    "build_fact",
    "detect_from_services",
    "detect_from_snapshot",
    "detect_from_text",
    "discovery_enabled",
    "plan_candidates",
    "reuse_enabled",
    "sync_fact",
    "verified_facts",
]
