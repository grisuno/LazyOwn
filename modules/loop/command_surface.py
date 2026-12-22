"""Explicit LazyOwn-cmd2 versus external-shell command surfaces for the loop.

A model-authored worker command must state which surface runs it:

* ``lazyown`` — one LazyOwn cmd2 command (``apt_chain``, ``atomic_tests``,
  ``bot``, ...); its arguments are parsed by that command, never by a host
  shell.
* ``shell`` — one external program invocation (``nmap``, ``GetADUsers.py``,
  ``evil-winrm``, ...). The line is parsed into argv with ``shlex`` and run
  with ``shell=False``; shell operators, substitutions, wrappers and
  interpreter shells are refused so prompt injection in target output cannot
  turn one model-chosen probe into a host RCE chain.

The older automatic mode is preserved only for deterministic, non-model
commands. The worker tool boundary resolves every model command to an
explicit surface before execution. This is the LazyOwn-native port of
ARTEX's ``intercept/argv.go`` simple-command parsing and always-allow
denylist contracts.
"""

from __future__ import annotations

import os
import shlex
import shutil
from dataclasses import dataclass
from typing import Any

SURFACE_LAZYOWN = "lazyown"
SURFACE_SHELL = "shell"
SURFACE_INSTALL = "install"
SURFACE_AUTO = "auto"
SURFACES: tuple[str, ...] = (SURFACE_LAZYOWN, SURFACE_SHELL)
MAX_COMMAND_CHARS = 4000

_SURFACE_ALIASES = {
    "": SURFACE_AUTO,
    "auto": SURFACE_AUTO,
    "lazyown": SURFACE_LAZYOWN,
    "lazyown_cli": SURFACE_LAZYOWN,
    "cmd2": SURFACE_LAZYOWN,
    "cli": SURFACE_LAZYOWN,
    "cmd": SURFACE_LAZYOWN,
    "shell": SURFACE_SHELL,
    "os": SURFACE_SHELL,
    "argv": SURFACE_SHELL,
    "exec": SURFACE_SHELL,
    "install": SURFACE_INSTALL,
}
_LAZYOWN_PREFIXES = ("custom tool ", "lazy_addon ", "lazy_workspace ")

_HEADLESS_UNSAFE_VERBS: dict[str, str] = {
    "getadusers": "use LazyOwn verb 'getadusers_headless' (payload credentials) or surface='shell' with impacket-GetADUsers <domain>/<user> -dc-ip <target> -all",
    "evilwinrm": "use LazyOwn verb 'evilwinrm_headless' or surface='shell' with evil-winrm -i <target> -u <user> -p <password> -n (non-interactive flags)",
    "psexec_py": "use LazyOwn verb 'psexec_py_headless' or surface='shell' with impacket-psexec <target> <command>",
    "adgetpass": "use LazyOwn verb 'adgetpass_headless' with instance/entropy GUIDs, or supply all arguments to the interactive command",
    "ad_ldap_enum": "this LazyOwn verb ignores target flags and opens an interactive credential-file menu; use LazyOwn verb 'ad_ldap_enum_headless' or surface='shell' with python3 external/.exploit/ad_ldap_enum/ad-ldap-enum.py <domain>/<user>:<password>@<target> -o sessions/ad-ldap-enum_, or nxc ldap",
    "cme": "this LazyOwn verb only accepts action words (rid/shares/user/brute/hash) and ignores general flags; use LazyOwn verb 'cme_headless' or surface='shell' with nxc smb <target> ...",
    "ldapsearch": "this LazyOwn verb ignores passed flags and prompts for credentials; use LazyOwn verb 'ldapsearch_headless' or surface='shell' with ldapsearch -x -H ldap://<target> -D <user> -w <password> -b <base>, or nxc ldap",
    "msfconsole": "use a non-interactive LazyOwn verb (automsf/atomic_exploit) instead of the interactive console",
    "shell": "interactive operator shell is unavailable headless; use surface='shell' for one external program",
    "py": "interactive Python REPL is unavailable headless",
    "pyscript": "interactive Python script host is unavailable headless",
    "run_script": "interactive script host is unavailable headless",
    "form": "interactive operator form is unavailable headless",
    "addalias": "interactive alias editor is unavailable headless",
}

