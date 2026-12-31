"""APT persona registry backed by public playbooks and local ART data.

The registry maps ten personas to existing LazyOwn playbooks:
APT28 -> apt_apt28, APT29 -> apt_apt29, APT41 -> apt_apt41, APT44 ->
apt_sandworm (Sandworm Team, chain apt_sandworm), Lazarus -> apt_lazarus,
APT32 -> apt_apt32, FIN7 -> apt_fin7, Turla -> apt_turla, Rocke -> apt_rocke
and Volt Typhoon -> apt_volt_typhoon. Every persona surface is read from
:class:`modules.apt_playbooks.AptPlaybookEngine`, never invented, and exposes
techniques, detection hints, platforms and atomic tests grouped by phase.
"""

from __future__ import annotations

from typing import Any

PERSONA_REGISTRY: dict[str, dict[str, Any]] = {
    "APT28": {
        "canonical": "APT28",
        "aliases": ("apt28", "apt_apt28", "fancybear", "fancy bear", "strontium", "sofacy", "pawnstorm"),
        "playbook": "APT28",
        "playbook_candidates": ("apt_apt28", "APT28"),
        "chain": "apt_apt28",
        "noise_tier": "moderate",
        "platforms": ("windows", "linux"),
    },
    "APT29": {
        "canonical": "APT29",
        "aliases": ("apt29", "apt_apt29", "cozybear", "cozy bear", "thedukes", "nobelium", "svr"),
        "playbook": "APT29",
        "playbook_candidates": ("apt_apt29", "APT29"),
        "chain": "apt_apt29",
        "noise_tier": "stealthy",
        "platforms": ("windows", "linux", "cloud"),
    },
    "APT41": {
        "canonical": "APT41",
        "aliases": ("apt41", "apt_apt41", "barium", "winnti", "wicked panda", "blackfly"),
        "playbook": "APT41",
        "playbook_candidates": ("apt_apt41", "APT41"),
        "chain": "apt_apt41",
        "noise_tier": "moderate",
        "platforms": ("windows", "linux"),
    },
    "APT44": {
        "canonical": "APT44",
        "aliases": (
            "apt44",
            "apt_apt44",
            "apt_sandworm",
            "sandworm",
            "sandworm_team",
            "sandworm team",
            "voodoo bear",
            "seashell blizzard",
        ),
        "playbook": "sandworm_team",
        "playbook_candidates": ("apt_sandworm", "sandworm_team", "Sandworm Team"),
        "chain": "apt_sandworm",
        "noise_tier": "noisy",
        "platforms": ("windows", "linux", "ics"),
    },
    "Lazarus": {
        "canonical": "Lazarus",
        "aliases": ("lazarus", "apt_lazarus", "lazarusgroup", "lazarus group", "hidden cobra", "apt38", "zinc"),
        "playbook": "LazarusGroup",
        "playbook_candidates": ("apt_lazarus", "LazarusGroup", "Lazarus"),
        "chain": "apt_lazarus",
        "noise_tier": "moderate",
        "platforms": ("windows", "linux", "macos"),
    },
    "APT32": {
        "canonical": "APT32",
        "aliases": (
            "apt32",
            "apt_apt32",
            "oceanlotus",
            "ocean lotus",
            "ocean buffalo",
            "sea lotus",
            "apt-c-00",
            "seaslotus",
        ),
        "playbook": "apt32",
        "playbook_candidates": ("apt_apt32", "APT32", "OceanLotus"),
        "chain": "apt_apt32",
        "noise_tier": "moderate",
        "platforms": ("windows", "linux", "macos"),
    },
    "FIN7": {
        "canonical": "FIN7",
        "aliases": ("fin7", "apt_fin7", "carbanak", "carbanak group", "navigator group", "anunak"),
        "playbook": "fin7",
        "playbook_candidates": ("apt_fin7", "FIN7", "Carbanak"),
        "chain": "apt_fin7",
        "noise_tier": "moderate",
        "platforms": ("windows", "linux"),
    },
    "Turla": {
        "canonical": "Turla",
        "aliases": ("turla", "apt_turla", "snake", "uroburos", "venomous bear", "waterbug"),
        "playbook": "turla",
        "playbook_candidates": ("apt_turla", "Turla", "Snake"),
        "chain": "apt_turla",
        "noise_tier": "stealthy",
        "platforms": ("windows", "linux"),
    },
    "Rocke": {
        "canonical": "Rocke",
        "aliases": ("rocke", "apt_rocke", "rocke group", "iron cybercrime group", "iron tiger"),
        "playbook": "rocke",
        "playbook_candidates": ("apt_rocke", "Rocke", "Rocke Group"),
        "chain": "apt_rocke",
        "noise_tier": "noisy",
        "platforms": ("linux",),
    },
    "VoltTyphoon": {
        "canonical": "VoltTyphoon",
        "aliases": (
            "volttyphoon",
            "volt typhoon",
            "volt_typhoon",
            "apt_volt_typhoon",
            "vanguard panda",
            "bronze silhouette",
            "insidious panda",
        ),
        "playbook": "volt_typhoon",
        "playbook_candidates": ("apt_volt_typhoon", "Volt Typhoon", "VoltTyphoon"),
        "chain": "apt_volt_typhoon",
        "noise_tier": "stealthy",
        "platforms": ("linux", "windows", "network", "soho"),
    },
}

