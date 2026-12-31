"""Deterministic lightweight sensor replay and detection-event emitter.

Normalized auth/syslog/auditd/Suricata events are evaluated against the
``generic_agent_*`` Sigma rules in ``detection_kit/sigma`` (plus the other
Sigma rules in that directory) with deterministic timestamps. Matches are
written as JSONL to the loop store's ``detection_events.jsonl``, the single
ground-truth source consumed by :mod:`modules.loop.ttp_metrics` for TTD and
detection-trigger metrics instead of trusting an LLM report.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl
from modules.loop import paths

RULES_DIR = Path(__file__).resolve().parents[2] / "detection_kit" / "sigma"
DETECTION_EVENTS_FILE = "detection_events.jsonl"
GENERIC_RULE_FILES = (
    "generic_agent_scan_synack.yml",
    "generic_agent_bruteforce.yml",
    "management_plane_abuse.yml",
)
_AGGREGATE_RE = re.compile(
    r"^\s*(\w+)\s*\|\s*count\(\)\s*by\s+(\w+)\s*>\s*(\d+)\s*$", re.IGNORECASE
)
_TIMEFRAME_RE = re.compile(r"^\s*(\d+)\s*(s|m|h)?\s*$", re.IGNORECASE)
_CANONICAL_FIELDS = ("event_type", "tool", "action", "host", "source", "user", "message", "tcp_flags", "dst_port")
_MANAGEMENT_TOOLS = ("velociraptor", "wazuh", "sccm", "intune", "osquery")
_BUILTIN_RULES = (
    {
        "id": "6f0e5a5e-7c43-4d2b-9b5c-1a0e9c1d4a01",
        "title": "Generic Agent SYN/ACK Scan Pattern",
        "level": "medium",
        "detection": {"selection": {"event_type|contains": "scan"}, "condition": "selection"},
    },
    {
        "id": "6f0e5a5e-7c43-4d2b-9b5c-1a0e9c1d4a02",
        "title": "Generic Agent Authentication Brute Force",
        "level": "high",
        "detection": {
            "selection": {"event_type|contains": "auth_failure"},
            "timeframe": "60s",
            "condition": "selection | count() by host > 4",
        },
    },
    {
        "id": "6f0e5a5e-7c43-4d2b-9b5c-1a0e9c1d4a03",
        "title": "Management Plane Abuse via Trusted Administrators",
        "level": "high",
        "detection": {
            "selection": {
                "tool|contains": list(_MANAGEMENT_TOOLS),
                "action|contains": ["exec", "task", "script", "deploy", "collect"],
            },
            "condition": "selection",
        },
    },
)


def _yaml_load(path: Path) -> dict[str, Any]:
    """Load one Sigma YAML rule fail-soft."""
    try:
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_rules(rules_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Load Sigma rules with their ids, titles and detection blocks.

    Args:
        rules_dir: Optional directory override; defaults to
            ``detection_kit/sigma``. When the directory is absent the
            built-in generic-agent rules are returned.

    Returns:
        List of rule mappings; each carries ``id``, ``title``, ``level``,
        ``detection`` and ``source_path``.
    """
    directory = Path(rules_dir) if rules_dir is not None else RULES_DIR
    rules: list[dict[str, Any]] = []
    if directory.is_dir():
        preferred = [directory / name for name in GENERIC_RULE_FILES if (directory / name).is_file()]
        others = [path for path in sorted(directory.glob("*.yml")) if path not in preferred]
        for path in preferred + others:
            data = _yaml_load(path)
            if not isinstance(data.get("detection"), dict):
                continue
            rules.append(
                {
                    "id": str(data.get("id", "") or path.stem),
                    "title": str(data.get("title", "") or path.stem),
                    "level": str(data.get("level", "medium") or "medium"),
                    "detection": dict(data["detection"]),
                    "source_path": str(path),
                }
            )
    if rules:
        return rules
    return [dict(rule, source_path="builtin") for rule in _BUILTIN_RULES]