_SHELL_DENIED_HEADS = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "dash",
        "ksh",
        "fish",
        "csh",
        "tcsh",
        "ash",
        "mksh",
        "rbash",
        "pwsh",
        "powershell",
        "cmd",
        "python",
        "pypy",
        "ipython",
        "perl",
        "ruby",
        "irb",
        "node",
        "deno",
        "bun",
        "php",
        "lua",
        "luajit",
        "rscript",
        "tclsh",
        "wish",
        "expect",
        "awk",
        "gawk",
        "mawk",
        "nawk",
        "sed",
        "jshell",
        "osascript",
        "env",
        "command",
        "builtin",
        "exec",
        "eval",
        "source",
        ".",
        "nohup",
        "timeout",
        "nice",
        "ionice",
        "stdbuf",
        "setsid",
        "chroot",
        "unshare",
        "nsenter",
        "systemd-run",
        "su",
        "sudo",
        "doas",
        "pkexec",
        "runuser",
        "setpriv",
        "sg",
        "watch",
        "busybox",
        "toybox",
        "xargs",
        "parallel",
        "make",
        "gmake",
        "mapfile",
        "trap",
        "script",
        "find",
        "flock",
        "firejail",
        "bwrap",
        "proot",
        "proxychains",
        "torsocks",
        "vi",
        "vim",
        "nvim",
        "emacs",
        "less",
        "more",
        "man",
        "tmux",
        "npm",
        "npx",
        "pnpm",
        "yarn",
        "pip",
        "pipx",
        "uv",
        "poetry",
        "cargo",
        "go",
        "mvn",
        "gradle",
        "dotnet",
        "apt",
        "apt-get",
        "dpkg",
        "dnf",
        "yum",
        "rpm",
        "pacman",
        "apk",
    }
)

_UNQUOTED_CONTROL = frozenset({";", "&", "|", "<", ">", "`", "(", ")", "{", "}", "\n", "\r"})
_SHELL_META_HINT = "shell syntax is not interpreted on this surface"


@dataclass(frozen=True)
class SurfaceDecision:
    """Resolution result for one model command.

    Attributes:
        requested: Normalised requested surface (``auto``, ``lazyown`` or
            ``shell``), or ``invalid`` for an unknown value.
        surface: Resolved surface when not blocked (``lazyown``/``shell``).
        command: Original command text, stripped.
        head: Leading program/verb token.
        argv: Parsed argv for the ``shell`` surface.
        blocked: Model-facing refusal explanation; empty when allowed.
        note: Optional classification note for activity/audit.
    """

    requested: str
    surface: str
    command: str
    head: str
    argv: tuple[str, ...] = ()
    blocked: str = ""
    note: str = ""

    @property
    def ok(self) -> bool:
        """Return whether the decision may proceed."""
        return not self.blocked


def normalize_surface(value: Any) -> str:
    """Return the canonical surface name or ``invalid``.

    Args:
        value: Requested surface from a tool call.

    Returns:
        ``auto``, ``lazyown``, ``shell`` or ``invalid``.
    """
    key = str(value or "").strip().lower()
    return _SURFACE_ALIASES.get(key, "invalid")


def command_head(command: str) -> str:
    """Return the first token of a command line without raising.

    Args:
        command: Raw command string.

    Returns:
        Leading token, or empty string when the line has none.
    """
    text = str(command or "").strip()
    if not text:
        return ""
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    return tokens[0] if tokens else ""


def _allowlisted_install_recipe(command: str) -> bool:
    """Return whether a command is one reviewed installer allowlist recipe."""
    try:
        from modules.lazy_installer import TOOL_INSTALL

        allowed = {str(value or "").strip() for value in TOOL_INSTALL.values()}
    except Exception:
        return False
    return str(command or "").strip() in allowed


