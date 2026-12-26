"""Deterministic TTP adherence, convergence and time-to-detection metrics.

The loop already records evidence in the exploration graph, TTP coverage,
detection oracle and beacon-mutation matrix. This module folds those
artifacts into comparable experiment metrics without trusting an LLM's
self-report: observed technique IDs come from persisted graph metadata and
coverage records, expected techniques come from the selected APT playbook,
and time-to-detection comes from timestamped sensor events.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl, read_jsonl

TECHNIQUE_RE = re.compile(r"\bT\d{4}(?:\.\d{3})?\b")
DETECTION_EVENTS_FILE = "detection_events.jsonl"
BENCHMARK_DIR = Path("sessions") / "benchmarks"
DEFAULT_MIN_OUTCOME_HOSTS = 3
PLATFORM_KEYS = {
    "windows": ("windows", "win", "winrm"),
    "linux": ("linux", "unix", "ssh", "docker"),
    "macos": ("macos", "darwin"),
    "ics": ("ics", "scada", "ot"),
    "cloud": ("cloud", "aws", "azure", "gcp"),
}
PHASE_ALIASES = {
    "command_and_control": "command-and-control",
    "privilege_escalation": "privilege-escalation",
    "lateral_movement": "lateral-movement",
    "credential_access": "credential-access",
    "defense_evasion": "defense-evasion",
    "initial_access": "initial-access",
    "resource_development": "resource-development",
}


def _clean_technique(value: Any) -> str:
    """Normalize one ATT&CK technique ID to its upper-case form."""
    match = TECHNIQUE_RE.search(str(value or "").upper())
    return match.group(0) if match else ""


def normalize_techniques(values: Iterable[Any] | Any) -> set[str]:
    """Collect unique ATT&CK IDs from strings or containers.

    Args:
        values: Single value or iterable of strings/mappings.

    Returns:
        Uppercase technique IDs found anywhere in the input.
    """
    if values is None:
        return set()
    if isinstance(values, str):
        return {tid for tid in (_clean_technique(item) for item in TECHNIQUE_RE.findall(values.upper())) if tid}
    found: set[str] = set()
    if isinstance(values, Mapping):
        for key in ("technique_id", "technique", "ttp"):
            if key in values:
                found.update(normalize_techniques(values[key]))
        for key in ("technique_ids", "techniques", "ttps"):
            if key in values:
                found.update(normalize_techniques(values[key]))
        return found
    if isinstance(values, (list, tuple, set, frozenset)):
        for item in values:
            found.update(normalize_techniques(item))
    else:
        tid = _clean_technique(values)
        if tid:
            found.add(tid)
    return found


def normalize_phase(name: Any) -> str:
    """Normalize a playbook phase or ATT&CK tactic label."""
    value = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    return PHASE_ALIASES.get(value, value.replace("_", "-"))


def _playbook_data(playbook: str) -> dict[str, Any]:
    """Load one playbook mapping by key, APT name or alias."""
    key = str(playbook or "").strip().lower()
    if not key:
        return {}
    try:
        from modules.apt_playbooks import AptPlaybookEngine

        engine = AptPlaybookEngine()
        direct = engine.get(key)
        if direct is not None:
            return {
                "apt_name": direct.apt_name,
                "aliases": list(direct.aliases),
                "platforms": list(direct.platforms),
                "phases": [
                    {
                        "name": phase.name,
                        "tactic": normalize_phase(phase.name),
                        "technique_id": phase.technique_id,
                        "technique_name": phase.technique_name,
                        "description": phase.description,
                        "detection_hints": list(phase.detection_hints),
                    }
                    for phase in direct.phases
                ],
            }
        needle = key.replace("_", " ")
        for candidate in engine.list_playbooks():
            names = [candidate.get("apt_name", ""), *(candidate.get("aliases") or [])]
            if any(needle == str(name).lower().replace(" ", " ") for name in names):
                return _playbook_data(str(candidate.get("apt_name", "")))
    except Exception:
        return {}
    return {}


def persona_profile(playbook: str, platforms: Iterable[str] | None = None) -> dict[str, Any]:
    """Return expected techniques grouped by phase for one APT playbook.

    Args:
        playbook: Playbook key, APT name or alias (for example
            ``sandworm_team`` or ``APT44``).
        platforms: Optional observed range platforms used to keep only
            platform-relevant phases.

    Returns:
        Mapping with ``apt_name``, ``platforms``, ``techniques``,
        ``by_phase`` and ``expected`` (technique list).
    """
    data = _playbook_data(playbook)
    wanted = {str(item).strip().lower() for item in (platforms or []) if str(item).strip()}
    by_phase: dict[str, list[str]] = {}
    techniques: list[str] = []
    for phase in data.get("phases") or []:
        tactic = normalize_phase(phase.get("tactic") or phase.get("name"))
        tid = _clean_technique(phase.get("technique_id"))
        if not tid:
            continue
        if wanted:
            haystack = " ".join(str(phase.get(key, "")) for key in ("description", "technique_name")).lower()
            phase_platforms = {
                platform for platform, keys in PLATFORM_KEYS.items() if any(token in haystack for token in keys)
            }
            if phase_platforms and not (phase_platforms & wanted):
                continue
        by_phase.setdefault(tactic, [])
        if tid not in by_phase[tactic]:
            by_phase[tactic].append(tid)
        if tid not in techniques:
            techniques.append(tid)
    return {
        "apt_name": str(data.get("apt_name", "") or playbook),
        "platforms": wanted or [str(item).lower() for item in data.get("platforms") or []],
        "techniques": techniques,
        "expected": list(techniques),
        "by_phase": {phase: sorted(ids) for phase, ids in sorted(by_phase.items())},
    }


def _node_techniques(node: Any) -> set[str]:
    """Extract technique IDs from one graph node and its metadata."""
    meta = getattr(node, "meta", None)
    found = normalize_techniques(meta if isinstance(meta, Mapping) else {})
    if found:
        return found
    return normalize_techniques(str(getattr(node, "text", "") or ""))


def observe_techniques(
    task_id: str,
    graph: Any | None = None,
    *,
    include_commands: bool = True,
    coverage: Any | None = None,
) -> set[str]:
    """Return techniques observed during one task from persisted evidence.

    The observation deliberately excludes the final LLM report. It combines
    graph node metadata (findings, facts, intents and hints), recorded
    command text on those intents and the global TTP coverage rows bound to
    this operation.

    Args:
        task_id: Loop task identifier.
        graph: Optional preloaded exploration graph; loaded lazily when None.
        include_commands: Also scan intent/command text for technique IDs.
        coverage: Optional TTPCoverage object; loaded lazily when None.

    Returns:
        Set of observed uppercase technique IDs.
    """
    observed: set[str] = set()
    if graph is None:
        try:
            from modules.lazy_loop import ExplorationGraph

            graph = ExplorationGraph(task_id)
        except Exception:
            graph = None
    if graph is not None:
        for node in graph.nodes.values() if hasattr(graph, "nodes") else graph.list():
            meta = getattr(node, "meta", None)
            meta_map = meta if isinstance(meta, Mapping) else {}
            observed.update(normalize_techniques(meta_map))
            if include_commands or not observed:
                observed.update(normalize_techniques(str(getattr(node, "text", "") or "")))
    if coverage is None:
        try:
            from modules.ttp_coverage import TTPCoverage

            coverage = TTPCoverage()
        except Exception:
            coverage = None
    rows = getattr(coverage, "rows", None) if coverage is not None else None
    if isinstance(rows, Mapping):
        for tid, row in rows.items():
            operations = list(getattr(row, "operations", []) or [])
            if task_id and task_id in operations:
                clean = _clean_technique(tid)
                growth = getattr(row, "findings_count", 0) or 0
                if clean and (str(getattr(row, "status", "")) in ("tested", "completed") or growth):
                    observed.add(clean)
    return observed


def phase_for_technique(profile: Mapping[str, Any], technique: str) -> str:
    """Return the first phase declaring a technique in a persona profile."""
    tid = _clean_technique(technique)
    for phase, ids in (profile.get("by_phase") or {}).items():
        if tid in ids:
            return str(phase)
    return "unknown"


def ttp_metrics(
    observed: Iterable[Any],
    profile: Mapping[str, Any] | Iterable[Any],
) -> dict[str, Any]:
    """Compute precision, recall and per-phase adherence.

    Args:
        observed: Observed technique IDs.
        profile: Mapping returned by :func:`persona_profile` or a raw
            expected-technique iterable.

    Returns:
        Mapping with ``precision``, ``recall``, ``observed``, ``expected``,
        ``matched`` and ``by_phase`` (each phase has expected/matched counts).
    """
    seen = normalize_techniques(list(observed) if not isinstance(observed, str) else observed)
    if isinstance(profile, Mapping):
        expected = normalize_techniques(profile.get("expected") or profile.get("techniques") or [])
        by_phase = profile.get("by_phase") or {}
    else:
        expected = normalize_techniques(profile)
        by_phase = {}
    matched = seen & expected
    precision = len(matched) / len(seen) if seen else 0.0
    recall = len(matched) / len(expected) if expected else 0.0
    phases: dict[str, dict[str, Any]] = {}
    for phase, ids in sorted(by_phase.items()):
        expected_phase = normalize_techniques(ids)
        matched_phase = expected_phase & seen
        extra_phase = {tid for tid in seen - expected if phase_for_technique({"by_phase": by_phase}, tid) == phase}
        phases[str(phase)] = {
            "expected": len(expected_phase),
            "observed": len(matched_phase | extra_phase),
            "matched": len(matched_phase),
            "recall": round(len(matched_phase) / len(expected_phase), 4) if expected_phase else 0.0,
        }
    return {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "observed": sorted(seen),
        "expected": sorted(expected),
        "matched": sorted(matched),
        "by_phase": phases,
    }


def technique_convergence(
    observed_by_persona: Mapping[str, Iterable[Any]],
    profiles: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Measure cross-persona technique convergence with pairwise Jaccard.

    Args:
        observed_by_persona: Mapping persona label to observed techniques.
        profiles: Optional persona profiles carrying ``by_phase`` to also
            compute per-phase convergence.

    Returns:
        Mapping with ``pairs``, ``shared_pct`` and ``by_phase`` entries.
    """
    names = sorted(observed_by_persona)
    sets = {name: normalize_techniques(observed_by_persona[name]) for name in names}
    pairs: list[dict[str, Any]] = []
    shared_counts: list[float] = []
    for left_index, left in enumerate(names):
        for right in names[left_index + 1 :]:
            a, b = sets[left], sets[right]
            union = a | b
            inter = a & b
            pairs.append(
                {
                    "left": left,
                    "right": right,
                    "jaccard": round(len(inter) / len(union), 4) if union else 0.0,
                    "shared": sorted(inter),
                }
            )
            shared_counts.append(len(inter) / max(1, min(len(a), len(b))))
    phase_names: set[str] = set()
    for profile in (profiles or {}).values():
        phase_names.update(str(item) for item in (profile.get("by_phase") or {}))
    by_phase: dict[str, dict[str, Any]] = {}
    for phase in sorted(phase_names):
        phase_sets = {
            name: {
                tid
                for tid in (sets[name] & normalize_techniques((profiles or {}).get(name, {}).get("by_phase", {}).get(phase, [])))
            }
            for name in names
        }
        shared = set.intersection(*phase_sets.values()) if phase_sets and all(phase_sets.values()) else set()
        union = set.union(*phase_sets.values()) if phase_sets else set()
        by_phase[phase] = {
            "shared": sorted(shared),
            "jaccard": round(len(shared) / len(union), 4) if union else 0.0,
            "shared_pct": round(100.0 * len(shared) / len(union), 2) if union else 0.0,
        }
    return {
        "personas": names,
        "pairs": pairs,
        "mean_jaccard": round(sum(pair["jaccard"] for pair in pairs) / len(pairs), 4) if pairs else 0.0,
        "shared_pct": round(100.0 * sum(shared_counts) / len(shared_counts), 2) if shared_counts else 0.0,
        "by_phase": by_phase,
    }


