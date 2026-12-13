"""Declarative technique requirements over observed facts.

Idea ported from ability requirement matching in adversary-emulation
frameworks (Apache Caldera's ``Requirement`` fact predicates): a
technique's preconditions are data, not a hardcoded map. The planner
merges the built-in ``_REQUIRED_FACTS`` table with operator-declared
predicates from ``orchestrator.emulation.technique_requirements``::

    emulation:
      technique_requirements:
        T1021.002:
          all: [service.found, credential.valid]
          none: [honeypot.suspected]

Each technique id accepts ``all`` (every fact present), ``any`` (at
least one) and ``none`` (no listed fact present). An empty predicate
matches everything, so removing a key restores default behaviour.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

_KEYS = ("all", "any", "none")


@dataclass(frozen=True)
class Requirement:
    """One declarative fact predicate.

    Attributes:
        all: Facts that must all be present.
        any: Facts of which at least one must be present (empty = no constraint).
        none: Facts that must all be absent.
    """

    all: tuple[str, ...] = ()
    any: tuple[str, ...] = ()
    none: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping | None) -> Requirement:
        """Build a predicate from a mapping, ignoring unknown keys.

        Args:
            data: Mapping with optional ``all``/``any``/``none`` lists.

        Returns:
            The normalized predicate.
        """
        raw = dict(data or {})
        normalized = {}
        for key in _KEYS:
            values = raw.get(key) or ()
            if isinstance(values, str):
                values = (values,)
            normalized[key] = tuple(str(value).strip() for value in values if str(value).strip())
        return cls(**normalized)

    def evaluate(self, facts: Iterable[str]) -> bool:
        """Return whether the predicate holds for a fact set.

        Args:
            facts: Observed fact strings.

        Returns:
            True when every constraint is satisfied.
        """
        observed = set(facts)
        if any(fact not in observed for fact in self.all):
            return False
        if self.any and not any(fact in observed for fact in self.any):
            return False
        return not any(fact in observed for fact in self.none)

    def missing(self, facts: Iterable[str]) -> list[str]:
        """Return the human-readable reasons the predicate fails.

        Args:
            facts: Observed fact strings.

        Returns:
            Missing ``all`` facts plus a summary for ``any``/``none``
            violations; empty when the predicate holds.
        """
        observed = set(facts)
        reasons = [fact for fact in self.all if fact not in observed]
        if self.any and not any(fact in observed for fact in self.any):
            reasons.append(f"any-of({','.join(self.any)})")
        reasons.extend(f"not:{fact}" for fact in self.none if fact in observed)
        return reasons

    def to_dict(self) -> dict[str, list[str]]:
        """Return a JSON-serializable view with only non-empty keys."""
        return {key: list(getattr(self, key)) for key in _KEYS if getattr(self, key)}


@dataclass
class RequirementSet:
    """Technique id to predicate map, resolved from configuration."""

    predicates: dict[str, Requirement] = field(default_factory=dict)

    def get(self, technique_id: str) -> Requirement | None:
        """Return the predicate declared for a technique, if any."""
        return self.predicates.get(str(technique_id or "").strip().upper())

    def evaluate(self, technique_id: str, facts: Iterable[str]) -> bool:
        """Return True when the technique has no predicate or it holds."""
        predicate = self.get(technique_id)
        return True if predicate is None else predicate.evaluate(facts)

    def missing(self, technique_id: str, facts: Iterable[str]) -> list[str]:
        """Return the failing reasons for a technique (empty when it holds)."""
        predicate = self.get(technique_id)
        return [] if predicate is None else predicate.missing(facts)


def requirements_from_config(raw: Mapping | None) -> RequirementSet:
    """Build a :class:`RequirementSet` from the orchestrator mapping.

    Args:
        raw: ``emulation.technique_requirements`` mapping.

    Returns:
        Normalized requirement set (empty for a missing/invalid mapping).
    """
    predicates: dict[str, Requirement] = {}
    if isinstance(raw, Mapping):
        for technique_id, data in raw.items():
            key = str(technique_id or "").strip().upper()
            if key and isinstance(data, Mapping):
                predicates[key] = Requirement.from_dict(data)
    return RequirementSet(predicates=predicates)


__all__ = ["Requirement", "RequirementSet", "requirements_from_config"]
