"""Real EDR alert ingestion for the Big-3 vendors.

Polls Microsoft Defender for Endpoint, CrowdStrike Falcon and SentinelOne
REST APIs, normalizes their alerts into the shared ``detection_events.jsonl``
schema consumed by :mod:`modules.loop.ttp_metrics`, and tags every event with
vendor plus campaign attribution (``task_id``/``persona``) so ten parallel
persona tasks on one range stay individually measurable.

Credentials come from ``orchestrator.edr.apis.<vendor>`` or the environment,
never hardcoded. Pure HTTP reads: no agent deployment, no target execution.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl
from modules import orchestrator_config
from modules.loop import paths

DETECTION_EVENTS_FILE = "detection_events.jsonl"
EDR_SOURCE = "edr_alerts"
ALERTS_PATH = Path("sessions") / "edr" / "alerts"
MDE_TOKEN_URL = "https://login.microsoftonline.com/{tenant}/oauth2/token"
MDE_ALERTS_URL = "https://api.securitycenter.windows.com/api/alerts"
FALCON_TOKEN_URL = "https://api.crowdstrike.com/oauth2/token"
FALCON_ALERTS_URL = "https://api.crowdstrike.com/detectionSummaries"
SENTINELONE_ALERTS_URL = "https://{domain}/api/v2/alerts"
DEFAULT_LIMIT = 100
MAX_LIMIT = 1000
DEFAULT_TIMEOUT_SEC = 60
_VENDORS = ("mde", "falcon", "sentinelone")
_VENDOR_NAMES = {
    "mde": "microsoft_defender",
    "falcon": "crowdstrike_falcon",
    "sentinelone": "sentinelone",
}
_PROFILE_TO_VENDOR = {"defender": "mde", "falcon": "falcon", "sentinelone": "sentinelone"}


class EdrAlertsError(Exception):
    """Raised when one vendor alert pull cannot be completed."""


def _vendor_config(vendor: str) -> dict[str, str]:
    """Read one vendor's API credentials from orchestrator.edr.apis."""
    config = orchestrator_config.edr_config()
    apis = config.get("apis") or {}
    if not isinstance(apis, dict):
        apis = {}
    section = apis.get(vendor) or {}
    if not isinstance(section, dict):
        section = {}
    return {str(key): str(value) for key, value in section.items() if value}


def _resolve_credentials(vendor: str) -> dict[str, str]:
    """Resolve vendor credentials from config then environment, fail-soft."""
    creds = dict(_vendor_config(vendor))
    env_map = {
        "mde": {"tenant_id": "LAZYOWN_MDE_TENANT", "client_id": "LAZYOWN_MDE_CLIENT", "client_secret": "LAZYOWN_MDE_SECRET"},
        "falcon": {"client_id": "LAZYOWN_FALCON_CLIENT", "client_secret": "LAZYOWN_FALCON_SECRET"},
        "sentinelone": {"domain": "LAZYOWN_SENTINEL_DOMAIN", "api_token": "LAZYOWN_SENTINEL_TOKEN"},
    }
    import os

    for key, env_name in env_map.get(vendor, {}).items():
        if not creds.get(key):
            creds[key] = os.environ.get(env_name, "")
    return creds


def _fetch_json(url: str, headers: dict[str, str] | None = None, data: bytes | None = None, timeout: int = DEFAULT_TIMEOUT_SEC) -> Any:
    """Perform one HTTP request and parse the JSON body (patchable in tests)."""
    request = urllib.request.Request(url, headers=headers or {}, data=data)
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        payload = json.loads(response.read().decode("utf-8"))
    return payload


def _mde_token(creds: dict[str, str]) -> str:
    """Acquire an Azure AD client-credentials token for MDE."""
    tenant = creds.get("tenant_id", "")
    client_id = creds.get("client_id", "")
    client_secret = creds.get("client_secret", "")
    if not (tenant and client_id and client_secret):
        raise EdrAlertsError("mde needs tenant_id, client_id and client_secret")
    form = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
    )
    token_payload = _fetch_json(MDE_TOKEN_URL.format(tenant=tenant), headers={"Content-Type": "application/x-www-form-urlencoded"}, data=form.encode("utf-8"))
    return str(token_payload.get("access_token", "") or "")


