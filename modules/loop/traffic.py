"""Traffic ledger mixin extracted from ``modules.lazy_loop``.

``TrafficMixin`` owns the append-only record of every tool execution, the
digest that binds a command to its exact output, the optional raw-wire
capture and the evidence helpers that attach an exchange to a finding.

The mixin follows the house pattern of ``modules/loop``: a plain class
that binds to the host through ``self`` and carries no state of its own.
``modules.lazy_loop`` composes it into ``TrafficLog`` and keeps the
historical import surface working.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from core.atomic_store import append_jsonl as _append_jsonl
from core.atomic_store import read_jsonl as _read_jsonl
from modules.loop.paths import now_epoch as _now
from modules.loop.paths import traffic_template as _traffic_template
from modules.loop.vocabulary import EVIDENCE_ROLES, TRAFFIC_INLINE_CUTOFF, TRAFFIC_KINDS, TRAFFIC_PREVIEW


def _ctx():
    """Return the loop composition context for call-time lookups."""
    from modules.loop.context import LoopRuntime

    return LoopRuntime.context()


def _store_path(name: str):
    """Return JSON store path through the host seam."""
    return _ctx()._store_path(name)


class TrafficMixin:
    """Append-only record of every tool execution like the Lazy MITM proxy."""

    _DIGEST_SEED = "\x00"

    @staticmethod
    def digest_of(command: str, output: str = "") -> str:
        """Deterministic digest binding a command to its exact output.

        Repeated commands with different results digest differently, so
        re-tests and their re-verdicts bind to their own exchange while
        true duplicates stay byte-equal.

        Args:
            command: Executed command line.
            output: Captured command output.

        Returns:
            First 16 hex chars of the sha256 of ``command + seed + output``.
        """
        payload = f"{command or ''}{TrafficMixin._DIGEST_SEED}{output or ''}".encode()
        return hashlib.sha256(payload).hexdigest()[:16]

    def __init__(self, task_id: str = "") -> None:
        """Bind log to task or global stream."""
        name = f"traffic_{task_id}.jsonl" if task_id else "traffic.jsonl"
        self._path = _store_path(name)
        self._task_id = str(task_id or "")

    def _evidence_store(self):
        """Return the durable evidence store for this task, or None.

        The store is optional: any import failure degrades to the legacy
        traffic-only behaviour rather than breaking a bind, so evidence
        preservation never becomes a hard dependency of the loop.
        """
        try:
            from modules.evidence_store import EvidenceStore

            return EvidenceStore(self._task_id)
        except Exception:
            return None

    def record(self, kind: str, command: str, output: str = "", meta: dict | None = None) -> dict:
        """Append one traffic record and return it."""
        digest = self.digest_of(command or "", output or "")
        body = output or ""
        truncated = len(body) > TRAFFIC_INLINE_CUTOFF
        stored = body[:TRAFFIC_INLINE_CUTOFF]
        record = {
            "ts": _now(),
            "kind": kind if kind in TRAFFIC_KINDS else "bash",
            "command": (command or "")[:2000],
            "output": stored[:4000],
            "preview": stored[:TRAFFIC_PREVIEW],
            "truncated": truncated,
            "bytes": len(body),
            "digest": digest,
            "template": _traffic_template(command or ""),
            "meta": dict(meta or {}),
        }
        _append_jsonl(self._path, [record])
        if truncated:
            self._capture_wire(digest, body)
        return record

    def _wire_store(self):
        """Return the raw wire store for this task, or None on import failure.

        The store is optional: any failure degrades to the truncated inline
        copy rather than breaking execution, so raw capture never becomes a
        hard dependency of the loop.
        """
        try:
            from modules.wire_capture import WireStore

            return WireStore(self._task_id)
        except Exception:
            return None

    def _capture_wire(self, digest: str, body: str) -> None:
        """Snapshot one exchange's full raw output when capture is enabled.

        Only truncated exchanges are captured: a body that fits inline is
        already preserved in the record. Any failure is swallowed so capture
        never aborts the execution that produced the output.

        Args:
            digest: The traffic digest keying the exchange.
            body: The full, unmodified output to preserve.
        """
        if not _ctx().wire_capture_enabled():
            return
        store = self._wire_store()
        if store is None:
            return
        try:
            store.capture(digest, body)
        except Exception:
            return

    def wire(self, digest: str) -> str | None:
        """Return the full raw output for a digest, reconstructed if needed.

        A small exchange still lives untruncated in its record; a large one is
        read from the raw wire store, and a rotated-out one falls back to the
        durable evidence snapshot. The result is the byte-for-byte output when
        any layer still holds it, otherwise None.

        Args:
            digest: The traffic digest to retrieve.

        Returns:
            The full raw output, or None when no layer retains it.
        """
        for record in self.read(2000):
            if record.get("digest") == digest:
                if not record.get("truncated"):
                    return str(record.get("output", ""))
                break
        store = self._wire_store()
        if store is not None:
            try:
                blob = store.fetch(digest)
                if blob is not None:
                    return blob
            except Exception:
                pass
        snapshot = self.get(digest)
        if snapshot is not None:
            return str(snapshot.get("output", ""))
        return None

    def read(self, limit: int = 100) -> list[dict]:
        """Return most recent traffic records."""
        return _read_jsonl(self._path, max(1, limit))

    def search(self, query: str, limit: int = 50) -> list[dict]:
        """Full-text search over command/output like traffic_search."""
        needle = (query or "").lower()
        if not needle:
            return []
        return [
            r
            for r in self.read(2000)
            if needle in str(r.get("command", "")).lower() or needle in str(r.get("output", "")).lower()
        ][: max(1, limit)]

    def search_host(self, host: str, port: str = "", limit: int = 50) -> list[dict]:
        """Port-aware host search: same-host/different-port rows never mix.

        With ``port`` set, only ``host:port`` rows match. Without it, the
        host matches as a token on any port, but ``10.0.0.1`` never hits
        ``10.0.0.10`` and ``example.com`` never hits ``notexample.com``.
        """
        host = (host or "").strip().lower()
        port = (port or "").strip()
        if not host:
            return []
        if port:
            needle = f"{host}:{port}"
            return [
                r
                for r in self.read(2000)
                if needle in str(r.get("command", "")).lower() or needle in str(r.get("output", "")).lower()
            ][: max(1, int(limit or 50))]
        pattern = re.compile(r"(?<![\w.])" + re.escape(host) + r"(?::\d+)?(?![\w.])")
        hits = []
        for record in self.read(2000):
            if pattern.search(str(record.get("command", "")).lower()):
                hits.append(record)
                continue
            if pattern.search(str(record.get("output", "")).lower()):
                hits.append(record)
        return hits[: max(1, int(limit or 50))]

    def get(self, digest: str) -> dict | None:
        """Fetch one exchange by digest like traffic_get.

        The live traffic window is searched first; when the exchange has
        rotated out of it, a durable evidence snapshot (written when the
        exchange was bound to a finding) answers instead, so a finding's proof
        stays retrievable for the life of the campaign.
        """
        for record in self.read(2000):
            if record.get("digest") == digest:
                return record
        store = self._evidence_store()
        if store is not None:
            try:
                snapshot = store.fetch(digest)
                if snapshot:
                    return snapshot
            except Exception:
                return None
        return None

    def recorder_body(self, digest: str) -> dict:
        """Return stored request/response bodies for one proxy exchange.

        Args:
            digest: Traffic record digest.

        Returns:
            Body document from the recorder (empty when not a proxy row).

        Raises:
            KeyError: Unknown digest.
        """
        record = self.get(digest)
        if record is None:
            raise KeyError(f"unknown digest: {digest}")
        meta = record.get("meta") or {}
        exchange_id = str(meta.get("exchange_id", ""))
        if not exchange_id:
            return {}
        from modules import lazy_proxy as _proxy

        controller = _proxy.get_proxy()
        recorder = controller.recorder()
        if recorder is None:
            from modules.traffic_recorder import TrafficRecorder

            recorder = TrafficRecorder(controller.traffic_dir)
        return recorder.get_body(exchange_id)

    def recorder_blob(self, digest: str, part: str = "resp", offset: int = 0, length: int = 8192) -> dict:
        """Read a proxy body in ranges like the blob API.

        Args:
            digest: Traffic record digest.
            part: ``resp`` (default) or ``req``.
            offset: Byte offset.
            length: Max bytes per read.

        Returns:
            Range dict with data/offset/length/total/eof.

        Raises:
            KeyError: Unknown digest or no recorder body.
        """
        record = self.get(digest)
        if record is None:
            raise KeyError(f"unknown digest: {digest}")
        exchange_id = str((record.get("meta") or {}).get("exchange_id", ""))
        if not exchange_id:
            raise KeyError("digest has no recorder body")
        from modules import lazy_proxy as _proxy

        controller = _proxy.get_proxy()
        recorder = controller.recorder()
        if recorder is None:
            from modules.traffic_recorder import TrafficRecorder

            recorder = TrafficRecorder(controller.traffic_dir)
        return recorder.read_body(exchange_id, part=part, offset=offset, length=length)

    def templates(self, limit: int = 50) -> list[dict]:
        """Group exchanges by URL-template with counts like the proxy index."""
        groups: dict[str, int] = {}
        for record in self.read(2000):
            key = str(record.get("template") or record.get("command", ""))[:200]
            groups[key] = groups.get(key, 0) + 1
        ranked = sorted(groups.items(), key=lambda kv: -kv[1])[: max(1, limit)]
        return [{"template": key, "count": count} for key, count in ranked]

    def by_template(self, template: str, limit: int = 50) -> list[dict]:
        """Return exchanges matching one template substring."""
        needle = (template or "").lower()
        return [r for r in self.read(2000) if needle in str(r.get("template", "")).lower()][: max(1, limit)]

    def bind(self, finding_id: int, digest: str, graph=None, role: str = "supporting", note: str = "") -> bool:
        """Attach traffic digest to a finding like bind_finding_traffic.

        A finding holds many evidences, each with a role (baseline,
        proof, verification or supporting; legacy request/response
        accepted), an operator note and a stable position. Legacy
        plain-string refs read back as supporting.
        """
        if graph is None:
            return False
        node = graph.get(int(finding_id))
        if node is None or node.kind != "finding":
            return False
        if role not in EVIDENCE_ROLES:
            raise ValueError(f"role must be one of {EVIDENCE_ROLES}")
        refs = self._normalize_refs(node.meta.get("traffic_refs", []))
        for ref in refs:
            if ref["digest"] == digest:
                ref["role"] = role
                if note:
                    ref["note"] = note[:300]
                break
        else:
            refs.append({"digest": digest, "role": role, "note": (note or "")[:300], "ts": _now()})
        node.meta["traffic_refs"] = refs
        node.meta["evidence_version"] = int(node.meta.get("evidence_version", 1)) + 1
        node.updated = _now()
        graph._persist()
        self._preserve_evidence(digest)
        self._enrich_finding(int(finding_id), graph)
        return True

    def _enrich_finding(self, finding_id: int, graph) -> None:
        """Canonicalise a finding's evidence after a bind, idempotently.

        Enrichment reorders and deduplicates the evidence set so the proof
        leads and no digest repeats. It is swallowed on any failure because a
        presentation pass must never break the bind that triggered it.

        Args:
            finding_id: The finding whose evidence was just extended.
            graph: The exploration graph holding the finding.
        """
        try:
            from modules.finding_enrich import enrich_finding

            enrich_finding(self, finding_id, graph)
        except Exception:
            return

    def _preserve_evidence(self, digest: str) -> None:
        """Snapshot a just-bound exchange into the durable evidence store.

        Binding evidence to a finding is the moment the exchange stops being
        disposable: it is now proof. The traffic ledger is tail-bounded, so
        without this the body scrolls out of reach once enough exchanges
        accrue. Any failure is swallowed so evidence preservation never
        breaks the bind it accompanies.

        Args:
            digest: The traffic digest just bound to the finding.
        """
        store = self._evidence_store()
        if store is None:
            return
        try:
            record = self.get(digest)
            if record:
                store.preserve(record)
        except Exception:
            return

    @staticmethod
    def _normalize_refs(raw) -> list[dict]:
        """Upgrade legacy string refs to role/note dicts, keeping order."""
        out = []
        for ref in raw or []:
            if isinstance(ref, str):
                out.append({"digest": ref, "role": "supporting", "note": "", "ts": 0.0})
            elif isinstance(ref, dict) and ref.get("digest"):
                out.append(
                    {
                        "digest": str(ref["digest"]),
                        "role": str(ref.get("role", "supporting") or "supporting"),
                        "note": str(ref.get("note", ""))[:300],
                        "ts": float(ref.get("ts", 0.0) or 0.0),
                    }
                )
        return out

    def evidence(self, finding_id: int, graph=None) -> list[dict]:
        """Return a finding's traffic evidences in display order."""
        if graph is None:
            return []
        node = graph.get(int(finding_id))
        if node is None or node.kind != "finding":
            raise KeyError(f"unknown finding: {finding_id}")
        return self._normalize_refs(node.meta.get("traffic_refs", []))

    def reorder_evidence(self, finding_id: int, digests: list[str], graph=None) -> bool:
        """Sort a finding's evidences; unlisted ones keep their tail order."""
        if graph is None:
            return False
        node = graph.get(int(finding_id))
        if node is None or node.kind != "finding":
            return False
        refs = self._normalize_refs(node.meta.get("traffic_refs", []))
        rank = {d: i for i, d in enumerate(digests or [])}
        refs.sort(key=lambda r: (rank.get(r["digest"], len(rank)), r["digest"]))
        node.meta["traffic_refs"] = refs
        graph._persist()
        return True

    def export(self, path: str, limit: int = 500) -> str:
        """Dump recent exchanges to a JSON file like traffic archive export."""
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(self.read(limit), indent=2, ensure_ascii=False))
        return str(dest)

    def archive(self, label: str = "") -> str:
        """Snapshot traffic stream into sessions/lazy/traffic_archive_*."""
        dest = _store_path(f"traffic_archive_{self._path.stem}_{label or int(_now())}.json")
        dest.write_text(json.dumps(self.read(2000), indent=2, ensure_ascii=False))
        return str(dest)

    def clear(self) -> int:
        """Drop the traffic stream, returning the discarded record count."""
        count = len(self.read(2000))
        try:
            self._path.write_text("")
        except OSError:
            return 0
        return count
