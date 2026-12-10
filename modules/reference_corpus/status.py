"""Compact readiness summary for the corpus root."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.atomic_store import load_json
from modules.reference_corpus.config import reference_root
from modules.reference_corpus.ingestion import (
    iter_raw_files,
    load_sensor_map,
    load_technique_map,
    load_windows,
)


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