def _resolve_install(command: str, head: str, requested: str) -> SurfaceDecision:
    """Validate the reserved installer-recipe surface (allowlisted argv only)."""
    if not _allowlisted_install_recipe(command):
        return SurfaceDecision(
            requested,
            "",
            command,
            head,
            blocked=(
                "surface='install' is reserved for reviewed lazy_installer allowlist recipes; "
                "use surface='shell' or surface='lazyown' for ordinary commands"
            ),
        )
    syntax = _unquoted_control_error(command)
    if syntax:
        return SurfaceDecision(requested, "", command, head, blocked=f"install recipe refused: {syntax}")
    try:
        argv = tuple(shlex.split(command, posix=True))
    except ValueError as exc:
        return SurfaceDecision(requested, "", command, head, blocked=f"install recipe quoting invalid: {exc}")
    return SurfaceDecision(
        requested, SURFACE_INSTALL, command, head, argv=argv, note="allowlisted install recipe"
    )


def _known_lazyown(command: str, head: str) -> bool:
    """Return whether a command names a real LazyOwn cmd2/auto verb."""
    text = str(command or "").strip()
    if text.lower().startswith(_LAZYOWN_PREFIXES):
        return True
    low = str(head or "").strip().lower()
    if not low:
        return False
    try:
        from modules.auto_registry import is_shell_verb

        if is_shell_verb(low):
            return True
    except Exception:
        pass
    try:
        from modules.lazy_cli_bridge import is_cli_verb

        if is_cli_verb(low):
            return True
    except Exception:
        pass
    return False


def _known_lazyown_head(head: str) -> bool:
    """Return whether a head token is a LazyOwn verb even when disabled."""
    low = str(head or "").strip().lower()
    if not low:
        return False
    try:
        from modules.lazy_cli_bridge import is_cli_verb

        if is_cli_verb(low):
            return True
    except Exception:
        pass
    try:
        from modules.auto_registry import verbs

        return low in set(verbs())
    except Exception:
        return False


def _unquoted_control_error(text: str) -> str:
    """Return a refusal when text carries unquoted shell control syntax.

    The scanner honours single/double quotes and backslash escapes so a
    quoted LDAP filter or Windows command argument is not mistaken for shell
    syntax, while a real pipeline, list, redirect, substitution or newline
    is rejected before execution.
    """
    quote = ""
    escaped = False
    for char in text:
        if quote == "'":
            if char == "'":
                quote = ""
            continue
        if quote == '"':
            if escaped:
                escaped = False
                continue
            if char == "\\":
                escaped = True
                continue
            if char == '"':
                quote = ""
            continue
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char in ("'", '"'):
            quote = char
            continue
        if char in _UNQUOTED_CONTROL or char == "\x00" or ord(char) < 32:
            return f"contains unquoted shell syntax {char!r}; {_SHELL_META_HINT}"
        if char == "$":
            return f"contains shell expansion '$'; {_SHELL_META_HINT}"
    if quote:
        return "unterminated quote in command"
    if escaped:
        return "trailing escape in command"
    return ""


def _denied_shell_head(head: str) -> str:
    """Return a refusal reason for a shell wrapper/interpreter/denylisted head."""
    try:
        from modules.loop.intercept_rules import program_name

        normalised = program_name(head)
    except Exception:
        normalised = os.path.basename(str(head or "")).lower()
    if normalised in _SHELL_DENIED_HEADS:
        return (
            f"program {head!r} is a shell/interpreter/wrapper and cannot run on the model shell surface; "
            "invoke the actual tool binary directly (or use surface='lazyown' for a LazyOwn verb)"
        )
    return ""


