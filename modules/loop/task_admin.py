"""Operator task administration over the loop stores and engines.

Owns the human CRUD surfaces that sit beside agent tools: task metadata,
goals, scope, constraints, attached assets, intent intervention, batch
control and task LLM resolution. Every function validates input and
delegates persistence to the existing stores/engine; none duplicates the
autonomous lifecycle.

The module follows the loop house style: lazy imports at call time so the
API surface stays importable without booting the engine and test seams on
``modules.lazy_loop`` keep working.
"""

from __future__ import annotations

import time
from typing import Any

MAX_TASK_NAME_RUNES = 200
MAX_BATCH_TASKS = 100
MAX_GOAL_TEXT = 4000
MAX_INTENT_MESSAGE = 4000
MAX_METADATA_BYTES = 16 * 1024
MAX_WORKER_MESSAGE_BYTES = 64 * 1024
MAX_SCOPE_VALUE = 300
MAX_CONSTRAINT_TEXT = 500
MAX_ASSET_ATTACH = 500
VALID_INTENT_ACTIONS = ("pause", "resume", "cancel")
VALID_INTENT_DELETE_MODES = ("soft", "hard")


def _host():
    """Return the host module at call time."""
    from modules import lazy_loop

    return lazy_loop


def _engine():
    """Build a fresh loop engine (lazy import)."""
    from modules.lazy_loop import LazyLoopEngine

    return LazyLoopEngine()


def _store():
    """Build a fresh task store (lazy import)."""
    from modules.lazy_loop import TaskStore

    return TaskStore()


def _graph(task_id: str):
    """Build the exploration graph for one task."""
    from modules.lazy_loop import ExplorationGraph

    return ExplorationGraph(task_id)


def _activity(task_id: str):
    """Build the activity log for one task."""
    from modules.lazy_loop import ActivityLog

    return ActivityLog(task_id)


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _require_task(task_id: str, store=None) -> dict:
    """Return the task record or raise ``KeyError``."""
    task_id = str(task_id or "").strip()
    if not task_id:
        raise KeyError("task not found")
    record = (store or _store()).get(task_id)
    if record is None:
        raise KeyError(f"unknown task: {task_id}")
    return record


def _revive(task_id: str, store=None) -> bool:
    """Return a paused, queued or terminal task to running state."""
    store = store or _store()
    record = store.get(task_id)
    if record is None:
        return False
    status = str(record.get("status", "") or "")
    if status == "running":
        return True
    try:
        return bool(store.set_status(task_id, "running"))
    except Exception:
        return False


def task_metadata_payload(record: dict) -> dict:
    """Return list-only task metadata for JSON responses."""
    record = record or {}
    return {
        "task_id": str(record.get("task_id", "")),
        "name": str(record.get("name", "") or ""),
        "pinned": bool(record.get("pinned", False)),
        "goal": str(record.get("goal", "")),
        "status": str(record.get("status", "")),
    }


def patch_metadata(task_id: str, body: dict) -> dict:
    """Patch a task's list-only metadata (name/pinned).

    Raises:
        KeyError: Unknown task.
        ValueError: Empty field set, empty name or overlong name.
    """
    store = _store()
    _require_task(task_id, store)
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    has_name = "name" in body
    has_pinned = "pinned" in body
    if not has_name and not has_pinned:
        raise ValueError("name or pinned is required")
    changes: dict[str, Any] = {}
    if has_name:
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValueError("task name must not be empty")
        if len(name) > MAX_TASK_NAME_RUNES:
            raise ValueError(f"task name must be at most {MAX_TASK_NAME_RUNES} characters")
        changes["name"] = name
    if has_pinned:
        changes["pinned"] = bool(body.get("pinned"))
    store.set_fields(task_id, changes)
    return task_metadata_payload(store.get(task_id) or {})


def _goal_row(node) -> dict:
    """Serialize one goal node for the operator surface."""
    meta = dict(getattr(node, "meta", {}) or {})
    return {
        "id": int(node.node_id),
        "node_id": int(node.node_id),
        "text": str(node.text or ""),
        "vulnclass": str(meta.get("vulnclass", "") or ""),
        "state": str(node.state or ""),
        "created": float(getattr(node, "created", 0.0) or 0.0),
        "updated": float(getattr(node, "updated", 0.0) or 0.0),
    }


