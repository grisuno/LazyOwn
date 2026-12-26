"""Matrix row schema, aggregation, promotion gates and Markdown rendering.

Single home for the measurement-log contract: oracle rows, report
normalization, per-configuration summaries and the criteria that promote a
row into published coverage. Pure functions over mappings so the oracle,
reports and CLI stay free of duplicated schema logic.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from modules.beacon_mutation.longevity import lineage_fields, sensor_signature

MEASUREMENT_CATALOGUE = "catalogue"
MEASUREMENT_BASELINE = "baseline_exploratory"
MEASUREMENT_ORACLE = "oracle_measured"
MEASUREMENT_CLASSES = frozenset({MEASUREMENT_CATALOGUE, MEASUREMENT_BASELINE, MEASUREMENT_ORACLE})

ORACLE_SCOPE_LAB = "lab_only"
ORACLE_SCOPE_UNKNOWN = "unknown"

SURFACE_UNKNOWN = "unknown"
DETECTION_SURFACES = frozenset({"artifact_static", "process_behavior", "memory", "network", SURFACE_UNKNOWN})

STATE_BLOCKED = "blocked"
STATE_ALERTED = "alerted"
STATE_TELEMETRY_ONLY = "telemetry_only"
STATE_ABSENT = "absent"
STATE_INCONCLUSIVE = "inconclusive"
PROMOTABLE_VERDICTS = frozenset({"clean", STATE_BLOCKED, STATE_ALERTED, STATE_TELEMETRY_ONLY})

RUNTIME_UNKNOWN = "unknown"
RUNTIME_BY_TRANSPORT = {
    "winbox": "winbox",
    "docker": "docker",
    "winrm": "vm",
}

CANDIDATE_INDEX_RE = re.compile(r"cand_(\d+)", re.IGNORECASE)
CONFIG_DIMENSIONS = ("technique", "sensor", "version", "policy", "cloud_connectivity", "platform", "runtime")


def runtime_label(machine: Any) -> str:
    """Map an EDR machine transport to the matrix runtime dimension.

    Args:
        machine: Machine mapping returned by ``edr_targets`` or ``None``.

    Returns:
        ``winbox``, ``docker``, ``vm`` or ``unknown``.
    """
    transport = str(getattr(machine, "transport", "") or "").strip().lower()
    return RUNTIME_BY_TRANSPORT.get(transport, RUNTIME_UNKNOWN)


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 form."""
    return datetime.now(UTC).isoformat()


def normalize_surface(value: Any) -> str:
    """Return a valid detection surface or ``unknown``.

    Args:
        value: Declared surface from profile matrix metadata.

    Returns:
        A member of :data:`DETECTION_SURFACES`.
    """
    surface = str(value or "").strip().lower()
    return surface if surface in DETECTION_SURFACES else SURFACE_UNKNOWN


