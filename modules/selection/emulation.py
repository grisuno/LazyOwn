"""Emulation selector: propose an autonomous adversarial-emulation step.

Single contract: when the emulation subsystem is enabled
(``orchestrator.emulation.enabled``), auto-queuing is on and the target
has at least one ready technique under the configured risk ceiling,
propose ``emulation_step <target>``. The verb runs through the shared
:class:`modules.emulation.facade.EmulationService`, so the loop never
reimplements planning or execution.

Abstains in the pre-foothold phases where technique emulation has no
execution surface, and whenever the planner finds no candidate.
"""

from __future__ import annotations

from modules.selection.base import ActionDecision, SelectionContext

_PRIORITY = 6
_SHELL_PHASES = frozenset({"postexp", "privesc", "lateral", "exfil", "cred", "exploit"})


class EmulationSelector:
    """Propose ``emulation_step <target>`` when a technique is ready."""

    name = "emulation"

    def propose(self, ctx: SelectionContext) -> ActionDecision | None:
        """Return an emulation action, or None when not applicable."""
        if not ctx.target or ctx.phase not in _SHELL_PHASES:
            return None
        try:
            from modules.emulation.facade import get_service

            service = get_service()
            config = service.config()
            if not config.get("enabled", True) or not config.get("auto_queue", True):
                return None
            plan = service.next_candidates(ctx.target, max_candidates=5)
        except Exception:
            return None
        allowed = [candidate for candidate in plan.candidates if service.risk_allowed(candidate.risk)]
        if not allowed:
            return None
        command = f"emulation_step {ctx.target}"
        if command in ctx.exclude:
            return None
        chosen = allowed[0]
        return ActionDecision(
            command=command,
            source=self.name,
            reason=f"emulate {chosen.technique_id} ({chosen.name}) risk={chosen.risk}",
            priority=_PRIORITY,
            mitre=chosen.technique_id,
        )


__all__ = ["EmulationSelector"]
