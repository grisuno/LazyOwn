"""Token-budgeted deterministic prompt assembly for loop LLM calls.

Stable blocks are emitted first in a stable order so local llama.cpp prefix
caching hits across turns; dynamic blocks are packed by priority under a
character budget derived from the resolved local-model profile. Omitted
blocks are recorded by name instead of silently slicing a command or citation.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

CHARS_PER_TOKEN = 4


def estimate_tokens(text: object, chars_per_token: int = CHARS_PER_TOKEN) -> int:
    """Return a conservative token estimate for text.

    Args:
        text: Prompt or completion text.
        chars_per_token: Conservative character-to-token divisor.

    Returns:
        Estimated token count; zero for empty text.
    """
    raw = str(text or "")
    if not raw:
        return 0
    return max(1, math.ceil(len(raw) / max(1, int(chars_per_token or CHARS_PER_TOKEN))))


@dataclass(frozen=True)
class PromptBlock:
    """One named prompt section.

    Attributes:
        name: Stable block identifier used in omission markers.
        text: Rendered block text.
        priority: Higher priority blocks are packed first.
        stable: Shared across sibling turns/workers so it can lead the cached
            prefix.
        required: Keep a truncated slice instead of omitting when over budget.
    """

    name: str
    text: str
    priority: int = 0
    stable: bool = False
    required: bool = False


@dataclass(frozen=True)
class PromptBudget:
    """Input/output token caps for one call."""

    max_tokens: int = 3000
    max_output_tokens: int = 1200
    reserve_tokens: int = 512
    chars_per_token: int = CHARS_PER_TOKEN

    def available_input_tokens(self) -> int:
        """Return the token budget available for prompt blocks."""
        reserve = max(0, int(self.reserve_tokens or 0))
        output = min(max(0, int(self.max_output_tokens or 0)), max(0, int(self.max_tokens or 0)) // 2)
        return max(1, int(self.max_tokens) - reserve - output)

    def char_budget(self) -> int:
        """Return the character budget for packed block text."""
        return max(1, self.available_input_tokens() * max(1, int(self.chars_per_token or CHARS_PER_TOKEN)))


@dataclass(frozen=True)
class AssembledPrompt:
    """Packed prompt and its accounting."""

    static_text: str
    dynamic_text: str
    text: str
    omitted: tuple[str, ...] = ()
    estimated_tokens: int = 0
    truncated: bool = False


def _ordered(blocks: Iterable[PromptBlock], stable: bool) -> list[PromptBlock]:
    indexed = [(index, block) for index, block in enumerate(blocks) if bool(block.stable) is stable]
    indexed.sort(key=lambda pair: (-int(pair[1].priority), pair[0]))
    return [block for _index, block in indexed]


def assemble(
    blocks: Iterable[PromptBlock],
    budget: PromptBudget | int,
    *,
    separator: str = "\n",
    include_omitted_marker: bool = True,
) -> AssembledPrompt:
    """Pack prompt blocks under a token budget with stable-prefix ordering.

    Args:
        blocks: Prompt blocks to pack.
        budget: :class:`PromptBudget` or raw input token cap.
        separator: Joiner between accepted blocks.
        include_omitted_marker: Emit a trailing marker naming omitted blocks.

    Returns:
        :class:`AssembledPrompt` with static/dynamic text, omissions and
        token accounting.
    """
    if isinstance(budget, int):
        budget = PromptBudget(max_tokens=max(1, budget))
    cap = budget.char_budget()
    rows = list(blocks)
    accepted: list[tuple[PromptBlock, str]] = []
    omitted: list[str] = []
    used = 0
    truncated = False
    for block in (*_ordered(rows, True), *_ordered(rows, False)):
        text = str(block.text or "").strip()
        if not text:
            continue
        separator_cost = len(separator) if accepted else 0
        remaining = cap - used - separator_cost
        if remaining <= 0:
            omitted.append(block.name)
            continue
        if len(text) <= remaining:
            accepted.append((block, text))
            used += separator_cost + len(text)
            continue
        truncated = True
        if block.required and remaining >= 32:
            accepted.append((block, text[: max(1, remaining - 1)].rstrip() + "…"))
            used += separator_cost + len(accepted[-1][1])
        else:
            omitted.append(block.name)
    marker = ""
    if omitted and include_omitted_marker:
        marker = f"[omitted: {', '.join(omitted)}]"
    static_text = separator.join(text for block, text in accepted if block.stable)
    dynamic_text = separator.join(text for block, text in accepted if not block.stable)
    parts = [part for part in (static_text, dynamic_text) if part]
    full = separator.join(parts)
    if marker:
        if len(full) + len(separator) + len(marker) > cap:
            keep = max(0, cap - len(marker) - len(separator))
            full = full[:keep].rstrip()
        full = separator.join(part for part in (full, marker) if part)
    if len(full) > cap:
        full = full[:cap]
    return AssembledPrompt(
        static_text=static_text,
        dynamic_text=dynamic_text,
        text=full,
        omitted=tuple(omitted),
        estimated_tokens=estimate_tokens(full, budget.chars_per_token),
        truncated=truncated,
    )


def fit_text(text: str, max_chars: int) -> str:
    """Cap plain prompt text at ``max_chars`` without negative slicing.

    Args:
        text: Prompt text.
        max_chars: Maximum character length.

    Returns:
        Original text or its leading slice.
    """
    raw = str(text or "")
    limit = max(0, int(max_chars or 0))
    return raw[:limit]


def budget_for_profile(profile: object | None = None) -> PromptBudget:
    """Build a :class:`PromptBudget` from the resolved local model profile.

    Args:
        profile: Optional profile object; resolved from config when omitted.

    Returns:
        Prompt budget matching prompt/response/reserve token caps.
    """
    if profile is None:
        try:
            from modules.local_llm_profile import resolve

            profile = resolve()
        except Exception:
            profile = None
    if profile is None:
        return PromptBudget()
    prompt_tokens = max(1, int(getattr(profile, "prompt_tokens", 3000) or 3000))
    response_tokens = max(1, int(getattr(profile, "response_tokens", 1200) or 1200))
    reserve_tokens = max(0, int(getattr(profile, "reserve_tokens", 512) or 0))
    return PromptBudget(
        max_tokens=prompt_tokens + response_tokens + reserve_tokens,
        max_output_tokens=response_tokens,
        reserve_tokens=reserve_tokens,
    )


__all__ = [
    "AssembledPrompt",
    "CHARS_PER_TOKEN",
    "PromptBlock",
    "PromptBudget",
    "assemble",
    "budget_for_profile",
    "estimate_tokens",
    "fit_text",
]
