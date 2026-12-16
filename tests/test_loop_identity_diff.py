"""Identity-diff contracts for authorization-test traffic."""

from __future__ import annotations

import gzip
import json

from modules.loop.identity_diff import diff_payloads, diff_recorded
from modules.traffic_recorder import TrafficRecorder


def _exchange(
    *,
    url: str = "https://app.test/api/users/7",
    method: str = "GET",
    req_headers: dict | None = None,
    req_body: str = "",
    status: int = 200,
    resp_headers: dict | None = None,
    resp_body: str = '{"id": 7, "role": "user"}',
) -> dict:
    return {
        "req_head": f"{method} {url}",
        "req_headers": req_headers or {"Accept": "application/json"},
        "req_body": req_body,
        "status": status,
        "resp_headers": resp_headers or {"Content-Type": "application/json"},
        "resp_body": resp_body,
    }


def test_same_request_with_different_session_reports_credential_change():
    baseline = _exchange(req_headers={"Accept": "application/json", "Cookie": "sid=owner-secret"})
    comparison = _exchange(req_headers={"Accept": "application/json", "Cookie": "sid=other-secret"})
    result = diff_payloads(baseline, comparison)
    assert result["request_matches"] is True
    assert result["credentials"] == "different"
    assert result["body_equal"] is True
    serialized = json.dumps(result)
    assert "owner-secret" not in serialized
    assert "other-secret" not in serialized


def test_not_observed_when_neither_request_carries_credentials():
    result = diff_payloads(_exchange(), _exchange())
    assert result["credentials"] == "not_observed"


def test_json_body_equality_ignores_whitespace_and_key_order():
    baseline = _exchange(resp_body='{"id": 7, "role": "admin", "nested": {"a": 1, "b": 2}}')
    comparison = _exchange(resp_body='{\n  "nested": {"b": 2, "a": 1},\n  "role": "admin",\n  "id": 7\n}')
    result = diff_payloads(baseline, comparison)
    assert result["body_equal"] is True
    assert result["changed_json_fields"] == []


def test_changed_json_fields_are_names_only_and_bounded():
    many = {f"field{i}": i for i in range(30)}
    baseline = _exchange(resp_body=json.dumps(many))
    comparison = _exchange(resp_body=json.dumps({f"field{i}": i + 1 for i in range(30)}))
    result = diff_payloads(baseline, comparison)
    assert result["body_equal"] is False
    assert len(result["changed_json_fields"]) == 20
    assert result["fields_truncated"] is True


def test_different_url_is_not_the_same_request():
    result = diff_payloads(_exchange(), _exchange(url="https://app.test/api/users/8"))
    assert result["request_matches"] is False
    assert any("differs" in item for item in result["limitations"])


def test_missing_response_body_yields_no_body_verdict():
    result = diff_payloads(_exchange(), _exchange(resp_body=None))
    assert result["body_equal"] is None
    assert any("response body" in item for item in result["limitations"])


def test_gzip_response_is_decoded_before_comparison():
    body = gzip.compress(b'{"role": "admin"}')
    baseline = _exchange(resp_headers={"Content-Encoding": "gzip"}, resp_body=body)
    comparison = _exchange(resp_body='{"role": "admin"}')
    result = diff_payloads(baseline, comparison)
    assert result["body_equal"] is True


def test_oversized_body_is_a_limitation_not_a_partial_compare():
    result = diff_payloads(_exchange(resp_body="x" * 1_100_000), _exchange(resp_body="x" * 1_100_000))
    assert result["body_equal"] is None
    assert any("1 MiB" in item for item in result["limitations"])


class _FakeRecorder:
    def __init__(self, bodies: dict[str, dict], raw: dict[tuple[str, str], bytes]):
        self._bodies = bodies
        self._raw = raw

    def get_body(self, exchange_id: str) -> dict:
        return dict(self._bodies[exchange_id])

    def get_raw_body(self, exchange_id: str, part: str = "resp") -> bytes:
        return self._raw[(exchange_id, part)]


def test_diff_recorded_uses_raw_bodies_and_keeps_exchange_ids():
    bodies = {
        "a": {"req_head": "GET https://app.test/x", "status": 200, "req_headers": {}, "resp_headers": {}},
        "b": {"req_head": "GET https://app.test/x", "status": 200, "req_headers": {}, "resp_headers": {}},
    }
    raw = {("a", "req"): b"", ("a", "resp"): b'{"ok": true}', ("b", "req"): b"", ("b", "resp"): b'{"ok":true}'}
    result = diff_recorded(_FakeRecorder(bodies, raw), "a", "b")
    assert result["baseline_id"] == "a"
    assert result["comparison_id"] == "b"
    assert result["body_equal"] is True


def test_traffic_recorder_raw_body_round_trips_bytes(tmp_path):
    recorder = TrafficRecorder(tmp_path)
    exchange = recorder.record(
        "POST",
        "https://app.test/api",
        status=201,
        req_body=b"\x00raw-request",
        resp_body=b"\x1f\x8bresponse",
    )
    assert recorder.get_raw_body(exchange.exchange_id, "req") == b"\x00raw-request"
    assert recorder.get_raw_body(exchange.exchange_id, "resp") == b"\x1f\x8bresponse"


def test_declared_content_length_mismatch_is_a_limitation():
    baseline = _exchange(resp_headers={"Content-Length": "999"}, resp_body='{"ok": true}')
    comparison = _exchange(resp_headers={"Content-Length": "999"}, resp_body='{"ok": true}')
    result = diff_payloads(baseline, comparison)
    assert result["body_equal"] is None
    assert any("Content-Length" in item for item in result["limitations"])


def test_protocol_upgrade_stream_is_not_compared():
    baseline = _exchange(resp_headers={"Upgrade": "websocket", "Connection": "Upgrade"}, resp_body="")
    comparison = _exchange(resp_headers={"Upgrade": "websocket", "Connection": "Upgrade"}, resp_body="")
    result = diff_payloads(baseline, comparison)
    assert result["body_equal"] is None
    assert any("upgrade" in item for item in result["limitations"])


def test_long_changed_field_names_are_shortened_and_flagged():
    name = "field_" + "x" * 100
    baseline = _exchange(resp_body=json.dumps({name: 1}))
    comparison = _exchange(resp_body=json.dumps({name: 2}))
    result = diff_payloads(baseline, comparison)
    assert result["fields_truncated"] is True
    assert result["changed_json_fields"][0].endswith("...")
    assert len(result["changed_json_fields"][0]) <= 64


def test_binary_request_body_is_measured_before_text_decoding():
    headers = {"Content-Length": "2"}
    result = diff_payloads(
        _exchange(req_headers=headers, req_body=b"\x00\xff"),
        _exchange(req_headers=headers, req_body=b"\x00\xff"),
    )
    assert result["request_matches"] is True
    assert not any("Content-Length" in item for item in result["limitations"])


def test_missing_status_is_reported_as_incomplete_evidence():
    result = diff_payloads(_exchange(status=0), _exchange())
    assert any("incomplete evidence" in item for item in result["limitations"])
