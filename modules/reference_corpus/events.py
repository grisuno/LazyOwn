"""Normalised reference-event schema, field mapping and weak labelling.

This module owns the data shapes of the reference corpus: the stable event
schema written under ``derived/events``, the vendor field paths mapped onto
it, the timestamp parser and the weak-label window logic. Ingestion,
aggregation and export all speak these types.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SCHEMA_EVENT = "reference-event/v1"
SCHEMA_PRIORS = "reference-priors/v1"

SENSOR_CLASSES = frozenset(
    {"endpoint", "network", "identity", "cloud_audit", "web", "email", "unknown"}
)

EPOCH_MS_THRESHOLD = 10_000_000_000
ATTACK_PRIOR = 0.5
MIN_WINDOW_SPAN_SEC = 1.0
PROXIMITY_FLOOR = 0.5
HOST_CHARS = 120
RULE_CHARS = 160
TECHNIQUE_CHARS = 40
SEVERITY_CHARS = 40
PHASE_CHARS = 40
TEXT_DEFAULT_CHARS = 200

HOST_FIELD_PATHS: tuple[str, ...] = (
    "host.name",
    "host.hostname",
    "agent.hostname",
    "computer",
    "Computer",
    "hostname",
    "host",
    "Caller",
    "CallerIpAddress",
    "UserId",
    "properties.userPrincipalName",
)
TS_FIELD_PATHS: tuple[str, ...] = (
    "@timestamp",
    "timestamp",
    "ts",
    "time",
    "TimeGenerated",
    "Time",
    "CreationTime",
    "createdDateTime",
    "event.created",
    "EventTime",
)
SENSOR_FIELD_PATHS: tuple[str, ...] = (
    "event.dataset",
    "data_stream.dataset",
    "event.module",
    "source",
    "sensor",
    "log.source",
    "winlog.channel",
    "Type",
    "properties.category",
)
RULE_FIELD_PATHS: tuple[str, ...] = (
    "kibana.alert.rule.name",
    "rule.name",
    "rule",
    "alert.signature",
    "signature",
    "event.action",
    "event.code",
    "OperationName",
    "operationName",
    "activity",
    "properties.message",
    "Category",
    "EventID",
)
SEVERITY_FIELD_PATHS: tuple[str, ...] = (
    "event.severity",
    "severity",
    "alert.severity",
    "level",
)
TECHNIQUE_FIELD_PATHS: tuple[str, ...] = (
    "technique",
    "mitre.technique",
    "threat.technique.id",
    "attack.technique",
)


@dataclass(frozen=True)
class LabelWindow:
    """One time window carrying weak technique labels.

    Attributes:
        start: Window start, epoch seconds.
        end: Window end, epoch seconds.
        techniques: Technique ids attributed to the window.
        confidence: Base confidence in [0, 1].
        source: Provenance label kept local.
    """

    start: float
    end: float
    techniques: tuple[str, ...]
    confidence: float = ATTACK_PRIOR
    source: str = "milestone"

    def contains(self, ts: float) -> bool:
        """Return True when ``ts`` falls inside the window."""
        return self.start <= ts <= self.end

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view."""
        return {
            "start": self.start,
            "end": self.end,
            "techniques": list(self.techniques),
            "confidence": self.confidence,
            "source": self.source,
        }


