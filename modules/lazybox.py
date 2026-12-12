"""LazyBox — gym catalogue, launch surface and gamification intelligence.

LazyBox is the branded dashboard contract that crosses the red-team
gym catalogue with the campaign intelligence layer:

- catalogue: docker scenarios (:mod:`modules.lab_runtime`), challenge
  definitions (:mod:`modules.redteam_gym`) and their active runs
  (:mod:`modules.gym_registry`), each with live status.
- intel: per-challenge world-model host states, kill-chain snapshot,
  live shells and the challenge attempt history from the leaderboard.
- scoreboard: gym leaderboard plus the operator ELO, karma tier and
  badges from :mod:`cli.engagement_hooks`.

Launch/submit/stop delegate to :mod:`modules.redteam_gym` so LazyBox
adds one aggregation layer, not a second scoring engine.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

BRAND = "LazyBox"

_GYM_NODE_PREFIX = "gym-"

_SCENARIO_TTL_SEC = 60.0
_FAMILY_TTL_SEC = 300.0
_scenario_cache: dict[str, Any] = {"at": 0.0, "rows": []}
_family_cache: dict[str, Any] = {"at": 0.0, "rows": []}


def _cached(cache: dict[str, Any], ttl: float, builder: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Return builder rows memoized for ttl seconds (defensive copies).

    The catalogue fans out into docker, VirtualBox, QEMU and YAML probes
    that cost seconds each; dashboard polling must not re-run them on
    every refresh. Cached rows are copied so callers can never mutate
    the cache.

    Args:
        cache: Mutable ``{"at": float, "rows": list}`` holder.
        ttl: Seconds the rows stay valid.
        builder: Function producing fresh rows.

    Returns:
        The cached or freshly built rows.
    """
    now = time.time()
    if now - float(cache["at"]) < ttl:
        return [dict(row) for row in cache["rows"]]
    rows = builder()
    cache["at"] = now
    cache["rows"] = [dict(row) for row in rows]
    return rows


def cached_scenario_rows() -> list[dict[str, Any]]:
    """Return every lab environment row, memoized briefly."""
    return _cached(_scenario_cache, _SCENARIO_TTL_SEC, _scenario_rows)


def cached_family_rows() -> list[dict[str, Any]]:
    """Return every gym family row, memoized for a minute."""
    return _cached(_family_cache, _FAMILY_TTL_SEC, _family_rows)


def _challenge_rows() -> list[dict[str, Any]]:
    """Return challenge definitions enriched with active-run state."""
    from modules import gym_registry, redteam_gym

    definitions = redteam_gym.list_challenges()
    active: dict[str, list[dict[str, Any]]] = {}
    try:
        for run in gym_registry.get_active_runs(selector="", operator=""):
            cid = str(run.get("challenge_id", "") or "")
            if cid:
                active.setdefault(cid, []).append(run)
    except Exception:
        active = {}
    rows: list[dict[str, Any]] = []
    for cid, chal in sorted(definitions.items()):
        runs = active.get(cid, [])
        first = dict(runs[0]) if runs else {}
        rows.append(
            {
                **chal,
                "active": bool(runs),
                "run_id": str(first.get("run_id", "") or ""),
                "operator": str(first.get("operator", "") or ""),
                "target": str(first.get("target", "") or ""),
                "started_at": float(first.get("started_at", 0.0) or 0.0),
                "elapsed": max(0.0, time.time() - float(first.get("started_at", 0.0) or 0.0)) if runs else 0.0,
            }
        )
    return rows


