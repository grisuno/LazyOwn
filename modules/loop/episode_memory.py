"""Cross-campaign episodic memory keyed by scenario fingerprint.

Terminal campaign trajectories are distilled into compact action sequences
keyed by :func:`modules.apt_distil.fingerprint.scenario_fingerprint` — never
by target IP — so repeated runs of the same gym or scenario stack recall
useful plans. Recall requires at least one verified outcome for the
scenario and renders bounded, fenced few-shot plans weighted by outcome
quality. Existing records are capped to keep the store small.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from modules.loop import paths

EPISODE_FILE = "episode_memory.json"
DEFAULT_MAX_EPISODES = 200
DEFAULT_RECALL_LIMIT = 3
VERIFIED_STATUSES = frozenset({"done", "pentest_proven", "owned", "complete"})
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_SCHEMA = "lazyown.episode-memory/v1"


def _config() -> dict[str, Any]:
    """Return merged episode-memory settings with verified-recall defaults."""
    defaults = {
        "enabled": True,
        "recall": True,
        "max_episodes": DEFAULT_MAX_EPISODES,
        "recall_limit": DEFAULT_RECALL_LIMIT,
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("episode_memory") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    defaults["recall"] = bool(defaults.get("recall", True))
    for key, fallback in (("max_episodes", DEFAULT_MAX_EPISODES), ("recall_limit", DEFAULT_RECALL_LIMIT)):
        try:
            defaults[key] = max(1, int(defaults.get(key, fallback) or fallback))
        except (TypeError, ValueError):
            defaults[key] = fallback
    return defaults


def enabled() -> bool:
    """Return whether episode recording is active."""
    return bool(_config().get("enabled", True))


def episode_path() -> Path:
    """Return the persisted episode-memory JSON path."""
    return paths.store_path(EPISODE_FILE)


def _empty_state() -> dict[str, Any]:
    """Return an empty episode-memory state mapping."""
    return {"schema": _SCHEMA, "scenarios": {}}


def load_state() -> dict[str, Any]:
    """Load the episode-memory store fail-soft."""
    try:
        target = episode_path()
        if not target.is_file():
            return _empty_state()
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("scenarios"), dict):
            data.setdefault("schema", _SCHEMA)
            return data
    except Exception:
        pass
    return _empty_state()


def save_state(state: Mapping[str, Any]) -> bool:
    """Persist the episode-memory store fail-soft with 0600 permissions."""
    try:
        target = episode_path()
        payload = dict(state)
        payload["schema"] = _SCHEMA
        payload["updated_at"] = time.time()
        target.write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
        paths.restrict_file(target)
        return True
    except Exception:
        return False


def scrub_targets(text: str) -> str:
    """Replace IPv4 literals with the target token for fingerprint-safe text."""
    return _IPV4_RE.sub("{target}", str(text or ""))


def _task_record(task_id: str) -> dict[str, Any]:
    """Return one task record mapping, fail-soft."""
    try:
        from modules.lazy_loop import TaskStore

        return dict(TaskStore().get(task_id) or {})
    except Exception:
        return {}


def fingerprint_for(task_id: str = "", record: Mapping[str, Any] | None = None) -> str:
    """Return the scenario key for one task (never contains a target IP)."""
    try:
        from modules.apt_distil.fingerprint import scenario_fingerprint

        data = scenario_fingerprint(dict(record or {}), task_id=str(task_id or ""))
        return str(data.get("scenario_key", "") or "")
    except Exception:
        return ""


def _distilled_steps(task_id: str, sessions_dir: Path | str | None = None) -> list[str]:
    """Distill a task's executed trajectory into normalized action lines."""
    steps: list[str] = []
    try:
        from modules import chain_distill

        report = chain_distill.distill(task_id, sessions_dir=sessions_dir, write=False)
        for item in report.steps:
            if item.kept and item.command:
                steps.append(chain_distill.normalize_action_id(item.command))
    except Exception:
        steps = []
    if steps:
        return steps[:40]
    try:
        from modules.lazy_loop import ExplorationGraph

        graph = ExplorationGraph(task_id)
        for node in graph.list("intent"):
            if str(node.state) not in ("done", "exhausted"):
                continue
            text = scrub_targets(str(node.text or "")).strip()
            if text:
                steps.append(text[:240])
    except Exception:
        pass
    return steps[:40]


