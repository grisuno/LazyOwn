"""TriggerStore: persistent loop triggers stored in loop SQLite state.

The trigger catalogue is a durable table (``loop_triggers``) in the shared
loop-state database (``sessions/db/loop_state.db``), the same SQLite file
that holds the engine event spine. Legacy JSON trigger files are imported
once per scope and the SQLite table is the single source of truth
afterwards. Path resolution and JSON helpers stay resolved through the
loop core at call time, so legacy store redirections keep applying.

Verification hints from the ``cve_hot`` trigger are fingerprinted by
their evidence signature (``sha256`` of the normalized product and the
version-carrying banner text): the same signature never queues a
second pending hint inside the repeat window, a changed banner is new
evidence and re-proposes immediately.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Sequence

from modules.loop import state_db

TRIGGER_KINDS = (
    "interval",
    "finding",
    "goal",
    "timeout",
    "toolcall",
    "hint",
    "service",
    "task_create",
    "cve_hot",
    "ad_surface",
    "event",
)

HINT_REPEAT_TTL_SEC = 86400.0
HINT_FINGERPRINT_STORE = "hint_fingerprints.json"


def hint_fingerprint(row: dict) -> str:
    """Return the evidence signature of one hot-CVE candidate.

    The signature covers the CVE id, the normalized product token
    (generic words dropped, case folded) and the raw version banner:
    a bump of the banner version is new evidence and re-proposes the
    hint even inside the repeat window.

    Args:
        row: Hot match row with ``cve``, ``product`` and ``version``.

    Returns:
        Hex digest string.
    """
    try:
        from modules.lazy_heat import product_token

        product = product_token(row.get("product", "")) or product_token(row.get("cve", ""))
    except Exception:
        product = str(row.get("product", "")).strip().lower()
    seed = "|".join(
        (
            str(row.get("cve", "") or ""),
            product,
            str(row.get("version", "") or ""),
            str(row.get("host", "") or ""),
            str(row.get("port", "") or ""),
        )
    )
    return hashlib.sha256(seed.encode("utf-8", "replace")).hexdigest()


def prune_hint_fingerprints(store: dict, now: float, ttl: float = HINT_REPEAT_TTL_SEC) -> dict:
    """Return only the fresh fingerprints of a stored fingerprint map.

    Args:
        store: ``{fingerprint: last_seen_epoch}`` mapping.
        now: Current epoch seconds.
        ttl: Seconds a signature stays valid.

    Returns:
        Filtered mapping, ''-safe on malformed rows.
    """
    fresh: dict[str, float] = {}
    for key, seen in (store or {}).items():
        try:
            if now - float(seen) < float(ttl):
                fresh[str(key)] = float(seen)
        except (TypeError, ValueError):
            continue
    return fresh


def _tool_filter(item: dict) -> set[str]:
    """Return the lowercase tool-name filter of one toolcall trigger.

    The names come from ``tool_names`` (preferred), the legacy ``arg``
    field or, for a ``toolcall`` trigger, the shared ``tools`` field - all
    as a comma-separated list. An empty set means "any tool".

    Args:
        item: Stored trigger row.

    Returns:
        Set of lowercase tool names.
    """
    raw = item.get("tool_names") or item.get("arg") or []
    if not raw and str(item.get("kind", "")) == "toolcall":
        raw = item.get("tools") or []
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",") if part.strip()]
    return {str(name).strip().lower() for name in raw if str(name).strip()}


def _tool_call_rows(records: Sequence[dict], wanted: set[str]) -> list[dict]:
    """Extract tool-call rows from activity records.

    Two activity shapes count as a tool call: the shell guard row
    (``kind=tool``, text ``[action] command``) and the agentic tool row
    (``kind=agent-tool``, text ``name: result``). The matching ``result``
    row that follows a shell call is attached as its captured output.

    Args:
        records: New activity records since the trigger watermark.
        wanted: Lowercase tool-name allowlist; empty means any tool.

    Returns:
        Rows with ``tool``, ``input``, ``output``, ``intent``,
        ``tool_use_id`` and ``ts``, capped upstream by the caller.
    """
    rows: list[dict] = []
    for index, record in enumerate(records or []):
        kind = str(record.get("kind", ""))
        text = str(record.get("text", ""))
        if kind == "tool":
            name = "bash"
            tool_input = text.split("] ", 1)[1] if "] " in text else text
        elif kind == "agent-tool":
            name = text.split(":", 1)[0].strip().lower() or "agent-tool"
            tool_input = text
        else:
            continue
        if wanted and name not in wanted and "agent-tool" not in wanted:
            continue
        output = ""
        intent = int(record.get("intent_id", 0) or 0)
        for follow in (records or [])[index + 1 : index + 4]:
            if str(follow.get("kind", "")) == "result" and int(follow.get("intent_id", 0) or 0) == intent:
                output = str(follow.get("text", ""))[:1000]
                break
        rows.append(
            {
                "tool": name,
                "input": str(tool_input or "")[:1000],
                "output": output,
                "intent": intent,
                "tool_use_id": str(record.get("tool_use_id", "") or ""),
                "ts": float(record.get("ts", 0.0) or 0.0),
            }
        )
    return rows


def _run_fields(agent: str, message: str, tools: list[str] | str | None, action: str) -> dict:
    """Normalise the optional triggered-agent fields of one trigger.

    Args:
        agent: Specialist role; empty keeps the planner-only path.
        message: Operator instruction for the specialist.
        tools: Tool-name allowlist as a list or comma-separated string.
        action: Node kind the reply is written back as.

    Returns:
        Mapping with only the non-default run fields, so a planner-only
        trigger keeps its legacy shape on disk.
    """
    out: dict = {}
    agent = str(agent or "").strip()
    if agent:
        out["agent"] = agent[:80]
    message = str(message or "").strip()
    if message:
        out["message"] = message[:2000]
    if isinstance(tools, str):
        tools = [part.strip() for part in tools.split(",") if part.strip()]
    tool_list = [str(name).strip() for name in (tools or []) if str(name).strip()]
    if tool_list:
        out["tools"] = tool_list[:20]
    action = str(action or "fact").strip().lower()
    if action not in ("fact", "hint", "intent"):
        action = "fact"
    if action != "fact":
        out["action"] = action
    return out


def _core():
    """Import the loop core lazily to keep this module cycle-free."""
    import modules.lazy_loop as core

    return core


TRIGGER_SCHEMA_TOKEN = "loop_triggers"
TRIGGER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS loop_triggers (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    arg TEXT NOT NULL DEFAULT '',
    agent TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    payload TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_loop_triggers_scope ON loop_triggers(task_id, id);
CREATE TABLE IF NOT EXISTS loop_store_meta (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""
_TRIGGER_WRITE_LOCK = threading.RLock()


class TriggerStore:
    """Persistent event/interval triggers backed by the shared loop SQLite DB."""

    def __init__(self, task_id: str = "") -> None:
        """Bind trigger scope (global when task_id empty)."""
        self._task_id = str(task_id or "")

    def _conn(self) -> sqlite3.Connection:
        """Return the shared loop database connection with the trigger schema."""
        return state_db.ensure_schema(TRIGGER_SCHEMA_SQL, TRIGGER_SCHEMA_TOKEN)

    @staticmethod
    def _begin(conn: sqlite3.Connection) -> None:
        """Start an immediate write transaction on the connection."""
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")

    def _legacy_name(self) -> str:
        """Return the legacy JSON trigger store filename for this scope."""
        return f"triggers_{self._task_id}.json" if self._task_id else "triggers.json"

    @staticmethod
    def _encode(item: dict) -> str:
        """Serialize one trigger item for the SQLite payload column."""
        return json.dumps(item, ensure_ascii=False, default=str)

    @staticmethod
    def _decode_row(row: sqlite3.Row) -> dict | None:
        """Decode one stored trigger row back into its item mapping."""
        try:
            item = json.loads(row["payload"] or "{}")
        except Exception:
            item = {}
        if not isinstance(item, dict):
            item = {}
        item["id"] = int(row["id"])
        item.setdefault("kind", str(row["kind"] or ""))
        item.setdefault("arg", str(row["arg"] or ""))
        item.setdefault("enabled", bool(row["enabled"]))
        return item

    def _insert(self, conn: sqlite3.Connection, item: dict) -> None:
        """Insert one trigger item row."""
        conn.execute(
            "INSERT INTO loop_triggers (id, task_id, kind, arg, agent, enabled, payload) VALUES (?,?,?,?,?,?,?)",
            (
                int(item.get("id", 0) or 0),
                self._task_id,
                str(item.get("kind", "") or ""),
                str(item.get("arg", "") or "")[:300],
                str(item.get("agent", "") or "")[:80],
                1 if item.get("enabled", True) else 0,
                self._encode(item),
            ),
        )

    def _update(self, conn: sqlite3.Connection, item: dict) -> None:
        """Update one stored trigger row in place."""
        conn.execute(
            "UPDATE loop_triggers SET kind=?, arg=?, agent=?, enabled=?, payload=? WHERE id=? AND task_id=?",
            (
                str(item.get("kind", "") or ""),
                str(item.get("arg", "") or "")[:300],
                str(item.get("agent", "") or "")[:80],
                1 if item.get("enabled", True) else 0,
                self._encode(item),
                int(item.get("id", 0) or 0),
                self._task_id,
            ),
        )

    def _ensure_legacy_import(self, conn: sqlite3.Connection) -> None:
        """Import a legacy JSON trigger file once into the SQLite table."""
        marker = f"legacy_triggers:{self._task_id}"
        if conn.execute("SELECT 1 FROM loop_store_meta WHERE name = ?", (marker,)).fetchone():
            return
        items: list[dict] = []
        try:
            import time as _time

            path = _core()._store_path(self._legacy_name())
            payload = _core()._load_json(path, {"items": []})
            raw = payload.get("items", []) if isinstance(payload, dict) else []
            items = [dict(item) for item in raw if isinstance(item, dict)]
        except Exception:
            items = []
        with _TRIGGER_WRITE_LOCK:
            self._begin(conn)
            try:
                for item in items:
                    item_id = int(item.get("id", 0) or 0)
                    if item_id <= 0:
                        continue
                    item["id"] = item_id
                    self._insert(conn, item)
                conn.execute(
                    "INSERT OR REPLACE INTO loop_store_meta (name, value) VALUES (?, ?)",
                    (marker, str(int(_time.time()))),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _load(self) -> dict:
        """Load the trigger items of this scope from SQLite."""
        conn = self._conn()
        self._ensure_legacy_import(conn)
        rows = conn.execute(
            "SELECT id, kind, arg, enabled, payload FROM loop_triggers WHERE task_id = ? ORDER BY id",
            (self._task_id,),
        ).fetchall()
        items = [item for item in (self._decode_row(row) for row in rows) if item is not None]
        seq = max((int(item.get("id", 0) or 0) for item in items), default=0)
        return {"seq": seq, "items": items}

    def _insert_item(self, build) -> dict:
        """Allocate the next global trigger id and insert one built item."""
        conn = self._conn()
        with _TRIGGER_WRITE_LOCK:
            self._begin(conn)
            try:
                row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM loop_triggers").fetchone()
                item = build(int(row[0] or 0) + 1)
                self._insert(conn, item)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return item

    def _update_changed(self, items: list[dict], before: dict[int, str]) -> None:
        """Persist only trigger rows whose serialized payload changed."""
        changed = [
            item
            for item in items
            if self._encode(item) != before.get(int(item.get("id", 0) or 0))
        ]
        if not changed:
            return
        conn = self._conn()
        with _TRIGGER_WRITE_LOCK:
            self._begin(conn)
            try:
                for item in changed:
                    self._update(conn, item)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def add(
        self,
        kind: str,
        arg: str = "",
        every_sec: float = 0.0,
        agent: str = "",
        message: str = "",
        tools: list[str] | str | None = None,
        action: str = "fact",
    ) -> dict:
        """Register a trigger; interval needs every_sec, events fire on new rows.

        A trigger that declares ``agent`` becomes an event-driven
        specialist run (see ``modules.loop.triggered_agent``): the fired
        row carries the agent role, its operator message, the optional
        tool allowlist and the node kind the reply is written back as.
        Triggers without an agent stay planner-only hints.

        Args:
            kind: Trigger kind from ``TRIGGER_KINDS``.
            arg: Optional free argument (message fallback).
            every_sec: Interval for the ``interval`` kind.
            agent: Specialist role; empty keeps the planner-only path.
            message: Operator instruction handed to the specialist.
            tools: Optional tool-name allowlist (list or comma string).
            action: ``fact`` (default), ``hint`` or ``intent``.

        Returns:
            The stored trigger item.

        Raises:
            ValueError: When the kind is not one of ``TRIGGER_KINDS``.
        """
        from modules.trigger_policy import TRIGGER_POLICY

        if kind not in TRIGGER_KINDS:
            raise ValueError(f"kind must be one of {TRIGGER_KINDS}")

        def _build(next_id: int) -> dict:
            item = {
                "id": next_id,
                "kind": kind,
                "arg": (arg or "")[: TRIGGER_POLICY.arg_max_chars],
                "every_sec": float(every_sec or 0.0),
                "last_fire": 0.0,
                "watermark": 0,
                "enabled": True,
            }
            item.update(_run_fields(agent, message, tools, action))
            return item

        return self._insert_item(_build)

    def upsert_defaults(self, seeds: list[dict]) -> list[dict]:
        """Merge declarative seeds without duplicating or re-enabling.

        Args:
            seeds: Seed entries shaped like ``{kind, arg, every_sec, enabled}``.

        Returns:
            The trigger items added by this call.
        """
        conn = self._conn()
        with _TRIGGER_WRITE_LOCK:
            self._begin(conn)
            try:
                rows = conn.execute(
                    "SELECT id, kind, arg, enabled, payload FROM loop_triggers WHERE task_id = ? ORDER BY id",
                    (self._task_id,),
                ).fetchall()
                items = [item for item in (self._decode_row(row) for row in rows) if item is not None]
                existing = {
                    (
                        str(i.get("kind", "")),
                        str(i.get("arg", "")),
                        str(i.get("agent", "")),
                        str(i.get("task_id", "")),
                    )
                    for i in items
                }
                cursor = conn.execute("SELECT COALESCE(MAX(id), 0) FROM loop_triggers")
                next_id = int(cursor.fetchone()[0] or 0)
                added: list[dict] = []
                for seed in seeds:
                    kind = str(seed.get("kind", "")).strip()
                    if kind not in TRIGGER_KINDS:
                        continue
                    arg = str(seed.get("arg", "") or "")[:300]
                    agent = str(seed.get("agent", "") or "")[:80]
                    signature = (kind, arg, agent, str(seed.get("task_id", "") or ""))
                    if signature in existing:
                        continue
                    next_id += 1
                    item = {
                        "id": next_id,
                        "kind": kind,
                        "arg": arg,
                        "every_sec": float(seed.get("every_sec", 0.0) or 0.0),
                        "last_fire": 0.0,
                        "watermark": 0,
                        "enabled": bool(seed.get("enabled", True)),
                    }
                    item.update(
                        _run_fields(
                            seed.get("agent", ""),
                            seed.get("message", ""),
                            seed.get("tools"),
                            seed.get("action", "fact"),
                        )
                    )
                    if signature[3]:
                        item["task_id"] = signature[3]
                    self._insert(conn, item)
                    existing.add(signature)
                    added.append(item)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return added

    def remove(self, trigger_id: int) -> bool:
        """Delete a trigger from the scope table."""
        conn = self._conn()
        with _TRIGGER_WRITE_LOCK:
            self._begin(conn)
            try:
                cursor = conn.execute(
                    "DELETE FROM loop_triggers WHERE id = ? AND task_id = ?",
                    (int(trigger_id), self._task_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return int(cursor.rowcount or 0) > 0

    def set_enabled(self, trigger_id: int, enabled: bool) -> bool:
        """Flip one trigger's enabled flag in place."""
        conn = self._conn()
        with _TRIGGER_WRITE_LOCK:
            self._begin(conn)
            try:
                row = conn.execute(
                    "SELECT id, kind, arg, enabled, payload FROM loop_triggers WHERE id = ? AND task_id = ?",
                    (int(trigger_id), self._task_id),
                ).fetchone()
                if row is None or bool(row["enabled"]) == bool(enabled):
                    conn.commit()
                    return False
                item = self._decode_row(row) or {"id": int(trigger_id)}
                item["enabled"] = bool(enabled)
                self._update(conn, item)
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    def list(self) -> list[dict]:
        """Return all triggers."""
        return list(self._load().get("items", []))

    def ensure_service_trigger(self) -> bool:
        """Register the catalog trigger once so services fire the loop.

        The trigger is what turns ``lazyaddons`` / ``tools`` service
        metadata into an orchestrator event: whenever a new service
        asset lands, the next round fires with the matching addon and
        tool names attached.
        """
        if any(item.get("kind") == "service" for item in self.list()):
            return False
        self.add("service")
        return True

    def ensure_cve_hot_trigger(self) -> bool:
        """Register the hot-CVE trigger once so fresh intel fires the loop.

        Every round, services newer than the watermark are correlated
        against keyless exploit intelligence (KEV, EPSS, public
        exploits); hot or warm matches steer the planner with a
        verification hint instead of raw scanning.
        """
        if any(item.get("kind") == "cve_hot" for item in self.list()):
            return False
        self.add("cve_hot", every_sec=3600.0)
        return True

    def ensure_ad_surface_trigger(self) -> bool:
        """Register the AD-surface trigger once so Windows identity fires it.

        Every cycle, services newer than the watermark are graded for the
        Windows network-attack families (LLMNR, SMB relay, mitm6,
        NTLMv1 downgrade); only ``viable`` or ``needs_evidence`` grades
        surface as operator hints, kinetic steps stay operator-gated.
        """
        if any(item.get("kind") == "ad_surface" for item in self.list()):
            return False
        self.add("ad_surface", every_sec=1800.0)
        return True

    def due(self, task_id: str, graph, activity, assets=None, store=None) -> Sequence[dict]:
        """Evaluate triggers like the scheduler tick; fires at most once each.

        The ``service`` and ``task_create`` kinds need the asset graph /
        task store: pass them to enable those events, the rest stay
        graph/activity driven.
        """
        core = _core()
        items = self._load().get("items", [])
        before = {int(item.get("id", 0) or 0): self._encode(item) for item in items}
        fired: list[dict] = []
        now = core._now()
        for item in items:
            if not item.get("enabled"):
                continue
            kind = item.get("kind")
            if kind == "interval":
                if now - float(item.get("last_fire", 0.0)) >= max(5.0, float(item.get("every_sec", 60.0))):
                    item["last_fire"] = now
                    fired.append({"kind": "interval", "id": item["id"]})
            elif kind == "event":
                from modules import campaign_events

                event_id = str(item.get("arg", "") or "")
                result = campaign_events.read_matches(
                    event_id,
                    int(item.get("watermark", 0) or 0),
                    window_sec=float(item.get("window_sec", 0.0) or 0.0),
                    fired=item.get("fired_digests") or {},
                    now=now,
                )
                if int(result.get("watermark", 0) or 0) != int(item.get("watermark", 0) or 0):
                    item["watermark"] = int(result["watermark"])
                if result.get("fired") != (item.get("fired_digests") or {}):
                    item["fired_digests"] = result.get("fired") or {}
                matches_rows = list(result.get("matches") or [])
                if not matches_rows:
                    continue
                if not item.get("agent") and graph is not None:
                    for match in matches_rows[:3]:
                        text = (
                            f"campaign event {event_id}: {match.get('title', '')} "
                            f"{match.get('description', '')}"
                        )[:300]
                        try:
                            graph.add_node(
                                "hint",
                                text,
                                state="pending",
                                meta={
                                    "source": "campaign_event",
                                    "event_id": event_id,
                                    "event_row": int(match.get("id", 0) or 0),
                                },
                            )
                        except Exception:
                            pass
                fired.append(
                    {
                        "kind": "event",
                        "id": item["id"],
                        "event_id": event_id,
                        "count": len(matches_rows),
                        "ids": [int(match.get("id", 0) or 0) for match in matches_rows],
                        "events": matches_rows,
                        "details": campaign_events.describe(matches_rows),
                    }
                )
            elif kind == "finding":
                current = [n.node_id for n in graph.list("finding")]
                new = [i for i in current if i > int(item.get("watermark", 0))]
                if new:
                    item["watermark"] = max(new)
                    fired.append({"kind": "finding", "ids": new, "id": item["id"]})
            elif kind == "goal":
                met = [n.node_id for n in graph.list("goal", "done")]
                seen = set(item.get("fired_goals", []))
                new = [i for i in met if i not in seen]
                if new:
                    item["fired_goals"] = sorted(seen | set(new))
                    fired.append({"kind": "goal", "ids": new, "id": item["id"]})
            elif kind == "hint":
                pending = [n.node_id for n in graph.list("hint", "pending")]
                new = [i for i in pending if i > int(item.get("watermark", 0))]
                if new:
                    item["watermark"] = max(new)
                    fired.append({"kind": "hint", "ids": new, "id": item["id"]})
            elif kind == "toolcall":
                if activity is None:
                    continue
                try:
                    marker = getattr(activity, "since_marker", None)
                    if callable(marker):
                        fresh, total = marker(int(item.get("watermark", 0)), limit=100)
                    else:
                        total = activity.count()
                        fresh = activity.since(int(item.get("watermark", 0)), limit=100)
                except Exception:
                    total = len(activity.read(2000))
                    fresh = activity.read(2000)[int(item.get("watermark", 0)) :][:100]
                if total <= int(item.get("watermark", 0)):
                    continue
                wanted = _tool_filter(item)
                calls = _tool_call_rows(fresh, wanted)
                item["watermark"] = total
                if calls:
                    fired.append(
                        {
                            "kind": "toolcall",
                            "total": total,
                            "tools": sorted({call["tool"] for call in calls}),
                            "calls": calls[:8],
                            "id": item["id"],
                        }
                    )
            elif kind == "service":
                if assets is None:
                    continue
                fresh = [a for a in assets.list("service") if a.asset_id > int(item.get("watermark", 0))]
                if fresh:
                    item["watermark"] = max(a.asset_id for a in fresh)
                    addon_hits: list[str] = []
                    try:
                        from modules.auto_registry import addon_hits_for

                        for asset in fresh[:8]:
                            for name, source in addon_hits_for(asset.value, limit=3):
                                label = f"{name}:{source}"
                                if label not in addon_hits:
                                    addon_hits.append(label)
                    except Exception:
                        addon_hits = []
                    fired.append(
                        {
                            "kind": "service",
                            "ids": [a.asset_id for a in fresh],
                            "services": [a.value for a in fresh[:8]],
                            "addons": addon_hits[:8],
                            "id": item["id"],
                        }
                    )
            elif kind == "ad_surface":
                if assets is None:
                    continue
                fresh = [a for a in assets.list("service") if a.asset_id > int(item.get("watermark", 0))]
                if not fresh:
                    continue
                batch = fresh[:8]
                item["watermark"] = max(a.asset_id for a in batch)
                from modules import lazy_netattack

                host_services: dict[str, dict[str, dict[str, str]]] = {}
                os_hints: dict[str, str] = {}
                try:
                    from modules.world_model import get_world_model

                    world = get_world_model().snapshot()
                    for ip, host in (world.get("hosts", {}) or {}).items():
                        if not isinstance(host, dict):
                            continue
                        os_hints[str(ip)] = str(host.get("os_hint", "") or "")
                        for port, svc in (host.get("services", {}) or {}).items():
                            svc = svc if isinstance(svc, dict) else {"name": str(svc)}
                            host_services.setdefault(str(ip), {})[str(port)] = {
                                "name": str(svc.get("name", "")),
                                "version": str(svc.get("version", "") or ""),
                            }
                except Exception:
                    pass
                if not host_services:
                    continue
                for asset in batch:
                    parts = str(asset.value or "").split()
                    if len(parts) >= 2:
                        host_services.setdefault(parts[1], {})[parts[0]] = {"name": " ".join(parts[2:])}
                evidence = lazy_netattack.SurfaceEvidence(
                    services=host_services,
                    os_hints=os_hints,
                    signing=read_signing_evidence(),
                    lm_compat={},
                )
                decisions = lazy_netattack.surface_decision(evidence)
                actionable = [
                    row
                    for row in decisions.values()
                    if row.verdict in (lazy_netattack.VERDICT_VIABLE, lazy_netattack.VERDICT_NEEDS_EVIDENCE)
                ]
                if not actionable:
                    continue
                fingerprints: dict = {}
                store_changed = False
                try:
                    fingerprints = prune_hint_fingerprints(
                        core._load_json(core._store_path(HINT_FINGERPRINT_STORE), {}), now, HINT_REPEAT_TTL_SEC
                    )
                except Exception:
                    fingerprints = {}
                for row in actionable:
                    fingerprint = f"ad_surface:{row.family}:{','.join(row.targets)[:200]}"
                    if fingerprint in fingerprints:
                        continue
                    try:
                        graph.add_node(
                            "hint", lazy_netattack.hint_text(row), state="pending", meta={"family": row.family}
                        )
                    except Exception:
                        pass
                    fingerprints[fingerprint] = now
                    store_changed = True
                if store_changed:
                    try:
                        core._save_json(core._store_path(HINT_FINGERPRINT_STORE), fingerprints)
                    except Exception:
                        pass
                fired.append(
                    {
                        "kind": "ad_surface",
                        "ids": [a.asset_id for a in batch],
                        "services": [str(a.value) for a in batch],
                        "verdicts": [f"{row.family}:{row.verdict}" for row in actionable[:4]],
                        "id": item["id"],
                    }
                )
            elif kind == "task_create":
                if store is None:
                    continue
                current = [str(task.get("task_id", "")) for task in store.list()]
                seen = set(item.get("fired_tasks", []))
                fresh = [task_id_value for task_id_value in current if task_id_value not in seen]
                if fresh:
                    item["fired_tasks"] = sorted(seen | set(fresh))
                    fired.append({"kind": "task_create", "ids": fresh, "id": item["id"]})
            elif kind == "cve_hot":
                if assets is None:
                    continue
                fresh = [a for a in assets.list("service") if a.asset_id > int(item.get("watermark", 0))]
                if not fresh:
                    continue
                batch = fresh[:8]
                item["watermark"] = max(a.asset_id for a in batch)
                hits: list[dict] = []
                try:
                    from modules import lazy_cve_feed

                    services = []
                    try:
                        from modules.world_model import get_world_model

                        world = get_world_model().snapshot()
                        for ip, host in (world.get("hosts", {}) or {}).items():
                            if not isinstance(host, dict):
                                continue
                            for port, svc in (host.get("services", {}) or {}).items():
                                svc = svc if isinstance(svc, dict) else {"name": str(svc)}
                                full_version = str(svc.get("version", "") or "")
                                services.append(
                                    {
                                        "name": str(svc.get("name", "")),
                                        "product": full_version or str(svc.get("name", "")),
                                        "version": full_version,
                                        "host": str(ip),
                                        "port": str(port),
                                    }
                                )
                    except Exception:
                        services = []
                    if not services:
                        services = [
                            {
                                "name": (str(a.value or "").split() + [""])[1] or str(a.value),
                                "product": str(a.value or ""),
                                "host": "",
                                "port": "",
                            }
                            for a in batch
                        ]
                    hits = lazy_cve_feed.hot_matches(services[:24], allow_network=False)[:8]
                except Exception:
                    hits = []
                if hits:
                    fingerprints: dict = {}
                    try:
                        fingerprints = prune_hint_fingerprints(
                            core._load_json(core._store_path(HINT_FINGERPRINT_STORE), {}), now, HINT_REPEAT_TTL_SEC
                        )
                    except Exception:
                        fingerprints = {}
                    store_changed = False
                    for row in hits:
                        fingerprint = ""
                        try:
                            fingerprint = hint_fingerprint(row)
                            if fingerprint in fingerprints:
                                continue
                        except Exception:
                            fingerprint = ""
                        text = (
                            f"verify hot cve {row.get('cve', '')} (heat {row.get('heat', '')}, "
                            f"cvss {row.get('cvss', 0.0)}) on {row.get('host', '')}:{row.get('port', '')} "
                            f"{row.get('product', '')}: confirm the version and reproduce read-only"
                        )
                        try:
                            graph.add_node(
                                "hint",
                                text,
                                state="pending",
                                meta={"cve": row.get("cve", ""), "heat": row.get("heat", "")},
                            )
                        except Exception:
                            pass
                        if fingerprint:
                            fingerprints[fingerprint] = now
                            store_changed = True
                    if store_changed:
                        try:
                            core._save_json(core._store_path(HINT_FINGERPRINT_STORE), fingerprints)
                        except Exception:
                            pass
                    fired.append(
                        {
                            "kind": "cve_hot",
                            "ids": [a.asset_id for a in batch],
                            "services": [str(a.value) for a in batch],
                            "matches": hits,
                            "id": item["id"],
                        }
                    )
            elif kind == "timeout":
                fired.append({"kind": "timeout", "id": item["id"]})
        if fired:
            by_id = {int(item.get("id", 0)): item for item in items}
            for row in fired:
                item = by_id.get(int(row.get("id", 0))) or {}
                for key in ("agent", "message", "tools", "action", "arg", "task_id"):
                    if key in item and key not in row:
                        row[key] = item[key]
                row["merge"] = merge_mode(item)
                row["concurrency"] = concurrency_for(item)
        self._update_changed(items, before)
        return fired