def _scenario_rows() -> list[dict[str, Any]]:
    """Return every lab environment with live status.

    Docker scenarios (:data:`modules.lab_runtime.LAB_SCENARIOS`), ranges
    (:data:`modules.lab_runtime.RANGE_PROFILES`) and the VM/external labs
    (WinBox, VoidBox, the operator-managed AD lab) share one row shape so
    the dashboard renders them uniformly.
    """
    try:
        from modules.lab_runtime import LAB_SCENARIOS, container_ip, container_name, running_containers

        running = set(running_containers())
    except Exception:
        LAB_SCENARIOS = {}
        running = set()
        container_ip = container_name = None
    rows: list[dict[str, Any]] = []
    for name, info in sorted(LAB_SCENARIOS.items()):
        backend = str(info.get("vm_backend", "") or "docker")
        if backend == "virtualbox":
            row = _vm_scenario_row(name, info)
            if row:
                rows.append(row)
            continue
        name_full = container_name(name) if container_name else name
        live = name_full in running
        rows.append(
            {
                "scenario": name,
                "description": str(info.get("description", "")),
                "difficulty": str(info.get("difficulty", "")),
                "running": live,
                "container": name_full,
                "ip": container_ip(name_full) if live and container_ip else "",
                "ports": dict(info.get("ports", {}) or {}),
                "node_id": f"{_GYM_NODE_PREFIX}{name}",
                "kind": "docker",
                "backend": "docker",
                "source": "internal",
            }
        )
    rows.extend(_range_rows())
    rows.extend(_vm_lab_rows())
    external = _external_lab_row()
    if external:
        known_ips = {ip for row in rows for ip in str(row.get("ip", "")).split(", ") if ip}
        if external["ip"] not in known_ips:
            rows.append(external)
    return rows


def _vm_scenario_row(name: str, info: dict[str, Any]) -> dict[str, Any] | None:
    """Return one VirtualBox-backed lab scenario row with live VM state."""
    try:
        from modules.lab_runtime import vm_status

        status = vm_status(name) or {}
    except Exception:
        return None
    machines = [m for m in (status.get("machines") or []) if isinstance(m, dict)]
    ips = [str(m.get("ip", "")) for m in machines if m.get("ip")]
    return {
        "scenario": name,
        "description": str(info.get("description", "")),
        "difficulty": str(info.get("difficulty", "")),
        "running": bool(status.get("running")),
        "container": ", ".join(str(m.get("vm", "")) for m in machines) or str(status.get("vm", "")),
        "ip": ", ".join(ips) if status.get("running") else "",
        "ports": dict(info.get("ports", {}) or {}),
        "node_id": f"{_GYM_NODE_PREFIX}{name}",
        "kind": "vm",
        "backend": "virtualbox",
        "source": "internal",
        "machines": machines,
        "reachable": bool(status.get("reachable")),
    }


def _range_rows() -> list[dict[str, Any]]:
    """Return docker-compose ranges (multi-host profiles) with live status."""
    try:
        from modules.lab_runtime import RANGE_PROFILES, range_compose, running_range_containers

        live_containers = set(running_range_containers())
    except Exception:
        return []
    rows: list[dict[str, Any]] = []
    for name, info in sorted(RANGE_PROFILES.items()):
        expected: set[str] = set()
        compose = None
        try:
            compose = range_compose(name)
            if compose is not None:
                import yaml as _yaml

                data = _yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
                for service in (data.get("services") or {}).values():
                    container = str((service or {}).get("container_name", "") or "")
                    if container:
                        expected.add(container)
        except Exception:
            expected = set()
        live = sorted(expected & live_containers) if expected else sorted(live_containers)
        rows.append(
            {
                "scenario": name,
                "description": str(info.get("description", "")),
                "difficulty": str(info.get("difficulty", "")),
                "running": bool(live),
                "container": ", ".join(live),
                "ip": "",
                "ports": {},
                "node_id": f"{_GYM_NODE_PREFIX}range-{name}",
                "kind": "range",
                "backend": "docker-compose",
                "source": "internal",
                "topology": str(info.get("topology", "")),
            }
        )
    return rows


_WINBOX_STATUS_TTL = 60.0
_winbox_status_cache: dict[str, Any] = {"at": 0.0, "row": None}


