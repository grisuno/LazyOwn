"""Centralized safe command execution for the LazyOwn framework.

Contract: replaces all ``os.system()`` and ``subprocess.run(shell=True)``
call sites with a single, audited, default-deny execution path.

Invariants:

1. ``safe_system`` never passes user-controlled strings to a shell.
2. ``safe_run_argv`` always uses ``shell=False``.
3. ``safe_run_shell`` requires explicit ``allow=True`` plus a reason.
4. ``safe_clear_screen`` uses the terminal capability query, never os.system.
5. ``validate_url`` rejects shell metacharacters in URLs before git clone.
6. ``safe_git_clone`` uses subprocess list-form, never os.system.
7. ``safe_ip_display`` parses ``ip`` output in Python, never via shell pipes.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path

log = logging.getLogger("core.safe_exec")

_KILL_GRACE_SECONDS = 2.0
_VECTOR_CHILD_ENV = "LAZYOWN_VECTOR_CHILD"


def _new_session_enabled() -> bool:
    """Return whether a child must become its own process-group leader.

    A vector worker (spawned by the coverage engine) is already a
    process-group leader. Its shell children must stay in that group so
    the parent's single ``killpg`` reaches the whole tree; creating a
    nested session would hide them from the outer kill.

    Returns:
        True when the child should call ``setsid``.
    """
    if sys.platform == "win32":
        return False
    return os.environ.get(_VECTOR_CHILD_ENV) != "1"


_URL_SAFE_PATTERN = re.compile(r"^https?://[a-zA-Z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$")

_SHELL_META_PATTERN = re.compile(r"[;&|`$(){}!><*?~#`'\"\\\n\r]")

_SHELL_SYNTAX_PATTERN = re.compile(r"[;|`$(){}*?\[\]~<>\n\r]")

_MAX_COMMAND_LENGTH = 8192

_CLEAR_COMMANDS = {
    "linux": ["tput", "reset"],
    "darwin": ["tput", "reset"],
}


class CommandInjectionError(PermissionError):
    """Raised when a command contains shell metacharacters."""


class UrlValidationError(PermissionError):
    """Raised when a URL contains shell metacharacters."""


def needs_shell(command: str) -> bool:
    """Return True when a command string needs a shell to be interpreted.

    A command that only carries a program and its arguments runs with
    ``shlex.split`` and ``shell=False``. Redirections, pipes, command
    chaining, substitutions, globs, and tilde expansion need a shell.

    Args:
        command: The command string to inspect.
    Returns:
        True when the command must run through ``bash -c``.
    """
    if "&&" in command:
        return True
    return bool(_SHELL_SYNTAX_PATTERN.search(command))


def _resolve_executable(program: str, cwd: str | None = None) -> str:
    """Resolve a program name or path to an executable on PATH.

    Args:
        program: Program name or relative/absolute path.
        cwd: Optional working directory used for relative paths.

    Returns:
        Resolved executable path.

    Raises:
        CommandInjectionError: If the program contains control characters.
        ValueError: If the program name is empty.
        FileNotFoundError: If no executable matches.
    """
    text = str(program or "").strip()
    if not text:
        raise ValueError("program name must not be empty")
    if any(char in text for char in ("\x00", "\n", "\r")):
        raise CommandInjectionError("Control character in program name rejected")
    lookup = text
    if cwd and not os.path.isabs(text) and (os.sep in text or (os.altsep and os.altsep in text)):
        lookup = os.path.join(cwd, text)
    resolved = shutil.which(lookup)
    if not resolved:
        raise FileNotFoundError(f"executable not found: {text}")
    return resolved


def _env_launcher() -> str:
    """Return the absolute path of the fixed env launcher."""
    launcher = shutil.which("env")
    if not launcher:
        raise FileNotFoundError("env launcher not found")
    return launcher


def safe_system(command: str, *, reason: str = "") -> int:
    """Execute a fixed command string as argv without a shell.

    Rejects any command containing shell metacharacters that could
    indicate injection.

    Args:
        command: A fixed command string (no shell operators).
        reason: Audit justification.

    Returns:
        The exit code of the command.

    Raises:
        CommandInjectionError: If the command contains metacharacters.
        ValueError: If command is empty.
    """
    if not command or not command.strip():
        raise ValueError("command must not be empty")
    if _SHELL_META_PATTERN.search(command):
        raise CommandInjectionError(f"Shell metacharacters rejected in safe_system: {command[:80]}")
    log.debug("safe_system: %s reason=%s", command[:80], reason)
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise CommandInjectionError(f"Invalid command syntax: {exc}") from exc
    if not argv:
        raise ValueError("command must not be empty")
    result = safe_run_argv(argv, timeout=30)
    return result.returncode


def _kill_process_tree(process: subprocess.Popen, group: bool | None = None) -> None:
    """Force-kill a child's whole process group, then the child.

    Third-party children (scanners, shells) can ignore termination
    signals; killing the process group removes detachable grandchildren
    so a timed-out run leaves no orphans behind on the operator host.

    Args:
        process: Child process to terminate.
        group: Whether the child leads its own group. ``None`` uses the
            ambient session policy.
    """
    if process.poll() is not None:
        return
    kill_group = _new_session_enabled() if group is None else group
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if kill_group and process.pid:
            try:
                os.killpg(os.getpgid(process.pid), sig)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            process.send_signal(sig)
        except (ProcessLookupError, OSError):
            pass
        if sig is signal.SIGTERM:
            try:
                process.wait(timeout=_KILL_GRACE_SECONDS)
                return
            except subprocess.TimeoutExpired:
                continue


def _drain_pipe(stream, deadline: float) -> str:
    """Read whatever a pipe has buffered without blocking past a deadline.

    ``process.communicate()`` can block forever when a detached
    grandchild inherited the write end of the pipe. After the process
    group was killed, drain with non-blocking reads until the pipe
    reports EOF or the grace deadline expires.

    Args:
        stream: Text pipe (``process.stdout``/``stderr``) or None.
        deadline: Monotonic deadline for the drain.

    Returns:
        Decoded text already available on the pipe.
    """
    if stream is None:
        return ""
    try:
        fd = stream.fileno()
        os.set_blocking(fd, False)
    except (OSError, ValueError):
        return ""
    chunks: list[bytes] = []
    while time.monotonic() < deadline:
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            time.sleep(0.05)
            continue
        except OSError:
            break
        if not chunk:
            break
        chunks.append(chunk)
    try:
        return b"".join(chunks).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _communicate_group_managed(
    process: subprocess.Popen,
    timeout: float | None,
    input_data: str | None = None,
    group: bool | None = None,
) -> tuple[str, str]:
    """Communicate with a child and reap its whole process group on timeout.

    Args:
        process: Child process.
        timeout: Wall-clock limit; None waits forever.
        input_data: Optional stdin content (required when stdin is a pipe).
        group: Whether the child leads its own process group.

    Returns:
        ``(stdout, stderr)`` captured text.

    Raises:
        subprocess.TimeoutExpired: After the group was terminated; the
            exception carries whatever output was already captured.
    """
    try:
        return process.communicate(input=input_data, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_tree(process, group)
        deadline = time.monotonic() + _KILL_GRACE_SECONDS
        output = _drain_pipe(process.stdout, deadline)
        error = _drain_pipe(process.stderr, deadline)
        try:
            process.wait(timeout=_KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        raise subprocess.TimeoutExpired(
            process.args,
            timeout,
            output=output,
            stderr=error,
        ) from None


def safe_run_argv(
    argv: Sequence[str],
    *,
    timeout: float | None = None,
    capture_output: bool = True,
    check: bool = False,
    input_data: str | None = None,
    extra_env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    inherit_env: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Execute a command via subprocess without shell interpretation.

    Children always run in a dedicated session; a timeout terminates the
    whole process group so detached grandchildren never outlive their
    parent on the operator host.

    Args:
        argv: Program and arguments as a sequence. Must not be empty.
        timeout: Optional wall-clock timeout in seconds.
        capture_output: Whether to capture stdout and stderr.
        check: Whether to raise on non-zero exit.
        input_data: Optional stdin content.
        extra_env: Optional environment additions merged over the parent
            environment (values are verbatim overrides, never trimmed).
        cwd: Optional working directory for the child process.
        inherit_env: When False, start from an empty environment and use
            only ``extra_env``.

    Returns:
        CompletedProcess result.

    Raises:
        ValueError: If argv is empty.
    """
    if not argv:
        raise ValueError("argv must contain at least the program name")
    args = [str(arg) for arg in argv]
    for arg in args:
        if "\0" in arg:
            raise CommandInjectionError("Null byte in argument rejected")
    _resolve_executable(args[0], cwd=cwd)
    env_launcher = _env_launcher()
    log.debug("safe_run_argv: %s", args[0])
    env: dict[str, str] | None = None
    if extra_env is not None:
        env = dict(os.environ) if inherit_env else {}
        env.update({str(key): str(value) for key, value in extra_env.items()})
    elif not inherit_env:
        env = {}
    group = _new_session_enabled()
    process = subprocess.Popen(
        [env_launcher, *args],
        shell=False,
        executable=env_launcher,
        stdout=subprocess.PIPE if capture_output else None,
        stderr=subprocess.PIPE if capture_output else None,
        stdin=subprocess.PIPE if input_data is not None else None,
        text=True,
        start_new_session=group,
        env=env,
        cwd=cwd,
    )
    try:
        stdout, stderr = _communicate_group_managed(process, timeout, input_data, group)
    finally:
        if process.poll() is None:
            _kill_process_tree(process, group)
            process.communicate()
    result = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    if check and result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, argv, output=stdout, stderr=stderr)
    return result