def _falcon_token(creds: dict[str, str]) -> str:
    """Acquire a CrowdStrike OAuth bearer token."""
    client_id = creds.get("client_id", "")
    client_secret = creds.get("client_secret", "")
    if not (client_id and client_secret):
        raise EdrAlertsError("falcon needs client_id and client_secret")
    form = urllib.parse.urlencode({"client_id": client_id, "client_secret": client_secret})
    token_payload = _fetch_json(FALCON_TOKEN_URL, headers={"Content-Type": "application/x-www-form-urlencoded"}, data=form.encode("utf-8"))
    return str(token_payload.get("access_token", "") or "")


def _poll_mde(token: str, limit: int) -> list[dict[str, Any]]:
    """Pull MDE alerts and normalize each into the detection schema."""
    url = f"{MDE_ALERTS_URL}?$top={limit}"
    payload = _fetch_json(url, headers={"Authorization": f"Bearer {token}"})
    rows = payload.get("value") if isinstance(payload, dict) else payload
    alerts: list[dict[str, Any]] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        alerts.append(_normalize_mde(raw))
    return alerts


def _poll_falcon(token: str, limit: int) -> list[dict[str, Any]]:
    """Pull Falcon detection summaries and normalize each."""
    url = f"{FALCON_ALERTS_URL}?limit={limit}"
    payload = _fetch_json(url, headers={"Authorization": f"Bearer {token}"})
    rows = payload.get("resources") if isinstance(payload, dict) else payload
    alerts: list[dict[str, Any]] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        alerts.append(_normalize_falcon(raw))
    return alerts


def _poll_sentinelone(token: str, limit: int, domain: str) -> list[dict[str, Any]]:
    """Pull SentinelOne alerts and normalize each."""
    url = SENTINELONE_ALERTS_URL.format(domain=domain) + f"?limit={limit}"
    payload = _fetch_json(url, headers={"Authorization": f"Bearer {token}"})
    rows = payload.get("data") if isinstance(payload, dict) else payload
    alerts: list[dict[str, Any]] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        alerts.append(_normalize_sentinelone(raw))
    return alerts


def _normalize_mde(raw: dict[str, Any]) -> dict[str, Any]:
    """Map one MDE alert into the shared detection-event schema."""
    import time

    ts = raw.get("timestamp") or raw.get("lastUpdatedTime") or time.time()
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        ts = 0.0
    host = raw.get("deviceName") or raw.get("machine") or raw.get("deviceId") or ""
    return {
        "ts": ts,
        "type": "detection",
        "source": EDR_SOURCE,
        "vendor": "mde",
        "rule_id": str(raw.get("id", "") or raw.get("detectionId", "") or ""),
        "sigma": str(raw.get("title", "") or raw.get("alertType", "") or ""),
        "severity": str(raw.get("severity", "medium") or "medium"),
        "host": str(host or ""),
        "trigger": str(raw.get("alertType", "") or raw.get("title", "") or ""),
        "count": 1,
    }


def _normalize_falcon(raw: dict[str, Any]) -> dict[str, Any]:
    """Map one Falcon detection summary into the shared detection schema."""
    import time

    ts = raw.get("timestamp") or time.time()
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        ts = 0.0
    device = raw.get("device_id") or ""
    entity = raw.get("entity")
    if isinstance(entity, list) and entity:
        first = entity[0]
        if isinstance(first, dict):
            device = first.get("device_id", device) or device
    return {
        "ts": ts,
        "type": "detection",
        "source": EDR_SOURCE,
        "vendor": "falcon",
        "rule_id": str(raw.get("cid", "") or raw.get("id", "") or ""),
        "sigma": str(raw.get("rule_name", "") or raw.get("query", "") or ""),
        "severity": str(raw.get("severity", "medium") or "medium"),
        "host": str(device or ""),
        "trigger": str(raw.get("rule_name", "") or ""),
        "count": 1,
    }


def _normalize_sentinelone(raw: dict[str, Any]) -> dict[str, Any]:
    """Map one SentinelOne alert into the shared detection schema."""
    import time

    ts = raw.get("created_at") or raw.get("last_incident_time") or time.time()
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        ts = 0.0
    return {
        "ts": ts,
        "type": "detection",
        "source": EDR_SOURCE,
        "vendor": "sentinelone",
        "rule_id": str(raw.get("id", "") or ""),
        "sigma": str(raw.get("name", "") or raw.get("alert_name", "") or ""),
        "severity": str(raw.get("severity", "medium") or "medium"),
        "host": str(raw.get("device_id", "") or raw.get("device_name", "") or ""),
        "trigger": str(raw.get("alert_name", "") or raw.get("name", "") or ""),
        "count": 1,
    }


