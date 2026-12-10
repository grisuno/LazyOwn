"""Local prior overlays for planner ranking and pivot hints.

Priors are operator-supplied, corpus-derived mappings stored outside the
repository. They seed only absent Q-table cells, so real engagement
outcomes always win, and they add a bounded crown-jewel bonus to pivot
ordering. With no prior files the module is a no-op.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

DECISION_TASK_TYPE = "decision_quality"
DECISION_PHASE = "engage"
PRIOR_SOURCE = "prior"
OPTIMISTIC_BASE = 1.0
DEFAULT_PRIOR_WEIGHT = 0.3
DEFAULT_CROWN_LIMIT = 5
_PRIOR_MIDPOINT = 0.5
_PRIOR_SPAN = 2.0


def _root(root: Path | str | None = None) -> Path | None:
    if root is not None:
        return Path(root)
    try:
        from modules.reference_corpus import reference_root

        return reference_root()
    except Exception:
        return None


def _load_mapping(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_tool_class_priors(root: Path | str | None = None) -> dict[str, float]:
    """Load per-tool-class yield priors.

    Args:
        root: Corpus root override.

    Returns:
        Mapping of tool class to a value in [0, 1]; empty when absent.
    """
    base = _root(root)
    if base is None:
        return {}
    data = _load_mapping(Path(base) / "derived" / "priors" / "tool_class_yields.json")
    entries = data.get("classes", data)
    priors: dict[str, float] = {}
    if isinstance(entries, Mapping):
        for key, value in entries.items():
            try:
                priors[str(key)] = max(0.0, min(1.0, float(value)))
            except (TypeError, ValueError):
                continue
    return priors


def load_crown_jewels(root: Path | str | None = None) -> dict[str, float]:
    """Load crown-jewel host scores.

    Args:
        root: Corpus root override.

    Returns:
        Mapping of host identifier to a score in [0, 1].
    """
    base = _root(root)
    if base is None:
        return {}
    data = _load_mapping(Path(base) / "derived" / "priors" / "crown_jewels.json")
    entries = data.get("hosts", data)
    scores: dict[str, float] = {}
    if isinstance(entries, Mapping):
        for key, value in entries.items():
            raw = value.get("score", 0.0) if isinstance(value, Mapping) else value
            try:
                scores[str(key)] = max(0.0, min(1.0, float(raw)))
            except (TypeError, ValueError):
                continue
    return scores


def seed_qvalues(trainer: Any, priors: Mapping[str, float], weight: float = DEFAULT_PRIOR_WEIGHT) -> int:
    """Seed absent Q-table cells for each prior tool class.

    The seeded value is ``1.0 + weight * (prior - 0.5) * 2`` so a neutral
    prior (0.5) leaves the optimistic value untouched and the nudge stays
    bounded by ``weight``. Existing cells are never overwritten.

    Args:
        trainer: RL trainer exposing ``encode_state`` and ``seed_prior``.
        priors: Tool-class priors.
        weight: Maximum nudge in Q-value units.

    Returns:
        Number of seeded cells.
    """
    if not priors or trainer is None:
        return 0
    bounded = max(0.0, min(1.0, float(weight)))
    state = trainer.encode_state(DECISION_TASK_TYPE, DECISION_PHASE)
    seeded = 0
    for tool_class, prior in sorted(priors.items()):
        value = OPTIMISTIC_BASE + bounded * (float(prior) - _PRIOR_MIDPOINT) * _PRIOR_SPAN
        try:
            if trainer.seed_prior(state, tool_class, round(value, 4), source=PRIOR_SOURCE):
                seeded += 1
        except Exception:
            continue
    return seeded


def crown_jewel_bonus(host: str, priors: Mapping[str, float] | None = None) -> float:
    """Return the bounded centrality bonus for one host.

    Args:
        host: Host identifier as recorded in the prior file.
        priors: Crown-jewel scores; loaded from the corpus when omitted.

    Returns:
        Score in [0, 1], zero when unknown.
    """
    scores = priors if priors is not None else load_crown_jewels()
    try:
        return max(0.0, min(1.0, float(scores.get(str(host), 0.0))))
    except (TypeError, ValueError):
        return 0.0


def rank_pivots(candidates: Iterable[Mapping[str, Any]], priors: Mapping[str, float] | None = None) -> list[dict]:
    """Order pivot candidates by centrality plus crown-jewel bonus.

    Args:
        candidates: Mappings carrying ``node`` (or ``host``) and
            ``centrality``.
        priors: Crown-jewel scores; loaded when omitted.

    Returns:
        New mappings with ``prior_bonus`` and ``rank_score``, best first.
    """
    scores = priors if priors is not None else load_crown_jewels()
    ranked: list[dict] = []
    for candidate in candidates:
        row = dict(candidate)
        host = str(row.get("node", row.get("host", "")) or "")
        try:
            centrality = float(row.get("centrality", 0.0) or 0.0)
        except (TypeError, ValueError):
            centrality = 0.0
        bonus = crown_jewel_bonus(host, scores)
        row["prior_bonus"] = round(bonus, 4)
        row["rank_score"] = round(centrality + bonus, 4)
        ranked.append(row)
    return sorted(ranked, key=lambda item: -float(item.get("rank_score", 0.0)))


def crown_jewels_context(limit: int = DEFAULT_CROWN_LIMIT, priors: Mapping[str, float] | None = None) -> str:
    """Render a short crown-jewel hint block for planner prompts.

    Args:
        limit: Maximum hosts listed.
        priors: Crown-jewel scores; loaded when omitted.

    Returns:
        One line, or an empty string when nothing is known.
    """
    scores = priors if priors is not None else load_crown_jewels()
    if not scores:
        return ""
    top = sorted(scores.items(), key=lambda kv: -kv[1])[: max(1, int(limit))]
    return "Crown jewels (prior): " + ", ".join(f"{host}({score:.2f})" for host, score in top)
