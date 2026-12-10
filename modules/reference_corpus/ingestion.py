"""Raw telemetry ingestion into the normalised event store.

Bounded readers keep a huge capture from exhausting memory, mapping files
translate vendor labels into the generic schema, and one pass per raw file
writes deduplicated events atomically under ``derived/events``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from modules.reference_corpus.config import reference_corpus_config, reference_root
from modules.reference_corpus.events import (
    ATTACK_PRIOR,
    HOST_CHARS,
    HOST_FIELD_PATHS,
    PHASE_CHARS,
    RULE_CHARS,
    RULE_FIELD_PATHS,
    SENSOR_CLASSES,
    SENSOR_FIELD_PATHS,
    SEVERITY_CHARS,
    SEVERITY_FIELD_PATHS,
    TECHNIQUE_CHARS,
    TECHNIQUE_FIELD_PATHS,
    TS_FIELD_PATHS,
    IngestReport,
    LabelWindow,
    ReferenceEvent,
    first_path,
    parse_ts,
    weak_label,
)
from modules.reference_corpus.normalization import GZIP_SUFFIX, TEXT_SUFFIXES, mask_secrets, pseudonymize

MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_LINE_CHARS = 1_000_000

_MAX_STEM_CHARS = 100
_SAFE_STEM_HASH_CHARS = 10
_TEXT_DEFAULT_CHARS = 200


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
        while True:
            line = handle.readline(max_line + 1)
            if not line:
                break
            read += len(line.encode("utf-8", "replace"))
            if read > max_bytes:
                break
            if len(line) > max_line:
                kept = line[:max_line]
                while line and not line.endswith("\n"):
                    line = handle.readline(max_line + 1)
                    read += len(line.encode("utf-8", "replace"))
                yield kept.rstrip("\n")
                continue
            yield line.rstrip("\n")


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
    """Read one YAML document, returning None when absent or unreadable."""
    if not path.is_file():
        return None
    try:
        import yaml
    except ImportError:
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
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
            confidence = max(0.0, min(1.0, float(entry.get("confidence", ATTACK_PRIOR) or ATTACK_PRIOR)))
        except (TypeError, ValueError):
            confidence = ATTACK_PRIOR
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
    ts = parse_ts(first_path(row, TS_FIELD_PATHS))
    if ts <= 0:
        return None
    host = _text(first_path(row, HOST_FIELD_PATHS), HOST_CHARS) or "unknown"
    host_id = pseudonymize(host, salt) if pseudonymize_hosts else host
    sensor_label = _text(first_path(row, SENSOR_FIELD_PATHS), HOST_CHARS).lower()
    sensor_class = sensor_map.get(sensor_label)
    if sensor_class is None:
        sensor_class = next(
            (value for key, value in sensor_map.items() if key and key in sensor_label), "unknown"
        )
    rule = _text(first_path(row, RULE_FIELD_PATHS), RULE_CHARS)
    technique = _text(first_path(row, TECHNIQUE_FIELD_PATHS), TECHNIQUE_CHARS)
    if not technique and rule:
        technique = technique_map.get(rule.lower(), "")
    confidence = 0.0
    if not technique:
        technique, confidence = weak_label(ts, windows)
    elif windows:
        _, confidence = weak_label(ts, windows)
    severity = _text(first_path(row, SEVERITY_FIELD_PATHS), SEVERITY_CHARS).lower()
    phase = _text(row.get("phase"), PHASE_CHARS)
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
    import time

    from core.atomic_store import save_json
    from modules.reference_corpus.normalization import local_salt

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
