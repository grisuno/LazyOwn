"""Planner candidate-provider contract.

Each provider contributes candidate intent tuples to the planner from one
signal source (objectives, continuations, selectors, lateral movement and
future extensions). The planner owns ranking and deduplication; providers
only gather evidence-backed proposals.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

Candidate = tuple[str, list[int], list[int], int]


@dataclass(frozen=True)
class CandidateProvider:
    """One named planner candidate source.

    Args:
        name: Stable provider name used in activity/diagnostics.
        method: Planner method returning candidate tuples.
    """

    name: str
    method: str

    def collect(self, planner: Any) -> list[Candidate]:
        """Return candidates produced by this provider for one planner."""
        producer = getattr(planner, self.method, None)
        if not callable(producer):
            return []
        return list(producer() or [])


DEFAULT_PROVIDERS: tuple[CandidateProvider, ...] = (
    CandidateProvider("objectives", "_objective_candidates"),
    CandidateProvider("continuations", "_continuation_candidates"),
    CandidateProvider("selectors", "_selector_candidates"),
    CandidateProvider("lateral", "_lateral_candidates"),
    CandidateProvider("chains", "_chain_candidates"),
)


def default_providers() -> tuple[CandidateProvider, ...]:
    """Return the built-in candidate providers in planner order."""
    return DEFAULT_PROVIDERS


__all__ = ["Candidate", "CandidateProvider", "DEFAULT_PROVIDERS", "default_providers"]
