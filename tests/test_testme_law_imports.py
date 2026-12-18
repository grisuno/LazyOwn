"""@law items verifying an imported LazyOwn function with the testme kernel.

The law closure resolves ``get_karma_name`` through the import below and
translates the shipped ``lazyc2.extensions.users`` source, so the proof pins
the real implementation. The tier table mirrors
tests/test_engagement_elo_and_methodology.py, but each tier is proven
universally over ELO instead of one example per bracket.

Run with ``pytest --testme tests/test_testme_law_imports.py`` on Python 3.13+
with ``testme-lean`` installed.
"""

from __future__ import annotations

import pytest

pytest.importorskip("testme", reason="testme-lean is not installed")

from testme import law  # noqa: E402

from lazyc2.extensions.users import get_karma_name  # noqa: E402


@law(
    requires="is_int(elo) and (elo < 1000)",
    ensures="get_karma_name(elo) == 'Noob'",
    proof="""simp only [«test_karma_noob:requires/1», Outcome.ok.injEq] at requires
cases elo <;> simp_all [«test_karma_noob:ensures/1», get_karma_name, Value.le, Value.lt, Value.isInt, Value.truthy, Value.beq, Value.bool.injEq]""",
)
def test_karma_noob(elo):
    """Every ELO below 1000 maps to Noob."""
    assert get_karma_name(elo) == "Noob"

@law(
    requires="is_int(elo) and (1000 <= elo and elo < 2000)",
    ensures="get_karma_name(elo) == 'Rookie'",
    proof="""simp only [«test_karma_rookie:requires/1», Outcome.ok.injEq] at requires
cases elo
case int i =>
  by_cases h : 1000 ≤ i
  · have hlt : i < 2000 := by
      simpa [h, Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq] using requires
    have hneg0 : ¬ i < 1000 := by omega
    simp [«test_karma_rookie:ensures/1», get_karma_name, Value.lt, Value.isInt, Value.truthy, Value.beq, hneg0, h, hlt]
  · simp [h, Value.le, Value.isInt, Value.truthy] at requires
all_goals simp_all [Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq]""",
)
def test_karma_rookie(elo):
    """Every ELO in [1000, 2000) maps to Rookie."""
    assert get_karma_name(elo) == "Rookie"

@law(
    requires="is_int(elo) and (2000 <= elo and elo < 3000)",
    ensures="get_karma_name(elo) == 'Skidy'",
    proof="""simp only [«test_karma_skidy:requires/1», Outcome.ok.injEq] at requires
cases elo
case int i =>
  by_cases h : 2000 ≤ i
  · have hlt : i < 3000 := by
      simpa [h, Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq] using requires
    have hneg0 : ¬ i < 1000 := by omega
    have hneg1 : ¬ i < 2000 := by omega
    simp [«test_karma_skidy:ensures/1», get_karma_name, Value.lt, Value.isInt, Value.truthy, Value.beq, hneg0, hneg1, h, hlt]
  · simp [h, Value.le, Value.isInt, Value.truthy] at requires
all_goals simp_all [Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq]""",
)
def test_karma_skidy(elo):
    """Every ELO in [2000, 3000) maps to Skidy."""
    assert get_karma_name(elo) == "Skidy"

@law(
    requires="is_int(elo) and (3000 <= elo and elo < 4000)",
    ensures="get_karma_name(elo) == 'Hacker'",
    proof="""simp only [«test_karma_hacker:requires/1», Outcome.ok.injEq] at requires
cases elo
case int i =>
  by_cases h : 3000 ≤ i
  · have hlt : i < 4000 := by
      simpa [h, Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq] using requires
    have hneg0 : ¬ i < 1000 := by omega
    have hneg1 : ¬ i < 2000 := by omega
    have hneg2 : ¬ i < 3000 := by omega
    simp [«test_karma_hacker:ensures/1», get_karma_name, Value.lt, Value.isInt, Value.truthy, Value.beq, hneg0, hneg1, hneg2, h, hlt]
  · simp [h, Value.le, Value.isInt, Value.truthy] at requires
all_goals simp_all [Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq]""",
)
def test_karma_hacker(elo):
    """Every ELO in [3000, 4000) maps to Hacker."""
    assert get_karma_name(elo) == "Hacker"

@law(
    requires="is_int(elo) and (4000 <= elo and elo < 5000)",
    ensures="get_karma_name(elo) == 'Pro'",
    proof="""simp only [«test_karma_pro:requires/1», Outcome.ok.injEq] at requires
cases elo
case int i =>
  by_cases h : 4000 ≤ i
  · have hlt : i < 5000 := by
      simpa [h, Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq] using requires
    have hneg0 : ¬ i < 1000 := by omega
    have hneg1 : ¬ i < 2000 := by omega
    have hneg2 : ¬ i < 3000 := by omega
    have hneg3 : ¬ i < 4000 := by omega
    simp [«test_karma_pro:ensures/1», get_karma_name, Value.lt, Value.isInt, Value.truthy, Value.beq, hneg0, hneg1, hneg2, hneg3, h, hlt]
  · simp [h, Value.le, Value.isInt, Value.truthy] at requires
all_goals simp_all [Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq]""",
)
def test_karma_pro(elo):
    """Every ELO in [4000, 5000) maps to Pro."""
    assert get_karma_name(elo) == "Pro"

@law(
    requires="is_int(elo) and (5000 <= elo and elo < 6000)",
    ensures="get_karma_name(elo) == 'Elite'",
    proof="""simp only [«test_karma_elite:requires/1», Outcome.ok.injEq] at requires
cases elo
case int i =>
  by_cases h : 5000 ≤ i
  · have hlt : i < 6000 := by
      simpa [h, Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq] using requires
    have hneg0 : ¬ i < 1000 := by omega
    have hneg1 : ¬ i < 2000 := by omega
    have hneg2 : ¬ i < 3000 := by omega
    have hneg3 : ¬ i < 4000 := by omega
    have hneg4 : ¬ i < 5000 := by omega
    simp [«test_karma_elite:ensures/1», get_karma_name, Value.lt, Value.isInt, Value.truthy, Value.beq, hneg0, hneg1, hneg2, hneg3, hneg4, h, hlt]
  · simp [h, Value.le, Value.isInt, Value.truthy] at requires
all_goals simp_all [Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq]""",
)
def test_karma_elite(elo):
    """Every ELO in [5000, 6000) maps to Elite."""
    assert get_karma_name(elo) == "Elite"

@law(
    requires="is_int(elo) and (6000 <= elo)",
    ensures="get_karma_name(elo) == 'Godlike'",
    proof="""simp only [«test_karma_godlike:requires/1», Outcome.ok.injEq] at requires
cases elo
case int i =>
  have h : 6000 ≤ i := by simpa [Value.le, Value.isInt, Value.truthy, Value.bool.injEq] using requires
  have hneg0 : ¬ i < 1000 := by omega
  have hneg1 : ¬ i < 2000 := by omega
  have hneg2 : ¬ i < 3000 := by omega
  have hneg3 : ¬ i < 4000 := by omega
  have hneg4 : ¬ i < 5000 := by omega
  have hneg5 : ¬ i < 6000 := by omega
  simp [«test_karma_godlike:ensures/1», get_karma_name, Value.lt, Value.isInt, Value.truthy, Value.beq, hneg0, hneg1, hneg2, hneg3, hneg4, hneg5, h]
all_goals simp_all [Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq]""",
)
def test_karma_godlike(elo):
    """Every ELO of at least 6000 maps to Godlike."""
    assert get_karma_name(elo) == "Godlike"