_NORMALIZERS = {"mde": _normalize_mde, "falcon": _normalize_falcon, "sentinelone": _normalize_sentinelone}


def poll_alerts(
    vendor: str,
    *,
    limit: int = DEFAULT_LIMIT,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    attribution: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Poll one vendor API and return normalized, attributed alerts.

    Args:
        vendor: Catalogue vendor key (``mde``, ``falcon`` or ``sentinelone``).
        limit: Maximum alerts to pull (clamped to :data:`MAX_LIMIT`).
        timeout_sec: HTTP timeout in seconds.
        attribution: Optional ``task_id``/``persona`` tags applied to every alert.

    Returns:
        List of detection-event mappings tagged with ``vendor`` and the
        requested attribution.

    Raises:
        EdrAlertsError: Unknown vendor or missing credentials.
    """
    key = str(vendor or "").strip().lower()
    if key not in _VENDORS:
        raise EdrAlertsError(f"unknown vendor '{vendor}' (expected mde, falcon or sentinelone)")
    creds = _resolve_credentials(key)
    if key == "mde":
        token = _mde_token(creds)
        alerts = _poll_mde(token, min(limit, MAX_LIMIT))
    elif key == "falcon":
        token = _falcon_token(creds)
        alerts = _poll_falcon(token, min(limit, MAX_LIMIT))
    else:
        domain = creds.get("domain", "")
        token = creds.get("api_token", "")
        if not (domain and token):
            raise EdrAlertsError("sentinelone needs domain and api_token")
        alerts = _poll_sentinelone(token, min(limit, MAX_LIMIT), domain)
    tags = dict(attribution or {})
    for alert in alerts:
        alert["vendor"] = key
        alert["vendor_name"] = _VENDOR_NAMES[key]
        for tag_key, tag_value in tags.items():
            if tag_value:
                alert[tag_key] = str(tag_value)
    return alerts


def write_alerts(
    alerts: list[dict[str, Any]],
    *,
    path: str | Path | None = None,
    append: bool = True,
) -> int:
    """Persist normalized alerts to the detection-events JSONL.

    Args:
        alerts: Detection-event mappings (must carry ``ts``).
        path: Optional output path; defaults to the loop store file.
        append: Append when True (multiple vendors/tasks), else replace.

    Returns:
        Number of rows written.
    """
    if not alerts:
        return 0
    target = Path(path) if path is not None else paths.store_path(DETECTION_EVENTS_FILE)
    target.parent.mkdir(parents=True, exist_ok=True)
    if append:
        append_jsonl(target, alerts)
    else:
        target.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in alerts), encoding="utf-8")
    paths.restrict_file(target)
    return len(alerts)


def ingest(
    vendor: str,
    *,
    limit: int = DEFAULT_LIMIT,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    attribution: dict[str, str] | None = None,
    path: str | Path | None = None,
    append: bool = True,
) -> dict[str, Any]:
    """Poll one vendor and write its alerts to detection-events JSONL.

    Args:
        vendor: Catalogue vendor key.
        limit: Maximum alerts to pull.
        timeout_sec: HTTP timeout.
        attribution: Optional ``task_id``/``persona`` tags.
        path: Optional output path.
        append: Append when True.

    Returns:
        Mapping with ``vendor``, ``count``, ``path`` and ``attribution``.

    Raises:
        EdrAlertsError: Unknown vendor or missing credentials.
    """
    alerts = poll_alerts(vendor, limit=limit, timeout_sec=timeout_sec, attribution=attribution)
    written = write_alerts(alerts, path=path, append=append)
    return {
        "vendor": vendor,
        "count": written,
        "path": str(Path(path) if path is not None else paths.store_path(DETECTION_EVENTS_FILE)),
        "attribution": dict(attribution or {}),
    }


__all__ = [
    "DETECTION_EVENTS_FILE",
    "EDR_SOURCE",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "EdrAlertsError",
    "ingest",
    "poll_alerts",
    "write_alerts",
]