__all__ = [
    "TRIGGER_KINDS",
    "TriggerStore",
    "HINT_REPEAT_TTL_SEC",
    "HINT_FINGERPRINT_STORE",
    "hint_fingerprint",
    "prune_hint_fingerprints",
    "read_signing_evidence",
    "apply_merge",
    "concurrency_for",
    "merge_hits",
    "merge_mode",
]


def read_signing_evidence(store_dir=None) -> dict[str, str]:
    """Load operator-attested SMB signing evidence per host.

    Evidence file: ``sessions/smb_signing.json`` — operator writes ``{"host":
    "nmap smb-security-mode output..."}`` after the discovery probe; the
    ad_surface trigger grades relay viability from it. Untrusted text: the
    hint only repeats what was attested.

    Returns:
        Mapping of host to signing evidence text, ``{}`` when unset.
    """
    import json as _json
    from pathlib import Path as _Path

    pth = store_dir
    if pth is None:
        try:
            from modules import lazy_loop as _loop

            pth = _loop._store_path("smb_signing.json")
        except Exception:
            pth = _Path("sessions") / "smb_signing.json"
    try:
        payload = _json.loads(_Path(pth).read_text(encoding="utf-8", errors="replace"))
        return {str(k): str(v)[:600] for k, v in payload.items() if isinstance(payload, dict)}
    except Exception:
        return {}


