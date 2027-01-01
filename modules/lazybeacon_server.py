"""Server-side LazyBeacon/2 transport session and framing helpers.

Binds hybrid post-quantum handshake sessions to beacons, tracks replay
windows and monotonic outbound counters, and maps sealed poll/report frames
onto the existing on-disk beacon queue and history store. The Flask
blueprint stays thin; all protocol state lives here.
"""

from __future__ import annotations

import base64
import json
import threading
from pathlib import Path
from typing import Any

from core.paths import realpath_within_base
from modules.beacon_protocol import (
    DIRECTION_BEACON_TO_C2,
    DIRECTION_C2_TO_BEACON,
    HandshakeSessions,
    ProtocolError,
    ReplayWindow,
    SessionKeys,
    open_frame,
    seal_frame,
)


class ProtocolServerState:
    """In-memory session store for LazyBeacon/2 beacons."""

    def __init__(self, *, ttl_sec: float = 3600.0, max_entries: int = 4096) -> None:
        self.sessions = HandshakeSessions(ttl_sec=ttl_sec, max_entries=max_entries)
        self._lock = threading.Lock()
        self._out_counters: dict[str, int] = {}
        self._replays: dict[str, ReplayWindow] = {}
        self._clients: dict[str, str] = {}

    def create_session(self, keys: SessionKeys, client_id: str = "") -> str:
        """Store one handshake session and return its opaque id."""
        session_id = self.sessions.create(keys)
        with self._lock:
            self._out_counters[session_id] = 1
            self._replays[session_id] = ReplayWindow()
            self._clients[session_id] = str(client_id or "")
        return session_id

    def client_for(self, session_id: str) -> str:
        """Return the client id bound to one session (empty when unbound)."""
        with self._lock:
            return self._clients.get(session_id, "")

    def bind_client(self, session_id: str, client_id: str) -> bool:
        """Bind a session to a client id, refusing cross-client reuse."""
        clean = str(client_id or "").strip()
        if not clean:
            return False
        with self._lock:
            existing = self._clients.get(session_id, "")
            if existing and existing != clean:
                return False
            self._clients[session_id] = clean
            return True

    def keys_for(self, session_id: str) -> SessionKeys | None:
        """Return live keys for a session id or None."""
        return self.sessions.get(session_id)

    def next_counter(self, session_id: str) -> int:
        """Allocate the next server-to-beacon frame counter."""
        with self._lock:
            value = int(self._out_counters.get(session_id, 0)) + 1
            self._out_counters[session_id] = value
            return value

    def seal_to_beacon(self, session_id: str, plaintext: bytes) -> bytes:
        """Seal a C2-to-beacon frame for one session."""
        keys = self.sessions.get(session_id)
        if keys is None:
            raise ProtocolError("unknown or expired beacon session")
        counter = self.next_counter(session_id)
        return seal_frame(keys, DIRECTION_C2_TO_BEACON, counter, plaintext)

    def open_from_beacon(self, session_id: str, frame: bytes, aad: bytes = b"") -> bytes:
        """Authenticate and decrypt one beacon-to-C2 frame."""
        keys = self.sessions.get(session_id)
        if keys is None:
            raise ProtocolError("unknown or expired beacon session")
        with self._lock:
            replay = self._replays.get(session_id)
            if replay is None:
                replay = ReplayWindow()
                self._replays[session_id] = replay
            return open_frame(keys, DIRECTION_BEACON_TO_C2, frame, aad=aad, replay=replay)

    def drop(self, session_id: str) -> None:
        """Forget one session and its counters/replay state."""
        self.sessions.drop(session_id)
        with self._lock:
            self._out_counters.pop(session_id, None)
            self._replays.pop(session_id, None)
            self._clients.pop(session_id, None)


def state_from_config(app_config: Any) -> ProtocolServerState:
    """Return (creating if absent) the app-scoped protocol state."""
    state = app_config.get("LAZYOWN_PROTOCOL_SESSIONS")
    if not isinstance(state, ProtocolServerState):
        state = ProtocolServerState()
        app_config["LAZYOWN_PROTOCOL_SESSIONS"] = state
    return state


def _sessions_dir(app_config: Any) -> Path:
    """Resolve the sessions directory for the active app."""
    raw = app_config.get("ALLOWED_DIRECTORY") or app_config.get("SESSIONS_DIR") or "sessions"
    return Path(str(raw))


