"""Process and subprocess utilities for the LazyOwn framework.

Extracted from ``utils.py`` — command execution, binary/package detection,
sudo escalation, virtualenv activation.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from core.console import (
    BRIGHT_BLACK,
    RESET,
    YELLOW,
    print_error,
    print_msg,
    print_warn,
)
from core.hardening import terminal_env
from core.safe_exec import needs_shell
from core.text import redact_command_line
from core.validators import check_rhost


def check_go_tool_installed(tool_name: str) -> bool:
    """Check if a Go tool binary is installed and runnable.

    Args:
        tool_name: Name of the binary to check.

    Returns:
        True if the tool responds with a zero exit code to ``help``.
    """
    try:
        process = subprocess.run(
            [tool_name, "help"],
            capture_output=True,
            check=False,
        )
        return process.returncode == 0
    except FileNotFoundError:
        return False


def is_binary_present(binary_name: str) -> bool:
    """Check whether binary is on ``PATH``.

    Uses ``shutil.which`` — no shell spawning, no injection surface.

    Args:
        binary_name: Name of the binary.

    Returns:
        True if found on PATH.
    """
    return shutil.which(binary_name) is not None


def handle_multiple_rhosts(func: Callable) -> Callable:
    """Decorator that iterates over a list of remote hosts.

    Wraps a shell method so it runs against each host in
    ``self.params["rhost"]``.  The original host is restored after
    each iteration.

    Args:
        func: The method to wrap.

    Returns:
        The decorated wrapper.
    """

    def wrapper(self, *args: Any, **kwargs: Any) -> None:
        rhosts = self.params["rhost"]
        if isinstance(rhosts, str):
            rhosts = [rhosts]
        for rhost in rhosts:
            if not check_rhost(rhost):
                continue
            original_rhost = self.params["rhost"]
            self.params["rhost"] = rhost
            func(self, *args, **kwargs)
            self.params["rhost"] = original_rhost

    return wrapper


def check_sudo() -> None:
    """Re-launch the script with ``sudo`` if not already root.

    Exits the current process and replaces it with a sudo invocation.
    """
    if os.geteuid() != 0:
        print_warn("This script requires superuser permissions. Relaunching with sudo...")
        args = ["sudo", sys.executable] + sys.argv
        os.execvpe("sudo", args, os.environ)  # noqa: S606


def is_package_installed(package_name: str) -> bool:
    """Check whether a Python package is importable.

    Args:
        package_name: Name of the package (e.g. ``requests``).

    Returns:
        True if ``importlib.util.find_spec`` succeeds.
    """
    return importlib.util.find_spec(package_name) is not None


RUN_COMMAND_STATUS_MIN_SECONDS = 1.0
_RUN_COMMAND_MAX_DISPLAY = 80
RUN_COMMAND_MAX_OUTPUT_CHARS = 1_048_576
_RUN_COMMAND_TRUNCATION_NOTE = "\n[... output truncated ...]\n"


def _print_run_command_status(command: str, elapsed: float, exit_code: int | None) -> None:
    """Print a dim completion line (elapsed time + exit code) after a run.

    Only shown on interactive terminals and only when the command took long
    enough to matter (``RUN_COMMAND_STATUS_MIN_SECONDS``) or reported a
    non-zero exit, so quick aliases stay silent while long scans and failed
    tools always leave a visible trace. Never touches the returned output.
    """
    try:
        if not sys.stdout.isatty():
            return
        if elapsed < RUN_COMMAND_STATUS_MIN_SECONDS and exit_code in (0, None):
            return
        label = command
        if len(label) > _RUN_COMMAND_MAX_DISPLAY:
            label = label[: _RUN_COMMAND_MAX_DISPLAY - 1] + "…"
        code = "interrupted" if exit_code is None else f"exit={exit_code}"
        color = BRIGHT_BLACK if exit_code in (0, None) else YELLOW
        sys.stdout.write(f"{color}[done] {label}  {code}  {elapsed:.1f}s{RESET}\n")
        sys.stdout.flush()
    except Exception as exc:
        logging.getLogger(__name__).debug("run-command status line skipped: %s", exc)


def run_command(command: str, timeout: float | None = None) -> str:
    """Run a command, streaming output in real time.

    Uses ``subprocess.Popen`` to execute ``command``, printing stdout and
    stderr as they arrive and returning the complete output string.

    stderr is drained on a worker thread so a chatty process writing to
    stderr while stdout is quiet can never deadlock the read loop.

    Args:
        command: The command string to execute.
        timeout: Optional per-command timeout in seconds. When exceeded the
            process is killed and the partial output is returned.

    Returns:
        Combined stdout + stderr output, in arrival order as the two
        streams were read.

    Deprecated:
        Prefer :class:`modules.command_executor.CommandExecutor` (the
        policy/tee layer) for new streaming call sites and
        :func:`core.safe_exec.safe_run_argv` when output should be
        captured silently. This runner stays because it backs the
        ``utils.run_command`` shell helper consumed across the CLI.
    """
    output = ""
    command_tokens = ["bash", "-c", command] if needs_shell(command) else shlex.split(command)
    start_time = time.monotonic()
    exit_code: int | None = None
    process = None
    try:
        process = subprocess.Popen(
            command_tokens,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            env=terminal_env(),
            start_new_session=True,
        )
    except FileNotFoundError:
        print_error(f"Command not found: {command_tokens[0] if command_tokens else command}")
        _print_run_command_status(command, time.monotonic() - start_time, 127)
        return output

    combined: list[str] = []
    combined_lock = threading.Lock()
    capture_state = {"chars": 0, "truncated": False}

    def _record(line: str) -> None:
        with combined_lock:
            if not capture_state["truncated"]:
                room = RUN_COMMAND_MAX_OUTPUT_CHARS - capture_state["chars"]
                if room <= 0:
                    combined.append(_RUN_COMMAND_TRUNCATION_NOTE)
                    capture_state["truncated"] = True
                elif len(line) > room:
                    combined.append(line[:room])
                    combined.append(_RUN_COMMAND_TRUNCATION_NOTE)
                    capture_state["chars"] = RUN_COMMAND_MAX_OUTPUT_CHARS
                    capture_state["truncated"] = True
                else:
                    combined.append(line)
                    capture_state["chars"] += len(line)
        sys.stdout.write(line)

    def _drain_stderr() -> None:
        if process is None or process.stderr is None:
            return
        for line in iter(process.stderr.readline, ""):
            _record(line)
        sys.stdout.flush()

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()
    try:
        if process.stdout is not None:
            for line in iter(process.stdout.readline, ""):
                _record(line)
        stderr_thread.join()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            print_error(f"Command timed out: {command}")
    except KeyboardInterrupt:
        process.terminate()
        print_warn("\n[Interrupted] Process terminated")
        process.wait()
    finally:
        exit_code = process.returncode
        output = "".join(combined)
        _print_run_command_status(command, time.monotonic() - start_time, exit_code)
        _notify_command_observers(command, exit_code)
        _notify_execution_observers(command, exit_code, output)
    return output


_COMMAND_OBSERVERS: list[Callable[[str, int | None], None]] = []


def register_command_observer(observer: Callable[[str, int | None], None]) -> Callable[[], None]:
    """Subscribe a sink to every executed command (command, exit_code).

    Lets upper layers (SIEM telemetry, audit) observe execution without
    the bottom layer importing them — the composition root registers
    its hooks at boot.

    Args:
        observer: Callable invoked as ``observer(command, exit_code)``
            after every command; exceptions from observers are logged
            and swallowed (telemetry must not break execution).

    Returns:
        An unsubscribe callable.
    """

    def _unsubscribe() -> None:
        try:
            _COMMAND_OBSERVERS.remove(observer)
        except ValueError:
            pass

    _COMMAND_OBSERVERS.append(observer)
    return _unsubscribe


def _notify_command_observers(command: str, exit_code: int | None) -> None:
    """Fan a finished command out to the registered observers.

    Never raises: telemetry must not break command execution.

    Args:
        command: Command line that ran.
        exit_code: Exit status of the process.
    """
    safe_command = redact_command_line(command)
    for observer in list(_COMMAND_OBSERVERS):
        try:
            observer(safe_command, exit_code)
        except Exception as exc:
            logging.getLogger(__name__).debug("command observer skipped: %s", exc)


_EXECUTION_OBSERVERS: list[Callable[[str, int | None, str], None]] = []


def register_execution_observer(observer: Callable[[str, int | None, str], None]) -> Callable[[], None]:
    """Subscribe a sink to every executed command and its captured output.

    Args:
        observer: Callable invoked as ``observer(command, exit_code, output)``
            after every command; exceptions from observers are logged and
            swallowed.

    Returns:
        An unsubscribe callable.
    """

    def _unsubscribe() -> None:
        try:
            _EXECUTION_OBSERVERS.remove(observer)
        except ValueError:
            pass

    _EXECUTION_OBSERVERS.append(observer)
    return _unsubscribe


def _notify_execution_observers(command: str, exit_code: int | None, output: str) -> None:
    """Fan a finished command out to rich execution-ledger observers.

    Args:
        command: Command line that ran.
        exit_code: Exit status of the process.
        output: Captured combined output.
    """
    safe_command = redact_command_line(command)
    safe_output = redact_command_line(output)[:RUN_COMMAND_MAX_OUTPUT_CHARS]
    for observer in list(_EXECUTION_OBSERVERS):
        try:
            observer(safe_command, exit_code, safe_output)
        except Exception as exc:
            logging.getLogger(__name__).debug("execution observer skipped: %s", exc)


def ensure_tmux_session(session_name: str) -> None:
    """Create a tmux session if it does not already exist.

    Args:
        session_name: Name for the tmux session.
    """
    result = subprocess.run(
        ["tmux", "has-session", "-t", session_name],
        capture_output=True,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        subprocess.run(
            ["tmux", "new-session", "-d", "-s", session_name],
            check=False,
        )


def activate_server(httpd: Any, url: str, lhost: str) -> None:
    """Start an HTTP server and print the serving URL.

    Args:
        httpd: An HTTPServer instance with a ``serve_forever`` method.
        url: URL path for the server.
        lhost: Listening host address.
    """
    print(f"[+] Serving HTTP on {lhost} on {url}")
    print_msg("Server started. Press Ctrl+C to stop.")
    httpd.serve_forever()


__all__ = [
    "check_go_tool_installed",
    "is_binary_present",
    "handle_multiple_rhosts",
    "check_sudo",
    "is_package_installed",
    "run_command",
    "ensure_tmux_session",
    "activate_server",
]
