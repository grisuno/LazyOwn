"""Compatibility shim: canonical engine lives in modules.recommendations.engine."""

from __future__ import annotations

from modules.recommendations.engine import (
    KIND_ADDON as KIND_ADDON,
)
from modules.recommendations.engine import (
    KIND_CATEGORY as KIND_CATEGORY,
)
from modules.recommendations.engine import (
    KIND_COMMAND as KIND_COMMAND,
)
from modules.recommendations.engine import (
    KIND_NOTE as KIND_NOTE,
)
from modules.recommendations.engine import (
    KIND_TOOL as KIND_TOOL,
)
from modules.recommendations.engine import (
    SOURCE_GRAPH as SOURCE_GRAPH,
)
from modules.recommendations.engine import (
    SOURCE_KILLCHAIN as SOURCE_KILLCHAIN,
)
from modules.recommendations.engine import (
    SOURCE_POLICY as SOURCE_POLICY,
)
from modules.recommendations.engine import (
    SOURCE_RECON as SOURCE_RECON,
)
from modules.recommendations.engine import (
    CategoryResolver as CategoryResolver,
)
from modules.recommendations.engine import (
    EngineWeights as EngineWeights,
)
from modules.recommendations.engine import (
    Proposal as Proposal,
)
from modules.recommendations.engine import (
    Recommendation as Recommendation,
)
from modules.recommendations.engine import (
    RecommendationContext as RecommendationContext,
)
from modules.recommendations.engine import (
    RecommendationEngine as RecommendationEngine,
)
from modules.recommendations.engine import (
    RecommendationSignal as RecommendationSignal,
)

__all__ = [
    "SOURCE_GRAPH",
    "SOURCE_POLICY",
    "SOURCE_RECON",
    "SOURCE_KILLCHAIN",
    "KIND_COMMAND",
    "KIND_ADDON",
    "KIND_TOOL",
    "KIND_CATEGORY",
    "KIND_NOTE",
    "EngineWeights",
    "RecommendationContext",
    "Proposal",
    "Recommendation",
    "RecommendationSignal",
    "CategoryResolver",
    "RecommendationEngine",
]
