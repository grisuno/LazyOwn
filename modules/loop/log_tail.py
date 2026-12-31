"""Bounded in-memory application log ring with redaction and cursor paging."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from typing import Any

MAX_LINES = 3000
_RING: deque[dict[str, Any]] = deque(maxlen=MAX_LINES)
_LOCK = threading.Lock()
_SEQ = 0
_INSTALLED = False
_SECRET_RE = re.compile(r"(?i)((?:token|secret|password|passwd|api[_-]?key|authorization)\s*[=:]\s*)([^\s,;]+)")


def _redact(text: str) -> str:
    return _SECRET_RE.sub(r"\1[REDACTED]", str(text or ""))


def record(level: str, logger_name: str, message: str) -> dict[str, Any]:
    """Append one log event to the bounded ring."""
    global _SEQ
    with _LOCK:
        _SEQ += 1
        item = {
            "seq": _SEQ,
            "ts": time.time(),
            "level": str(level or "info").upper()[:12],
            "logger": str(logger_name or "")[:120],
            "message": _redact(message)[:4000],
        }
        _RING.append(item)
        return dict(item)


class _RingHandler(logging.Handler):
    def emit(self, log_record: logging.LogRecord) -> None:
        try:
            record(str(log_record.levelname), str(log_record.name), self.format(log_record))
        except Exception:
            return


def install() -> bool:
    """Attach the ring handler to the root logger once."""
    global _INSTALLED
    root = logging.getLogger()
    if not any(isinstance(handler, _RingHandler) for handler in root.handlers):
        handler = _RingHandler()
        handler.setLevel(logging.NOTSET)
        root.addHandler(handler)
    _INSTALLED = True
    return True


def history(
    limit: int = 200,
    *,
    level: str = "",
    query: str = "",
    cursor: int = 0,
) -> dict[str, Any]:
    """Return bounded log history, optionally after a sequence cursor."""
    wanted_level = str(level or "").strip().upper()
    needle = str(query or "").strip().lower()
    with _LOCK:
        rows = list(_RING)
    if cursor:
        rows = [row for row in rows if int(row.get("seq", 0)) > int(cursor)]
    if wanted_level:
        if wanted_level in ("WARN", "WARNING"):
            rows = [row for row in rows if str(row.get("level", "")) in ("WARNING", "WARN")]
        else:
            rows = [row for row in rows if str(row.get("level", "")) == wanted_level]
    if needle:
        rows = [
            row
            for row in rows
            if needle in str(row.get("message", "")).lower() or needle in str(row.get("logger", "")).lower()
        ]
    limit = max(1, min(MAX_LINES, int(limit or 200)))
    shown = rows[-limit:] if not cursor else rows[:limit]
    return {
        "items": shown,
        "count": len(shown),
        "last_seq": int(shown[-1]["seq"]) if shown else int(rows[-1]["seq"]) if rows else int(cursor or 0),
        "installed": _INSTALLED,
    }


def stats() -> dict[str, Any]:
    """Return ring size and sequence counters."""
    with _LOCK:
        rows = list(_RING)
    return {
        "lines": len(rows),
        "max_lines": MAX_LINES,
        "last_seq": int(rows[-1]["seq"]) if rows else 0,
        "installed": _INSTALLED,
    }


__all__ = ["MAX_LINES", "history", "install", "record", "stats"]
