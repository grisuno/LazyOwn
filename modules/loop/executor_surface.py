"""Surface-aware command dispatcher for the autonomous-loop executor.

The loop executor has three historical paths (custom tools, LazyOwn cmd2
verbs and raw bash). This module owns the explicit model-chosen surfaces:
``lazyown`` routes one cmd2 verb through ``execute_shell_verb`` (or the
per-task sandbox), and ``shell`` parses one external argv line and runs it
with ``shell=False``. Ordinary auto dispatch preserves existing behavior for
deterministic steps and tests.
"""

from __future__ import annotations

from collections.abc import Callable


class ExecutorSurface:
    """Dispatch one loop command on its resolved execution surface."""

    def __init__(
        self,
        shell,
        *,
        stream: Callable[[str], None],
        cancelled: dict,
        verb_timeout: float,
        auto_pwn_timeout: float,
        resolve_alias: Callable[[str], str],
        sandbox_task_id: str = "",
        sandbox_image: str = "",
    ) -> None:
        """Bind executor collaborators.

        Args:
            shell: Live LazyOwn shell for cmd2 verbs (or None).
            stream: Operator stream callback.
            cancelled: Mutable cancellation flag dict.
            verb_timeout: Default command timeout seconds.
            auto_pwn_timeout: Extended timeout for ``auto_pwn``.
            resolve_alias: Alias resolver for the live shell.
            sandbox_task_id: Optional per-task sandbox id for cmd2 verbs.
            sandbox_image: Sandbox container image override.
        """
        self.shell = shell
        self.stream = stream
        self.cancelled = cancelled
        self.verb_timeout = verb_timeout
        self.auto_pwn_timeout = auto_pwn_timeout
        self.resolve_alias = resolve_alias
        self.sandbox_task_id = sandbox_task_id
        self.sandbox_image = sandbox_image

    def _timeout(self, command: str, surface: str) -> float:
        """Return the command timeout, extended for auto_pwn."""
        timeout = self.verb_timeout
        if surface != "shell" and self.resolve_alias(command).startswith("auto_pwn"):
            return max(timeout, self.auto_pwn_timeout)
        return timeout

    def _run_sandbox(self, text: str, timeout: float) -> str:
        """Run a routable command inside the per-task sandbox."""
        try:
            from modules.lazy_sandbox import exec_command as _sandbox_exec

            self.stream(f"[sandbox] {text[:200]}")
            return _sandbox_exec(self.sandbox_task_id, text, timeout_sec=timeout, image=self.sandbox_image)
        except Exception as exc:
            return f"execution failed: {exc}"

    def dispatch(self, command: str, surface: str = "") -> str:
        """Execute one command on the requested surface.

        Args:
            command: Command line.
            surface: Optional explicit ``lazyown`` or ``shell`` surface; empty
                preserves the historical auto dispatch path.

        Returns:
            Captured output or an execution-error/refusal transcript line.
        """
        text = str(command or "")
        if self.cancelled.get("flag"):
            return "execution failed: cancelled by operator"
        resolved_surface = str(surface or "").strip().lower()
        install_argv: tuple[str, ...] = ()
        if resolved_surface in ("lazyown", "shell", "install"):
            from modules.loop.command_surface import resolve_command

            decision = resolve_command(text, resolved_surface)
            if not decision.ok:
                return f"execution failed: {decision.blocked}"
            text = decision.command
            resolved_surface = decision.surface
            if resolved_surface == "install":
                install_argv = tuple(decision.argv)
        self.stream(f">>> {text[:200]}")
        verb_timeout = self._timeout(text, resolved_surface)
        if resolved_surface == "shell":
            from modules.auto_registry import execute_argv_streaming
            from modules.loop.command_surface import shell_argv

            argv, refusal = shell_argv(text)
            if refusal:
                return f"execution failed: shell surface refused: {refusal}"
            return execute_argv_streaming(argv, on_output=self.stream, timeout_sec=verb_timeout)
        if resolved_surface == "install":
            from modules.auto_registry import execute_argv_streaming

            return execute_argv_streaming(list(install_argv), on_output=self.stream, timeout_sec=verb_timeout)
        if resolved_surface == "lazyown":
            if text.startswith("custom tool "):
                try:
                    from modules.custom_tools import run_custom_tool_line

                    return run_custom_tool_line(text, on_output=self.stream)
                except Exception as exc:
                    return f"execution failed: {exc}"
            try:
                from modules.auto_registry import execute_shell_verb, is_routable_command
            except Exception as exc:
                return f"execution failed: {exc}"
            if self.shell is None or not is_routable_command(text):
                return (
                    "execution failed: LazyOwn verb needs a shell context "
                    f"(run via auto_loop or lazy_loop from the shell): {text[:120]}"
                )
            if self.sandbox_task_id:
                return self._run_sandbox(text, verb_timeout)
            try:
                return execute_shell_verb(self.shell, text, timeout_sec=verb_timeout, on_output=self.stream)
            except Exception as exc:
                return f"execution failed: {exc}"
        if text.startswith("custom tool "):
            try:
                from modules.custom_tools import run_custom_tool_line

                return run_custom_tool_line(text, on_output=self.stream)
            except Exception as exc:
                return f"execution failed: {exc}"
        try:
            from modules.auto_registry import execute_shell_verb, execute_streaming, is_routable_command
        except Exception as exc:
            return f"execution failed: {exc}"
        if self.shell is not None and is_routable_command(text):
            if self.sandbox_task_id:
                return self._run_sandbox(text, verb_timeout)
            try:
                return execute_shell_verb(self.shell, text, timeout_sec=verb_timeout, on_output=self.stream)
            except Exception as exc:
                return f"execution failed: {exc}"
        return execute_streaming(text, on_output=self.stream, timeout_sec=verb_timeout)


__all__ = ["ExecutorSurface"]
