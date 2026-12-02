"""BloodHound selector for credentialed Windows targets.

A credentialed Windows host gets one target-bound collection proposal. The
worker executes the existing ``bloodhound`` verb, whose post-command hook
fuses every new collector ZIP through :mod:`modules.bloodhound_ingest`.
"""

from __future__ import annotations

from modules.selection.base import ActionDecision, SelectionContext

_COLLECTION_PRIORITY = 2
_COLLECTION_QUEUE_PRIORITY = 11


class BloodhoundSelector:
    """Propose BloodHound collection only with Windows and usable creds."""

    name = "bloodhound"

    def propose(self, ctx: SelectionContext) -> ActionDecision | None:
        """Return a target-bound collection command, or abstain.

        Args:
            ctx: Current target, OS, credential and exclusion snapshot.

        Returns:
            One urgent BloodHound action when all prerequisites hold.
        """
        if not ctx.target or not ctx.has_creds or str(ctx.os_hint).lower() != "windows":
            return None
        taken_verbs = {str(command).split()[0] for command in ctx.exclude if str(command).split()}
        if self.name in taken_verbs:
            return None
        return ActionDecision(
            command=f"bloodhound {ctx.target}",
            source=self.name,
            reason=f"credentialed Windows target {ctx.target}: collect and fuse the AD graph",
            priority=_COLLECTION_PRIORITY,
            mitre="T1087",
            queue_priority=_COLLECTION_QUEUE_PRIORITY,
        )


__all__ = ["BloodhoundSelector"]
