"""Identity-diff contract for two recorded HTTP exchanges.

The comparison answers one narrow question during an authorized test: given
the same request sent with two different sessions, did the response change?
It never assigns a vulnerability verdict, never returns credential values and
never fetches the target again.

Bodies are bounded to 1 MiB each, decoded when the response says how, and
compared structurally for JSON. Incomplete or rewritten captures are reported
as limitations instead of being compared as partial content.
"""

from __future__ import annotations

import gzip
import json
import zlib
from collections.abc import Mapping
from typing import Any

MAX_BODY_BYTES = 1_048_576
MAX_CHANGED_FIELDS = 20
MAX_FIELD_NAME_CHARS = 64
CREDENTIAL_HEADERS = frozenset({"authorization", "cookie", "x-api-key"})
_MISSING = object()


def _header_map(headers: object) -> dict[str, str]:
    """Return lowercase header names mapped to stripped values."""
    if not isinstance(headers, Mapping):
        return {}
    return {str(key).strip().lower(): str(value).strip() for key, value in headers.items()}


def _request_head(payload: Mapping[str, Any]) -> tuple[str, str]:
    """Split the recorded request line into method and URL."""
    head = str(payload.get("req_head", "") or "").strip()
    method, _, url = head.partition(" ")
    return method.upper(), url.strip()


def _decode_body(raw: object, headers: Mapping[str, str], part: str, limitations: list[str]) -> str | None:
    """Decode one body within the size cap, reporting why it cannot be compared."""
    if raw is None:
        limitations.append(f"{part} body was not captured")
        return None
    data = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8", "replace")
    data = bytes(data)
    declared = headers.get("content-length", "").strip()
    if declared:
        try:
            declared_length = int(declared)
        except ValueError:
            limitations.append(f"{part} declares an invalid Content-Length; capture may be rewritten")
            return None
        if declared_length != len(data):
            limitations.append(
                f"{part} body length differs from its declared Content-Length; capture may be rewritten or incomplete"
            )
            return None
    if headers.get("upgrade") or "upgrade" in headers.get("connection", "").lower():
        limitations.append(f"{part} involved a protocol upgrade; stream bodies are not compared")
        return None
    if len(data) > MAX_BODY_BYTES:
        limitations.append(f"{part} body exceeds 1 MiB; not compared")
        return None
    encoding = headers.get("content-encoding", "").lower().strip()
    try:
        if encoding in ("gzip", "x-gzip"):
            data = gzip.decompress(data)
        elif encoding == "deflate":
            data = zlib.decompress(data)
        elif encoding == "br":
            try:
                import brotli

                data = brotli.decompress(data)
            except ImportError:
                limitations.append(f"{part} body uses brotli and the decoder is unavailable; not compared")
                return None
        elif encoding:
            limitations.append(f"{part} body uses unsupported encoding '{encoding}'; not compared")
            return None
    except Exception:
        limitations.append(f"{part} body could not be decoded; not compared")
        return None
    if len(data) > MAX_BODY_BYTES:
        limitations.append(f"{part} decoded body exceeds 1 MiB; not compared")
        return None
    return data.decode("utf-8", "replace")


def _load_json(text: str) -> object:
    """Parse JSON text, returning a sentinel when it is not JSON."""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return _MISSING


def _equal_bodies(left: str, right: str) -> bool:
    """Compare two bodies, ignoring JSON whitespace and key order."""
    parsed_left = _load_json(left)
    parsed_right = _load_json(right)
    if parsed_left is not _MISSING and parsed_right is not _MISSING:
        return parsed_left == parsed_right
    return left == right


def _changed_fields(left: str, right: str) -> tuple[list[str], bool]:
    """Return changed top-level JSON field names, capped, and a truncation flag."""
    parsed_left = _load_json(left)
    parsed_right = _load_json(right)
    if not isinstance(parsed_left, dict) or not isinstance(parsed_right, dict):
        return [], False
    names: list[str] = []
    for key in list(parsed_left) + [key for key in parsed_right if key not in parsed_left]:
        if parsed_left.get(key, _MISSING) != parsed_right.get(key, _MISSING):
            names.append(str(key))
    rendered: list[str] = []
    shortened = False
    for name in names[:MAX_CHANGED_FIELDS]:
        if len(name) > MAX_FIELD_NAME_CHARS:
            rendered.append(name[: MAX_FIELD_NAME_CHARS - 3] + "...")
            shortened = True
        else:
            rendered.append(name)
    return rendered, len(names) > MAX_CHANGED_FIELDS or shortened


def _credential_state(baseline_headers: Mapping[str, str], comparison_headers: Mapping[str, str]) -> str:
    """Classify credential headers without exposing any value."""
    baseline = {key: value for key, value in baseline_headers.items() if key in CREDENTIAL_HEADERS}
    comparison = {key: value for key, value in comparison_headers.items() if key in CREDENTIAL_HEADERS}
    if not baseline and not comparison:
        return "not_observed"
    return "same" if baseline == comparison else "different"


