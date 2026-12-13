"""Optional C2 DNS server and TCP bridge.

Single responsibility: the auxiliary network services ``lazyc2.py`` starts
in daemon threads. Bind resolution stays owned by the caller (one home for
the wildcard-bind policy), so this module only receives an already
validated, specific IP literal.

Contracts:
    - :class:`CommandDNSResolver` answers the fixed LazyOwn DNS zone and
      decodes base64 commands addressed to ``c2.lazyown.org``, refusing
      anything outside the allowlist or longer than the cap.
    - :func:`start_dns_server` probes, binds and serves the DNS zone,
      returning False (never raising) when disabled or unavailable.
    - :func:`tcp_bridge` accepts connections and relays each through
      :func:`handle_client` in a daemon thread.
"""

from __future__ import annotations

import base64
import errno
import logging
import socket
import threading

from dnslib import CAA, CNAME, MX, NS, QTYPE, RR, SOA, SSHFP, TLSA, TXT, A
from dnslib.server import BaseResolver, DNSServer

DNS_PORT: int = 53

DNS_COMMAND_ALLOWLIST: frozenset[str] = frozenset(
    {
        "status",
        "whoami",
        "ip",
        "hostname",
        "uptime",
        "ls",
        "pwd",
        "cat /etc/hostname",
    }
)

DNS_MAX_DECODED_LENGTH: int = 256


class CommandDNSResolver(BaseResolver):
    """Answer the LazyOwn C2 DNS zone.

    Args:
        lhost: Address returned by the zone A records.
        command_allowlist: Commands accepted inside ``exec:`` payloads.
        logger: Logger used for query diagnostics.
    """

    def __init__(self, lhost: str, command_allowlist: frozenset[str], logger: logging.Logger) -> None:
        self._lhost = lhost
        self._command_allowlist = command_allowlist
        self._logger = logger

    def resolve(self, request, handler):
        """Build the DNS reply for ``request``.

        Args:
            request: dnslib request.
            handler: dnslib request handler (unused).

        Returns:
            The dnslib reply.
        """
        reply = request.reply()
        qname = str(request.q.qname)
        qtype = request.q.qtype
        logger = self._logger
        logger.info(f"Consulta recibida: {qname} (Tipo: {QTYPE[qtype]})")

        subdomain = qname.replace(".c2.lazyown.org.", "").rstrip(".")

        subdomain_responses = {
            "info.esporalibre.cl.": {QTYPE.A: A(self._lhost), QTYPE.TXT: TXT("Información sobre esporalibre.cl")},
            "mail.esporalibre.cl.": {QTYPE.A: A(self._lhost), QTYPE.MX: MX("mail.esporalibre.cl.")},
            "www.esporalibre.cl.": {QTYPE.A: A(self._lhost), QTYPE.CNAME: CNAME("esporalibre.cl.")},
            "ns.esporalibre.cl.": {QTYPE.NS: NS("ns.esporalibre.cl.")},
            "esporalibre.cl.": {
                QTYPE.SOA: SOA("ns.esporalibre.cl.", "admin.esporalibre.cl.", (1, 3600, 600, 86400, 3600)),
                QTYPE.MX: MX("mail.esporalibre.cl."),
                QTYPE.TXT: TXT("v=spf1 include:_spf.google.com ~all"),
                QTYPE.CAA: CAA(0, "issue", "letsencrypt.org"),
                QTYPE.TLSA: TLSA(1, 1, 1, b"your_tlsa_data"),
                QTYPE.SSHFP: SSHFP(1, 1, b"your_sshfp_data"),
            },
            "c2.lazyown.org.": {QTYPE.A: A("127.0.0.1"), QTYPE.TXT: TXT("Servidor C2 activo")},
        }

        if qname in subdomain_responses:
            if qtype in subdomain_responses[qname]:
                reply.add_answer(RR(qname, qtype, rdata=subdomain_responses[qname][qtype], ttl=300))
                logger.info(f"Respuesta predefinida enviada para {qname}")
            else:
                reply.header.rcode = 3
                logger.warning(f"Tipo de consulta no soportado para {qname}: {QTYPE[qtype]}")
        else:
            if qname.endswith("c2.lazyown.org."):
                try:
                    command = base64.urlsafe_b64decode(subdomain + "==").decode("utf-8")
                    logger.info(f"Comando recibido: {command}")

                    if len(command) > DNS_MAX_DECODED_LENGTH:
                        reply.add_answer(RR(qname, QTYPE.TXT, rdata=TXT("Command too long"), ttl=60))
                        logger.warning(f"DNS command rejected: length {len(command)} exceeds limit")
                    elif command.startswith("exec:"):
                        exec_payload = command[5:]
                        if exec_payload not in self._command_allowlist:
                            reply.add_answer(RR(qname, QTYPE.TXT, rdata=TXT("Command not allowed"), ttl=60))
                            logger.warning(f"DNS command not in allowlist: {exec_payload}")
                        else:
                            output = f"Ejecutado: {exec_payload}"
                            reply.add_answer(RR(qname, QTYPE.TXT, rdata=TXT(output), ttl=60))
                            logger.info(f"Respuesta enviada: {output}")
                    else:
                        reply.add_answer(RR(qname, QTYPE.TXT, rdata=TXT("Comando no reconocido"), ttl=60))
                        logger.warning(f"Comando no reconocido: {command}")

                except Exception:
                    logger.error("Error:")
                    reply.add_answer(RR(qname, QTYPE.TXT, rdata=TXT("Error en el comando"), ttl=60))
            else:
                reply.header.rcode = 3
                logger.warning(f"Dominio no reconocido: {qname}")

        return reply


