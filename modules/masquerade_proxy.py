"""Machine-wide masquerade proxy: sinkhole and reverse proxy.

Extends the fake-stack shield beyond the C2 web surface to the whole
operator endpoint: any configured port answers with the masquerade
profile presentation (header order, ``Server``/``X-Powered-By``, error
bodies, TLS cipher preferences), optionally delayed by a tarpit, while
connections from the operator allowlist are spliced to a configured
backend service. Protocol probes from nmap-like scanners receive
realistic-but-fake answers, so version detection burns time and the
resulting banner-to-CVE shortcut points at a stack that does not exist.

Configuration lives in :func:`modules.orchestrator_config.masquerade_config`
(``proxy`` sub-mapping). Presentation comes from
:mod:`core.masquerade_profiles` — the same catalogue the C2 app uses.
"""

from __future__ import annotations

import ipaddress
import re
import select
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Any

from core.console import print_error, print_msg
from core.masquerade_profiles import (
    MasqueradeProfile,
    render_raw_response,
    resolve_profile,
    server_ssl_context,
)
from modules.deception_alerts import emit_alert
from modules.listener_manager import (
    _LOOPBACK_BIND_ADDRESS,
    _probe_listener_bind,
    _resolve_listener_bind_address,
)

_BACKLOG = 128
_HEAD_CAP_BYTES = 65536
_SPLICE_IDLE_SEC = 120.0
_SPLICE_CHUNK = 65536
_WILDCARD_BIND_LITERALS = frozenset({"", "0.0.0.0", "::"})  # nosec B104 - the wildcard literals are REJECTED, never bound
_MAX_CONCURRENT_CONNECTIONS = 32
_HTTP_LINE_RE = re.compile(rb"^[A-Za-z]{1,16} \S+ HTTP/[0-9][0-9.]*\r?\n")
_REPO_ROOT = Path(__file__).resolve().parent.parent
CERT_PATH = _REPO_ROOT / "cert.pem"
KEY_PATH = _REPO_ROOT / "key.pem"
HITS_PATH = _REPO_ROOT / "sessions" / "masquerade_hits.jsonl"
_MAX_HITS_LEDGER_BYTES = 5_000_000
_CONNECTION_SLOTS = threading.BoundedSemaphore(_MAX_CONCURRENT_CONNECTIONS)


def _load_payload() -> dict[str, Any]:
    """Load the live payload mapping (empty on failure)."""
    try:
        from core.config import load_payload

        return dict(load_payload() or {})
    except Exception:
        return {}


def _normalize_peer(peer: str) -> str:
    """Normalize one peer address for allowlist matching.

    IPv4-mapped IPv6 addresses (``::ffff:127.0.0.1``) collapse to their
    IPv4 form so a dual-stack bind never sends the operator to the
    decoy.

    Args:
        peer: Raw client IP string.

    Returns:
        The normalized literal (input unchanged when unparseable).
    """
    try:
        address = ipaddress.ip_address(str(peer))
    except ValueError:
        return str(peer)
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        return str(mapped)
    return str(address)


def _peer_allowed(peer: str, networks: list[ipaddress._BaseNetwork], literals: frozenset[str]) -> bool:
    """Match one peer against literals and CIDR networks.

    The peer is normalized in place (IPv4-mapped IPv6 collapses), so
    callers cannot accidentally bypass the allowlist with a mapped
    address.

    Args:
        peer: Raw or normalized peer IP.
        networks: Parsed allowlist networks.
        literals: Exact-match set (normalized literals).

    Returns:
        True when the peer belongs to the operator set.
    """
    peer = _normalize_peer(peer)
    if peer in literals:
        return True
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(address in network for network in networks)