PERSONA_ORDER = tuple(PERSONA_REGISTRY.keys())
NOISE_TIERS = ("stealthy", "moderate", "noisy")


def _norm(value: Any) -> str:
    """Normalize a persona/playbook name for lookup."""
    return " ".join(str(value or "").strip().lower().replace("_", " ").split())


def resolve_persona(name: str) -> str:
    """Resolve a persona label, playbook key, chain or alias to its canonical id.

    Args:
        name: Query such as ``APT44``, ``sandworm_team``, ``apt_sandworm`` or
            ``LazarusGroup``.

    Returns:
        Canonical persona id (``APT28``, ``APT29``, ``APT41``, ``APT44``,
        ``Lazarus``) or an empty string when unknown.
    """
    wanted = _norm(name)
    if not wanted:
        return ""
    for persona, data in PERSONA_REGISTRY.items():
        if wanted == _norm(persona) or wanted == _norm(data.get("playbook", "")):
            return persona
        if wanted == _norm(data.get("chain", "")):
            return persona
        for alias in data.get("aliases", ()):
            if wanted == _norm(alias):
                return persona
    return ""


def persona_spec(name: str) -> dict[str, Any] | None:
    """Return the registry entry for a persona query (or None)."""
    persona = resolve_persona(name)
    if not persona:
        return None
    data = dict(PERSONA_REGISTRY[persona])
    data["persona"] = persona
    return data


def _playbook_for(persona: str, playbook_dir: str = "playbooks") -> Any:
    """Load the AptPlaybook for one canonical persona, fail-soft."""
    spec = PERSONA_REGISTRY.get(persona)
    if not spec:
        return None
    try:
        from modules.apt_playbooks import AptPlaybookEngine

        engine = AptPlaybookEngine(playbook_dir)
    except Exception:
        return None
    for candidate in spec.get("playbook_candidates", (spec.get("playbook"),)):
        playbook = engine.get(str(candidate))
        if playbook is not None:
            return playbook
    return None