def _winbox_lab_row() -> dict[str, Any] | None:
    """Return the WinBox QEMU VM as a read-only gym row.

    The status probe never mutates VM state (``winbox status`` only), and
    is cached for a minute so dashboard refreshes cannot hammer the
    hypervisor.

    Returns:
        One row when the winbox CLI is installed, else ``None``.
    """
    now = time.time()
    if now - float(_winbox_status_cache["at"]) < _WINBOX_STATUS_TTL:
        row = _winbox_status_cache["row"]
        return dict(row) if row else None
    row: dict[str, Any] | None = None
    try:
        from modules import winbox_gym

        installed = bool(winbox_gym.binary_path())
        status = (winbox_gym.vm_status() or {}) if installed else {}
        state = str(status.get("state", "") or "")
        row = {
            "scenario": "winbox",
            "description": "WinBox lab VM (headless Windows, QEMU/libvirt)",
            "difficulty": "medium",
            "running": state == "running",
            "container": "winbox (QEMU VM)",
            "ip": str(status.get("ip", "") or ""),
            "ports": {},
            "node_id": f"{_GYM_NODE_PREFIX}winbox",
            "kind": "vm",
            "source": "internal",
            "ready": installed,
            "hint": "" if installed else "winbox setup (installs the upstream winbox CLI)",
        }
    except Exception:
        row = None
    _winbox_status_cache["at"] = now
    _winbox_status_cache["row"] = dict(row) if row else None
    return row