def _allowed_peers(config: dict[str, Any], lhost: str) -> frozenset[str]:
    """Return the operator IP literal set served by real backends.

    Args:
        config: Resolved masquerade ``proxy`` sub-mapping.
        lhost: Payload lhost (attacker IP), always allowed.

    Returns:
        A frozenset of normalized IPv4/IPv6 literals (CIDR entries live
        in :func:`_allowed_networks`); malformed entries are dropped
        instead of raising.
    """
    peers: set[str] = {
        _normalize_peer(str(lhost or "")),
        _LOOPBACK_BIND_ADDRESS,
        "::1",
    }
    for entry in str(config.get("operator_allowlist", "") or "").split(","):
        candidate = entry.strip()
        if not candidate or "/" in candidate:
            continue
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            continue
        peers.add(_normalize_peer(candidate))
    return frozenset(peers - {""})


def _allowed_networks(config: dict[str, Any]) -> list[ipaddress._BaseNetwork]:
    """Parse the CIDR entries of the operator allowlist.

    Args:
        config: Resolved masquerade ``proxy`` sub-mapping.

    Returns:
        Parsed networks (host networks included); malformed entries are
        dropped silently.
    """
    networks: list[ipaddress._BaseNetwork] = []
    for entry in str(config.get("operator_allowlist", "") or "").split(","):
        candidate = entry.strip()
        if not candidate or "/" not in candidate:
            continue
        try:
            networks.append(ipaddress.ip_network(candidate, strict=False))
        except ValueError:
            continue
    return networks