@dataclass(frozen=True)
class ReferenceEvent:
    """One normalised telemetry event with no raw payload.

    Attributes:
        ts: Event time, epoch seconds.
        host_id: Stable pseudonym (or sanitised host when disabled).
        sensor_class: Generic sensor family.
        technique: Technique id, empty when unlabeled.
        source_rule: Normalised rule/alert name.
        severity: Lower-case severity label.
        phase: Kill-chain phase, empty when unknown.
        confidence: Weak-label confidence in [0, 1].
        raw_ref: ``file:line`` pointer into the local corpus.
    """

    ts: float
    host_id: str
    sensor_class: str
    technique: str = ""
    source_rule: str = ""
    severity: str = ""
    phase: str = ""
    confidence: float = 0.0
    raw_ref: str = ""
    schema: str = SCHEMA_EVENT

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view."""
        return {
            "schema": self.schema,
            "ts": self.ts,
            "host_id": self.host_id,
            "sensor_class": self.sensor_class,
            "technique": self.technique,
            "source_rule": self.source_rule,
            "severity": self.severity,
            "phase": self.phase,
            "confidence": self.confidence,
            "raw_ref": self.raw_ref,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ReferenceEvent:
        """Build an event from a stored mapping, tolerating missing fields."""
        return cls(
            ts=float(data.get("ts", 0.0) or 0.0),
            host_id=str(data.get("host_id", "") or ""),
            sensor_class=str(data.get("sensor_class", "unknown") or "unknown"),
            technique=str(data.get("technique", "") or ""),
            source_rule=str(data.get("source_rule", "") or ""),
            severity=str(data.get("severity", "") or ""),
            phase=str(data.get("phase", "") or ""),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            raw_ref=str(data.get("raw_ref", "") or ""),
            schema=str(data.get("schema", SCHEMA_EVENT) or SCHEMA_EVENT),
        )


@dataclass
class IngestReport:
    """Counters for one ingestion run.

    Attributes:
        files: Raw files considered.
        rows: Structured rows read.
        written: Normalised events written.
        skipped: Rows discarded with a reason.
        reasons: Skipped rows per reason.
    """

    files: int = 0
    rows: int = 0
    written: int = 0
    skipped: int = 0
    reasons: dict[str, int] = field(default_factory=dict)

    def note_skip(self, reason: str) -> None:
        """Increment the skip counter for one reason."""
        self.skipped += 1
        self.reasons[reason] = self.reasons.get(reason, 0) + 1

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view."""
        return {
            "files": self.files,
            "rows": self.rows,
            "written": self.written,
            "skipped": self.skipped,
            "reasons": dict(self.reasons),
        }


def parse_ts(value: Any) -> float:
    """Parse an epoch number or ISO-8601 string into epoch seconds.

    Args:
        value: Raw timestamp.

    Returns:
        Epoch seconds, or 0.0 when unparseable.
    """
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        number = float(value)
        return number / 1000.0 if number > EPOCH_MS_THRESHOLD else number
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        number = float(text)
        return number / 1000.0 if number > EPOCH_MS_THRESHOLD else number
    except ValueError:
        pass
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def weak_label(ts: float, windows: Sequence[LabelWindow]) -> tuple[str, float]:
    """Return the strongest weak technique label for one timestamp.

    Args:
        ts: Event time.
        windows: Candidate windows.

    Returns:
        ``(technique, confidence)``; empty and zero outside every window.
    """
    best: tuple[str, float] = ("", 0.0)
    for window in windows:
        if not window.contains(ts) or not window.techniques:
            continue
        span = max(window.end - window.start, MIN_WINDOW_SPAN_SEC)
        center = (window.start + window.end) / 2.0
        proximity = max(0.0, 1.0 - abs(ts - center) / (span / 2.0))
        confidence = round(window.confidence * (PROXIMITY_FLOOR + (1.0 - PROXIMITY_FLOOR) * proximity), 4)
        if confidence > best[1]:
            best = (window.techniques[0], confidence)
    return best


def first_path(row: Mapping[str, Any], paths: Sequence[str]) -> Any:
    """Return the first non-empty value found at any dotted path."""
    for path in paths:
        if isinstance(row, Mapping) and path in row and row[path] not in (None, "", [], {}):
            return row[path]
        current: Any = row
        found = True
        for part in path.split("."):
            if isinstance(current, Mapping) and part in current:
                current = current[part]
            else:
                found = False
                break
        if found and current not in (None, "", [], {}):
            return current
    return None
