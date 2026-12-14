"""Incremental reader and normalisers for the campaign ledgers.

Every line written under ``sessions/`` by the loop, the event bus, the
outcome bus, the world diff or the beacon channel is normalised into one
:class:`CampaignEvent`. The reader is a pure projection: it never executes,
imports or interprets ledger content, and it only reads sources matched by
its own allowlisted filename rules.

Design contract:
    - Injected I/O: sessions root, store, clock, redactor and decryptor.
    - Never raise on bad input: a malformed line counts as an error.
    - Durable dedupe: the event id derives from source, line offset and line
      content, so replay after a truncation or rotation is idempotent.
    - Redaction at the source: commands and free text pass through the
      shared secret redactor; raw output becomes a ``blob:<sha256>`` ref.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from modules.campaign_store import CampaignStore, Offset

BASE_DIR = Path(__file__).resolve().parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"

ENCRYPTED_SUFFIX = ".encrypted"
MAX_LINE_BYTES = 1_048_576
MAX_EVENTS_PER_SOURCE = 500
TEXT_LIMIT = 2000
TITLE_LIMIT = 240
COMMAND_LIMIT = 2000
ARTIFACT_LIMIT = 32
META_KEY_LIMIT = 64
META_VALUE_LIMIT = 500
META_ENTRIES_LIMIT = 30
HOST_LIMIT = 253
DEFAULT_TASK = ""

_WORDS_RE = re.compile(r"\s+")
_TASK_RE = re.compile(r"\bt(\d+)\b")
_IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")

_PHASE_BY_KIND: dict[str, str] = {
    "discovery": "recon",
    "finding": "enum",
    "exploit": "exploit",
    "shell": "exploit",
    "chain": "exploit",
    "emulation": "exploit",
    "lateral": "lateral",
    "exfil": "exfil",
    "report": "report",
    "ctf_capture": "exploit",
    "loot": "loot",
    "credential": "credential",
}

_SEVERITIES = frozenset({"critical", "high", "medium", "low", "info"})


@dataclass(frozen=True)
class Source:
    """One ledger source discovered under the sessions root.

    Attributes:
        rel: Sessions-relative POSIX path.
        family: Normaliser family name.
        task_id: Task id parsed from the filename, when present.
        encrypted: Whether the file carries the at-rest suffix.
    """

    rel: str
    family: str
    task_id: str = ""
    encrypted: bool = False


@dataclass
class CampaignEvent:
    """One normalised campaign event ready for the spine."""

    id: str
    ts: float
    source: str
    line_offset: int
    kind: str = "event"
    task_id: str = ""
    intent_id: str = ""
    worker: str = ""
    host: str = ""
    phase: str = ""
    mitre_id: str = ""
    cve: str = ""
    severity: str = ""
    confidence: float = 0.0
    success: bool = False
    guard: str = ""
    detection_prob: float = 0.0
    title: str = ""
    text: str = ""
    command: str = ""
    output_ref: str = ""
    artifacts: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    provenance: str = "campaign"
    trust: str = "untrusted"

    def to_row(self) -> dict[str, Any]:
        """Return the spine row for this event."""
        return asdict(self)


@dataclass
class SourceRead:
    """Result of reading one source once.

    Attributes:
        source: The source descriptor.
        events: Normalised events.
        frames: World-diff frames extracted from the same lines.
        offset: Offset to persist after the batch is stored.
        line_errors: Malformed lines skipped.
        skipped_encrypted: True when no decryptor was available.
    """

    source: Source
    events: list[CampaignEvent] = field(default_factory=list)
    frames: list[dict[str, Any]] = field(default_factory=list)
    offset: Offset | None = None
    line_errors: int = 0
    skipped_encrypted: bool = False


@dataclass
class SyncResult:
    """Aggregate counters for one incremental sync."""

    events_inserted: int = 0
    frames_inserted: int = 0
    sources_scanned: int = 0
    sources_skipped: int = 0
    offsets_advanced: int = 0
    line_errors: int = 0


def _event_id(source: str, line_offset: int, line: str) -> str:
    """Return the durable idempotency key for one ledger line."""
    digest = hashlib.sha1(
        f"{source}|{line_offset}|{line}".encode("utf-8", "replace"), usedforsecurity=False
    ).hexdigest()
    return digest


def _output_ref(value: str) -> str:
    """Return a content-addressed reference for raw output."""
    text = str(value or "")
    if not text:
        return ""
    return "blob:" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _as_str(row: Mapping[str, Any], *keys: str) -> str:
    """Return the first non-empty string value among keys."""
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _as_float(value: Any, default: float = 0.0) -> float:
    """Parse a numeric or ISO timestamp into epoch seconds."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def _epoch(value: Any) -> float:
    """Parse an epoch or ISO-8601 timestamp into epoch seconds."""
    numeric = _as_float(value, default=-1.0)
    if numeric >= 0.0:
        return numeric
    text = str(value or "").strip()
    if not text:
        return 0.0
    from datetime import UTC, datetime

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _clamp01(value: Any) -> float:
    """Clamp a confidence-like value into ``[0, 1]``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))


def _severity(value: Any) -> str:
    """Normalise a severity label."""
    text = str(value or "").strip().lower()
    if text in ("warn", "warning"):
        return "medium"
    if text in ("informational", "debug", "notice"):
        return "info"
    return text if text in _SEVERITIES else ""


def _clean(text: Any, limit: int = TEXT_LIMIT) -> str:
    """Collapse whitespace and bound one free-text field."""
    return _WORDS_RE.sub(" ", str(text or "")).strip()[:limit]


def task_from_text(value: str) -> str:
    """Extract a ``t<digits>`` task id from a free-form string."""
    match = _TASK_RE.search(str(value or ""))
    return f"t{match.group(1)}" if match else DEFAULT_TASK


def _host(value: str) -> str:
    """Return a bounded network identifier, never a task slug."""
    text = str(value or "").strip()
    if not text or text.startswith("task:"):
        return ""
    return text[:HOST_LIMIT]


def _first_ip(value: str) -> str:
    """Return the first IPv4 address in a comma-separated list."""
    match = _IPV4_RE.search(str(value or ""))
    return match.group(1) if match else ""


def _redact_with(redact: Callable[[str], str], value: Any, limit: int = TEXT_LIMIT) -> str:
    """Redact then bound one field; a redactor failure degrades to cleaning."""
    text = _clean(value, limit)
    if not text:
        return ""
    try:
        return _clean(redact(text), limit)
    except Exception:
        return text


def _meta(
    values: Mapping[str, Any],
    redact: Callable[[str], str],
    *,
    exclude: tuple[str, ...] = (),
) -> dict[str, str]:
    """Flatten, redact and bound one event's auxiliary metadata.

    Nested values become compact JSON strings so the spine stays a flat
    table and the drawer can render every decision input generically.

    Args:
        values: Source row or payload mapping.
        redact: Secret redactor.
        exclude: Keys already promoted to first-class columns.

    Returns:
        Bounded mapping of key to redacted string.
    """
    clean: dict[str, str] = {}
    for key, value in values.items():
        name = str(key)[:META_KEY_LIMIT]
        if name in exclude or value in (None, "", [], {}):
            continue
        if len(clean) >= META_ENTRIES_LIMIT:
            break
        text = json.dumps(value, ensure_ascii=False, default=str) if isinstance(value, (dict, list)) else str(value)
        clean[name] = _redact_with(redact, text, META_VALUE_LIMIT)
    return clean


def _base_fields(source: Source) -> dict[str, Any]:
    """Return the fields every normaliser shares."""
    return {
        "task_id": source.task_id,
        "provenance": "campaign",
        "trust": "untrusted",
    }


def _normalize_outcome(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one outcome-bus audit row."""
    raw_event = row.get("event")
    if not isinstance(raw_event, Mapping):
        return None
    event: Mapping[str, Any] = raw_event
    kind = _as_str(event, "kind") or "outcome"
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": kind,
            "task_id": _as_str(event, "task_id") or source.task_id,
            "intent_id": str(event.get("intent_id") or ""),
            "host": _host(_as_str(event, "host", "target")),
            "phase": _PHASE_BY_KIND.get(kind, ""),
            "mitre_id": _as_str(event, "mitre_id"),
            "cve": _as_str(event, "cve"),
            "severity": _severity(event.get("severity")),
            "confidence": _clamp01(event.get("confidence")),
            "success": bool(event.get("success")),
            "title": _redact_with(redact, event.get("title"), TITLE_LIMIT),
            "text": _redact_with(redact, event.get("description")),
            "command": _redact_with(redact, event.get("command"), COMMAND_LIMIT),
            "output_ref": _output_ref(str(event.get("output") or "")),
            "artifacts": [str(item)[:512] for item in (event.get("artifacts") or [])][:ARTIFACT_LIMIT],
            "metadata": _meta(
                {
                    "sinks": row.get("sinks"),
                    "port": event.get("port"),
                    "service": event.get("service"),
                    "protocol": event.get("protocol"),
                },
                redact,
            ),
        }
    )
    return fields