def shell_argv(command: str) -> tuple[tuple[str, ...], str]:
    """Parse one simple external command into argv without shell interpretation.

    Args:
        command: Candidate shell-surface command line.

    Returns:
        ``(argv, refusal)``; refusal is empty when the argv is safe to run
        with ``shell=False``.
    """
    text = str(command or "").strip()
    if not text:
        return (), "empty command"
    if len(text) > MAX_COMMAND_CHARS:
        return (), f"command exceeds {MAX_COMMAND_CHARS} chars"
    syntax = _unquoted_control_error(text)
    if syntax:
        return (), syntax
    try:
        argv = tuple(shlex.split(text, posix=True))
    except ValueError as exc:
        return (), f"invalid shell quoting: {exc}"
    if not argv:
        return (), "empty argv"
    denied = _denied_shell_head(argv[0])
    if denied:
        return (), denied
    if any("\x00" in token for token in argv):
        return (), "null byte in argument"
    if len(argv[0]) > 4096:
        return (), "program path too long"
    return argv, ""


def _resolve_lazyown(command: str, head: str, requested: str) -> SurfaceDecision:
    """Validate and classify a lazyown-surface command."""
    if not _known_lazyown(command, head):
        return SurfaceDecision(
            requested,
            "",
            command,
            head,
            blocked=(
                f"surface='lazyown' expects a LazyOwn cmd2 verb; {head!r} is not one. "
                "Use surface='shell' for an external program invocation."
            ),
        )
    reason = _HEADLESS_UNSAFE_VERBS.get(head.lower(), "")
    if reason:
        return SurfaceDecision(
            requested,
            "",
            command,
            head,
            blocked=(
                f"LazyOwn verb {head!r} is interactive and cannot run in the headless loop: {reason}."
            ),
        )
    syntax = _unquoted_control_error(command)
    if syntax:
        return SurfaceDecision(
            requested,
            "",
            command,
            head,
            blocked=(
                f"LazyOwn surface runs one cmd2 command line, not shell syntax ({syntax}). "
                "Use surface='shell' for an external binary."
            ),
        )
    try:
        from modules.auto_registry import is_routable_command

        routable = bool(is_routable_command(command))
    except Exception:
        routable = False
    if not routable:
        return SurfaceDecision(
            requested,
            "",
            command,
            head,
            blocked=(
                f"LazyOwn verb {head!r} is not enabled for the loop verb catalog "
                "(config/verbs.yaml or orchestrator.full_cli); enable it or use surface='shell' "
                "for an external binary."
            ),
        )
    return SurfaceDecision(requested, SURFACE_LAZYOWN, command, head, note="lazyown cmd2 verb")


def _resolve_shell(command: str, head: str, requested: str) -> SurfaceDecision:
    """Validate and classify a shell-surface command."""
    argv, refusal = shell_argv(command)
    if refusal:
        return SurfaceDecision(requested, "", command, head, blocked=f"shell surface refused: {refusal}.")
    if not (shutil.which(argv[0]) or os.path.isabs(argv[0]) or "/" in argv[0]):
        if _known_lazyown_head(head):
            return SurfaceDecision(
                requested,
                "",
                command,
                head,
                argv=argv,
                blocked=(
                    f"shell surface found no external binary {head!r}; it is a LazyOwn verb. "
                    "Use surface='lazyown' for a non-interactive LazyOwn command."
                ),
            )
    return SurfaceDecision(requested, SURFACE_SHELL, command, head, argv=argv, note="external argv")


