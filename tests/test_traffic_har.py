"""HAR export contract for recorded proxy traffic."""

from __future__ import annotations

import json
import stat

from modules.traffic_recorder import TrafficRecorder


def _recorder(tmp_path) -> TrafficRecorder:
    recorder = TrafficRecorder(tmp_path / "traffic")
    recorder.record(
        "GET",
        "https://app.test/search?q=one&x=2",
        status=200,
        resp_body=b'{"ok": true}',
        content_type="application/json",
        req_headers={"Authorization": "Bearer super-secret", "X-Custom": "keep", "Content-Type": "application/json"},
        resp_headers={"Set-Cookie": "sid=secret", "Content-Type": "application/json"},
        task="t0001",
    )
    recorder.record(
        "POST",
        "https://app.test/api",
        status=201,
        req_body=b'{"name": "x"}',
        resp_body=b"created",
        content_type="text/plain",
        req_headers={"Content-Type": "application/json"},
        task="t0002",
    )
    return recorder


def test_build_har_entries_and_query_string(tmp_path):
    har = _recorder(tmp_path).build_har()
    entries = har["log"]["entries"]
    assert har["log"]["version"] == "1.2"
    assert len(entries) == 2
    first = entries[0]
    assert first["request"]["method"] == "GET"
    assert first["request"]["queryString"] == [{"name": "q", "value": "one"}, {"name": "x", "value": "2"}]
    assert first["response"]["status"] == 200
    assert first["response"]["content"]["text"] == '{"ok": true}'
    assert first["_task"] == "t0001"


def test_har_redacts_credential_headers_by_default(tmp_path):
    entry = _recorder(tmp_path).build_har()["log"]["entries"][0]
    headers = {row["name"].lower(): row["value"] for row in entry["request"]["headers"]}
    assert headers["authorization"] == "[redacted]"
    assert headers["x-custom"] == "keep"
    response_headers = {row["name"].lower(): row["value"] for row in entry["response"]["headers"]}
    assert response_headers["set-cookie"] == "[redacted]"
    raw = _recorder(tmp_path).build_har(redact=False)["log"]["entries"][0]
    raw_headers = {row["name"].lower(): row["value"] for row in raw["request"]["headers"]}
    assert raw_headers["authorization"] == "Bearer super-secret"


def test_har_task_filter_and_request_post_data(tmp_path):
    har = _recorder(tmp_path).build_har(task="t0002")
    entries = har["log"]["entries"]
    assert len(entries) == 1
    assert entries[0]["request"]["method"] == "POST"
    assert entries[0]["request"]["postData"]["mimeType"] == "application/json"
    assert entries[0]["request"]["postData"]["text"] == '{"name": "x"}'


def test_export_har_writes_a_private_json_file(tmp_path):
    recorder = _recorder(tmp_path)
    destination = tmp_path / "out" / "traffic.har"
    result = recorder.export_har(destination)
    assert result["entries"] == 2
    payload = json.loads(destination.read_text(encoding="utf-8"))
    assert len(payload["log"]["entries"]) == 2
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_har_limit_caps_entries(tmp_path):
    har = _recorder(tmp_path).build_har(limit=1)
    assert len(har["log"]["entries"]) == 1