def list_goals(task_id: str) -> list[dict]:
    """Return all goal nodes for one task."""
    store = _store()
    _require_task(task_id, store)
    return [_goal_row(node) for node in _graph(task_id).list("goal")][:10000]


def add_goal(task_id: str, text: str, vulnclass: str = "") -> dict:
    """Add one manual goal, wake the planner and revive the task."""
    store = _store()
    _require_task(task_id, store)
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("goal text must not be empty")
    if len(clean) > MAX_GOAL_TEXT:
        raise ValueError(f"goal text must be at most {MAX_GOAL_TEXT} characters")
    graph = _graph(task_id)
    node = graph.add_node(
        "goal",
        clean[:300],
        state="pending",
        meta={"vulnclass": str(vulnclass or "").strip()[:80], "origin": "human"},
    )
    _activity(task_id).emit("human", "goal", f"goal #{node.node_id} added: {clean[:160]}")
    _revive(task_id, store)
    return _goal_row(node)


def edit_goal(task_id: str, goal_id: int, text: str, vulnclass: str | None = None) -> dict:
    """Edit one goal text/vulnclass, notify the planner and revive the task."""
    store = _store()
    _require_task(task_id, store)
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("goal text must not be empty")
    if len(clean) > MAX_GOAL_TEXT:
        raise ValueError(f"goal text must be at most {MAX_GOAL_TEXT} characters")
    graph = _graph(task_id)
    node = graph.get(int(goal_id))
    if node is None or node.kind != "goal":
        raise KeyError(f"unknown goal: {goal_id}")
    old = str(node.text or "")
    node.text = clean[:300]
    if vulnclass is not None:
        node.meta["vulnclass"] = str(vulnclass or "").strip()[:80]
    node.updated = _now()
    graph._persist()
    _activity(task_id).emit("human", "goal", f"goal #{goal_id} edited from {old[:80]} to {clean[:80]}")
    _revive(task_id, store)
    return _goal_row(node)


def delete_goal(task_id: str, goal_id: int) -> bool:
    """Delete one goal node without reviving a terminal task."""
    store = _store()
    _require_task(task_id, store)
    graph = _graph(task_id)
    node = graph.get(int(goal_id))
    if node is None or node.kind != "goal":
        raise KeyError(f"unknown goal: {goal_id}")
    del graph.nodes[int(goal_id)]
    graph._persist()
    _activity(task_id).emit("human", "goal", f"goal #{goal_id} deleted")
    return True


def list_constraints(task_id: str) -> list[dict]:
    """Return task constraints with stable ids."""
    store = _store()
    _require_task(task_id, store)
    return store.list_constraints(task_id)


def add_constraint(task_id: str, text: str, kind: str = "deny", scope: str = "both") -> dict:
    """Add one manual allow/deny operation constraint."""
    store = _store()
    _require_task(task_id, store)
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("constraint text must not be empty")
    if len(clean) > MAX_CONSTRAINT_TEXT:
        raise ValueError(f"constraint text must be at most {MAX_CONSTRAINT_TEXT} characters")
    item = store.add_constraint(task_id, str(kind or "").strip().lower(), clean, str(scope or "both"), origin="human")
    _activity(task_id).emit("human", "constraint", f"{item.get('type')} constraint added: {clean[:160]}")
    return item


def edit_constraint(task_id: str, constraint_id: int, text: str, kind: str, scope: str | None = None) -> dict:
    """Edit one constraint kind/text (and optional scope)."""
    store = _store()
    _require_task(task_id, store)
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("constraint text must not be empty")
    item = store.update_constraint(task_id, int(constraint_id), str(kind or "").strip().lower(), clean)
    if scope is not None and str(scope) in ("planner", "worker", "both") and str(scope) != item.get("scope"):
        record = store.get(task_id) or {}
        for row in record.get("constraints", []) or []:
            if isinstance(row, dict) and int(row.get("id", 0) or 0) == int(constraint_id):
                row["scope"] = str(scope)
        store.set_fields(task_id, {"constraints": record.get("constraints", [])})
        item["scope"] = str(scope)
    _activity(task_id).emit("human", "constraint", f"constraint #{constraint_id} edited: {clean[:160]}")
    return item


