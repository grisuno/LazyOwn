"""Loopback TCP forwarder for lab C2 reachability.

The C2 binds one specific interface (``c2_bind_address``). A lab VM on a
different host-only network may reach the host through another interface
(for example 192.168.122.1 on libvirt virbr0 while the C2 listens on
192.168.56.1 for the AD lab). This module starts a tiny transparent TCP
forwarder on the reachable host interface so beacons and operator API
calls keep using the same port/TLS endpoint without restarting the C2.
"""

from __future__ import annotations

import socket
import socketserver
import threading
from dataclasses import dataclass

_FORWARDERS: dict[tuple[str, int], TcpForwarder] = {}
_LOCK = threading.RLock()
BUFFER_SIZE = 65536
CONNECT_TIMEOUT_S = 5.0


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        upstream_host, upstream_port = self.server.forward_target  # type: ignore[attr-defined]
        try:
            upstream = socket.create_connection((upstream_host, int(upstream_port)), timeout=CONNECT_TIMEOUT_S)
        except OSError:
            return
        client = self.request
        try:
            client.settimeout(None)
            upstream.settimeout(None)
            threads = [
                threading.Thread(target=self._pipe, args=(client, upstream), daemon=True),
                threading.Thread(target=self._pipe, args=(upstream, client), daemon=True),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            for sock in (client, upstream):
                try:
                    sock.close()
                except OSError:
                    pass

    @staticmethod
    def _pipe(src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                data = src.recv(BUFFER_SIZE)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@dataclass
class TcpForwarder:
    """One running local TCP port forwarder."""

    local_host: str
    local_port: int
    upstream_host: str
    upstream_port: int
    _server: _Server
    _thread: threading.Thread

    def stop(self) -> None:
        """Stop the server and close the listening socket."""
        try:
            self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=0.5):
            return True
    except OSError:
        return False


def ensure_forwarder(local_host: str, local_port: int, upstream_host: str, upstream_port: int) -> TcpForwarder | None:
    """Ensure a TCP forwarder listens on ``local_host:local_port``.

    Args:
        local_host: Reachable host interface the guest can route to.
        local_port: Local port to bind.
        upstream_host: Existing C2 bind address.
        upstream_port: Existing C2 port.

    Returns:
        The forwarder handle, or ``None`` when the port is already serving
        an equivalent endpoint or cannot be bound.
    """
    if not local_host or local_port <= 0 or upstream_port <= 0:
        return None
    if local_host == upstream_host and local_port == upstream_port:
        return None
    key = (local_host, int(local_port))
    with _LOCK:
        existing = _FORWARDERS.get(key)
        if existing is not None:
            return existing
        if _port_open(local_host, local_port):
            return None
        try:
            server = _Server((local_host, int(local_port)), _Handler)
        except OSError:
            return None
        server.forward_target = (upstream_host, int(upstream_port))  # type: ignore[attr-defined]
        thread = threading.Thread(
            target=server.serve_forever,
            daemon=True,
            name=f"c2-relay-{local_host}:{local_port}",
        )
        thread.start()
        forwarder = TcpForwarder(
            local_host=local_host,
            local_port=int(local_port),
            upstream_host=upstream_host,
            upstream_port=int(upstream_port),
            _server=server,
            _thread=thread,
        )
        _FORWARDERS[key] = forwarder
        return forwarder


def stop_all() -> None:
    """Stop every forwarder started in this process."""
    with _LOCK:
        for forwarder in list(_FORWARDERS.values()):
            forwarder.stop()
        _FORWARDERS.clear()


__all__ = ["TcpForwarder", "ensure_forwarder", "stop_all"]
