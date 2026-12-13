"""Thin execution adapter over :mod:`modules.emulation_runner`.

One place decides how an emulation request is executed, so the CLI, the
C2 blueprint and the loop selector never reimplement resolution,
platform filtering or outcome publication.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any


class EmulationExecutor:
    """Execute Atomic emulation through the single runner contract."""

    def __init__(self, runner: Any = None) -> None:
        """Bind an optional runner (tests inject a fake)."""
        self._runner = runner

    def runner(self) -> Any:
        """Return the bound runner or build the default one lazily."""
        if self._runner is None:
            from modules.emulation_runner import EmulationRunner

            self._runner = EmulationRunner()
        return self._runner

    def emulate(
        self,
        target: str,
        techniques: list[str] | None = None,
        playbook: str = "",
        platform: str = "linux",
        lhost: str = "127.0.0.1",
        per_technique: int = 1,
        include_manual: bool = False,
        dry_run: bool = False,
        executor: Callable[[str], str] | None = None,
        exploits_dir: Path | str | None = None,
        scan_dir: Path | str | None = None,
    ) -> dict[str, Any]:
        """Run techniques or a playbook and return the normalized report.

        Args:
            target: Victim address.
            techniques: Technique ids (playbook supplies them when empty).
            playbook: APT playbook key.
            platform: Atomic platform filter.
            lhost: Attacker address for shell primitives.
            per_technique: Tests per technique (1-3).
            include_manual: Execute manual-executor tests.
            dry_run: Resolve commands without executing.
            executor: Optional command executor replacing the shell primitive.
            exploits_dir: Exploit catalogue directory for the shell opener.
            scan_dir: Sessions directory override.

        Returns:
            Report mapping with normalized results and the staged path.
        """
        return self.runner().run(
            target,
            techniques=list(techniques or []),
            playbook=playbook,
            platform=platform,
            lhost=lhost,
            per_technique=per_technique,
            include_manual=include_manual,
            dry_run=dry_run,
            executor=executor,
            exploits_dir=exploits_dir,
            scan_dir=scan_dir,
        )


__all__ = ["EmulationExecutor"]