def delete_constraint(task_id: str, constraint_id: int) -> bool:
    """Delete one constraint by id."""
    store = _store()
    _require_task(task_id, store)
    try:
        ok = store.delete_constraint(task_id, int(constraint_id))
    except KeyError:
        raise
    if ok:
        _activity(task_id).emit("human", "constraint", f"constraint #{constraint_id} deleted")
    return ok


def list_scope(task_id: str) -> list[dict]:
    """Return the task's authorized scope rows."""
    store = _store()
    _require_task(task_id, store)
    return store.list_scope(task_id)


def add_scope(task_id: str, kind: str, value: str, reason: str = "") -> dict:
    """Add one authorized scope row and insert it into the asset graph."""
    store = _store()
    _require_task(task_id, store)
    clean_value = str(value or "").strip()
    if not clean_value:
        raise ValueError("scope value must not be empty")
    if len(clean_value) > MAX_SCOPE_VALUE:
        raise ValueError(f"scope value must be at most {MAX_SCOPE_VALUE} characters")
    item = store.add_scope(task_id, str(kind or "ip").strip(), clean_value, str(reason or ""))
    try:
        from modules.lazy_loop import AssetGraph

        AssetGraph().insert(str(kind or "ip").strip(), clean_value, task_id=task_id)
    except Exception:
        pass
    _activity(task_id).emit("human", "scope", f"scope added: {kind}:{clean_value}")
    return item


def delete_scope(task_id: str, scope_id: int) -> bool:
    """Delete one scope row."""
    store = _store()
    _require_task(task_id, store)
    ok = store.delete_scope(task_id, int(scope_id))
    if ok:
        _activity(task_id).emit("human", "scope", f"scope #{scope_id} deleted")
    return ok


def _asset_row(node) -> dict:
    """Serialize one asset node."""
    return {
        "asset_id": int(getattr(node, "asset_id", 0)),
        "kind": str(getattr(node, "kind", "")),
        "value": str(getattr(node, "value", "")),
        "parent_id": int(getattr(node, "parent_id", 0) or 0),
        "tested": bool(getattr(node, "tested", False)),
        "meta": dict(getattr(node, "meta", {}) or {}),
    }


def _task_asset_ids(store, task_id: str) -> list[int]:
    """Return explicitly attached asset ids for a task."""
    record = store.get(task_id) or {}
    return [int(x) for x in (record.get("assets", []) or []) if str(x).isdigit()]


def list_task_assets(task_id: str) -> list[dict]:
    """Return explicitly attached assets plus task-scope derived assets."""
    from modules.lazy_loop import AssetGraph

    store = _store()
    record = _require_task(task_id, store)
    assets = AssetGraph()
    explicit = []
    for asset_id in _task_asset_ids(store, task_id):
        node = assets.get(asset_id)
        if node is not None:
            explicit.append(_asset_row(node))
    scoped = [_asset_row(n) for n in assets.scoped(record.get("scope", []))]
    return [{"attached": True, **row} for row in explicit] + [
        {"attached": False, **row} for row in scoped if row["asset_id"] not in {a["asset_id"] for a in explicit}
    ]


def attach_assets(task_id: str, asset_ids: list) -> dict:
    """Attach existing asset ids to a task record."""
    from modules.lazy_loop import AssetGraph

    store = _store()
    record = _require_task(task_id, store)
    assets = AssetGraph()
    current = set(_task_asset_ids(store, task_id))
    added: list[int] = []
    missing: list[int] = []
    for raw in (asset_ids or [])[:MAX_ASSET_ATTACH]:
        try:
            asset_id = int(raw)
        except (TypeError, ValueError):
            continue
        if assets.get(asset_id) is None:
            missing.append(asset_id)
            continue
        if asset_id not in current:
            current.add(asset_id)
            added.append(asset_id)
    store.set_fields(task_id, {"assets": sorted(current)})
    if added:
        _activity(task_id).emit("human", "assets", f"attached assets: {added}")
    return {"task_id": task_id, "added": added, "missing": missing, "assets": sorted(current)}


