"""Live tail and Server-Sent Events fan-out for the campaign timeline.

The tailer drains the campaign ledgers into the spine on a background
thread; the SSE generator is a pure poller over the spine keyed by ``seq``.
Because both sides meet in SQLite, the stream observes a loop launched from
any process (CLI, daemon or C2), not only the one that happened to publish
the event in memory.

Design contract:
    - Injected clock, sleep and store: the stream is testable without
      threads or wall-clock waits.
    - Bounded queues: a slow SSE client stops at the batch cap instead of
      growing memory.
    - Fail soft: a tailer error is logged and retried; it never kills the
      C2 process.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from modules.campaign_ledger import CampaignLedger, SyncResult
from modules.campaign_store import DEFAULT_QUERY_LIMIT, CampaignStore

log = logging.getLogger("campaign_stream")

DEFAULT_INTERVAL_SEC = 1.0
DEFAULT_DEADLINE_SEC = 300.0
MAX_DEADLINE_SEC = 1800.0
MIN_INTERVAL_SEC = 0.2
MAX_INTERVAL_SEC = 10.0
STREAM_BATCH = 200
TAILER_JOIN_TIMEOUT_SEC = 3.0
TAILER_ERROR_BACKOFF_SEC = 5.0

_SSE_EVENTS = frozenset({"event", "world_diff", "heartbeat", "snapshot"})


def sse_frame(event: str, data: Any, seq: int | None = None) -> str:
    """Render one SSE frame.

    Args:
        event: Event name from the allowlisted vocabulary.
        data: JSON-serializable payload.
        seq: Optional sequence id echoed as the SSE ``id``.

    Returns:
        The wire frame ending with a blank line.
    """
    name = event if event in _SSE_EVENTS else "event"
    lines: list[str] = []
    if seq is not None:
        lines.append(f"id: {int(seq)}")
    lines.append(f"event: {name}")
    lines.append("data: " + json.dumps(data, ensure_ascii=False, default=str))
    return "\n".join(lines) + "\n\n"


def event_frames(
    *,
    store: CampaignStore,
    since: int = 0,
    filters: Mapping[str, str] | None = None,
    interval: float = DEFAULT_INTERVAL_SEC,
    deadline_sec: float = DEFAULT_DEADLINE_SEC,
    live: bool = True,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    batch: int = STREAM_BATCH,
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield ``(event_name, payload)`` from the spine.

    Args:
        store: Spine reader.
        since: Resume after this sequence number.
        filters: Equality filters over allowlisted columns.
        interval: Poll seconds while idle.
        deadline_sec: Stream lifetime cap.
        live: Keep polling after the replay is drained.
        clock: Epoch clock seam.
        sleep: Sleep seam.
        batch: Rows per poll.

    Yields:
        ``("event", row)`` for each stored row and ``("heartbeat", {...})``
        while idle.
    """
    cursor = max(0, int(since))
    end = float(clock()) + max(0.0, float(deadline_sec))
    step = max(MIN_INTERVAL_SEC, min(MAX_INTERVAL_SEC, float(interval)))
    page = max(1, min(DEFAULT_QUERY_LIMIT, int(batch)))
    while float(clock()) < end:
        rows = store.query(after_seq=cursor, filters=filters, limit=page)
        if rows:
            for row in rows:
                cursor = int(row["seq"])
                yield "event", row
            continue
        if not live:
            return
        yield "heartbeat", {"ts": float(clock()), "seq": cursor}
        sleep(step)


