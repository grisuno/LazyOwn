"""Tests for behavioral service identification and the ss_cve integration."""

from __future__ import annotations

import os
import sys
import threading
import unittest
import unittest.mock as mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules.behavior_id import (  # noqa: E402
    _looks_like_http,
    _observed_family,
    _parse_response,
    annotate_rows,
    assess_claim,
    max_services_cap,
    probe_service,
    probe_timeout,
    render_verdict,
)


class _FakeStackHandler(BaseHTTPRequestHandler):
    server_version = "nginx/1.25.4"
    sys_version = ""

    def version_string(self) -> str:
        """Present the fake Server header (no werkzeug leak)."""
        return "nginx/1.25.4"

    def do_GET(self) -> None:
        """Answer every path with a masked-stack 404."""
        body = b"nothing here"
        self.send_response(404)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        """Silence request logs."""
        return


def _start_fake_server() -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeStackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


class ParseResponseSpec(unittest.TestCase):
    def test_parses_status_headers_order(self):
        raw = b"HTTP/1.1 404 Not Found\r\nDate: now\r\nServer: Apache-Coyote/1.1\r\nX-Powered-By: Servlet/3.1\r\n\r\n<html>"
        parsed = _parse_response(raw)
        self.assertEqual(parsed["status"], 404)
        self.assertEqual(parsed["header_order"], ["date", "server", "x-powered-by"])
        self.assertEqual(parsed["headers"]["server"], "Apache-Coyote/1.1")
        self.assertEqual(parsed["body_sample"], "<html>")

    def test_garbage_is_not_http(self):
        self.assertFalse(_looks_like_http(b"\x16\x03\x01garbage"))
        self.assertEqual(_parse_response(b"SSH-2.0-OpenSSH_8.2\r\n")["status"], 0)


class ObservedFamilySpec(unittest.TestCase):
    def test_banner_families(self):
        self.assertEqual(_observed_family("SSH-2.0-OpenSSH_8.2p1"), "ssh")
        self.assertEqual(_observed_family("220 mail.example.com ESMTP Postfix"), "smtp")
        self.assertEqual(_observed_family("HTTP/1.1 404 Not Found"), "http")
        self.assertEqual(_observed_family(""), "")


class AssessClaimSpec(unittest.TestCase):
    def test_confirmed_by_server_header(self):
        report = {"reachable": True, "family": "http", "http": {"server": "Apache/2.4.49 (Unix)"}}
        verdict = assess_claim("Apache", "2.4.49", "http", report)
        self.assertEqual(verdict["verdict"], "confirmed")
        self.assertGreaterEqual(verdict["confidence"], 0.9)

    def test_real_nmap_products_confirm(self):
        real_pairs = (
            ("Apache httpd", "2.4.49", "Apache/2.4.49 (Unix)"),
            ("Microsoft IIS httpd", "10.0", "Microsoft-IIS/10.0"),
            ("nginx", "1.18.0", "nginx/1.18.0"),
            ("Apache Tomcat", "", "Apache-Coyote/1.1"),
        )
        for product, version, server in real_pairs:
            verdict = assess_claim(
                product, version, "http", {"reachable": True, "family": "http", "http": {"server": server}}
            )
            self.assertEqual(verdict["verdict"], "confirmed", f"{product} vs {server}")

    def test_apache_httpd_claim_is_not_confirmed_by_coyote(self):
        verdict = assess_claim(
            "Apache httpd",
            "2.4.49",
            "http",
            {"reachable": True, "family": "http", "http": {"server": "Apache-Coyote/1.1"}},
        )
        self.assertEqual(verdict["verdict"], "contradicted")

    def test_confirmed_by_ssh_banner(self):
        report = {"reachable": True, "family": "ssh", "banner": "SSH-2.0-OpenSSH_8.2p1", "http": {}}
        verdict = assess_claim("OpenSSH", "8.2", "ssh", report)
        self.assertEqual(verdict["verdict"], "confirmed")

    def test_masked_stack(self):
        report = {"reachable": True, "family": "http", "http": {"server": ""}}
        verdict = assess_claim("Apache", "2.4.49", "http", report)
        self.assertEqual(verdict["verdict"], "masked")
        self.assertLess(verdict["confidence"], 0.5)

    def test_family_contradiction(self):
        report = {"reachable": True, "family": "http", "http": {}}
        verdict = assess_claim("OpenSSH", "8.2", "ssh", report)
        self.assertEqual(verdict["verdict"], "contradicted")
        self.assertEqual(verdict["confidence"], 0.15)

    def test_server_header_contradiction(self):
        report = {"reachable": True, "family": "http", "http": {"server": "Microsoft-IIS/8.5"}}
        verdict = assess_claim("Apache", "2.4.49", "http", report)
        self.assertEqual(verdict["verdict"], "contradicted")
        self.assertIn("tarpit", " ".join(verdict["reasons"]))

    def test_unreachable_is_unknown(self):
        verdict = assess_claim("Apache", "", "http", {"reachable": False})
        self.assertEqual(verdict["verdict"], "unknown")


