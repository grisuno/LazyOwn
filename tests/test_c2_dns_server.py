"""Tests for lazyc2/dns_server.py - C2 DNS zone resolver and TCP bridge.

Covers:
    - allowlisted, refused and oversized base64 commands
    - fixed zone answers and unknown-domain NXDOMAIN
    - bind-failure diagnostic categorisation
    - start_dns_server gating (disabled, wildcard, probe failure, success)
    - tcp_bridge wildcard-bind refusal
"""

from __future__ import annotations

import base64
import logging

from dnslib import QTYPE, DNSRecord

from lazyc2 import dns_server


def _request(name: str, qtype: str = "TXT") -> DNSRecord:
    return DNSRecord.parse(DNSRecord.question(name, qtype=qtype).pack())


def _txt_answers(reply: DNSRecord) -> list[str]:
    return [str(rr.rdata) for rr in reply.rr if rr.rtype == QTYPE.TXT]


def _resolver() -> dns_server.CommandDNSResolver:
    return dns_server.CommandDNSResolver("10.0.0.5", dns_server.DNS_COMMAND_ALLOWLIST, logging.getLogger("test"))


def _encoded(command: str) -> str:
    return base64.urlsafe_b64encode(command.encode()).decode().rstrip("=")


class TestCommandDNSResolver:
    def test_allowed_exec_command(self):
        reply = _resolver().resolve(_request(f"{_encoded('exec:whoami')}.c2.lazyown.org"), None)
        assert any("Ejecutado: whoami" in answer for answer in _txt_answers(reply))

    def test_refused_exec_command(self):
        reply = _resolver().resolve(_request(f"{_encoded('exec:rm -rf /')}.c2.lazyown.org"), None)
        assert any("Command not allowed" in answer for answer in _txt_answers(reply))

    def test_multi_label_command_decodes(self):
        encoded = _encoded("exec:hostname")
        name = ".".join(encoded[i : i + 8] for i in range(0, len(encoded), 8)) + ".c2.lazyown.org"
        reply = _resolver().resolve(_request(name), None)
        assert any("Ejecutado: hostname" in answer for answer in _txt_answers(reply))

    def test_unknown_command_family(self):
        reply = _resolver().resolve(_request(f"{_encoded('shell:whoami')}.c2.lazyown.org"), None)
        assert any("Comando no reconocido" in answer for answer in _txt_answers(reply))

    def test_fixed_zone_answer_uses_lhost(self):
        reply = _resolver().resolve(_request("info.esporalibre.cl", qtype="A"), None)
        assert [str(rr.rdata) for rr in reply.rr] == ["10.0.0.5"]

    def test_unknown_domain_is_nxdomain(self):
        reply = _resolver().resolve(_request("nope.example.org"), None)
        assert reply.header.rcode == 3


class TestLogBindFailure:
    def test_permission_denied(self, caplog):
        with caplog.at_level(logging.ERROR):
            dns_server.log_bind_failure(logging.getLogger("test"), "127.0.0.1", 13)
        assert "CAP_NET_BIND_SERVICE" in caplog.text

    def test_address_in_use(self, caplog):
        with caplog.at_level(logging.ERROR):
            dns_server.log_bind_failure(logging.getLogger("test"), "127.0.0.1", 98)
        assert "already in use" in caplog.text

    def test_generic_errno(self, caplog):
        with caplog.at_level(logging.ERROR):
            dns_server.log_bind_failure(logging.getLogger("test"), "127.0.0.1", None)
        assert "errno=None" in caplog.text


class TestStartDnsServer:
    def _deps(self, **overrides):
        values = {
            "enabled": True,
            "lhost": "10.0.0.5",
            "command_allowlist": dns_server.DNS_COMMAND_ALLOWLIST,
            "safe_bind_address": "10.0.0.5",
            "probe_bind": lambda address, port, sock_type: (True, None),
            "logger": logging.getLogger("test"),
        }
        values.update(overrides)
        return values

    def test_disabled_never_probes(self):
        calls = []
        started = dns_server.start_dns_server(
            **self._deps(enabled=False, probe_bind=lambda *a: calls.append(a) or (True, None))
        )
        assert started is False
        assert calls == []

    def test_wildcard_refused(self):
        assert dns_server.start_dns_server(**self._deps(safe_bind_address="0.0.0.0")) is False

    def test_probe_failure(self):
        assert dns_server.start_dns_server(**self._deps(probe_bind=lambda *a: (False, 98))) is False

    def test_success_starts_server(self, monkeypatch):
        started = []

        class _FakeServer:
            def __init__(self, resolver, port, address):
                self.resolver = resolver
                self.port = port
                self.address = address

            def start(self):
                started.append((self.address, self.port))

        monkeypatch.setattr(dns_server, "DNSServer", _FakeServer)
        assert dns_server.start_dns_server(**self._deps()) is True
        assert started == [("10.0.0.5", dns_server.DNS_PORT)]


class TestTcpBridge:
    def test_wildcard_bind_refused(self, caplog):
        with caplog.at_level(logging.ERROR):
            dns_server.tcp_bridge(9000, "127.0.0.1", 80, safe_bind_address="0.0.0.0", logger=logging.getLogger("test"))
        assert "refusing wildcard" in caplog.text
