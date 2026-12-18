"""Bayesian action ranking over apt_distil experience rows.

Success is a Beta-smoothed posterior mean; detection rate and average cost
penalise noisy or expensive actions. The ranker never invents observations:
an unseen action is omitted so callers fall back to their default priors.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

DEFAULT_PRIOR = 1.0
DEFAULT_EXPLORATION = 0.05
DEFAULT_DETECTION_WEIGHT = 0.35
DEFAULT_COST_WEIGHT = 0.05
COST_WALL_REF_SEC = 300.0
COST_COMMAND_REF = 20.0
COST_TOKEN_REF = 8000.0


def beta_mean(successes: float, attempts: float, prior: float = DEFAULT_PRIOR) -> float:
    """Return the Beta(prior, prior) posterior mean."""
    return (float(successes) + prior) / (float(attempts) + 2.0 * prior)


def score_stats(
    row: Mapping[str, Any],
    *,
    prior: float = DEFAULT_PRIOR,
    exploration: float = DEFAULT_EXPLORATION,
    detection_weight: float = DEFAULT_DETECTION_WEIGHT,
    cost_weight: float = DEFAULT_COST_WEIGHT,
) -> float:
    """Compute the ranking score for one aggregated action row.

    Args:
        row: Row with ``attempts``, ``successes``, ``detections`` and cost fields.
        prior: Beta smoothing prior.
        exploration: Small bonus for proven sample size, encouraging exploitation
            of well-observed winners without resurrecting single lucky attempts.
        detection_weight: Penalty weight for observed detection rate.
        cost_weight: Penalty weight for normalised cost.

    Returns:
        Score where larger is better; a proven low-noise action outranks noise.
    """
    attempts = max(0.0, float(row.get("attempts", 0) or 0))
    if attempts <= 0:
        return 0.0
    successes = max(0.0, float(row.get("successes", 0) or 0))
    detections = max(0.0, float(row.get("detections", 0) or 0))
    mean = beta_mean(successes, attempts, prior)
    detection_rate = min(1.0, detections / attempts)
    wall = min(1.0, max(0.0, float(row.get("avg_wall_seconds", 0.0) or 0.0)) / COST_WALL_REF_SEC)
    commands = min(1.0, max(0.0, float(row.get("avg_commands", 0.0) or 0.0)) / COST_COMMAND_REF)
    tokens = min(1.0, max(0.0, float(row.get("avg_tokens", 0.0) or 0.0)) / COST_TOKEN_REF)
    cost = (wall + commands + tokens) / 3.0
    sample_bonus = min(1.0, attempts / 10.0) * max(0.0, float(exploration))
    return round(mean + sample_bonus - detection_weight * detection_rate - cost_weight * cost, 4)


def rank_actions(
    rows: Iterable[Mapping[str, Any]],
    *,
    limit: int = 10,
    min_attempts: int = 1,
    **weights: Any,
) -> list[dict[str, Any]]:
    """Return action rows sorted by score, bounded by ``limit``."""
    ranked: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if int(item.get("attempts", 0) or 0) < max(1, int(min_attempts or 1)):
            continue
        item["score"] = score_stats(item, **weights)
        item["posterior_success"] = round(
            beta_mean(
                float(item.get("successes", 0) or 0),
                float(item.get("attempts", 0) or 0),
                float(weights.get("prior", DEFAULT_PRIOR)),
            ),
            4,
        )
        ranked.append(item)
    ranked.sort(key=lambda row: (-float(row["score"]), -int(row.get("attempts", 0) or 0), str(row.get("action_id", ""))))
    return ranked[: max(1, int(limit or 10))]


def prior_scores(
    rows: Iterable[Mapping[str, Any]], *, limit: int = 10, **weights: Any
) -> dict[str, dict[str, Any]]:
    """Return a lookup of ``action_id`` to ranked row for the given stats."""
    return {str(row["action_id"]): row for row in rank_actions(rows, limit=limit, **weights)}


__all__ = [
    "DEFAULT_COST_WEIGHT",
    "DEFAULT_DETECTION_WEIGHT",
    "DEFAULT_EXPLORATION",
    "DEFAULT_PRIOR",
    "beta_mean",
    "prior_scores",
    "rank_actions",
    "score_stats",
]
