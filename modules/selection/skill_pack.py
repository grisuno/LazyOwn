"""Skill-pack selector: propose grounded chains from enabled loop skill packs.

One selector over the :mod:`modules.loop.skills` registry. Packs run in the
operator-confirmed order (web, credentials, pivot, postexp, ad, beacon, labs,
research); each pack contributes a conservative trigger condition plus an
ordered list of vetted chains. A pack proposes only when its trigger matches
the live context (phase, discovered services or goal keywords), the chain is
valid/enabled/platform-compatible and not already taken. Lab-only chains are
never proposed outside a lab context.

Proposals are always ``apt_chain <chain> <target>`` so the worker executes a
grounded chain of safe steps rather than a raw interactive command.
"""

from __future__ import annotations

import re

from modules.selection.base import ActionDecision, SelectionContext

_GOAL_WORD_RE = re.compile(r"[a-z0-9]+")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9-]+")


def _goal_words(goal: str) -> set[str]:
    """Return lowercase alphanumeric words from the task goal."""
    return set(_GOAL_WORD_RE.findall(str(goal or "").lower()))


def _goal_match(goal: str, keywords: tuple[str, ...]) -> bool:
    """Return True when the goal mentions one keyword (substring for phrases)."""
    lowered = str(goal or "").lower()
    if not lowered or not keywords:
        return False
    words = _goal_words(lowered)
    for keyword in keywords:
        key = keyword.strip().lower()
        if not key:
            continue
        if " " in key and key in lowered:
            return True
        if key in words:
            return True
    return False


def _service_match(services: tuple[str, ...], triggers: tuple[str, ...]) -> str:
    """Return the matching service token, or an empty string."""
    if not services or not triggers:
        return ""
    try:
        from modules.chain_match import service_tokens

        normalized = service_tokens(services)
    except Exception:
        normalized = set()
    raw_tokens: set[str] = set()
    full_names: set[str] = set()
    for service in services:
        lowered = str(service or "").strip().lower()
        if not lowered:
            continue
        full_names.add(lowered)
        raw_tokens.update(token for token in _TOKEN_SPLIT_RE.split(lowered) if token)
    for trigger in triggers:
        key = str(trigger or "").strip().lower()
        if not key:
            continue
        if key in full_names or key in raw_tokens or key in normalized:
            return key
    return ""


def _taken_chains(exclude: frozenset[str]) -> set[str]:
    """Extract chain names already proposed from excluded command lines."""
    taken: set[str] = set()
    for entry in exclude or ():
        parts = str(entry or "").split()
        if len(parts) >= 2 and parts[0] == "apt_chain":
            taken.add(parts[1].strip().lower())
    return taken


def _is_lab_row(row: dict) -> bool:
    """Return True when a chain registry row is tagged as lab/gym."""
    try:
        from modules.chain_match import LAB_TAGS

        tags = {str(tag).strip().lower() for tag in (row.get("tags") or [])}
        return bool(tags & LAB_TAGS)
    except Exception:
        return False


class SkillPackSelector:
    """Propose grounded chains driven by enabled operator skill packs."""

    name = "skill_pack"

    def propose(self, ctx: SelectionContext) -> ActionDecision | None:
        """Return the first enabled skill pack's matching chain, or None."""
        try:
            from modules import chain_match
            from modules.loop import skills
        except Exception:
            return None
        target = str(ctx.target or "").strip()
        if not target:
            return None
        lab_hint = str(ctx.extra.get("lab", "") or "").strip() if ctx.extra else ""
        lab_active = skills.lab_context_active(lab=lab_hint)
        try:
            packs = skills.enabled_skills(lab=lab_hint)
        except Exception:
            return None
        if not packs:
            return None
        try:
            rows = chain_match.load_rows(allow_lab=lab_active)
        except Exception:
            rows = []
        row_by_name = {str(row.get("name", "") or "").strip().lower(): row for row in rows}
        if not row_by_name:
            return None
        taken = _taken_chains(ctx.exclude)
        goal = str(ctx.extra.get("goal", "") or "") if ctx.extra else ""
        for pack in packs:
            if not pack.autonomous or not pack.chains:
                continue
            if pack.requires_lab and not lab_active:
                continue
            if pack.requires_creds and not ctx.has_creds and ctx.phase != "lateral":
                continue
            if pack.phases and ctx.phase and ctx.phase not in pack.phases:
                continue
            service_hit = _service_match(ctx.services, pack.triggers)
            goal_hit = _goal_match(goal, pack.goal_keywords)
            if not service_hit and not goal_hit:
                continue
            chain = self._pick_chain(pack, ctx, row_by_name, lab_active, taken)
            if not chain:
                continue
            signal = f"service {service_hit}" if service_hit else "goal"
            return ActionDecision(
                command=f"apt_chain {chain} {target}",
                source=f"skill:{pack.skill_id}",
                reason=f"skill pack {pack.skill_id} matches {signal}; chain {chain}",
                priority=pack.priority,
            )
        return None

    def _pick_chain(
        self,
        pack,
        ctx: SelectionContext,
        row_by_name: dict[str, dict],
        lab_active: bool,
        taken: set[str],
    ) -> str:
        """Return the first eligible declared chain for one skill pack."""
        from modules.chain_match import platform_ok

        for name in pack.chains:
            key = str(name or "").strip()
            if not key:
                continue
            row = row_by_name.get(key.lower())
            if row is None:
                continue
            if not platform_ok(row.get("platforms"), ctx.os_hint):
                continue
            if not lab_active and _is_lab_row(row):
                continue
            if key.lower() in taken:
                continue
            return key
        return ""


__all__ = ["SkillPackSelector"]