def detach_asset(task_id: str, asset_id: int) -> bool:
    """Detach one explicitly attached asset id from a task."""
    store = _store()
    _require_task(task_id, store)
    current = set(_task_asset_ids(store, task_id))
    if int(asset_id) not in current:
        return False
    current.discard(int(asset_id))
    store.set_fields(task_id, {"assets": sorted(current)})
    _activity(task_id).emit("human", "assets", f"detached asset #{asset_id}")
    return True


def asset_refs(task_id: str) -> dict:
    """Return finding/intent references anchored to assets for one task."""
    from modules.lazy_loop import AssetGraph

    store = _store()
    _require_task(task_id, store)
    graph = _graph(task_id)
    assets = AssetGraph()
    rows = []
    for asset in assets.scoped((store.get(task_id) or {}).get("scope", [])):
        anchored = graph.anchored_nodes(asset.asset_id)
        nodes = [graph.get(nid) for nid in anchored]
        rows.append(
            {
                **_asset_row(asset),
                "asset_refs": [
                    {
                        "node_id": int(n.node_id),
                        "kind": str(n.kind),
                        "state": str(n.state),
                        "text": str(n.text)[:200],
                    }
                    for n in nodes
                    if n is not None
                ],
                "intent_ids": [int(n.node_id) for n in nodes if n is not None and n.kind == "intent"],
                "finding_ids": [int(n.node_id) for n in nodes if n is not None and n.kind == "finding"],
            }
        )
    return {"task_id": task_id, "assets": rows, "total": len(rows)}


def intent_assets(task_id: str) -> dict:
    """Return intents with the assets each one anchors."""
    store = _store()
    _require_task(task_id, store)
    graph = _graph(task_id)
    rows = []
    for intent in graph.list("intent"):
        rows.append(
            {
                "intent_id": int(intent.node_id),
                "text": str(intent.text)[:200],
                "state": str(intent.state),
                "asset_ids": graph.anchors_for(intent.node_id),
            }
        )
    return {"task_id": task_id, "intents": rows, "total": len(rows)}


def coverage_graph(task_id: str) -> dict:
    """Return a node/edge coverage graph fusing task intents and assets."""
    from modules.lazy_loop import AssetGraph

    store = _store()
    record = _require_task(task_id, store)
    graph = _graph(task_id)
    assets = AssetGraph()
    nodes: list[dict] = []
    edges: list[dict] = []
    asset_rows = assets.scoped(record.get("scope", []))
    visible_ids = {a.asset_id for a in asset_rows}
    for asset in asset_rows:
        anchored = graph.anchored_nodes(asset.asset_id)
        nodes.append(
            {
                "id": f"asset:{asset.asset_id}",
                "kind": "asset",
                "label": asset.value,
                "asset_id": asset.asset_id,
                "tested": any(
                    graph.get(nid) is not None and graph.get(nid).kind == "intent" and graph.get(nid).state in ("done", "blocked", "exhausted", "stopped")
                    for nid in anchored
                ),
                "refs": len(anchored),
            }
        )
    for intent in graph.list("intent"):
        nodes.append(
            {
                "id": f"intent:{intent.node_id}",
                "kind": "intent",
                "label": str(intent.text)[:120],
                "intent_id": int(intent.node_id),
                "state": str(intent.state),
            }
        )
        for asset_id in graph.anchors_for(intent.node_id):
            if asset_id in visible_ids:
                edges.append({"source": f"intent:{intent.node_id}", "target": f"asset:{asset_id}", "kind": "anchors"})
    for finding in graph.list("finding"):
        nodes.append(
            {
                "id": f"finding:{finding.node_id}",
                "kind": "finding",
                "label": str(finding.text)[:120],
                "finding_id": int(finding.node_id),
                "severity": str(finding.meta.get("severity", "")),
            }
        )
        for asset_id in graph.anchors_for(finding.node_id):
            if asset_id in visible_ids:
                edges.append({"source": f"finding:{finding.node_id}", "target": f"asset:{asset_id}", "kind": "anchors"})
    return {"task_id": task_id, "nodes": nodes, "edges": edges, "assets": len(asset_rows)}