class ProbeServiceSpec(unittest.TestCase):
    def test_probe_against_fake_stack_flags_contradiction(self):
        server, port = _start_fake_server()
        try:
            report = probe_service("127.0.0.1", port, product="Apache", name="http", probe_tls=True)
            self.assertTrue(report["reachable"])
            self.assertEqual(report["family"], "http")
            self.assertEqual(report["http"]["status_root"], 404)
            self.assertEqual(report["http"]["server"], "nginx/1.25.4")
            verdict = assess_claim("Apache", "2.4.49", "http", report)
            self.assertEqual(verdict["verdict"], "contradicted")
        finally:
            server.shutdown()
            server.server_close()

    def test_error_status_behavior_is_captured(self):
        server, port = _start_fake_server()
        try:
            report = probe_service("127.0.0.1", port, product="nginx", name="http", probe_tls=False)
            http = report["http"] or {}
            self.assertEqual(http["status_root"], 404)
            self.assertGreater(http["status_bogus"], 0)
            self.assertGreater(http["status_method"], 0)
        finally:
            server.shutdown()
            server.server_close()

    def test_probe_unreachable_port_is_unknown(self):
        report = probe_service("127.0.0.1", 1, product="Apache", name="http")
        self.assertFalse(report["reachable"])
        self.assertEqual(assess_claim("Apache", "", "http", report)["verdict"], "unknown")


class AnnotateRowsSpec(unittest.TestCase):
    def test_annotates_with_injected_probe(self):
        def fake_probe(host, port, product="", name="", timeout=2.0, probe_tls=True):
            return {"reachable": True, "family": "http", "http": {"server": "Microsoft-IIS/8.5"}}

        rows = [{"host": "127.0.0.1", "port": 80, "name": "http", "product": "Apache", "version": "2.4.49"}]
        annotate_rows(rows, {"enabled": True}, probe_fn=fake_probe)
        self.assertEqual(rows[0]["behavior"]["verdict"], "contradicted")

    def test_disabled_config_leaves_rows_untouched(self):
        rows = [{"host": "127.0.0.1", "port": 80, "name": "http", "product": "Apache", "version": ""}]
        annotate_rows(rows, {"enabled": False})
        self.assertNotIn("behavior", rows[0])

    def test_probe_error_degrades_to_unknown(self):
        def broken_probe(*_args, **_kwargs):
            raise OSError("network gone")

        rows = [{"host": "127.0.0.1", "port": 80, "name": "http", "product": "Apache", "version": ""}]
        annotate_rows(rows, {"enabled": True}, probe_fn=broken_probe)
        self.assertEqual(rows[0]["behavior"]["verdict"], "unknown")

    def test_bounds(self):
        self.assertEqual(max_services_cap({"max_services": 999}), 32)
        self.assertEqual(probe_timeout({"timeout_sec": 99}), 10.0)


