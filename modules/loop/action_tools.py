"""Safe worker action helpers for loop skills, experiments, flags and pivots.

Pure, injected-I/O service functions backing the worker tools that extend
the agent beyond shell commands: skill planning, experiment logging, flag
capture, tool-install planning and pivot/beacon state inspection. Functions
never execute target or operator commands; execution stays in the worker's
guard-enforced ``run_command`` path.
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from modules.loop import paths

SKILL_PLAN_SCHEMA = "loop-skill-plan/v1"
EXPERIMENT_FILE = "experiments.jsonl"
FLAG_FILE = "flags.jsonl"
EXPERIMENT_STATUSES = frozenset({"planned", "running", "done", "failed", "inconclusive"})
PIVOT_ACCESS_TYPES = frozenset({"ssh", "winrm", "psexec", "smb", "rdp", "chisel", "ligolo"})
MAX_PROMPT_FIELD = 200
MAX_LIST_LIMIT = 200
MAX_PLAN_LIMIT = 8
DEFAULT_LIST_LIMIT = 50
_FLAG_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9_]{1,31})\{([^{}\s]{4,200})\}")
_FLAG_TRAILING = ".,;:"


def extract_flags(text: str, limit: int = 20) -> list[str]:
    """Extract flag-shaped tokens (``PREFIX{...}``) from evidence text.

    Args:
        text: Raw command, capture or beacon output.
        limit: Maximum flags returned, clamped to 1..200.

    Returns:
        Unique flag strings in first-seen order.
    """
    cap = max(1, min(MAX_LIST_LIMIT, int(limit or 20)))
    seen: set[str] = set()
    out: list[str] = []
    for match in _FLAG_RE.finditer(str(text or "")):
        candidate = match.group(0).rstrip(_FLAG_TRAILING)
        if len(candidate) > 260 or candidate in seen:
            continue
        seen.add(candidate)
        out.append(candidate)
        if len(out) >= cap:
            break
    return out


def _append_jsonl(name: str, row: dict[str, Any]) -> Path:
    """Append one JSON row under the loop store with a process lock.

    Args:
        name: Store filename contained in ``paths.STORE_DIR``.
        row: JSON-serialisable mapping.

    Returns:
        The destination file path.
    """
    from core.atomic_store import file_lock

    path = paths.store_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    paths.restrict_file(path)
    return path


def _read_jsonl(name: str, limit: int = MAX_LIST_LIMIT) -> list[dict[str, Any]]:
    """Read recent JSON rows from a loop store file ignoring malformed lines.

    Args:
        name: Store filename contained in ``paths.STORE_DIR``.
        limit: Maximum rows returned, newest first.

    Returns:
        Parsed mappings newest first.
    """
    try:
        path = paths.store_path(name)
    except ValueError:
        return []
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                item = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    except OSError:
        return []
    cap = max(1, min(MAX_LIST_LIMIT, int(limit or DEFAULT_LIST_LIMIT)))
    return list(reversed(rows[-cap:]))


def skill_plan(
    phase: str = "",
    target: str = "",
    service: str = "",
    goal: str = "",
    lab: str = "",
    limit: int = 4,
) -> dict[str, Any]:
    """Return enabled skill packs and grounded chain proposals for a context.

    Args:
        phase: Kill-chain phase filter (empty matches every enabled pack).
        target: In-scope target host used to propose runnable chains.
        service: Observed service token or comma-separated service list.
        goal: Operator goal text used for keyword matching.
        lab: Lab or gym scenario identifier (implies lab context).
        limit: Maximum proposals returned, clamped to 1..8.

    Returns:
        JSON-safe plan mapping with schema, enabled packs, packs and
        proposals; never raises on registry failures.
    """
    from modules.loop import skills
    from modules.selection.base import SelectionContext
    from modules.selection.skill_pack import SkillPackSelector

    cap = max(1, min(MAX_PLAN_LIMIT, int(limit or 4)))
    phase_norm = str(phase or "").strip().lower()
    target_norm = str(target or "").strip()
    services = tuple(item.strip().lower() for item in str(service or "").split(",") if item.strip())
    lab_norm = str(lab or "").strip()
    goal_norm = str(goal or "").strip()
    catalogue = skills.catalogue(lab=lab_norm)
    packs: list[dict[str, Any]] = []
    proposals: list[dict[str, Any]] = []
    selector = SkillPackSelector()
    for pack in skills.enabled_skills(lab=lab_norm):
        if phase_norm and pack.phases and phase_norm not in pack.phases:
            continue
        packs.append(
            {
                "skill": pack.skill_id,
                "label": pack.label,
                "phases": list(pack.phases),
                "chains": list(pack.chains),
                "commands": list(pack.commands),
                "autonomous": pack.autonomous,
            }
        )
        if not target_norm or not pack.autonomous or len(proposals) >= cap:
            continue
        ctx = SelectionContext(
            target=target_norm,
            phase=phase_norm or (pack.phases[0] if pack.phases else ""),
            services=services,
            extra={"goal": goal_norm, "lab": lab_norm},
        )
        try:
            with skills.run_scope(skills=(pack.skill_id,), lab=lab_norm):
                decision = selector.propose(ctx)
        except Exception:
            decision = None
        if decision is not None and decision.source == f"skill:{pack.skill_id}":
            proposals.append(
                {
                    "skill": pack.skill_id,
                    "command": decision.command,
                    "reason": decision.reason,
                    "priority": decision.priority,
                }
            )
    return {
        "schema": SKILL_PLAN_SCHEMA,
        "phase": phase_norm,
        "target": target_norm,
        "service": list(services),
        "lab_active": bool(catalogue.get("lab_active")),
        "enabled": list(catalogue.get("enabled") or []),
        "packs": packs,
        "proposals": proposals[:cap],
    }


def record_experiment(
    name: str,
    hypothesis: str = "",
    outcome: str = "",
    metric: str = "",
    notes: str = "",
    status: str = "done",
    task_id: str = "",
) -> dict[str, Any]:
    """Persist one experiment record under the loop store.

    Args:
        name: Short experiment name (required).
        hypothesis: Expected outcome before running.
        outcome: Observed result.
        metric: Quantitative measure, when available.
        notes: Free-form context.
        status: One of planned, running, done, failed, inconclusive.
        task_id: Owning loop task id, when known.

    Returns:
        The stored row including id and timestamp.

    Raises:
        ValueError: When name is empty or status is invalid.
    """
    label = str(name or "").strip()
    if not label:
        raise ValueError("experiment name is required")
    state = str(status or "done").strip().lower()
    if state not in EXPERIMENT_STATUSES:
        raise ValueError(f"invalid experiment status: {status!r}")
    row = {
        "id": f"exp_{uuid.uuid4().hex[:12]}",
        "ts": time.time(),
        "task_id": str(task_id or "").strip()[:120],
        "name": label[:160],
        "hypothesis": str(hypothesis or "").strip()[:1000],
        "outcome": str(outcome or "").strip()[:1000],
        "metric": str(metric or "").strip()[:260],
        "notes": str(notes or "").strip()[:1000],
        "status": state,
    }
    path = _append_jsonl(EXPERIMENT_FILE, row)
    return {**row, "path": str(path)}


def list_experiments(task_id: str = "", limit: int = DEFAULT_LIST_LIMIT) -> dict[str, Any]:
    """List stored experiment records newest first.

    Args:
        task_id: Optional owner filter.
        limit: Maximum rows, clamped to 1..200.

    Returns:
        Mapping with ``experiments`` and ``count``.
    """
    rows = _read_jsonl(EXPERIMENT_FILE, limit=limit)
    wanted = str(task_id or "").strip()
    if wanted:
        rows = [row for row in rows if str(row.get("task_id", "")) == wanted]
    return {"experiments": rows, "count": len(rows)}


def capture_flag(
    task_id: str = "",
    text: str = "",
    source: str = "",
    record: bool = True,
    limit: int = 20,
) -> dict[str, Any]:
    """Extract flags from evidence text and optionally persist them.

    Args:
        task_id: Owning loop task id.
        text: Evidence output to scan.
        source: Origin label (command, target or artifact name).
        record: Persist newly observed flags to the loop store.
        limit: Maximum flags extracted.

    Returns:
        Mapping with extracted ``flags`` and how many rows were ``recorded``.
    """
    found = extract_flags(text, limit=limit)
    recorded = 0
    if record and found:
        existing = {
            str(row.get("flag", ""))
            for row in _read_jsonl(FLAG_FILE, limit=MAX_LIST_LIMIT)
            if str(row.get("task_id", "")) == str(task_id or "")
        }
        for flag in found:
            if flag in existing:
                continue
            _append_jsonl(
                FLAG_FILE,
                {
                    "ts": time.time(),
                    "task_id": str(task_id or "").strip()[:120],
                    "source": str(source or "").strip()[:200],
                    "flag": flag,
                },
            )
            existing.add(flag)
            recorded += 1
    return {"flags": found, "count": len(found), "recorded": recorded}


def list_flags(task_id: str = "", limit: int = DEFAULT_LIST_LIMIT) -> dict[str, Any]:
    """List stored captured flags newest first.

    Args:
        task_id: Optional owner filter.
        limit: Maximum rows, clamped to 1..200.

    Returns:
        Mapping with ``flags`` and ``count``.
    """
    rows = _read_jsonl(FLAG_FILE, limit=limit)
    wanted = str(task_id or "").strip()
    if wanted:
        rows = [row for row in rows if str(row.get("task_id", "")) == wanted]
    return {"flags": rows, "count": len(rows)}


def install_plan(tool: str) -> dict[str, Any]:
    """Resolve an allowlisted tool install recipe without executing it.

    Args:
        tool: Missing binary name from the installer allowlist.

    Returns:
        Mapping describing availability, allowlist membership, whether the
        installer is enabled, and the reviewable install recipe (if any).
    """
    from modules import lazy_installer

    key = str(tool or "").strip().lower()
    recipe = lazy_installer.install_command_for(key)
    enabled = bool(lazy_installer.installer_enabled())
    installed = False
    if key:
        try:
            from modules.auto_registry import binary_available

            installed = bool(binary_available(key) or binary_available(key.split("-")[0]))
        except Exception:
            installed = False
    return {
        "tool": key,
        "allowed": recipe is not None,
        "installed": installed,
        "installer_enabled": enabled,
        "recipe": recipe or "",
        "allowlist": sorted(lazy_installer.TOOL_INSTALL),
    }


def pivot_open(
    ip: str,
    access_type: str = "ssh",
    credential_id: str = "",
    hostname: str = "",
) -> dict[str, Any]:
    """Record one active pivot node in the auto-pivot state file.

    Args:
        ip: IPv4 address of the new pivot host.
        access_type: Access vector: ssh, winrm, psexec, smb, rdp, chisel or ligolo.
        credential_id: Credential identifier used for access.
        hostname: Optional hostname label.

    Returns:
        The stored node mapping.

    Raises:
        ValueError: When the IP or access type is invalid.
    """
    from modules.auto_pivot import AutoPivotEngine

    address = ipaddress.ip_address(str(ip or "").strip())
    if address.version != 4:
        raise ValueError("pivot_open requires an IPv4 address")
    kind = str(access_type or "ssh").strip().lower()
    if kind not in PIVOT_ACCESS_TYPES:
        raise ValueError(f"unsupported access type: {access_type!r}")
    engine = AutoPivotEngine()
    node = engine.add_pivot_node(str(address), access_type=kind, credential_id=str(credential_id or ""), hostname=str(hostname or ""))
    return {
        "ip": node.ip,
        "hostname": node.hostname,
        "access_level": node.access_level,
        "credential_id": node.credential_id,
        "pivot_port": node.pivot_port,
        "socket_type": node.socket_type,
        "status": node.status,
        "note": "pivot route recorded; transport traffic through the matching tunnel command",
    }


def pivot_close(ip: str) -> dict[str, Any]:
    """Remove one pivot node from the auto-pivot state file.

    Args:
        ip: IPv4 address of the pivot node.

    Returns:
        Mapping with the removed address and whether a node was removed.
    """
    from modules.auto_pivot import AutoPivotEngine

    address = str(ip or "").strip()
    try:
        address = str(ipaddress.ip_address(address))
    except ValueError as exc:
        raise ValueError("pivot_close requires an IP address") from exc
    engine = AutoPivotEngine()
    existed = address in getattr(engine, "_pivot_nodes", {})
    engine.remove_pivot_node(address)
    return {"ip": address, "removed": bool(existed)}


def pivot_status() -> dict[str, Any]:
    """Return the recorded pivot nodes, chains and next suggestion.

    Returns:
        JSON-safe state summary from the auto-pivot engine.
    """
    from modules.auto_pivot import AutoPivotEngine

    engine = AutoPivotEngine()
    nodes = [
        {
            "ip": node.ip,
            "hostname": node.hostname,
            "access_level": node.access_level,
            "credential_id": node.credential_id,
            "pivot_port": node.pivot_port,
            "socket_type": node.socket_type,
            "status": node.status,
            "discovered_subnets": list(node.discovered_subnets),
            "reachable_hosts": list(node.reachable_hosts),
            "route_priority": node.route_priority,
        }
        for node in getattr(engine, "_pivot_nodes", {}).values()
    ]
    chains = []
    for chain in getattr(engine, "_active_chains", {}).values():
        chains.append(
            {
                "chain_id": chain.chain_id,
                "entry_point": chain.entry_point,
                "target_subnet": chain.target_subnet,
                "node_ips": [node.ip for node in chain.nodes],
            }
        )
    try:
        suggestion = engine.suggest_next_pivot()
    except Exception:
        suggestion = None
    return {"nodes": nodes, "chains": chains, "suggestion": suggestion, "count": len(nodes)}


def beacon_status(client_id: str = "", limit: int = 10) -> dict[str, Any]:
    """Summarize known beacons or one beacon's recent command history.

    Args:
        client_id: Optional beacon client id; empty lists discovered clients.
        limit: Maximum records or clients, clamped to 1..200.

    Returns:
        JSON-safe mapping with either ``clients`` or ``records``.
    """
    from modules import beacon_history
    from modules.security_sanitizers import sanitize_client_id

    cap = max(1, min(MAX_LIST_LIMIT, int(limit or 10)))
    config = beacon_history.BeaconHistoryConfig()
    wanted = sanitize_client_id(str(client_id or "")) if str(client_id or "").strip() else ""
    if wanted:
        records = beacon_history.read_records(wanted, config=config, limit=cap)
        compact = [
            {
                "timestamp": str(row.get("timestamp", ""))[:40],
                "command": str(row.get("command", ""))[:MAX_PROMPT_FIELD],
                "output": str(row.get("output", ""))[:500],
                "hostname": str(row.get("hostname", ""))[:80],
                "user": str(row.get("user", ""))[:80],
                "pid": row.get("pid", 0),
            }
            for row in records
            if isinstance(row, dict)
        ]
        return {"client_id": wanted, "records": compact, "count": len(compact)}
    sessions_dir = config.sessions_dir()
    suffix = config.history_suffix
    clients: list[dict[str, Any]] = []
    try:
        paths_found = sorted(sessions_dir.glob(f"*{suffix}"), key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        paths_found = []
    for path in paths_found[:cap]:
        found_id = path.name[: -len(suffix)]
        records = beacon_history.read_records(found_id, config=config, limit=1)
        last = records[-1] if records else {}
        clients.append(
            {
                "client_id": found_id,
                "timestamp": str(last.get("timestamp", ""))[:40],
                "hostname": str(last.get("hostname", ""))[:80],
                "user": str(last.get("user", ""))[:80],
                "last_command": str(last.get("command", ""))[:MAX_PROMPT_FIELD],
            }
        )
    return {"clients": clients, "count": len(clients)}


def enqueue_beacon_command(client_id: str, command: str, *, preflight=None) -> dict[str, Any]:
    """Queue one command for a beacon after an optional authorization gate.

    Args:
        client_id: Target beacon id.
        command: Command line the beacon must execute.
        preflight: Optional callable ``(command) -> refusal``; any non-empty
            return value blocks queueing.

    Returns:
        Mapping with ``queued``, ``client_id`` and ``reason``.
    """
    from modules.beacon_loop import queue_beacon_command
    from modules.security_sanitizers import sanitize_client_id

    safe = sanitize_client_id(str(client_id or ""))
    text = str(command or "").strip()
    if not safe:
        return {"queued": False, "client_id": "", "reason": "invalid client_id"}
    if not text:
        return {"queued": False, "client_id": safe, "reason": "empty command"}
    if preflight is not None:
        refusal = preflight(text)
        if refusal:
            return {"queued": False, "client_id": safe, "reason": str(refusal)[:400]}
    ok = bool(queue_beacon_command(safe, text))
    return {"queued": ok, "client_id": safe, "reason": "" if ok else "queue write failed"}


def deploy_beacon(
    target: str,
    *,
    task_id: str = "",
    source: str = "worker",
    wait_s: float | None = None,
    rounds: int | None = None,
    sessions_dir: str | Path | None = None,
    log=None,
    starter=None,
) -> dict[str, Any]:
    """Start the gated foothold-to-beacon handoff for one authorized host.

    Args:
        target: Host where a shell foothold was confirmed.
        task_id: Loop task id associated with the handoff.
        source: Outcome source label recorded with the marker.
        wait_s: Seconds to wait for first beacon check-in.
        rounds: Maximum beacon loop rounds.
        sessions_dir: Optional sessions directory override.
        log: Optional line logger.
        starter: Optional handoff starter override (tests).

    Returns:
        Mapping with ``started``, ``target`` and ``reason``.
    """
    host = str(target or "").strip()
    if not host or any(ch.isspace() for ch in host) or len(host) > 253:
        return {"started": False, "target": host[:120], "reason": "invalid target host"}
    try:
        from modules import lazy_handoff
    except Exception as exc:
        return {"started": False, "target": host, "reason": f"handoff unavailable: {str(exc)[:160]}"}
    try:
        enabled = bool(lazy_handoff.handoff_enabled())
    except Exception as exc:
        return {"started": False, "target": host, "reason": f"handoff gate failed: {str(exc)[:160]}"}
    if not enabled:
        return {
            "started": False,
            "target": host,
            "reason": "beacon handoff disabled (set loop_beacon_handoff=true in payload.json)",
        }
    directory = Path(sessions_dir) if sessions_dir is not None else Path(lazy_handoff.SESSIONS_DIR)
    already = lazy_handoff.already_handed_off
    try:
        if already(host, directory):
            return {"started": False, "target": host, "reason": "handoff already deployed or in flight"}
    except Exception as exc:
        return {"started": False, "target": host, "reason": f"handoff state check failed: {str(exc)[:160]}"}
    starter = starter or lazy_handoff.maybe_beacon_handoff
    resolved_wait = float(lazy_handoff.DEFAULT_DEPLOY_WAIT_S) if wait_s is None else float(wait_s)
    resolved_rounds = int(lazy_handoff.DEFAULT_ROUNDS) if rounds is None else int(rounds)
    try:
        started = bool(
            starter(
                host,
                source=source,
                log=log or (lambda _line: None),
                sessions_dir=directory,
                wait_s=resolved_wait,
                rounds=resolved_rounds,
                task_id=task_id,
            )
        )
    except Exception as exc:
        return {"started": False, "target": host, "reason": f"handoff start failed: {str(exc)[:160]}"}
    return {
        "started": started,
        "target": host,
        "reason": "" if started else "handoff not started (already in flight or worker launch failed)",
    }


__all__ = [
    "EXPERIMENT_FILE",
    "EXPERIMENT_STATUSES",
    "FLAG_FILE",
    "PIVOT_ACCESS_TYPES",
    "SKILL_PLAN_SCHEMA",
    "beacon_status",
    "capture_flag",
    "deploy_beacon",
    "enqueue_beacon_command",
    "extract_flags",
    "install_plan",
    "list_experiments",
    "list_flags",
    "pivot_close",
    "pivot_open",
    "pivot_status",
    "record_experiment",
    "skill_plan",
]
