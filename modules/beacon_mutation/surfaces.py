"""Declarative detection-surface taxonomy for mutation recipe knobs.

Every knob in the recipe schema belongs to one or more surfaces. The
mutation planner consults this map so it does not spend a candidate on a
change that cannot affect the surface a sensor measures.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from modules.beacon_mutation.matrix import DETECTION_SURFACES, SURFACE_UNKNOWN

ARTIFACT_STATIC = "artifact_static"
PROCESS_BEHAVIOR = "process_behavior"
MEMORY = "memory"
NETWORK = "network"
REAL_SURFACES = frozenset({ARTIFACT_STATIC, PROCESS_BEHAVIOR, MEMORY, NETWORK})

PARAM_SURFACES: dict[str, frozenset[str]] = {
    "anti_analysis": frozenset({PROCESS_BEHAVIOR, MEMORY, NETWORK}),
    "sleep_base_ms": frozenset({PROCESS_BEHAVIOR}),
    "min_jitter_pct": frozenset({PROCESS_BEHAVIOR}),
    "max_jitter_pct": frozenset({PROCESS_BEHAVIOR}),
    "sleep_obfuscation": frozenset({PROCESS_BEHAVIOR, MEMORY}),
    "malleable_route": frozenset({NETWORK}),
    "user_agent": frozenset({NETWORK}),
    "user_agent_1": frozenset({NETWORK}),
    "user_agent_2": frozenset({NETWORK}),
    "user_agent_3": frozenset({NETWORK}),
    "xor_key_hex": frozenset({ARTIFACT_STATIC}),
    "output_name": frozenset({ARTIFACT_STATIC}),
    "binary_name": frozenset({ARTIFACT_STATIC}),
    "client_id_suffix": frozenset({ARTIFACT_STATIC, NETWORK}),
    "masq": frozenset({ARTIFACT_STATIC, PROCESS_BEHAVIOR}),
    "compile_on_victim": frozenset({MEMORY, PROCESS_BEHAVIOR}),
    "self_delete": frozenset({PROCESS_BEHAVIOR}),
    "anti_debug": frozenset({PROCESS_BEHAVIOR}),
    "wipe_env": frozenset({PROCESS_BEHAVIOR}),
    "seal_state": frozenset({MEMORY, PROCESS_BEHAVIOR}),
}

ANTI_ANALYSIS_SURFACES: dict[str, frozenset[str]] = {
    "skip_debugger": frozenset({PROCESS_BEHAVIOR}),
    "skip_bios": frozenset({PROCESS_BEHAVIOR}),
    "skip_uptime": frozenset({PROCESS_BEHAVIOR}),
    "skip_ram": frozenset({PROCESS_BEHAVIOR}),
    "pre_stage_jitter_sec": frozenset({PROCESS_BEHAVIOR, NETWORK}),
    "bios_blacklist": frozenset({PROCESS_BEHAVIOR}),
    "allow_vm_build": frozenset({PROCESS_BEHAVIOR}),
    "lab_insecure_tls": frozenset({NETWORK}),
}

ENV_SURFACES: dict[str, frozenset[str]] = {
    "AA_SKIP_DEBUGGER": frozenset({PROCESS_BEHAVIOR}),
    "AA_SKIP_BIOS": frozenset({PROCESS_BEHAVIOR}),
    "AA_SKIP_UPTIME": frozenset({PROCESS_BEHAVIOR}),
    "AA_SKIP_RAM": frozenset({PROCESS_BEHAVIOR}),
    "AA_JITTER_SLEEP": frozenset({PROCESS_BEHAVIOR, NETWORK}),
    "AA_BIOS_TOKENS_C": frozenset({PROCESS_BEHAVIOR}),
    "AA_LAB_CFLAGS": frozenset({PROCESS_BEHAVIOR, NETWORK}),
}

if TYPE_CHECKING:
    from modules.beacon_mutation.recipes import BeaconMutationRecipe


def recipe_change_surfaces(recipe: BeaconMutationRecipe) -> frozenset[str]:
    """Return every detection surface a recipe can intentionally change.

    Args:
        recipe: Validated mutation recipe.

    Returns:
        Subset of the matrix detection surfaces; source patches and
        randomization conservatively cover related surfaces.
    """
    surfaces: set[str] = set()
    for key, value in recipe.params.items():
        if key == "anti_analysis" and isinstance(value, dict):
            for anti_key in value:
                surfaces.update(ANTI_ANALYSIS_SURFACES.get(anti_key, REAL_SURFACES))
            continue
        surfaces.update(PARAM_SURFACES.get(key, REAL_SURFACES))
    for key in recipe.env:
        surfaces.update(ENV_SURFACES.get(key, REAL_SURFACES))
    if recipe.patches:
        surfaces.update(REAL_SURFACES)
    if recipe.randomize:
        surfaces.update({ARTIFACT_STATIC, PROCESS_BEHAVIOR})
    return frozenset(surface for surface in surfaces if surface in DETECTION_SURFACES)


def recipe_affects_surface(recipe: BeaconMutationRecipe, surface: Any) -> bool:
    """Return whether one recipe can change the measured detection surface.

    Args:
        recipe: Candidate recipe.
        surface: Matrix detection surface, or ``unknown``/empty when the
            profile does not declare one.

    Returns:
        ``True`` when the surface is unknown or the recipe touches it.
    """
    target = str(surface or "").strip().lower()
    if not target or target == SURFACE_UNKNOWN:
        return True
    return target in recipe_change_surfaces(recipe)


__all__ = [
    "ANTI_ANALYSIS_SURFACES",
    "ARTIFACT_STATIC",
    "ENV_SURFACES",
    "MEMORY",
    "NETWORK",
    "PARAM_SURFACES",
    "PROCESS_BEHAVIOR",
    "REAL_SURFACES",
    "recipe_affects_surface",
    "recipe_change_surfaces",
]