def capture_episode(
    task_id: str,
    *,
    record: Mapping[str, Any] | None = None,
    outcome: str = "",
    verified: bool | None = None,
    sessions_dir: Path | str | None = None,
    persist: bool = True,
) -> dict[str, Any] | None:
    """Capture and persist one terminal episode for a task.

    Args:
        task_id: Loop task identifier.
        record: Optional preloaded task record.
        outcome: Explicit outcome label; defaults to task status.
        verified: Explicit verification flag; defaults from status/goal.
        sessions_dir: Optional sessions root for distillation.
        persist: Write to the store when True.

    Returns:
        The episode mapping, or None when disabled or the task is unknown.
    """
    if not enabled():
        return None
    task_record = dict(record) if record is not None else _task_record(task_id)
    key = fingerprint_for(task_id, task_record)
    if not key:
        return None
    status = str(outcome or task_record.get("status", "") or "").lower()
    if verified is None:
        verified = status in VERIFIED_STATUSES or bool(task_record.get("goal_proven"))
    goal = scrub_targets(str(task_record.get("goal", "") or ""))[:240]
    steps = _distilled_steps(task_id, sessions_dir=sessions_dir)
    episode = {
        "ts": time.time(),
        "task_id": str(task_id or "")[:80],
        "fingerprint": key,
        "goal": goal,
        "outcome": status or "unknown",
        "verified": bool(verified),
        "steps": steps,
    }
    if persist:
        state = load_state()
        entries = state.setdefault("scenarios", {}).setdefault(key, [])
        entries.append(episode)
        cap = max(1, int(_config().get("max_episodes", DEFAULT_MAX_EPISODES)))
        if len(entries) > cap:
            state["scenarios"][key] = entries[-cap:]
        save_state(state)
    return episode


def record_task(task_id: str, **kwargs: Any) -> dict[str, Any] | None:
    """Convenience wrapper around :func:`capture_episode` for a task id."""
    return capture_episode(task_id, **kwargs)


def _tokens(text: str) -> set[str]:
    """Return lowercase alphanumeric tokens for goal similarity."""
    return {token for token in re.findall(r"[a-z0-9]{3,}", str(text or "").lower())}


def _similarity(left: str, right: str) -> float:
    """Return Jaccard overlap between two goal strings."""
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def episodes_for(fingerprint: str) -> list[dict[str, Any]]:
    """Return stored episodes for one scenario fingerprint."""
    entries = (load_state().get("scenarios") or {}).get(str(fingerprint or ""), [])
    return [dict(row) for row in entries if isinstance(row, Mapping)]