_SHELL_OPERATOR_RE = re.compile(r"[|&;()<>`$*?~\n]")


def resolve_shell_policy(command: str) -> tuple[Sequence[str] | str, bool]:
    """Split one command string into (argv, use_shell) by operator policy.

    Commands without shell operators run as list-form argv with
    ``shell=False`` (quoting-safe, no interpretation); anything with an
    operator — pipes/redirects, but also ``$`` (env expansion), ``*``
    and ``?`` (globs) and ``~`` (home expansion) — needs the shell so
    operator-typed lines keep their bash semantics. The shell path is
    auditable: every activation logs a debug line with the command
    head. Null bytes and oversized commands are rejected before any
    execution decision.

    Args:
        command: Raw command string (operator-authored).

    Returns:
        ``(argv, use_shell)``: list-form argv plus ``use_shell=False``,
        or the raw string plus ``use_shell=True``. Empty input yields
        ``([], False)``.

    Raises:
        CommandInjectionError: Null byte in the command.
        ValueError: Empty or oversized command.
    """
    text = str(command or "")
    if "\x00" in text:
        raise CommandInjectionError("Null byte in command rejected")
    if len(text) > _MAX_COMMAND_LENGTH:
        raise ValueError(f"command exceeds {_MAX_COMMAND_LENGTH} chars")
    if not text.strip():
        return [], False
    if _SHELL_OPERATOR_RE.search(text):
        log.debug("shell policy: shell=True for operator command: %s", text[:120])
        return text, True
    argv = shlex.split(text)
    return argv, False


