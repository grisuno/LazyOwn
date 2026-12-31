"""Shared preflight pipeline for worker side-channel and remote commands.

Every command path that bypasses ``Worker._guard_step`` (background jobs,
persistent shell, remote beacon tasking) still crosses the same ordered
checks: scope, deny constraints, sudo gating, optional local binary
availability, guard verdict and approval policy. The worker delegates here
so the order and refusal text stay identical across all side channels.
"""

from __future__ import annotations

from typing import Any

from modules.loop.intercept_rules import fast_path_action

SIDE_CHANNEL_SOURCE = "worker-side-channel"
REMOTE_BEACON_SOURCE = "worker-beacon"
SIDE_CHANNEL_LABEL = "side-channel"
REMOTE_BEACON_LABEL = "remote-beacon"
HELD_FOREGROUND_MESSAGE = (
    "[SYSTEM] held for approval; run it as a foreground command instead so the operator can decide."
)
HELD_REMOTE_MESSAGE = "[SYSTEM] held for approval; queue it only after the operator approves."


class CommandPipeline:
    """Run the shared guard preflight for one intent command.

    Args:
        worker: Worker-like object exposing the scope, deny, sudo, binary,
            guard, activity and approval collaborators.
    """

    def __init__(self, worker: Any) -> None:
        self.worker = worker

    def preflight(
        self,
        intent: Any,
        command: str,
        *,
        target: str = "",
        check_binary: bool = False,
        source: str = SIDE_CHANNEL_SOURCE,
        label: str = SIDE_CHANNEL_LABEL,
        held_message: str = HELD_FOREGROUND_MESSAGE,
    ) -> str:
        """Return refusal text for one command, or an empty string when allowed.

        Args:
            intent: Intent issuing the command.
            command: Command line to validate.
            target: Optional explicit target; defaults to the intent target.
            check_binary: Whether local binary availability must be checked.
            source: Guard source label recorded in the audit trail.
            label: Activity label shown in the tool record.
            held_message: Refusal text when an approval-required command is not
                auto-approved.

        Returns:
            Refusal text, or an empty string when the command may proceed.
        """
        worker = self.worker
        resolved = str(target or worker._target_for(intent) or "")
        if resolved and not worker._scope_allows_target(resolved):
            return "[SYSTEM] blocked by scope policy: target outside authorized scope."
        denied = worker._denied(command)
        if denied:
            return f"[SYSTEM] blocked by deny constraint '{denied}'."
        if source != REMOTE_BEACON_SOURCE:
            host_refusal_fn = getattr(worker, "_host_command_refusal", None)
            if callable(host_refusal_fn):
                host_refusal = str(host_refusal_fn(intent, command, resolved) or "")
                if host_refusal:
                    worker.activity.emit(
                        worker.name,
                        "host-exec",
                        f"local-command guard: {host_refusal[:220]}",
                        intent_id=intent.node_id,
                    )
                    return f"[SYSTEM] blocked by host-command guard: {host_refusal}"
        sudo_ok, _sudo_reason = worker._sudo_guard(intent, command)
        if not sudo_ok:
            return "[SYSTEM] skipped: sudo requires a terminal and this loop is unattended."
        if check_binary:
            gap = worker._missing_tool(command)
            if gap:
                return f"[SYSTEM] skipped: binary '{gap}' is not installed."
        decision = worker.guard.check("Bash", command, source=source, intent_id=intent.node_id)
        worker.activity.emit(
            worker.name,
            "tool",
            f"[{decision['action']}] ({label}) {command[:200]}",
            intent_id=intent.node_id,
            tool_use_id=str(decision.get("tool_use_id", "")),
        )
        if decision["action"] == "deny":
            return f"[SYSTEM] blocked by guard: {decision.get('reason', 'denied')}."
        if decision["action"] == "ask":
            human_only = bool(decision.get("human_only"))
            auto_approve = False if human_only else bool(worker._auto_approve(command))
            action = fast_path_action(
                "ask",
                human_only,
                turbo=worker._turbo_enabled(),
                auto_approve=auto_approve,
            )
            if action != "allow":
                return held_message
        return ""


__all__ = [
    "CommandPipeline",
    "HELD_FOREGROUND_MESSAGE",
    "HELD_REMOTE_MESSAGE",
    "REMOTE_BEACON_LABEL",
    "REMOTE_BEACON_SOURCE",
    "SIDE_CHANNEL_LABEL",
    "SIDE_CHANNEL_SOURCE",
]