def load_persona(name: str, playbook_dir: str = "playbooks") -> dict[str, Any]:
    """Load one persona with techniques, hints and atomic tests by phase.

    Args:
        name: Persona, playbook, chain or alias.
        playbook_dir: Playbook directory override (tests).

    Returns:
        Mapping with ``persona``, ``apt_name``, ``playbook_key``, ``chain``,
        ``aliases``, ``platforms``, ``noise_tier``, ``phases``, ``by_phase``,
        ``techniques``, ``detection_hints`` and ``atomic_tests``. Unknown
        personas yield an empty mapping.
    """
    persona = resolve_persona(name)
    if not persona:
        return {}
    spec = PERSONA_REGISTRY[persona]
    playbook = _playbook_for(persona, playbook_dir=playbook_dir)
    phases: list[dict[str, Any]] = []
    by_phase: dict[str, list[dict[str, Any]]] = {}
    techniques: list[str] = []
    detection_hints: list[str] = []
    atomic_tests: list[dict[str, Any]] = []
    platforms: list[str] = list(spec.get("platforms", ()))
    if playbook is not None:
        platforms = list(playbook.platforms or platforms)
        for phase in playbook.phases:
            row = {
                "phase": str(phase.name or ""),
                "phase_key": str(phase.name or "").strip().lower().replace(" ", "_").replace("-", "_"),
                "technique_id": str(phase.technique_id or ""),
                "technique_name": str(phase.technique_name or ""),
                "description": str(phase.description or ""),
                "detection_hints": [str(item) for item in phase.detection_hints if str(item).strip()],
                "atomic_tests": [
                    {
                        "atomic_id": str(test.atomic_id or ""),
                        "name": str(test.name or ""),
                        "manual": bool(test.manual),
                    }
                    for test in phase.atomic_tests
                ],
            }
            phases.append(row)
            by_phase.setdefault(row["phase_key"], []).append(row)
            if row["technique_id"] and row["technique_id"] not in techniques:
                techniques.append(row["technique_id"])
            for hint in row["detection_hints"]:
                if hint not in detection_hints:
                    detection_hints.append(hint)
            atomic_tests.extend(row["atomic_tests"])
    return {
        "persona": persona,
        "apt_name": str(getattr(playbook, "apt_name", "") or spec.get("playbook", "")),
        "playbook_key": str(spec.get("playbook", "")),
        "chain": str(spec.get("chain", "")),
        "aliases": list(spec.get("aliases", ())),
        "platforms": platforms,
        "noise_tier": str(spec.get("noise_tier", "moderate")),
        "description": str(getattr(playbook, "description", "") or ""),
        "phases": phases,
        "by_phase": by_phase,
        "techniques": techniques,
        "detection_hints": detection_hints,
        "atomic_tests": atomic_tests,
    }


def list_personas(playbook_dir: str = "playbooks") -> list[dict[str, Any]]:
    """Return compact metadata for every registered persona."""
    rows: list[dict[str, Any]] = []
    for persona in PERSONA_ORDER:
        data = load_persona(persona, playbook_dir=playbook_dir)
        rows.append(
            {
                "persona": persona,
                "apt_name": data.get("apt_name", ""),
                "playbook_key": data.get("playbook_key", ""),
                "chain": data.get("chain", ""),
                "noise_tier": data.get("noise_tier", ""),
                "phases": len(data.get("phases") or []),
                "techniques": len(data.get("techniques") or []),
                "atomic_tests": len(data.get("atomic_tests") or []),
            }
        )
    return rows


def techniques_by_phase(name: str, playbook_dir: str = "playbooks") -> dict[str, list[str]]:
    """Return technique IDs grouped by phase key for one persona."""
    data = load_persona(name, playbook_dir=playbook_dir)
    return {
        phase: [str(row.get("technique_id", "")) for row in rows if row.get("technique_id")]
        for phase, rows in (data.get("by_phase") or {}).items()
    }


def detection_hints(name: str, playbook_dir: str = "playbooks") -> list[str]:
    """Return unique detection hints for one persona."""
    return list(load_persona(name, playbook_dir=playbook_dir).get("detection_hints") or [])


def atomic_tests(name: str, playbook_dir: str = "playbooks") -> list[dict[str, Any]]:
    """Return flattened atomic test references for one persona."""
    return list(load_persona(name, playbook_dir=playbook_dir).get("atomic_tests") or [])


def platforms(name: str, playbook_dir: str = "playbooks") -> list[str]:
    """Return the platforms declared by one persona/playbook."""
    return list(load_persona(name, playbook_dir=playbook_dir).get("platforms") or [])


def noise_tier(name: str) -> str:
    """Return the persona's noise tier (``stealthy``/``moderate``/``noisy``)."""
    spec = persona_spec(name)
    if not spec:
        return "moderate"
    tier = str(spec.get("noise_tier", "moderate") or "moderate").lower()
    return tier if tier in NOISE_TIERS else "moderate"


__all__ = [
    "NOISE_TIERS",
    "PERSONA_ORDER",
    "PERSONA_REGISTRY",
    "atomic_tests",
    "detection_hints",
    "list_personas",
    "load_persona",
    "noise_tier",
    "persona_spec",
    "platforms",
    "resolve_persona",
    "techniques_by_phase",
]