def log_bind_failure(logger: logging.Logger, address: str, error_number: int | None, port: int = DNS_PORT) -> None:
    """Log why a bind failed, categorised by errno.

    Args:
        logger: Logger for the diagnostic line.
        address: Address the bind was attempted on.
        error_number: ``OSError.errno`` from the probe, or ``None``.
        port: Port the bind was attempted on.
    """
    if error_number == errno.EACCES:
        logger.error(
            "C2 DNS server not started: binding %s:%d requires CAP_NET_BIND_SERVICE or root",
            address,
            port,
        )
    elif error_number == errno.EADDRNOTAVAIL:
        logger.error(
            "C2 DNS server not started: %s is not assigned to any local interface",
            address,
        )
    elif error_number == errno.EADDRINUSE:
        logger.error(
            "C2 DNS server not started: %s:%d already in use",
            address,
            port,
        )
    else:
        logger.error(
            "C2 DNS server not started: cannot bind %s:%d (errno=%s)",
            address,
            port,
            error_number,
        )


def start_dns_server(
    *,
    enabled: bool,
    lhost: str,
    command_allowlist: frozenset[str],
    safe_bind_address: str,
    probe_bind,
    logger: logging.Logger,
) -> bool:
    """Start the C2 DNS server when enabled and the address is bindable.

    Args:
        enabled: Value of the ``enable_c2_dns`` payload flag.
        lhost: Address returned by the zone A records.
        command_allowlist: Commands accepted by ``exec:`` queries.
        safe_bind_address: Specific IP literal chosen by the caller.
        probe_bind: Callable ``(address, port, sock_type) -> (bindable, errno)``.
        logger: Logger for diagnostics.

    Returns:
        True when the server started.
    """
    if not enabled:
        logger.info("C2 DNS server disabled via configuration")
        return False

    if (
        not isinstance(safe_bind_address, str)
        or safe_bind_address == ""
        or safe_bind_address == "0.0.0.0"  # noqa: S104 - reject literal, never bind it
        or safe_bind_address == "::"
    ):
        logger.error("C2 DNS server refusing wildcard or invalid bind address")
        return False

    bindable, error_number = probe_bind(safe_bind_address, DNS_PORT, socket.SOCK_DGRAM)
    if not bindable:
        log_bind_failure(logger, safe_bind_address, error_number)
        return False

    try:
        resolver = CommandDNSResolver(lhost, command_allowlist, logger)
        server = DNSServer(resolver, port=DNS_PORT, address=safe_bind_address)
        logger.info("C2 DNS server binding to %s:%d", safe_bind_address, DNS_PORT)
        server.start()
        return True
    except OSError as exc:
        log_bind_failure(logger, safe_bind_address, exc.errno)
    except Exception:
        logger.exception("C2 DNS server crashed unexpectedly")
    return False


def tcp_bridge(
    local_port: int,
    remote_host: str,
    remote_port: int,
    *,
    safe_bind_address: str,
    logger: logging.Logger,
) -> None:
    """Relay a local port to a remote service.

    Args:
        local_port: Local TCP port to listen on.
        remote_host: Remote host to forward to.
        remote_port: Remote port to forward to.
        safe_bind_address: Specific IP literal chosen by the caller.
        logger: Logger for connection diagnostics.
    """
    if (
        not isinstance(safe_bind_address, str)
        or safe_bind_address == ""
        or safe_bind_address == "0.0.0.0"  # noqa: S104 - reject literal, never bind it
        or safe_bind_address == "::"
    ):
        logger.error("tcp_bridge refusing wildcard or invalid bind address")
        return
    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server_socket.bind((safe_bind_address, local_port))
    except OSError as exc:
        logger.error("tcp_bridge failed to bind %s:%d: %s", safe_bind_address, local_port, exc)
        return
    server_socket.listen(5)
    logger.info("[*] Listening for connections on port %d...", local_port)

    while True:
        client_socket, addr = server_socket.accept()
        logger.info(f"[INFO] Accepted connection from {addr}")
        threading.Thread(
            target=handle_client,
            args=(client_socket, remote_host, remote_port, logger),
        ).start()


def handle_client(client_socket: socket.socket, remote_host: str, remote_port: int, logger: logging.Logger) -> None:
    """Relay one accepted socket to the remote service.

    Args:
        client_socket: Accepted client socket.
        remote_host: Remote host to forward to.
        remote_port: Remote port to forward to.
        logger: Logger for diagnostics (reserved for future use).
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_socket:
        server_socket.connect((remote_host, remote_port))

        while True:
            client_data = client_socket.recv(4096)
            if not client_data:
                break
            server_socket.sendall(client_data)

            server_data = server_socket.recv(4096)
            if not server_data:
                break
            client_socket.sendall(server_data)

    client_socket.close()