def _normalize_event(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one unified event-bus row."""
    raw_payload = row.get("payload")
    payload: Mapping[str, Any] = raw_payload if isinstance(raw_payload, Mapping) else {}
    kind = _as_str(row, "event_type", "category") or "event"
    exit_code = payload.get("exit_code")
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": kind,
            "phase": _as_str(row, "category"),
            "host": _host(_as_str(row, "target")),
            "severity": _severity(row.get("severity")),
            "success": exit_code == 0 if isinstance(exit_code, int) else False,
            "title": _redact_with(redact, kind, TITLE_LIMIT),
            "text": _redact_with(redact, payload.get("output_snippet")),
            "command": _redact_with(redact, _as_str(payload, "command", "args"), COMMAND_LIMIT),
            "trust": "operator" if _as_str(row, "source") == "cli" else "untrusted",
            "worker": _as_str(row, "operator"),
            "metadata": _meta(
                {"operator": row.get("operator"), "session_id": row.get("session_id"), "payload": payload},
                redact,
                exclude=("command", "args", "output_snippet"),
            ),
        }
    )
    return fields


def _world_frame(row: Mapping[str, Any]) -> dict[str, Any]:
    """Project one world-diff row into a stored frame."""
    return {
        "ts": _epoch(row.get("detected")),
        "ip": _host(_as_str(row, "ip")),
        "kind": _as_str(row, "kind"),
        "port": int(row.get("port") or 0),
        "before": row.get("before"),
        "after": row.get("after"),
        "detected": _epoch(row.get("detected")),
    }


def _normalize_world_diff(
    row: Mapping[str, Any], source: Source, redact: Callable[[str], str]
) -> dict[str, Any] | None:
    """Normalise one world-diff row."""
    ip = _host(_as_str(row, "ip"))
    if not ip:
        return None
    kind = _as_str(row, "kind") or "world_diff"
    port = row.get("port") or 0
    raw_after = row.get("after")
    after: Mapping[str, Any] = raw_after if isinstance(raw_after, Mapping) else {}
    service = _as_str(after, "service")
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("detected")),
            "kind": kind,
            "host": ip,
            "phase": "recon",
            "title": _redact_with(redact, f"{kind} {ip}:{port}", TITLE_LIMIT),
            "text": _redact_with(redact, service),
            "success": False,
            "metadata": _meta({"before": row.get("before"), "after": row.get("after")}, redact),
        }
    )
    return fields


def _normalize_activity(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one loop activity row."""
    kind = _as_str(row, "kind") or "activity"
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": kind,
            "task_id": _as_str(row, "task") or source.task_id,
            "worker": _as_str(row, "worker"),
            "intent_id": str(row.get("intent_id") or ""),
            "title": _redact_with(redact, kind, TITLE_LIMIT),
            "text": _redact_with(redact, row.get("text")),
            "metadata": _meta({"tool_use_id": row.get("tool_use_id"), "intent_id": row.get("intent_id")}, redact),
        }
    )
    return fields


