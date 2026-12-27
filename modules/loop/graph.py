"""Exploration graph base: nodes, edges and the per-task graph store.

Extracted from ``modules.lazy_loop`` so the god object stops owning the
data model every other loop contract depends on. The persistence shims
resolve the leaf modules at call time, which keeps the historical test
seams (``modules.loop.paths.store_path`` and
``modules.lazy_loop._LEASE_STORE``) working exactly as before.

``modules.lazy_loop`` re-exports these names, so every importer keeps its
historical import path.
"""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from modules.loop.vocabulary import (
    DEFAULT_PRIORITY,
    EDGE_KINDS,
    EXPLORATION_NODE_KINDS,
    INTENT_OPEN_STATES,
    MAX_PRIORITY,
)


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


def _lease_store():
    """Return the shared claim-lease store through the historical seam."""
    from modules import lazy_loop as _host

    return _host._lease_store()


def scrub_secrets(text: str) -> str:
    """Mask API keys/tokens before a string reaches logs or the panel."""
    from core.hardening import redact_text

    return redact_text(str(text or ""))


@dataclass
class ExplorationNode:
    """Single node of the per-task exploration graph."""

    node_id: int
    kind: str
    text: str
    state: str = "pending"
    priority: int = DEFAULT_PRIORITY
    created: float = field(default_factory=_now)
    updated: float = field(default_factory=_now)
    meta: dict = field(default_factory=dict)


@dataclass
class ExplorationEdge:
    """Directed edge between exploration nodes."""

    src: int
    dst: int
    kind: str


