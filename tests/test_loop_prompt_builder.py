"""Token-budgeted deterministic prompt assembler."""

from __future__ import annotations

from modules.loop.prompt_builder import (
    PromptBlock,
    PromptBudget,
    assemble,
    budget_for_profile,
    estimate_tokens,
    fit_text,
)


def test_stable_blocks_lead_and_priority_packs_dynamic():
    blocks = [
        PromptBlock("dyn-low", "dynamic low", priority=1),
        PromptBlock("dyn-high", "dynamic high", priority=9),
        PromptBlock("stable-b", "stable b", priority=5, stable=True),
        PromptBlock("stable-a", "stable a", priority=9, stable=True),
    ]
    result = assemble(blocks, PromptBudget(max_tokens=100, max_output_tokens=10, reserve_tokens=5))
    assert result.static_text == "stable a\nstable b"
    assert result.dynamic_text == "dynamic high\ndynamic low"
    assert result.text.startswith(result.static_text)
    assert result.omitted == ()


def test_budget_omits_low_priority_blocks_with_marker():
    blocks = [
        PromptBlock("must", "short", priority=10),
        PromptBlock("huge", "x" * 5000, priority=1),
        PromptBlock("required", "R" * 500, priority=0, required=True),
    ]
    result = assemble(blocks, PromptBudget(max_tokens=60, max_output_tokens=10, reserve_tokens=0))
    assert "short" in result.text
    assert "huge" in result.omitted
    assert "[omitted:" in result.text
    assert result.truncated is True
    assert len(result.text) <= 60 * 4
    assert result.estimated_tokens > 0


def test_estimate_fit_and_profile_budget():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert fit_text("abcdef", 3) == "abc"
    assert fit_text("abcdef", 0) == ""

    class _Profile:
        prompt_tokens = 3000
        response_tokens = 1200
        reserve_tokens = 512

    budget = budget_for_profile(_Profile())
    assert budget.max_tokens == 3000 + 1200 + 512
    assert budget.available_input_tokens() == 3000