def _normalize_traffic(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one loop traffic row."""
    raw_meta = row.get("meta")
    meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
    command = _as_str(row, "command")
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": _as_str(row, "kind") or "traffic",
            "task_id": source.task_id,
            "intent_id": str(meta.get("intent") or ""),
            "title": _redact_with(redact, command, TITLE_LIMIT),
            "command": _redact_with(redact, command, COMMAND_LIMIT),
            "output_ref": _output_ref(str(row.get("output") or "")),
            "metadata": _meta(
                {"digest": row.get("digest"), "intent": meta.get("intent"), "kind": row.get("kind")}, redact
            ),
        }
    )
    return fields


def _normalize_guard(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one guard-audit row."""
    action = _as_str(row, "action") or "ask"
    tool = _as_str(row, "tool")
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": "guard",
            "task_id": source.task_id,
            "intent_id": str(row.get("intent_id") or ""),
            "worker": _as_str(row, "source"),
            "guard": action,
            "title": _redact_with(redact, f"{tool} {action}".strip(), TITLE_LIMIT),
            "text": _redact_with(redact, row.get("reason")),
            "command": _redact_with(redact, row.get("command"), COMMAND_LIMIT),
            "metadata": _meta(
                {"tool": row.get("tool"), "tool_use_id": row.get("tool_use_id"), "source": row.get("source")}, redact
            ),
        }
    )
    return fields