def _safe_client(client_id: str) -> str:
    from modules.security_sanitizers import sanitize_client_id

    return sanitize_client_id(client_id)


def _client_file(app_config: Any, client_id: str, filename: str) -> Path:
    """Resolve one per-client file strictly inside the sessions directory.

    Args:
        app_config: Active application configuration mapping.
        client_id: Beacon-supplied client identifier.
        filename: File name template with a ``{safe}`` placeholder for the
            sanitised client id.

    Returns:
        Absolute path contained by the sessions directory.

    Raises:
        ValueError: When the client id is empty after sanitisation.
        SecurityViolation: When the resolved path escapes the sessions
            directory.
    """
    safe = _safe_client(client_id)
    if not safe:
        raise ValueError("invalid client id")
    root = _sessions_dir(app_config).resolve()
    # codeql[py/path-injection] realpath_within_base enforces containment under sessions_dir
    return Path(realpath_within_base(str(root), filename.format(safe=safe)))


def _queue_path(app_config: Any, client_id: str) -> tuple[Path, str, Path]:
    safe = _safe_client(client_id)
    path = _client_file(app_config, client_id, "cmd_{safe}.json")
    return _sessions_dir(app_config).resolve(), safe, path


def _read_queue(path: Path) -> list[str]:
    try:
        # codeql[py/path-injection] _queue_path resolves strictly inside sessions_dir
        data = json.loads(path.read_text(encoding="utf-8") or "[]")
    except (OSError, ValueError):
        return []
    return [str(item) for item in data] if isinstance(data, list) else []


def peek_command(app_config: Any, client_id: str) -> str:
    """Return the queue head for one client without popping it."""
    try:
        _, _, path = _queue_path(app_config, client_id)
        queue = _read_queue(path)
    except (OSError, ValueError):
        return ""
    return queue[0] if queue else ""


def _ack_command(app_config: Any, client_id: str, command: str) -> bool:
    try:
        _, _, path = _queue_path(app_config, client_id)
        from core.atomic_store import file_lock, write_text_atomic

        # codeql[py/path-injection] _queue_path resolves strictly inside sessions_dir
        with file_lock(path):
            from core.queue_ack import ack_index

            queue = _read_queue(path)
            index = ack_index(queue, command)
            if index < 0:
                return False
            queue.pop(index)
            # codeql[py/path-injection] _queue_path resolves strictly inside sessions_dir
            write_text_atomic(path, json.dumps(queue))
            return True
    except (OSError, ValueError):
        return False


def _append_history(app_config: Any, client_id: str, record: dict[str, Any]) -> bool:
    """Append one decoded report to the shared JSONL history."""
    try:
        path = _client_file(app_config, client_id, "{safe}.records.jsonl")
        from core.atomic_store import file_lock

        path.parent.mkdir(parents=True, exist_ok=True)
        # codeql[py/path-injection] _client_file resolves strictly inside sessions_dir
        with file_lock(path):
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                handle.flush()
        return True
    except Exception:
        return False


def accept_report(app_config: Any, client_id: str, payload: dict[str, Any]) -> bool:
    """Record one authenticated report and acknowledge its command."""
    safe = _safe_client(client_id)
    if not safe or not isinstance(payload, dict):
        return False
    record = dict(payload)
    record["client_id"] = safe
    if not record.get("timestamp"):
        from datetime import datetime, timezone

        record["timestamp"] = datetime.now(timezone.utc).isoformat()
    command = str(record.get("command", "") or "")
    _ack_command(app_config, safe, command)
    ok = _append_history(app_config, safe, record)
    try:
        results = app_config.get("LAZYOWN_BEACON_RESULTS")
        if isinstance(results, dict):
            results[safe] = record
    except Exception:
        pass
    return ok


def encode_handshake_response(reply: bytes, session_id: str) -> dict[str, Any]:
    """Build the JSON handshake response with reply text and base64."""
    return {
        "protocol": "lazybeacon/2",
        "session_id": session_id,
        "reply": reply.decode("utf-8", errors="replace"),
        "reply_b64": base64.b64encode(reply).decode("ascii"),
    }


__all__ = [
    "ProtocolServerState",
    "accept_report",
    "encode_handshake_response",
    "peek_command",
    "state_from_config",
]
