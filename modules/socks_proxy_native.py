"""Native SOCKS5 adapter honouring the existing SocksProxyConfig contract.

The relay transport is injected (``connector(host, port) -> socket-like``)
so the same adapter can run over a local socket in tests or over the C
beacon relay channel. Implements RFC 1928 CONNECT and RFC 1929
username/password authentication, plus the config ACLs and session ledger.
"""

from __future__ import annotations

import ipaddress
import select
import socket
import threading
from collections.abc import Callable

from modules.socks_proxy import (
    SocksAddressType,
    SocksAuthMethod,
    SocksCommand,
    SocksProxyConfig,
    SocksProxyEngine,
    SocksReply,
    SOCKS_RESERVED,
    SOCKS_VERSION,
)

Connector = Callable[[str, int], socket.socket]
_HANDSHAKE_TIMEOUT_S = 10.0
_PUMP_CHUNK = 16384


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    """Read exactly size bytes or raise ConnectionError."""
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError("short read")
        data += chunk
    return data


def _reply(code: SocksReply, host: str = "0.0.0.0", port: int = 0) -> bytes:
    """Encode a SOCKS5 reply with an IPv4 bound address."""
    fixed = bytes([SOCKS_VERSION, int(code), SOCKS_RESERVED, int(SocksAddressType.IPV4)])
    return fixed + socket.inet_aton(host) + port.to_bytes(2, "big")


def _read_address(sock: socket.socket) -> tuple[str, int]:
    """Read ATYP + destination + port from a CONNECT request."""
    atyp = _recv_exact(sock, 1)[0]
    if atyp == int(SocksAddressType.IPV4):
        host = socket.inet_ntoa(_recv_exact(sock, 4))
    elif atyp == int(SocksAddressType.IPV6):
        host = socket.inet_ntop(socket.AF_INET6, _recv_exact(sock, 16))
    elif atyp == int(SocksAddressType.DOMAIN):
        length = _recv_exact(sock, 1)[0]
        host = _recv_exact(sock, length).decode("idna", errors="strict")
    else:
        raise ValueError("unsupported address type")
    port = int.from_bytes(_recv_exact(sock, 2), "big")
    return host, port