class CampaignTailer:
    """Background ledger drainer feeding the spine.

    Args:
        ledger: Ledger reader; owns its own store connection per thread.
        interval: Seconds between sync passes.
        clock: Epoch clock seam.
        sleep: Wait seam used between passes.
    """

    def __init__(
        self,
        ledger: CampaignLedger,
        *,
        interval: float = DEFAULT_INTERVAL_SEC,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._ledger = ledger
        self._interval = max(MIN_INTERVAL_SEC, min(MAX_INTERVAL_SEC, float(interval)))
        self._clock = clock
        self._sleep = sleep
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last: SyncResult | None = None
        self._last_error = ""
        self._passes = 0

    def run_once(self) -> SyncResult:
        """Run one sync pass and record its counters."""
        result = self._ledger.sync()
        with self._lock:
            self._last = result
            self._last_error = ""
            self._passes += 1
        return result

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                log.warning("campaign tailer pass failed: %s", self._last_error)
                self._stop.wait(TAILER_ERROR_BACKOFF_SEC)
                continue
            self._stop.wait(self._interval)

    def start(self) -> bool:
        """Start the daemon thread once.

        Returns:
            True when a new thread was started, False when already running.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            thread = threading.Thread(target=self._run, name="campaign-tailer", daemon=True)
            self._thread = thread
            thread.start()
            return True

    def stop(self, timeout: float = TAILER_JOIN_TIMEOUT_SEC) -> bool:
        """Signal the thread and join it.

        Args:
            timeout: Join cap in seconds.

        Returns:
            True when the thread is no longer alive.
        """
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        alive = bool(thread and thread.is_alive())
        if not alive:
            with self._lock:
                self._thread = None
        return not alive

    def is_running(self) -> bool:
        """Return whether the tailer thread is alive."""
        thread = self._thread
        return bool(thread and thread.is_alive())

    def stats(self) -> dict[str, Any]:
        """Return the last pass counters and health."""
        with self._lock:
            last = self._last
            return {
                "running": self.is_running(),
                "passes": self._passes,
                "last_error": self._last_error,
                "events_inserted": last.events_inserted if last else 0,
                "sources_scanned": last.sources_scanned if last else 0,
            }


_TAILER: CampaignTailer | None = None
_TAILER_LOCK = threading.Lock()


def shared_tailer(
    *,
    store: CampaignStore | None = None,
    sessions_dir: Any = None,
    interval: float = DEFAULT_INTERVAL_SEC,
) -> CampaignTailer:
    """Return the process-wide tailer, creating it on first use.

    Args:
        store: Spine override for tests.
        sessions_dir: Sessions root override for tests.
        interval: Tail interval for the first creation.

    Returns:
        The shared tailer.
    """
    global _TAILER
    with _TAILER_LOCK:
        if _TAILER is None:
            root = Path(sessions_dir) if sessions_dir is not None else None
            spine = store
            if spine is None and root is not None:
                spine = CampaignStore(root / "db" / "campaign.db")
            ledger = CampaignLedger(root, spine, max_events=DEFAULT_QUERY_LIMIT)
            _TAILER = CampaignTailer(ledger, interval=interval)
        return _TAILER


def start_tailer(**kwargs: Any) -> bool:
    """Start the shared tailer (idempotent)."""
    return shared_tailer(**kwargs).start()


def stop_tailer() -> bool:
    """Stop the shared tailer (idempotent)."""
    with _TAILER_LOCK:
        tailer = _TAILER
    return tailer.stop() if tailer is not None else True


def tailer_stats() -> dict[str, Any]:
    """Return the shared tailer counters, or an idle mapping when unstarted."""
    with _TAILER_LOCK:
        tailer = _TAILER
    return tailer.stats() if tailer is not None else {"running": False, "passes": 0, "last_error": ""}


def reset_tailer() -> None:
    """Stop and drop the shared tailer (tests)."""
    global _TAILER
    stop_tailer()
    with _TAILER_LOCK:
        _TAILER = None


__all__ = [
    "CampaignTailer",
    "DEFAULT_DEADLINE_SEC",
    "DEFAULT_INTERVAL_SEC",
    "MAX_DEADLINE_SEC",
    "event_frames",
    "reset_tailer",
    "shared_tailer",
    "sse_frame",
    "start_tailer",
    "stop_tailer",
    "tailer_stats",
]
