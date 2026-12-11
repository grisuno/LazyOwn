"""Session cortex: catalogue, hash and fuse the campaign's evidence.

The operator already has every fact the campaign produced persisted under
``sessions/``. This module turns that tree into one manifest, fuses new
evidence into the existing outcome bus (never a parallel system) and feeds a
campaign-scoped TF-IDF memory the planner and worker can recall from.

Design contract:
    - Read-only over ``sessions/``: the manifest and the memory are the only
      files written, both atomically.
    - Durable dedupe: an artefact is fused once per ``sha256``; replay is a
      no-op even across processes.
    - Prior is not evidence: historical artefacts are tagged
      ``provenance=prior``; the loop stop gates keep filtering by
      ``recorded_at`` so memory never fakes a campaign success.
    - Untrusted data stays data: fusion never executes or interprets artefact
      content, and the memory is fenced by callers before any prompt.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.atomic_store import load_json, save_json
from modules.campaign_ledger import CampaignLedger, source_for, task_from_text
from modules.campaign_store import CampaignStore

log = logging.getLogger("session_cortex")

BASE_DIR = Path(__file__).resolve().parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"

MANIFEST_FILENAME = "campaign_index.json"
MANIFEST_VERSION = 1
HASH_CHUNK_BYTES = 1_048_576
EVENT_ID_LIMIT = 50
WATCH_INTERVAL_SEC = 5.0

EXCLUDED_PREFIXES: tuple[str, ...] = (
    "db/",
    MANIFEST_FILENAME,
    "lazy/vector_facts_campaign.json",
    "lazy/campaign_memory_state.json",
)

FUSION_SINKS: tuple[str, ...] = (
    "world_model",
    "killchain",
    "lazy_intel",
    "findings",
    "objectives",
    "event_bus",
    "intel_graph",
    "attack_graph",
    "campaign_db",
)

FUSABLE_SUMMARIES: dict[str, tuple[str, str, str]] = {
    "scan": ("discovery", "recon", "scan"),
    "beacon_history": ("discovery", "recon", "beacon history"),
    "creds": ("credential", "credential", "credential artefact"),
    "hashes": ("credential", "credential", "hash artefact"),
    "nuclei": ("finding", "enum", "nuclei output"),
    "bloodhound": ("discovery", "enum", "bloodhound collection"),
    "attribution": ("finding", "enum", "attribution summary"),
    "report": ("report", "report", "campaign report"),
    "evidence": ("loot", "loot", "evidence archive"),
    "loot": ("loot", "loot", "loot artefact"),
    "metrics": ("discovery", "recon", "command metrics"),
    "autonomous_events": ("discovery", "recon", "autonomous events"),
    "decisions": ("finding", "enum", "planner decisions"),
    "deviations": ("finding", "enum", "plan deviations"),
    "worker_traces": ("discovery", "exploit", "worker traces"),
}

FACTS_FILENAME = "vector_facts_campaign.json"
MEMORY_STATE_FILENAME = "campaign_memory_state.json"
MEMORY_BATCH = 500
MEMORY_MAX_BATCHES = 10


@dataclass
class CortexEntry:
    """One manifest row for a sessions artefact.

    Attributes:
        path: Sessions-relative POSIX path.
        kind: SessionIndex kind.
        task_id: Task parsed from the path, when present.
        host: Host parsed by SessionIndex, when present.
        ts: Artefact modification time.
        size: Byte size.
        mtime_ns: Nanosecond modification time (hash reuse).
        sha256: Content digest.
        provenance: ``campaign`` or ``prior``.
        trust: ``untrusted`` for artefact content.
        fused: No pending fusion work remains.
        event_ids: Outcome-bus keys emitted for this artefact.
        changed: Content changed since the previous manifest row.
        fused_now: Fusion ran in this pass.
    """

    path: str
    kind: str = ""
    task_id: str = ""
    host: str = ""
    ts: float = 0.0
    size: int = 0
    mtime_ns: int = 0
    sha256: str = ""
    provenance: str = "campaign"
    trust: str = "untrusted"
    fused: bool = False
    event_ids: tuple[str, ...] = ()
    changed: bool = False
    fused_now: bool = False

    def as_manifest(self) -> dict[str, Any]:
        """Return the persisted manifest row."""
        return {
            "path": self.path,
            "kind": self.kind,
            "task_id": self.task_id,
            "host": self.host,
            "ts": self.ts,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
            "sha256": self.sha256,
            "provenance": self.provenance,
            "trust": self.trust,
            "fused": self.fused,
            "event_ids": list(self.event_ids),
        }

    def as_artifact_row(self) -> dict[str, Any]:
        """Return the spine manifest row."""
        return {
            "path": self.path,
            "kind": self.kind,
            "task_id": self.task_id,
            "host": self.host,
            "ts": self.ts,
            "size": self.size,
            "sha256": self.sha256,
            "provenance": self.provenance,
            "trust": self.trust,
            "fused": self.fused,
        }


@dataclass
class CortexResult:
    """Counters for one cortex pass."""

    indexed: int = 0
    changed: int = 0
    fused: int = 0
    skipped: int = 0
    errors: int = 0
    ledger_events: int = 0
    manifest_path: str = ""


class SessionCortex:
    """Catalogue, hash and fuse the sessions tree.

    Args:
        sessions_dir: Sessions root override.
        store: Spine store override.
        bus: Outcome-bus seam exposing ``record(event, sinks=...)``.
        clock: Epoch clock seam.
        runtime_start: Loop start timestamp; artefacts older than it are
            tagged ``prior``.
        max_artifacts: Optional cap for tests and bounded passes.
        manifest_path: Manifest override.
    """

    def __init__(
        self,
        sessions_dir: Path | str | None = None,
        store: CampaignStore | None = None,
        *,
        bus: Any = None,
        clock: Callable[[], float] = time.time,
        runtime_start: float | None = None,
        max_artifacts: int | None = None,
        manifest_path: Path | str | None = None,
    ) -> None:
        self.sessions_dir = Path(sessions_dir) if sessions_dir is not None else SESSIONS_DIR
        self._owns_store = store is None
        self.store = store if store is not None else CampaignStore(self.sessions_dir / "db" / "campaign.db")
        self._bus = bus
        self._clock = clock
        self._runtime_start = runtime_start
        self._max_artifacts = max_artifacts
        self._manifest_path = (
            Path(manifest_path) if manifest_path is not None else self.sessions_dir / MANIFEST_FILENAME
        )
        self._index_obj: Any = None

    def _session_index(self) -> Any:
        """Return the lazily built SessionIndex over the sessions root."""
        if self._index_obj is None:
            from modules.session_index import SessionIndex

            self._index_obj = SessionIndex(self.sessions_dir)
        return self._index_obj

    def _outcome_bus(self) -> Any:
        """Return the injected bus or the process-wide one."""
        if self._bus is not None:
            return self._bus
        from modules.outcome_bus import get_bus

        return get_bus()

    def _provenance(self, mtime: float) -> str:
        """Classify an artefact as prior memory or campaign evidence."""
        if self._runtime_start is not None and mtime < float(self._runtime_start):
            return "prior"
        return "campaign"

    @staticmethod
    def _excluded(rel: str) -> bool:
        """Return whether a path is cortex output rather than evidence."""
        for prefix in EXCLUDED_PREFIXES:
            if rel == prefix or rel.startswith(prefix if prefix.endswith("/") else f"{prefix}/"):
                return True
        return False

    @staticmethod
    def _hash_file(path: Path) -> str:
        """Stream one file through SHA-256."""
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(HASH_CHUNK_BYTES):
                digest.update(chunk)
        return digest.hexdigest()

    def _load_manifest(self) -> dict[str, dict[str, Any]]:
        """Load the previous manifest keyed by path."""
        data = load_json(self._manifest_path, {})
        rows = data.get("artifacts") if isinstance(data, Mapping) else None
        if not isinstance(rows, list):
            return {}
        entries: dict[str, dict[str, Any]] = {}
        for row in rows:
            if isinstance(row, Mapping) and row.get("path"):
                entries[str(row["path"])] = dict(row)
        return entries

    def _write_manifest(self, entries: list[CortexEntry]) -> None:
        """Persist the manifest atomically."""
        payload = {
            "version": MANIFEST_VERSION,
            "generated_at": float(self._clock()),
            "sessions_root": str(self.sessions_dir),
            "artifacts": [entry.as_manifest() for entry in entries],
        }
        save_json(self._manifest_path, payload)

    def _fuse(self, entry: CortexEntry) -> tuple[bool, tuple[str, ...]]:
        """Publish one artefact summary through the outcome bus.

        Args:
            entry: Manifest row about to be stored.

        Returns:
            ``(handled, event_ids)``; errors leave the artefact pending.
            Prior memory is never published as an outcome: it is context
            for recall, not evidence that this campaign succeeded.
        """
        if entry.provenance == "prior":
            return True, ()
        summary = FUSABLE_SUMMARIES.get(entry.kind)
        if summary is None:
            return False, ()
        from modules.outcome_bus import OutcomeEvent

        outcome_kind, phase, label = summary
        title = f"{label} {entry.host}".strip()
        event = OutcomeEvent(
            kind=outcome_kind,
            target=entry.host,
            host=entry.host,
            task_id=entry.task_id,
            title=title[:240],
            severity="info",
            confidence=0.5,
            source=f"cortex:{entry.path}",
            artifacts=[entry.path],
            metadata={
                "artifact_kind": entry.kind,
                "provenance": entry.provenance,
                "sha256": entry.sha256,
                "phase": phase,
                "trust": entry.trust,
            },
        )
        try:
            self._outcome_bus().record(event, sinks=list(FUSION_SINKS))
        except Exception as exc:
            log.warning("cortex fusion failed for %s: %s", entry.path, type(exc).__name__)
            return False, ()
        return True, (event.key(),)

    def _index_one(self, artifact: Any, previous: Mapping[str, Any] | None) -> CortexEntry:
        """Index one artefact and fuse it when its content is new.

        Args:
            artifact: SessionIndex Artifact.
            previous: Previous manifest row for the same path.

        Returns:
            The manifest entry with transient counters filled.
        """
        path = self._session_index().resolve_safe(artifact.rel)
        stat = path.stat()
        prior = dict(previous or {})
        if (
            prior.get("sha256")
            and int(prior.get("size", -1)) == stat.st_size
            and int(prior.get("mtime_ns", -1)) == stat.st_mtime_ns
        ):
            digest = str(prior["sha256"])
        else:
            digest = self._hash_file(path)
        stored = self.store.artifact(artifact.rel) or {}
        already_fused = bool(stored.get("fused")) and stored.get("sha256") == digest
        source = source_for(artifact.rel)
        entry = CortexEntry(
            path=artifact.rel,
            kind=artifact.kind,
            task_id=(source.task_id if source is not None else "") or task_from_text(artifact.rel),
            host=artifact.host,
            ts=float(artifact.mtime),
            size=int(stat.st_size),
            mtime_ns=int(stat.st_mtime_ns),
            sha256=digest,
            provenance=self._provenance(float(artifact.mtime)),
            trust="untrusted",
            fused=already_fused,
            changed=digest != str(stored.get("sha256", "")),
        )
        if already_fused:
            return entry
        if source is not None:
            entries = self.store.query(filters={"source": artifact.rel}, limit=EVENT_ID_LIMIT)
            entry.event_ids = tuple(str(row["id"]) for row in entries)
            entry.fused = True
            return entry
        handled, event_ids = self._fuse(entry)
        entry.fused = handled
        entry.fused_now = handled
        entry.event_ids = event_ids
        return entry

    def index(self, *, refresh: bool = True) -> CortexResult:
        """Run one catalogue, fusion and memory pass.

        Args:
            refresh: Force a fresh SessionIndex walk.

        Returns:
            Pass counters.
        """
        result = CortexResult(manifest_path=str(self._manifest_path))
        try:
            sync = CampaignLedger(self.sessions_dir, self.store).sync()
            result.ledger_events = sync.events_inserted
        except Exception as exc:
            log.warning("cortex ledger sync failed: %s", type(exc).__name__)
            result.errors += 1
        previous = self._load_manifest()
        entries: list[CortexEntry] = []
        artifacts = self._session_index().artifacts(refresh=refresh)
        if self._max_artifacts is not None:
            artifacts = artifacts[: max(0, int(self._max_artifacts))]
        for artifact in artifacts:
            if self._excluded(artifact.rel):
                result.skipped += 1
                continue
            try:
                entry = self._index_one(artifact, previous.get(artifact.rel))
            except Exception as exc:
                log.warning("cortex could not index %s: %s", artifact.rel, type(exc).__name__)
                result.errors += 1
                continue
            entries.append(entry)
            if entry.changed:
                result.changed += 1
            if entry.fused_now and entry.event_ids:
                result.fused += 1
            self.store.upsert_artifact(entry.as_artifact_row())
        self._write_manifest(entries)
        result.indexed = len(entries)
        return result

    def status(self) -> dict[str, Any]:
        """Return manifest and spine counters."""
        manifest = self._load_manifest()
        by_kind = Counter(str(row.get("kind", "")) for row in manifest.values())
        return {
            "manifest": str(self._manifest_path),
            "artifacts": len(manifest),
            "fused": sum(1 for row in manifest.values() if row.get("fused")),
            "prior": sum(1 for row in manifest.values() if row.get("provenance") == "prior"),
            "by_kind": dict(sorted(by_kind.items())),
            "store": self.store.stats(),
        }

    def watch(
        self,
        *,
        iterations: int | None = None,
        interval: float = WATCH_INTERVAL_SEC,
        sleep: Callable[[float], None] = time.sleep,
        should_stop: Callable[[], bool] | None = None,
    ) -> CortexResult:
        """Index repeatedly until the iteration cap or a stop predicate.

        Args:
            iterations: Number of passes; ``None`` means until stopped.
            interval: Seconds between passes.
            sleep: Sleep seam.
            should_stop: Cooperative stop predicate.

        Returns:
            The last pass counters.
        """
        runs = 0
        last = CortexResult()
        while iterations is None or runs < max(1, int(iterations)):
            if should_stop is not None and should_stop():
                break
            last = self.index()
            runs += 1
            if iterations is None or runs < int(iterations):
                sleep(interval)
        return last

    def memory(self, *, max_facts: int = 500) -> CampaignMemory:
        """Return the campaign-scoped memory bound to this spine."""
        return CampaignMemory(
            self.store,
            facts_path=self.sessions_dir / "lazy" / FACTS_FILENAME,
            state_path=self.sessions_dir / "lazy" / MEMORY_STATE_FILENAME,
            max_facts=max_facts,
            clock=self._clock,
        )

    def close(self) -> None:
        """Close the store when this cortex created it."""
        if self._owns_store:
            self.store.close()

    def __enter__(self) -> SessionCortex:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


class CampaignMemory:
    """Campaign-scoped TF-IDF memory fed from the spine.

    Facts are appended in sequence order and persisted atomically; the
    state file records the last indexed sequence so a later pass never
    re-embeds the same rows.

    Args:
        store: Spine reader.
        facts_path: Persisted fact store path.
        state_path: Last-indexed sequence file.
        max_facts: Fact store capacity.
        clock: Epoch clock seam.
    """

    def __init__(
        self,
        store: CampaignStore,
        *,
        facts_path: Path | str | None = None,
        state_path: Path | str | None = None,
        max_facts: int = 500,
        clock: Callable[[], float] = time.time,
    ) -> None:
        from modules.loop_guardrails import DEFAULT_MAX_FACTS, FactVectorStore

        lazy_dir = store.path.parent.parent / "lazy"
        self._store = store
        self._facts_path = Path(facts_path) if facts_path is not None else lazy_dir / FACTS_FILENAME
        self._state_path = Path(state_path) if state_path is not None else lazy_dir / MEMORY_STATE_FILENAME
        self._facts = FactVectorStore(self._facts_path, max_facts=max(16, int(max_facts or DEFAULT_MAX_FACTS)))
        self._clock = clock

    def index(self, batches: int = MEMORY_MAX_BATCHES) -> int:
        """Embed new spine rows into the memory.

        Args:
            batches: Maximum batches of :data:`MEMORY_BATCH` rows.

        Returns:
            Number of new facts stored.
        """
        state = load_json(self._state_path, {"last_seq": 0})
        last = int(state.get("last_seq", 0) or 0)
        added = 0
        for _ in range(max(1, int(batches))):
            rows = self._store.query(after_seq=last, limit=MEMORY_BATCH)
            if not rows:
                break
            for row in rows:
                text = _fact_text(row)
                if text and self._facts.add(
                    text,
                    meta={
                        "seq": row.get("seq"),
                        "host": row.get("host", ""),
                        "kind": row.get("kind", ""),
                        "task_id": row.get("task_id", ""),
                    },
                ):
                    added += 1
                last = max(last, int(row.get("seq") or 0))
            if len(rows) < MEMORY_BATCH:
                break
        added += self._index_prior_artifacts(state)
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        save_json(self._state_path, {**state, "last_seq": last, "updated_at": float(self._clock())})
        return added

    def _index_prior_artifacts(self, state: dict[str, Any]) -> int:
        """Embed prior artefacts as memory without publishing outcomes.

        Args:
            state: Persisted memory state; the prior signature is updated
                in place when the artefact set changed.

        Returns:
            Number of new prior facts stored.
        """
        rows = [row for row in self._store.artifacts() if str(row.get("provenance")) == "prior"]
        signature = hashlib.sha1(
            "|".join(f"{row.get('path')}:{row.get('sha256')}" for row in rows).encode("utf-8"),
            usedforsecurity=False,
        ).hexdigest()
        if state.get("prior_signature") == signature:
            return 0
        added = 0
        for row in rows:
            text = f"prior {row.get('kind', '')} {row.get('host', '')} {row.get('task_id', '')} {row.get('path', '')}"
            if self._facts.add(text, meta={"path": row.get("path"), "provenance": "prior"}):
                added += 1
        state["prior_signature"] = signature
        return added

    def search(self, query: str, k: int = 4) -> list[dict[str, Any]]:
        """Return the most relevant campaign facts."""
        return self._facts.search(query, k=k)

    def recall(self, query: str, k: int = 4) -> str:
        """Return a prompt-ready recall block (may be empty)."""
        return self._facts.search_block(query, k=k)


def _fact_text(row: Mapping[str, Any]) -> str:
    """Flatten one spine row into searchable memory text."""
    parts = [
        str(row.get("kind", "") or ""),
        str(row.get("host", "") or ""),
        str(row.get("task_id", "") or ""),
        str(row.get("title", "") or ""),
        str(row.get("command", "") or ""),
        str(row.get("text", "") or ""),
    ]
    return " ".join(part for part in parts if part).strip()[:2000]


__all__ = [
    "CampaignMemory",
    "CortexEntry",
    "CortexResult",
    "FACTS_FILENAME",
    "FUSABLE_SUMMARIES",
    "FUSION_SINKS",
    "MANIFEST_FILENAME",
    "MEMORY_STATE_FILENAME",
    "SessionCortex",
]