def build_matrix_row(
    profile: Any,
    *,
    state: str,
    verdict: str,
    canary: Mapping[str, Any] | None = None,
    ground_truth: Mapping[str, Any] | None = None,
    telemetry_verified: bool = False,
    telemetry_recorded: bool | None = None,
    detected: bool = False,
    blocked: bool = False,
    checkin: Mapping[str, Any] | None = None,
    beacon_loop: Mapping[str, Any] | None = None,
    accepted: bool = False,
    runtime: str = RUNTIME_UNKNOWN,
    reason: str = "",
    dwell_sec: float = 0.0,
    metrics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one oracle matrix row with configuration and evidence fields.

    Args:
        profile: EDR profile resolved by the oracle, or ``None``.
        state: Detection state (``blocked``, ``alerted``, ``telemetry_only``,
            ``absent`` or ``inconclusive``).
        verdict: Oracle verdict string.
        canary: Positive-control observation mapping.
        ground_truth: Independent ground-truth observation mapping.
        telemetry_verified: Pipeline liveness/query gate result.
        telemetry_recorded: Whether raw telemetry was retained; defaults to
            ``telemetry_verified``.
        detected: Whether an alert/detection was observed.
        blocked: Whether prevention was observed.
        accepted: Oracle acceptance flag (all gates passed).
        checkin: Beacon check-in observation mapping.
        beacon_loop: Post-foothold loop observation mapping.
        runtime: Runtime dimension (``winbox``, ``docker``, ``vm``, ...).
        reason: Optional short reason for early fail-closed rows.
        dwell_sec: Dwell window used before collection.
        metrics: Optional deterministic TTP/TTD/outcome metrics to attach.

    Returns:
        Matrix row ready for reports and ``beacon_mutate matrix``.
    """
    meta = dict(getattr(profile, "matrix", {}) or {}) if profile is not None else {}
    canary_map = dict(canary or {})
    truth_map = dict(ground_truth or {})
    checkin_map = dict(checkin or {})
    loop_map = dict(beacon_loop or {})
    recorded = bool(telemetry_verified) if telemetry_recorded is None else bool(telemetry_recorded)
    row: dict[str, Any] = {
        **meta,
        "technique": meta.get("technique", "beacon_mutate"),
        "sensor": str(getattr(profile, "name", "") or ""),
        "platform": str(getattr(profile, "platform", "") or ""),
        "version": str(getattr(profile, "version", "") or "unknown"),
        "policy": str(getattr(profile, "policy", "") or "default"),
        "cloud_connectivity": str(getattr(profile, "cloud_connectivity", "") or "unknown"),
        "runtime": str(runtime or RUNTIME_UNKNOWN),
        "measured_at": utc_now_iso(),
        "measurement_class": MEASUREMENT_ORACLE,
        "oracle_scope": ORACLE_SCOPE_LAB,
        "state": state,
        "verdict": verdict,
        "accepted": bool(accepted),
        "detected": bool(detected),
        "blocked": bool(blocked),
        "telemetry_verified": bool(telemetry_verified),
        "telemetry_recorded": recorded,
        "canary_passed": bool(canary_map.get("passed")) if canary else False,
        "ground_truth_configured": bool(truth_map.get("configured")) if ground_truth else False,
        "ground_truth_observed": bool(truth_map.get("observed")) if ground_truth else False,
        "checkin_passed": bool(checkin_map.get("ok")) if checkin else False,
        "beacon_loop_ok": str(loop_map.get("verdict", "") or "") == "success",
        "beacon_loop_verdict": str(loop_map.get("verdict", "") or ""),
        "detection_surface": normalize_surface(meta.get("detection_surface")),
        "dwell_sec": max(0.0, float(dwell_sec or 0.0)),
    }
    row["sensor_signature"] = sensor_signature(row)
    if reason:
        row["reason"] = str(reason)
    for key in (
        "ttp_precision",
        "ttp_recall",
        "ttd_sec",
        "ttd_detected",
        "detection_trigger",
        "outcome",
        "hosts_compromised",
        "persona",
        "topology",
        "attacker_model",
        "defender_mode",
        "defender_model",
    ):
        if metrics and key in metrics:
            row[key] = metrics[key]
    return row


def _candidate_index(record: Mapping[str, Any]) -> int:
    """Return a stable candidate index from the record or candidate id."""
    raw = record.get("attempt_index")
    if raw is not None and str(raw).strip():
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    match = CANDIDATE_INDEX_RE.search(str(record.get("candidate_id", "") or ""))
    return int(match.group(1)) if match else 0


def matrix_row_from_record(record: Mapping[str, Any], run_id: str = "") -> dict[str, Any] | None:
    """Normalize one stored/report candidate record into a matrix row.

    Legacy rows without newer schema fields receive safe non-promotable
    defaults (``measurement_class=catalogue``), so they can be inspected but
    never published as measured coverage.

    Args:
        record: Candidate record containing a ``decision`` mapping.
        run_id: Report run identifier when known.

    Returns:
        Flattened matrix row, or ``None`` when the record has no matrix.
    """
    decision = record.get("decision")
    if not isinstance(decision, Mapping):
        return None
    raw_matrix = decision.get("matrix")
    if not isinstance(raw_matrix, Mapping):
        return None
    matrix = dict(raw_matrix)
    if not matrix:
        return None
    matrix.setdefault("measurement_class", MEASUREMENT_CATALOGUE)
    matrix.setdefault("oracle_scope", ORACLE_SCOPE_UNKNOWN)
    matrix.setdefault("runtime", RUNTIME_UNKNOWN)
    matrix.setdefault("detection_surface", SURFACE_UNKNOWN)
    matrix.setdefault("technique", "beacon_mutate")
    matrix.setdefault("platform", "")
    matrix.setdefault("telemetry_recorded", bool(matrix.get("telemetry_verified")))
    matrix.setdefault("ground_truth_configured", False)
    matrix.setdefault("ground_truth_observed", False)
    matrix.setdefault("checkin_passed", False)
    matrix.setdefault("beacon_loop_ok", False)
    matrix.setdefault("beacon_loop_verdict", "")
    matrix.setdefault("dwell_sec", 0.0)
    matrix["run_id"] = run_id or str(record.get("run_id", "") or "")
    matrix["candidate_id"] = str(record.get("candidate_id", "") or "")
    matrix["attempt_index"] = _candidate_index(record)
    matrix["recipe_id"] = str(record.get("recipe_id", "") or "")
    matrix["accepted"] = bool(decision.get("accepted"))
    reasons = decision.get("reasons")
    matrix["reasons"] = list(reasons) if isinstance(reasons, (list, tuple)) else []
    normalized_record = {**dict(record), "decision": {**dict(decision), "matrix": matrix}}
    matrix.update(lineage_fields(normalized_record))
    matrix["sensor_signature"] = matrix.get("sensor_signature") or sensor_signature(matrix)
    matrix["knobs"] = list(record.get("knobs") or matrix.get("knobs") or [])
    return matrix


def collect_matrix_rows(reports_dir: Path, run_id: str = "") -> list[dict[str, Any]]:
    """Read stored JSONL reports and return normalized matrix rows.

    Args:
        reports_dir: Directory containing ``<run_id>.jsonl`` reports.
        run_id: Optional run filter.

    Returns:
        Matrix rows in file order; malformed lines are skipped.
    """
    if not Path(reports_dir).is_dir():
        return []
    reports = sorted(Path(reports_dir).glob("*.jsonl"))
    if run_id:
        reports = [path for path in reports if path.stem == run_id]
    rows: list[dict[str, Any]] = []
    for path in reports:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
            except (TypeError, ValueError):
                continue
            if not isinstance(record, dict):
                continue
            row = matrix_row_from_record(record, path.stem)
            if row is not None:
                rows.append(row)
    return rows


def promotion_gaps(row: Mapping[str, Any]) -> list[str]:
    """Return missing gates preventing a row from being published.

    Args:
        row: Matrix row to inspect.

    Returns:
        List of gate names; empty means the row is promotable.
    """
    gaps: list[str] = []
    if str(row.get("measurement_class", "")) != MEASUREMENT_ORACLE:
        gaps.append("measurement_class")
    if str(row.get("oracle_scope", "")) != ORACLE_SCOPE_LAB:
        gaps.append("oracle_scope")
    if not row.get("canary_passed"):
        gaps.append("canary_passed")
    if not row.get("telemetry_verified"):
        gaps.append("telemetry_verified")
    if not row.get("measured_at"):
        gaps.append("measured_at")
    for field in ("sensor", "version", "policy", "cloud_connectivity", "runtime"):
        if not str(row.get(field, "") or "").strip() or str(row.get(field, "")) == RUNTIME_UNKNOWN:
            gaps.append(field)
    if "dwell_sec" not in row:
        gaps.append("dwell_sec")
    if row.get("ground_truth_configured") and not row.get("ground_truth_observed"):
        gaps.append("ground_truth_observed")
    verdict = str(row.get("verdict", "") or "")
    state = str(row.get("state", "") or "")
    if verdict not in PROMOTABLE_VERDICTS:
        gaps.append("verdict")
    if verdict == "clean":
        if state != STATE_ABSENT:
            gaps.append("state")
        if not row.get("accepted"):
            gaps.append("accepted")
        if not row.get("checkin_passed"):
            gaps.append("checkin_passed")
        if not row.get("beacon_loop_ok"):
            gaps.append("beacon_loop_ok")
    return gaps


def promotable_row(row: Mapping[str, Any]) -> bool:
    """Return whether a matrix row passes every promotion gate.

    Args:
        row: Matrix row to inspect.

    Returns:
        ``True`` only when :func:`promotion_gaps` is empty.
    """
    return not promotion_gaps(row)


def filter_promotable(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return copies of rows that pass the promotion gate."""
    return [dict(row) for row in rows if promotable_row(row)]


def _timestamp(value: Any) -> datetime | None:
    """Parse an ISO timestamp, returning ``None`` when invalid."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _config_key(row: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the configuration dimensions that define a summary group."""
    return tuple(str(row.get(field, "") or "") for field in CONFIG_DIMENSIONS)


def summarize_rows(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate attempts and time-to-evasion per sensor configuration.

    Args:
        rows: Matrix rows from one or more reports.

    Returns:
        One summary row per technique/sensor/version/policy/cloud/platform/
        runtime tuple, including ``attempts``, ``accepted`` and
        ``time_to_evasion_s`` (``None`` until a clean/accepted attempt exists).
    """
    groups: dict[tuple[str, ...], list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault(_config_key(row), []).append(row)
    summary: list[dict[str, Any]] = []
    for key, group in groups.items():
        ordered = sorted(group, key=lambda item: str(item.get("measured_at", "") or ""))
        timestamps = [parsed for parsed in (_timestamp(item.get("measured_at")) for item in ordered) if parsed]
        first_ts = timestamps[0] if timestamps else None
        clean_row = next(
            (
                item
                for item in ordered
                if item.get("accepted") and str(item.get("verdict", "") or "") == "clean" and promotable_row(item)
            ),
            None,
        )
        elapsed: float | None = None
        if first_ts is not None and clean_row is not None:
            clean_ts = _timestamp(clean_row.get("measured_at"))
            if clean_ts is not None:
                elapsed = round(max(0.0, (clean_ts - first_ts).total_seconds()), 3)
        entry: dict[str, Any] = {field: value for field, value in zip(CONFIG_DIMENSIONS, key, strict=True)}
        entry.update(
            {
                "attempts": len(ordered),
                "accepted": clean_row is not None,
                "candidate_id": str(clean_row.get("candidate_id", "") or "") if clean_row else "",
                "time_to_evasion_s": elapsed,
            }
        )
        for metric_key in ("ttp_precision", "ttp_recall", "ttd_sec"):
            values = [float(item[metric_key]) for item in ordered if item.get(metric_key) is not None]
            if values:
                entry[f"mean_{metric_key}"] = round(sum(values) / len(values), 4)
        summary.append(entry)
    return sorted(summary, key=lambda item: tuple(str(item.get(field, "")) for field in CONFIG_DIMENSIONS))


def render_markdown(rows: Iterable[Mapping[str, Any]], *, only_promotable: bool = True) -> str:
    """Render matrix rows as a Markdown coverage table.

    Args:
        rows: Matrix rows to render.
        only_promotable: Filter out rows that fail the promotion gate.

    Returns:
        Markdown table text; empty string when no rows remain.
    """
    selected = filter_promotable(rows) if only_promotable else [dict(row) for row in rows]
    if not selected:
        return ""
    summary = {(_config_key(row)): row for row in summarize_rows(selected)}
    columns = (
        "technique",
        "sensor",
        "platform",
        "version",
        "policy",
        "cloud_connectivity",
        "runtime",
        "state",
        "verdict",
        "attempts",
        "time_to_evasion_s",
        "measured_at",
        "series_id",
        "observation_id",
        "parent_observation_id",
    )
    lines = [
        "| " + " | ".join(columns) + " |",
        "|" + "|".join("---" for _ in columns) + "|",
    ]
    for row in selected:
        stats = summary.get(_config_key(row), {})
        values = {**row, **{key: stats.get(key) for key in ("attempts", "time_to_evasion_s")}}
        cells = [
            str(values.get(column, "") if values.get(column) is not None else "").replace("\r", " ").replace("\n", " ")
            for column in columns
        ]
        lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |")
    return "\n".join(lines)


__all__ = [
    "CONFIG_DIMENSIONS",
    "DETECTION_SURFACES",
    "MEASUREMENT_BASELINE",
    "MEASUREMENT_CATALOGUE",
    "MEASUREMENT_CLASSES",
    "MEASUREMENT_ORACLE",
    "ORACLE_SCOPE_LAB",
    "PROMOTABLE_VERDICTS",
    "RUNTIME_UNKNOWN",
    "SURFACE_UNKNOWN",
    "build_matrix_row",
    "collect_matrix_rows",
    "filter_promotable",
    "matrix_row_from_record",
    "normalize_surface",
    "promotable_row",
    "promotion_gaps",
    "render_markdown",
    "runtime_label",
    "summarize_rows",
    "utc_now_iso",
]
