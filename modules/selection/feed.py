"""Feed selector: turn synced vulnerability intelligence into loop actions.

Single contract: when the feed stock holds an item relevant to the target's
discovered services, propose it - runnable items (Metasploit modules, nuclei
detections, typed Exploit-DB scripts) as ``atomic_exploit run`` and
review-only items (PoC repositories, Vulhub labs) as a staging command. The
selector abstains when no feed artefact matches, so the cascade falls
through to the curated catalogue untouched.
"""

from __future__ import annotations

from modules.selection.base import ActionDecision, SelectionContext

_PRIORITY_RUNNABLE = 4
_PRIORITY_STAGE = 6
_PHASES = frozenset({"recon", "enum", "exploit", "initial", "access", "post", "privesc"})


class FeedSelector:
    """Propose the best feed-backed action for the current target."""

    name = "feed"

    def propose(self, ctx: SelectionContext) -> ActionDecision | None:
        """Return one feed-backed action, or None.

        Args:
            ctx: Live engagement snapshot with the target services.

        Returns:
            An ``atomic_exploit run`` decision for runnable stock or a
            ``lazyfeed stage --run`` decision for review stock; None when
            nothing matches or the action was already taken.
        """
        target = str(ctx.target or "").strip()
        if not target or ctx.phase not in _PHASES:
            return None
        try:
            from modules.lazy_feeds import stock

            services = [
                {"name": name, "product": name, "version": "", "port": ""} for name in ctx.services or ()
            ]
            specs = stock.stock_specs(services or None, limit=60)
        except Exception:
            return None
        if not specs:
            return None
        runnable = [spec for spec in specs.values() if not spec.probe_only]
        review = [spec for spec in specs.values() if spec.probe_only]
        if runnable:
            best = max(runnable, key=lambda spec: spec.confidence)
            command = f"atomic_exploit run --id {best.id} --rhost {target}"
            if command in ctx.exclude:
                return None
            return ActionDecision(
                command=command,
                source=self.name,
                reason=f"feed stock {best.source} matches {', '.join(best.services or best.products or ['target'])}",
                priority=_PRIORITY_RUNNABLE,
                mitre="",
            )
        if review and ctx.phase in ("enum", "post"):
            best = max(review, key=lambda spec: spec.confidence)
            command = f"lazyfeed stage {best.id} --run"
            if command in ctx.exclude:
                return None
            return ActionDecision(
                command=command,
                source=self.name,
                reason=f"stage feed stock {best.source} for {best.cve or best.title}",
                priority=_PRIORITY_STAGE,
            )
        return None


__all__ = ["FeedSelector"]
