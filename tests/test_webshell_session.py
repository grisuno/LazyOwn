"""Contract tests for the command webshell session adapter.

Pins :mod:`modules.webshell_session` — the ``alive()``/``run()`` HTTP
channel over GET-param PHP command shells (4http2shell-style) that
``deploy_client`` and the foothold handoff accept as the session
override. All scenarios run against a local HTTP server that emulates
the webshell (``?c=<php>`` executes the payload verbatim); no network.
"""

from __future__ import annotations

import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules.webshell_session import HttpCmdSession, session_for_target  # noqa: E402


class _ShellHandler(BaseHTTPRequestHandler):
    """Emulated GET-param command webshell."""

    captured: dict[str, str] = {}

    def do_GET(self):  # noqa: N802
        query = parse_qs(urlparse(self.path).query)
        command = (query.get("c") or [""])[0]
        _ShellHandler.captured["c"] = command
        if "fail" in command or urlparse(self.path).path != "/4http-shell.php":
            body = "<html>no markers here</html>"
        else:
            parts = [part.strip() for part in command.split(";")]
            lines = [part[5:] if part.startswith("echo ") else part for part in parts if part]
            body = f"junk{chr(10).join(lines)}trailing"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format, *args):  # noqa: A002
        return


class TestHttpCmdSession(unittest.TestCase):
    def setUp(self):
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _ShellHandler)
        thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self._server.shutdown)
        self.shell_url = f"http://127.0.0.1:{self._server.server_address[1]}/4http-shell.php"

    def test_run_captures_between_markers(self):
        session = HttpCmdSession(self.shell_url)
        output = session.run("id")
        self.assertEqual(output, "id")

    def test_run_marker_payload_includes_start_and_end(self):
        session = HttpCmdSession(self.shell_url)
        session.run("whoami")
        command = _ShellHandler.captured["c"]
        self.assertIn("echo __LZ_", command)
        self.assertIn("echo __LZ_", command.split(";")[-1])

    def test_alive_false_when_no_markers(self):
        session = HttpCmdSession(f"{self.shell_url.rsplit('/', 1)[0]}/decoy.php")
        self.assertFalse(session.alive(timeout=5))

    def test_alive_true_on_nonce_echo(self):
        session = HttpCmdSession(self.shell_url)
        nonce = "probe_123"
        output = session.run(f"echo {nonce}")
        self.assertIn(nonce, output)

    def test_run_never_raises_on_bad_url(self):
        session = HttpCmdSession("http://127.0.0.1:1/nope")
        output = session.run("id", timeout=2)
        self.assertTrue(output.startswith("[error]"))

    def test_session_for_target_finds_shell(self):
        session = session_for_target(
            f"127.0.0.1:{self._server.server_address[1]}",
            payload={"url": self.shell_url.rsplit("/", 1)[0]},
        )
        self.assertIsNotNone(session)
        self.assertEqual(session.url, self.shell_url)

    def test_session_for_target_none_without_shell(self):
        session = session_for_target("127.0.0.1:1", payload={"url": ""})
        self.assertIsNone(session)


if __name__ == "__main__":
    unittest.main()