def _normalize_deviation(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one planned-versus-actual deviation row."""
    scope = _as_str(row, "scope")
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": "deviation",
            "task_id": task_from_text(scope) or source.task_id,
            "worker": _as_str(row, "source"),
            "title": _redact_with(redact, f"deviation {scope}".strip(), TITLE_LIMIT),
            "text": _redact_with(redact, f"planned={row.get('planned', '')} actual={row.get('actual', '')}"),
            "command": _redact_with(redact, row.get("actual"), COMMAND_LIMIT),
            "metadata": _meta(
                {
                    "scope": scope,
                    "planned": row.get("planned"),
                    "actual": row.get("actual"),
                    "source": row.get("source"),
                },
                redact,
            ),
        }
    )
    return fields


def _normalize_decision(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one planner decision row."""
    chosen = _as_str(row, "chosen")
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": "decision",
            "task_id": task_from_text(_as_str(row, "run_id")) or source.task_id,
            "phase": _as_str(row, "source"),
            "title": _redact_with(redact, chosen or "(no candidate)", TITLE_LIMIT),
            "text": _redact_with(redact, row.get("reason")),
            "command": _redact_with(redact, chosen, COMMAND_LIMIT),
            "success": bool(chosen),
            "metadata": _meta({key: value for key, value in row.items() if key != "ts"}, redact),
        }
    )
    return fields


def _normalize_autonomous(
    row: Mapping[str, Any], source: Source, redact: Callable[[str], str]
) -> dict[str, Any] | None:
    """Normalise one autonomous daemon event."""
    raw_payload = row.get("payload")
    payload: Mapping[str, Any] = raw_payload if isinstance(raw_payload, Mapping) else {}
    kind = _as_str(row, "type") or "autonomous"
    summary = ", ".join(f"{key}={payload[key]}" for key in sorted(payload)[:6])
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": kind,
            "phase": _as_str(payload, "phase"),
            "host": _host(_as_str(payload, "target")),
            "severity": _severity(row.get("severity")),
            "title": _redact_with(redact, kind, TITLE_LIMIT),
            "text": _redact_with(redact, summary),
            "metadata": _meta(payload, redact),
        }
    )
    return fields