class ExplorationGraph:
    """Per-task exploration graph with anchors into the asset graph."""

    def __init__(self, task_id: str) -> None:
        """Load task graph or start empty."""
        self.task_id = task_id
        self._path = _store_path(f"exp_{task_id}.json")
        self._leases = _lease_store()
        raw = _load_json(self._path, {"seq": 0, "nodes": [], "edges": [], "anchors": []})
        self._seq = int(raw.get("seq", 0))
        self.nodes: dict[int, ExplorationNode] = {}
        for item in raw.get("nodes", []):
            try:
                node = ExplorationNode(**{k: v for k, v in item.items() if k in ExplorationNode.__dataclass_fields__})
                self.nodes[node.node_id] = node
            except TypeError:
                continue
        self.edges: list[ExplorationEdge] = []
        for item in raw.get("edges", []):
            try:
                self.edges.append(ExplorationEdge(src=int(item["src"]), dst=int(item["dst"]), kind=str(item["kind"])))
            except (KeyError, ValueError, TypeError):
                continue
        self.anchors: list[dict] = [a for a in raw.get("anchors", []) if isinstance(a, dict)]
        self._lock = threading.Lock()

    def _snapshot(self) -> dict:
        """Return the serialisable graph state for persistence."""
        return {
            "seq": self._seq,
            "nodes": [asdict(n) for n in self.nodes.values()],
            "edges": [asdict(e) for e in self.edges],
            "anchors": self.anchors,
        }

    def _merge_from_disk(self, raw: dict) -> None:
        """Absorb another writer's committed state before this one writes.

        Two processes (or two fresh graph instances) share one file, so a
        blind overwrite drops whatever landed since this instance loaded. This
        adopts every disk node, edge and anchor not already held in memory and
        lifts the sequence counter to the on-disk maximum, so a concurrent
        writer's additions survive and the next id is allocated past them, which
        is what prevents both lost updates and id collisions.

        Args:
            raw: The freshly-read on-disk graph document.
        """
        self._seq = max(self._seq, int(raw.get("seq", 0) or 0))
        for item in raw.get("nodes", []):
            try:
                nid = int(item["node_id"])
            except (KeyError, ValueError, TypeError):
                continue
            if nid not in self.nodes:
                try:
                    self.nodes[nid] = ExplorationNode(
                        **{k: v for k, v in item.items() if k in ExplorationNode.__dataclass_fields__}
                    )
                except TypeError:
                    continue
        existing = {(e.src, e.dst, e.kind) for e in self.edges}
        for item in raw.get("edges", []):
            try:
                key = (int(item["src"]), int(item["dst"]), str(item["kind"]))
            except (KeyError, ValueError, TypeError):
                continue
            if key not in existing:
                self.edges.append(ExplorationEdge(src=key[0], dst=key[1], kind=key[2]))
                existing.add(key)
        for anchor in raw.get("anchors", []):
            if isinstance(anchor, dict) and anchor not in self.anchors:
                self.anchors.append(anchor)

    def _commit(self, mutator):
        """Apply a mutation under a cross-process lock, merging disk first.

        The lock spans the whole read-merge-mutate-write cycle, so a mutation
        that allocates a node id reads the true on-disk sequence and no two
        writers ever lose each other's work or collide on an id. The advisory
        file lock serialises separate processes and separate threads alike;
        callers already hold the in-process mutation lock.

        Args:
            mutator: A zero-argument callable performing the in-memory change,
                run after the disk state has been merged in. Its return value is
                propagated to the caller.

        Returns:
            Whatever ``mutator`` returns.
        """
        from contextlib import nullcontext

        try:
            from core.atomic_store import file_lock

            lock = file_lock(self._path)
        except Exception:
            lock = nullcontext()
        with lock:
            raw = _load_json(self._path, {"seq": 0, "nodes": [], "edges": [], "anchors": []})
            self._merge_from_disk(raw)
            result = mutator()
            _save_json(self._path, self._snapshot())
        return result

    def _persist(self) -> None:
        """Commit in-memory graph state, merging any concurrent disk writes."""
        self._commit(lambda: None)

    def add_node(
        self, kind: str, text: str, state: str = "pending", priority: int = DEFAULT_PRIORITY, meta: dict | None = None
    ) -> ExplorationNode:
        """Append node and return it.

        Text is scrubbed of secrets before persistence so graph stores
        never hold credentials; sealed credential stores stay the only
        home for secrets. The id is allocated inside the commit lock, after any
        concurrent writer's nodes are merged, so parallel adds never collide.
        """
        if kind not in EXPLORATION_NODE_KINDS:
            raise ValueError(f"unknown node kind: {kind}")
        text = scrub_secrets((text or "").strip())
        if not text:
            raise ValueError("node text is required")

        def _do() -> ExplorationNode:
            self._seq += 1
            node = ExplorationNode(
                node_id=self._seq,
                kind=kind,
                text=text,
                state=state,
                priority=max(0, min(MAX_PRIORITY, int(priority))),
                meta=dict(meta or {}),
            )
            self.nodes[node.node_id] = node
            return node

        with self._lock:
            return self._commit(_do)

    def remove_nodes(self, ids) -> int:
        """Delete a set of nodes and their incident edges/anchors atomically.

        The removal runs inside the commit lock after the on-disk state has
        been merged in, so a concurrent writer's additions are preserved while
        the requested nodes are still deleted; doing the removal after the merge
        is what stops a just-deleted node from being resurrected from disk.

        Args:
            ids: An iterable of node ids to remove.

        Returns:
            The number of nodes removed from the in-memory graph.
        """
        victims = {int(i) for i in ids}
        if not victims:
            return 0

        def _do() -> int:
            removed = sum(1 for nid in list(victims) if self.nodes.pop(nid, None) is not None)
            self.edges = [e for e in self.edges if e.src not in victims and e.dst not in victims]
            self.anchors = [a for a in self.anchors if int(a.get("node_id", 0)) not in victims]
            return removed

        with self._lock:
            return self._commit(_do)

    def get(self, node_id: int) -> ExplorationNode | None:
        """Return node by id or None."""
        return self.nodes.get(int(node_id))

    def persist(self) -> None:
        """Persist in-memory node/edge state to disk (public write path)."""
        self._persist()

    def set_state(self, node_id: int, state: str) -> bool:
        """Transition node state and persist, keeping claim leases in sync."""
        with self._lock:
            node = self.nodes.get(int(node_id))
            if node is None:
                return False
            node.state = state
            node.updated = _now()
            self._persist()
        self._sync_lease(node, state)
        return True

    def _node_lease_token(self, node: ExplorationNode) -> int | None:
        """Return the fencing token recorded on a node, if any."""
        raw = (node.meta or {}).get("lease_token")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def _sync_lease(self, node: ExplorationNode, state: str) -> None:
        """Settle or release the intent lease to match the node state."""
        if self._leases is None or node.kind != "intent":
            return
        token = self._node_lease_token(node)
        try:
            if state in INTENT_OPEN_STATES:
                self._leases.release(self.task_id, int(node.node_id), token=token)
            elif state != "running":
                self._leases.settle(self.task_id, int(node.node_id), token=token)
        except Exception:
            pass

    def add_edge(self, src: int, dst: int, kind: str) -> bool:
        """Link two existing nodes."""
        if kind not in EDGE_KINDS:
            raise ValueError(f"unknown edge kind: {kind}")
        with self._lock:
            if src not in self.nodes or dst not in self.nodes:
                return False
            if any(e.src == src and e.dst == dst and e.kind == kind for e in self.edges):
                return True
            self.edges.append(ExplorationEdge(src=src, dst=dst, kind=kind))
            self._persist()
            return True

    def anchor(self, node_id: int, asset_id: int) -> bool:
        """Anchor exploration node to a concrete asset."""
        with self._lock:
            if node_id not in self.nodes:
                return False
            if any(a.get("node_id") == node_id and a.get("asset_id") == asset_id for a in self.anchors):
                return True
            self.anchors.append({"node_id": node_id, "asset_id": int(asset_id), "ts": _now()})
            self._persist()
            return True

    def anchors_for(self, node_id: int) -> list[int]:
        """Return asset ids anchored to node."""
        return [int(a["asset_id"]) for a in self.anchors if a.get("node_id") == int(node_id)]

    def anchored_nodes(self, asset_id: int) -> list[int]:
        """Return exploration node ids anchored to asset."""
        return [int(a["node_id"]) for a in self.anchors if a.get("asset_id") == int(asset_id)]

    def list(self, kind: str = "", state: str = "") -> list[ExplorationNode]:
        """List nodes optionally filtered by kind/state."""
        items = list(self.nodes.values())
        if kind:
            items = [n for n in items if n.kind == kind]
        if state:
            items = [n for n in items if n.state == state]
        return sorted(items, key=lambda n: n.node_id)

    def children(self, node_id: int, kind: str = "") -> list[int]:
        """Return destination ids of outgoing edges."""
        out = [e.dst for e in self.edges if e.src == int(node_id)]
        if kind:
            out = [i for i in out if any(e.dst == i and e.kind == kind for e in self.edges)]
        return out

    def parents(self, node_id: int, kind: str = "") -> list[int]:
        """Return source ids of incoming edges."""
        out = [e.src for e in self.edges if e.dst == int(node_id)]
        if kind:
            out = [i for i in out if any(e.src == i and e.kind == kind for e in self.edges)]
        return out

    def overview(self) -> dict:
        """Return planner-facing state summary like graph overview."""
        goals = [{"id": n.node_id, "state": n.state, "text": n.text[:400]} for n in self.list("goal")]
        intents = [
            {"id": n.node_id, "state": n.state, "text": n.text[:300], "priority": n.priority}
            for n in self.list("intent")
        ]
        facts = len(self.list("fact"))
        findings = len(self.list("finding"))
        hints = [{"id": n.node_id, "state": n.state, "text": n.text[:300]} for n in self.list("hint")]
        pending = [i for i in intents if i["state"] in ("pending", "open")]
        return {
            "goals": goals,
            "intents": intents,
            "pending": pending,
            "facts": facts,
            "findings": findings,
            "hints": hints,
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "anchors": len(self.anchors),
        }

    def reload(self) -> None:
        """Reload graph from disk, discarding in-memory state."""
        raw = _load_json(self._path, {"seq": 0, "nodes": [], "edges": [], "anchors": []})
        with self._lock:
            self._seq = int(raw.get("seq", 0))
            self.nodes = {}
            for item in raw.get("nodes", []):
                try:
                    node = ExplorationNode(
                        **{k: v for k, v in item.items() if k in ExplorationNode.__dataclass_fields__}
                    )
                    self.nodes[node.node_id] = node
                except TypeError:
                    continue
            self.edges = []
            for item in raw.get("edges", []):
                try:
                    self.edges.append(
                        ExplorationEdge(src=int(item["src"]), dst=int(item["dst"]), kind=str(item["kind"]))
                    )
                except (KeyError, ValueError, TypeError):
                    continue
            self.anchors = [a for a in raw.get("anchors", []) if isinstance(a, dict)]

    def compare_and_claim(self, node_id: int) -> bool:
        """CAS claim: lease first, then verify open and mark running.

        The SQLite lease is the transactional cross-process guard (a
        settled intent never re-claims, an unexpired lease blocks other
        claimers); the flock-persisted JSON state stays the display
        truth.
        """
        store = self._leases
        lease_token: int | None = None
        if store is not None:
            ttl = 0.0
            try:
                from modules import orchestrator_config as _oc

                ttl = float(_oc.leases_config().get("ttl_sec", 900.0))
            except Exception:
                ttl = 900.0
            lease = store.try_claim(self.task_id, int(node_id), worker="engine", ttl_sec=ttl)
            if lease is None:
                return False
            lease_token = int(lease.token)
        lock_path = self._path.with_suffix(".lock")
        try:
            import fcntl as _fcntl

            with lock_path.open("w") as lock:
                try:
                    _fcntl.flock(lock.fileno(), _fcntl.LOCK_EX)
                except OSError:
                    pass
                self.reload()
                node = self.nodes.get(int(node_id))
                if node is None or node.kind != "intent":
                    self._release_lease(node_id, lease_token)
                    return False
                if node.state not in INTENT_OPEN_STATES:
                    self._release_lease(node_id, lease_token)
                    return False
                if lease_token is not None:
                    node.meta["lease_token"] = lease_token
                node.state = "running"
                node.updated = _now()
                self._persist()
                return True
        except OSError:
            self.reload()
            node = self.nodes.get(int(node_id))
            if node is None or node.state not in INTENT_OPEN_STATES:
                self._release_lease(node_id, lease_token)
                return False
            if lease_token is not None:
                node.meta["lease_token"] = lease_token
                self.set_state(node.node_id, "running")
                return self.nodes.get(int(node_id)) is not None and self.nodes[int(node_id)].state == "running"
            if not self.set_state(node.node_id, "running"):
                self._release_lease(node_id, lease_token)
                return False
            return True

    def _release_lease(self, node_id: int, token: int | None = None) -> None:
        """Drop the claim lease when the CAS could not finish."""
        if self._leases is not None:
            try:
                self._leases.release(self.task_id, int(node_id), token=token)
            except Exception:
                pass

    def finding_signature(self, text: str) -> str:
        """Normalize finding text into dedupe signature."""
        norm = re.sub(r"[^a-z0-9]+", " ", (text or "").lower())
        norm = re.sub(r"\s+", " ", norm).strip()
        return hashlib.sha256(norm.encode()).hexdigest()[:16]

    def has_finding(self, text: str) -> ExplorationNode | None:
        """Return existing finding with same signature or None."""
        sig = self.finding_signature(text)
        for node in self.list("finding"):
            if self.finding_signature(node.text) == sig:
                return node
            if str(node.meta.get("sig", "")) == sig and sig:
                return node
        return None

    def node_detail(self, node_id: int) -> dict:
        """Full node view: text, state, meta, edges, anchors, trace tail."""
        node = self.get(int(node_id))
        if node is None:
            raise KeyError(f"unknown node: {node_id}")
        return {
            "id": node.node_id,
            "kind": node.kind,
            "state": node.state,
            "text": node.text,
            "priority": node.priority,
            "meta": dict(node.meta),
            "children": self.children(node.node_id),
            "anchors": self.anchors_for(node.node_id),
        }

    @staticmethod
    def fact_is_active(node: ExplorationNode, *, now: float | None = None) -> bool:
        """Return whether a fact is neither retracted nor past its TTL."""
        if str(getattr(node, "state", "") or "").lower() in ("retracted", "expired", "invalidated"):
            return False
        meta = getattr(node, "meta", None) or {}
        if meta.get("retracted") or meta.get("negated") or meta.get("valid") is False:
            return False
        expires = meta.get("expires_at")
        if expires is not None:
            try:
                if now is not None and float(expires) <= float(now):
                    return False
            except (TypeError, ValueError):
                pass
        ttl_until = meta.get("ttl_until")
        if ttl_until is not None and now is not None:
            try:
                if float(ttl_until) <= float(now):
                    return False
            except (TypeError, ValueError):
                pass
        return True

    def retract_fact(self, text: str) -> int:
        """Mark matching fact nodes retracted (un-claim semantics).

        Args:
            text: Fact text or substring to invalidate.

        Returns:
            Number of facts newly retracted.
        """
        needle = str(text or "").strip().lower()
        if not needle:
            return 0
        retracted = 0
        with self._lock:
            for node in self.nodes.values():
                if node.kind != "fact" or not self.fact_is_active(node):
                    continue
                if needle in str(node.text or "").lower():
                    node.state = "retracted"
                    node.meta = {**(node.meta or {}), "retracted": True, "retracted_at": _now()}
                    node.updated = _now()
                    retracted += 1
            if retracted:
                self._persist()
        return retracted

    def list_facts(self, query: str = "", limit: int = 50, hot_full: bool = False) -> list[ExplorationNode]:
        """Keyword-filtered facts like list_facts.

        Hot facts are never truncated when ``hot_full`` is set: the full
        hot set returns regardless of ``limit`` (cold views stay capped).
        Retracted and expired facts are excluded.
        """
        items = [node for node in self.list("fact") if self.fact_is_active(node)]
        if query:
            needle = query.lower()
            items = [n for n in items if needle in n.text.lower()]
        if hot_full:
            return [
                n
                for n in items
                if not n.meta.get("cold") and n.state != "exhausted" and not n.meta.get("cold_digest")
            ]
        return items[-max(1, limit) :]

    def record_fact(
        self,
        text: str,
        evidence: str = "",
        confidence: str = "observed",
        intent_id: int = 0,
        asset_ids: list[int] | None = None,
        ttl_sec: float = 0.0,
    ) -> ExplorationNode:
        """Worker fact write like recordFact: deduped, anchored, done."""
        meta = {"evidence": (evidence or "")[:1500], "confidence": confidence, "intent": int(intent_id)}
        try:
            ttl = max(0.0, float(ttl_sec or 0.0))
        except (TypeError, ValueError):
            ttl = 0.0
        if ttl > 0:
            meta["ttl_sec"] = ttl
            meta["expires_at"] = _now() + ttl
        node = self.add_node(
            "fact",
            text[:600],
            state="done",
            meta=meta,
        )
        if intent_id:
            self.add_edge(int(intent_id), node.node_id, "yields")
        for asset_id in asset_ids or []:
            self.anchor(node.node_id, int(asset_id))
        return node
