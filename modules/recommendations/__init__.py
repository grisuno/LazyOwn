"""Domain-layer recommendation engine, static tables and signals."""

from __future__ import annotations

from modules.recommendations.engine import (
    KIND_ADDON,
    KIND_CATEGORY,
    KIND_COMMAND,
    KIND_NOTE,
    KIND_TOOL,
    SOURCE_GAP,
    SOURCE_GRAPH,
    SOURCE_KILLCHAIN,
    SOURCE_POLICY,
    SOURCE_RECON,
    CategoryResolver,
    EngineWeights,
    Proposal,
    Recommendation,
    RecommendationContext,
    RecommendationEngine,
    RecommendationSignal,
)
from modules.recommendations.tables import _KILL_CHAIN_NEXT, _PHASE_PRIORITY

__all__ = [
    "KIND_ADDON",
    "KIND_CATEGORY",
    "KIND_COMMAND",
    "KIND_NOTE",
    "KIND_TOOL",
    "SOURCE_GAP",
    "SOURCE_GRAPH",
    "SOURCE_KILLCHAIN",
    "SOURCE_POLICY",
    "SOURCE_RECON",
    "CategoryResolver",
    "EngineWeights",
    "Proposal",
    "Recommendation",
    "RecommendationContext",
    "RecommendationEngine",
    "RecommendationSignal",
    "_KILL_CHAIN_NEXT",
    "_PHASE_PRIORITY",
]