def recall(
    task_id: str = "",
    *,
    fingerprint: str = "",
    goal: str = "",
    record: Mapping[str, Any] | None = None,
    limit: int = 0,
    include_unverified: bool = False,
) -> list[dict[str, Any]]:
    """Recall verified episodes for a task's scenario fingerprint.

    Args:
        task_id: Task being planned; used to resolve the fingerprint/goal.
        fingerprint: Explicit scenario fingerprint override.
        goal: Explicit goal text override.
        record: Optional preloaded task record.
        limit: Maximum episodes (defaults to ``recall_limit`` config).
        include_unverified: Include episodes without a verified outcome.

    Returns:
        Ranked episode mappings (empty until at least one verified outcome
        exists for the scenario, unless ``include_unverified`` is set).
    """
    cfg = _config()
    if not cfg.get("enabled", True) or not cfg.get("recall", True):
        return []
    task_record = dict(record) if record is not None else (_task_record(task_id) if task_id else {})
    key = str(fingerprint or fingerprint_for(task_id, task_record) or "")
    if not key:
        return []
    rows = episodes_for(key)
    verified_rows = [row for row in rows if row.get("verified")]
    if not verified_rows and not include_unverified:
        return []
    goal_text = str(goal or task_record.get("goal", "") or "")
    weighted: list[tuple[float, float, dict[str, Any]]] = []
    for row in rows:
        verified = bool(row.get("verified"))
        if not verified and not include_unverified:
            continue
        weight = 2.0 if verified else 0.5
        similarity = _similarity(goal_text, str(row.get("goal", "") or ""))
        score = weight * (0.5 + 0.5 * similarity)
        weighted.append((score, float(row.get("ts", 0.0) or 0.0), row))
    weighted.sort(key=lambda item: (item[0], item[1]), reverse=True)
    cap = int(limit or cfg.get("recall_limit", DEFAULT_RECALL_LIMIT) or DEFAULT_RECALL_LIMIT)
    return [dict(row, score=round(score, 4)) for score, _ts, row in weighted[: max(1, cap)]]


def render_episodes(episodes: list[dict[str, Any]], max_chars: int = 1400) -> str:
    """Render recalled episodes as compact few-shot plan lines."""
    if not episodes:
        return ""
    lines = ["Verified episode plans for this scenario fingerprint:"]
    for index, row in enumerate(episodes, start=1):
        steps = " ; ".join(str(step)[:120] for step in (row.get("steps") or [])[:8])
        lines.append(
            f"{index}. outcome={row.get('outcome', '')} verified={bool(row.get('verified'))} "
            f"goal={str(row.get('goal', ''))[:100]}"
            + (f" :: {steps}" if steps else "")
        )
    return "\n".join(lines)[: max(120, int(max_chars))]


def prompt_block(
    task_id: str = "",
    graph: Any = None,
    *,
    goal: str = "",
    record: Mapping[str, Any] | None = None,
    limit: int = 0,
) -> str:
    """Return a fenced few-shot episode block for planner prompts.

    Args:
        task_id: Task being planned.
        graph: Optional exploration graph (unused today, kept for symmetry).
        goal: Optional goal text override.
        record: Optional preloaded task record.
        limit: Maximum episodes.

    Returns:
        Fenced prompt block, or an empty string when recall is empty.
    """
    del graph
    episodes = recall(task_id, goal=goal, record=record, limit=limit)
    if not episodes:
        return ""
    text = render_episodes(episodes)
    try:
        from modules.loop.boundary import fence

        return fence("episode_memory", text)
    except Exception:
        return text[:1600]


def report(fingerprint: str = "") -> dict[str, Any]:
    """Return a JSON-ready episode-memory report for the CLI."""
    state = load_state()
    scenarios = state.get("scenarios") or {}
    if fingerprint:
        rows = episodes_for(fingerprint)
        return {
            "config": _config(),
            "fingerprint": fingerprint,
            "episodes": rows,
            "verified": sum(1 for row in rows if row.get("verified")),
        }
    return {
        "config": _config(),
        "scenarios": {key: len(rows) for key, rows in sorted(scenarios.items())},
        "total": sum(len(rows) for rows in scenarios.values()),
    }


def clear(fingerprint: str = "") -> bool:
    """Clear one scenario or the whole episode store."""
    state = load_state()
    if fingerprint:
        (state.get("scenarios") or {}).pop(str(fingerprint), None)
    else:
        state["scenarios"] = {}
    return save_state(state)


__all__ = [
    "DEFAULT_MAX_EPISODES",
    "DEFAULT_RECALL_LIMIT",
    "EPISODE_FILE",
    "VERIFIED_STATUSES",
    "capture_episode",
    "clear",
    "enabled",
    "episode_path",
    "episodes_for",
    "fingerprint_for",
    "load_state",
    "prompt_block",
    "recall",
    "record_task",
    "render_episodes",
    "report",
    "save_state",
    "scrub_targets",
]