def _non_credential_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Return headers except credentials, for request equality."""
    return {key: value for key, value in headers.items() if key not in CREDENTIAL_HEADERS}


def diff_payloads(baseline: Mapping[str, Any], comparison: Mapping[str, Any]) -> dict[str, Any]:
    """Compare two recorded exchanges without returning header values.

    Args:
        baseline: Exchange captured with the owning session.
        comparison: Exchange captured with the other session.

    Returns:
        Mapping with status codes, request equality, credential state,
        response body equality, changed top-level JSON fields and limitations.
    """
    limitations: list[str] = []
    method_a, url_a = _request_head(baseline)
    method_b, url_b = _request_head(comparison)
    req_headers_a = _header_map(baseline.get("req_headers"))
    req_headers_b = _header_map(comparison.get("req_headers"))
    resp_headers_a = _header_map(baseline.get("resp_headers"))
    resp_headers_b = _header_map(comparison.get("resp_headers"))
    req_body_a = _decode_body(baseline.get("req_body"), req_headers_a, "baseline request", limitations)
    req_body_b = _decode_body(comparison.get("req_body"), req_headers_b, "comparison request", limitations)
    resp_body_a = _decode_body(baseline.get("resp_body"), resp_headers_a, "baseline response", limitations)
    resp_body_b = _decode_body(comparison.get("resp_body"), resp_headers_b, "comparison response", limitations)
    status_a = int(baseline.get("status", 0) or 0)
    status_b = int(comparison.get("status", 0) or 0)
    if not status_a or not status_b:
        limitations.append("one side has no response status (incomplete evidence)")
    if method_a != method_b or url_a != url_b:
        limitations.append("method or URL differs; this is not the same request")
    if _non_credential_headers(req_headers_a) != _non_credential_headers(req_headers_b):
        limitations.append("non-credential request headers differ")
    if req_body_a is None or req_body_b is None:
        request_matches = False
    else:
        request_matches = (
            method_a == method_b
            and url_a == url_b
            and _non_credential_headers(req_headers_a) == _non_credential_headers(req_headers_b)
            and req_body_a == req_body_b
        )
    credentials = _credential_state(req_headers_a, req_headers_b)
    if credentials == "different":
        limitations.append("different credentials do not prove different users; a session may have expired")
    body_equal: bool | None
    changed_fields: list[str] = []
    fields_truncated = False
    if resp_body_a is None or resp_body_b is None:
        body_equal = None
    else:
        body_equal = _equal_bodies(resp_body_a, resp_body_b)
        changed_fields, fields_truncated = _changed_fields(resp_body_a, resp_body_b)
    if not request_matches:
        limitations.append("body equality is omitted as an authorization signal when the requests differ")
    limitations.append("two HTTP 200 responses are not proof of unauthorized access")
    limitations.append("establish account identity, resource ownership and expected permissions separately")
    return {
        "baseline_status": status_a,
        "comparison_status": status_b,
        "request_matches": bool(request_matches),
        "credentials": credentials,
        "body_equal": body_equal,
        "changed_json_fields": changed_fields,
        "fields_truncated": fields_truncated,
        "limitations": limitations,
    }


def _recorder():
    """Return the shared recorder or a fresh one on its default directory."""
    from modules import lazy_proxy

    return lazy_proxy.shared_recorder()


def diff_recorded(recorder, baseline_exchange: str, comparison_exchange: str) -> dict[str, Any]:
    """Compare two recorder exchange ids.

    Args:
        recorder: A ``TrafficRecorder`` instance.
        baseline_exchange: Recorder exchange id captured with the owning session.
        comparison_exchange: Recorder exchange id captured with the other session.

    Returns:
        The :func:`diff_payloads` result plus both exchange ids.
    """
    baseline = recorder.get_body(baseline_exchange)
    comparison = recorder.get_body(comparison_exchange)
    baseline = dict(baseline)
    comparison = dict(comparison)
    baseline["req_body"] = recorder.get_raw_body(baseline_exchange, "req")
    baseline["resp_body"] = recorder.get_raw_body(baseline_exchange, "resp")
    comparison["req_body"] = recorder.get_raw_body(comparison_exchange, "req")
    comparison["resp_body"] = recorder.get_raw_body(comparison_exchange, "resp")
    result = diff_payloads(baseline, comparison)
    result["baseline_id"] = baseline_exchange
    result["comparison_id"] = comparison_exchange
    return result


def diff_task_identity(task_id: str, baseline_digest: str, comparison_digest: str) -> dict[str, Any]:
    """Compare two captured exchanges of one loop task by traffic digest.

    Args:
        task_id: Loop task owning both traffic records.
        baseline_digest: Traffic digest captured with the owning session.
        comparison_digest: Traffic digest captured with the other session.

    Returns:
        The :func:`diff_recorded` result, keyed by the traffic digests.

    Raises:
        KeyError: A digest is unknown or is not a proxy exchange.
    """
    from modules.lazy_loop import TrafficLog

    traffic = TrafficLog(task_id)
    exchanges: list[str] = []
    for digest in (baseline_digest, comparison_digest):
        record = traffic.get(digest)
        if record is None:
            raise KeyError(f"unknown traffic digest: {digest}")
        exchange_id = str((record.get("meta") or {}).get("exchange_id", ""))
        if not exchange_id:
            raise KeyError(f"traffic digest is not a proxy exchange: {digest}")
        exchanges.append(exchange_id)
    result = diff_recorded(_recorder(), exchanges[0], exchanges[1])
    result["baseline_id"] = baseline_digest
    result["comparison_id"] = comparison_digest
    return result
