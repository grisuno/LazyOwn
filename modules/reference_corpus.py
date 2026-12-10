"""Local-only reference corpus ingestion and prior aggregation.

The corpus is operator-supplied telemetry that lives outside the
repository, under the configured heavy-asset storage root. This module
never ships corpus content: it reads text telemetry, normalises it into a
stable event schema, masks secrets, pseudonymises hosts and aggregates
relative alert rates per technique.

Everything degrades to a no-op when the corpus root is absent or
disabled, so default behaviour is unchanged.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.atomic_store import load_json, save_json

REPO_ROOT = Path(__file__).resolve().parent.parent
CORPUS_SUBDIR = "reference-corpus"
SCHEMA_EVENT = "reference-event/v1"
SCHEMA_PRIORS = "reference-priors/v1"

ENV_CORPUS_ROOT = "LAZYOWN_REFERENCE_CORPUS"
ENV_GYM_ROOT = "GYM_INSTALL_PATH"

MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_LINE_CHARS = 1_000_000

SENSOR_CLASSES = frozenset(
    {"endpoint", "network", "identity", "cloud_audit", "web", "email", "unknown"}
)

TEXT_SUFFIXES = frozenset({".ndjson", ".jsonl", ".json", ".log", ".txt", ".csv"})
GZIP_SUFFIX = ".gz"

_ATTACK_PRIOR = 0.5
_Z_95 = 1.645
_EPOCH_MS_THRESHOLD = 10_000_000_000
_SECONDS_PER_MINUTE = 60.0
_MIN_MINUTES = 1.0
_MIN_SECRET_LEN = 4
_MIN_WINDOW_SPAN_SEC = 1.0
_PROXIMITY_FLOOR = 0.5
_PSEUDONYM_CHARS = 12
_MAX_STEM_CHARS = 100
_SAFE_STEM_HASH_CHARS = 10
_HOST_CHARS = 120
_RULE_CHARS = 160
_TECHNIQUE_CHARS = 40
_SEVERITY_CHARS = 40
_PHASE_CHARS = 40
_TEXT_DEFAULT_CHARS = 200
_FAILURE_TAIL_CHARS = 600
_EXACT_MATCH_RANK = 10_000
DEFAULT_CALIBRATION_WEIGHT = 0.25
_CALIBRATION_FLOOR = 0.02
_CALIBRATION_CEILING = 0.99
_LESSON_SITUATION_CHARS = 160
_LESSON_CONFIDENCE = 0.7
_BETA_PRIOR = 1.0
_BETA_TOTAL = 2.0
_CONTINUITY = 0.5
_RR_FLOOR = 1e-6
DEFAULT_EXPORT_LIMIT = 2000
DEFAULT_LESSON_LIMIT = 3
_LESSON_CONFIDENCE_WEIGHT = 0.1
_LESSON_PROMPT_CHARS = 220
_LESSON_TOKEN_RE = re.compile(r"[a-z0-9_]{3,}")
_PORT_SPEC_RE = re.compile(r"\A\d+(?:[,-]\d+)*\Z")
_PORT_VALUE_VERBS = frozenset({"nmap", "masscan", "naabu", "rustscan", "nc", "netcat", "ncat", "smbclient"})
_CRED_FLAGS = frozenset({"-p", "--password", "-pass", "--pass", "--passwd", "-password", "--pwd"})
_CRED_ASSIGN_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)\s*[:=]\s*([^\s,;\"']+)"
)
_FAILURE_MARKERS: tuple[str, ...] = (
    "connection refused",
    "could not connect",
    "failed",
    "error",
    "denied",
    "not found",
    "timed out",
    "no route to host",
    "invalid",
    "exception",
    "traceback",
    "locked",
    "unreachable",
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization|cookie|session)"
            r"(\s*[:=]\s*)([^\s,;\"']+)"
        ),
        r"\1\2***",
    ),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer ***"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "***"),
    (re.compile(r"\bASIA[0-9A-Z]{16}\b"), "***"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "***"),
    (re.compile(r"\b[0-9a-fA-F]{32}:[0-9a-fA-F]{32}\b"), "***"),
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "***",
    ),
)

_HOST_FIELD_PATHS: tuple[str, ...] = (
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
_TS_FIELD_PATHS: tuple[str, ...] = (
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
_SENSOR_FIELD_PATHS: tuple[str, ...] = (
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
_RULE_FIELD_PATHS: tuple[str, ...] = (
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
_SEVERITY_FIELD_PATHS: tuple[str, ...] = (
    "event.severity",
    "severity",
    "alert.severity",
    "level",
)
_TECHNIQUE_FIELD_PATHS: tuple[str, ...] = (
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
    confidence: float = _ATTACK_PRIOR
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


_FALLBACK_CORPUS_CONFIG: dict[str, Any] = {
    "enabled": True,
    "root": "",
    "calibration_weight": 0.25,
    "prior_weight": 0.3,
    "lessons_in_prompt": False,
    "batch_prompt_chars": 96000,
    "pseudonymize": True,
}


def reference_corpus_config() -> dict[str, Any]:
    """Return the resolved reference-corpus configuration."""
    try:
        from modules.orchestrator_config import FALLBACK_REFERENCE_CORPUS
        from modules.orchestrator_config import reference_corpus_config as _config
    except Exception:
        return dict(_FALLBACK_CORPUS_CONFIG)
    try:
        return _config()
    except Exception:
        return dict(FALLBACK_REFERENCE_CORPUS)


def gym_install_path() -> Path:
    """Resolve the configured heavy-asset storage root.

    Precedence matches the other gym consumers: explicit process export,
    then ``orchestrator.environment`` from the active profile and payload,
    then the sessions fallback. The configured value is never rewritten.

    Returns:
        Absolute storage root.
    """
    candidate = str(os.environ.get(ENV_GYM_ROOT, "") or "").strip()
    if not candidate:
        try:
            from modules import orchestrator_config

            candidate = str(orchestrator_config.environment().get(ENV_GYM_ROOT, "") or "").strip()
        except Exception:
            candidate = ""
    path = Path(candidate).expanduser() if candidate else Path("sessions/gym-storage")
    return path if path.is_absolute() else REPO_ROOT / path


def reference_root(create: bool = False) -> Path | None:
    """Resolve the local reference-corpus root.

    Precedence: ``LAZYOWN_REFERENCE_CORPUS``, then
    ``orchestrator.reference_corpus.root``, then the configured gym
    storage path plus ``reference-corpus``. Disabled returns ``None``.

    Args:
        create: Create the directory tree when True.

    Returns:
        Resolved path, or ``None`` when disabled.
    """
    config = reference_corpus_config()
    if not config.get("enabled", True):
        return None
    raw = str(os.environ.get(ENV_CORPUS_ROOT, "") or "").strip() or str(config.get("root", "") or "").strip()
    if raw:
        root = Path(raw).expanduser()
        if not root.is_absolute():
            root = REPO_ROOT / root
    else:
        root = gym_install_path() / CORPUS_SUBDIR
    if create:
        root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass
    return root


def corpus_ready(root: Path | None = None) -> bool:
    """Return True when the resolved corpus root exists."""
    target = root if root is not None else reference_root()
    return bool(target and Path(target).is_dir())


def iter_raw_lines(
    path: Path, max_bytes: int = MAX_FILE_BYTES, max_line: int = MAX_LINE_CHARS
) -> Iterator[str]:
    """Yield bounded decoded lines from a plain or gzip text file.

    Args:
        path: Source file.
        max_bytes: Total uncompressed byte cap.
        max_line: Per-line character cap.

    Yields:
        Decoded lines without their trailing newline.
    """
    opener = gzip.open if str(path).endswith(GZIP_SUFFIX) else open
    read = 0
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:  # type: ignore[operator]
        for line in handle:
            read += len(line.encode("utf-8", "replace"))
            if read > max_bytes:
                break
            yield line[:max_line].rstrip("\n")


def iter_raw_files(root: Path) -> Iterator[Path]:
    """Yield text telemetry files under ``root/raw`` in stable order.

    Args:
        root: Corpus root.

    Yields:
        Regular files with a supported text suffix.
    """
    raw = Path(root) / "raw"
    if not raw.is_dir():
        return
    for entry in sorted(raw.rglob("*")):
        if not entry.is_file() or entry.is_symlink():
            continue
        suffix = entry.suffix.lower()
        if suffix == GZIP_SUFFIX:
            suffix = Path(entry.stem).suffix.lower()
        if suffix in TEXT_SUFFIXES:
            yield entry


def _read_yaml(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        import yaml

        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_sensor_map(root: Path) -> dict[str, str]:
    """Load the local sensor-label to generic-class mapping."""
    data = _read_yaml(Path(root) / "mappings" / "sensors.yaml") or {}
    entries = data.get("sensors", data) if isinstance(data, dict) else {}
    mapping: dict[str, str] = {}
    if isinstance(entries, dict):
        for label, value in entries.items():
            if isinstance(value, str) and value in SENSOR_CLASSES:
                mapping[str(label).strip().lower()] = value
    return mapping


def load_technique_map(root: Path) -> dict[str, str]:
    """Load the local rule-name to technique mapping."""
    data = _read_yaml(Path(root) / "mappings" / "techniques.yaml") or {}
    entries = data.get("techniques", data) if isinstance(data, dict) else {}
    mapping: dict[str, str] = {}
    if isinstance(entries, dict):
        for label, value in entries.items():
            if isinstance(value, str) and value.strip():
                mapping[str(label).strip().lower()] = value.strip()
    return mapping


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
        return number / 1000.0 if number > _EPOCH_MS_THRESHOLD else number
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        number = float(text)
        return number / 1000.0 if number > _EPOCH_MS_THRESHOLD else number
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


def load_windows(root: Path) -> list[LabelWindow]:
    """Load weak-label windows from ``labels/windows.yaml``.

    Args:
        root: Corpus root.

    Returns:
        Ordered windows; malformed entries are dropped.
    """
    data = _read_yaml(Path(root) / "labels" / "windows.yaml") or {}
    entries = data.get("windows", []) if isinstance(data, dict) else []
    windows: list[LabelWindow] = []
    if not isinstance(entries, list):
        return windows
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        start = parse_ts(entry.get("start"))
        end = parse_ts(entry.get("end"))
        if start <= 0 or end <= start:
            continue
        techniques = entry.get("techniques") or []
        if isinstance(techniques, str):
            techniques = [techniques]
        techniques = tuple(str(item).strip() for item in techniques if str(item).strip())
        try:
            confidence = max(0.0, min(1.0, float(entry.get("confidence", _ATTACK_PRIOR) or _ATTACK_PRIOR)))
        except (TypeError, ValueError):
            confidence = _ATTACK_PRIOR
        windows.append(
            LabelWindow(
                start=start,
                end=end,
                techniques=techniques,
                confidence=confidence,
                source=str(entry.get("source", "milestone") or "milestone"),
            )
        )
    return windows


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
        span = max(window.end - window.start, _MIN_WINDOW_SPAN_SEC)
        center = (window.start + window.end) / 2.0
        proximity = max(0.0, 1.0 - abs(ts - center) / (span / 2.0))
        confidence = round(window.confidence * (_PROXIMITY_FLOOR + (1.0 - _PROXIMITY_FLOOR) * proximity), 4)
        if confidence > best[1]:
            best = (window.techniques[0], confidence)
    return best


def pseudonymize(host: str, salt: str) -> str:
    """Return a stable short pseudonym for a host name.

    Args:
        host: Raw host identifier.
        salt: Local secret salt.

    Returns:
        Twelve hex characters; empty host maps to ``unknown``.
    """
    text = str(host or "").strip().lower()
    if not text:
        return "unknown"
    return hashlib.sha256(f"{salt}:{text}".encode()).hexdigest()[:_PSEUDONYM_CHARS]


def local_salt(root: Path) -> str:
    """Return the local salt, creating it with restrictive permissions once."""
    path = Path(root) / "labels" / "salt.txt"
    try:
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
    except OSError:
        pass
    value = hashlib.sha256(f"{time.time_ns()}:{os.getpid()}".encode()).hexdigest()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n", encoding="utf-8")
        os.chmod(path, 0o600)
    except OSError:
        pass
    return value


def mask_secrets(text: str) -> str:
    """Mask credential-shaped values in one string.

    Args:
        text: Raw text.

    Returns:
        Text with passwords, tokens, keys, cookies, bearer values,
        access-key ids, JWTs, NTLM pairs and private keys replaced.
    """
    masked = str(text or "")
    for pattern, replacement in _SECRET_PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked


def command_secrets(command: str) -> set[str]:
    """Return credential-looking values embedded in a command line.

    Args:
        command: Command line.

    Returns:
        Values following credential flags or ``key=value`` assignments,
        excluding short and purely numeric tokens so ports survive.
    """
    import shlex

    text = str(command or "")
    values: set[str] = set()
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    port_tool = any(token.rsplit("/", 1)[-1].lower() in _PORT_VALUE_VERBS for token in tokens)
    for index, token in enumerate(tokens[:-1]):
        if token not in _CRED_FLAGS:
            continue
        value = tokens[index + 1].strip("'\"`,;)]}")
        if len(value) < _MIN_SECRET_LEN or value.isdigit():
            continue
        if token == "-p" and port_tool:
            continue
        if _PORT_SPEC_RE.match(value):
            continue
        values.add(value)
    for match in _CRED_ASSIGN_RE.finditer(text):
        value = match.group(2).strip("'\"`,;)]}")
        if len(value) >= _MIN_SECRET_LEN and not value.isdigit() and not _PORT_SPEC_RE.match(value):
            values.add(value)
    return values


def redact_values(text: str, values: Iterable[str]) -> str:
    """Replace every literal value in text with a mask.

    Args:
        text: Raw text.
        values: Values to redact, longest first.

    Returns:
        Redacted text.
    """
    out = str(text or "")
    for value in sorted({str(v) for v in values if str(v)}, key=len, reverse=True):
        out = out.replace(value, "***")
    return out


def scrub_tree(root: Path) -> int:
    """Redact embedded command secrets from a local artefact tree.

    Every credential-looking value found in a stored ``command`` field is
    removed from every text artefact under ``root`` afterwards, so a
    benchmark transcript never keeps a payload password it executed with.

    Args:
        root: Directory to scrub in place.

    Returns:
        Number of files changed.
    """
    base = Path(root)
    if not base.is_dir():
        return 0
    suffixes = TEXT_SUFFIXES | {".md", ".yaml", ".yml"}
    files = [
        path
        for path in base.rglob("*")
        if path.is_file() and not path.is_symlink() and path.suffix.lower() in suffixes
    ]
    secrets: set[str] = set()
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError:
                secrets |= command_secrets(text)
                continue
            secrets |= _secrets_in_value(row)
    if not secrets:
        return 0
    changed = 0
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        updated = redact_values(mask_secrets(text), secrets)
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            changed += 1
    return changed


def _secrets_in_value(value: Any) -> set[str]:
    """Return credential-looking values nested in a parsed JSON value."""
    if isinstance(value, str):
        return command_secrets(value)
    if isinstance(value, Mapping):
        found: set[str] = set()
        for key, item in value.items():
            found |= _secrets_in_value(key)
            found |= _secrets_in_value(item)
        return found
    if isinstance(value, (list, tuple)):
        found = set()
        for item in value:
            found |= _secrets_in_value(item)
        return found
    return set()


def _read_replay_rows(path: Path) -> Iterator[dict[str, Any]]:
    for line in iter_raw_lines(path):
        text = line.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and str(data.get("command", "") or ""):
            yield data


def _command_failed(output: str) -> bool:
    """Return True when the tail of an output reports a terminal failure.

    Warnings that appear mid-output (a Kerberos TGT warning followed by a
    successful NTLM fallback) must not turn a successful command into a
    failed one, so the marker scan is confined to the final lines plus a
    few unambiguous whole-output signals.

    Args:
        output: Captured command output.

    Returns:
        True when the command looks failed.
    """
    lowered = str(output or "").lower()
    tail = lowered.strip()[-_FAILURE_TAIL_CHARS:]
    if any(marker in tail for marker in _FAILURE_MARKERS):
        return True
    return bool(
        re.search(
            r"(exit (code|status)[: ]+[1-9]|command not found|traceback \(most recent call last\))",
            lowered,
        )
    )


def planner_priors_from_replay(path: Path) -> dict[str, Any]:
    """Derive tool-class yield priors from a replay index.

    Each command's leading verb becomes the tool class the
    planner ranks on. The prior is the Beta(1, 1) posterior mean over
    observed successes, so small samples stay near neutral.

    Args:
        path: Replay JSONL with ``command`` and ``output``.

    Returns:
        ``reference-planner-priors/v1`` with ``classes`` and ``samples``.
    """
    counts: dict[str, list[int]] = {}
    for row in _read_replay_rows(Path(path)):
        verb = str(row.get("command", "")).split()[0].lower()
        if not verb:
            continue
        bucket = counts.setdefault(verb, [0, 0])
        bucket[0] += 1
        if not _command_failed(str(row.get("output", "") or "")):
            bucket[1] += 1
    classes = {name: round(_beta_mean(ok, total), 4) for name, (total, ok) in sorted(counts.items())}
    return {
        "schema": "reference-planner-priors/v1",
        "classes": classes,
        "samples": {name: total for name, (total, _ok) in sorted(counts.items())},
    }


def planner_priors_from_verb_priors(path: Path) -> dict[str, Any]:
    """Derive tool-class priors from the loop's verb outcome ledger.

    Args:
        path: ``verb_priors.json`` mapping phase -> stack -> verb -> counts.

    Returns:
        ``reference-planner-priors/v1`` with Beta-smoothed class values.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    totals: dict[str, list[int]] = {}
    if isinstance(data, dict):
        for section in data.values():
            if not isinstance(section, Mapping):
                continue
            for verbs in section.values():
                if not isinstance(verbs, Mapping):
                    continue
                for verb, stats in verbs.items():
                    if not isinstance(stats, Mapping):
                        continue
                    try:
                        total = int(stats.get("total", 0) or 0)
                        success = int(stats.get("success", 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    if total <= 0:
                        continue
                    bucket = totals.setdefault(str(verb), [0, 0])
                    bucket[0] += total
                    bucket[1] += success
    classes = {
        verb: round(_beta_mean(success, total), 4)
        for verb, (total, success) in sorted(totals.items())
    }
    return {
        "schema": "reference-planner-priors/v1",
        "source": "verb_priors",
        "classes": classes,
        "samples": {verb: total for verb, (total, _success) in sorted(totals.items())},
    }


def write_planner_priors(priors: Mapping[str, Any], path: Path) -> Path:
    """Persist planner priors atomically.

    Args:
        priors: Planner prior mapping.
        path: Destination JSON.

    Returns:
        The written path.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_json(destination, dict(priors))
    return destination


def _matching_prior(technique: str, techniques: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the most specific prior for a technique.

    An exact id wins over any parent or child prefix; between non-exact
    matches the longest shared prefix wins, so ``T1078.004`` never borrows
    the rate of the coarser ``T1078``.
    """
    best = None
    best_rank = -1
    for key, entry in techniques.items():
        if not _technique_matches(technique, str(key)) or not isinstance(entry, Mapping):
            continue
        shared = 0
        for left, right in zip(technique, str(key), strict=False):
            if left != right:
                break
            shared += 1
        rank = _EXACT_MATCH_RANK if str(key) == technique else shared
        if rank > best_rank:
            best = entry
            best_rank = rank
    return best


def calibration_from_priors(
    priors: Mapping[str, Any], rules: Iterable[Any], weight: float = DEFAULT_CALIBRATION_WEIGHT
) -> dict[str, float]:
    """Map corpus relative rates onto detection rule probabilities.

    Args:
        priors: ``reference-priors/v1`` document.
        rules: Objects exposing ``rule_id``, ``mitre_technique`` and
            ``base_probability``.
        weight: Exponent applied to the conservative relative-risk bound.

    Returns:
        Rule id to calibrated probability, clamped to [0.02, 0.99].
    """
    techniques = priors.get("techniques") if isinstance(priors, Mapping) else None
    if not isinstance(techniques, Mapping):
        return {}
    exponent = max(0.0, min(1.0, float(weight or 0.0)))
    out: dict[str, float] = {}
    for rule in rules:
        entry = _matching_prior(str(rule.mitre_technique), techniques)
        if entry is None:
            continue
        try:
            rr_low = max(0.0, float(entry.get("rr_low", 1.0) or 1.0))
            base = max(0.0, min(1.0, float(rule.base_probability)))
        except (TypeError, ValueError):
            continue
        out[str(rule.rule_id)] = round(max(_CALIBRATION_FLOOR, min(_CALIBRATION_CEILING, base * (rr_low**exponent))), 4)
    return out


def lessons_from_traffic(task: str, sessions_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Derive generic lessons from one loop task's traffic trace.

    Args:
        task: Task id.
        sessions_dir: Sessions root override.

    Returns:
        Deduplicated lesson mappings with a stable id per
        ``(verb, failure_class)``.
    """
    from modules.chain_distill import locate_traces
    from modules.failure_verdict import FailureClass, classify_failure

    messages = {
        FailureClass.LOCKOUT: "Account lockout observed; stop the spray family and pivot.",
        FailureClass.PERMISSION: "Permission denied; prefer an alternate privilege path over retrying.",
        FailureClass.AUTH: "Authentication failed; validate credentials before reuse.",
        FailureClass.TOOL_MISSING: "Tool unavailable on host; prefer a native or present alternative.",
        FailureClass.TIMEOUT: "Step timed out; reduce scope or raise the verb timeout.",
        FailureClass.NETWORK: "Network failure; confirm reachability and port before retrying.",
    }
    _exp, traffic = locate_traces(task, sessions_dir)
    if traffic is None:
        return []
    seen: set[tuple[str, str]] = set()
    lessons: list[dict[str, Any]] = []
    for row in _read_jsonl_rows(Path(traffic)):
        command = str(row.get("command", "") or "")
        output = str(row.get("output", "") or "")
        if not command or not output:
            continue
        verdict = classify_failure(command, output)
        message = messages.get(verdict.failure_class)
        if message is None:
            continue
        verb = command.split()[0].lower()
        key = (verb, verdict.failure_class.value)
        if key in seen:
            continue
        seen.add(key)
        lessons.append(
            {
                "id": f"{task}:{verb}:{verdict.failure_class.value}",
                "phase": "",
                "tool_class": verb,
                "situation": command[:_LESSON_SITUATION_CHARS],
                "lesson": message,
                "evidence_ref": str(row.get("digest", "") or ""),
                "confidence": _LESSON_CONFIDENCE,
            }
        )
    return lessons


def append_lessons(root: Path, lessons: Iterable[Mapping[str, Any]]) -> int:
    """Append new lessons by id to ``derived/lessons.jsonl``.

    Args:
        root: Corpus root.
        lessons: Candidate lessons.

    Returns:
        Number of new rows written.
    """
    path = Path(root) / "derived" / "lessons.jsonl"
    existing = load_lessons(root)
    known = {str(row.get("id", "")) for row in existing}
    fresh: list[dict[str, Any]] = []
    for row in lessons:
        lesson_id = str(row.get("id", ""))
        if lesson_id in known:
            continue
        known.add(lesson_id)
        fresh.append(dict(row))
    if not fresh:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in fresh:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(fresh)


def _read_jsonl_rows(path: Path) -> Iterator[dict[str, Any]]:
    for line in iter_raw_lines(path):
        text = line.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            yield data


def _first_path(row: Mapping[str, Any], paths: Sequence[str]) -> Any:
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


def _text(value: Any, limit: int = _TEXT_DEFAULT_CHARS) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return mask_secrets(str(value))[:limit]


def normalize_row(
    row: Mapping[str, Any],
    sensor_map: Mapping[str, str],
    technique_map: Mapping[str, str],
    windows: Sequence[LabelWindow],
    salt: str,
    pseudonymize_hosts: bool = True,
    raw_ref: str = "",
) -> ReferenceEvent | None:
    """Normalise one raw telemetry mapping into a :class:`ReferenceEvent`.

    Args:
        row: Raw mapping.
        sensor_map: Local sensor-label mapping.
        technique_map: Local rule-name mapping.
        windows: Weak-label windows.
        salt: Pseudonymisation salt.
        pseudonymize_hosts: Whether to hash host identifiers.
        raw_ref: Pointer to the source line.

    Returns:
        The event, or ``None`` when the row has no usable timestamp.
    """
    source = row.get("_source")
    if isinstance(source, Mapping):
        merged = dict(source)
        for key, value in row.items():
            if key != "_source":
                merged.setdefault(key, value)
        row = merged
    ts = parse_ts(_first_path(row, _TS_FIELD_PATHS))
    if ts <= 0:
        return None
    host = _text(_first_path(row, _HOST_FIELD_PATHS), _HOST_CHARS) or "unknown"
    host_id = pseudonymize(host, salt) if pseudonymize_hosts else host
    sensor_label = _text(_first_path(row, _SENSOR_FIELD_PATHS), _HOST_CHARS).lower()
    sensor_class = sensor_map.get(sensor_label)
    if sensor_class is None:
        sensor_class = next(
            (value for key, value in sensor_map.items() if key and key in sensor_label), "unknown"
        )
    rule = _text(_first_path(row, _RULE_FIELD_PATHS), _RULE_CHARS)
    technique = _text(_first_path(row, _TECHNIQUE_FIELD_PATHS), _TECHNIQUE_CHARS)
    if not technique and rule:
        technique = technique_map.get(rule.lower(), "")
    confidence = 0.0
    if not technique:
        technique, confidence = weak_label(ts, windows)
    elif windows:
        _, confidence = weak_label(ts, windows)
    severity = _text(_first_path(row, _SEVERITY_FIELD_PATHS), _SEVERITY_CHARS).lower()
    phase = _text(row.get("phase"), _PHASE_CHARS)
    return ReferenceEvent(
        ts=ts,
        host_id=host_id,
        sensor_class=sensor_class,
        technique=technique,
        source_rule=rule,
        severity=severity,
        phase=phase,
        confidence=confidence,
        raw_ref=raw_ref,
    )


def _safe_stem(path: Path, base: Path | None = None) -> str:
    """Return a filesystem-safe, collision-free output stem for one source.

    Files from different subtrees frequently share a basename (every host
    ships its own ``conn.log``), so a short hash of the path relative to the
    raw root is appended. Without it the last file would overwrite the
    normalised events of every earlier file with the same name.

    Args:
        path: Source file.
        base: Raw root used to compute the relative path; the parent when
            omitted.

    Returns:
        A stable stem safe for the derived/events directory.
    """
    stem = path.name
    if stem.endswith(GZIP_SUFFIX):
        stem = stem[: -len(GZIP_SUFFIX)]
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem)[:_MAX_STEM_CHARS] or "events"
    try:
        relative = path.relative_to(base) if base is not None else path
    except ValueError:
        relative = path
    digest = hashlib.sha256(str(relative).encode("utf-8")).hexdigest()[:_SAFE_STEM_HASH_CHARS]
    return f"{stem}_{digest}"


def ingest(root: Path | None = None, include: Sequence[str] | None = None) -> IngestReport:
    """Normalise raw telemetry files into ``derived/events``.

    Args:
        root: Corpus root; resolved when omitted.
        include: Optional path substrings; only matching files are read.

    Returns:
        Counters for the run; an empty report when the corpus is absent.
    """
    target = Path(root) if root is not None else reference_root()
    report = IngestReport()
    if not target or not Path(target).is_dir():
        return report
    config = reference_corpus_config()
    sensor_map = load_sensor_map(target)
    technique_map = load_technique_map(target)
    windows = load_windows(target)
    salt = local_salt(target)
    out_dir = Path(target) / "derived" / "events"
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, int] = {}
    patterns = [str(item).lower() for item in (include or []) if str(item).strip()]
    for path in iter_raw_files(target):
        if patterns and not any(pattern in str(path).lower() for pattern in patterns):
            continue
        report.files += 1
        out_path = out_dir / f"{_safe_stem(path, Path(target) / 'raw')}.ndjson"
        tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
        written_before = report.written
        seen: set[tuple[Any, ...]] = set()
        try:
            with tmp_path.open("w", encoding="utf-8") as handle:
                for number, line in enumerate(iter_raw_lines(path), start=1):
                    text = line.strip()
                    if not text:
                        continue
                    try:
                        row = json.loads(text)
                    except json.JSONDecodeError:
                        report.note_skip("not-json")
                        continue
                    if not isinstance(row, dict):
                        report.note_skip("not-mapping")
                        continue
                    report.rows += 1
                    event = normalize_row(
                        row,
                        sensor_map,
                        technique_map,
                        windows,
                        salt,
                        pseudonymize_hosts=bool(config.get("pseudonymize", True)),
                        raw_ref=f"{path.name}:{number}",
                    )
                    if event is None:
                        report.note_skip("no-timestamp")
                        continue
                    key = (event.ts, event.host_id, event.source_rule, event.technique)
                    if key in seen:
                        report.note_skip("duplicate")
                        continue
                    seen.add(key)
                    handle.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
                    report.written += 1
            tmp_path.replace(out_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        manifest[out_path.name] = report.written - written_before
    save_json(
        out_dir / "manifest.json",
        {
            "schema": "reference-events-manifest/v1",
            "generated": time.time(),
            "files": manifest,
            "total": report.written,
        },
    )
    return report


def read_events(root: Path | None = None) -> Iterator[ReferenceEvent]:
    """Yield every normalised event under ``derived/events``.

    Args:
        root: Corpus root; resolved when omitted.

    Yields:
        Parsed events; malformed lines are skipped.
    """
    target = Path(root) if root is not None else reference_root()
    if not target:
        return
    events_dir = Path(target) / "derived" / "events"
    if not events_dir.is_dir():
        return
    for path in sorted(events_dir.glob("*.ndjson")):
        for line in iter_raw_lines(path):
            text = line.strip()
            if not text:
                continue
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                yield ReferenceEvent.from_dict(data)


def _window_union_minutes(windows: Sequence[LabelWindow]) -> float:
    if not windows:
        return 0.0
    spans = sorted((w.start, w.end) for w in windows)
    total = 0.0
    current_start, current_end = spans[0]
    for start, end in spans[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            total += current_end - current_start
            current_start, current_end = start, end
    total += current_end - current_start
    return total / 60.0


def _beta_mean(hits: float, samples: float) -> float:
    """Return the Beta(1, 1) posterior mean for a hit/total pair."""
    return (hits + _BETA_PRIOR) / (samples + _BETA_TOTAL)


def _relative_risk(count_attack: float, minutes_attack: float, count_base: float, minutes_base: float) -> dict[str, float]:
    rate_attack = (count_attack + _CONTINUITY) / max(minutes_attack, _MIN_MINUTES)
    rate_base = (count_base + _CONTINUITY) / max(minutes_base, _MIN_MINUTES)
    ratio = rate_attack / rate_base if rate_base > 0 else 1.0
    error = math.sqrt(1.0 / (count_attack + _CONTINUITY) + 1.0 / (count_base + _CONTINUITY))
    low = math.exp(math.log(ratio) - _Z_95 * error) if ratio > 0 else 0.0
    return {
        "rr": round(ratio, 4),
        "rr_low": round(max(low, _RR_FLOOR), 4),
        "rate_attack": round(rate_attack, 6),
        "rate_baseline": round(rate_base, 6),
    }


def aggregate_priors(
    events: Iterable[ReferenceEvent], windows: Sequence[LabelWindow]
) -> dict[str, Any]:
    """Aggregate relative alert rates per technique and sensor class.

    Counts inside labelled windows are attack evidence; everything else is
    the baseline. Without per-step ground truth this is a relative signal,
    never an absolute detection probability.

    Args:
        events: Normalised events.
        windows: Weak-label windows.

    Returns:
        ``reference-priors/v1`` mapping with per-technique and
        per-sensor relative rates.
    """
    attack_minutes = _window_union_minutes(windows)
    timestamps: list[float] = []
    counts: dict[str, dict[str, list[float]]] = {}
    for event in events:
        if event.ts <= 0:
            continue
        timestamps.append(event.ts)
        if not event.technique:
            continue
        in_attack = any(window.contains(event.ts) for window in windows)
        bucket = counts.setdefault(event.technique, {})
        sensor = bucket.setdefault(event.sensor_class, [0.0, 0.0])
        sensor[0 if in_attack else 1] += 1.0
    if timestamps:
        span_minutes = max((max(timestamps) - min(timestamps)) / _SECONDS_PER_MINUTE, _MIN_MINUTES)
    else:
        span_minutes = _MIN_MINUTES
    base_minutes = max(span_minutes - attack_minutes, _MIN_MINUTES)
    techniques: dict[str, Any] = {}
    for technique, sensors in sorted(counts.items()):
        relevant = [
            window
            for window in windows
            if any(_technique_matches(technique, label) for label in window.techniques)
        ]
        technique_attack_minutes = _window_union_minutes(relevant or windows) or attack_minutes or _MIN_MINUTES
        aggregate_a = sum(values[0] for values in sensors.values())
        aggregate_b = sum(values[1] for values in sensors.values())
        entry = {
            "n_attack": int(aggregate_a),
            "n_baseline": int(aggregate_b),
            "attack_minutes": round(technique_attack_minutes, 3),
            "sensor_classes": {
                sensor: {
                    "n_attack": int(values[0]),
                    "n_baseline": int(values[1]),
                    **_relative_risk(values[0], technique_attack_minutes, values[1], base_minutes),
                }
                for sensor, values in sorted(sensors.items())
            },
            **_relative_risk(aggregate_a, technique_attack_minutes, aggregate_b, base_minutes),
        }
        techniques[technique] = entry
    return {
        "schema": SCHEMA_PRIORS,
        "generated": time.time(),
        "method": "relative_rate",
        "exposure_minutes": {
            "attack": round(attack_minutes, 3),
            "baseline": round(base_minutes, 3),
        },
        "techniques": techniques,
    }


def _technique_matches(observed: str, catalogued: str) -> bool:
    """Return True when two technique ids share a prefix hierarchy."""
    left = str(observed or "").strip()
    right = str(catalogued or "").strip()
    if not left or not right:
        return False
    return left == right or left.startswith(f"{right}.") or right.startswith(f"{left}.")


def coverage_gap(events: Iterable[ReferenceEvent], rules: Iterable[Any]) -> dict[str, Any]:
    """Compare observed techniques with the detection rule catalogue.

    Args:
        events: Normalised events.
        rules: Objects exposing ``rule_id`` and ``mitre_technique``.

    Returns:
        Mapping with observed counts, techniques no rule covers and
        rules whose technique never appears.
    """
    counts: dict[str, int] = {}
    for event in events:
        if event.technique:
            counts[event.technique] = counts.get(event.technique, 0) + 1
    catalogue = [(str(rule.rule_id), str(rule.mitre_technique)) for rule in rules]
    uncovered = [
        {"technique": technique, "events": count}
        for technique, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if not any(_technique_matches(technique, mitre) for _, mitre in catalogue)
    ]
    unused_rules = [
        rule_id
        for rule_id, mitre in catalogue
        if not any(_technique_matches(technique, mitre) for technique in counts)
    ]
    return {
        "schema": "reference-coverage/v1",
        "observed_techniques": len(counts),
        "uncovered": uncovered,
        "unused_rules": unused_rules,
    }


def write_priors(priors: Mapping[str, Any], path: Path) -> None:
    """Persist aggregated priors atomically."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_json(destination, dict(priors))


def load_priors(root: Path | None = None) -> dict[str, Any]:
    """Load aggregated priors from the corpus root, empty when absent."""
    target = Path(root) if root is not None else reference_root()
    if not target:
        return {}
    return load_json(Path(target) / "derived" / "priors" / "detection.json", {})


def load_lessons(root: Path | None = None) -> list[dict[str, Any]]:
    """Load local reference lessons from ``derived/lessons.jsonl``.

    Args:
        root: Corpus root; resolved when omitted.

    Returns:
        Parsed lesson mappings; malformed lines are skipped.
    """
    target = Path(root) if root is not None else reference_root()
    if not target:
        return []
    path = Path(target) / "derived" / "lessons.jsonl"
    lessons: list[dict[str, Any]] = []
    if not path.is_file():
        return lessons
    for line in iter_raw_lines(path):
        text = line.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            lessons.append(data)
    return lessons


def _lesson_tokens(text: str) -> set[str]:
    return {token for token in _LESSON_TOKEN_RE.findall(str(text).lower())}


def rank_lessons(
    intent: str, lessons: Sequence[Mapping[str, Any]], limit: int = DEFAULT_LESSON_LIMIT
) -> list[dict[str, Any]]:
    """Rank lessons by token overlap with an intent.

    Args:
        intent: Goal or intent text.
        lessons: Candidate lessons.
        limit: Maximum rows returned.

    Returns:
        Best lessons first, each with a ``score`` key.
    """
    wanted = _lesson_tokens(intent)
    if not wanted:
        return []
    scored: list[tuple[float, dict[str, Any]]] = []
    for lesson in lessons:
        haystack = " ".join(
            str(lesson.get(key, "") or "") for key in ("situation", "lesson", "tool_class", "phase")
        )
        candidate = _lesson_tokens(haystack)
        if not candidate:
            continue
        overlap = len(wanted & candidate)
        if not overlap:
            continue
        score = overlap / (len(wanted) ** 0.5 * len(candidate) ** 0.5)
        try:
            score += _LESSON_CONFIDENCE_WEIGHT * float(lesson.get("confidence", 0.0) or 0.0)
        except (TypeError, ValueError):
            pass
        row = dict(lesson)
        row["score"] = round(score, 4)
        scored.append((score, row))
    scored.sort(key=lambda item: -item[0])
    return [row for _, row in scored[: max(1, int(limit))]]


def lessons_context(intent: str, limit: int = DEFAULT_LESSON_LIMIT, root: Path | None = None) -> str:
    """Render the best matching reference lessons as one prompt block.

    Args:
        intent: Goal or intent text.
        limit: Maximum lessons.
        root: Corpus root; resolved when omitted.

    Returns:
        Newline-joined lesson bullets, empty when nothing matches.
    """
    ranked = rank_lessons(intent, load_lessons(root), limit=limit)
    if not ranked:
        return ""
    lines = ["Reference lessons (local prior, not ground truth):"]
    for row in ranked:
        lines.append(f"- [{row.get('phase', '')}] {str(row.get('lesson', ''))[:_LESSON_PROMPT_CHARS]}")
    return "\n".join(lines)


def _snapshot_download():
    """Return the Hugging Face snapshot downloader.

    Raises:
        RuntimeError: When ``huggingface_hub`` is not installed.
    """
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise RuntimeError("huggingface_hub is not installed; pip install huggingface_hub") from exc
    return snapshot_download


def verify_checksums(root: Path) -> dict[str, int]:
    """Verify every SHA256SUMS manifest under a directory tree.

    Args:
        root: Directory that holds the downloaded files.

    Returns:
        Counters ``checked``, ``ok``, ``bad`` and ``missing``.
    """
    checked = ok = bad = missing = 0
    for sums in Path(root).rglob("SHA256SUMS"):
        base = sums.parent
        for line in iter_raw_lines(sums):
            text = line.strip()
            if not text:
                continue
            digest, _, relative = text.partition(" ")
            digest = digest.lstrip("*")
            relative = relative.lstrip("*").strip()
            if not digest or not relative:
                continue
            path = base / relative
            if not path.is_file():
                path = Path(root) / relative
            if not path.is_file():
                missing += 1
                continue
            checked += 1
            hasher = hashlib.sha256()
            try:
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1 << 20), b""):
                        hasher.update(chunk)
            except OSError:
                missing += 1
                continue
            if hasher.hexdigest().lower() == digest.lower():
                ok += 1
            else:
                bad += 1
    return {"checked": checked, "ok": ok, "bad": bad, "missing": missing}


def fetch_remote(
    repo: str,
    includes: Sequence[str],
    root: Path | None = None,
    token: str = "",
    ingest_after: bool = False,
) -> dict[str, Any]:
    """Download selected remote files into ``<root>/raw``.

    The repository id and include patterns are operator input, never
    constants in this repository. A gated repository is reported with the
    authentication step instead of a traceback.

    Args:
        repo: Dataset repository id.
        includes: Allowed file patterns; empty refuses a full download.
        root: Corpus root; resolved when omitted.
        token: Optional access token (falls back to the hub's stored one).
        ingest_after: Run :func:`ingest` after a successful download.

    Returns:
        Mapping with ``ok``, ``gated``, ``error``, ``path`` and
        ``checksums`` keys.
    """
    target = Path(root) if root is not None else reference_root(create=True)
    if target is None:
        return {"ok": False, "gated": False, "error": "reference corpus is disabled", "root": ""}
    if not str(repo or "").strip():
        return {"ok": False, "gated": False, "error": "repository id is required", "root": str(target)}
    if not includes:
        return {
            "ok": False,
            "gated": False,
            "error": "at least one --include pattern is required to avoid a full download",
            "root": str(target),
        }
    raw = target / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "repo_id": str(repo),
        "repo_type": "dataset",
        "allow_patterns": list(includes),
        "local_dir": str(raw),
    }
    if token:
        kwargs["token"] = token
    try:
        downloader = _snapshot_download()
        path = downloader(**kwargs)
    except Exception as exc:
        text = str(exc)
        gated = type(exc).__name__ == "GatedRepoError"
        if gated and ("403" in text or "authorized list" in text.lower()):
            message = (
                "access not granted: authenticated, but the account is not authorised for this "
                "gated dataset; request access on its Hub page and retry"
            )
        elif gated:
            message = (
                "dataset is gated: accept its terms on the Hub and authenticate "
                "(hf auth login or export HF_TOKEN)"
            )
        else:
            message = text[:300]
        return {
            "ok": False,
            "gated": gated,
            "error": message,
            "root": str(target),
        }
    result: dict[str, Any] = {
        "ok": True,
        "gated": False,
        "error": "",
        "path": str(path),
        "root": str(target),
        "checksums": verify_checksums(raw),
    }
    if ingest_after:
        result["ingest"] = ingest(target).to_dict()
    return result