def resolve_command(command: str, surface: Any = "") -> SurfaceDecision:
    """Resolve a command and requested surface into a safe execution decision.

    Args:
        command: Raw model command.
        surface: Requested ``lazyown``/``shell``/``auto`` (empty means auto).

    Returns:
        A :class:`SurfaceDecision`; ``decision.ok`` is False with a model-facing
        refusal when the command cannot run on the requested surface.
    """
    text = str(command or "").strip()
    requested = normalize_surface(surface)
    if not text:
        return SurfaceDecision(requested, "", text, "", blocked="command is empty")
    if len(text) > MAX_COMMAND_CHARS:
        return SurfaceDecision(requested, "", text, "", blocked=f"command exceeds {MAX_COMMAND_CHARS} chars")
    if requested == "invalid":
        return SurfaceDecision(
            requested,
            "",
            text,
            "",
            blocked=(
                f"unknown surface {surface!r}; use surface='lazyown' for a LazyOwn cmd2 verb "
                "or surface='shell' for one external program invocation"
            ),
        )
    head = command_head(text)
    if not head:
        return SurfaceDecision(requested, "", text, head, blocked="command has no head token")
    if requested == SURFACE_LAZYOWN:
        return _resolve_lazyown(text, head, requested)
    if requested == SURFACE_SHELL:
        return _resolve_shell(text, head, requested)
    if requested == SURFACE_INSTALL:
        return _resolve_install(text, head, requested)
    # Auto preserves legacy classification for model calls that omit surface,
    # but never silently treats a disabled/interactive LazyOwn verb as a missing
    # external binary or a compound shell line as safe argv.
    if _known_lazyown(text, head):
        try:
            from modules.auto_registry import is_routable_command

            routable = bool(is_routable_command(text))
        except Exception:
            routable = False
        if routable:
            return _resolve_lazyown(text, head, requested)
        if shutil.which(head) or os.path.isabs(head) or "/" in head:
            return _resolve_shell(text, head, requested)
        return _resolve_lazyown(text, head, requested)
    if _known_lazyown_head(head) and not (shutil.which(head) or os.path.isabs(head) or "/" in head):
        return _resolve_lazyown(text, head, requested)
    return _resolve_shell(text, head, requested)


def resolve_tool_command(command: str, surface: Any = "") -> SurfaceDecision:
    """Resolve one model tool command to an explicit executable surface.

    This is the boundary used by native and text tool protocols. A missing
    ``surface`` is inferred (known LazyOwn verb -> ``lazyown``, otherwise
    ``shell``) so the model still gets surface-specific guidance, but the
    prompt requests an explicit value on every call.

    Args:
        command: Raw model command.
        surface: Optional model-provided surface.

    Returns:
        A :class:`SurfaceDecision`.
    """
    decision = resolve_command(command, surface or SURFACE_AUTO)
    if not decision.ok:
        return decision
    if decision.surface == SURFACE_AUTO:
        return resolve_command(command, SURFACE_LAZYOWN if _known_lazyown(command, decision.head) else SURFACE_SHELL)
    return decision


def execute_shell_argv(command: str, on_output=None, timeout_sec: float | None = None) -> str:
    """Run one shell-surface command through the argv-only runner.

    Args:
        command: Validated or raw shell-surface command.
        on_output: Optional streaming callback.
        timeout_sec: Optional wall-clock timeout.

    Returns:
        Captured output or a refusal/error transcript line.
    """
    argv, refusal = shell_argv(command)
    if refusal:
        return f"execution failed: shell surface refused: {refusal}"
    try:
        from modules.auto_registry import execute_argv_streaming

        return execute_argv_streaming(argv, on_output=on_output, timeout_sec=timeout_sec or 600.0)
    except Exception as exc:
        return f"execution failed: {exc}"


def resolve_for_step(command: str, surface: Any = "") -> tuple[str, str, str]:
    """Resolve a surface for the worker guard step.

    Args:
        command: Command line after sanitization.
        surface: Explicit surface marker.

    Returns:
        ``(command, resolved_surface, refusal)``: refusal is empty when the
        step may proceed; resolved_surface is empty for legacy auto mode.
    """
    resolved = str(surface or "").strip().lower()
    if not resolved or resolved == SURFACE_AUTO:
        return str(command or ""), "", ""
    decision = resolve_command(command, resolved)
    if not decision.ok:
        return str(command or ""), "", decision.blocked
    return decision.command, decision.surface, ""


__all__ = [
    "MAX_COMMAND_CHARS",
    "SURFACES",
    "SURFACE_AUTO",
    "SURFACE_INSTALL",
    "SURFACE_LAZYOWN",
    "SURFACE_SHELL",
    "SurfaceDecision",
    "command_head",
    "execute_shell_argv",
    "normalize_surface",
    "resolve_command",
    "resolve_for_step",
    "resolve_tool_command",
    "shell_argv",
]