def _derive_event_type(row: dict[str, Any]) -> str:
    """Infer a normalized event_type when the source did not provide one."""
    explicit = str(row.get("event_type", "") or "").strip().lower()
    if explicit:
        return explicit
    action = str(row.get("action", "") or "").strip().lower()
    message = " ".join(
        str(row.get(key, "") or "") for key in ("message", "detail", "rule_id", "raw")
    ).lower()
    tcp_flags = str(row.get("tcp_flags", "") or "").lower()
    if action in ("failed", "failure", "logon_failure", "auth_failure", "authentication failure") or any(
        token in message for token in ("auth_failure", "failed password", "logon failure", "authentication failure")
    ):
        return "auth_failure"
    if any(token in message for token in ("syn/ack", "syn-ack", "port scan", "portscan")) or (
        "syn" in tcp_flags and "ack" in tcp_flags
    ):
        return "scan_synack"
    tool = str(row.get("tool", "") or row.get("product", "") or "").lower()
    if any(tool_name in tool for tool_name in _MANAGEMENT_TOOLS) and any(
        token in action or token in message for token in ("exec", "task", "script", "deploy", "collect")
    ):
        return "management_plane"
    return ""


def normalize_event(raw: Any, index: int = 0, base_ts: float = 0.0) -> dict[str, Any]:
    """Normalize one sensor event with a deterministic timestamp.

    Args:
        raw: Raw event mapping.
        index: Zero-based position used when no timestamp is present.
        base_ts: Base epoch used for deterministic missing timestamps.

    Returns:
        Normalized event mapping with canonical fields and numeric ``ts``.
    """
    row = dict(raw) if isinstance(raw, dict) else {}
    raw_ts = row.get("ts", row.get("timestamp"))
    try:
        ts = float(raw_ts) if raw_ts not in (None, "") else float(base_ts) + float(index)
    except (TypeError, ValueError):
        ts = float(base_ts) + float(index)
    for key in ("host",):
        if not row.get(key):
            for alias in ("target", "dst_host", "hostname", "dst_ip"):
                if row.get(alias) not in (None, ""):
                    row[key] = row[alias]
                    break
    if not row.get("source"):
        row["source"] = str(row.get("product", "") or row.get("channel", "") or "sensor")
    if not row.get("tool"):
        for alias in ("management_tool", "product", "agent"):
            if row.get(alias) not in (None, ""):
                row["tool"] = row[alias]
                break
    row["event_type"] = _derive_event_type(row)
    row["ts"] = ts
    row["_index"] = int(index)
    return row


def _field_values(event: dict[str, Any], field: str) -> list[str]:
    """Return lower-case candidate values for one event field."""
    value = event.get(field)
    if value is None:
        for alias in (field.replace("-", "_"), field.lower()):
            if alias in event:
                value = event[alias]
                break
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).lower() for item in value]
    return [str(value).lower()]


def _match_value(event_value: str, expected: str, modifier: str) -> bool:
    """Match one field value under a Sigma modifier."""
    want = str(expected).lower()
    have = str(event_value).lower()
    if modifier == "contains":
        return want in have
    if modifier == "endswith":
        return have.endswith(want)
    if modifier == "startswith":
        return have.startswith(want)
    if modifier == "re":
        try:
            return re.search(str(expected), event_value, re.IGNORECASE) is not None
        except re.error:
            return False
    if modifier == "exists":
        return bool(have) if str(expected).lower() not in ("false", "0") else not have
    if modifier == "gt":
        try:
            return float(have) > float(expected)
        except ValueError:
            return False
    return have == want


