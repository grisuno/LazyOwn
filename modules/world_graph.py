"""World-model graph projection for the C2 3D explorer.

The world model is the campaign's durable state, not a live scan surface.
This module projects it without loop tasks, objectives or session-log
noise so the operator can inspect hosts, services, findings, CVE context
and every ingested BloodHound collection in one ReadMenator graph.
"""

from __future__ import annotations

from pathlib import Path

from modules.intel_fusion import build_intel_graph
from modules.world_model import read_state_dict

BASE_DIR = Path(__file__).resolve().parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"


def _service_count(hosts: dict) -> int:
    """Count service rows across every world-model host."""
    total = 0
    for host in hosts.values():
        if not isinstance(host, dict):
            continue
        services = host.get("services", {}) or {}
        if isinstance(services, dict):
            total += len(services)
        elif isinstance(services, list):
            total += len(services)
    return total


def build_world_graph(
    sessions_dir: str | Path = SESSIONS_DIR,
    payload_path: str = "payload.json",
) -> dict:
    """Build the world-model-only graph for the 3D explorer.

    Args:
        sessions_dir: Session directory holding ``world_model.json``.
        payload_path: Kept for call-site parity with the attack builder.

    Returns:
        Graph payload with ``nodes``, ``edges``, ``stats``, ``world`` and
        ``bloodhound`` keys. A missing or unreadable world model degrades
        to an empty graph instead of raising.
    """
    root = Path(str(sessions_dir))
    graph = build_intel_graph(root, campaign=False)
    world = read_state_dict(root / "world_model.json")
    hosts = world.get("hosts", {}) or {}
    if isinstance(hosts, list):
        hosts = {str(host.get("ip", idx)): host for idx, host in enumerate(hosts) if isinstance(host, dict)}
    vulnerabilities = world.get("vulnerabilities", []) or []
    credentials = world.get("credentials", []) or []
    bloodhound = world.get("bloodhound", {}) or {}
    collections = bloodhound.get("collections", {}) if isinstance(bloodhound, dict) else {}
    graph["world"] = {
        "phase": str(world.get("phase", "") or ""),
        "target": str(world.get("target", "") or ""),
        "saved_at": str(world.get("saved_at", "") or ""),
        "hosts": len(hosts),
        "services": _service_count(hosts),
        "vulnerabilities": len(vulnerabilities) if isinstance(vulnerabilities, list) else 0,
        "credentials": len(credentials) if isinstance(credentials, list) else 0,
        "bloodhound_collections": len(collections) if isinstance(collections, dict) else 0,
    }
    return graph


__all__ = ["build_world_graph", "SESSIONS_DIR"]