def control_batch(task_ids: list, action: str, reason: str = "") -> dict:
    """Apply pause/resume/stop to up to MAX_BATCH_TASKS tasks.

    Invalid or duplicate ids are reported per item rather than dropped.
    """
    key = str(action or "").strip().lower()
    if key not in ("pause", "resume", "stop"):
        raise ValueError("action must be pause|resume|stop")
    if not isinstance(task_ids, list) or not (1 <= len(task_ids) <= MAX_BATCH_TASKS):
        raise ValueError(f"task_ids must contain 1..{MAX_BATCH_TASKS} entries")
    engine = _engine()
    seen: set[str] = set()
    results = []
    for raw in task_ids:
        task_id = str(raw or "").strip()
        if not task_id or task_id in seen:
            continue
        seen.add(task_id)
        try:
            if key == "pause":
                ok = engine.pause_task(task_id, reason or "operator pause")
            elif key == "resume":
                ok = engine.resume_task(task_id)
            else:
                ok = engine.stop_task(task_id, reason or "stopped by operator")
            results.append({"id": task_id, "ok": bool(ok), "action": key})
        except KeyError:
            results.append({"id": task_id, "ok": False, "error": "task not found"})
        except Exception as exc:
            results.append({"id": task_id, "ok": False, "error": str(exc)[:160]})
    return {"action": key, "results": results, "ok": all(item.get("ok") for item in results) and bool(results)}


def _intent_node(task_id: str, intent_id: int):
    """Fetch an intent node or raise a typed error."""
    _require_task(task_id, _store())
    node = _graph(task_id).get(int(intent_id))
    if node is None:
        raise KeyError(f"intent not found: {intent_id}")
    if node.kind != "intent":
        raise ValueError("node is not an intent")
    return node


def control_intent(task_id: str, intent_id: int, action: str, reason: str = "", mode: str = "soft") -> dict:
    """Pause, resume or cancel one intent.

    Cancel maps onto the engine's soft/hard delete (reason required) and
    preserves the same lineage rules as the CLI.
    """
    key = str(action or "").strip().lower()
    if key not in VALID_INTENT_ACTIONS:
        raise ValueError("action must be pause|resume|cancel")
    _require_task(task_id, _store())
    graph = _graph(task_id)
    node = graph.get(int(intent_id))
    if node is None:
        raise KeyError(f"intent not found: {intent_id}")
    if node.kind != "intent":
        raise ValueError("node is not an intent")
    activity = _activity(task_id)
    if key == "pause":
        if node.state != "running":
            raise ValueError("only running intents can be paused")
        node.state = "paused"
        node.updated = _now()
        graph._persist()
        activity.emit("human", "intent-pause", f"intent #{intent_id} paused: {reason[:160]}", intent_id=intent_id)
        return {"id": int(intent_id), "state": "paused"}
    if key == "resume":
        if node.state != "paused":
            raise ValueError("only paused intents can be resumed")
        node.state = "open"
        node.updated = _now()
        graph._persist()
        activity.emit("human", "intent-resume", f"intent #{intent_id} resumed", intent_id=intent_id)
        return {"id": int(intent_id), "state": "open"}
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise ValueError("a cancel reason is required")
    if node.state not in ("open", "pending", "running", "paused"):
        raise ValueError("only open, running or paused intents can be cancelled")
    delete_mode = str(mode or "soft").strip().lower()
    if delete_mode not in VALID_INTENT_DELETE_MODES:
        raise ValueError("mode must be soft|hard")
    result = _engine().delete_intent(task_id, int(intent_id), mode=delete_mode, reason=clean_reason)
    state = "deleted" if delete_mode == "soft" else ""
    return {"id": int(intent_id), "state": state, "deleted": result}


