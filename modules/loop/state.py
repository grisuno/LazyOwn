"""Loop state stores: assets, gates, wake log, budget and runtime tracker.

Extracted from ``modules.lazy_loop`` so the god object stops owning the
stateful bookkeeping every loop contract shares. Cross-class helpers that
still live in the host module (scope matching, gate rules, token guard,
wake signalling, mediation telemetry) resolve through call-time lookups:
this keeps the historical seams (``modules.lazy_loop._TOKEN_POLICY``,
``modules.lazy_loop._LEASE_STORE``, ``modules.lazy_loop.SESSIONS_DIR``)
working unchanged.

``modules.lazy_loop`` re-exports every moved name and constant.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from modules.loop.vocabulary import ENGINE_DEFAULT_MAX_ROUNDS, EXPLORATION_TERMINAL_STATES, INTENT_OPEN_STATES


def _ctx():
    """Return the loop composition context for call-time lookups."""
    from modules.loop.context import LoopRuntime

    return LoopRuntime.context()


def _now() -> float:
    """Return current epoch seconds (leaf shim)."""
    from modules.loop.paths import now_epoch

    return now_epoch()


def _store_path(name: str) -> Path:
    """Return JSON store path through the host seam.

    The host delegates to the leaf resolver at call time, so patching
    either ``modules.lazy_loop._store_path`` or
    ``modules.loop.paths.store_path`` keeps working.
    """
    from modules import lazy_loop as _host

    return _host._store_path(name)


def _load_json(path: Path, default: dict) -> dict:
    """Load JSON mapping from path or return default copy (leaf shim)."""
    from modules.loop.paths import load_json

    return load_json(path, default)


def _save_json(path: Path, payload: dict) -> None:
    """Atomically persist payload to path (leaf shim)."""
    from modules.loop.paths import save_json

    save_json(path, payload)


def _restrict_file(path: Path) -> None:
    """Best-effort chmod 600 on a secret-bearing file (leaf shim)."""
    from modules.loop.paths import restrict_file

    restrict_file(path)


def _append_jsonl(path: Path, rows: list[dict]) -> int:
    """Append rows as JSON lines (single JSONL store implementation)."""
    from core.atomic_store import append_jsonl

    return append_jsonl(path, rows)


def _read_jsonl(path: Path, limit: int = 0) -> list[dict]:
    """Read JSON lines from path, newest order preserved, errors skipped."""
    from core.atomic_store import read_jsonl

    return read_jsonl(path, limit)


def scrub_secrets(text: str) -> str:
    """Mask API keys/tokens before a string reaches logs or the panel."""
    from core.hardening import redact_text

    return redact_text(str(text or ""))


def _bounded_activity_data(value, remaining: list[int]):
    """Return a JSON-safe, scrubbed copy of ``value`` within the budget.

    Args:
        value: Arbitrary activity payload value.
        remaining: One-element mutable character budget.

    Returns:
        The cleaned value, or None when the budget or type rejects it.
    """
    if remaining[0] <= 0:
        return None
    if isinstance(value, str):
        text = scrub_secrets(value)[: remaining[0]]
        remaining[0] -= len(text)
        return text
    if isinstance(value, dict):
        cleaned: dict[str, object] = {}
        for key, item in value.items():
            result = _bounded_activity_data(item, remaining)
            if result is not None:
                cleaned[str(key)[:64]] = result
        return cleaned
    if isinstance(value, (list, tuple)):
        items: list[object] = []
        for item in value:
            result = _bounded_activity_data(item, remaining)
            if result is not None:
                items.append(result)
        return items
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return None


def wake_task(*args, **kwargs):
    """Signal a task wake event through the host implementation."""
    from modules import lazy_loop as _host

    return _host.wake_task(*args, **kwargs)


def mediation_telemetry(*args, **kwargs):
    """Emit mediation telemetry through the host implementation."""
    from modules import lazy_loop as _host

    return _host.mediation_telemetry(*args, **kwargs)


def _scope_covers(*args, **kwargs):
    """Match a target against the operator scope through the host."""
    from modules import lazy_loop as _host

    return _host._scope_covers(*args, **kwargs)


def _slug(value: str) -> str:
    """Normalize value into a dedupe key fragment."""
    return re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")


def _match_gate_rule(*args, **kwargs):
    """Match an asset gate rule through the host implementation."""
    from modules import lazy_loop as _host

    return _host._match_gate_rule(*args, **kwargs)


def _lease_store():
    """Return the shared claim-lease store through the historical seam."""
    from modules import lazy_loop as _host

    return _host._lease_store()


def _engine_default_max_rounds() -> int:
    """Return the engine round default from the vocabulary leaf."""
    return ENGINE_DEFAULT_MAX_ROUNDS


def token_guard(*args, **kwargs):
    """Apply the token guard through the host implementation."""
    from modules import lazy_loop as _host

    return _host.token_guard(*args, **kwargs)


ASSET_KINDS = ("root_domain", "subdomain", "ip", "cidr", "url", "service", "app", "endpoint", "cred", "fingerprint")

ABORT_CAUSES = (
    "shutdown",
    "goal_met",
    "paused",
    "killed",
    "timeout",
    "budget",
    "user",
    "degraded",
    "handoff",
    "pentest_mode",
    "autopwn_fallback",
    "token_budget",
)

DEFAULT_MAX_TOOLCALLS = 200

DEFAULT_MAX_FINDINGS = 50

ACTIVITY_DATA_CHAR_LIMIT = 24000

WAKE_SUPPRESSED_KINDS = frozenset(
    {
        "tool",
        "result",
        "llm",
        "stream",
        "think",
        "model",
        "reply",
        "agent-turn",
        "agent-tool",
        "round",
        "wake",
        "heartbeat",
        "hb",
    }
)

ASSET_GATE_KINDS = ("exact_domain", "exact_ip", "exact_url", "fuzzy_domain", "fuzzy_ip", "fuzzy_url", "cidr")


@dataclass
class AssetNode:
    """Single node of the global asset graph."""

    asset_id: int
    kind: str
    value: str
    parent_id: int = 0
    dedupe_key: str = ""
    tested: bool = False
    created: float = field(default_factory=_now)
    meta: dict = field(default_factory=dict)


class AssetGraph:
    """Global shared asset truth across tasks."""

    def __init__(self) -> None:
        """Load persisted assets or start empty."""
        self._path = _store_path("assets.json")
        raw = _load_json(self._path, {"seq": 0, "nodes": []})
        self._seq = int(raw.get("seq", 0))
        self.nodes: dict[int, AssetNode] = {}
        for item in raw.get("nodes", []):
            try:
                node = AssetNode(**{k: v for k, v in item.items() if k in AssetNode.__dataclass_fields__})
                self.nodes[node.asset_id] = node
            except TypeError:
                continue
        self._lock = threading.Lock()

    def _persist(self) -> None:
        """Persist current assets to disk."""
        _save_json(self._path, {"seq": self._seq, "nodes": [asdict(n) for n in self.nodes.values()]})

    def dedupe_key(self, kind: str, value: str, parent_id: int = 0) -> str:
        """Compute program-owned dedupe key for an asset."""
        return f"{kind}:{parent_id}:{_slug(value)}"

    def insert(
        self, kind: str, value: str, parent_id: int = 0, meta: dict | None = None, task_id: str = ""
    ) -> AssetNode:
        """Insert asset or return existing node with same dedupe key.

        When ``task_id`` is given, the per-task block/allow asset gate
        applies in addition to the global blocklist.
        """
        if kind not in ASSET_KINDS:
            raise ValueError(f"unknown asset kind: {kind}")
        value = (value or "").strip()
        if not value:
            raise ValueError("asset value is required")
        if kind == "ip":
            from core.host_policy import is_ingestible_host

            if not is_ingestible_host(value):
                raise ValueError(f"invalid host asset value: {value!r}")
        elif kind == "cidr":
            import ipaddress

            try:
                ipaddress.ip_network(value, strict=False)
            except ValueError as exc:
                raise ValueError(f"invalid CIDR asset value: {value!r}") from exc
        gate = AssetGate(task_id) if task_id else AssetGate()
        verdict = gate.evaluate(value)
        if not verdict["allowed"]:
            raise ValueError(verdict["reason"])
        key = self.dedupe_key(kind, value, parent_id)
        with self._lock:
            for node in self.nodes.values():
                if node.dedupe_key == key:
                    return node
            self._seq += 1
            node = AssetNode(
                asset_id=self._seq, kind=kind, value=value, parent_id=parent_id, dedupe_key=key, meta=dict(meta or {})
            )
            self.nodes[node.asset_id] = node
            self._persist()
            return node

    def get(self, asset_id: int) -> AssetNode | None:
        """Return asset by id or None."""
        return self.nodes.get(int(asset_id))

    def list(self, kind: str = "") -> list[AssetNode]:
        """List assets optionally filtered by kind."""
        items = list(self.nodes.values())
        if kind:
            items = [n for n in items if n.kind == kind]
        return sorted(items, key=lambda n: n.asset_id)

    def delete(self, asset_id: int) -> bool:
        """Delete one asset node by id."""
        with self._lock:
            if int(asset_id) not in self.nodes:
                return False
            self.nodes.pop(int(asset_id), None)
            self._persist()
            return True

    def update_meta(self, asset_id: int, fields: dict) -> bool:
        """Merge attrs into one asset node and persist."""
        with self._lock:
            node = self.nodes.get(int(asset_id))
            if node is None:
                return False
            node.meta.update(dict(fields or {}))
            self._persist()
            return True

    def mark_tested(self, asset_id: int) -> bool:
        """Flag asset as tested by a worker intent."""
        with self._lock:
            node = self.nodes.get(int(asset_id))
            if node is None:
                return False
            node.tested = True
            self._persist()
            return True

    def coverage(self, scope: list[dict] | None = None) -> dict:
        """Compute tested/total coverage, optionally scoped."""
        items = list(self.nodes.values())
        if scope:
            wanted = {(s.get("kind"), s.get("value")) for s in scope if s.get("value")}
            items = [n for n in items if (n.kind, n.value) in wanted]
        total = len(items)
        tested = sum(1 for n in items if n.tested)
        by_type: dict[str, dict[str, int]] = {}
        for node in items:
            bucket = by_type.setdefault(node.kind, {"total": 0, "tested": 0})
            bucket["total"] += 1
            bucket["tested"] += int(node.tested)
        pct = round(100.0 * tested / total, 1) if total else 0.0
        return {"total": total, "tested": tested, "pct": pct, "by_type": by_type}

    def scoped(self, scope: list[dict] | None = None, kind: str = "") -> list[AssetNode]:
        """List assets owned by the task scope via ownership matching.

        A root domain in scope returns its subdomains, services and urls;
        a CIDR returns its hosts; an ip returns itself and its urls. With
        no scope the global list returns (non-task contexts stay unfiltered).
        """
        items = self.list(kind)
        if not scope:
            return items
        wanted = [(str(s.get("kind", "")), str(s.get("value", ""))) for s in scope if s.get("value")]
        return [n for n in items if any(_scope_covers(sk, sv, n) for sk, sv in wanted)]

    def coverage_for(self, graph=None, scope: list[dict] | None = None) -> dict:
        """Compute task-scoped coverage like the planner graph_overview.

        Tested means anchored to a terminal intent of THIS task, not the
        global flag polluted by other tasks on the same target.
        """
        items = list(self.nodes.values())
        if scope:
            wanted = [(str(s.get("kind", "")), str(s.get("value", ""))) for s in scope if s.get("value")]
            items = [n for n in items if any(_scope_covers(sk, sv, n) for sk, sv in wanted)]
        tested_ids: set[int] = set()
        if graph is not None:
            try:
                for node in graph.list("intent"):
                    if node.state in EXPLORATION_TERMINAL_STATES:
                        tested_ids.update(graph.anchors_for(node.node_id))
            except Exception:
                tested_ids = set()
        total = len(items)
        tested = sum(1 for n in items if n.asset_id in tested_ids)
        by_type: dict[str, dict[str, int]] = {}
        for node in items:
            bucket = by_type.setdefault(node.kind, {"total": 0, "tested": 0})
            bucket["total"] += 1
            bucket["tested"] += int(node.asset_id in tested_ids)
        pct = round(100.0 * tested / total, 1) if total else 0.0
        return {"total": total, "tested": tested, "pct": pct, "by_type": by_type}

    def untested_for(self, graph=None, scope: list[dict] | None = None, limit: int = 20) -> list[AssetNode]:
        """Return scope-filtered assets not yet covered by this task.

        Lazy list_untested_assets is per-task: global tested flag from
        other tasks must not starve a new task on the same target.
        An asset counts as covered only when this task already anchored
        it to a terminal intent.
        """
        scope = scope or []
        covered: set[int] = set()
        if graph is not None:
            try:
                for node in graph.list("intent"):
                    if node.state in EXPLORATION_TERMINAL_STATES:
                        covered.update(graph.anchors_for(node.node_id))
            except Exception:
                covered = set()
        items = [n for n in self.nodes.values() if n.asset_id not in covered]
        if scope:
            wanted = [(str(s.get("kind", "")), str(s.get("value", ""))) for s in scope if s.get("value")]
            items = [n for n in items if any(_scope_covers(sk, sv, n) for sk, sv in wanted)]
        items.sort(key=lambda n: (n.tested, n.asset_id))
        return items[: max(1, limit)]


class Frontier:
    """Pending-intent queue; workers claim exactly one intent each."""

    def __init__(self, graph: _ctx().ExplorationGraph) -> None:
        """Bind frontier to a task graph."""
        self.graph = graph
        self._lock = threading.Lock()

    def pending(self) -> list[_ctx().ExplorationNode]:
        """Return pending intents ordered by priority then id.

        In swarm mode, intents whose declared ``requires`` predicates are
        not yet satisfied by graph facts are excluded here, so a scout fact
        landing in the graph makes dependent intents claimable on the next
        evaluation without a planner round-trip.
        """
        items = [n for n in self.graph.list("intent") if n.state in INTENT_OPEN_STATES]
        try:
            from modules.loop import swarm

            if swarm.enabled():
                facts = swarm.graph_facts(self.graph)
                items = [n for n in items if swarm.intent_eligibility(n, facts)[0]]
        except Exception:
            pass
        return sorted(items, key=lambda n: (-n.priority, n.node_id))

    def claim_next(self) -> _ctx().ExplorationNode | None:
        """Atomically claim highest-priority pending intent (cross-process CAS)."""
        with self._lock:
            self.graph.reload()
            items = self.pending()
            if not items:
                return None
            node = items[0]
            if self.graph.compare_and_claim(node.node_id):
                self.graph.reload()
                claimed = self.graph.get(node.node_id)
                return claimed or node
            return None


class ActivityLog:
    """Per-step worker/planner trace, backing trace exchange."""

    def __init__(self, task_id: str) -> None:
        """Bind log to task."""
        self.task_id = task_id
        self._path = _store_path(f"activity_{task_id}.jsonl")

    def _next_id(self) -> int:
        """Return the next monotonic activity record id for this task.

        The counter lives in a sidecar JSON document under the cross-process
        file lock so concurrent workers never reuse or reorder record ids.

        Returns:
            Strictly increasing positive record id.
        """
        from core.atomic_store import update_json

        holder = {"id": 0}

        def _bump(document: dict) -> None:
            value = int(document.get("next_id", 0) or 0) + 1
            document["next_id"] = value
            holder["id"] = value

        update_json(self._path.with_suffix(".counter.json"), _bump, {"next_id": 0})
        return int(holder["id"])

    def emit(
        self,
        worker: str,
        kind: str,
        text: str,
        intent_id: int = 0,
        tool_use_id: str = "",
        data: dict | None = None,
    ) -> dict:
        """Append one activity record and return it.

        Args:
            worker: Emitting worker or engine component.
            kind: Record kind (``tool``, ``script``, ``round``, ...).
            text: Human-readable summary, secret-scrubbed and capped.
            intent_id: Owning intent node id, when any.
            tool_use_id: Tool-call correlation id, when any.
            data: Optional structured payload (e.g. the full lazymode
                script); scrubbed and bounded before it is stored.

        Returns:
            The appended record.
        """
        cleaned = scrub_secrets(text)
        record = {
            "id": self._next_id(),
            "ts": _now(),
            "task": self.task_id,
            "worker": worker,
            "kind": kind,
            "text": cleaned[:4000],
            "intent_id": int(intent_id),
            "tool_use_id": str(tool_use_id or "")[:32],
        }
        if data:
            bounded = _bounded_activity_data(data, [ACTIVITY_DATA_CHAR_LIMIT])
            if bounded:
                record["data"] = bounded
        _append_jsonl(self._path, [record])
        _restrict_file(self._path)
        if str(kind) not in WAKE_SUPPRESSED_KINDS:
            wake_task(self.task_id)
        _telemetry = mediation_telemetry()
        if _telemetry is not None:
            try:
                _telemetry.publish_event(self.task_id, worker, kind, cleaned)
            except Exception:
                pass
        return record

    def read(self, limit: int = 200) -> list[dict]:
        """Return most recent records up to limit."""
        return _read_jsonl(self._path, max(1, limit))

    def count(self) -> int:
        """Return the total number of activity records on disk.

        Used by watermark triggers (``toolcall``) so a slow round never
        re-fires the same records and a file longer than the read window
        still advances correctly.

        Returns:
            Total record count.
        """
        return len(_read_jsonl(self._path, 0))

    def since(self, index: int, limit: int = 100) -> list[dict]:
        """Return records newer than a zero-based watermark.

        Args:
            index: Zero-based position of the first unseen record.
            limit: Maximum records returned.

        Returns:
            Records in file order starting at ``index``.
        """
        rows = _read_jsonl(self._path, 0)
        return rows[max(0, int(index or 0)) :][: max(1, int(limit or 100))]

    def since_marker(self, index: int, limit: int = 100) -> tuple[list[dict], int]:
        """Return the new records and the total count in one file read.

        Watermark triggers need both values each round; reading the file
        twice would tax long campaigns for no reason.

        Args:
            index: Zero-based position of the first unseen record.
            limit: Maximum records returned.

        Returns:
            ``(rows, total)`` where ``rows`` are the records at/after
            ``index`` capped at ``limit`` and ``total`` is the full count.
        """
        rows = _read_jsonl(self._path, 0)
        return rows[max(0, int(index or 0)) :][: max(1, int(limit or 100))], len(rows)

    def for_intent(self, intent_id: int) -> list[dict]:
        """Return records for one intent."""
        return [r for r in self.read(2000) if int(r.get("intent_id", 0)) == int(intent_id)]

    def trace(self, intent_id: int, query: str = "", step_id: int = 0, limit: int = 50) -> dict:
        """Work-scoped trace view like get_worker_trace.

        Steps are 1-based positions in the intent's own stream. With
        ``step_id`` set, returns that step's full record; otherwise the
        step flow, optionally filtered inline by ``query``.

        Args:
            intent_id: Work (intent) to lock onto.
            query: Inline keyword filter over step text.
            step_id: 1-based step to fetch in full (0 means list).
            limit: Max steps to list.

        Returns:
            Dict with intent_id, steps/total or the single step.
        """
        stream = self.for_intent(int(intent_id))
        if step_id:
            if 1 <= int(step_id) <= len(stream):
                return {"intent_id": int(intent_id), "step": dict(stream[int(step_id) - 1]), "total": len(stream)}
            raise KeyError(f"unknown step {step_id} for intent {intent_id}")
        needle = (query or "").lower()
        steps = []
        for pos, record in enumerate(stream, start=1):
            if needle and needle not in str(record.get("text", "")).lower():
                continue
            steps.append(
                {
                    "step": pos,
                    "worker": record.get("worker", ""),
                    "kind": record.get("kind", ""),
                    "text": str(record.get("text", ""))[:600],
                    "tool_use_id": record.get("tool_use_id", ""),
                    "ts": record.get("ts", 0.0),
                }
            )
        return {"intent_id": int(intent_id), "steps": steps[-max(1, int(limit or 50)) :], "total": len(stream)}

    def search_all(self, query: str, limit: int = 50) -> list[dict]:
        """Global keyword search across every work in this task.

        Unlike :meth:`search`, hits keep their work attribution
        (intent + step) so a worker reuses observations another work
        saw but never wrote into a fact.
        """
        needle = (query or "").lower()
        if not needle:
            return []
        by_intent: dict[int, list[dict]] = {}
        for record in self.read(2000):
            by_intent.setdefault(int(record.get("intent_id", 0)), []).append(record)
        hits = []
        for intent_id, stream in by_intent.items():
            for pos, record in enumerate(stream, start=1):
                if needle in str(record.get("text", "")).lower():
                    hits.append(
                        {
                            "intent_id": intent_id,
                            "step": pos,
                            "worker": record.get("worker", ""),
                            "kind": record.get("kind", ""),
                            "text": str(record.get("text", ""))[:600],
                            "tool_use_id": record.get("tool_use_id", ""),
                            "ts": record.get("ts", 0.0),
                        }
                    )
        return hits[: max(1, int(limit or 50))]

    def search(self, query: str, exclude_intent: int = 0) -> list[dict]:
        """Search worker traces by keyword, excluding one intent like the planner."""
        needle = (query or "").lower()
        if not needle:
            return []
        hits = []
        for record in self.read(2000):
            if exclude_intent and int(record.get("intent_id", 0)) == int(exclude_intent):
                continue
            if needle in str(record.get("text", "")).lower():
                hits.append(record)
        return hits[:50]


class AssetGate:
    """Target-asset gate: global blocklist + per-task block/allow lists.

    Enforcement order: global block hit denies; task block hit denies;
    non-empty task allow-list without hit denies (closed whitelist);
    otherwise allows. Checked on asset insert, intent inject and every
    worker target before tools run.
    """

    def __init__(self, task_id: str = "") -> None:
        """Bind global list plus optional per-task lists."""
        self.task_id = task_id
        self._global_path = _store_path("asset_gate.json")
        suffix = f"_{task_id}" if task_id else ""
        self._task_path = _store_path(f"asset_gate{suffix}.json") if task_id else None

    def _load_global(self) -> list[dict]:
        """Return global block rules."""
        return list(_load_json(self._global_path, {"block": []}).get("block", []))

    def _load_task(self) -> dict:
        """Return per-task block/allow payload."""
        if self._task_path is None:
            return {"block": [], "allow": []}
        payload = _load_json(self._task_path, {"block": [], "allow": []})
        return {"block": list(payload.get("block", [])), "allow": list(payload.get("allow", []))}

    def _save_global(self, block: list[dict]) -> None:
        """Persist global block rules."""
        _save_json(self._global_path, {"block": block})

    def _save_task(self, payload: dict) -> None:
        """Persist per-task block/allow rules."""
        if self._task_path is not None:
            _save_json(self._task_path, payload)

    def add(
        self,
        kind: str,
        pattern: str,
        note: str = "",
        action: str = "block",
        *,
        expires_at: float = 0.0,
    ) -> dict:
        """Register a block (global or task) or allow (task only) rule."""
        if kind not in ASSET_GATE_KINDS:
            raise ValueError(f"kind must be one of {ASSET_GATE_KINDS}")
        if action not in ("block", "allow"):
            raise ValueError("action must be block|allow")
        if action == "allow" and not self.task_id:
            raise ValueError("allow rules require a task (pass --task T)")
        if action == "block" and not self.task_id:
            block = self._load_global()
            rule = {
                "id": max((int(item.get("id", 0)) for item in block), default=0) + 1,
                "enabled": True,
                "kind": kind,
                "pattern": pattern[:300],
                "note": note[:200],
                "expires_at": float(expires_at or 0.0),
            }
            block.append(rule)
            self._save_global(block)
            return rule
        payload = self._load_task()
        bucket = payload["allow"] if action == "allow" else payload["block"]
        rule = {
            "id": max((int(item.get("id", 0)) for item in bucket), default=0) + 1,
            "enabled": True,
            "kind": kind,
            "pattern": pattern[:300],
            "note": note[:200],
            "expires_at": float(expires_at or 0.0),
        }
        bucket.append(rule)
        self._save_task(payload)
        return rule

    def update(
        self,
        rule_id: int,
        kind: str,
        pattern: str,
        note: str = "",
        action: str = "block",
        *,
        enabled: bool = True,
        expires_at: float = 0.0,
    ) -> dict:
        """Replace one block/allow rule in place and return it."""
        if kind not in ASSET_GATE_KINDS:
            raise ValueError(f"kind must be one of {ASSET_GATE_KINDS}")
        if action not in ("block", "allow"):
            raise ValueError("action must be block|allow")
        if action == "allow" and not self.task_id:
            raise ValueError("allow rules require a task")
        rule = {
            "id": int(rule_id),
            "enabled": bool(enabled),
            "kind": kind,
            "pattern": str(pattern or "")[:300],
            "note": str(note or "")[:200],
            "expires_at": float(expires_at or 0.0),
        }
        if action == "block" and not self.task_id:
            block = self._load_global()
            for index, existing in enumerate(block):
                if int(existing.get("id", 0)) == int(rule_id):
                    block[index] = rule
                    self._save_global(block)
                    return dict(rule)
            raise KeyError(f"unknown rule: {rule_id}")
        payload = self._load_task()
        bucket = payload["allow"] if action == "allow" else payload["block"]
        for index, existing in enumerate(bucket):
            if int(existing.get("id", 0)) == int(rule_id):
                bucket[index] = rule
                self._save_task(payload)
                return dict(rule)
        raise KeyError(f"unknown rule: {rule_id}")

    def remove(self, rule_id: int, action: str = "block") -> bool:
        """Delete a rule by id; returns True when something was removed."""
        if action == "block" and not self.task_id:
            block = self._load_global()
            kept = [r for r in block if int(r.get("id", 0)) != int(rule_id)]
            if len(kept) != len(block):
                self._save_global(kept)
                return True
            return False
        payload = self._load_task()
        bucket = payload["allow"] if action == "allow" else payload["block"]
        kept = [r for r in bucket if int(r.get("id", 0)) != int(rule_id)]
        if len(kept) != len(bucket):
            payload[action] = kept
            self._save_task(payload)
            return True
        return False

    def list(self) -> dict:
        """Return global block plus per-task block/allow rules."""
        return {"global_block": self._load_global(), **self._load_task()}

    @staticmethod
    def _active(rule: dict, now: float | None = None) -> bool:
        if not rule.get("enabled", True):
            return False
        expiry = float(rule.get("expires_at", 0.0) or 0.0)
        return expiry <= 0.0 or expiry > (_now() if now is None else float(now))

    def list_rules(self) -> dict:
        """Return flattened global/task rules with enabled and expiry state."""
        payload = self.list()
        out = []
        for scope, bucket in (("global", payload.get("global_block", [])), ("task", payload.get("block", []))):
            for rule in bucket:
                out.append({"scope": scope, "action": "block", **rule, "active": self._active(rule)})
        for rule in payload.get("allow", []):
            out.append({"scope": "task", "action": "allow", **rule, "active": self._active(rule)})
        return {"task_id": self.task_id, "rules": out, **payload}

    def set_enabled(self, rule_id: int, action: str, enabled: bool) -> bool:
        """Enable or disable one rule by id."""
        if action == "block" and not self.task_id:
            block = self._load_global()
            changed = False
            for rule in block:
                if int(rule.get("id", 0)) == int(rule_id):
                    rule["enabled"] = bool(enabled)
                    changed = True
            if changed:
                self._save_global(block)
            return changed
        payload = self._load_task()
        bucket = payload["allow"] if action == "allow" else payload["block"]
        changed = False
        for rule in bucket:
            if int(rule.get("id", 0)) == int(rule_id):
                rule["enabled"] = bool(enabled)
                changed = True
        if changed:
            self._save_task(payload)
        return changed

    def evaluate(self, target: str) -> dict:
        """Gate one target: allowed flag plus human-readable reason."""
        now = _now()
        for rule in self._load_global():
            if self._active(rule, now) and _match_gate_rule(rule, target):
                return {"allowed": False, "reason": f"asset gate [global:{rule['kind']}:{rule['pattern']}]"}
        task = self._load_task()
        for rule in task["block"]:
            if self._active(rule, now) and _match_gate_rule(rule, target):
                return {"allowed": False, "reason": f"asset gate [task:{rule['kind']}:{rule['pattern']}]"}
        active_allows = [rule for rule in task["allow"] if self._active(rule, now)]
        if active_allows:
            if not any(_match_gate_rule(rule, target) for rule in active_allows):
                return {"allowed": False, "reason": "asset gate: outside task allow-list"}
        return {"allowed": True, "reason": ""}


class Budget:
    """Three-level budget: rounds, toolcalls, findings, task deadline."""

    def __init__(self, store=None) -> None:
        """Bind budget counters to task store."""
        self._store = store

    def limits(self, task_id: str) -> dict:
        """Return effective limits for task."""
        record = (self._store.get(task_id) or {}) if self._store else {}
        budget = record.get("budget", {}) or {}
        return {
            "max_rounds": int(budget.get("max_rounds", _engine_default_max_rounds())),
            "max_toolcalls": int(budget.get("max_toolcalls", DEFAULT_MAX_TOOLCALLS)),
            "max_findings": int(budget.get("max_findings", DEFAULT_MAX_FINDINGS)),
            "timeout_sec": float(budget.get("timeout_sec", 0.0)),
        }

    def set_limits(self, task_id: str, **kwargs) -> dict:
        """Persist budget limits for task."""
        if self._store is None:
            return {}
        record = self._store.get(task_id) or {}
        budget = record.setdefault("budget", {})
        for key in ("max_rounds", "max_toolcalls", "max_findings", "timeout_sec"):
            if key in kwargs and kwargs[key] is not None:
                budget[key] = kwargs[key]
        record["updated"] = _now()
        self._store._persist()
        return self.limits(task_id)

    def usage(self, task_id: str) -> dict:
        """Return consumed toolcalls/findings/rounds."""
        record = (self._store.get(task_id) or {}) if self._store else {}
        used = record.get("used", {}) or {}
        return {
            "toolcalls": int(used.get("toolcalls", 0)),
            "findings": int(used.get("findings", 0)),
            "rounds": int(used.get("rounds", 0)),
        }

    def record_toolcall(self, task_id: str, intent_id: int = 0, lease_token: int | None = None) -> None:
        """Count one executed tool call and heartbeat its claim lease.

        Args:
            task_id: Task identifier.
            intent_id: Claimed intent node id.
            lease_token: Fencing token from the claim; stale workers fail the
                heartbeat instead of extending a newer claim.
        """
        if self._store is None:
            return
        record = self._store.get(task_id)
        if record is None:
            return
        used = record.setdefault("used", {})
        used["toolcalls"] = int(used.get("toolcalls", 0)) + 1
        record["updated"] = _now()
        self._store._persist()
        leases = _lease_store()
        if leases is not None and intent_id:
            try:
                leases.heartbeat(task_id, int(intent_id), token=lease_token)
            except Exception:
                pass

    def record_round(self, task_id: str) -> None:
        """Count one orchestrator round."""
        if self._store is None:
            return
        record = self._store.get(task_id)
        if record is None:
            return
        used = record.setdefault("used", {})
        used["rounds"] = int(used.get("rounds", 0)) + 1
        findings = 0
        try:
            findings = len(_ctx().ExplorationGraph(task_id).list("finding"))
        except Exception:
            findings = 0
        used["findings"] = findings
        record["updated"] = _now()
        self._store._persist()

    def check(self, task_id: str) -> dict:
        """Return ok/exceeded decision with reason, including token spend."""
        limits = self.limits(task_id)
        used = self.usage(task_id)
        if self._store is not None and self._store.expired(task_id):
            return {"ok": False, "reason": "task deadline exceeded"}
        if used["toolcalls"] >= limits["max_toolcalls"]:
            return {"ok": False, "reason": f"toolcall budget {used['toolcalls']}/{limits['max_toolcalls']}"}
        if used["findings"] >= limits["max_findings"]:
            return {"ok": False, "reason": f"finding budget {used['findings']}/{limits['max_findings']}"}
        token_verdict = token_guard(task_id)
        if not token_verdict.get("ok", True):
            return {"ok": False, "reason": token_verdict.get("reason", "token budget"), "token": token_verdict}
        return {"ok": True, "reason": "", "used": used, "limits": limits, "token": token_verdict}


class RuntimeTracker:
    """Observable runtime: abort cause, workers, heartbeat, watermarks."""

    def __init__(self, store=None) -> None:
        """Bind runtime to task store."""
        self._store = store

    def heartbeat(self, task_id: str) -> dict:
        """Return live runtime snapshot."""
        record = (self._store.get(task_id) or {}) if self._store else {}
        runtime = record.get("runtime", {}) or {}
        budget = Budget(self._store)
        return {
            "task_id": task_id,
            "status": record.get("status", "unknown"),
            "abort_cause": runtime.get("abort_cause", ""),
            "workers": int(runtime.get("workers", 0)),
            "started": float(runtime.get("started", 0.0) or 0.0),
            "last_beat": float(runtime.get("last_beat", 0.0) or 0.0),
            "deadline": float(record.get("deadline", 0.0) or 0.0),
            "budget": budget.limits(task_id),
            "used": budget.usage(task_id),
            "watermark": int((record.get("sched", {}) or {}).get("last_trigger", 0)),
        }

    def beat(self, task_id: str, workers: int = 0) -> None:
        """Stamp heartbeat."""
        if self._store is None:
            return
        record = self._store.get(task_id)
        if record is None:
            return
        runtime = record.setdefault("runtime", {})
        if not runtime.get("started"):
            runtime["started"] = _now()
        runtime["last_beat"] = _now()
        runtime["workers"] = int(workers)
        runtime["pid"] = os.getpid()
        record["updated"] = _now()
        self._store._persist()

    def abort(self, task_id: str, cause: str, detail: str = "") -> bool:
        """Stamp abort cause like typed AbortCause."""
        if cause not in ABORT_CAUSES:
            raise ValueError(f"cause must be one of {ABORT_CAUSES}")
        if self._store is None:
            return False
        record = self._store.get(task_id)
        if record is None:
            return False
        runtime = record.setdefault("runtime", {})
        runtime["abort_cause"] = cause
        runtime["abort_detail"] = detail[:500]
        runtime["last_beat"] = _now()
        self._store._persist()
        return True

    def note_trigger(self, task_id: str, trigger_id: int) -> None:
        """Advance scheduler watermark so restarts never re-fire."""
        if self._store is None:
            return
        record = self._store.get(task_id)
        if record is None:
            return
        sched = record.setdefault("sched", {})
        sched["last_trigger"] = max(int(sched.get("last_trigger", 0)), int(trigger_id))
        self._store._persist()
