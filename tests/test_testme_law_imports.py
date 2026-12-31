"""Testme laws over the imported LazyOwn ELO tier table.

Each law extracts the verbatim ``get_karma_name`` source from
``lazyc2/extensions/users.py`` and proves one ELO bracket universally
instead of one example per tier.
"""

from __future__ import annotations

import pytest

from tests._testme_laws import check_law, module_slice

pytest.importorskip("testme", reason="testme-lean is not installed")

SOURCE = module_slice("lazyc2/extensions/users.py", "get_karma_name")
PARAMS = ("elo",)

_PROOFS = {
    "noob": """simp only [«test_karma_noob:requires/1», Outcome.ok.injEq] at requires
cases elo <;> simp_all [«test_karma_noob:ensures/1», get_karma_name, Value.le, Value.lt, Value.isInt, Value.truthy, Value.beq, Value.bool.injEq]""",
    "rookie": """simp only [«test_karma_rookie:requires/1», Outcome.ok.injEq] at requires
cases elo
case int i =>
  by_cases h : 1000 ≤ i
  · have hlt : i < 2000 := by
      simpa [h, Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq] using requires
    have hneg0 : ¬ i < 1000 := by omega
    simp [«test_karma_rookie:ensures/1», get_karma_name, Value.lt, Value.isInt, Value.truthy, Value.beq, hneg0, h, hlt]
  · simp [h, Value.le, Value.isInt, Value.truthy] at requires
all_goals simp_all [Value.le, Value.lt, Value.isInt, Value.truthy, Value.bool.injEq]""",
    "skidy": """simp only [«test_karma_skidy:requires/1», Outcome.ok.injEq] at requires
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
    "hacker": """simp only [«test_karma_hacker:requires/1», Outcome.ok.injEq] at requires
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
    "pro": """simp only [«test_karma_pro:requires/1», Outcome.ok.injEq] at requires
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
    "elite": """simp only [«test_karma_elite:requires/1», Outcome.ok.injEq] at requires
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
    "godlike": """simp only [«test_karma_godlike:requires/1», Outcome.ok.injEq] at requires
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
}

_REQUIRES = {
    "noob": "is_int(elo) and (elo < 1000)",
    "rookie": "is_int(elo) and (1000 <= elo and elo < 2000)",
    "skidy": "is_int(elo) and (2000 <= elo and elo < 3000)",
    "hacker": "is_int(elo) and (3000 <= elo and elo < 4000)",
    "pro": "is_int(elo) and (4000 <= elo and elo < 5000)",
    "elite": "is_int(elo) and (5000 <= elo and elo < 6000)",
    "godlike": "is_int(elo) and (6000 <= elo)",
}

_ENSURES = {tier: f"get_karma_name(elo) == '{tier.capitalize()}'" for tier in _PROOFS}


def _test_karma(tier: str) -> None:
    check_law(
        f"test_karma_{tier}",
        _REQUIRES[tier],
        _ENSURES[tier],
        _PROOFS[tier],
        SOURCE,
        params=PARAMS,
    )


def test_karma_noob() -> None:
    """Every ELO below 1000 maps to Noob."""
    _test_karma("noob")


def test_karma_rookie() -> None:
    """Every ELO in [1000, 2000) maps to Rookie."""
    _test_karma("rookie")


def test_karma_skidy() -> None:
    """Every ELO in [2000, 3000) maps to Skidy."""
    _test_karma("skidy")


def test_karma_hacker() -> None:
    """Every ELO in [3000, 4000) maps to Hacker."""
    _test_karma("hacker")


def test_karma_pro() -> None:
    """Every ELO in [4000, 5000) maps to Pro."""
    _test_karma("pro")


def test_karma_elite() -> None:
    """Every ELO in [5000, 6000) maps to Elite."""
    _test_karma("elite")


def test_karma_godlike() -> None:
    """Every ELO of at least 6000 maps to Godlike."""
    _test_karma("godlike")