def safe_run_shell(
    command: str,
    *,
    allow: bool = False,
    reason: str = "",
    timeout: float | None = None,
    cwd: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a command through the shell, gated by policy.

    The child runs in a dedicated session; a timeout terminates the whole
    process group, so a misbehaving third-party child that ignores
    termination signals leaves no orphans behind.

    Args:
        command: The shell command to run.
        allow: Must be True to execute.
        reason: Free-text justification.
        timeout: Optional wall-clock timeout.
        cwd: Optional working directory, preserves caller behaviour.

    Returns:
        CompletedProcess result.

    Raises:
        PermissionError: When allow is not True.
        ValueError: When allow is True but reason is empty.
    """
    if not allow:
        raise PermissionError("safe_run_shell requires allow=True with a reason")
    if not reason or not reason.strip():
        raise ValueError("safe_run_shell requires a non-empty reason")
    if not command or not command.strip():
        raise ValueError("command must not be empty")
    if "\x00" in command:
        raise ValueError("command must not contain null bytes")
    if len(command) > _MAX_COMMAND_LENGTH:
        raise ValueError(f"command exceeds {_MAX_COMMAND_LENGTH} chars")
    log.debug("safe_run_shell: %s reason=%s", command[:80], reason)
    group = _new_session_enabled()
    process = subprocess.Popen(
        ["/bin/sh", "-c", command],
        shell=False,
        executable="/bin/sh",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        start_new_session=group,
    )
    try:
        stdout, stderr = _communicate_group_managed(process, timeout, group=group)
    finally:
        if process.poll() is None:
            _kill_process_tree(process, group)
            process.communicate()
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def safe_clear_screen() -> None:
    """Clear the terminal screen without using os.system.

    Uses tput reset via subprocess list-form, falling back to
    ANSI escape sequences when tput is unavailable.
    """
    platform_key = sys.platform
    cmd = _CLEAR_COMMANDS.get(platform_key, _CLEAR_COMMANDS["linux"])
    try:
        subprocess.run(cmd, capture_output=True, timeout=5, check=False)
    except FileNotFoundError:
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def validate_url(url: str) -> str:
    """Validate a URL string, rejecting shell metacharacters.

    Args:
        url: The URL to validate.

    Returns:
        The validated URL string.

    Raises:
        UrlValidationError: If the URL contains shell metacharacters
            or does not match the expected URL pattern.
        ValueError: If the URL is empty.
    """
    if not url or not url.strip():
        raise ValueError("URL must not be empty")
    url = url.strip()
    if _SHELL_META_PATTERN.search(url):
        raise UrlValidationError(f"Shell metacharacters rejected in URL: {url[:80]}")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise UrlValidationError(f"URL scheme must be http or https, got: {parsed.scheme}")
    if not parsed.netloc:
        raise UrlValidationError("URL must have a valid hostname")
    return url


def safe_git_clone(
    repo_url: str,
    target_dir: str | Path,
    *,
    timeout: float = 120,
) -> subprocess.CompletedProcess[str]:
    """Clone a git repository safely using subprocess list-form.

    Never uses os.system. Validates the URL before execution.

    Args:
        repo_url: The git repository URL (http/https only).
        target_dir: The target directory path.
        timeout: Clone timeout in seconds.

    Returns:
        CompletedProcess result.

    Raises:
        UrlValidationError: If the URL is invalid.
    """
    validated_url = validate_url(repo_url)
    target = str(target_dir)
    log.info("safe_git_clone: %s -> %s", validated_url, target)
    return subprocess.run(
        ["git", "clone", validated_url, target],
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def safe_ip_show(interface: str = "scope global") -> list[dict[str, str]]:
    """Parse IP addresses from ``ip show`` output in Python.

    Replaces shell pipes like ``ip a show ... | awk | grep | cut``.

    Args:
        interface: The ip show filter argument.

    Returns:
        List of dicts with 'interface' and 'address' keys.
    """
    allowed_tokens = {"scope", "global", "up", "-o", "-4", "-6"}
    parts = shlex.split(interface)
    if any(part not in allowed_tokens for part in parts):
        raise CommandInjectionError(f"Unexpected ip filter token: {interface[:80]}")
    argv = ["ip", "a", "show"] + parts
    try:
        result = safe_run_argv(argv, timeout=5)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    entries: list[dict[str, str]] = []
    current_iface = ""
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped and stripped[0].isdigit() and ":" in stripped:
            parts = stripped.split(":", 2)
            if len(parts) >= 2:
                current_iface = parts[1].strip().rstrip("@")
        elif stripped.startswith("inet ") and current_iface:
            addr_part = stripped.split()[1]
            addr = addr_part.split("/")[0]
            entries.append({"interface": current_iface, "address": addr})
    return entries


def safe_find_tool(name: str) -> str | None:
    """Find a tool on PATH using shutil.which.

    Replaces hardcoded paths like ``/usr/local/bin/go``.

    Args:
        name: The executable name to find.

    Returns:
        Absolute path to the tool, or None if not found.
    """
    import shutil

    return shutil.which(name)


def safe_file_read(path: str | Path, *, max_bytes: int = 10 * 1024 * 1024) -> str:
    """Read a file safely with a size limit.

    Args:
        path: File path to read.
        max_bytes: Maximum bytes to read.

    Returns:
        File contents as string.

    Raises:
        ValueError: If the file exceeds max_bytes.
        FileNotFoundError: If the file does not exist.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")
    size = p.stat().st_size
    if size > max_bytes:
        raise ValueError(f"File {path} is {size} bytes, exceeds limit {max_bytes}")
    return p.read_text(encoding="utf-8")


__all__ = [
    "CommandInjectionError",
    "UrlValidationError",
    "safe_system",
    "safe_run_argv",
    "safe_run_shell",
    "safe_clear_screen",
    "validate_url",
    "safe_git_clone",
    "safe_ip_show",
    "safe_find_tool",
    "safe_file_read",
]
