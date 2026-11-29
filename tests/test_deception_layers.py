"""Tests for the deception alert backbone, honeytokens, decoy API and maze."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock as mock
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules.deception_alerts import (  # noqa: E402
    burst_count,
    emit_alert,
    read_alerts,
    reset_state,
)


class DeceptionAlertsSpec(unittest.TestCase):
    def setUp(self) -> None:
        reset_state()
        self._tmp = tempfile.mkdtemp(prefix="deception-")
        self._patcher = mock.patch(
            "modules.deception_alerts.ALERTS_PATH",
            Path(self._tmp) / "deception_alerts.jsonl",
        )
        self._patcher.start()

    def tearDown(self) -> None:
        self._patcher.stop()
        reset_state()

    def test_emit_writes_ledger_row_and_returns_true(self):
        fired = emit_alert("decoy", "c2 page /login", peer="9.9.9.9", detail="scanner", severity="high")
        self.assertTrue(fired)
        rows = read_alerts()
        self.assertEqual(rows[0]["layer"], "decoy")
        self.assertEqual(rows[0]["peer"], "9.9.9.9")
        self.assertEqual(rows[0]["message"], "possible intrusion in progress: deception layer triggered")

    def test_cooldown_collapses_bursts(self):
        self.assertTrue(emit_alert("tarpit", "/intranet/a", peer="9.9.9.9"))
        self.assertFalse(emit_alert("tarpit", "/intranet/a", peer="9.9.9.9"))
        self.assertFalse(emit_alert("tarpit", "/intranet/a", peer="9.9.9.9"))
        self.assertEqual(burst_count("tarpit", "/intranet/a", "9.9.9.9"), 2)
        rows = read_alerts()
        self.assertEqual(len(rows), 1)

    def test_different_peer_not_collapsed(self):
        self.assertTrue(emit_alert("decoy", "port 8080", peer="9.9.9.9"))
        self.assertTrue(emit_alert("decoy", "port 8080", peer="8.8.8.8"))

    def test_disabled_config_suppresses(self):
        with mock.patch(
            "modules.deception_alerts.config",
            return_value={"enabled": False, "cooldown_sec": 60.0, "notify_channels": []},
        ):
            self.assertFalse(emit_alert("honeytoken", "/tmp/token"))

    def test_channel_failure_is_swallowed(self):
        with mock.patch(
            "modules.deception_alerts.config",
            return_value={"enabled": True, "cooldown_sec": 60.0, "notify_channels": ["bogus"]},
        ):
            self.assertTrue(emit_alert("decoy", "test", peer="1.1.1.1"))

    def test_board_sink_receives_alert(self):
        captured = {}

        class FakeStore:
            def post_message(self, task_id, worker, kind, body):
                captured.update({"kind": kind, "body": body})
                return 1

        with mock.patch("modules.loop.event_store.shared_store", return_value=FakeStore()):
            emit_alert("honeytoken", "~/.aws/credentials-legacy", peer="local", severity="critical")
        self.assertEqual(captured.get("kind"), "alert")
        self.assertIn("HONEYTOKEN", captured.get("body", ""))
        self.assertIn("possible intrusion in progress", captured.get("body", ""))


from modules.honeytokens import (  # noqa: E402
    build_tokens,
    content_for,
    plant,
    planted_tokens,
    remove,
    token_id,
)


class HoneytokensSpec(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="honey-")
        self._cfg = {
            "enabled": True,
            "kinds": ["aws_key", "kubeconfig", "ssh_key", "credentials_file", "api_env"],
            "root": self._tmp,
            "watch": True,
        }
        manifest_dir = Path(self._tmp) / "sessions" / "honeytokens"
        self._manifest_dir = manifest_dir
        self._patches = [
            mock.patch("modules.honeytokens.MANIFEST_DIR", manifest_dir),
            mock.patch("modules.honeytokens.MANIFEST_PATH", manifest_dir / "manifest.json"),
            mock.patch("modules.honeytokens.SEED_PATH", manifest_dir / ".seed"),
        ]
        import modules.honeytokens as honey

        honey._SEED_CACHE = None
        honey._KIND_SEEDS.clear()
        self.addCleanup(setattr, honey, "_SEED_CACHE", None)
        self.addCleanup(honey._KIND_SEEDS.clear)
        for patcher in self._patches:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in self._patches:
            patcher.stop()
        self._cleanup(self._tmp)

    def _cleanup(self, root: str) -> None:
        import shutil

        shutil.rmtree(root, ignore_errors=True)

    def test_content_is_deterministic_and_realistic(self):
        first = content_for("aws_key")
        second = content_for("aws_key")
        self.assertEqual(first, second)
        self.assertIn("aws_access_key_id", first)
        self.assertIn("AKIA", first)
        self.assertIn("https://", content_for("kubeconfig"))
        self.assertIn("BEGIN OPENSSH PRIVATE KEY", content_for("ssh_key"))

    def test_plan_falls_back_and_skips_when_all_occupied(self):
        first = Path(self._tmp) / "old_backups" / "aws_credentials.txt"
        second = Path(self._tmp) / ".aws" / "credentials-legacy"
        for path in (first, second):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("real operator file")
        plan = build_tokens(self._cfg)
        kinds_planned = [item["kind"] for item in plan if not item.get("skipped")]
        kinds_skipped = [item["kind"] for item in plan if item.get("skipped")]
        self.assertIn("aws_key", kinds_skipped)
        self.assertIn("kubeconfig", kinds_planned)
        fallback = Path(self._tmp) / ".aws" / "credentials-legacy"
        fallback.unlink()
        plan = build_tokens(self._cfg)
        self.assertIn("aws_key", [item["kind"] for item in plan if not item.get("skipped")])

    def test_plant_and_remove_roundtrip(self):
        planted = plant(self._cfg)
        self.assertEqual(len(planted), 5)
        for row in planted:
            path = Path(row["path"])
            self.assertTrue(path.exists())
            self.assertEqual(oct(path.stat().st_mode & 0o777), oct(0o600))
        self.assertEqual(len(planted_tokens()), 5)
        outcomes = remove()
        self.assertEqual(sum(1 for row in outcomes if row["result"] == "removed"), 5)
        for row in planted:
            self.assertFalse(Path(row["path"]).exists())

    def test_modified_token_is_kept_and_reported(self):
        planted = plant(self._cfg)
        target = Path(planted[0]["path"])
        target.write_text("intruder artifact")
        outcomes = remove()
        kept = [row for row in outcomes if row["result"] == "left_modified"]
        self.assertEqual(len(kept), 1)
        self.assertTrue(target.exists())

    def test_token_id_stable(self):
        path = Path(self._tmp) / "old_backups" / "aws_credentials.txt"
        self.assertEqual(token_id("aws_key", path), token_id("aws_key", path))

    def test_ssh_key_is_structurally_valid(self):
        content = content_for("ssh_key")
        self.assertIn("BEGIN OPENSSH PRIVATE KEY", content)
        from cryptography.hazmat.primitives import serialization

        key_text = content.split("#")[0].strip()
        key = serialization.load_ssh_private_key(key_text.encode(), password=None)
        self.assertIsNotNone(key)

    def test_kubeconfig_never_leaks_lhost(self):
        from core.config import load_payload

        lhost = str((load_payload() or {}).get("lhost", "") or "")
        content = content_for("kubeconfig")
        if lhost:
            self.assertNotIn(lhost, content)
        self.assertNotIn("127.0.0.1", content)
        self.assertIn("https://k8s-staging.corp.internal:6443", content)

    def test_seed_per_installation_changes_tokens(self):
        first = content_for("aws_key")
        seed_path = self._manifest_dir / ".seed"
        self.assertTrue(seed_path.exists())
        self.assertEqual(oct(seed_path.stat().st_mode & 0o777), oct(0o600))
        seed_path.write_bytes(b"\x42" * 32)
        import modules.honeytokens as honey

        honey._SEED_CACHE = None
        honey._KIND_SEEDS.clear()
        second = content_for("aws_key")
        self.assertNotEqual(first, second)


from modules.decoy_api import (  # noqa: E402
    api_response,
    latency_hint,
    match,
)


class DecoyApiSpec(unittest.TestCase):
    def test_known_routes(self):
        self.assertTrue(match("/api/v1/users"))
        self.assertTrue(match("/health"))
        self.assertFalse(match("/random"))

    def test_get_users_returns_plausible_json(self):
        raw = api_response(b"GET /api/v1/users HTTP/1.1\r\nHost: x\r\n\r\n", profile_name="tomcat9")
        text = raw.decode("utf-8")
        head, _, body = text.partition("\r\n\r\n")
        payload = json.loads(body)
        self.assertEqual(payload["total"], 6)
        self.assertIn("Server: Apache-Coyote/1.1", head)
        self.assertIn("X-Request-Id", head)
        self.assertTrue(text.startswith("HTTP/1.1 200 OK"))

    def test_post_answers_202(self):
        raw = api_response(b"POST /api/v1/tokens HTTP/1.1\r\n\r\n", profile_name="tomcat9")
        self.assertTrue(raw.decode().startswith("HTTP/1.1 202 Accepted"))

    def test_unknown_path_returns_none(self):
        self.assertIsNone(api_response(b"GET /nope HTTP/1.1\r\n\r\n"))
        self.assertIsNone(api_response(b"\x16\x03\x01garbage"))

    def test_stable_payloads(self):
        first = api_response(b"GET /api/v1/services HTTP/1.1\r\n\r\n")
        second = api_response(b"GET /api/v1/services HTTP/1.1\r\n\r\n")
        self.assertEqual(json.loads(first.split(b"\r\n\r\n", 1)[1]), json.loads(second.split(b"\r\n\r\n", 1)[1]))

    def test_latency_hint_bounds(self):
        self.assertEqual(latency_hint({"decoy_api": {"latency_ms": 999999}}), 60000)
        self.assertEqual(latency_hint({}), 0)

    def test_timestamps_are_valid_iso(self):
        import re

        from modules.decoy_api import _payload_for

        payload = _payload_for("/api/v1/users")
        pattern = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        for item in payload["items"]:
            self.assertRegex(item["last_login"], pattern, item["last_login"])

    def test_head_request_has_no_body_but_keeps_length(self):
        raw = api_response(b"HEAD /api/v1/users HTTP/1.1\r\n\r\n", profile_name="tomcat9")
        text = raw.decode("utf-8")
        self.assertTrue(text.startswith("HTTP/1.1 200 OK"))
        head, _, body = text.partition("\r\n\r\n")
        self.assertEqual(body, "")
        self.assertIn("Content-Length", head)


from modules.tarpit_maze import (  # noqa: E402
    MAZE_ROOT,
    child_paths,
    is_maze_path,
    maze_config,
    maze_response,
    page_html,
)


class TarpitMazeSpec(unittest.TestCase):
    def test_prefix_gating(self):
        self.assertTrue(is_maze_path("/"))
        self.assertTrue(is_maze_path(MAZE_ROOT))
        self.assertTrue(is_maze_path(f"{MAZE_ROOT}/abc/def"))
        self.assertFalse(is_maze_path("/admin"))
        self.assertFalse(is_maze_path("/intranet-evil"))

    def test_pages_deterministic_and_infinite(self):
        first = page_html(f"{MAZE_ROOT}/abc", 8)
        second = page_html(f"{MAZE_ROOT}/abc", 8)
        self.assertEqual(first, second)
        children = child_paths(f"{MAZE_ROOT}/abc", 8)
        self.assertEqual(len(children), 8)
        for child in children:
            self.assertTrue(child.startswith(f"{MAZE_ROOT}/abc/"))

    def test_every_child_stays_in_maze(self):
        for child in child_paths(f"{MAZE_ROOT}/x", 8):
            self.assertTrue(is_maze_path(child))

    def test_maze_response_renders_html(self):
        raw = maze_response(
            b"GET /intranet/abc HTTP/1.1\r\nHost: x\r\n\r\n",
            profile_name="tomcat9",
            links_per_page=8,
        )
        text = raw.decode("utf-8")
        self.assertTrue(text.startswith("HTTP/1.1 200 OK"))
        self.assertIn("Server: Apache-Coyote/1.1", text.split("\r\n\r\n")[0])
        self.assertIn(f'href="{MAZE_ROOT}/abc/', text)

    def test_non_http_or_outside_path_returns_none(self):
        self.assertIsNone(maze_response(b"\x16\x03\x01junk"))
        self.assertIsNone(maze_response(b"GET /admin HTTP/1.1\r\n\r\n"))
        self.assertIsNone(maze_response(b"NOTAMETHOD /intranet/a HTTP/1.1\r\n\r\n"))

    def test_maze_config_bounds(self):
        links, delay = maze_config({"tarpit_maze": {"links_per_page": 999, "page_delay_ms": -5}})
        self.assertEqual(links, 64)
        self.assertEqual(delay, 0)

    def test_injection_paths_rejected(self):
        self.assertFalse(is_maze_path("/intranet/<script>alert(1)</script>"))
        self.assertFalse(is_maze_path(f"{MAZE_ROOT}/..%2f..%2fetc"))
        self.assertFalse(is_maze_path(f'{MAZE_ROOT}/x"onmouseover="y'))

    def test_links_unique_beyond_hex_chunk_limit(self):
        for count in (16, 32, 64):
            children = child_paths(f"{MAZE_ROOT}/abc", count)
            self.assertEqual(len(children), count)
            self.assertEqual(len(set(children)), count, f"non-unique links at count={count}")

    def test_head_maze_has_no_body(self):
        raw = maze_response(b"HEAD /intranet/abc HTTP/1.1\r\n\r\n", profile_name="tomcat9")
        text = raw.decode("utf-8")
        head, _, body = text.partition("\r\n\r\n")
        self.assertEqual(body, "")
        self.assertIn("Content-Length", head)


class FlaskDecoyMazeSpec(unittest.TestCase):
    def test_maze_mode_serves_endless_pages_and_alerts(self):
        from flask import Flask

        import modules.deception_alerts as deception_alerts
        from lazyc2.extensions.decoy import decoy_response

        tmp = tempfile.mkdtemp(prefix="decoy-maze-")
        patcher = mock.patch("modules.deception_alerts.ALERTS_PATH", Path(tmp) / "alerts.jsonl")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        deception_alerts.reset_state()
        self.addCleanup(deception_alerts.reset_state)

        with mock.patch(
            "modules.orchestrator_config.decoy_config",
            return_value={"mode": "maze", "operator_allowlist": "127.0.0.1"},
        ):
            app = Flask(__name__)

            @app.route("/anything")
            def _anything():
                decoy = decoy_response()
                if decoy:
                    return decoy
                return {"ok": True}

            client = app.test_client()
            response = client.get("/anything", environ_base={"REMOTE_ADDR": "9.9.9.9"})
            self.assertEqual(response.status_code, 200)
            body = response.get_data().decode("utf-8", errors="replace")
            self.assertIn("Corp Intranet", body)
            self.assertIn('href="/intranet/', body)

            deadline = time.time() + 3.0
            rows = []
            while time.time() < deadline:
                try:
                    text = (Path(tmp) / "alerts.jsonl").read_text()
                except OSError:
                    text = ""
                rows = [json.loads(line) for line in text.splitlines() if line.strip()]
                if any(row.get("layer") == "decoy" for row in rows):
                    break
                time.sleep(0.05)
            self.assertTrue(any(row.get("layer") == "decoy" and row.get("peer") == "9.9.9.9" for row in rows))

    def test_crawler_burst_collapses_into_one_alert(self):
        from flask import Flask

        import modules.deception_alerts as deception_alerts
        from lazyc2.extensions.decoy import decoy_response

        tmp = tempfile.mkdtemp(prefix="decoy-flood-")
        patcher = mock.patch("modules.deception_alerts.ALERTS_PATH", Path(tmp) / "alerts.jsonl")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        deception_alerts.reset_state()
        self.addCleanup(deception_alerts.reset_state)

        with mock.patch(
            "modules.orchestrator_config.decoy_config",
            return_value={"mode": "maze", "operator_allowlist": "127.0.0.1"},
        ):
            app = Flask(__name__)

            @app.route("/anything")
            def _anything():
                decoy = decoy_response()
                if decoy:
                    return decoy
                return {"ok": True}

            client = app.test_client()
            for path in ("/anything?q=a", "/anything?q=b", "/anything?q=c", "/anything?q=d", "/anything?q=e"):
                client.get(path, environ_base={"REMOTE_ADDR": "9.9.9.9"})
            rows = [json.loads(line) for line in (Path(tmp) / "alerts.jsonl").read_text().splitlines() if line.strip()]
            self.assertEqual(len(rows), 1, "cooldown must collapse a same-peer crawl burst")


if __name__ == "__main__":
    unittest.main()
