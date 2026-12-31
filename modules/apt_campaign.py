"""APT campaign orchestration: persona task fan-out, attribution and parallel run.

A campaign fans one shared operator goal out into one loop task per APT
persona, records the persona->task attribution manifest, and runs the tasks
in parallel under a concurrency cap so swarm claims/leases and LLM backpressure
manage contention over the shared range. The manifest is the join key that
:mod:`modules.edr_correlation` uses to attribute EDR alerts to a persona.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from modules.emulation import apt_personas

CAMPAIGNS_DIR = Path("sessions") / "campaigns"
DEFAULT_CONCURRENCY = 3
MAX_CONCURRENCY = 64


def resolve_personas(names: Any = None) -> list[dict[str, Any]]:
    """Return the persona specs to run, validated against the registry.

    Args:
        names: Iterable of persona labels, or None for all registered personas.

    Returns:
        List of registry entries (``persona``, ``playbook``, ``chain``,
        ``noise_tier``, ``platforms``). Unknown names are skipped.

    Raises:
        ValueError: When no requested persona resolves against the registry.
    """
    registry = apt_personas.PERSONA_REGISTRY
    if names is None:
        return [_normalize(registry[key]) for key in registry]
    wanted: list[Any] = list(names) if isinstance(names, (list, tuple)) else [names]
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in wanted:
        persona = apt_personas.resolve_persona(str(item or ""))
        if persona and persona not in seen:
            seen.add(persona)
            resolved.append(_normalize(registry[persona]))
    if not resolved:
        raise ValueError("no requested persona resolved against the registry")
    return resolved


def _normalize(spec: dict[str, Any]) -> dict[str, Any]:
    """Return a persona spec with an explicit ``persona`` key."""
    data = dict(spec)
    data["persona"] = str(data.get("persona") or data.get("canonical") or "")
    return data


def create_persona_tasks(
    goal: str,
    target: str,
    personas: list[dict[str, Any]],
    engine: Any = None,
) -> list[dict[str, Any]]:
    """Create one loop task per persona with persona conditioning enabled.

    Args:
        goal: Shared operator goal applied to every persona task.
        target: Scope target registered on every task.
        personas: List of persona specs from :func:`resolve_personas`.
        engine: Optional :class:`LazyEngine` used for scope/asset registration.

    Returns:
        List of ``{"persona", "task_id", "playbook", "noise_tier"}`` entries.
    """
    from modules import apt_persona
    from modules.loop.stores import TaskStore

    store = TaskStore()
    entries: list[dict[str, Any]] = []
    for spec in personas:
        persona = str(spec.get("persona", "") or "")
        playbook = str(spec.get("playbook", "") or "")
        task = store.create(goal, f"apt_campaign persona {persona}")
        store.set_fields(
            task.task_id,
            {
                "name": f"apt_{persona.lower()}",
                "apt_persona": persona,
                "apt_persona_enabled": True,
                "playbook": playbook[:80],
            },
        )
        apt_persona.activate_for_task(task.task_id, playbook)
        if engine is not None and target:
            try:
                engine.ensure_target(task.task_id, target, f"campaign target {persona}")
            except Exception:
                pass
        entries.append(
            {
                "persona": persona,
                "task_id": task.task_id,
                "playbook": playbook,
                "noise_tier": str(spec.get("noise_tier", "moderate") or "moderate"),
                "platforms": list(spec.get("platforms", ()) or ()),
            },
        )
    return entries


def campaign_manifest(
    goal: str,
    target: str,
    entries: list[dict[str, Any]],
    swarm: bool = False,
    rounds: int = 0,
    workers: int = 0,
) -> dict[str, Any]:
    """Build the attribution manifest for one campaign run.

    Args:
        goal: Shared goal string.
        target: Scope target string.
        entries: Persona task entries from :func:`create_persona_tasks`.
        swarm: Whether swarm mode was enabled for the run.
        rounds: Round cap requested (0 when unbounded).
        workers: Worker cap requested (0 when unbounded).

    Returns:
        Manifest mapping with ``campaign_id``, digests, config and the
        persona->task ``entries`` list.
    """
    from modules import apt_persona

    digests = apt_persona.goal_scope_digests(goal, [target] if target else [])
    campaign_id = "camp_" + time.strftime("%Y%m%d%H%M%S", time.gmtime())
    return {
        "campaign_id": campaign_id,
        "created": time.time(),
        "goal": goal,
        "target": target,
        "goal_digest": digests.get("goal_digest", ""),
        "scope_digest": digests.get("scope_digest", ""),
        "swarm": bool(swarm),
        "rounds": int(rounds),
        "workers": int(workers),
        "entries": entries,
    }


def write_manifest(manifest: dict[str, Any], out_dir: Path | None = None) -> Path:
    """Persist the campaign manifest under ``sessions/campaigns``.

    Args:
        manifest: Manifest mapping from :func:`campaign_manifest`.
        out_dir: Optional directory override (tests).

    Returns:
        Absolute path of the written manifest JSON.
    """
    base = CAMPAIGNS_DIR if out_dir is None else Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{manifest['campaign_id']}.json"
    path.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return path


def run_campaign(
    shell: Any,
    params: dict[str, Any],
    entries: list[dict[str, Any]],
    goal: str,
    target: str,
    rounds: int = 0,
    workers: int = 0,
    concurrency: int = DEFAULT_CONCURRENCY,
    swarm: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run one loop per persona task in parallel under a concurrency cap.

    Args:
        shell: Live LazyOwn shell (workers route verbs through it).
        params: Payload mapping (defaults to an empty mapping).
        entries: Persona task entries from :func:`create_persona_tasks`.
        goal: Shared goal string (already on each task record).
        target: Scope target string.
        rounds: Round cap (0 = engine default).
        workers: Worker cap (0 = engine default).
        concurrency: Number of persona tasks allowed to run at once.
        swarm: Whether to enable swarm mode for the run.
        dry_run: When True, report the plan without executing.

    Returns:
        Summary mapping with ``mode``, ``campaign_id``, ``ok``, ``failed`` and
        per-persona ``results``.
    """
    from modules.lazy_runner import LoopRunConfig, run_loop

    manifest = campaign_manifest(goal, target, entries, swarm=swarm, rounds=rounds, workers=workers)
    manifest_path = write_manifest(manifest)
    if dry_run:
        return {
            "mode": "dry-run",
            "campaign_id": manifest["campaign_id"],
            "manifest": str(manifest_path),
            "entries": entries,
        }

    concurrency = max(1, min(MAX_CONCURRENCY, int(concurrency or DEFAULT_CONCURRENCY)))
    semaphore = threading.Semaphore(concurrency)
    results: dict[str, dict[str, Any]] = {}
    lock = threading.Lock()

    def _run_one(entry: dict[str, Any]) -> None:
        persona = str(entry.get("persona", "") or "")
        task_id = str(entry.get("task_id", "") or "")
        single = LoopRunConfig(
            goal=goal,
            task_id=task_id,
            target=target,
            rounds=int(rounds) if rounds else 0,
            workers=int(workers) if workers else 0,
            rounds_set=bool(rounds),
            workers_set=bool(workers),
        )
        with semaphore:
            try:
                summary = run_loop(shell, dict(params or {}), single)
            except Exception as exc:
                summary = {"persona": persona, "task_id": task_id, "error": str(exc)[:200]}
        with lock:
            summary["persona"] = persona
            results[persona] = summary

    threads = [threading.Thread(target=_run_one, args=(entry,), daemon=True) for entry in entries]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    ok = sum(1 for s in results.values() if s.get("task_id") and not s.get("error"))
    feedback: dict[str, Any] = {}
    try:
        from modules import apt_feedback

        feedback = apt_feedback.finalize_campaign(manifest, entries, results, poll=False)
    except Exception as exc:
        feedback = {"error": str(exc)[:200]}
    return {
        "mode": "apt-campaign",
        "campaign_id": manifest["campaign_id"],
        "manifest": str(manifest_path),
        "personas": len(entries),
        "ok": ok,
        "failed": len(results) - ok,
        "swarm": bool(swarm),
        "concurrency": concurrency,
        "results": results,
        "feedback": feedback,
    }


__all__ = [
    "CAMPAIGNS_DIR",
    "DEFAULT_CONCURRENCY",
    "MAX_CONCURRENCY",
    "campaign_manifest",
    "create_persona_tasks",
    "resolve_personas",
    "run_campaign",
    "write_manifest",
]