def _normalize_worker_trace(
    row: Mapping[str, Any], source: Source, redact: Callable[[str], str]
) -> dict[str, Any] | None:
    """Normalise one worker trace row."""
    command = _as_str(row, "cmd")
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": "trace",
            "task_id": _as_str(row, "task_id") or source.task_id,
            "worker": _as_str(row, "worker"),
            "intent_id": str(row.get("intent_id") or ""),
            "success": _as_str(row, "state") == "done",
            "title": _redact_with(redact, command, TITLE_LIMIT),
            "command": _redact_with(redact, command, COMMAND_LIMIT),
            "text": _redact_with(redact, row.get("blocked")),
            "metadata": _meta(
                {
                    "via": row.get("via"),
                    "evidence": row.get("evidence"),
                    "traffic": row.get("traffic"),
                    "state": row.get("state"),
                    "goals": row.get("goals"),
                },
                redact,
            ),
        }
    )
    return fields


def _normalize_beacon(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one beacon telemetry record."""
    command = _as_str(row, "command")
    host = _first_ip(_as_str(row, "ips")) or _first_ip(_as_str(row, "client_id"))
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("timestamp")),
            "kind": "beacon",
            "host": _host(host),
            "worker": _as_str(row, "client_id"),
            "success": True,
            "title": _redact_with(redact, command, TITLE_LIMIT),
            "text": _redact_with(redact, f"{_as_str(row, 'hostname')} {_as_str(row, 'user')}".strip()),
            "command": _redact_with(redact, command, COMMAND_LIMIT),
            "output_ref": _output_ref(str(row.get("output") or "")),
            "metadata": _meta(
                {
                    "client_id": row.get("client_id"),
                    "hostname": row.get("hostname"),
                    "user": row.get("user"),
                    "pid": row.get("pid"),
                    "ips": row.get("ips"),
                },
                redact,
            ),
        }
    )
    return fields


def _normalize_metrics(row: Mapping[str, Any], source: Source, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """Normalise one CLI command metric."""
    command = _as_str(row, "command")
    args = _as_str(row, "args")
    line = f"{command} {args}".strip()
    fields = _base_fields(source)
    fields.update(
        {
            "ts": _epoch(row.get("ts")),
            "kind": "command",
            "worker": _as_str(row, "source"),
            "success": bool(row.get("success")),
            "title": _redact_with(redact, line, TITLE_LIMIT),
            "text": _redact_with(redact, f"duration_ms={row.get('duration_ms', '')} exit={row.get('exit_code', '')}"),
            "command": _redact_with(redact, line, COMMAND_LIMIT),
            "metadata": _meta(
                {
                    "args": args,
                    "duration_ms": row.get("duration_ms"),
                    "exit_code": row.get("exit_code"),
                    "source": row.get("source"),
                },
                redact,
            ),
        }
    )
    return fields


Normalizer = Callable[[Mapping[str, Any], Source, Callable[[str], str]], dict[str, Any] | None]

NORMALIZERS: dict[str, Normalizer] = {
    "outcomes": _normalize_outcome,
    "events": _normalize_event,
    "world_diff": _normalize_world_diff,
    "activity": _normalize_activity,
    "traffic": _normalize_traffic,
    "guard": _normalize_guard,
    "deviations": _normalize_deviation,
    "decisions": _normalize_decision,
    "autonomous": _normalize_autonomous,
    "worker_traces": _normalize_worker_trace,
    "beacon": _normalize_beacon,
    "metrics": _normalize_metrics,
}

SOURCE_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), family)
    for pattern, family in (
        (r"^outcomes\.jsonl$", "outcomes"),
        (r"^events\.jsonl$", "events"),
        (r"^lazy_changes\.jsonl$", "world_diff"),
        (r"^lazy/activity_(?P<task>t\d+)\.jsonl$", "activity"),
        (r"^lazy/traffic_(?P<task>t\d+)\.jsonl$", "traffic"),
        (r"^lazy/guard_audit_(?P<task>t\d+)\.jsonl$", "guard"),
        (r"^lazy/deviations\.jsonl$", "deviations"),
        (r"^decisions\.jsonl$", "decisions"),
        (r"^autonomous_events\.jsonl$", "autonomous"),
        (r"^worker_traces\.jsonl$", "worker_traces"),
        (r"^beacon_.+\.records\.jsonl$", "beacon"),
        (r"^metrics\.jsonl$", "metrics"),
    )
)


def default_redactor(text: str) -> str:
    """Redact secrets with the shared text redactor."""
    from core.text import redact_command_line

    return redact_command_line(text)


def source_for(rel: str) -> Source | None:
    """Classify one sessions-relative path as a ledger source.

    Args:
        rel: POSIX path relative to the sessions root.

    Returns:
        The source descriptor, or ``None`` when no rule matches.
    """
    clean = str(rel or "").replace("\\", "/")
    encrypted = clean.endswith(ENCRYPTED_SUFFIX)
    base = clean[: -len(ENCRYPTED_SUFFIX)] if encrypted else clean
    for pattern, family in SOURCE_RULES:
        match = pattern.search(base)
        if match:
            task = match.groupdict().get("task", "") or ""
            return Source(rel=clean, family=family, task_id=task, encrypted=encrypted)
    return None


class CampaignLedger:
    """Incremental reader over the campaign ledgers.

    Args:
        sessions_dir: Sessions root override.
        store: Spine store; a default store is created when omitted.
        redact: Secret redactor seam.
        decryptor: Read-only decryptor for ``*.encrypted`` sources; when
            omitted those sources are skipped with a counter.
        clock: Epoch clock seam.
        max_line_bytes: Per-line size cap before a line is treated as bad.
        max_events: Per-source batch cap.
    """

    def __init__(
        self,
        sessions_dir: Path | str | None = None,
        store: CampaignStore | None = None,
        *,
        redact: Callable[[str], str] | None = None,
        decryptor: Callable[[Path], bytes | None] | None = None,
        clock: Callable[[], float] = time.time,
        max_line_bytes: int = MAX_LINE_BYTES,
        max_events: int = MAX_EVENTS_PER_SOURCE,
    ) -> None:
        self.sessions_dir = Path(sessions_dir) if sessions_dir is not None else SESSIONS_DIR
        self.store = store if store is not None else CampaignStore()
        self._redact = redact or default_redactor
        self._decryptor = decryptor
        self._clock = clock
        self._max_line_bytes = max(1024, int(max_line_bytes))
        self._max_events = max(1, int(max_events))

    def discover(self) -> list[Source]:
        """Walk the sessions root and return every matching source."""
        found: list[Source] = []
        if not self.sessions_dir.is_dir():
            return found
        for dirpath, _dirnames, filenames in os.walk(self.sessions_dir, followlinks=False):
            for filename in filenames:
                full = Path(dirpath) / filename
                try:
                    rel = full.relative_to(self.sessions_dir).as_posix()
                except ValueError:
                    continue
                source = source_for(rel)
                if source is not None:
                    found.append(source)
        return sorted(found, key=lambda item: item.rel)

    def sealed_sources(self) -> int:
        """Return how many discovered sources are encrypted at rest.

        Returns:
            Count of ``*.encrypted`` ledger sources. The UI shows it so a
            sealed campaign never looks like an empty timeline.
        """
        return sum(1 for source in self.discover() if source.encrypted)

    def _decrypt(self, path: Path) -> bytes | None:
        """Decrypt one at-rest source with the injected decryptor."""
        if self._decryptor is None:
            return None
        try:
            return self._decryptor(path)
        except Exception:
            return None

    def read_source(self, source: Source, offset: Offset | None = None) -> SourceRead:
        """Read one source from its stored offset.

        Args:
            source: Source descriptor.
            offset: Explicit offset override; defaults to the stored one.

        Returns:
            The batch, the offset to persist and error counters.
        """
        result = SourceRead(source=source)
        path = self.sessions_dir / source.rel
        try:
            stat = path.stat()
        except OSError:
            return result
        stored = offset if offset is not None else self.store.get_offset(source.rel)
        data: bytes | None = None
        if source.encrypted:
            data = self._decrypt(path)
            if data is None:
                result.skipped_encrypted = True
                return result
            available = len(data)
        else:
            available = stat.st_size
        start = int(stored.size) if stored is not None and available >= int(stored.size) else 0
        line_index = int(stored.last_line) if stored is not None and start else 0
        normalizer = NORMALIZERS.get(source.family)
        if normalizer is None:
            return result
        position = start
        handle = None
        try:
            if data is None:
                handle = path.open("rb")
                handle.seek(start)
            for raw in self._lines(data, handle, start):
                position = raw[0]
                line_bytes = raw[1]
                line_index += 1
                if len(line_bytes) > self._max_line_bytes:
                    result.line_errors += 1
                    continue
                text = line_bytes.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    row = json.loads(text)
                except json.JSONDecodeError:
                    result.line_errors += 1
                    continue
                if not isinstance(row, Mapping):
                    result.line_errors += 1
                    continue
                try:
                    fields = normalizer(row, source, self._redact)
                except Exception:
                    result.line_errors += 1
                    continue
                if fields is None:
                    continue
                fields.setdefault("ts", 0.0)
                fields["ts"] = float(fields.get("ts") or 0.0)
                result.events.append(
                    CampaignEvent(
                        id=_event_id(source.rel, line_index - 1, text),
                        source=source.rel,
                        line_offset=line_index - 1,
                        **fields,
                    )
                )
                if source.family == "world_diff":
                    result.frames.append(_world_frame(row))
                if len(result.events) >= self._max_events:
                    break
        finally:
            if handle is not None:
                handle.close()
        result.offset = Offset(
            source=source.rel,
            size=int(position),
            mtime_ns=int(stat.st_mtime_ns),
            last_line=line_index,
            updated_at=float(self._clock()),
        )
        return result

    @staticmethod
    def _lines(data: bytes | None, handle: Any, start: int) -> Iterable[tuple[int, bytes]]:
        """Yield ``(position, line_bytes)`` from an in-memory or file source."""
        if data is not None:
            position = start
            for line in data[start:].splitlines(keepends=True):
                position += len(line)
                yield position, line
            return
        while True:
            line = handle.readline()
            if not line:
                return
            yield handle.tell(), line

    def sync(self, *, sources: Iterable[Source] | None = None, max_sources: int | None = None) -> SyncResult:
        """Drain new lines from every source into the spine.

        Args:
            sources: Explicit source list; defaults to :meth:`discover`.
            max_sources: Optional cap for long-running tailers.

        Returns:
            Aggregate counters.
        """
        result = SyncResult()
        selected = list(sources) if sources is not None else self.discover()
        if max_sources is not None:
            selected = selected[: max(0, int(max_sources))]
        for source in selected:
            result.sources_scanned += 1
            read = self.read_source(source)
            if read.skipped_encrypted:
                result.sources_skipped += 1
                continue
            result.line_errors += read.line_errors
            if read.offset is None:
                continue
            inserted = self.store.insert_events(event.to_row() for event in read.events)
            result.events_inserted += inserted
            if read.frames:
                result.frames_inserted += self.store.insert_world_frames(read.frames)
            self.store.set_offset(read.offset)
            result.offsets_advanced += 1
        return result


__all__ = [
    "CampaignEvent",
    "CampaignLedger",
    "NORMALIZERS",
    "SOURCE_RULES",
    "Source",
    "SourceRead",
    "SyncResult",
    "default_redactor",
    "source_for",
    "task_from_text",
]
