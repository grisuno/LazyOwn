"""Beacon mutation engine: recipes, sandbox builds, EDR oracle and promotion."""

from __future__ import annotations

from modules.beacon_mutation.oracle import (
    LabOracle,
    OracleDecision,
    StaticPrefilter,
)
from modules.beacon_mutation.recipes import (
    SCHEMA_ID,
    BeaconMutationRecipe,
    RecipeStore,
    RecipeValidationError,
    RenderedRecipe,
    load_recipe,
    render_recipe,
    save_recipe,
    validate_recipe,
)
from modules.beacon_mutation.sandbox import CandidateArtifacts, SandboxBuilder
from modules.beacon_mutation.service import (
    MutationEngine,
    MutationReport,
    run_windows_mutation_fallback,
)

__all__ = [
    "SCHEMA_ID",
    "BeaconMutationRecipe",
    "CandidateArtifacts",
    "LabOracle",
    "MutationEngine",
    "MutationReport",
    "OracleDecision",
    "RecipeStore",
    "RecipeValidationError",
    "RenderedRecipe",
    "SandboxBuilder",
    "StaticPrefilter",
    "load_recipe",
    "render_recipe",
    "run_windows_mutation_fallback",
    "save_recipe",
    "validate_recipe",
]
