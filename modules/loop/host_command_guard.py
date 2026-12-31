"""Refuse target-native commands on the operator's local shell.

Workers drive local attack tooling by design (``nmap``, ``nxc``,
``evil-winrm``) but a weak model sometimes mistakes the local shell for
an interactive target shell and runs ``whoami``, ``tasklist`` or
``ipconfig`` there. The output then describes the operator machine
(``grisun0``) instead of the compromised Windows host. This guard
refuses those target-native invocations at the local execution boundary
and points the model at a real remote channel: ``beacon_task`` for a
checked-in beacon, or a remote client such as ``evil-winrm``,
``nxc winrm`` or ``ssh``.
"""

from __future__ import annotations

import re
import shlex

_WINDOWS_ONLY_HEADS = frozenset(
    {
        "tasklist",
        "tasklist.exe",
        "ipconfig",
        "ipconfig.exe",
        "systeminfo",
        "systeminfo.exe",
        "wmic",
        "wmic.exe",
        "netsh",
        "netsh.exe",
        "reg",
        "reg.exe",
        "sc",
        "sc.exe",
        "schtasks",
        "schtasks.exe",
        "query",
        "quser",
        "qprocess",
        "nltest",
        "dsquery",
        "certutil",
        "bitsadmin",
        "icacls",
        "takeown",
        "attrib",
        "findstr",
        "where",
        "ver",
        "setx",
        "mshta",
        "rundll32",
        "cscript",
        "wscript",
        "gpresult",
        "dism",
        "bcdedit",
        "vssadmin",
        "wevtutil",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "whoami",
        "whoami.exe",
    }
)
_WINDOWS_AMBIGUOUS_HEADS = frozenset(
    {
        "dir",
        "type",
        "copy",
        "move",
        "del",
        "rd",
        "md",
        "set",
        "more",
        "net",
        "net.exe",
    }
)
_UNIX_IDENTITY_HEADS = frozenset({"id", "uname", "hostname", "hostname.exe"})
_SHELL_WRAPPERS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash"})
_POWERSHELL_CMDLET_RE = re.compile(
    r"^(?:get|set|new|remove|invoke|start|stop|restart|test|convertto|convertfrom|"
    r"write|read|out|select|where|foreach|add|import|export|copy|move|rename|clear|"
    r"enable|disable|register|unregister|wait|measure|sort|group|format|join|split|"
    r"compare|resolve|update|install|uninstall)-[a-z][a-z0-9]*$"
)


def _head_token(command: str) -> str:
    """Return the effective program head, unwrapping ``sh -c`` layers.

    Args:
        command: Command line proposed to a local execution boundary.

    Returns:
        Basename of the effective head token in lower case.
    """
    text = str(command or "").strip()
    for _depth in range(4):
        if not text:
            return ""
        try:
            tokens = shlex.split(text, posix=True)
        except ValueError:
            tokens = text.split()
        if not tokens:
            return ""
        index = 0
        while index < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[index]):
            index += 1
        if index >= len(tokens):
            return ""
        head = tokens[index].replace("\\", "/").rsplit("/", 1)[-1].lower()
        if head in _SHELL_WRAPPERS:
            inner = ""
            for marker in ("-c", "/c", "-Command", "-command"):
                if marker in tokens[index + 1 :]:
                    pos = tokens.index(marker, index + 1)
                    if pos + 1 < len(tokens):
                        inner = tokens[pos + 1]
                        break
            if not inner:
                return head
            text = inner
            continue
        return head
    return ""


def is_local_target_command(command: str, host_os: str = "") -> bool:
    """Return whether *command* is target-native and must not run locally.

    Args:
        command: Command line proposed for the operator-local shell.
        host_os: Inferred target OS (``windows``/``linux``/empty).

    Returns:
        True when the command belongs to the target, not the operator host.
    """
    head = _head_token(command)
    if not head:
        return False
    if head in _WINDOWS_ONLY_HEADS:
        return True
    if _POWERSHELL_CMDLET_RE.match(head):
        return True
    return str(host_os or "").strip().lower() == "windows" and head in _WINDOWS_AMBIGUOUS_HEADS


def local_command_refusal(
    command: str,
    host_os: str = "",
    *,
    remote_target: bool = True,
    target: str = "",
) -> str:
    """Return a refusal message for a target-native local command.

    Args:
        command: Command line proposed for the operator-local shell.
        host_os: Inferred target OS (``windows``/``linux``/empty).
        remote_target: True when the intent acts on a remote host.
        target: Target host for the operator-facing message.

    Returns:
        Refusal text, or an empty string when the local command is allowed.
    """
    text = str(command or "").strip()
    if not text:
        return ""
    head = _head_token(text)
    if not head:
        return ""
    normalized_os = str(host_os or "").strip().lower()
    blocked = False
    kind = "target-native"
    if head in _WINDOWS_ONLY_HEADS:
        blocked = True
        kind = "Windows target-native"
    elif _POWERSHELL_CMDLET_RE.match(head):
        blocked = True
        kind = "PowerShell cmdlet"
    elif remote_target and head in _UNIX_IDENTITY_HEADS:
        blocked = True
        kind = "target identity"
    elif normalized_os == "windows" and head in _WINDOWS_AMBIGUOUS_HEADS:
        blocked = True
        kind = "Windows target-native"
    if not blocked:
        return ""
    where = str(target or "").strip() or "the target"
    return (
        f"{kind} command '{head}' would execute on the operator host, not on {where}. "
        "Use a remote execution channel: beacon_task for a checked-in beacon, "
        "or run a remote client from the local shell (evil-winrm, nxc winrm, ssh)."
    )


__all__ = [
    "is_local_target_command",
    "local_command_refusal",
]
