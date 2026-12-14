"""Local prior overlays for planner ranking and pivot hints.

Priors are operator-supplied, corpus-derived mappings stored outside the
repository. They seed only absent Q-table cells, so real engagement
outcomes always win, and they add a bounded crown-jewel bonus to pivot
ordering. With no prior files the module is a no-op.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

DECISION_TASK_TYPE = "decision_quality"
DECISION_PHASE = "engage"
PRIOR_SOURCE = "prior"
OPTIMISTIC_BASE = 1.0
DEFAULT_PRIOR_WEIGHT = 0.3
DEFAULT_CROWN_LIMIT = 5
HOST_NODE_PREFIX = "host:"
_PRIOR_MIDPOINT = 0.5
_PRIOR_SPAN = 2.0


def host_key_variants(host: str) -> tuple[str, ...]:
    """Return every key form a host may carry in a prior file.

    Graph nodes are stored as ``host:<id>`` while operators and engagement
    code speak bare host names, so a lookup must tolerate both spellings.

    Args:
        host: Bare host, ``host:``-prefixed node, or empty.

    Returns:
        Distinct non-empty spellings, most specific first.
    """
    text = str(host or "").strip()
    if not text:
        return ()
    bare = text[len(HOST_NODE_PREFIX) :] if text.startswith(HOST_NODE_PREFIX) else text
    variants = (text, bare, f"{HOST_NODE_PREFIX}{bare}")
    return tuple(dict.fromkeys(variant for variant in variants if variant))


def _root(root: Path | str | None = None) -> Path | None:
    if root is not None:
        return Path(root)
    try:
        from modules.reference_corpus import reference_root
    except ImportError:
        return None
    try:
        return reference_root()
    except Exception as exc:
        _log.warning("prior root unavailable: %s", exc)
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
                number = float(raw)
            except (TypeError, ValueError):
                _log.warning("crown-jewel prior %r is not numeric; ignored", str(key))
                continue
            if not math.isfinite(number):
                _log.warning("crown-jewel prior %r is not finite; ignored", str(key))
                continue
            scores[str(key)] = max(0.0, min(1.0, number))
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
        except Exception as exc:
            _log.warning("prior seed rejected for %s: %s", tool_class, exc)
    return seeded


def crown_jewel_bonus(host: str, priors: Mapping[str, float] | None = None) -> float:
    """Return the bounded centrality bonus for one host.

    The prior file may key hosts with the graph's ``host:`` prefix while
    callers hold bare host names (or the opposite), so every spelling is
    tried before giving up.

    Args:
        host: Host identifier in either spelling.
        priors: Crown-jewel scores; loaded from the corpus when omitted.

    Returns:
        Score in [0, 1], zero when unknown.
    """
    scores = priors if priors is not None else load_crown_jewels()
    best = 0.0
    for variant in host_key_variants(host):
        try:
            value = float(scores.get(variant, 0.0))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        best = max(best, max(0.0, min(1.0, value)))
    return best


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
    collapsed: dict[str, float] = {}
    for host, score in scores.items():
        try:
            value = float(score)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        bare = str(host)
        if bare.startswith(HOST_NODE_PREFIX):
            bare = bare[len(HOST_NODE_PREFIX) :]
        collapsed[bare] = max(collapsed.get(bare, 0.0), value)
    if not collapsed:
        return ""
    top = sorted(collapsed.items(), key=lambda kv: -kv[1])[: max(1, int(limit))]
    return "Crown jewels (prior): " + ", ".join(f"{host}({score:.2f})" for host, score in top)