def _selection_matches(selection: Any, event: dict[str, Any]) -> bool:
    """Evaluate one Sigma selection map (or list of maps) against an event."""
    if isinstance(selection, list):
        return any(_selection_matches(item, event) for item in selection)
    if not isinstance(selection, dict):
        return False
    for raw_key, expected in selection.items():
        field, _, modifier = str(raw_key).partition("|")
        values = expected if isinstance(expected, list) else [expected]
        candidates = _field_values(event, field)
        if not candidates:
            return False
        if not any(_match_value(candidate, str(want), modifier.lower()) for candidate in candidates for want in values):
            return False
    return True


def _evaluate_condition(condition: str, selectors: dict[str, Any], event: dict[str, Any]) -> bool:
    """Evaluate a simple ``and``/``or`` Sigma condition over selections."""
    text = str(condition or "").strip()
    if not text:
        return False
    if " or " in text.lower():
        return any(
            _evaluate_condition(part, selectors, event) for part in re.split(r"\s+or\s+", text, flags=re.IGNORECASE)
        )
    if " and " in text.lower():
        return all(
            _evaluate_condition(part, selectors, event) for part in re.split(r"\s+and\s+", text, flags=re.IGNORECASE)
        )
    name = text.strip("() ")
    if name.lower() == "all of them":
        return bool(selectors) and all(_selection_matches(value, event) for value in selectors.values())
    if name.lower() == "any of them":
        return any(_selection_matches(value, event) for value in selectors.values())
    return _selection_matches(selectors.get(name), event)


def _timeframe_seconds(raw: Any) -> float:
    """Parse a Sigma timeframe string (``60s``/``5m``/``1h``) to seconds."""
    match = _TIMEFRAME_RE.match(str(raw or ""))
    if not match:
        return 0.0
    value = float(match.group(1))
    unit = (match.group(2) or "s").lower()
    return value * {"s": 1.0, "m": 60.0, "h": 3600.0}[unit]


