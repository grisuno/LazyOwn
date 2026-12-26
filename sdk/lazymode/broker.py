"""Unix-socket command broker for the isolated code-mode subprocess.

The sandboxed child has no usable network (netns or seccomp), but it still
needs the facade's ``lazy.sh``/``lazy.recon`` helpers. Those calls travel as
one JSON request per AF_UNIX connection to the trusted parent process, which
re-applies the operator scope guard and executes the command on the host
side with the normal command runner.
"""

from __future__ import annotations

import json
import os
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

MAX_REQUEST_BYTES = 64 * 1024
MAX_COMMAND_CHARS = 8192
DEFAULT_REQUEST_TIMEOUT = 300.0
_BACKLOG = 8


class BrokerServer:
    """Threaded AF_UNIX JSON-line broker bound to one socket path."""

    def __init__(self, socket_path: str | Path, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Bind the broker to a socket path and request handler.

        Args:
            socket_path: Filesystem path for the AF_UNIX listener.
            handler: Callable receiving one parsed request mapping and
                returning a response mapping.
        """
        self.socket_path = Path(socket_path)
        self._handler = handler
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def start(self) -> None:
        """Start listening in a daemon thread and restrict socket permissions."""
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.socket_path))
        try:
            os.chmod(self.socket_path, 0o600)
        except OSError:
            pass
        sock.listen(_BACKLOG)
        sock.settimeout(0.2)
        self._sock = sock
        self._stop.clear()
        thread = threading.Thread(target=self._accept_loop, name="lazymode-broker", daemon=True)
        self._thread = thread
        thread.start()

    def _accept_loop(self) -> None:
        """Accept connections until stopped."""
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                conn, _addr = sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            worker = threading.Thread(target=self._serve_connection, args=(conn,), daemon=True)
            worker.start()

    def _serve_connection(self, conn: socket.socket) -> None:
        """Read one request, dispatch it and write one response line."""
        try:
            conn.settimeout(DEFAULT_REQUEST_TIMEOUT)
            chunks: list[bytes] = []
            total = 0
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                chunks.append(data)
                total += len(data)
                if b"\n" in data or total >= MAX_REQUEST_BYTES:
                    break
            raw = b"".join(chunks)[:MAX_REQUEST_BYTES]
            try:
                request = json.loads(raw.decode("utf-8", "replace").strip() or "{}")
            except ValueError:
                response: dict[str, Any] = {"ok": False, "error": "invalid broker request JSON"}
            else:
                if isinstance(request, dict):
                    try:
                        response = self._handler(request)
                    except Exception as exc:
                        response = {"ok": False, "error": f"broker handler error: {str(exc)[:300]}"}
                else:
                    response = {"ok": False, "error": "broker request must be an object"}
            payload = (json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8")
            conn.sendall(payload)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def stop(self) -> None:
        """Stop accepting, close the listener and unlink the socket."""
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None:
            try:
                thread.join(timeout=2.0)
            except Exception:
                thread = None
        try:
            self.socket_path.unlink(missing_ok=True)
        except OSError:
            self.socket_path = self.socket_path


def broker_request(
    socket_path: str | Path,
    request: dict[str, Any],
    *,
    timeout: float = DEFAULT_REQUEST_TIMEOUT,
) -> dict[str, Any]:
    """Send one JSON request to the broker and return its response mapping."""
    payload = (json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(max(1.0, float(timeout or DEFAULT_REQUEST_TIMEOUT)))
    try:
        sock.connect(str(socket_path))
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
        raw = b"".join(chunks).decode("utf-8", "replace").strip()
        parsed = json.loads(raw or "{}")
        if not isinstance(parsed, dict):
            return {"ok": False, "error": "broker returned a non-object response"}
        return parsed
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"broker request failed: {str(exc)[:300]}"}
    finally:
        try:
            sock.close()
        except OSError:
            pass


def make_broker_runner(socket_path: str | Path) -> Callable[[str, float | None], str]:
    """Return a command runner that forwards commands through the broker.

    Args:
        socket_path: AF_UNIX broker socket path exported by the parent.

    Returns:
        Callable ``(command, timeout=None) -> str`` matching the facade
        command-runner contract; raises RuntimeError on broker errors.
    """

    def _run(command: str, timeout: float | None = None) -> str:
        result = broker_request(
            socket_path,
            {"op": "run", "command": str(command or ""), "timeout": timeout},
            timeout=float(timeout or DEFAULT_REQUEST_TIMEOUT) + 5.0,
        )
        if not result.get("ok"):
            raise RuntimeError(str(result.get("error", "") or "broker command denied"))
        return str(result.get("output", "") or "")

    return _run


def make_broker_handler(
    scope_check: Callable[[str, str], None],
    run_command: Callable[[str, float | None], str],
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Build the parent-side broker handler over a scope check and runner.

    Args:
        scope_check: Scope callback raising on denied commands/targets.
        run_command: Host-side command runner outside the sandbox.

    Returns:
        Callable accepting one request mapping and returning a response.
    """

    def _handle(request: dict[str, Any]) -> dict[str, Any]:
        op = str(request.get("op", "") or "")
        if op != "run":
            return {"ok": False, "error": f"unsupported broker operation: {op[:40]}"}
        command = str(request.get("command", "") or "")
        if not command.strip():
            return {"ok": False, "error": "empty broker command"}
        if len(command) > MAX_COMMAND_CHARS:
            return {"ok": False, "error": "broker command exceeds length cap"}
        target = str(request.get("target", "") or "")
        try:
            scope_check(command, target)
        except Exception as exc:
            return {"ok": False, "error": f"scope blocked: {str(exc)[:300]}"}
        raw_timeout = request.get("timeout")
        try:
            timeout = float(raw_timeout) if raw_timeout is not None else None
        except (TypeError, ValueError):
            timeout = None
        if timeout is not None:
            timeout = max(0.1, min(timeout, DEFAULT_REQUEST_TIMEOUT))
        try:
            output = run_command(command, timeout)
        except Exception as exc:
            return {"ok": False, "error": f"command failed: {str(exc)[:400]}"}
        return {"ok": True, "output": str(output or ""), "error": ""}

    return _handle


__all__ = [
    "MAX_COMMAND_CHARS",
    "MAX_REQUEST_BYTES",
    "BrokerServer",
    "broker_request",
    "make_broker_handler",
    "make_broker_runner",
]