def merge_mode(item: dict) -> str:
    """Return the merge policy of one trigger.

    Args:
        item: Stored trigger row.

    Returns:
        ``none``, ``by_task`` or ``all``.
    """
    raw = str((item or {}).get("merge", "") or "").strip().lower()
    return raw if raw in ("none", "by_task", "all") else "none"


def concurrency_for(item: dict) -> dict:
    """Return the execution concurrency of one trigger.

    Args:
        item: Stored trigger row.

    Returns:
        ``{"mode": "serial"|"parallel", "max_parallel": int}``.
    """
    raw = str((item or {}).get("concurrency", "") or "serial").strip().lower()
    try:
        max_parallel = max(1, int((item or {}).get("max_parallel", 1) or 1))
    except (TypeError, ValueError):
        max_parallel = 1
    return {"mode": "parallel" if raw == "parallel" else "serial", "max_parallel": max_parallel}


def merge_hits(hits: list[dict]) -> list[dict]:
    """Collapse fired rows using each trigger's own merge policy.

    Args:
        hits: Fired trigger rows carrying ``merge`` and optional
            ``id``/``trigger_id``/``task_id``.

    Returns:
        Deduplicated rows preserving order.
    """
    out: list[dict] = []
    seen: set[tuple] = set()
    for row in hits or []:
        mode = merge_mode(row)
        if mode == "all":
            out.append(row)
            continue
        trigger = row.get("id", row.get("trigger_id", row.get("kind", "")))
        key = (str(row.get("task_id", "") or ""),) if mode == "by_task" else (str(trigger),)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def apply_merge(hits: list[dict], mode: str) -> list[dict]:
    """Collapse a trigger burst according to its merge policy.

    Args:
        hits: Fired trigger rows.
        mode: ``none`` (first only), ``by_task`` or ``all``.

    Returns:
        The selected rows, preserving order.
    """
    rows = list(hits or [])
    key = str(mode or "none").strip().lower()
    if key == "all":
        return rows
    if key == "by_task":
        seen: set[str] = set()
        out: list[dict] = []
        for row in rows:
            task_id = str(row.get("task_id", "") or "")
            if task_id in seen:
                continue
            seen.add(task_id)
            out.append(row)
        return out
    return rows[:1]
