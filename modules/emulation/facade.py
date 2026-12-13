"""Single source of truth for adversarial-emulation workflows.

``EmulationService`` composes the existing contracts (operation lifecycle,
fact-based planner, TTP coverage, Atomic execution) behind one API that the
cmd2 CLI, the C2 Flask blueprint and the auto_loop selector all consume.
Adding a surface is adding a caller, never a second implementation.

Configuration comes from ``modules.orchestrator_config.emulation_config()``
(``orchestrator.emulation`` in the YAML profile or payload), so every
knob is administered from the lazy orchestrator.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}


class EmulationService:
    """Cohesive facade over operations, planning, coverage and execution."""

    def __init__(
        self,
        operations: Any = None,
        planner: Any = None,
        coverage: Any = None,
        executor: Any = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        """Bind collaborators (lazy defaults keep construction side-effect free)."""
        self._operations = operations
        self._planner = planner
        self._coverage = coverage
        self._executor = executor
        self._config = config

    # ------------------------------------------------------------------
    # Lazy collaborators
    # ------------------------------------------------------------------

    def config(self) -> dict[str, Any]:
        """Return the resolved ``orchestrator.emulation`` settings."""
        if self._config is None:
            from modules.orchestrator_config import emulation_config

            self._config = emulation_config()
        return self._config

    def operations(self) -> Any:
        """Return the operation manager."""
        if self._operations is None:
            from modules.operation import get_manager

            self._operations = get_manager()
        return self._operations

    def planner(self, api_key: str = "") -> Any:
        """Return the fact-based planner (LLM tie-break only when enabled)."""
        if self._planner is None:
            from modules.planner import get_planner

            key = api_key if self.config().get("planner_llm_tiebreak") else ""
            self._planner = get_planner(api_key=key)
        return self._planner

    def coverage(self) -> Any:
        """Return the TTP coverage matrix, refreshed from operations on disk."""
        if self._coverage is None:
            from modules.ttp_coverage import get_coverage

            self._coverage = get_coverage()
        self._coverage.rebuild_from_operations()
        return self._coverage

    def executor(self) -> Any:
        """Return the Atomic execution adapter."""
        if self._executor is None:
            from modules.emulation.executor import EmulationExecutor

            self._executor = EmulationExecutor()
        return self._executor

    # ------------------------------------------------------------------
    # Operation lifecycle
    # ------------------------------------------------------------------

    def create_operation(self, name: str, target: str, apt_name: str = "", description: str = "") -> Any:
        """Create a planned operation and return it."""
        return self.operations().create(name=name, target=target, apt_name=apt_name, description=description)

    def plan_operation(self, op_id: str, playbook_yaml_path: str | None = None) -> Any:
        """Populate an operation's steps from a playbook YAML or MITRE derive."""
        op = self.operations().get(op_id)
        if op is None:
            raise ValueError(f"operation {op_id} not found")
        return self.operations().plan_from_apt(op, playbook_yaml_path=playbook_yaml_path)

    def start_operation(self, op_id: str, executor: Callable[[str, str], str] | None = None) -> Any:
        """Start or resume an operation (dry-run executor when omitted)."""
        return self.operations().start(op_id, executor=executor)

    def pause_operation(self, op_id: str) -> Any:
        """Pause one operation."""
        return self.operations().pause(op_id)

    def resume_operation(self, op_id: str) -> Any:
        """Resume one paused operation."""
        return self.operations().resume(op_id)

    def stop_operation(self, op_id: str) -> Any:
        """Stop one operation."""
        return self.operations().stop(op_id)

    def status(self, op_id: str) -> dict:
        """Return the status mapping of one operation."""
        return self.operations().status(op_id)

    def report(self, op_id: str) -> str:
        """Return the post-mortem report text of one operation."""
        return self.operations().report(op_id)

    def timeline(self, op_id: str) -> list[dict]:
        """Return the chronological events of one operation."""
        return self.operations().timeline(op_id)

    def list_operations(self) -> list:
        """Return every persisted operation."""
        return self.operations().list()

    # ------------------------------------------------------------------
    # Planning + coverage
    # ------------------------------------------------------------------

    def matrix(self) -> str:
        """Render the ATT&CK coverage matrix."""
        return self.coverage().matrix()

    def technique_status(self, technique_id: str) -> Any:
        """Return one technique's coverage row or None."""
        return self.coverage().status_by_id(technique_id)

    def next_candidates(self, target: str, max_candidates: int = 10, api_key: str = "") -> Any:
        """Return the ranked plan for a target."""
        return self.planner(api_key=api_key).plan(target, max_candidates=max_candidates)

    def risk_allowed(self, risk: str) -> bool:
        """Return whether a technique risk fits under the configured ceiling."""
        ceiling = _RISK_ORDER.get(str(self.config().get("risk_ceiling", "medium")), 1)
        return _RISK_ORDER.get(str(risk or "low").lower(), 0) <= ceiling

    # ------------------------------------------------------------------
    # Loop-facing step
    # ------------------------------------------------------------------

    def step(
        self,
        target: str,
        platform: str = "linux",
        lhost: str = "127.0.0.1",
        executor: Callable[[str], str] | None = None,
        dry_run: bool = False,
        api_key: str = "",
    ) -> dict[str, Any]:
        """Run the next best technique for a target (the auto_loop verb).

        Picks the highest-ranked candidate under the risk ceiling and
        executes it through the shared Atomic runner. When no candidate
        exists or the risk ceiling blocks all of them, returns a mapping
        with ``status`` explaining why nothing ran.

        Args:
            target: Authorized target address.
            platform: Atomic platform filter.
            lhost: Attacker address for shell primitives.
            executor: Optional command executor (the loop passes its own).
            dry_run: Resolve without executing.
            api_key: Optional LLM key for planner tie-breaks.

        Returns:
            Mapping with ``status`` (``executed``/``skipped``/``blocked``),
            the chosen ``technique``, the planner ``reason`` and the
            runner ``report`` when executed.
        """
        result = self.next_candidates(target, max_candidates=8, api_key=api_key)
        for candidate in result.candidates:
            if not self.risk_allowed(candidate.risk):
                continue
            report = self.executor().emulate(
                target,
                techniques=[candidate.technique_id],
                platform=platform,
                lhost=lhost,
                executor=executor,
                dry_run=dry_run,
            )
            try:
                self.coverage().add(
                    candidate.technique_id,
                    name=candidate.name,
                    tactic=candidate.tactic,
                    status="tested",
                )
            except Exception:
                pass
            return {
                "status": "executed",
                "technique": candidate.technique_id,
                "name": candidate.name,
                "risk": candidate.risk,
                "reason": result.rationale,
                "report": report,
            }
        return {
            "status": "blocked" if result.candidates else "skipped",
            "technique": "",
            "reason": result.rationale,
        }


def get_service() -> EmulationService:
    """Return a fresh :class:`EmulationService`."""
    return EmulationService()


__all__ = ["EmulationService", "get_service"]
