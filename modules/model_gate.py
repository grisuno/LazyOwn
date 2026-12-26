"""Offline calibration audit, Platt calibrator and SFT export gate.

The autonomous loop records LLM decisions with a self-reported confidence and
their eventual outcome (``sessions/llm_decisions.jsonl``). This module turns
that record into the evidence a local model must pass before its confidence is
trusted: expected calibration error, Brier score, per-bin reliability, a fitted
Platt scaling map, and deterministic train/validation SFT exports.

Everything is pure-stdlib and operates on injected paths/records so the suite
never touches the operator's real sessions tree.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SCHEMA = "lazyown.model-gate/v1"
DEFAULT_BINS = 10
DEFAULT_MIN_SAMPLES = 20
DEFAULT_MAX_ECE = 0.15
DEFAULT_MAX_BRIER = 0.25
DEFAULT_VAL_RATIO = 0.2
DEFAULT_SEED = 42
_PLATT_ITERATIONS = 60
_PLATT_L2 = 0.01
_PLATT_LR = 0.1
_EPS = 1e-9


@dataclass(frozen=True)
class CalibrationBin:
    """One confidence bucket of the reliability diagram."""

    lower: float
    upper: float
    count: int
    mean_confidence: float
    success_rate: float


@dataclass(frozen=True)
class CalibrationReport:
    """Calibration summary over a set of decision records."""

    samples: int
    positives: int
    success_rate: float
    mean_confidence: float
    ece: float
    brier: float
    bins: tuple[CalibrationBin, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready mapping."""
        data = asdict(self)
        data["bins"] = [asdict(item) for item in self.bins]
        return data


