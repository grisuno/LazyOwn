"""Decoy API: fake internal endpoints that answer like the real thing.

Capa 2 of the deception doctrine: perimeter decoys that make an
attacker — or an autonomous agent — believe it found a working
internal API. Requests to a masquerade sinkhole port matching the
fake routes get plausible JSON (users, tokens, health, docs) built
deterministically from the path, so the response set is stable and
harvestable for the attacker's activity log. Unknown paths answer
``None`` so the caller falls back to the masquerade profile or the
tarpit maze.

Responses carry no truth about the real machine: every value is
derived from a hash of the request path.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from core.masquerade_profiles import render_raw_response, resolve_profile

_BODY_CAP_BYTES = 65536

_ROUTES = (
    "/health",
    "/api/v1/users",
    "/api/v1/tokens",
    "/api/v1/services",
    "/api/v1/internal/deploy-keys",
    "/metrics",
)


def _digest(text: str, length: int = 12) -> str:
    """Return a stable short digest of ``text``."""
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:length]


def _fake_timestamp(seed: str, day_offset: int = 0) -> str:
    """Return a plausible, valid ISO-8601 timestamp from a digest.

    Args:
        seed: Digest string driving the clock fields.
        day_offset: Day-of-month adjustment.

    Returns:
        A ``YYYY-MM-DDTHH:MM:SSZ`` string every parser accepts (invalid
        clocks would fingerprint the decoy instantly).
    """
    hour = int(seed[0:2], 16) % 24
    minute = int(seed[2:4], 16) % 60
    second = int(seed[4:6], 16) % 60
    day = (int(seed[6:8], 16) % 27) + 1
    return f"2026-11-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}Z"


def _fake_user(index: int, seed: str) -> dict[str, Any]:
    """Build one fake user row.

    Args:
        index: Row index (for stable naming).
        seed: Path-derived seed.

    Returns:
        A plausible internal-directory user mapping.
    """
    names = ("svc_backup", "ops_deploy", "it_admin", "dev_jenkins", "hr_portal", "db_replicator")
    name = names[index % len(names)]
    return {
        "id": 100 + index,
        "username": f"{name}{(index // len(names)) or ''}",
        "email": f"{name}@corp.internal",
        "role": "operator" if index % 3 == 0 else "service",
        "last_login": _fake_timestamp(seed + str(index)),
    }


def _payload_for(path: str) -> dict[str, Any] | None:
    """Return the fake JSON payload for one route path.

    Args:
        path: Request path (query string stripped by caller).

    Returns:
        The payload mapping, or ``None`` for unknown routes.
    """
    seed = _digest(path)
    if path == "/health":
        return {
            "status": "ok",
            "version": "1.14.3",
            "uptime_sec": 100000 + int(_digest(path, 6), 16),
            "node": f"app-{seed[:4]}",
        }
    if path == "/metrics":
        return {
            "requests_total": int(_digest(path, 6), 16) % 90000,
            "errors_total": int(_digest(path, 4), 16) % 300,
            "latency_p95_ms": 20 + int(_digest(path, 3), 16) % 200,
        }
    if path == "/api/v1/users":
        return {"total": 6, "page": 1, "per_page": 6, "items": [_fake_user(index, seed) for index in range(6)]}
    if path == "/api/v1/tokens":
        return {
            "total": 3,
            "items": [
                {
                    "id": f"tok-{seed[:6]}",
                    "kind": "deploy",
                    "created": "2026-10-02",
                    "expires": "2027-10-02",
                    "scope": "internal",
                },
                {
                    "id": f"tok-{seed[:6]}b",
                    "kind": "backup",
                    "created": "2026-08-19",
                    "expires": "2027-08-19",
                    "scope": "readonly",
                },
                {
                    "id": f"tok-{seed[:6]}c",
                    "kind": "service",
                    "created": "2026-01-07",
                    "expires": "2027-01-07",
                    "scope": "service",
                },
            ],
        }
    if path == "/api/v1/services":
        return {
            "total": 4,
            "items": [
                {
                    "name": "deploy-api",
                    "host": f"10.20.{int(_digest(path, 2), 16) % 250}.11",
                    "port": 8443,
                    "status": "healthy",
                },
                {
                    "name": "backup-runner",
                    "host": f"10.20.{int(_digest(path, 2), 16) % 250}.12",
                    "port": 9090,
                    "status": "healthy",
                },
                {
                    "name": "vault",
                    "host": f"10.20.{int(_digest(path, 2), 16) % 250}.13",
                    "port": 8200,
                    "status": "healthy",
                },
                {
                    "name": "artifacts",
                    "host": f"10.20.{int(_digest(path, 2), 16) % 250}.14",
                    "port": 8081,
                    "status": "degraded",
                },
            ],
        }
    if path == "/api/v1/internal/deploy-keys":
        return {
            "total": 2,
            "items": [
                {
                    "id": f"key-{seed[:6]}",
                    "kind": "ssh",
                    "label": "staging deploy",
                    "fingerprint": f"SHA256:{seed.upper()}",
                },
                {
                    "id": f"key-{seed[:6]}b",
                    "kind": "aws",
                    "label": "legacy ro key",
                    "hint": "AKIA****" + seed[:4].upper(),
                },
            ],
        }
    return None


def match(path: str) -> bool:
    """Return whether a request path is a decoy API route.

    Args:
        path: Request path without query string.

    Returns:
        True when the path is served by the fake API.
    """
    return path in _ROUTES


def routes() -> tuple[str, ...]:
    """Return every decoy API route path."""
    return _ROUTES


def api_response(
    request_head: bytes,
    profile_name: str = "",
    latency_ms: int = 0,
) -> bytes | None:
    """Render a full HTTP response for a decoy API hit.

    Args:
        request_head: Raw request head bytes (method line used).
        profile_name: Masquerade profile whose presentation wraps the
            response (``Server`` header, error style).
        latency_ms: Extra artificial delay hint (advisory; the caller
            applies the delay before sending).

    Returns:
        The raw response bytes, or ``None`` when the request is not an
        HTTP request for a known route (caller falls back).
    """
    first_line = request_head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
    parts = first_line.split(" ")
    if len(parts) < 2 or parts[0].upper() not in ("GET", "HEAD", "POST", "OPTIONS"):
        return None
    method = parts[0].upper()
    target = parts[1]
    path = target.split("?", 1)[0].split("#", 1)[0]
    payload = _payload_for(path)
    if payload is None:
        return None
    head_only = method == "HEAD"
    if method == "OPTIONS":
        body = ""
        extra_headers = [("Allow", "GET, HEAD, OPTIONS")]
        status = 204
    elif method == "POST":
        body = json.dumps({"accepted": True, "ticket": f"req-{_digest(first_line)}"}, indent=2)
        extra_headers = [("Location", path)]
        status = 202
    else:
        body = json.dumps(payload, indent=2)
        extra_headers = [
            ("Content-Type", "application/json"),
            ("X-Request-Id", f"req-{_digest(first_line)}"),
        ]
        status = 200
    profile = resolve_profile(profile_name)
    if latency_ms > 0:
        time.sleep(min(60_000, latency_ms) / 1000.0)
    if status == 204 and not body:
        return render_raw_response(profile, status, extra_headers=extra_headers, body="", when=time.time())
    return render_raw_response(
        profile,
        status,
        extra_headers=extra_headers,
        body=body,
        when=time.time(),
        head_only=head_only,
    )


def latency_hint(config: dict[str, Any]) -> int:
    """Return the configured decoy API latency in milliseconds.

    Args:
        config: Resolved ``masquerade.proxy`` mapping.

    Returns:
        Bounded latency value (>= 0).
    """
    sub = config.get("decoy_api") or {}
    try:
        return max(0, min(60_000, int(sub.get("latency_ms", 0) or 0)))
    except (TypeError, ValueError):
        return 0