class RenderVerdictSpec(unittest.TestCase):
    def test_renders_annotation_line(self):
        entry = {
            "product": "Apache",
            "version": "2.4.49",
            "port": 80,
            "behavior": {
                "verdict": "contradicted",
                "confidence": 0.2,
                "reasons": ["Server header 'IIS' contradicts claim"],
            },
        }
        line = render_verdict(entry)
        self.assertIn("[behavior:contradicted]", line)
        self.assertIn("Apache 2.4.49 (80)", line)
        self.assertIn("conf=0.2", line)

    def test_empty_without_behavior(self):
        self.assertEqual(render_verdict({"product": "x", "port": 1}), "")


class SsCveIntegrationSpec(unittest.TestCase):
    def test_build_for_services_annotates_rows(self):
        from modules import behavior_id
        from modules import ss_cve_context as ss_cve

        def fake_probe(host, port, product="", name="", timeout=2.0, probe_tls=True):
            return {"reachable": True, "family": "http", "http": {"server": "Microsoft-IIS/8.5"}}

        with mock.patch.object(behavior_id, "probe_service", fake_probe):
            payload = ss_cve.build_for_services(
                [{"host": "127.0.0.1", "port": 8080, "name": "http", "product": "Tomcat", "version": ""}],
                {"max_services": 5, "max_cves": 3, "behavior_check": {"enabled": True}},
            )
        entry = payload["services"][0]
        self.assertEqual(entry["behavior"]["verdict"], "contradicted")
        self.assertIn("[behavior:contradicted]", ss_cve.render_block(payload))

    def test_build_for_services_accepts_coyote_alias(self):
        from modules import behavior_id
        from modules import ss_cve_context as ss_cve

        def fake_probe(host, port, product="", name="", timeout=2.0, probe_tls=True):
            return {"reachable": True, "family": "http", "http": {"server": "Apache-Coyote/1.1"}}

        with mock.patch.object(behavior_id, "probe_service", fake_probe):
            payload = ss_cve.build_for_services(
                [{"host": "127.0.0.1", "port": 8080, "name": "http", "product": "Tomcat", "version": ""}],
                {"max_services": 5, "max_cves": 3, "behavior_check": {"enabled": True}},
            )
        self.assertEqual(payload["services"][0]["behavior"]["verdict"], "confirmed")

    def test_build_skips_behavior_without_host(self):
        from modules import ss_cve_context as ss_cve

        payload = ss_cve.build_for_services(
            [{"port": 8080, "name": "http", "product": "Tomcat", "version": ""}],
            {"max_services": 5, "max_cves": 3, "behavior_check": {"enabled": True}},
        )
        self.assertNotIn("behavior", payload["services"][0])

    def test_publish_intel_includes_behavior(self):
        from modules import ss_cve_context as ss_cve

        payload = {
            "services": [
                {
                    "port": 8080,
                    "product": "Tomcat",
                    "version": "",
                    "cves": [],
                    "behavior": {"verdict": "masked", "confidence": 0.4, "reasons": ["no Server header observed"]},
                }
            ],
            "total_cves": 0,
        }

        captured = {}

        class FakeStore:
            def post_message(self, task_id, worker, kind, body):
                captured["body"] = body
                return 1

        with mock.patch("modules.loop.event_store.shared_store", return_value=FakeStore()):
            self.assertTrue(ss_cve.publish_intel(payload, "10.0.0.1"))
        self.assertIn("[behavior:masked]", captured["body"])


if __name__ == "__main__":
    unittest.main()


def test_fingerprint_client_context_enforces_tls12_floor():
    import ssl

    from modules.behavior_id import _fingerprint_client_context

    context = _fingerprint_client_context()
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.check_hostname is False
    assert context.verify_mode == ssl.CERT_NONE
