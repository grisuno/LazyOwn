"""HorusEye selector for collected AD graphs.

After the BloodHound collection the worker ran, the loop turns the fused
graph into an evidence-backed attack-path plan and finding list: one
``horuseye`` analysis pass, then ``horuseye_diff`` on the next collection
to verify the fixes held. Read-only analysis — never touches the target.
"""

from __future__ import annotations

from modules.selection.base import ActionDecision, SelectionContext

_ANALYSIS_PRIORITY = 2
_DIFF_PRIORITY = 3
_COLLECTION_QUEUE_PRIORITY = 9


def _taken_verbs(exclude: frozenset[str]) -> set[str]:
    return {
        str(command).split()[0]
        for command in exclude or frozenset()
        if str(command).split()
    }


def _has_collected_graph() -> bool:
    """Return True when a fused BloodHound collection is already on disk."""
    try:
        from modules.outcome_bus import SESSIONS_DIR
        from modules.world_model import read_state_dict

        state = read_state_dict(SESSIONS_DIR / "world_model.json")
        section = state.get("bloodhound") or {}
        return bool(section.get("collections"))
    except Exception:
        return False


class HorusEyeSelector:
    """Propose HorusEye analysis once a BloodHound collection exists."""

    name = "horuseye"

    def propose(self, ctx: SelectionContext) -> ActionDecision | None:
        """Return the next HorusEye pass for this target, or abstain.

        Args:
            ctx: Current target, OS, credential and exclusion snapshot.

        Returns:
            ``horuseye`` after the collection ran, ``horuseye_diff`` after
            the analysis ran, else nothing. Non-Windows or cred-less
            targets abstain — the collection itself is gated the same way.
        """
        if not ctx.target or not ctx.has_creds or str(ctx.os_hint).lower() != "windows":
            return None
        taken = _taken_verbs(ctx.exclude)
        if self.name not in taken and ("bloodhound" in taken or _has_collected_graph()):
            return ActionDecision(
                command="horuseye",
                source=self.name,
                reason=(
                    f"AD graph collected for {ctx.target}: turn it into attack "
                    "paths, exposure and a finding list"
                ),
                priority=_ANALYSIS_PRIORITY,
                mitre="T1087",
                queue_priority=_COLLECTION_QUEUE_PRIORITY,
            )
        if self.name in taken and "horuseye_diff" not in taken:
            return ActionDecision(
                command="horuseye_diff",
                source=self.name,
                reason=(
                    f"retest the HorusEye findings for {ctx.target} against the "
                    "baseline: reopened routes or rising exposure flag a fix "
                    "that did not hold"
                ),
                priority=_DIFF_PRIORITY,
                mitre="T1087",
                queue_priority=_COLLECTION_QUEUE_PRIORITY,
            )
        return None


__all__ = ["HorusEyeSelector"]
