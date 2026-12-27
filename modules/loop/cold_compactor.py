"""Cold compactor contract extracted from ``modules.lazy_loop``.

``ColdCompactor`` folds cold exploration branches into digest summaries
so the graph stops growing once a task goes quiet. Round constants, the
job locks and the LLM pool stay owned by the host and resolve through
``_host()`` at call time, so configuration and test seams keep working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from modules.loop.vocabulary import DEFAULT_COLD_DEBOUNCE_SEC, DEFAULT_COLD_THRESHOLD


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


class ColdCompactor:
    """Fold stale exploration nodes into digests faithful to coldgraph.

    Hot rule: ancestors of live intents stay hot, live intents stay hot,
    direct children of live intents stay hot. Cold needs R consecutive
    planner rounds plus connectivity grouping with same-parent rescue.
    """

    def __init__(self, graph: _host().ExplorationGraph, activity: _host().ActivityLog) -> None:
        """Bind compactor to task graph."""
        self.graph = graph
        self.activity = activity

    def _cold_path(self) -> Path:
        """Resolve per-task cold bookkeeping path."""
        return _host()._store_path(f"cold_{self.graph.task_id}.json")

    def _load_cold(self) -> dict:
        """Load round counter, stamps and last run."""
        return _host()._load_json(self._cold_path(), {"round_no": 0, "cold_since": {}, "last_run": 0.0})

    def _save_cold(self, payload: dict) -> None:
        """Persist cold bookkeeping."""
        _host()._save_json(self._cold_path(), payload)

    def _bodies_path(self) -> Path:
        """Resolve the background-compressed digest body cache path."""
        return _host()._store_path(f"cold_bodies_{self.graph.task_id}.json")

    def _load_bodies(self) -> dict:
        """Load compressed digest bodies keyed by block signature."""
        return _host()._load_json(self._bodies_path(), {"bodies": {}})

    def _save_bodies(self, payload: dict) -> None:
        """Persist compressed digest bodies."""
        _host()._save_json(self._bodies_path(), payload)

    def _request_bodies(self, blocks: list[dict], cold: dict) -> bool:
        """Generate compressed digest bodies in a background thread.

        Port of the background compaction pass: only the body cache file
        is written by the worker, so graph mutation stays in the planner
        round and can never race with workers writing facts. A real
        cooldown keeps one LLM pass per minute per task, and the
        in-flight guard stops overlapping runs.
        """
        if not _host().COLD_BACKGROUND_ENABLED or not blocks:
            return False
        now = _host()._now()
        if now - float(cold.get("last_bodies_run", 0.0)) < _host().COLD_COOLDOWN_SEC:
            return False
        task_id = self.graph.task_id
        with _host()._COLD_JOBS_LOCK:
            if task_id in _host()._COLD_INFLIGHT:
                return False
            _host()._COLD_INFLIGHT.add(task_id)
        cold["last_bodies_run"] = now

        def _worker(work: list[dict]) -> None:
            try:
                pool = _host().LlmPool()
                if not pool.members():
                    return
                payload = self._load_bodies()
                bodies = dict(payload.get("bodies", {}) or {})
                for block in work:
                    signature = str(block.get("sig", ""))
                    if not signature or signature in bodies:
                        continue
                    observations = " | ".join(str(member.get("text", ""))[:120] for member in block.get("members", []))
                    from modules.loop import loop_prompts

                    prompt = f"{loop_prompts.effective('cold_digest')}\nObservations:\n{observations[:4000]}"
                    reply = pool.complete(prompt, max_tokens=250, task_id=task_id) or ""
                    if reply.strip():
                        bodies[signature] = reply.strip()[:500]
                if bodies != (payload.get("bodies") or {}):
                    self._save_bodies({"bodies": bodies})
            except Exception:
                return
            finally:
                with _host()._COLD_JOBS_LOCK:
                    _host()._COLD_INFLIGHT.discard(task_id)

        thread = threading.Thread(target=_worker, args=(blocks,), daemon=True)
        thread.start()
        return True

    def _noa_archive(self, signature: str, members: list[int], anchors: list[int]) -> str:
        """Archive raw member transcripts for one digest (NOA parity).

        Enabled by ``noa_compaction`` in payload.json (default off). The
        archive keeps exactly what the digest folded so the context can be
        re-expanded or audited without the lossy body.

        Returns:
            Relative archive name, or empty string when disabled.
        """
        if not _host()._noa_enabled():
            return ""
        try:
            directory = _host()._store_path(f"noa_{self.graph.task_id}")
            directory.mkdir(parents=True, exist_ok=True)
            name = f"digest_{str(signature)[:12]}.json"
            payload = {
                "task_id": self.graph.task_id,
                "signature": signature,
                "anchors": list(anchors),
                "ts": _host()._now(),
                "members": [
                    {"id": member_id, "kind": node.kind if node else "", "text": node.text if node else ""}
                    for member_id in members
                    for node in [self.graph.get(member_id)]
                ],
            }
            (directory / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return name
        except Exception:
            return ""

    def noa_archives(self, limit: int = 50) -> list[dict]:
        """List NOA raw archives for this task (newest first)."""
        directory = _host()._store_path(f"noa_{self.graph.task_id}")
        out: list[dict] = []
        try:
            for path in sorted(directory.glob("digest_*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[
                : max(1, int(limit))
            ]:
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                out.append(
                    {
                        "path": str(path),
                        "name": path.name,
                        "signature": str(payload.get("signature", ""))[:12],
                        "members": len(payload.get("members", []) or []),
                        "ts": float(payload.get("ts", 0.0) or 0.0),
                    }
                )
        except OSError:
            return []
        return out

    def _apply_stored_bodies(self, bodies: dict) -> int:
        """Refresh digest texts with compressed bodies from the cache.

        The background worker only writes the body cache; applying it to
        the graph happens here, inside the planner round, so concurrent
        workers never race the compactor. Runs on quiet rounds too.
        """
        upgraded = 0
        for node in self.graph.nodes.values():
            if not node.meta.get("cold_digest"):
                continue
            signature = str(node.meta.get("sig", ""))
            stored = str(bodies.get(signature, "") or "").strip()
            if stored and node.text != stored[:500]:
                node.text = _host().scrub_secrets(stored[:500])
                node.updated = _host()._now()
                upgraded += 1
        if upgraded:
            self.graph._persist()
            self.activity.emit(
                "compactor", "digest-refresh", f"{upgraded} digest body(ies) refreshed from background compression"
            )
        return upgraded

    def _is_live_intent(self, node: _host().ExplorationNode) -> bool:
        """Report whether node keeps its chain hot."""
        return node.kind == "intent" and node.state in ("open", "running", "paused")

    def _foldable(self, node: _host().ExplorationNode) -> bool:
        """Report whether node may fold, digests never fold."""
        if node.meta.get("cold_digest"):
            return False
        return node.kind in ("intent", "fact")

    def hot_set(self) -> set[int]:
        """Compute hot nodes by reverse reachability from live intents."""
        from modules.loop.cold_graph import hot_set

        return hot_set(self.graph.nodes.values(), self.graph.edges)

    def structural_cold(self, hot: set[int]) -> set[int]:
        """Return foldable non-hot nodes before debounce."""
        from modules.loop.cold_graph import structural_cold

        return structural_cold(self.graph.nodes.values(), hot)

    def _content_versions(self) -> dict[int, int]:
        """Derive content versions from text hashes."""
        from modules.loop.cold_graph import content_versions

        return content_versions(self.graph.nodes.values())

    def _block_signature(self, members: list[int], anchors: list[int], versions: dict[int, int]) -> str:
        """Hash sorted member and anchor ids with versions."""
        from modules.loop.cold_graph import block_signature

        return block_signature(members, anchors, versions)

    def _group(self, eligible: set[int]) -> list[dict]:
        """Partition eligible nodes into foldable blocks."""
        from modules.loop.cold_graph import group

        return group(eligible, self.graph.edges, self.graph.nodes, _host().COLD_K_MIN)

    def covered_members(self) -> set[int]:
        """Return node ids already folded under active digests."""
        covered: set[int] = set()
        for node in self.graph.nodes.values():
            if node.meta.get("cold_digest"):
                for member in node.meta.get("members", []) or []:
                    try:
                        covered.add(int(member))
                    except (TypeError, ValueError):
                        continue
        return covered

    def on_planner_round(self) -> dict:
        """Advance round, maintain stamps, trigger background compaction."""
        cold = self._load_cold()
        round_no = int(cold.get("round_no", 0)) + 1
        cold_since = {str(k): (None if v is None else int(v)) for k, v in (cold.get("cold_since", {}) or {}).items()}
        hot = self.hot_set()
        struct = self.structural_cold(hot)
        struct_str = {str(i) for i in struct}
        for node_id in struct_str:
            if cold_since.get(node_id) is None:
                cold_since[node_id] = round_no
        for node_id in list(cold_since.keys()):
            if node_id not in struct_str and cold_since[node_id] is not None:
                cold_since[node_id] = None
        eligible = {
            int(i)
            for i, stamp in cold_since.items()
            if i in struct_str and stamp is not None and round_no - int(stamp) >= _host().COLD_R_ROUNDS
        }
        covered = self.covered_members()
        uncompressed = len([i for i in eligible if i not in covered])
        active = sum(1 for n in self.graph.nodes.values() if n.meta.get("cold_digest"))
        cold.update({"round_no": round_no, "cold_since": cold_since})
        need_minor = uncompressed >= _host().COLD_MINOR_N
        need_major = active >= _host().COLD_MAJOR_M
        now = _host()._now()
        cooling = now - float(cold.get("last_run", 0.0)) < _host().COLD_COOLDOWN_SEC
        triggered = ""
        if (need_minor or need_major) and not cooling:
            self.compact(threshold=_host().COLD_MINOR_N, mode="major" if need_major else "minor")
            cold["last_run"] = _host()._now()
            triggered = "major" if need_major else "minor"
        self._save_cold(cold)
        return {
            "round_no": round_no,
            "eligible": len(eligible),
            "uncompressed": uncompressed,
            "active_digests": active,
            "triggered": triggered,
        }

    def compact(
        self,
        threshold: int = DEFAULT_COLD_THRESHOLD,
        mode: str = "minor",
        debounce_sec: float = DEFAULT_COLD_DEBOUNCE_SEC,
    ) -> dict:
        """Fold cold facts into digests like coldgraph minor/major.

        Minor folds only uncovered eligible nodes, major re-derives all
        eligible groupings and reuses unchanged bodies by signature.
        Time-old nodes without stamps stay eligible for backward
        compatibility, fresh nodes inside the debounce window stay hot.
        """
        cold = self._load_cold()
        round_no = int(cold.get("round_no", 0))
        cold_since = {str(k): v for k, v in (cold.get("cold_since", {}) or {}).items()}
        hot = self.hot_set()
        struct = self.structural_cold(hot)
        if round_no:
            eligible = {
                int(i)
                for i, stamp in cold_since.items()
                if i in {str(s) for s in struct}
                and stamp is not None
                and round_no - int(stamp) >= _host().COLD_R_ROUNDS
            }
        else:
            eligible = set()
        now = _host()._now()
        debounce = max(0.0, float(debounce_sec or 0.0))
        for node_id in struct:
            node = self.graph.get(node_id)
            if node is None or node.meta.get("cold_digest"):
                continue
            if node_id not in eligible and now - float(node.updated or 0) >= debounce:
                if node.kind == "fact" and node.state == "done":
                    eligible.add(node_id)
        covered = self.covered_members()
        bodies = dict(self._load_bodies().get("bodies", {}) or {})
        upgraded = self._apply_stored_bodies(bodies)
        if mode == "major":
            candidates = eligible
        else:
            candidates = {i for i in eligible if i not in covered}
        if len(candidates) <= threshold:
            thresholded: set[int] = set()
            if len(candidates) >= _host().COLD_K_MIN and threshold <= _host().COLD_MINOR_N:
                thresholded = candidates
            if not thresholded:
                return {"compacted": 0, "digest_id": 0, "mode": mode, "upgraded": upgraded, "background": False}
            candidates = thresholded
        else:
            ordered = sorted(candidates)
            candidates = set(ordered[: len(ordered) - threshold])
        blocks = self._group(candidates)
        if not blocks and mode == "minor":
            return {"compacted": 0, "digest_id": 0, "mode": mode, "upgraded": upgraded, "background": False}
        versions = self._content_versions()
        existing_sigs = {}
        for node in self.graph.nodes.values():
            if node.meta.get("cold_digest") and node.meta.get("sig"):
                existing_sigs[str(node.meta.get("sig"))] = node.node_id
        digest_ids: list[int] = []
        folded = 0
        missing_bodies: list[dict] = []
        for block in blocks:
            members = [m for m in block["members"] if self.graph.get(m) is not None and m not in hot]
            if len(members) < _host().COLD_K_MIN:
                continue
            sig = self._block_signature(members, block["anchors"], versions)
            if sig in existing_sigs:
                continue
            stored = str(bodies.get(sig, "") or "").strip()
            body = stored or (
                "cold digest: "
                + " | ".join((self.graph.get(m).text[:80] if self.graph.get(m) else "") for m in members[:10])
            )
            digest_meta = {
                "cold_digest": True,
                "mode": mode,
                "members": members,
                "anchors": block["anchors"],
                "sig": sig,
            }
            noa_name = self._noa_archive(sig, members, block["anchors"])
            if noa_name:
                digest_meta["noa_archive"] = noa_name
            digest = self.graph.add_node(
                "fact",
                body[:500],
                state="done",
                meta=digest_meta,
            )
            digest_ids.append(digest.node_id)
            folded += len(members)
            for member_id in members:
                node = self.graph.get(member_id)
                if node is not None and node.state not in ("pending", "open", "running"):
                    node.meta["cold"] = True
                    node.state = "exhausted"
            if not stored:
                missing_bodies.append(
                    {
                        "sig": sig,
                        "members": [
                            {"id": m, "text": (self.graph.get(m).text[:120] if self.graph.get(m) else "")}
                            for m in members[:12]
                        ],
                    }
                )
        self.graph._persist()
        if digest_ids:
            self.activity.emit(
                "compactor", "digest", f"{mode}: folded {folded} cold facts into {len(digest_ids)} digests"
            )
        requested = False
        if missing_bodies:
            requested = self._request_bodies(missing_bodies, cold)
            if requested:
                self._save_cold(cold)
        return {
            "compacted": folded,
            "digest_id": digest_ids[0] if digest_ids else 0,
            "digests": digest_ids,
            "mode": mode,
            "upgraded": upgraded,
            "background": requested,
        }

    def expand(self, digest_id: int, role: str = "planner") -> list[int]:
        """Restore digest members like expandDigest."""
        if str(role or "").lower() == "worker":
            raise PermissionError("expand is planner/main only, worker stays on hot view")
        digest = self.graph.get(int(digest_id))
        if digest is None or not digest.meta.get("cold_digest"):
            raise KeyError(f"unknown digest: {digest_id}")
        revived = []
        for member_id in digest.meta.get("members", []) or []:
            node = self.graph.get(int(member_id))
            if node is not None and node.state == "exhausted":
                node.state = "done"
                node.meta.pop("cold", None)
                revived.append(node.node_id)
        self.graph._persist()
        self.activity.emit("compactor", "expand", f"digest #{digest_id}: revived {len(revived)} members")
        cold = self._load_cold()
        since = cold.get("cold_since", {}) or {}
        for member_id in revived:
            since[str(member_id)] = None
        cold["cold_since"] = since
        self._save_cold(cold)
        return revived

    def cold_index(self) -> list[dict]:
        """Group active digests by anchored asset."""
        index: dict[int, list[int]] = {}
        for node in self.graph.nodes.values():
            if not node.meta.get("cold_digest"):
                continue
            asset_ids = set()
            for member_id in node.meta.get("members", []) or []:
                try:
                    asset_ids.update(self.graph.anchors_for(int(member_id)))
                except (TypeError, ValueError):
                    continue
            if not asset_ids:
                index.setdefault(0, []).append(node.node_id)
            for asset_id in asset_ids:
                index.setdefault(int(asset_id), []).append(node.node_id)
        return [{"asset_id": asset_id, "digest_ids": sorted(digests)} for asset_id, digests in sorted(index.items())]

    def unfolded(self, limit: int = 60) -> dict:
        """Return cold facts unfolded up to cap with a truncated flag.

        Restores the un-nerfed view: the operator sees real cold members
        (not just digest counts); ``truncated`` tells whether the cap hid
        the tail.
        """
        cold = [n for n in self.graph.list("fact") if n.meta.get("cold") or n.state == "exhausted"]
        cold.sort(key=lambda n: n.node_id)
        shown = cold[: max(1, limit)]
        return {
            "facts": [{"id": n.node_id, "text": n.text[:200], "state": n.state} for n in shown],
            "total": len(cold),
            "truncated": len(cold) > len(shown),
        }

    def digest_overview(self) -> dict:
        """Digest index: every digest with expandable members plus cold index.

        ``expandable`` lists digests that still hold exhausted members
        (revivable via expand); ``covered`` counts cold facts already
        folded under a digest (lineage coverage).
        """
        digests = [n for n in self.graph.list("fact") if n.meta.get("cold_digest")]
        covered: set[int] = set()
        for digest in digests:
            for member in digest.meta.get("members", []) or []:
                try:
                    covered.add(int(member))
                except (TypeError, ValueError):
                    continue
        expandable = []
        for digest in digests:
            alive = [
                int(m)
                for m in digest.meta.get("members", []) or []
                if (self.graph.get(int(m)) or digest).state == "exhausted"
            ]
            if alive:
                expandable.append(digest.node_id)
        covered_members = {str(m): d.node_id for d in digests for m in (d.meta.get("members", []) or [])}
        return {
            "digests": [
                {
                    "id": n.node_id,
                    "mode": n.meta.get("mode", ""),
                    "members": list(n.meta.get("members", []) or []),
                    "anchors": list(n.meta.get("anchors", []) or []),
                    "body": n.text[:200],
                }
                for n in digests
            ],
            "expandable": expandable,
            "covered": len(covered),
            "cold_digests": [
                {"id": n.node_id, "body": n.text[:200], "member_count": len(n.meta.get("members", []) or [])}
                for n in digests
            ],
            "cold_index": self.cold_index(),
            "covered_members": covered_members,
        }
