"""Field sensor profile fact assembled from world-model and behavior evidence.

The lab matrix and field loop need the same sensor dimensions before a lab
recipe can inform a live handoff. This module derives a bounded profile from
the world model, the selected EDR catalogue entry, scenario fingerprint and
saved ``ss`` behavior-double-check artifacts. It never touches the network
and never raises.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from modules.beacon_mutation.longevity import SENSOR_DIMENSIONS, sensor_signature
from modules.apt_distil.fingerprint import scenario_fingerprint

DEFAULT_SESSIONS_DIR = Path("sessions")


def _task_record(task_id: str) -> dict[str, Any]:
    """Return one task record, fail-soft."""
    try:
        from modules.lazy_loop import TaskStore

        return dict(TaskStore().get(task_id) or {})
    except Exception:
        return {}


def _world_hosts(sessions_dir: Path | str | None = None) -> dict[str, Any]:
    """Load the world model hosts mapping without failing on encryption."""
    try:
        from modules.world_model import WorldModel

        return dict(WorldModel().snapshot().get("hosts") or {})
    except Exception:
        return {}


def _infer_platform(hosts: dict[str, Any], record: dict[str, Any]) -> str:
    """Guess the dominant target platform from hints and services."""
    explicit = str(
        record.get("platform") or record.get("target_platform") or os.environ.get("LAZYOWN_TARGET_PLATFORM", "") or ""
    ).lower()
    if explicit in ("windows", "linux", "macos"):
        return explicit
    votes: dict[str, int] = {"windows": 0, "linux": 0}
    for host in hosts.values():
        if not isinstance(host, dict):
            continue
        hint = str(host.get("os_hint", "") or "").lower()
        if "win" in hint:
            votes["windows"] += 1
        elif any(token in hint for token in ("linux", "unix", "deb", "ubuntu", "rhel")):
            votes["linux"] += 1
        for service in (host.get("services") or {}).values():
            name = str((service or {}).get("name", "") if isinstance(service, dict) else getattr(service, "name", "")).lower()
            if name in ("smb", "rdp", "winrm", "microsoft-ds", "netbios-ssn"):
                votes["windows"] += 1
            elif name in ("ssh", "http", "https", "mysql", "postgresql"):
                votes["linux"] += 1
    if votes["windows"] == 0 and votes["linux"] == 0:
        return "unknown"
    return max(votes, key=lambda key: (votes[key], key == "linux"))


def _behavior_artifacts(sessions_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Load recent ss CVE context artifacts carrying behavior verdicts."""
    root = Path(sessions_dir) if sessions_dir else DEFAULT_SESSIONS_DIR
    if not root.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(root.glob("ss_cve_context_*.json"))[-5:]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for service in data.get("services") or []:
            behavior = service.get("behavior") if isinstance(service, dict) else None
            if isinstance(behavior, dict):
                rows.append(
                    {
                        "host": str(service.get("host", "") or ""),
                        "port": int(service.get("port", 0) or 0),
                        "product": str(service.get("product", service.get("name", "")) or ""),
                        "verdict": str(behavior.get("verdict", "unknown") or "unknown"),
                        "confidence": float(behavior.get("confidence", 0.0) or 0.0),
                    }
                )
    return rows


def _edr_profile(record: dict[str, Any]) -> str:
    """Resolve the EDR catalogue key for a task."""
    explicit = str(record.get("edr_profile") or os.environ.get("LAZYOWN_EDR_PROFILE", "") or "").strip()
    if explicit:
        return explicit
    try:
        fp = scenario_fingerprint(record)
        value = str(fp.get("edr_profile", "") or "")
        return "" if value in ("no_edr", "none") else value
    except Exception:
        return ""


def build_sensor_profile(
    task_id: str = "",
    *,
    record: dict[str, Any] | None = None,
    hosts: dict[str, Any] | None = None,
    sessions_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Build the normalized sensor profile for a task or current campaign.

    Args:
        task_id: Optional loop task identifier.
        record: Optional preloaded task record.
        hosts: Optional preloaded world-model hosts.
        sessions_dir: Optional sessions root override.

    Returns:
        Mapping with ``dimensions``, ``sensor_signature``, ``edr_profile``,
        ``platform``, ``behavior`` and ``sources``.
    """
    task_record = dict(record) if record is not None else _task_record(task_id)
    host_map = dict(hosts) if hosts is not None else _world_hosts(sessions_dir)
    platform = _infer_platform(host_map, task_record)
    edr = _edr_profile(task_record)
    behavior = _behavior_artifacts(sessions_dir)
    contradicted = [row for row in behavior if row.get("verdict") == "contradicted"]
    sensor = edr or ("behavior-contradicted" if contradicted else ("behavior-observed" if behavior else "unknown"))
    dimensions = {key: "unknown" for key in SENSOR_DIMENSIONS}
    dimensions.update(
        {
            "technique": str(task_record.get("intent_action_kind", "") or "beacon_mutate"),
            "sensor": sensor,
            "platform": platform,
            "version": str(task_record.get("edr_version", "") or "unknown"),
            "policy": str(task_record.get("edr_policy", "") or "default"),
            "cloud_connectivity": str(task_record.get("cloud_connectivity", "") or "unknown"),
            "runtime": str(task_record.get("gym_id", "") or task_record.get("runtime", "") or "field"),
            "detection_surface": str(task_record.get("detection_surface", "") or "unknown"),
        }
    )
    profile = {
        "task_id": str(task_id or ""),
        "dimensions": dimensions,
        "sensor_signature": sensor_signature(dimensions),
        "edr_profile": edr or "no_edr",
        "platform": platform,
        "behavior": behavior[-10:],
        "contradicted_services": [row for row in behavior if row.get("verdict") == "contradicted"][-5:],
        "sources": [source for source, present in (("world_model", bool(host_map)), ("edr", bool(edr)), ("behavior", bool(behavior))) if present],
    }
    return profile


def ensure_fact(graph: Any, task_id: str = "", profile: dict[str, Any] | None = None) -> str:
    """Persist the sensor profile as one idempotent graph fact.

    Args:
        graph: ExplorationGraph carrying the task.
        task_id: Task identifier.
        profile: Optional prebuilt profile.

    Returns:
        Fact text written or already present.
    """
    data = profile or build_sensor_profile(task_id)
    text = (
        f"sensor_profile: platform={data.get('platform')} sensor={data.get('dimensions', {}).get('sensor')} "
        f"signature={data.get('sensor_signature')}"
    )
    try:
        for node in graph.list("fact"):
            if (node.meta or {}).get("subtype") == "sensor_profile":
                return str(node.text)
        graph.add_node(
            "fact",
            text,
            state="done",
            meta={
                "subtype": "sensor_profile",
                "sensor_signature": data.get("sensor_signature"),
                "dimensions": data.get("dimensions", {}),
            },
        )
    except Exception:
        pass
    return text


__all__ = [
    "DEFAULT_SESSIONS_DIR",
    "build_sensor_profile",
    "ensure_fact",
]