def _confidence(record: Mapping[str, Any]) -> float:
    try:
        value = float(record.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    if not math.isfinite(value):
        value = 0.0
    return min(1.0, max(0.0, value))


def _success(record: Mapping[str, Any]) -> bool:
    value = record.get("success", False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "ok", "success"}
    return bool(value)


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    """Load valid JSON object rows from a JSONL file (missing file -> [])."""
    target = Path(path)
    if not target.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def load_decision_records(paths: str | Path | Sequence[str | Path] | None = None) -> list[dict[str, Any]]:
    """Load decision records from one path or a sequence of paths.

    Args:
        paths: JSONL path(s); defaults to ``sessions/llm_decisions.jsonl``.

    Returns:
        Deduplicated records preserving first-seen order (by ``id`` when set).
    """
    if paths is None:
        sources: list[str | Path] = [Path("sessions") / "llm_decisions.jsonl"]
    elif isinstance(paths, (str, Path)):
        sources = [paths]
    else:
        sources = list(paths)
    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for source in sources:
        for row in load_jsonl(source):
            record_id = str(row.get("id", "") or "").strip()
            if record_id:
                if record_id in seen_ids:
                    continue
                seen_ids.add(record_id)
            records.append(row)
    return records


def _excluded_record(row: Mapping[str, Any]) -> bool:
    """Return True for operator-killed or explicitly excluded records."""
    if not isinstance(row, Mapping):
        return True
    if bool(row.get("excluded")):
        return True
    return str(row.get("abort_cause", "") or "").strip().lower() == "killed"


def calibration_report(records: Iterable[Mapping[str, Any]], bins: int = DEFAULT_BINS) -> CalibrationReport:
    """Compute ECE, Brier score and reliability bins for decision records.

    Args:
        records: Decision rows carrying ``confidence`` and ``success``.
        bins: Number of equal-width confidence buckets.

    Returns:
        A :class:`CalibrationReport`; an empty record set yields zero metrics.
    """
    rows = [row for row in records if not _excluded_record(row)]
    bucket_count = max(1, int(bins or DEFAULT_BINS))
    if rows and len(rows) < DEFAULT_MIN_SAMPLES:
        bucket_count = min(bucket_count, max(1, int(math.sqrt(len(rows)))))
    if not rows:
        return CalibrationReport(0, 0, 0.0, 0.0, 0.0, 0.0, ())
    confidences = [_confidence(row) for row in rows]
    outcomes = [1.0 if _success(row) else 0.0 for row in rows]
    total = len(rows)
    ece = 0.0
    brier = sum((confidence - outcome) ** 2 for confidence, outcome in zip(confidences, outcomes, strict=True)) / total
    detail: list[CalibrationBin] = []
    for index in range(bucket_count):
        lower = index / bucket_count
        upper = (index + 1) / bucket_count
        indices = [
            pos
            for pos, confidence in enumerate(confidences)
            if lower <= confidence < upper or (index == bucket_count - 1 and confidence >= upper)
        ]
        if not indices:
            detail.append(CalibrationBin(round(lower, 4), round(upper, 4), 0, 0.0, 0.0))
            continue
        bucket_conf = sum(confidences[pos] for pos in indices) / len(indices)
        bucket_rate = sum(outcomes[pos] for pos in indices) / len(indices)
        ece += (len(indices) / total) * abs(bucket_conf - bucket_rate)
        detail.append(
            CalibrationBin(
                round(lower, 4),
                round(upper, 4),
                len(indices),
                round(bucket_conf, 4),
                round(bucket_rate, 4),
            )
        )
    return CalibrationReport(
        samples=total,
        positives=int(sum(outcomes)),
        success_rate=round(sum(outcomes) / total, 4),
        mean_confidence=round(sum(confidences) / total, 4),
        ece=round(ece, 4),
        brier=round(brier, 4),
        bins=tuple(detail),
    )


def fit_platt(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Fit Platt scaling ``sigmoid(a * confidence + b)`` by gradient descent.

    Args:
        records: Decision rows carrying ``confidence`` and ``success``.

    Returns:
        A serialisable model mapping with ``a``, ``b``, ``samples`` and schema.
    """
    pairs = [(_confidence(row), 1.0 if _success(row) else 0.0) for row in records if not _excluded_record(row)]
    a = 1.0
    b = 0.0
    if pairs:
        for _ in range(_PLATT_ITERATIONS):
            grad_a = _PLATT_L2 * a
            grad_b = 0.0
            for confidence, outcome in pairs:
                logit = a * confidence + b
                probability = 1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, logit))))
                error = probability - outcome
                grad_a += error * confidence
                grad_b += error
            grad_a /= len(pairs)
            grad_b /= len(pairs)
            a -= _PLATT_LR * grad_a
            b -= _PLATT_LR * grad_b
    valid = bool(math.isfinite(a) and a >= 0.0)
    return {
        "schema": SCHEMA,
        "kind": "platt",
        "a": round(a, 6),
        "b": round(b, 6),
        "samples": len(pairs),
        "valid": valid,
        "failure": "" if valid else "anti-calibrated: negative Platt slope (a < 0)",
    }


def apply_platt(confidence: float, model: Mapping[str, Any]) -> float:
    """Apply a fitted Platt model to one raw confidence."""
    value = min(1.0, max(0.0, float(confidence or 0.0)))
    a = float(model.get("a", 1.0) or 0.0)
    b = float(model.get("b", 0.0) or 0.0)
    logit = max(-50.0, min(50.0, a * value + b))
    return 1.0 / (1.0 + math.exp(-logit))


def evaluate_gate(
    report: CalibrationReport,
    *,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    max_ece: float = DEFAULT_MAX_ECE,
    max_brier: float = DEFAULT_MAX_BRIER,
    platt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the pass/fail gate verdict for a calibration report.

    Args:
        report: Calibration report over decision rows.
        min_samples: Minimum samples required.
        max_ece: Maximum acceptable expected calibration error.
        max_brier: Maximum acceptable Brier score.
        platt: Optional fitted Platt model; an anti-calibrated fit
            (negative slope) fails the gate instead of being clamped.
    """
    failures: list[str] = []
    if report.samples < max(0, int(min_samples)):
        failures.append(f"insufficient samples: {report.samples} < {int(min_samples)}")
    if report.samples and report.ece > float(max_ece):
        failures.append(f"ECE {report.ece} > {float(max_ece)}")
    if report.samples and report.brier > float(max_brier):
        failures.append(f"Brier {report.brier} > {float(max_brier)}")
    if platt is not None:
        try:
            slope = float(platt.get("a", 1.0) or 0.0)
        except (TypeError, ValueError):
            slope = -1.0
        if platt.get("valid") is False or slope < 0.0:
            failures.append(str(platt.get("failure") or "anti-calibrated: negative Platt slope (a < 0)"))
    return {
        "schema": SCHEMA,
        "ok": not failures,
        "failures": failures,
        "samples": report.samples,
        "ece": report.ece,
        "brier": report.brier,
        "thresholds": {"min_samples": int(min_samples), "max_ece": float(max_ece), "max_brier": float(max_brier)},
    }


def _repair_messages(row: Mapping[str, Any]) -> dict[str, str] | None:
    """Return one chat sample for a resolved failed-to-repaired script pair."""
    prompt = str(row.get("prompt") or "").strip()
    chosen = str(row.get("chosen") or row.get("current_script") or "").strip()
    rejected = str(row.get("rejected") or row.get("previous_script") or "").strip()
    if not prompt or not chosen or not rejected or chosen == rejected:
        return None
    if not bool(row.get("resolved")):
        return None
    return {"user": prompt, "assistant": chosen}


def _decision_messages(row: Mapping[str, Any]) -> dict[str, str] | None:
    if "thought" not in row or "action" not in row:
        return None
    if not _success(row):
        return None
    user = (
        "You are a penetration testing AI. Given this context, decide the next action.\n"
        f"Thought: {row.get('thought', '')}\n"
        f"MITRE Tactic: {row.get('mitre_tactic', '')}\n"
        f"Expected Outcome: {row.get('expected_outcome', '')}"
    )
    assistant = (
        f"Action: {row.get('action', '')}\n"
        f"Actual Outcome: {row.get('actual_outcome', '')}\n"
        f"Findings Count: {row.get('findings_count', 0)}\n"
        f"Confidence: {_confidence(row):.3f}"
    )
    return {"user": user, "assistant": assistant}


def _orchestrator_messages(row: Mapping[str, Any]) -> dict[str, str] | None:
    instruction = str(row.get("instruction", "") or "").strip()
    output = str(row.get("output", "") or "").strip()
    if not instruction or not output:
        return None
    if row.get("success") is False:
        return None
    reward = row.get("reward")
    if isinstance(reward, (int, float)) and reward < 0:
        return None
    input_text = str(row.get("input", "") or "").strip()
    return {"user": f"{instruction}\n{input_text}".strip(), "assistant": output}


def _to_messages(row: Mapping[str, Any]) -> dict[str, str] | None:
    if _excluded_record(row):
        return None
    messages = row.get("messages")
    if isinstance(messages, list) and messages:
        users = [
            str(item.get("content", ""))
            for item in messages
            if isinstance(item, Mapping) and item.get("role") == "user"
        ]
        assistants = [
            str(item.get("content", ""))
            for item in messages
            if isinstance(item, Mapping) and item.get("role") == "assistant"
        ]
        if users and assistants:
            return {"user": users[0], "assistant": assistants[0]}
    return _repair_messages(row) or _decision_messages(row) or _orchestrator_messages(row)


def export_sft(
    rows: Iterable[Mapping[str, Any]],
    out_dir: str | Path,
    *,
    val_ratio: float = DEFAULT_VAL_RATIO,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Export deduplicated chat rows into deterministic train/validation JSONL.

    Args:
        rows: Decision and/or orchestrator rows.
        out_dir: Destination directory for ``train.jsonl``, ``val.jsonl`` and
            ``manifest.json``.
        val_ratio: Validation fraction clamped to ``[0, 1)``.
        seed: Deterministic shuffle seed.

    Returns:
        Manifest mapping with paths and counts.
    """
    samples: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        messages = _to_messages(row)
        if not messages:
            continue
        key = (messages["user"], messages["assistant"])
        if key in seen:
            continue
        seen.add(key)
        samples.append(messages)
    samples.sort(key=lambda item: (item["user"], item["assistant"]))
    random.Random(int(seed)).shuffle(samples)
    ratio = min(0.95, max(0.0, float(val_ratio)))
    val_count = int(round(len(samples) * ratio)) if samples else 0
    if samples and ratio > 0.0 and val_count == 0:
        val_count = 1
    if samples and val_count >= len(samples):
        val_count = max(0, len(samples) - 1)
    val_rows = samples[:val_count]
    train_rows = samples[val_count:]
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    train_path = dest / "train.jsonl"
    val_path = dest / "val.jsonl"
    manifest_path = dest / "manifest.json"
    for path, subset in ((train_path, train_rows), (val_path, val_rows)):
        with path.open("w", encoding="utf-8") as handle:
            for sample in subset:
                handle.write(
                    json.dumps(
                        {
                            "messages": [
                                {"role": "user", "content": sample["user"]},
                                {"role": "assistant", "content": sample["assistant"]},
                            ]
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    manifest = {
        "schema": SCHEMA,
        "kind": "sft-export",
        "total": len(samples),
        "train": len(train_rows),
        "val": len(val_rows),
        "val_ratio": ratio,
        "seed": int(seed),
        "train_path": str(train_path),
        "val_path": str(val_path),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    manifest["manifest_path"] = str(manifest_path)
    return manifest


def export_preferences(
    rows: Iterable[Mapping[str, Any]],
    out_dir: str | Path,
    *,
    kind: str = "dpo",
) -> dict[str, Any]:
    """Export preference pairs for DPO or KTO LoRA training.

    Args:
        rows: Pairs containing ``prompt`` plus ``chosen`` and ``rejected``
            (code-mode repair pairs are accepted directly).
        out_dir: Destination directory.
        kind: ``dpo`` or ``kto``.

    Returns:
        Manifest mapping with path, counts and skipped rows.
    """
    mode = str(kind or "dpo").strip().lower()
    if mode not in ("dpo", "kto"):
        raise ValueError("kind must be 'dpo' or 'kto'")
    dpo_rows: list[dict[str, Any]] = []
    kto_rows: list[dict[str, Any]] = []
    skipped = 0
    for row in rows:
        if not isinstance(row, Mapping):
            skipped += 1
            continue
        prompt = str(row.get("prompt") or row.get("intent") or "").strip()
        chosen = str(row.get("chosen") or row.get("current_script") or "").strip()
        rejected = str(row.get("rejected") or row.get("previous_script") or "").strip()
        if not prompt or not chosen or not rejected or chosen == rejected:
            skipped += 1
            continue
        dpo_rows.append({"prompt": prompt, "chosen": chosen, "rejected": rejected})
        kto_rows.append({"prompt": prompt, "completion": chosen, "label": True})
        kto_rows.append({"prompt": prompt, "completion": rejected, "label": False})
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    if mode == "dpo":
        target = dest / "dpo_train.jsonl"
        rows_out = dpo_rows
    else:
        target = dest / "kto_train.jsonl"
        rows_out = kto_rows
    with target.open("w", encoding="utf-8") as handle:
        for item in rows_out:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    manifest = {
        "schema": SCHEMA,
        "kind": mode,
        "pairs": len(dpo_rows),
        "rows": len(rows_out),
        "skipped": skipped,
        "path": str(target),
    }
    (dest / f"{mode}_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


__all__ = [
    "CalibrationBin",
    "CalibrationReport",
    "SCHEMA",
    "apply_platt",
    "calibration_report",
    "evaluate_gate",
    "export_preferences",
    "export_sft",
    "fit_platt",
    "load_decision_records",
    "load_jsonl",
]
