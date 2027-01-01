"""Pure attack-surface helpers (no cmd2): discovery targets, confirm parsing.

Used by the ``surface`` CommandSet and unit-tested without the shell.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent


def default_sessions_dir() -> Path:
    """Return the sessions root, honouring ``LAZYOWN_SESSIONS_DIR``."""
    raw = str(os.environ.get("LAZYOWN_SESSIONS_DIR", "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return BASE_DIR / "sessions"


SESSIONS_DIR = default_sessions_dir()

_IPV4_RE = re.compile(r"^(\d{1,3})(\.\d{1,3}){3}$")


def is_ipv4(value: str) -> bool:
    """Return True for dotted-quad IPv4 literals with 0-255 octets."""
    match = _IPV4_RE.match((value or "").strip())
    if not match:
        return False
    return all(0 <= int(octet) <= 255 for octet in match.group(0).split("."))


def parse_confirm(answer: str) -> bool:
    """Return True for an affirmative scan confirmation answer."""
    return (answer or "").strip().lower() in ("y", "yes")


def discovery_targets(sessions_dir: str | Path | None = None) -> list[str]:
    """List every discovery IP across the sessions discovery files."""
    root = Path(str(sessions_dir)) if sessions_dir is not None else default_sessions_dir()
    paths = [root / "hostsdiscovery.txt"] + sorted(root.glob("hosts_*_discovery.txt"))
    out: list[str] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            ip = line.strip()
            if ip and is_ipv4(ip) and ip not in out:
                out.append(ip)
    return sorted(out)


def write_world_model_hosts(document: dict, sessions: str | Path) -> int:
    """Append unknown estorides host IPs to world_model.json hosts."""
    from modules.world_model import read_state_dict, write_state_dict

    path = Path(str(sessions)) / "world_model.json"
    world = read_state_dict(path)
    if not isinstance(world, dict):
        world = {}
    hosts = world.get("hosts", {}) or {}
    as_list = isinstance(hosts, list)
    known: set[str] = set()
    if as_list:
        for entry in hosts:
            if isinstance(entry, dict) and entry.get("ip"):
                known.add(str(entry["ip"]))
    else:
        known = set(map(str, hosts))
    added = 0
    for node in document.get("nodes", []) or []:
        if not isinstance(node, dict) or node.get("kind") != "host":
            continue
        ip = str(node.get("value", ""))
        if not is_ipv4(ip) or ip in known:
            continue
        record = {"ip": ip, "state": "estorides", "os_hint": "", "services": {}, "source": "estorides"}
        if as_list:
            hosts.append(record)
        else:
            hosts[ip] = record
        known.add(ip)
        added += 1
    if added:
        world["hosts"] = hosts
        write_state_dict(path, world)
    return added


_OSINT_KINDS = frozenset({"vehicle", "person", "phone", "org", "email", "url", "asn", "mac", "finding"})
_OSINT_MAX_ENTITIES = 2000
_OSINT_MAX_EDGES = 5000


def write_world_model_intel(document: dict, sessions: str | Path) -> dict[str, int]:
    """Persist estorides OSINT nodes/edges in the allowlisted ``osint`` section.

    Merges by ``(kind, value)`` across calls (unioning sources), keeps hosts
    out of this section (they belong to ``hosts``) and caps growth. Never
    raises; returns counts for the caller's summary.
    """
    from modules.world_model import read_state_dict, write_state_dict

    path = Path(str(sessions)) / "world_model.json"
    world = read_state_dict(path)
    if not isinstance(world, dict):
        world = {}
    section = world.get("osint")
    if not isinstance(section, dict):
        section = {}
    entities = section.get("entities") if isinstance(section.get("entities"), list) else []
    edges = section.get("edges") if isinstance(section.get("edges"), list) else []
    initial_edges = len(edges)
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for item in entities:
        if isinstance(item, dict) and item.get("value"):
            by_key[(str(item.get("kind", "intel")), str(item["value"]).lower())] = item

    added = merged = 0
    for node in document.get("nodes", []) or []:
        if not isinstance(node, dict):
            continue
        kind = str(node.get("kind", "intel"))
        if kind == "host":
            continue
        value = str(node.get("value", "")).strip()
        if not value:
            continue
        key = (kind, value.lower())
        sources = [str(s) for s in (node.get("sources") or []) if s]
        if key in by_key:
            rec = by_key[key]
            if "estorides" not in (rec.get("sources") or []):
                rec.setdefault("sources", []).append("estorides")
            for src in sources:
                if src not in rec["sources"]:
                    rec["sources"].append(src)
            for attr in ("confidence", "description", "relation"):
                if node.get(attr) and not rec.get(attr):
                    rec[attr] = node[attr]
            merged += 1
        elif len(by_key) < _OSINT_MAX_ENTITIES:
            rec = {
                "kind": kind,
                "etype": str(node.get("etype", "")),
                "value": value,
                "label": str(node.get("label", value))[:200],
                "sources": sources or ["estorides"],
                "attrs": {
                    k: v for k, v in (node.get("attrs") or {}).items()
                    if isinstance(v, (str, int, float, bool))
                } if isinstance(node.get("attrs"), dict) else {},
            }
            by_key[key] = rec
            entities.append(rec)
            added += 1

    known_edges = {
        (str(e.get("source_value", "")).lower(), str(e.get("target_value", "")).lower(),
         str(e.get("type", "")))
        for e in edges if isinstance(e, dict)
    }
    for edge in document.get("edges", []) or []:
        if not isinstance(edge, dict) or len(edges) >= _OSINT_MAX_EDGES:
            continue
        rec = {
            "source_kind": str(edge.get("source_kind", "intel")),
            "source_value": str(edge.get("source_value", "")),
            "target_kind": str(edge.get("target_kind", "intel")),
            "target_value": str(edge.get("target_value", "")),
            "type": str(edge.get("type", "related")),
            "evidence": str(edge.get("evidence", "estorides"))[:200],
        }
        if not rec["source_value"] or not rec["target_value"]:
            continue
        key = (rec["source_value"].lower(), rec["target_value"].lower(), rec["type"])
        if key in known_edges:
            continue
        known_edges.add(key)
        edges.append(rec)

    if added or merged or len(edges) > initial_edges:
        section["entities"] = entities
        section["edges"] = edges
        section["updated_at"] = time.time()
        world["osint"] = section
        write_state_dict(path, world)
    return {"entities_added": added, "entities_merged": merged, "edges": len(edges)}


__all__ = [
    "default_sessions_dir",
    "discovery_targets",
    "is_ipv4",
    "parse_confirm",
    "write_world_model_hosts",
    "write_world_model_intel",
]