def _external_lab_row() -> dict[str, Any] | None:
    """Return the external engagement lab (operator VM) as a gym row.

    bound to the payload ``rhost`` when a Windows domain engagement is
    active, so labs the operator runs outside the framework (VirtualBox
    AD labs and friends) still get a node with lab identity in the viz.

    Returns:
        One row when payload binds ``rhost`` + ``domain``, else ``None``.
    """
    try:
        import json as _json
        from pathlib import Path as _Path

        payload = _json.loads(_Path("payload.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    rhost = str(payload.get("rhost", "") or "").strip()
    domain = str(payload.get("domain", "") or "").strip()
    os_hint = str(payload.get("os_id", "") or "").strip()
    if not rhost or not domain:
        return None
    if os_hint and os_hint != "2":
        return None
    return {
        "scenario": "ad-lab-external",
        "description": f"External Active Directory lab ({domain}, operator-managed VM; start/stop happens outside LazyOwn)",
        "difficulty": "unknown",
        "running": True,
        "container": "",
        "ip": rhost,
        "ports": {},
        "node_id": f"{_GYM_NODE_PREFIX}ad-lab-external",
        "kind": "external",
        "source": "external",
    }


def _vm_lab_rows() -> list[dict[str, Any]]:
    """Return the non-docker lab rows (winbox VM plus VoidBox)."""
    rows: list[dict[str, Any]] = []
    winbox = _winbox_lab_row()
    if winbox:
        rows.append(winbox)
    try:
        from modules.voidbox_gym import status as voidbox_status

        rows.append({**voidbox_status(), "source": "external"})
    except Exception:
        pass
    return rows


def _payload() -> dict[str, Any]:
    """Return the live payload configuration (fail-soft empty mapping)."""
    try:
        from core.config import load_payload

        return dict(load_payload() or {})
    except Exception:
        return {}


def _family_row(
    family: str,
    source: str,
    description: str,
    *,
    lab: str = "",
    count: int = 0,
    ready: bool = False,
    running: bool = False,
    hint: str = "",
    items: list[str] | None = None,
    by_severity: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Build one gym-family row shared by every catalogue source."""
    return {
        "family": family,
        "source": source,
        "lab": lab,
        "description": description,
        "count": int(count),
        "ready": bool(ready),
        "running": bool(running),
        "hint": hint,
        "items": list(items or []),
        "by_severity": dict(by_severity or {}),
    }


def _family_rows() -> list[dict[str, Any]]:
    """Return every gym family LazyOwn knows, internal and external.

    One row per family: the YAML scored gyms, the Metasploitable and
    WinBox matrices, the Docker AD lab, the cyber range, the VoidBox
    sandbox and the ExploitGym harness. Every probe fails soft so one
    missing dependency never hides the rest.

    Returns:
        Family rows with source, readiness, live state and counts.
    """
    families: list[dict[str, Any]] = []
    payload = _payload()
    try:
        from modules import gym_registry

        rows = gym_registry.scan_definitions()
        valid = [row for row in rows if row.get("valid")]
        active = gym_registry.get_active_runs(selector="", operator="")
        families.append(
            _family_row(
                "yaml-gym",
                "internal",
                "Scored gym challenges declared as YAML (gyms/*.yaml) with chains and phases",
                lab="mixed",
                count=len(valid),
                ready=bool(valid),
                running=bool(active),
                hint="gym list / gym start <id>",
                items=[str(row.get("id", "")) for row in valid],
            )
        )
    except Exception:
        pass
    try:
        from modules import metasploitable_gym
        from modules.lab_runtime import container_name, running_containers

        summary = metasploitable_gym.summary()
        live = container_name("metasploitable") in set(running_containers())
        families.append(
            _family_row(
                "metasploitable",
                "internal",
                str(summary.get("target", "")),
                lab="metasploitable",
                count=int(summary.get("vulnerabilities", 0) or 0),
                ready=not summary.get("errors"),
                running=live,
                hint="gym start metasploitable_full_chain",
                by_severity=summary.get("by_severity"),
            )
        )
    except Exception:
        pass
    try:
        from modules import winbox_gym

        summary = winbox_gym.summary()
        winbox_row = _winbox_lab_row() or {}
        families.append(
            _family_row(
                "winbox",
                "internal",
                str(summary.get("target", "")),
                lab="winbox",
                count=int(summary.get("vulnerabilities", 0) or 0),
                ready=not summary.get("errors"),
                running=bool(winbox_row.get("running")),
                hint="winbox status / gym start winbox_windows_apt",
                by_severity=summary.get("by_severity"),
            )
        )
    except Exception:
        pass
    try:
        from modules import ad_gym

        summary = ad_gym.summary()
        readiness = ad_gym.readiness()
        families.append(
            _family_row(
                "ad-lab",
                "internal",
                str(summary.get("target", "")),
                lab="ad-lab",
                count=int(summary.get("vulnerabilities", 0) or 0),
                ready=True,
                running=bool(readiness.get("running")),
                hint=str(readiness.get("start_hint", "lab start ad-lab")),
                by_severity=summary.get("by_severity"),
            )
        )
    except Exception:
        pass
    try:
        from modules.lab_runtime import RANGE_PROFILES

        range_rows = {row["scenario"]: row for row in _range_rows()}
        for name, info in sorted(RANGE_PROFILES.items()):
            row = range_rows.get(name, {})
            families.append(
                _family_row(
                    f"range-{name}",
                    "internal",
                    str(info.get("description", "")),
                    lab=name,
                    count=1,
                    ready=True,
                    running=bool(row.get("running")),
                    hint=f"lab start {name}",
                )
            )
    except Exception:
        pass
    try:
        from modules import voidbox_gym

        status = voidbox_gym.status()
        families.append(
            _family_row(
                "voidbox",
                "external",
                str(status.get("description", "")),
                lab="voidbox",
                count=len(voidbox_gym.catalogue()),
                ready=bool(status.get("ready")),
                running=bool(status.get("running")),
                hint="voidbox import <dir> (drop report.json exports in sessions/voidbox)",
            )
        )
    except Exception:
        pass
    try:
        from modules import exploitgym_gym

        readiness = exploitgym_gym.check_readiness(payload)
        families.append(
            _family_row(
                "exploitgym",
                "external",
                "ExploitGym harness (external CyberGym-compatible repo driven by LazyOwn)",
                lab="exploitgym",
                count=0,
                ready=bool(readiness.get("ready")),
                running=False,
                hint="exploitgym setup / exploitgym list",
                items=list(readiness.get("missing_keys", [])),
            )
        )
    except Exception:
        pass
    return families


def _operator_state() -> dict[str, Any]:
    """Return the CLI operator gamification state (fail-soft)."""
    try:
        from modules.engagement_state import state_snapshot

        return dict(state_snapshot() or {})
    except Exception:
        return {}


def scoreboard() -> dict[str, Any]:
    """Return the gym leaderboard plus operator ELO/karma/badges.

    Returns:
        Dict with ``leaderboard`` rows (sorted by points) and the
        ``operator`` snapshot from the CLI engagement engine.
    """
    from modules import redteam_gym

    board = redteam_gym.leaderboard()
    rows = sorted(
        (dict(operator=name, **stats) for name, stats in (board or {}).items()),
        key=lambda row: int(row.get("total_points", 0) or 0),
        reverse=True,
    )
    return {"leaderboard": rows, "operator": _operator_state()}


def challenge_intel(challenge_id: str) -> dict[str, Any]:
    """Cross campaign intelligence for one challenge.

    Args:
        challenge_id: Challenge definition id.

    Returns:
        Dict with the definition, the active run (if any), the
        engagement context (phase/hosts/live shells), the kill-chain
        snapshot and this challenge's attempt history.
    """
    from modules import gym_registry, redteam_gym

    definition = redteam_gym.list_challenges().get(challenge_id)
    if not definition:
        return {"success": False, "error": f"unknown challenge: {challenge_id}"}
    run: dict[str, Any] = {}
    target = ""
    try:
        runs = gym_registry.get_active_runs(selector=challenge_id, operator="")
        if runs:
            run = dict(runs[0])
            target = str(run.get("target", "") or "")
    except Exception:
        run = {}
    intel: dict[str, Any] = {
        "success": True,
        "brand": BRAND,
        "challenge_id": challenge_id,
        "definition": definition,
        "run": run,
        "engagement": redteam_gym.engagement_context(target),
        "killchain": _killchain_snapshot(),
        "attempts": _attempt_history(challenge_id),
    }
    return intel


def _killchain_snapshot() -> dict[str, Any]:
    """Return the unified kill-chain snapshot (fail-soft)."""
    try:
        from modules.killchain import KillChain

        return dict(KillChain.snapshot() or {})
    except Exception:
        return {}


def _attempt_history(challenge_id: str) -> list[dict[str, Any]]:
    """Return leaderboard attempts recorded for one challenge."""
    from modules import redteam_gym

    attempts: list[dict[str, Any]] = []
    for _operator, stats in sorted((redteam_gym.leaderboard() or {}).items()):
        for attempt in stats.get("attempts", []) or []:
            if str(attempt.get("challenge_id", "")) == challenge_id:
                attempts.append(dict(operator=_operator, **attempt))
    return sorted(attempts, key=lambda row: float(row.get("completed_at", 0.0) or 0.0), reverse=True)


def catalogue() -> dict[str, Any]:
    """Return the full LazyBox catalogue snapshot.

    Returns:
        Dict with ``brand``, every lab ``scenarios`` row (docker, range,
        VM and external), the scored ``challenges`` with active-run
        state, the gym ``families`` (internal and external), the
        ``scoreboard`` and the aggregate ``totals``.
    """
    scenarios = cached_scenario_rows()
    challenges = _challenge_rows()
    families = cached_family_rows()
    return {
        "brand": BRAND,
        "scenarios": scenarios,
        "challenges": challenges,
        "families": families,
        "scoreboard": scoreboard(),
        "totals": {
            "scenarios": len(scenarios),
            "scenarios_running": sum(1 for row in scenarios if row["running"]),
            "challenges": len(challenges),
            "challenges_active": sum(1 for row in challenges if row["active"]),
            "families": len(families),
            "families_internal": sum(1 for row in families if row["source"] == "internal"),
            "families_external": sum(1 for row in families if row["source"] == "external"),
            "families_ready": sum(1 for row in families if row["ready"]),
            "labs_external": sum(1 for row in scenarios if row.get("source") == "external"),
        },
    }


def start_challenge(
    challenge_id: str,
    target: str = "",
    spin_lab: bool = True,
    notify: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Launch one gym challenge (delegates to redteam_gym)."""
    from modules import redteam_gym

    result = redteam_gym.start_challenge(challenge_id, target=target, spin_lab=spin_lab, notify=notify)
    return dict(result or {})


def submit_challenge(
    techniques_used: list[str] | None = None,
    success: bool = True,
    run_id: str = "",
) -> dict[str, Any]:
    """Submit one completed challenge (delegates to redteam_gym)."""
    from modules import redteam_gym

    result = redteam_gym.submit_challenge(techniques_used=techniques_used, success=success, run_id=run_id)
    return dict(result or {})


def stop_challenges(selector: str = "") -> dict[str, Any]:
    """Stop gym runs (delegates to redteam_gym)."""
    from modules import redteam_gym

    result = redteam_gym.stop_challenges(selector)
    return dict(result or {})


__all__ = [
    "BRAND",
    "catalogue",
    "challenge_intel",
    "scoreboard",
    "start_challenge",
    "stop_challenges",
    "submit_challenge",
]
