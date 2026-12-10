"""Relative-rate aggregation and detection calibration.

Weak labels give relative rates, never ground truth: every prior here is a
relative-risk estimate with an explicit uncertainty bound, and calibration
maps those rates onto the oracle's rule probabilities.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from core.atomic_store import load_json, save_json
from modules.reference_corpus.config import reference_root
from modules.reference_corpus.events import SCHEMA_PRIORS, LabelWindow, ReferenceEvent

_Z_95 = 1.645
_SECONDS_PER_MINUTE = 60.0
_MIN_MINUTES = 1.0
_BETA_PRIOR = 1.0
_BETA_TOTAL = 2.0
_CONTINUITY = 0.5
_RR_FLOOR = 1e-6
_EXACT_MATCH_RANK = 10_000
DEFAULT_CALIBRATION_WEIGHT = 0.25
_CALIBRATION_FLOOR = 0.02
_CALIBRATION_CEILING = 0.99


def _beta_mean(hits: float, samples: float) -> float:
    """Return the Beta(1, 1) posterior mean for a hit/total pair."""
    return (hits + _BETA_PRIOR) / (samples + _BETA_TOTAL)


def _window_union_minutes(windows: Sequence[LabelWindow]) -> float:
    """Return the union of window spans in minutes."""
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


def _relative_risk(
    count_attack: float, minutes_attack: float, count_base: float, minutes_base: float
) -> dict[str, float]:
    """Return relative rate and its 95% lower bound over attack/baseline."""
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


def _technique_matches(observed: str, catalogued: str) -> bool:
    """Return True when two technique ids share a prefix hierarchy."""
    left = str(observed or "").strip()
    right = str(catalogued or "").strip()
    if not left or not right:
        return False
    return left == right or left.startswith(f"{right}.") or right.startswith(f"{left}.")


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

    The conservative bound (``rr_low``) means a rule is only raised when the
    attack-window rate is significantly higher than the baseline; the
    oracle's one-way blend then guarantees a low rate can never lower the
    risk estimate.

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
        out[str(rule.rule_id)] = round(
            max(_CALIBRATION_FLOOR, min(_CALIBRATION_CEILING, base * (rr_low**exponent))), 4
        )
    return out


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
