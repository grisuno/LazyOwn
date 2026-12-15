"""Throttled model-delta sink shared by the planner and worker lanes.

The LLM pool calls ``on_delta`` once per streamed fragment. Writing one
activity record per token would flood the trace and wake the task on
every fragment, so this sink batches fragments, forwards the real text
(not just a counter) and lets the pool flush the tail when the call
finishes. The C2 live console consumes those records as a typing model
bubble.
"""

from __future__ import annotations

import time
from collections.abc import Callable

DEFAULT_INTERVAL_SEC = 0.75
MAX_CHUNK_CHARS = 3800


class ModelDeltaSink:
    """Callable ``on_delta`` sink that forwards streamed model text.

    Args:
        emit_text: Receives one text chunk per flushed record.
        interval_sec: Minimum seconds between records; the remaining
            fragments stay buffered until the next call or ``flush``.
        max_chars: Hard cap per record so a fast model never produces a
            chunk the activity log would truncate mid-reply.
        clock: Monotonic clock, injectable for tests.
    """

    def __init__(
        self,
        emit_text: Callable[[str], None],
        interval_sec: float = DEFAULT_INTERVAL_SEC,
        max_chars: int = MAX_CHUNK_CHARS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._emit_text = emit_text
        self._interval = max(0.0, float(interval_sec))
        self._max_chars = max(1, int(max_chars))
        self._clock = clock
        self._buffer = ""
        self._last = 0.0

    @property
    def pending(self) -> str:
        """Return the buffered text not yet forwarded."""
        return self._buffer

    def __call__(self, text: str) -> None:
        """Buffer one fragment and forward it when the window elapsed.

        Args:
            text: Streamed fragment from the LLM backend.
        """
        self._buffer += str(text or "")
        if not self._buffer:
            return
        now = self._clock()
        if now - self._last < self._interval and len(self._buffer) < self._max_chars:
            return
        self.flush()

    def flush(self) -> None:
        """Forward every buffered fragment, splitting oversized chunks."""
        if not self._buffer:
            return
        chunk = self._buffer
        self._buffer = ""
        self._last = self._clock()
        while chunk:
            part, chunk = chunk[: self._max_chars], chunk[self._max_chars :]
            self._emit_text(part)


class AgentEventRouter:
    """Route agent-runner events: model fragments stream, the rest traces.

    The tool-calling agent reports ``delta`` (answer text), ``think``
    (reasoning) and lifecycle events through one callback. Fragments are
    batched by :class:`ModelDeltaSink` per lane, everything else is
    forwarded verbatim so tool calls and turns keep their own trace kind.

    Args:
        emit_text: Receives ``(kind, text)`` for batched model fragments.
        emit_event: Receives ``(kind, name, text)`` for non-fragment events.
    """

    FRAGMENT_KINDS = {"delta": "stream", "think": "think"}

    def __init__(self, emit_text: Callable[[str, str], None], emit_event: Callable[[str, str, str], None]) -> None:
        self._emit_text = emit_text
        self._emit_event = emit_event
        self._sinks: dict[str, ModelDeltaSink] = {}

    def __call__(self, kind: str, name: str, text: str) -> None:
        """Dispatch one agent event.

        Args:
            kind: Event kind from the runner (``delta``, ``think``, ``tool``...).
            name: Tool or model name attached by the runner.
            text: Event payload.
        """
        key = str(kind or "")
        lane = self.FRAGMENT_KINDS.get(key)
        if lane is None:
            self._emit_event(key, name, text)
            return
        sink = self._sinks.get(key)
        if sink is None:
            sink = ModelDeltaSink(lambda chunk, k=lane: self._emit_text(k, chunk))
            self._sinks[key] = sink
        sink(text)

    def flush(self) -> None:
        """Forward every buffered model fragment."""
        for sink in self._sinks.values():
            sink.flush()


__all__ = ["DEFAULT_INTERVAL_SEC", "MAX_CHUNK_CHARS", "AgentEventRouter", "ModelDeltaSink"]