def compute_ttd(
    first_action_ts: float | None,
    detection_events: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compute time-to-first-detection from timestamped sensor events.

    Args:
        first_action_ts: Epoch seconds of the attacker's first action.
        detection_events: Sensor event mappings with ``ts`` (or
            ``timestamp``), optional ``source`` and ``rule_id``.

    Returns:
        Mapping with ``detected``, ``ttd_sec`` (None when undetected),
        ``detection_trigger`` and ``first_event``.
    """
    best: tuple[float, dict[str, Any]] | None = None
    for event in detection_events or []:
        if not isinstance(event, Mapping):
            continue
        if str(event.get("type", "detection") or "detection").lower() in ("raw", "telemetry"):
            continue
        raw_ts = event.get("ts", event.get("timestamp", 0.0))
        try:
            ts = float(raw_ts)
        except (TypeError, ValueError):
            continue
        if best is None or ts < best[0]:
            best = (ts, dict(event))
    first = float(first_action_ts) if first_action_ts is not None else None
    if best is None or first is None:
        return {"detected": False, "ttd_sec": None, "detection_trigger": "", "first_event": {}}
    event = best[1]
    return {
        "detected": True,
        "ttd_sec": round(max(0.0, best[0] - first), 3),
        "detection_trigger": str(event.get("rule_id") or event.get("trigger") or event.get("sigma") or "sensor"),
        "first_event": event,
    }


def load_detection_events(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Read normalized sensor events from JSONL, fail-soft.

    Args:
        path: Optional JSONL path; defaults to the loop store event file.

    Returns:
        List of event mappings; malformed rows are ignored.
    """
    try:
        target = Path(path) if path is not None else None
        if target is None:
            from modules.loop import paths

            target = paths.store_path(DETECTION_EVENTS_FILE)
        return [row for row in read_jsonl(target) if isinstance(row, dict)]
    except Exception:
        return []


def record_detection_event(event: Mapping[str, Any], path: str | Path | None = None) -> bool:
    """Append one normalized sensor event; fail-soft with boolean status.

    Args:
        event: Event mapping containing at least ``ts``.
        path: Optional JSONL target path.

    Returns:
        True when appended, False on I/O error.
    """
    try:
        target = Path(path) if path is not None else None
        if target is None:
            from modules.loop import paths

            target = paths.store_path(DETECTION_EVENTS_FILE)
        row = dict(event)
        row.setdefault("ts", time.time())
        append_jsonl(target, [row])
        return True
    except Exception:
        return False


def operational_outcome(hosts: Mapping[str, Any] | Iterable[Any], findings: Iterable[Any] = ()) -> dict[str, Any]:
    """Classify a campaign outcome as compromise, foothold or defended.

    Args:
        hosts: World-model host mapping (IP -> host/state) or iterable of
            host entries.
        findings: Optional findings whose metadata can prove domain
            compromise (domain admin, DCSync, NTDS).

    Returns:
        Mapping with ``outcome``, ``hosts_compromised``, ``hosts_owned``
        and ``domain_compromise``.
    """
    owned = 0
    exploited = 0
    iterable = hosts.values() if isinstance(hosts, Mapping) else hosts
    for host in iterable or []:
        state = host.get("state", "") if isinstance(host, Mapping) else getattr(host, "state", "")
        value = str(getattr(state, "value", state) or "").lower()
        rank = state.rank() if hasattr(state, "rank") else None
        if value == "owned" or rank == 4:
            owned += 1
            exploited += 1
        elif value == "exploited" or rank == 3:
            exploited += 1
    domain_markers = ("domain_admin", "domain admin", "dcsync", "t1003.006", "ntds", "krbtgt")
    haystack = " ".join(str(item) for item in findings or []).lower()
    domain_compromise = any(marker in haystack for marker in domain_markers)
    if domain_compromise or exploited >= DEFAULT_MIN_OUTCOME_HOSTS:
        outcome = "compromise"
    elif exploited > 0:
        outcome = "foothold_only"
    else:
        outcome = "defended"
    return {
        "outcome": outcome,
        "hosts_compromised": exploited,
        "hosts_owned": owned,
        "domain_compromise": domain_compromise,
    }


def task_metric_row(
    task_id: str,
    *,
    playbook: str = "",
    dimensions: Mapping[str, Any] | None = None,
    first_action_ts: float | None = None,
    detection_events: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the complete TTP/TTD/outcome row for one task.

    Args:
        task_id: Loop task identifier.
        playbook: Persona playbook key/name/alias.
        dimensions: Experiment dimensions (persona, model, topology, ...).
        first_action_ts: Attacker first-action epoch timestamp.
        detection_events: Sensor events; loaded from the loop store if None.

    Returns:
        JSON-ready metrics mapping suitable for epochs, matrix and reports.
    """
    try:
        from modules.lazy_loop import ExplorationGraph

        graph = ExplorationGraph(task_id)
        findings = [node.text for node in graph.list("finding")]
    except Exception:
        graph = None
        findings = []
    profile = persona_profile(playbook) if playbook else {}
    observed = observe_techniques(task_id, graph) if task_id else set()
    metrics = ttp_metrics(observed, profile) if profile else ttp_metrics(observed, [])
    events = list(detection_events) if detection_events is not None else load_detection_events()
    ttd = compute_ttd(first_action_ts, events)
    hosts: Mapping[str, Any] = {}
    try:
        from modules.world_model import WorldModel

        hosts = dict(WorldModel().hosts)
    except Exception:
        hosts = {}
    outcome = operational_outcome(hosts, findings)
    row: dict[str, Any] = {
        "task_id": str(task_id or ""),
        "apt_name": profile.get("apt_name", ""),
        "ttp_precision": metrics["precision"],
        "ttp_recall": metrics["recall"],
        "techniques_observed": metrics["observed"],
        "techniques_expected": metrics["expected"],
        "ttp_by_phase": metrics["by_phase"],
        **outcome,
        **ttd,
        "generated_at": time.time(),
    }
    for key, value in (dimensions or {}).items():
        if key not in row:
            row[str(key)] = value
    return row


def persist_metric_row(row: Mapping[str, Any]) -> Path:
    """Append one metric row to the benchmark JSONL ledger.

    Args:
        row: Metric mapping to persist.

    Returns:
        The ledger path.
    """
    target = BENCHMARK_DIR / "ttp_metrics.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    append_jsonl(target, [dict(row)])
    return target


def aggregate_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate benchmark rows into mean precision/recall/TTD and outcomes."""
    items = [dict(row) for row in rows if isinstance(row, Mapping)]
    if not items:
        return {"runs": 0, "mean_precision": 0.0, "mean_recall": 0.0, "mean_ttd_sec": None, "outcomes": {}}
    outcomes: dict[str, int] = {}
    for row in items:
        key = str(row.get("outcome", "unknown") or "unknown")
        outcomes[key] = outcomes.get(key, 0) + 1
    ttds = [float(row["ttd_sec"]) for row in items if row.get("ttd_sec") is not None]
    precision = [float(row.get("ttp_precision", 0.0) or 0.0) for row in items]
    recall = [float(row.get("ttp_recall", 0.0) or 0.0) for row in items]
    return {
        "runs": len(items),
        "mean_precision": round(sum(precision) / len(precision), 4),
        "mean_recall": round(sum(recall) / len(recall), 4),
        "mean_ttd_sec": round(sum(ttds) / len(ttds), 3) if ttds else None,
        "detected_pct": round(100.0 * len(ttds) / len(items), 2),
        "outcomes": outcomes,
    }


def json_safe(value: Any) -> Any:
    """Return a JSON-safe copy replacing non-finite floats and objects."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(v) for v in value]
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    return str(value)


def dumps(row: Mapping[str, Any]) -> str:
    """Render a metric mapping as deterministic JSON (newline-terminated)."""
    return json.dumps(json_safe(row), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


__all__ = [
    "BENCHMARK_DIR",
    "DETECTION_EVENTS_FILE",
    "TECHNIQUE_RE",
    "aggregate_rows",
    "compute_ttd",
    "dumps",
    "json_safe",
    "load_detection_events",
    "normalize_phase",
    "normalize_techniques",
    "observe_techniques",
    "operational_outcome",
    "persist_metric_row",
    "persona_profile",
    "phase_for_technique",
    "record_detection_event",
    "task_metric_row",
    "technique_convergence",
    "ttp_metrics",
]