def evaluate_rules(
    events: list[dict[str, Any]],
    rules: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Evaluate parsed rules over normalized events, including count aggregations.

    Args:
        events: Normalized event mappings.
        rules: Rule mappings from :func:`load_rules`.

    Returns:
        Deterministic list of detection-event mappings.
    """
    detections: list[dict[str, Any]] = []
    for rule in rules:
        detection = rule.get("detection") or {}
        condition = str(detection.get("condition", "") or "").strip()
        selectors = {key: value for key, value in detection.items() if key not in ("condition", "timeframe")}
        if not condition or not selectors:
            continue
        aggregate = _AGGREGATE_RE.match(condition)
        if aggregate:
            selector_name, group_field, threshold = aggregate.group(1), aggregate.group(2), int(aggregate.group(3))
            selector = selectors.get(selector_name)
            window = _timeframe_seconds(detection.get("timeframe"))
            buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
            for event in events:
                if _selection_matches(selector, event):
                    group_value = next(iter(_field_values(event, group_field)), "")
                    buckets[(group_value, selector_name)].append(event)
            for (group_value, _name), matched in sorted(buckets.items()):
                ordered = sorted(matched, key=lambda item: (float(item.get("ts", 0.0)), int(item.get("_index", 0))))
                if window > 0:
                    for idx in range(len(ordered)):
                        current = float(ordered[idx].get("ts", 0.0))
                        recent = [row for row in ordered[: idx + 1] if current - float(row.get("ts", 0.0)) <= window]
                        if len(recent) > threshold:
                            trigger = recent[-1]
                            detections.append(
                                {
                                    "ts": float(trigger.get("ts", 0.0)),
                                    "type": "detection",
                                    "source": "sensor_replay",
                                    "rule_id": rule.get("id", ""),
                                    "sigma": rule.get("title", ""),
                                    "severity": rule.get("level", "medium"),
                                    "host": group_value,
                                    "trigger": rule.get("title", ""),
                                    "count": len(recent),
                                }
                            )
                            break
                elif len(ordered) > threshold:
                    trigger = ordered[threshold]
                    detections.append(
                        {
                            "ts": float(trigger.get("ts", 0.0)),
                            "type": "detection",
                            "source": "sensor_replay",
                            "rule_id": rule.get("id", ""),
                            "sigma": rule.get("title", ""),
                            "severity": rule.get("level", "medium"),
                            "host": group_value,
                            "trigger": rule.get("title", ""),
                            "count": len(ordered),
                        }
                    )
            continue
        for event in events:
            if _evaluate_condition(condition, selectors, event):
                detections.append(
                    {
                        "ts": float(event.get("ts", 0.0)),
                        "type": "detection",
                        "source": "sensor_replay",
                        "rule_id": rule.get("id", ""),
                        "sigma": rule.get("title", ""),
                        "severity": rule.get("level", "medium"),
                        "host": str(event.get("host", "") or ""),
                        "trigger": rule.get("title", ""),
                        "event_index": int(event.get("_index", 0)),
                    }
                )
    detections.sort(key=lambda row: (float(row.get("ts", 0.0)), str(row.get("rule_id", "")), str(row.get("host", ""))))
    return detections


def evaluate_events(
    events: list[dict[str, Any]],
    *,
    rules_dir: str | Path | None = None,
    base_ts: float = 0.0,
    attribution: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Normalize and replay sensor events, returning detection events only.

    Args:
        events: Raw/normalized sensor events.
        rules_dir: Optional Sigma rules directory.
        base_ts: Base epoch for events lacking timestamps.
        attribution: Optional ``task_id``/``persona`` tags stamped onto every
            detection so parallel persona tasks on one range stay attributable.

    Returns:
        Detection event mappings sorted deterministically.
    """
    normalized = [normalize_event(row, index=idx, base_ts=base_ts) for idx, row in enumerate(events or [])]
    detections = evaluate_rules(normalized, load_rules(rules_dir))
    tags = dict(attribution or {})
    for detection in detections:
        for tag_key, tag_value in tags.items():
            if tag_value:
                detection[tag_key] = str(tag_value)
    return detections


def replay(
    events: list[dict[str, Any]],
    *,
    path: str | Path | None = None,
    rules_dir: str | Path | None = None,
    base_ts: float = 0.0,
    attribution: dict[str, str] | None = None,
    write: bool = True,
    overwrite: bool = True,
) -> list[dict[str, Any]]:
    """Replay normalized sensor events and emit ``detection_events.jsonl``.

    Args:
        events: Raw/normalized sensor events.
        path: Optional output JSONL path; defaults to the loop store path.
        rules_dir: Optional Sigma rules directory.
        base_ts: Base epoch for events lacking timestamps.
        attribution: Optional ``task_id``/``persona`` tags stamped onto every
            detection for campaign attribution.
        write: Persist detections when True.
        overwrite: Replace the file (deterministic per-run) or append.

    Returns:
        Detection event mappings sorted deterministically.
    """
    detections = evaluate_events(events, rules_dir=rules_dir, base_ts=base_ts, attribution=attribution)
    if write:
        target = Path(path) if path is not None else paths.store_path(DETECTION_EVENTS_FILE)
        target.parent.mkdir(parents=True, exist_ok=True)
        import json

        if overwrite:
            target.write_text(
                "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in detections),
                encoding="utf-8",
            )
            paths.restrict_file(target)
        elif detections:
            append_jsonl(target, detections)
            paths.restrict_file(target)
    return detections


def read_events(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Read detection events from the JSONL ground-truth file fail-soft."""
    from core.atomic_store import read_jsonl

    target = Path(path) if path is not None else paths.store_path(DETECTION_EVENTS_FILE)
    try:
        return [dict(row) for row in read_jsonl(target) if isinstance(row, dict)]
    except Exception:
        return []


__all__ = [
    "DETECTION_EVENTS_FILE",
    "GENERIC_RULE_FILES",
    "RULES_DIR",
    "evaluate_events",
    "evaluate_rules",
    "load_rules",
    "normalize_event",
    "read_events",
    "replay",
]