def message_intent(task_id: str, intent_id: int, message: str, request_id: str = "") -> dict:
    """Inject a human message into a paused intent and reopen it."""
    _require_task(task_id, _store())
    clean = str(message or "").strip()
    if not clean:
        raise ValueError("message must not be empty")
    if len(clean) > MAX_INTENT_MESSAGE:
        raise ValueError(f"message must be at most {MAX_INTENT_MESSAGE} characters")
    graph = _graph(task_id)
    node = graph.get(int(intent_id))
    if node is None:
        raise KeyError(f"intent not found: {intent_id}")
    if node.kind != "intent":
        raise ValueError("node is not an intent")
    if node.state != "paused":
        raise ValueError("messages can only be sent to paused intents")
    store = _store()
    store.steer(task_id, int(intent_id), clean[:4000])
    node.state = "open"
    node.updated = _now()
    graph._persist()
    _activity(task_id).emit("human", "intent-message", f"intent #{intent_id} message: {clean[:160]}", intent_id=intent_id)
    _revive(task_id, store)
    return {
        "id": int(intent_id),
        "state": "open",
        "accepted": True,
        "request_id": str(request_id or "")[:128],
        "message": clean[:4000],
    }


def rerun_intent(task_id: str, intent_id: int) -> dict:
    """Reopen one blocked/exhausted/stopped/deleted intent and revive the task."""
    store = _store()
    _require_task(task_id, store)
    graph = _graph(task_id)
    node = graph.get(int(intent_id))
    if node is None:
        raise KeyError(f"intent not found: {intent_id}")
    if node.kind != "intent":
        raise ValueError("node is not an intent")
    if node.state not in ("blocked", "exhausted", "stopped", "deleted"):
        raise ValueError(f"intent in state {node.state} cannot be rerun")
    node.state = "open"
    node.meta.pop("deleted", None)
    node.meta.pop("delete_reason", None)
    node.updated = _now()
    graph._persist()
    _revive(task_id, store)
    _activity(task_id).emit("human", "intent-rerun", f"intent #{intent_id} reopened for rerun", intent_id=intent_id)
    return {"intent_id": int(intent_id), "state": "open"}


def rerun_blocked(task_id: str) -> dict:
    """Reopen every blocked intent of one task."""
    store = _store()
    _require_task(task_id, store)
    graph = _graph(task_id)
    reopened: list[int] = []
    for node in graph.list("intent", "blocked"):
        node.state = "open"
        node.updated = _now()
        reopened.append(int(node.node_id))
    if reopened:
        graph._persist()
        _revive(task_id, store)
        _activity(task_id).emit("human", "intent-rerun", f"reopened {len(reopened)} blocked intents")
    return {"task_id": task_id, "reopened": reopened, "count": len(reopened)}


def delete_task(task_id: str) -> dict:
    """Delete one task and its per-task store files."""
    return _engine().delete_task(task_id)


def task_llm_resolution(task_id: str) -> dict:
    """Return the effective per-task LLM chain and active member resolution."""
    store = _store()
    _require_task(task_id, store)
    state = store.llm_state(task_id)
    members = list(state.get("members") or [])
    active = int(state.get("active", 0) or 0)
    current = members[active] if members and 0 <= active < len(members) else {}
    profile: dict = {}
    try:
        from modules.local_llm_profile import resolve

        profile = dict(resolve().__dict__)
    except Exception:
        profile = {}
    return {
        "task_id": task_id,
        "source": "task_chain" if members else "global_profile",
        "members": members,
        "active": active,
        "active_member": current,
        "rotate": bool(state.get("rotate", False)),
        "exhausted": list(state.get("exhausted", []) or []),
        "global_profile": {
            "model": profile.get("model", ""),
            "host": profile.get("host", ""),
        },
    }


__all__ = [
    "MAX_BATCH_TASKS",
    "MAX_METADATA_BYTES",
    "MAX_TASK_NAME_RUNES",
    "MAX_WORKER_MESSAGE_BYTES",
    "add_constraint",
    "add_goal",
    "add_scope",
    "asset_refs",
    "attach_assets",
    "control_batch",
    "control_intent",
    "coverage_graph",
    "delete_constraint",
    "delete_goal",
    "delete_scope",
    "delete_task",
    "detach_asset",
    "edit_constraint",
    "edit_goal",
    "intent_assets",
    "list_constraints",
    "list_goals",
    "list_scope",
    "list_task_assets",
    "message_intent",
    "patch_metadata",
    "rerun_blocked",
    "rerun_intent",
    "task_llm_resolution",
    "task_metadata_payload",
]
