"""Built-in defensive detection pack for LazyOwn autonomous activity.

The pack holds project-owned Sigma, YARA and Suricata signatures plus normalized
indicators grounded in LazyOwn behaviour (loop state, recorder proxy, guard
audit, beacon staging, prompt-injection taint). Importing it goes through the
same quarantine -> approval lifecycle as any untrusted feed, so built-in rules
still require an explicit promotion before they become active.
"""

from __future__ import annotations

import json
from typing import Any

FEED_NAME = "lazyown-builtin"
FEED_LICENSE = "project-owned"

SIGMA_RULES: tuple[dict[str, str], ...] = (
    {
        "name": "lazyown_guard_audit_marker",
        "title": "LazyOwn loop guard audit marker written",
        "logsource": {"product": "linux", "service": "auditd"},
        "detection": {
            "selection": {"type": "execve", "key": "guard_audit.jsonl"},
            "condition": "selection",
        },
        "level": "high",
    },
    {
        "name": "lazyown_recorder_proxy_ca",
        "title": "LazyOwn recorder proxy CA trust injection",
        "logsource": {"category": "process_creation", "product": "linux"},
        "detection": {
            "selection": {
                "CommandLine|contains": ["LAZY_PROXY", "lazyown_proxy", "SSL_CERT_FILE"]
            }
        },
        "level": "medium",
    },
    {
        "name": "lazyown_external_artex_service",
        "title": "LazyOwn external ARTEX-Ultra service launch",
        "logsource": {"category": "process_creation", "product": "linux"},
        "detection": {
            "selection": {
                "CommandLine|contains": ["lazy_external_service.py", "artex_ultra"]
            }
        },
        "level": "medium",
    },
    {
        "name": "lazyown_loop_beacon_stage_fetch",
        "title": "Beacon stage fetch by LazyOwn loader",
        "logsource": {"category": "network_connection", "product": "windows"},
        "detection": {
            "selection": {"Image|endswith": "loader4.exe", "Initiated": "true"},
            "condition": "selection",
        },
        "level": "high",
    },
)

YARA_RULES: tuple[dict[str, str], ...] = (
    {
        "name": "lazyown_beacon_stub_markers",
        "body": (
            "rule lazyown_beacon_stub_markers { strings: "
            '$a = "LZ_PEB_RDGSBASE" ascii '
            '$b = "LZ_ALLOW_VM" ascii '
            "condition: any of them }"
        ),
    },
    {
        "name": "lazyown_prompt_fence_markers",
        "body": (
            "rule lazyown_prompt_fence_markers { strings: "
            '$a = "UNTRUSTED_DATA-" ascii '
            '$b = "[lazytaint]" ascii '
            "condition: all of them }"
        ),
    },
)

SURICATA_RULES: tuple[dict[str, str], ...] = (
    {
        "name": "lazyown-external-service",
        "body": 'alert tcp any any -> any any (msg:"LazyOwn external ARTEX-Ultra service"; content:"POST"; nocase; sid:9100001; rev:1;)',
    },
    {
        "name": "lazyown-c2-beacon-checkin",
        "body": 'alert tcp any any -> any any (msg:"LazyOwn C2 beacon HTTP fingerprint"; content:"/api/beacon"; nocase; sid:9100002; rev:1;)',
    },
)

INDICATORS: tuple[dict[str, str], ...] = (
    {"value": "lazyown.local", "type": "domain", "source": "lazyown-builtin"},
    {"value": "c2.lazyown.local", "type": "domain", "source": "lazyown-builtin"},
    {"value": "api.lazyown.local", "type": "domain", "source": "lazyown-builtin"},
)


def catalogue() -> dict[str, Any]:
    """Return the built-in pack summary without importing anything."""
    return {
        "feed": FEED_NAME,
        "license": FEED_LICENSE,
        "sigma": [row["name"] for row in SIGMA_RULES],
        "yara": [row["name"] for row in YARA_RULES],
        "suricata": [row["name"] for row in SURICATA_RULES],
        "indicators": len(INDICATORS),
        "counts": {
            "sigma": len(SIGMA_RULES),
            "yara": len(YARA_RULES),
            "suricata": len(SURICATA_RULES),
            "indicators": len(INDICATORS),
        },
    }


def _yaml_rule(row: dict[str, Any]) -> str:
    import yaml

    return yaml.safe_dump(
        {
            "title": row["title"],
            "id": f"lazyown-{row['name']}",
            "status": "experimental",
            "logsource": row["logsource"],
            "detection": row["detection"],
            "level": row["level"],
        },
        sort_keys=False,
    )


def import_builtin(*, actor: str = "system") -> dict[str, Any]:
    """Import the pack through the intel hub's quarantine/approval pipeline."""
    from modules.loop import threat_intel_hub

    feeds = {row["name"]: row for row in threat_intel_hub.list_feeds()}
    feed = feeds.get(FEED_NAME) or threat_intel_hub.register_feed(
        FEED_NAME, "builtin://lazyown-detection-pack", FEED_LICENSE, "trusted"
    )
    feed_id = int(feed["id"])
    imported: list[dict[str, Any]] = []
    stored_indicators: list[dict[str, Any]] = []
    errors: list[str] = []
    for row in SIGMA_RULES:
        result = threat_intel_hub.import_content(feed_id, _yaml_rule(row), "sigma")
        imported.extend(result.get("rules") or [])
        errors.extend(str(item) for item in (result.get("errors") or []))
    for row in YARA_RULES:
        result = threat_intel_hub.import_content(feed_id, row["body"], "yara")
        imported.extend(result.get("rules") or [])
        errors.extend(str(item) for item in (result.get("errors") or []))
    for row in SURICATA_RULES:
        result = threat_intel_hub.import_content(feed_id, row["body"], "suricata")
        imported.extend(result.get("rules") or [])
        errors.extend(str(item) for item in (result.get("errors") or []))
    indicator_payload = json.dumps([{"value": row["value"], "type": row["type"]} for row in INDICATORS])
    result = threat_intel_hub.import_content(feed_id, indicator_payload, "json")
    stored_indicators.extend(result.get("indicators") or [])
    errors.extend(str(item) for item in (result.get("errors") or []))
    return {
        "feed_id": feed_id,
        "actor": actor,
        "imported": len(imported) + len(stored_indicators),
        "rules": imported,
        "indicators": stored_indicators,
        "errors": errors,
    }


__all__ = [
    "FEED_LICENSE",
    "FEED_NAME",
    "INDICATORS",
    "SIGMA_RULES",
    "SURICATA_RULES",
    "YARA_RULES",
    "catalogue",
    "import_builtin",
]