class MasqueradeProxyManager:
    """Process-wide manager of sinkhole/reverse-proxy listener threads.

    Each configured port gets one accept loop; every accepted
    connection is served by a daemon worker thread that either splices
    an allowed operator to the backend or answers with the masquerade
    shell.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._servers: dict[int, socket.socket] = {}
        self._threads: dict[int, threading.Thread] = {}
        self._stop_events: dict[int, threading.Event] = {}
        self._running = False
        self._config: dict[str, Any] = {}
        self._profile: MasqueradeProfile = resolve_profile("")
        self._tls_contexts: dict[int, ssl.SSLContext] = {}
        self._started_at = 0.0

    def running(self) -> bool:
        """Return whether any masquerade listener is alive."""
        with self._lock:
            return self._running and bool(self._servers)

    def ports(self) -> tuple[int, ...]:
        """Return the ports currently served."""
        with self._lock:
            return tuple(sorted(self._servers))

    def status(self) -> dict[str, Any]:
        """Return a JSON-safe status snapshot.

        Returns:
            Mapping with running flag, active ports, profile summary,
            configured ports/backends and tarpit/read-timeout knobs.
        """
        with self._lock:
            proxy_cfg = self._config or {}
            profile = self._profile
            return {
                "running": self._running and bool(self._servers),
                "ports": sorted(self._servers),
                "started_at": self._started_at,
                "profile": profile_summary_safe(profile),
                "configured_ports": list(proxy_cfg.get("ports") or []),
                "tls_ports": list(proxy_cfg.get("tls_ports") or []),
                "backends": dict(proxy_cfg.get("backends") or {}),
                "tarpit_ms": int(proxy_cfg.get("tarpit_ms", 0) or 0),
                "read_timeout_sec": float(proxy_cfg.get("read_timeout_sec", 0.0) or 0.0),
            }

    def start(self, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """Start the proxy from the resolved masquerade config.

        Args:
            config: Optional explicit ``masquerade_config()`` mapping;
                defaults to the live orchestrator config.

        Returns:
            The status mapping after the start attempt.

        Raises:
            OSError: Propagates only from the initial bind probes;
                individual port failures are reported and skipped.
        """
        from modules.orchestrator_config import _normalize_masquerade_proxy, masquerade_config

        cfg = dict(masquerade_config())
        if config:
            for key, value in dict(config).items():
                if key == "proxy":
                    merged_proxy = dict(cfg.get("proxy") or {})
                    merged_proxy.update(dict(value or {}))
                    cfg["proxy"] = merged_proxy
                else:
                    cfg[key] = value
        proxy_cfg = _normalize_masquerade_proxy(cfg.get("proxy") or {})
        if not bool(proxy_cfg.get("enabled", False)):
            print_warn_disabled()
            return self.status()
        profile = resolve_profile(str(cfg.get("profile", "")))
        ports = [int(port) for port in proxy_cfg.get("ports") or []]
        tls_ports = [int(port) for port in proxy_cfg.get("tls_ports") or []]
        bind = self._resolve_bind(proxy_cfg)
        self.stop()
        with self._lock:
            self._profile = profile
        started: list[int] = []
        for port in ports:
            bindable, errno_value = _probe_listener_bind(bind, port)
            if not bindable:
                print_error(f"[masquerade] cannot bind {bind}:{port} (errno {errno_value}); skipping")
                continue
            try:
                server = self._make_listener(bind, port, port in tls_ports)
            except Exception as exc:
                print_error(f"[masquerade] listener {bind}:{port} failed: {exc}")
                continue
            thread = threading.Thread(
                target=self._accept_loop,
                args=(server, port),
                daemon=True,
                name=f"masquerade-{port}",
            )
            with self._lock:
                self._servers[port] = server
                self._threads[port] = thread
                self._stop_events[port] = threading.Event()
            thread.start()
            started.append(port)
        with self._lock:
            self._running = bool(started)
            self._config = proxy_cfg
            self._profile = profile
            self._started_at = time.time()
        if started:
            print_msg(
                f"[masquerade] shield active on {bind}:{','.join(str(p) for p in sorted(started))} "
                f"(profile={profile.name}, tls={','.join(str(p) for p in sorted(set(ports) & set(tls_ports)))})"
            )
        else:
            print_error("[masquerade] no port could be served; shield inactive")
        return self.status()

    def stop(self) -> dict[str, Any]:
        """Stop every listener and worker.

        Returns:
            The status mapping after shutdown.
        """
        with self._lock:
            servers = dict(self._servers)
            events = dict(self._stop_events)
            threads = list(self._threads.values())
            self._servers.clear()
            self._threads.clear()
            self._stop_events.clear()
            self._running = False
            self._tls_contexts.clear()
        for event in events.values():
            event.set()
        for port, server in servers.items():
            try:
                server.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                server.close()
            except OSError:
                pass
            print_msg(f"[masquerade] port {port} stopped")
        for thread in threads:
            thread.join(timeout=2.0)
        return self.status()

    def _resolve_bind(self, proxy_cfg: dict[str, Any]) -> str:
        """Return the specific bind literal for the proxy listeners.

        Args:
            proxy_cfg: Resolved ``proxy`` sub-mapping.

        Returns:
            A specific IPv4/IPv6 literal (configured ``bind``, payload
            lhost candidates, then loopback). Wildcard literals are
            never returned.
        """
        wanted = str(proxy_cfg.get("bind", "") or "").strip()
        if wanted and wanted not in _WILDCARD_BIND_LITERALS:
            try:
                ipaddress.ip_address(wanted)
                return wanted
            except ValueError:
                pass
        return _resolve_listener_bind_address(_load_payload())

    def _make_listener(self, bind: str, port: int, tls: bool) -> socket.socket:
        """Create one listening socket for a masquerade port.

        Args:
            bind: Specific IP literal to bind.
            port: TCP port to serve.
            tls: Whether to wrap accepted sockets in the profile TLS.

        Returns:
            The bound, listening socket.
        """
        server = socket.socket(socket.AF_INET6 if ":" in bind else socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((bind, port))
        server.listen(_BACKLOG)
        if tls:
            cert_ok = _cert_files_present()
            if not cert_ok:
                print_error("[masquerade] cert.pem/key.pem missing; TLS port served in plain text")
            else:
                context = server_ssl_context(self._profile, str(CERT_PATH), str(KEY_PATH))
                with self._lock:
                    self._tls_contexts[port] = context
        return server

    def _accept_loop(self, server: socket.socket, port: int) -> None:
        """Accept connections until the stop event or the socket dies.

        A select-based loop polls the stop flag so ``close()`` from the
        manager reliably ends the thread even while a connection never
        arrives.

        Args:
            server: The bound listening socket.
            port: Served port (lookup key for TLS/backends).
        """
        stop_event = self._stop_events.get(port)
        poller = select.poll()
        try:
            poller.register(server, select.POLLIN)
        except (OSError, ValueError):
            return
        while stop_event is None or not stop_event.is_set():
            try:
                events = poller.poll(500)
            except OSError:
                return
            if not events:
                continue
            try:
                conn, _addr = server.accept()
            except OSError:
                return
            worker = threading.Thread(
                target=self._serve_connection,
                args=(conn, port),
                daemon=True,
                name=f"masquerade-conn-{port}",
            )
            worker.start()

    def _serve_connection(self, conn: socket.socket, port: int) -> None:
        """Serve one connection: backend splice for operators, shell otherwise.

        A global connection semaphore bounds the worker pool so a flood
        of scanner connections (each potentially tarpit-delayed) can
        never exhaust the operator's threads.

        Args:
            conn: Accepted client socket.
            port: Served port.
        """
        if not _CONNECTION_SLOTS.acquire(blocking=False):
            _close_quietly(conn)
            return
        try:
            try:
                conn.settimeout(30.0)
                peer = _normalize_peer(conn.getpeername()[0])
            except OSError:
                _close_quietly(conn)
                return
            try:
                config = self._snapshot()
                backend = (config.get("backends") or {}).get(port)
                networks = _allowed_networks(config)
                peers = _allowed_peers(config, str(_load_payload().get("lhost", "")))
                if backend and _peer_allowed(peer, networks, peers):
                    self._splice_to_backend(conn, backend)
                    return
                if port in self._tls_contexts:
                    try:
                        conn = self._tls_contexts[port].wrap_socket(conn, server_side=True)
                    except (ssl.SSLError, OSError):
                        _close_quietly(conn)
                        return
                self._serve_shell(conn, config, peer=peer, port=port)
            except Exception:
                pass
        finally:
            _close_quietly(conn)
            _CONNECTION_SLOTS.release()

    def _snapshot(self) -> dict[str, Any]:
        """Return a copy of the active proxy configuration.

        Backend keys are normalized to integer ports so connection
        handlers can look them up by the numeric serving port.

        Returns:
            Configuration mapping with ``backends`` as
            ``{int_port: (host, int_port)}``.
        """
        with self._lock:
            config = dict(self._config)
            backends: dict[int, tuple[str, int]] = {}
            for key, target in (config.get("backends") or {}).items():
                try:
                    backends[int(key)] = (str(target[0]), int(target[1]))
                except (TypeError, ValueError, IndexError):
                    continue
            config["backends"] = backends
            return config

    def _splice_to_backend(self, conn: socket.socket, backend: tuple[str, int]) -> None:
        """Pump bytes bidirectionally between an operator and a backend.

        Args:
            conn: Operator socket.
            backend: ``(host, port)`` target tuple.
        """
        try:
            upstream = socket.create_connection(backend, timeout=10.0)
        except OSError as exc:
            print_error(f"[masquerade] backend {backend[0]}:{backend[1]} unreachable: {exc}")
            return
        self._pump(conn, upstream)

    def _pump(self, client: socket.socket, upstream: socket.socket) -> None:
        """Select-loop bidirectional pump until either side closes."""
        sockets = [client, upstream]
        poller = select.poll()
        by_fd = {client.fileno(): client, upstream.fileno(): upstream}
        try:
            for sock in sockets:
                poller.register(sock, select.POLLIN)
            while True:
                events = poller.poll(int(_SPLICE_IDLE_SEC * 1000))
                if not events:
                    return
                for fd, mask in events:
                    if mask & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                        return
                    sock = by_fd.get(fd)
                    if sock is None:
                        continue
                    data = sock.recv(_SPLICE_CHUNK)
                    if not data:
                        return
                    other = upstream if sock is client else client
                    other.sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            for sock in sockets:
                _close_quietly(sock)

    def _serve_shell(self, conn: socket.socket, config: dict[str, Any], peer: str = "", port: Any = 0) -> None:
        """Answer a non-operator connection with the deception stack.

        Serving order (capa 2 then capa 3 then the plain fake stack):

        1. ``decoy_api`` — fake internal API routes answer with
           plausible JSON so agents believe they found a working
           service.
        2. ``tarpit_maze`` — the endless intranet under ``/intranet``
           (and the portal root as its entry) burns crawler time and
           context.
        3. Profile 404 — the plain masqueraded stack answer.

        Non-HTTP garbage (protocol probes) gets the tarpit delay and a
        silent close. Every served shell interaction escalates through
        :mod:`modules.deception_alerts` and lands in
        ``sessions/masquerade_hits.jsonl``.

        Args:
            conn: Wrapped client socket.
            config: Proxy configuration snapshot.
            peer: Client IP for alert attribution.
        """
        timeout = float(config.get("read_timeout_sec", 5.0) or 5.0)
        tarpit_ms = int(config.get("tarpit_ms", 0) or 0)
        profile_name = self._profile.name
        decoy_api = bool((config.get("decoy_api") or {}).get("enabled", False))
        maze = bool((config.get("tarpit_maze") or {}).get("enabled", False))
        try:
            head = _recv_head(conn, timeout)
        except OSError:
            return
        if not head:
            return
        first_line = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        path = first_line.split(" ")[1].split("?", 1)[0] if len(first_line.split(" ")) > 1 else ""
        served = "masquerade"
        if decoy_api:
            from modules import decoy_api

            try:
                response = decoy_api.api_response(
                    head, profile_name=profile_name, latency_ms=decoy_api.latency_hint(config)
                )
            except Exception:
                response = None
            if response is not None:
                served = "decoy_api"
                _tarpit(conn, tarpit_ms)
                self._send_all(conn, response, peer, served, first_line, path, port)
                return
        if maze:
            from modules import tarpit_maze

            links, delay = tarpit_maze.maze_config(config)
            try:
                response = tarpit_maze.maze_response(
                    head, profile_name=profile_name, links_per_page=links, page_delay_ms=delay
                )
            except Exception:
                response = None
            if response is not None:
                served = "tarpit_maze"
                self._send_all(conn, response, peer, served, first_line, path, port)
                return
        if _HTTP_LINE_RE.match(head):
            _tarpit(conn, tarpit_ms)
            method = first_line.split(" ", 1)[0].upper()
            self._send_all(
                conn,
                render_raw_response(self._profile, 404, head_only=method == "HEAD"),
                peer,
                served,
                first_line,
                path,
                port,
            )
        else:
            _tarpit(conn, tarpit_ms)
            _record_hit(peer, port, "garbage", "garbage", first_line[:80])
            emit_alert("decoy", f"port {port}", peer=peer, detail="non-HTTP probe absorbed (tarpit)", severity="medium")

    def _send_all(
        self,
        conn: socket.socket,
        payload: bytes,
        peer: str,
        served: str,
        first_line: str,
        path: str,
        port: Any = 0,
    ) -> None:
        """Send one shell response and record the hit + alert.

        Args:
            conn: Client socket.
            payload: Raw response bytes.
            peer: Client IP.
            served: Which deception surface answered.
            first_line: Request first line.
            path: Request path.
            port: Served port.
        """
        try:
            conn.sendall(payload)
        except OSError:
            return
        _record_hit(peer, port, served, path or first_line[:80], first_line[:200])
        severity = "medium"
        if served == "decoy_api":
            detail = f"attacker harvested fake API {path}"
        elif served == "tarpit_maze":
            severity = "medium"
            detail = f"crawler entered the tarpit maze at {path}"
        else:
            detail = f"scanner served fake stack on port {port} ({path or '/'})"
        emit_alert(
            "tarpit" if served == "tarpit_maze" else "decoy",
            f"port {port}",
            peer=peer,
            detail=detail,
            severity=severity,
        )


def profile_summary_safe(profile: MasqueradeProfile) -> dict[str, Any]:
    """Return the JSON-safe profile summary without importing extra helpers.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.

    Returns:
        Mapping with name, presented headers and cipher list.
    """
    return {
        "name": profile.name,
        "server": profile.server_header,
        "powered_by": profile.powered_by,
        "tls_ciphers": profile.tls_ciphers,
        "tarpit_ms": profile.tarpit_ms,
    }


def _record_hit(peer: str, port: Any, served: str, path: str, first_line: str) -> None:
    """Append one scanner interaction to the hits ledger (never raises).

    Args:
        peer: Client IP.
        port: Served port.
        served: Which deception surface answered.
        path: Request path or garbage label.
        first_line: Request first line (bounded by the caller).
    """
    from modules.ledger import append_row, now_row

    row = now_row({"peer": peer, "port": port, "served": served, "path": path, "request": first_line})
    append_row(HITS_PATH, row)


def read_hits(limit: int = 50) -> list[dict[str, Any]]:
    """Return the most recent masquerade hits, newest first.

    Args:
        limit: Maximum rows.

    Returns:
        Hit mappings (empty when the ledger is missing).
    """
    from modules.ledger import read_rows

    return read_rows(HITS_PATH, limit=limit)


def _recv_head(conn: socket.socket, timeout: float) -> bytes:
    """Read the request head under a total deadline.

    The deadline applies to the WHOLE head read (not per recv), so a
    slowloris dribbling one byte per read cannot hold a worker thread
    forever: once the budget is spent the partial head is returned and
    the connection gets closed downstream.

    Args:
        conn: Client socket.
        timeout: Total read budget in seconds.

    Returns:
        The bytes received (possibly empty); never raises.
    """
    chunks: list[bytes] = []
    received = 0
    deadline = time.monotonic() + max(0.5, float(timeout))
    while received < _HEAD_CAP_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            conn.settimeout(remaining)
            chunk = conn.recv(4096)
        except OSError:
            break
        if not chunk:
            break
        chunks.append(chunk)
        received += len(chunk)
        if b"\r\n\r\n" in chunk or b"\n\n" in chunk:
            break
    return b"".join(chunks)


def _tarpit(conn: socket.socket, tarpit_ms: int) -> None:
    """Delay the response by the configured tarpit window.

    Args:
        conn: Client socket (unused; kept for future slow-write modes).
        tarpit_ms: Delay in milliseconds; no-op when non-positive.
    """
    if tarpit_ms > 0:
        time.sleep(min(60_000, tarpit_ms) / 1000.0)


def _close_quietly(sock: socket.socket) -> None:
    """Close a socket, swallowing every OS error."""
    try:
        sock.close()
    except OSError:
        pass


def _cert_files_present() -> bool:
    """Return whether the repository certificate pair exists.

    Paths anchor to the repository root (independent of the process
    working directory).
    """
    return CERT_PATH.is_file() and KEY_PATH.is_file()


def print_warn_disabled() -> None:
    """Print the operator hint shown when the proxy is disabled."""
    print_error("[masquerade] proxy disabled in orchestrator config (masquerade.proxy.enabled)")


def shared_manager() -> MasqueradeProxyManager:
    """Return the process-wide proxy manager singleton."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = MasqueradeProxyManager()
        return _SHARED


_SHARED: MasqueradeProxyManager | None = None
_SHARED_LOCK = threading.Lock()