class Socks5NativeServer:
    """Threaded local SOCKS5 server with injected relay connector."""

    def __init__(
        self,
        config: SocksProxyConfig | None = None,
        connector: Connector | None = None,
        engine: SocksProxyEngine | None = None,
    ) -> None:
        """Bind config, connector and optional shared session engine."""
        self.config = config or SocksProxyConfig()
        self.connector = connector or self._direct_connector
        self.engine = engine or SocksProxyEngine(self.config)
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._running = threading.Event()
        self._clients: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._counter = 0

    @staticmethod
    def _direct_connector(host: str, port: int) -> socket.socket:
        """Open a direct TCP connection for local tests or direct relays."""
        return socket.create_connection((host, port), timeout=_HANDSHAKE_TIMEOUT_S)

    @property
    def port(self) -> int:
        """Return the bound listener port."""
        return int(self._listener.getsockname()[1]) if self._listener else int(self.config.bind_port)

    def start(self) -> int:
        """Bind and start serving; returns the actual port."""
        errors = self.engine.validate(self.config)
        if errors:
            raise ValueError("; ".join(errors))
        family = socket.AF_INET6 if ":" in self.config.bind_address else socket.AF_INET
        listener = socket.socket(family, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.config.bind_address, self.config.bind_port))
        listener.listen(max(8, self.config.max_connections))
        listener.settimeout(0.2)
        self._listener = listener
        self._running.set()
        self._thread = threading.Thread(target=self._accept_loop, name="socks5-native", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        """Stop accepting and close active clients."""
        self._running.clear()
        if self._thread:
            self._thread.join(timeout=2.0)
        if self._listener:
            try:
                self._listener.close()
            except OSError:
                pass
        with self._lock:
            for client in list(self._clients):
                try:
                    client.close()
                except OSError:
                    pass
            self._clients.clear()

    def _accept_loop(self) -> None:
        while self._running.is_set() and self._listener is not None:
            try:
                client, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self._clients.add(client)
            threading.Thread(target=self._handle_client, args=(client,), daemon=True).start()

    def _handle_client(self, client: socket.socket) -> None:
        remote: socket.socket | None = None
        session_id = ""
        try:
            client.settimeout(_HANDSHAKE_TIMEOUT_S)
            if not self._negotiate_auth(client):
                return
            header = _recv_exact(client, 3)
            if header[0] != SOCKS_VERSION or header[1] != int(SocksCommand.CONNECT):
                client.sendall(_reply(SocksReply.COMMAND_NOT_SUPPORTED))
                return
            host, port = _read_address(client)
            verdict = self.authorize_target(host, port)
            if verdict is not None:
                client.sendall(_reply(verdict))
                return
            remote = self.connector(host, port)
            remote.settimeout(None)
            client.settimeout(None)
            with self._lock:
                self._counter += 1
                session_id = f"socks-{self._counter}"
            bind_host, bind_port = remote.getsockname()[:2]
            self.engine.create_session(session_id, host, port, "native")
            client.sendall(_reply(SocksReply.SUCCEEDED, bind_host, int(bind_port)))
            self._pump(client, remote, session_id)
        except (OSError, ValueError, ConnectionError):
            try:
                client.sendall(_reply(SocksReply.GENERAL_FAILURE))
            except OSError:
                pass
        finally:
            if session_id:
                self.engine.remove_session(session_id)
            for sock in (remote, client):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            self._clients.discard(client)

    def _negotiate_auth(self, client: socket.socket) -> bool:
        greeting = _recv_exact(client, 2)
        if greeting[0] != SOCKS_VERSION:
            return False
        methods = _recv_exact(client, greeting[1])
        allowed = {int(method) for method in self.config.auth_methods}
        if int(SocksAuthMethod.NO_AUTH) in allowed and int(SocksAuthMethod.NO_AUTH) in methods:
            client.sendall(bytes([SOCKS_VERSION, int(SocksAuthMethod.NO_AUTH)]))
            return True
        if int(SocksAuthMethod.USERNAME_PASSWORD) in allowed and int(SocksAuthMethod.USERNAME_PASSWORD) in methods:
            client.sendall(bytes([SOCKS_VERSION, int(SocksAuthMethod.USERNAME_PASSWORD)]))
            return self._check_userpass(client)
        client.sendall(bytes([SOCKS_VERSION, int(SocksAuthMethod.NO_ACCEPTABLE)]))
        return False

    def _check_userpass(self, client: socket.socket) -> bool:
        version = _recv_exact(client, 1)[0]
        user = _recv_exact(client, _recv_exact(client, 1)[0]).decode("utf-8", errors="replace")
        password = _recv_exact(client, _recv_exact(client, 1)[0]).decode("utf-8", errors="replace")
        ok = version == 1 and user == self.config.username and password == self.config.password
        client.sendall(bytes([1, 0 if ok else 1]))
        return ok

    def authorize_target(self, host: str, port: int) -> SocksReply | None:
        """Apply port/range ACLs; return error reply or None when allowed."""
        if not (1 <= port <= 65535):
            return SocksReply.GENERAL_FAILURE
        if self.config.allowed_ports and port not in self.config.allowed_ports:
            return SocksReply.CONNECTION_NOT_ALLOWED
        if port in self.config.denied_ports:
            return SocksReply.CONNECTION_NOT_ALLOWED
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            try:
                resolved = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                addresses = [ipaddress.ip_address(item[4][0]) for item in resolved]
            except OSError:
                return SocksReply.HOST_UNREACHABLE
        for address in addresses:
            if address.is_loopback and not self.config.allow_localhost:
                return SocksReply.CONNECTION_NOT_ALLOWED
            if address.is_private and not address.is_loopback and not self.config.allow_private_ranges:
                return SocksReply.CONNECTION_NOT_ALLOWED
        return None

    def _pump(self, client: socket.socket, remote: socket.socket, session_id: str) -> None:
        sockets = [client, remote]
        while self._running.is_set():
            try:
                readable, _, _ = select.select(sockets, [], [], 0.2)
            except (OSError, ValueError):
                break
            if not readable:
                continue
            for source in readable:
                target = remote if source is client else client
                try:
                    data = source.recv(_PUMP_CHUNK)
                except OSError:
                    return
                if not data:
                    return
                try:
                    target.sendall(data)
                except OSError:
                    return
                if source is client:
                    self.engine.add_bytes(session_id, sent=len(data))
                else:
                    self.engine.add_bytes(session_id, received=len(data))


__all__ = ["Socks5NativeServer", "Connector"]