def rule_from_field(field: str, value: str, op: str = "eq") -> str:
    """Render one defence-eval rule as JSON.

    Args:
        field: Event field name.
        value: Expected value.
        op: ``eq``, ``neq`` or ``contains``.

    Returns:
        JSON text with one condition.
    """
    return json.dumps({"version": 1, "all": [{"field": str(field), "op": str(op), "value": str(value)}]})


def export_window(
    root: Path | None = None,
    path: Path | None = None,
    attack: bool = True,
    limit: int = DEFAULT_EXPORT_LIMIT,
) -> int:
    """Export normalised events from attack or baseline windows as JSONL.

    Args:
        root: Corpus root; resolved when omitted.
        path: Destination file; required.
        attack: True for events inside labelled windows, False for the
            baseline.
        limit: Maximum rows.

    Returns:
        Number of rows written; zero when the corpus or destination is
        missing.
    """
    target = Path(root) if root is not None else reference_root()
    if not target or path is None:
        return 0
    windows = load_windows(target)
    written = 0
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8") as handle:
        for event in read_events(target):
            inside = any(window.contains(event.ts) for window in windows)
            if inside is not attack:
                continue
            row = {
                "ts": event.ts,
                "host": event.host_id,
                "sensor": event.sensor_class,
                "technique": event.technique,
                "rule": event.source_rule,
                "severity": event.severity,
                "phase": event.phase,
            }
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            written += 1
            if written >= max(1, int(limit)):
                break
    return written


def status(root: Path | None = None) -> dict[str, Any]:
    """Return a compact readiness summary for the corpus root.

    Args:
        root: Corpus root; resolved when omitted.

    Returns:
        Mapping with path, readiness, mapping presence and counts.
    """
    target = Path(root) if root is not None else reference_root()
    if not target:
        return {"enabled": False, "root": "", "ready": False}
    manifest = load_json(target / "derived" / "events" / "manifest.json", {})
    events = int(manifest.get("total", 0) or 0) if isinstance(manifest, dict) else 0
    priors_path = target / "derived" / "priors" / "detection.json"
    return {
        "enabled": True,
        "root": str(target),
        "ready": target.is_dir(),
        "raw_files": sum(1 for _ in iter_raw_files(target)),
        "events": events,
        "mappings": {
            "sensors": bool(load_sensor_map(target)),
            "techniques": bool(load_technique_map(target)),
        },
        "windows": len(load_windows(target)),
        "priors": priors_path.is_file(),
    }
