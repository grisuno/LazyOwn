"""Tests for the machine-wide masquerade proxy."""

from __future__ import annotations

import json
import os
import pathlib
import select
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.masquerade_profiles import resolve_profile  # noqa: E402
from modules import deception_alerts  # noqa: E402
from modules.masquerade_proxy import _allowed_peers, shared_manager  # noqa: E402

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _free_port() -> int:
    """Return a loopback port that is currently free."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    time.sleep(0.05)
    return port


class _EchoBackend(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.port = None
        self._running = threading.Event()

    def run(self) -> None:
        self.server.bind(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.server.listen(4)
        self._running.set()
        poller = select.poll()
        try:
            poller.register(self.server, select.POLLIN)
        except (OSError, ValueError):
            return
        while self._running.is_set():
            try:
                events = poller.poll(200)
            except OSError:
                return
            if not events:
                continue
            try:
                conn, _addr = self.server.accept()
            except OSError:
                return
            try:
                data = conn.recv(1024)
                if data:
                    conn.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def stop(self) -> None:
        self._running.clear()
        try:
            self.server.close()
        except OSError:
            pass


class AllowedPeersSpec(unittest.TestCase):
    def test_loopback_and_lhost_always_allowed(self):
        peers = _allowed_peers({"operator_allowlist": ""}, "192.0.2.7")
        self.assertIn("127.0.0.1", peers)
        self.assertIn("192.0.2.7", peers)

    def test_configured_entries_and_malformed_dropped(self):
        peers = _allowed_peers({"operator_allowlist": "10.0.0.5, not-an-ip, 10.0.0.6"}, "")
        self.assertIn("10.0.0.5", peers)
        self.assertIn("10.0.0.6", peers)
        self.assertNotIn("not-an-ip", peers)

    def test_ipv4_mapped_ipv6_normalizes(self):
        from modules.masquerade_proxy import _normalize_peer, _peer_allowed

        self.assertEqual(_normalize_peer("::ffff:127.0.0.1"), "127.0.0.1")
        peers = _allowed_peers({"operator_allowlist": ""}, "")
        networks = []
        self.assertTrue(_peer_allowed("::ffff:127.0.0.1", networks, peers))

    def test_cidr_allowlist_matches(self):
        from modules.masquerade_proxy import _allowed_networks, _peer_allowed

        cfg = {"operator_allowlist": "10.20.0.0/16"}
        networks = _allowed_networks(cfg)
        self.assertTrue(_peer_allowed("10.20.1.5", networks, _allowed_peers(cfg, "")))
        self.assertFalse(_peer_allowed("10.21.1.5", networks, _allowed_peers(cfg, "")))


class MasqueradeProxySpec(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = shared_manager()
        self.manager.stop()

    def tearDown(self) -> None:
        self.manager.stop()

    def _start(self, ports: list[int], backends: dict[str, str] | None = None, timeout: float = 0.6) -> dict:
        from modules.orchestrator_config import masquerade_config

        cfg = masquerade_config()
        cfg["proxy"] = dict(cfg["proxy"])
        cfg["proxy"]["enabled"] = True
        cfg["proxy"]["bind"] = "127.0.0.1"
        cfg["proxy"]["ports"] = ports
        cfg["proxy"]["tarpit_ms"] = 0
        cfg["proxy"]["read_timeout_sec"] = timeout
        if backends:
            cfg["proxy"]["backends"] = backends
        return self.manager.start(cfg)

    def test_http_probe_gets_fake_stack_response(self):
        port = _free_port()
        status = self._start([port])
        self.assertTrue(status["running"])
        self.assertIn(port, status["ports"])
        with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
            client.sendall(b"GET /admin HTTP/1.0\r\n\r\n")
            data = client.recv(4096).decode("utf-8", errors="replace")
        head = data.split("\r\n\r\n", 1)[0]
        names = [line.split(":", 1)[0] for line in head.split("\r\n")[1:]]
        self.assertTrue(data.startswith("HTTP/1.1 404 Not Found"))
        self.assertEqual(names[:3], ["Date", "Server", "X-Powered-By"])
        self.assertIn("Apache-Coyote/1.1", head)

    def test_non_http_probe_gets_nothing(self):
        port = _free_port()
        self._start([port])
        with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
            client.sendall(b"\x16\x03\x01\x00\x05garbage")
            client.settimeout(3.0)
            try:
                data = client.recv(64)
            except OSError:
                data = b"<timeout>"
        self.assertEqual(data, b"")

    def test_operator_splices_to_backend(self):
        port = _free_port()
        backend = _EchoBackend()
        backend.start()
        try:
            for _attempt in range(50):
                if backend.port:
                    break
                time.sleep(0.05)
            self._start([port], backends={str(port): f"127.0.0.1:{backend.port}"})
            with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
                client.sendall(b"PING-echo")
                client.settimeout(3.0)
                data = client.recv(1024)
            self.assertEqual(data, b"PING-echo")
        finally:
            backend.stop()

    def test_stop_closes_listeners(self):
        port = _free_port()
        self._start([port])
        self.assertTrue(self.manager.running())
        self.manager.stop()
        self.assertFalse(self.manager.running())
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.settimeout(1.0)
        result = probe.connect_ex(("127.0.0.1", port))
        probe.close()
        self.assertNotEqual(result, 0)

    def test_disabled_config_reports_inactive(self):
        status = self.manager.start({"enabled": False, "profile": "tomcat9", "proxy": {"enabled": False}})
        self.assertFalse(status["running"])


class TlsHandshakeSpec(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = shared_manager()
        self.manager.stop()
        self._tmp = tempfile.mkdtemp(prefix="tls-handshake-")
        self._patches = [
            mock.patch("modules.masquerade_proxy.CERT_PATH", pathlib.Path(self._tmp) / "test-cert.pem"),
            mock.patch("modules.masquerade_proxy.KEY_PATH", pathlib.Path(self._tmp) / "test-key.pem"),
        ]
        for patcher in self._patches:
            patcher.start()
        self._generate_ephemeral_cert()

    def tearDown(self) -> None:
        self.manager.stop()
        for patcher in self._patches:
            patcher.stop()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _generate_ephemeral_cert(self) -> None:
        """Self-generate the server cert: the test never depends on
        repository cert files (CI has none)."""
        import datetime

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "masquerade-test")])
        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        (pathlib.Path(self._tmp) / "test-cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (pathlib.Path(self._tmp) / "test-key.pem").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )

    def _start_tls(self, port: int) -> None:
        from modules.orchestrator_config import masquerade_config

        cfg = masquerade_config()
        cfg["proxy"] = dict(cfg["proxy"])
        cfg["proxy"].update(
            {
                "enabled": True,
                "bind": "127.0.0.1",
                "ports": [port],
                "tls_ports": [port],
                "tarpit_ms": 0,
                "read_timeout_sec": 0.6,
            }
        )
        self.manager.start(cfg)

    def test_tls_port_handshakes_and_serves_fake_stack(self):
        import ssl as ssl_module

        port = _free_port()
        self._start_tls(port)
        self.assertTrue(self.manager.running())
        context = ssl_module.SSLContext(ssl_module.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl_module.CERT_NONE
        context.maximum_version = ssl_module.TLSVersion.TLSv1_2
        context.set_ciphers("DEFAULT:@SECLEVEL=1")
        with socket.create_connection(("127.0.0.1", port), timeout=4) as raw:
            with context.wrap_socket(raw, server_hostname="127.0.0.1") as tls_sock:
                self.assertEqual(tls_sock.version(), "TLSv1.2")
                cipher = tls_sock.cipher()
                self.assertIsNotNone(cipher)
                self.assertIn("AES", cipher[0])
                tls_sock.sendall(b"GET /admin HTTP/1.0\r\n\r\n")
                data = tls_sock.recv(4096).decode("utf-8", errors="replace")
        self.assertTrue(data.startswith("HTTP/1.1 404 Not Found"))
        self.assertIn("Apache-Coyote/1.1", data)

    def test_negotiated_cipher_matches_the_fake_stack(self):
        import ssl as ssl_module

        port = _free_port()
        self._start_tls(port)
        context = ssl_module.SSLContext(ssl_module.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl_module.CERT_NONE
        with socket.create_connection(("127.0.0.1", port), timeout=4) as raw:
            with context.wrap_socket(raw, server_hostname="127.0.0.1") as tls_sock:
                cipher = tls_sock.cipher()
                self.assertIsNotNone(cipher)
                self.assertIn(cipher[0], resolve_profile("tomcat9").tls_ciphers.split(":"))


class DeceptionWiringSpec(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = shared_manager()
        self.manager.stop()
        self._tmp = tempfile.mkdtemp(prefix="deception-wiring-")
        self._patches = [
            mock.patch("modules.deception_alerts.ALERTS_PATH", pathlib.Path(self._tmp) / "alerts.jsonl"),
            mock.patch("modules.masquerade_proxy.HITS_PATH", pathlib.Path(self._tmp) / "hits.jsonl"),
        ]
        for patcher in self._patches:
            patcher.start()
        deception_alerts.reset_state()

    def tearDown(self) -> None:
        self.manager.stop()
        for patcher in self._patches:
            patcher.stop()
        deception_alerts.reset_state()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _start(self, ports: list[int]) -> None:
        from modules.orchestrator_config import masquerade_config

        cfg = masquerade_config()
        cfg["proxy"] = dict(cfg["proxy"])
        cfg["proxy"].update(
            {"enabled": True, "bind": "127.0.0.1", "ports": ports, "tarpit_ms": 0, "read_timeout_sec": 0.6}
        )
        self.manager.start(cfg)

    def _read_rows(self, name: str) -> list[dict]:
        """Read one ledger file (empty when missing or unparsable)."""
        target = pathlib.Path(self._tmp) / name
        try:
            text = target.read_text()
        except OSError:
            return []
        rows: list[dict] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows

    def _wait_rows(self, name: str, predicate, timeout: float = 3.0) -> list[dict]:
        """Poll a ledger until one row satisfies ``predicate``.

        The worker writes the hit/alert right after ``sendall``, so the
        client can observe the response before the ledger is flushed.

        Args:
            name: Ledger filename.
            predicate: Callable applied per row.
            timeout: Polling budget in seconds.

        Returns:
            The final rows read (may be empty on timeout).
        """
        deadline = time.time() + timeout
        rows: list[dict] = []
        while time.time() < deadline:
            rows = self._read_rows(name)
            if any(predicate(row) for row in rows):
                return rows
            time.sleep(0.05)
        return rows

    def _alerts(self) -> list[dict]:
        return self._read_rows("alerts.jsonl")

    def _hits(self) -> list[dict]:
        return self._read_rows("hits.jsonl")

    def test_decoy_api_hit_alerts_and_logs(self):
        port = _free_port()
        self._start([port])
        with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
            client.sendall(b"GET /api/v1/users HTTP/1.1\r\nHost: x\r\n\r\n")
            data = client.recv(8192).decode("utf-8", errors="replace")
        self.assertTrue(data.startswith("HTTP/1.1 200 OK"))
        payload = json.loads(data.split("\r\n\r\n", 1)[1])
        self.assertEqual(payload["total"], 6)
        alerts = self._wait_rows(
            "alerts.jsonl", lambda row: row["layer"] == "decoy" and "harvested fake API" in row["detail"]
        )
        self.assertTrue(any(row["layer"] == "decoy" for row in alerts))
        hits = self._wait_rows(
            "hits.jsonl", lambda row: row["served"] == "decoy_api" and row["path"] == "/api/v1/users"
        )
        self.assertTrue(any(row["served"] == "decoy_api" for row in hits))

    def test_maze_crawl_alerts(self):
        port = _free_port()
        self._start([port])
        with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
            client.sendall(b"GET /intranet/abc HTTP/1.1\r\nHost: x\r\n\r\n")
            data = client.recv(65536).decode("utf-8", errors="replace")
        self.assertTrue(data.startswith("HTTP/1.1 200 OK"))
        self.assertIn('href="/intranet/abc/', data)
        alerts = self._wait_rows(
            "alerts.jsonl", lambda row: row["layer"] == "tarpit" and "tarpit maze" in row["detail"]
        )
        self.assertTrue(any(row["layer"] == "tarpit" for row in alerts))

    def test_plain_404_hit_alerts_as_decoy(self):
        port = _free_port()
        self._start([port])
        with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
            client.sendall(b"GET /somepath HTTP/1.0\r\n\r\n")
            data = client.recv(8192).decode("utf-8", errors="replace")
        self.assertTrue(data.startswith("HTTP/1.1 404 Not Found"))
        alerts = self._wait_rows("alerts.jsonl", lambda row: row["layer"] == "decoy")
        self.assertTrue(any(row["layer"] == "decoy" for row in alerts))

    def test_garbage_probe_alerts_and_logs(self):
        port = _free_port()
        self._start([port])
        with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
            client.sendall(b"\x16\x03\x01\x00\x05junk")
            try:
                client.settimeout(3.0)
                client.recv(64)
            except OSError:
                pass
        hits = self._wait_rows("hits.jsonl", lambda row: row["served"] == "garbage")
        self.assertTrue(any(row["served"] == "garbage" for row in hits))
        alerts = self._wait_rows("alerts.jsonl", lambda row: row["layer"] == "decoy")
        self.assertTrue(any(row["layer"] == "decoy" for row in alerts))


if __name__ == "__main__":
    unittest.main()
