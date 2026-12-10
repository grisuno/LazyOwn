"""Rule rendering and labelled-window export for defence evaluation."""

from __future__ import annotations

import json
from pathlib import Path

from modules.reference_corpus.config import reference_root
from modules.reference_corpus.ingestion import load_windows, read_events

DEFAULT_EXPORT_LIMIT = 2000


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
