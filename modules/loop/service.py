"""Read-only loop service projections for operator HTTP surfaces.

Single home for the JSON projections backing the Loop Console endpoints:
task plan, capability ledger, web surface, identity evidence, objectives,
pivot state, labs catalog, experiments, flags and engine events. Routes
stay thin and delegate here; the service composes existing stores without
duplicating their logic or executing target commands.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from modules.loop import action_tools, paths

_log = logging.getLogger(__name__)

WEB_ASSET_KINDS = ("url", "service", "app", "endpoint")
DEFAULT_LIMIT = 50
MAX_LIST_LIMIT = 200
OBJECTIVES_LIMIT = 200
DEFAULT_EVENT_LIMIT = 200


def _finding_groups(graph: Any) -> dict[str, Any]:
    from modules.loop import finding_groups

    try:
        return finding_groups.group_findings(graph.list("finding"))
    except Exception:
        return {"groups": [], "count": 0, "ungrouped": 0}


def _task_view(record: dict[str, Any]) -> dict[str, Any]:
    """Return the public task metadata projection.

    Args:
        record: Raw task record from :class:`TaskStore`.

    Returns:
        Whitelisted task fields safe for operator JSON output.
    """
    return {
        "task_id": str(record.get("task_id", "")),
        "goal": str(record.get("goal", "")),
        "description": str(record.get("description", "")),
        "status": str(record.get("status", "")),
        "created": record.get("created"),
        "updated": record.get("updated"),
        "scope": list(record.get("scope") or []),
        "constraints": list(record.get("constraints") or []),
        "launch_context": dict(record.get("launch_context") or {}),
        "coverage_mode": bool(record.get("coverage_mode", False)),
    }


def _asset_view(node: Any) -> dict[str, Any]:
    """Return the compact public projection of one asset graph node.

    Args:
        node: ``AssetNode`` instance.

    Returns:
        Mapping with id, kind, value, tested flag and parent id.
    """
    return {
        "asset_id": int(getattr(node, "asset_id", 0) or 0),
        "kind": str(getattr(node, "kind", "")),
        "value": str(getattr(node, "value", "")),
        "tested": bool(getattr(node, "tested", False)),
        "parent_id": int(getattr(node, "parent_id", 0) or 0),
    }


def _objectives_path() -> Path:
    """Return the active sessions objectives JSONL path."""
    try:
        from modules.lazy_loop import SESSIONS_DIR

        return Path(SESSIONS_DIR) / "objectives.jsonl"
    except Exception:
        return paths.STORE_DIR.parent / "objectives.jsonl"


def _read_objectives(task_id: str) -> list[dict[str, Any]]:
    """Read objective rows owned by one task from the global JSONL queue.

    Args:
        task_id: Owning loop task identifier.

    Returns:
        Matching objective mappings in file order, bounded.
    """
    path = _objectives_path()
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    for raw in raw_lines[-OBJECTIVES_LIMIT:]:
        raw = raw.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        context = item.get("context")
        context_task = str(context.get("task_id", "")) if isinstance(context, dict) else ""
        if context_task == str(task_id):
            rows.append(item)
    return rows


class LoopService:
    """Compose loop store projections for the operator API.

    Args:
        store: Optional ``TaskStore`` instance (defaults to a fresh store).
        assets: Optional ``AssetGraph`` instance (defaults to the shared graph).
        graph_factory: Optional callable returning an ``ExplorationGraph`` for
            one task id (test seam).
    """

    def __init__(self, store: Any = None, assets: Any = None, graph_factory: Any = None) -> None:
        from modules.lazy_loop import TaskStore

        self.store = store if store is not None else TaskStore()
        self._assets = assets
        self._graph_factory = graph_factory

    def _asset_graph(self):
        """Return the injected or lazily constructed asset graph."""
        if self._assets is None:
            from modules.lazy_loop import AssetGraph

            self._assets = AssetGraph()
        return self._assets

    def _graph(self, task_id: str):
        """Return the exploration graph for one task."""
        if self._graph_factory is not None:
            return self._graph_factory(task_id)
        from modules.lazy_loop import ExplorationGraph

        return ExplorationGraph(str(task_id))

    def _record(self, task_id: str) -> dict[str, Any]:
        """Return one task record or raise ``KeyError`` when unknown."""
        record = self.store.get(str(task_id))
        if not isinstance(record, dict):
            raise KeyError(str(task_id))
        return record

    def tasks(self) -> list[dict[str, Any]]:
        """Return the public projection of every stored task.

        Returns:
            Task metadata rows ordered by task id.
        """
        rows = []
        for record in self.store.list():
            if not isinstance(record, dict):
                continue
            rows.append(_task_view(record))
        return rows

    def task_apt_distil(
        self, task_id: str, *, scenario_key: str = "", edr_profile: str = "", limit: int = 10
    ) -> dict[str, Any]:
        """Return scenario experience, prompt block and epoch reports for a task.

        Args:
            task_id: Task identifier.
            scenario_key: Optional scenario fingerprint override.
            edr_profile: Optional EDR profile override.
            limit: Max recent epoch reports.

        Returns:
            Mapping with the task, summarized experience, worker prompt block,
            recent epochs and rendered summary text.

        Raises:
            KeyError: When the task does not exist.
        """
        self._record(task_id)
        from modules.apt_distil import summary, worker_block
        from modules.apt_distil.epochs import recent_reports

        del edr_profile
        data = summary(task_id=task_id, scenario_key=scenario_key)
        return {
            "task_id": str(task_id),
            "summary": data,
            "block": worker_block(task_id, limit=5),
            "epochs": recent_reports(limit=limit),
        }

    def apt_distil(self, *, task_id: str = "", scenario_key: str = "", edr_profile: str = "", limit: int = 10) -> dict[str, Any]:
        """Return the global or task-scoped scenario-experience projection.

        Args:
            task_id: Optional task identifier for task-scoped summary/block.
            scenario_key: Optional scenario fingerprint filter.
            edr_profile: Optional EDR profile filter.
            limit: Max recent epoch reports.

        Returns:
            Mapping with summary, optional prompt block and recent epochs.
        """
        if task_id:
            return self.task_apt_distil(task_id, scenario_key=scenario_key, edr_profile=edr_profile, limit=limit)
        from modules.apt_distil import summary
        from modules.apt_distil.epochs import recent_reports

        del edr_profile
        return {
            "task_id": "",
            "summary": summary(scenario_key=scenario_key),
            "block": "",
            "epochs": recent_reports(limit=limit),
        }

    def task_plan(self, task_id: str) -> dict[str, Any]:
        """Return the planner view for one task.

        Args:
            task_id: Task identifier.

        Returns:
            Task metadata plus goals, intents, pending intents, hints and
            graph counters.

        Raises:
            KeyError: When the task does not exist.
        """
        record = self._record(task_id)
        graph = self._graph(str(task_id))
        overview = graph.overview()
        return {
            "task": _task_view(record),
            "goals": list(overview.get("goals") or []),
            "intents": list(overview.get("intents") or []),
            "pending": list(overview.get("pending") or []),
            "hints": list(overview.get("hints") or []),
            "counts": {
                "facts": int(overview.get("facts", 0) or 0),
                "findings": int(overview.get("findings", 0) or 0),
                "nodes": int(overview.get("nodes", 0) or 0),
                "edges": int(overview.get("edges", 0) or 0),
                "anchors": int(overview.get("anchors", 0) or 0),
            },
            "finding_groups": _finding_groups(self._graph(str(task_id))),
        }

    def task_findings_view(self, task_id: str, limit: int = 100) -> dict[str, Any]:
        """Return findings with verification metadata for one task.

        Args:
            task_id: Task identifier.
            limit: Maximum rows returned.

        Returns:
            Mapping with task id and finding rows.

        Raises:
            KeyError: When the task does not exist.
        """
        self._record(task_id)
        graph = self._graph(str(task_id))
        rows: list[dict[str, Any]] = []
        for node in graph.list("finding")[-max(1, int(limit or 100)) :]:
            meta = node.meta or {}
            rows.append(
                {
                    "id": int(node.node_id),
                    "text": str(node.text)[:300],
                    "severity": str(meta.get("severity", "")),
                    "status": str(meta.get("status", "")),
                    "verification": str(meta.get("verification", "")),
                    "poe_level": int(meta.get("poe_level", 0) or 0),
                    "evidence_quotes": list(meta.get("evidence_quotes", []) or [])[:10],
                    "fingerprint": str(meta.get("fingerprint", "")),
                }
            )
        return {"task_id": str(task_id), "findings": rows, "count": len(rows)}

    def task_capabilities(self, task_id: str) -> dict[str, Any]:
        """Return the capability ledger for one task.

        Args:
            task_id: Task identifier.

        Returns:
            Capability rows grouped by status plus rendered prompt block.

        Raises:
            KeyError: When the task does not exist.
        """
        self._record(task_id)
        from modules.loop import capabilities

        graph = self._graph(str(task_id))
        return {
            "task_id": str(task_id),
            "capabilities": capabilities.overview(graph),
            "rendered": capabilities.render_block(graph),
        }

    def task_web(self, task_id: str) -> dict[str, Any]:
        """Return web-facing assets and scoped coverage for one task.

        Args:
            task_id: Task identifier.

        Returns:
            Web asset rows, scoped coverage and untested web assets.

        Raises:
            KeyError: When the task does not exist.
        """
        record = self._record(task_id)
        graph = self._graph(str(task_id))
        assets = self._asset_graph()
        scope = list(record.get("scope") or [])
        seen: set[int] = set()
        targets: list[dict[str, Any]] = []
        for kind in WEB_ASSET_KINDS:
            for node in assets.scoped(scope, kind):
                asset_id = int(getattr(node, "asset_id", 0) or 0)
                if asset_id in seen:
                    continue
                seen.add(asset_id)
                targets.append(_asset_view(node))
        targets.sort(key=lambda row: row["asset_id"])
        total_assets = max(1, len(getattr(assets, "nodes", {}) or {}))
        untested = [
            row
            for row in (_asset_view(node) for node in assets.untested_for(graph, scope, limit=total_assets))
            if row["kind"] in WEB_ASSET_KINDS
        ]
        untested_ids = {row["asset_id"] for row in untested}
        by_type: dict[str, dict[str, int]] = {}
        tested_count = 0
        for row in targets:
            is_tested = row["asset_id"] not in untested_ids
            tested_count += int(is_tested)
            bucket = by_type.setdefault(row["kind"], {"total": 0, "tested": 0})
            bucket["total"] += 1
            bucket["tested"] += int(is_tested)
        total = len(targets)
        web_coverage = {
            "total": total,
            "tested": tested_count,
            "pct": round(100.0 * tested_count / total, 1) if total else 0.0,
            "by_type": by_type,
        }
        return {
            "task_id": str(task_id),
            "targets": targets,
            "assets": targets,
            "count": len(targets),
            "coverage": web_coverage,
            "untested": untested,
            "scope": scope,
        }

    def task_identity(self, task_id: str, baseline: str = "", comparison: str = "") -> dict[str, Any]:
        """Return identity evidence exchanges or compare two captured exchanges.

        Args:
            task_id: Task identifier.
            baseline: Optional baseline traffic digest.
            comparison: Optional comparison traffic digest.

        Returns:
            Identity diff result when both digests are supplied, otherwise
            the recent proxy exchange summaries.

        Raises:
            KeyError: When the task or a requested digest is unknown.
            ValueError: When only one digest is supplied.
        """
        self._record(task_id)
        base = str(baseline or "").strip()
        other = str(comparison or "").strip()
        if bool(base) != bool(other):
            raise ValueError("baseline and comparison are both required")
        if base and other:
            from modules.loop import identity_diff

            result = identity_diff.diff_task_identity(str(task_id), base, other)
            result["task_id"] = str(task_id)
            return result
        from modules.lazy_loop import TrafficLog
        from modules.loop.graph import scrub_secrets

        traffic = TrafficLog(str(task_id))
        exchanges: list[dict[str, Any]] = []
        for record in traffic.read(limit=MAX_LIST_LIMIT):
            meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
            if not str(meta.get("exchange_id", "") or ""):
                continue
            exchanges.append(
                {
                    "digest": str(record.get("digest", "")),
                    "ts": record.get("ts"),
                    "kind": str(record.get("kind", "")),
                    "template": scrub_secrets(str(record.get("template", "")))[:200],
                }
            )
        return {"task_id": str(task_id), "exchanges": exchanges, "count": len(exchanges)}

    def task_objectives(self, task_id: str) -> dict[str, Any]:
        """Return graph goals and queued objectives owned by one task.

        Args:
            task_id: Task identifier.

        Returns:
            Goal rows, matching objective rows and their count.

        Raises:
            KeyError: When the task does not exist.
        """
        self._record(task_id)
        graph = self._graph(str(task_id))
        goals = [
            {"id": node.node_id, "state": node.state, "text": node.text[:400]}
            for node in graph.list("goal")
        ]
        objectives = _read_objectives(str(task_id))
        return {
            "task_id": str(task_id),
            "goals": goals,
            "objectives": objectives,
            "count": len(objectives),
        }

    def task_signals(self, task_id: str, host: str = "", limit: int = 30) -> dict[str, Any]:
        """Return deterministic passive traffic leads for one task.

        Args:
            task_id: Task identifier.
            host: Optional host filter.
            limit: Maximum signals returned, clamped by the passive analyzer.

        Returns:
            Signal rows plus the rendered planner block.

        Raises:
            KeyError: When the task does not exist.
        """
        self._record(task_id)
        from modules.loop import passive_signals

        return passive_signals.query_task(str(task_id), host=str(host or ""), limit=limit)

    def task_chains(self, task_id: str) -> dict[str, Any]:
        """Return deterministic unlocked chains for one task graph.

        Args:
            task_id: Task identifier.

        Returns:
            Chain rows plus rendered planner block.

        Raises:
            KeyError: When the task does not exist.
        """
        self._record(task_id)
        from modules.loop import chain_perceptor

        graph = self._graph(str(task_id))
        return chain_perceptor.query_graph(graph)

    def pivots(self) -> dict[str, Any]:
        """Return the recorded pivot state summary."""
        return action_tools.pivot_status()

    def labs(self) -> dict[str, Any]:
        """Return the LazyBox lab and gym catalogue snapshot."""
        from modules import lazybox

        return lazybox.catalogue()

    def experiments(self, task_id: str = "", limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        """Return stored experiment records.

        Args:
            task_id: Optional owner filter.
            limit: Maximum rows, clamped by the action helper.

        Returns:
            Experiment rows and count.
        """
        return action_tools.list_experiments(task_id=str(task_id or ""), limit=limit)

    def flags(self, task_id: str = "", limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        """Return stored captured flags.

        Args:
            task_id: Optional owner filter.
            limit: Maximum rows, clamped by the action helper.

        Returns:
            Flag rows and count.
        """
        return action_tools.list_flags(task_id=str(task_id or ""), limit=limit)

    def events(
        self, after_id: int = 0, task_id: str = "", kind: str = "", limit: int = DEFAULT_EVENT_LIMIT
    ) -> list[dict[str, Any]]:
        """Return engine events newer than a cursor.

        Args:
            after_id: Exclusive event row id cursor.
            task_id: Optional task filter.
            kind: Optional event kind filter.
            limit: Maximum rows.

        Returns:
            Event mappings ordered oldest-first.
        """
        from modules.loop.event_store import EventStore

        return EventStore().events_after(after_id=after_id, task_id=str(task_id or ""), kind=str(kind or ""), limit=limit)

    plan = task_plan
    capabilities = task_capabilities
    web = task_web
    identity = task_identity
    objectives = task_objectives


__all__ = ["LoopService", "WEB_ASSET_KINDS"]
