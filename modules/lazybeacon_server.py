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
    SERVER_IDENTITY_FILENAME,
    HandshakeSessions,
    ProtocolError,
    ReplayWindow,
    ServerIdentity,
    SessionKeys,
    open_frame,
    parse_ratchet_header,
    ratchet_for_session,
    ratchet_header,
    seal_frame,
)


class ProtocolServerState:
    """In-memory session store for LazyBeacon/2 beacons."""

    def __init__(self, *, ttl_sec: float = 3600.0, max_entries: int = 4096) -> None:
        self.sessions = HandshakeSessions(ttl_sec=ttl_sec, max_entries=max_entries)
        self._lock = threading.RLock()
        self._out_counters: dict[str, int] = {}
        self._replays: dict[str, dict[int, ReplayWindow]] = {}
        self._clients: dict[str, str] = {}
        self._ratchets: dict[str, Any] = {}

    def _forget_locked(self, session_id: str) -> None:
        session_id = str(session_id)
        ratchet = self._ratchets.pop(session_id, None)
        if ratchet is not None:
            try:
                ratchet.close()
            except Exception:
                pass
        self._out_counters.pop(session_id, None)
        self._replays.pop(session_id, None)
        self._clients.pop(session_id, None)

    def _live_keys(self, session_id: str) -> SessionKeys | None:
        keys = self.sessions.get(session_id)
        if keys is None:
            with self._lock:
                self._forget_locked(session_id)
        return keys

    def create_session(self, keys: SessionKeys, client_id: str = "") -> str:
        """Store one handshake session and its responder ratchet."""
        session_id = self.sessions.create(keys)
        ratchet = ratchet_for_session(keys, role="responder")
        with self._lock:
            for stale_id in list(self._ratchets):
                if self.sessions.get(stale_id) is None:
                    self._forget_locked(stale_id)
            self._out_counters[session_id] = 1
            self._replays[session_id] = {}
            self._clients[session_id] = str(client_id or "")
            self._ratchets[session_id] = ratchet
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
        return self._live_keys(session_id)

    def next_counter(self, session_id: str) -> int:
        """Allocate the next server-to-beacon frame counter (legacy helper)."""
        with self._lock:
            value = int(self._out_counters.get(session_id, 0)) + 1
            self._out_counters[session_id] = value
            return value

    def seal_to_beacon(self, session_id: str, plaintext: bytes, aad: bytes = b"") -> bytes:
        """Seal a ratcheted C2-to-beacon frame for one session."""
        self._live_keys(session_id)
        with self._lock:
            ratchet = self._ratchets.get(session_id)
            if ratchet is None:
                raise ProtocolError("unknown or expired beacon session")
            epoch, counter = ratchet.send_coordinates()
            header = ratchet_header(DIRECTION_C2_TO_BEACON, epoch, counter)
            try:
                _, _, blob = ratchet.seal(plaintext, aad=header + bytes(aad))
            except ValueError as exc:
                raise ProtocolError(str(exc)) from exc
            return header + blob

    def open_from_beacon(self, session_id: str, frame: bytes, aad: bytes = b"") -> bytes:
        """Authenticate and decrypt one ratcheted beacon-to-C2 frame."""
        self._live_keys(session_id)
        header, direction, epoch, counter, blob = parse_ratchet_header(frame)
        if direction != DIRECTION_BEACON_TO_C2:
            raise ProtocolError("ratchet frame direction mismatch")
        with self._lock:
            ratchet = self._ratchets.get(session_id)
            if ratchet is None:
                raise ProtocolError("unknown or expired beacon session")
            epoch_replays = self._replays.setdefault(session_id, {})
            replay = epoch_replays.get(epoch)
            if replay is None:
                replay = ReplayWindow()
                epoch_replays[epoch] = replay
            if not replay.accepts(counter):
                raise ProtocolError("replayed or expired frame counter")
            try:
                plaintext = ratchet.open(epoch, counter, blob, aad=header + bytes(aad))
            except ValueError as exc:
                raise ProtocolError(str(exc)) from exc
            replay.remember(counter)
            return plaintext

    def drop(self, session_id: str) -> None:
        """Forget one session and zeroize its keys, ratchet and counters."""
        self.sessions.drop(session_id)
        with self._lock:
            self._forget_locked(session_id)


def state_from_config(app_config: Any) -> ProtocolServerState:
    """Return (creating if absent) the app-scoped protocol state."""
    state = app_config.get("LAZYOWN_PROTOCOL_SESSIONS")
    if not isinstance(state, ProtocolServerState):
        state = ProtocolServerState()
        app_config["LAZYOWN_PROTOCOL_SESSIONS"] = state
    return state


def server_identity_for_config(app_config: Any, *, rotate: bool = False) -> ServerIdentity:
    """Load or create the persistent server X25519 identity (mode 0600)."""
    raw_path = str(app_config.get("BEACON_SERVER_IDENTITY_PATH", "") or "").strip()
    if raw_path:
        path = Path(raw_path)
    else:
        path = _sessions_dir(app_config) / SERVER_IDENTITY_FILENAME
    return ServerIdentity.load_or_create(path, rotate=rotate)


def server_public_key_hex(app_config: Any) -> str:
    """Return the pinned server public key hex for beacon build configuration."""
    return server_identity_for_config(app_config).public_hex()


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
    "server_identity_for_config",
    "server_public_key_hex",
    "state_from_config",
]
