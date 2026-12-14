"""Metasploit resource-script rendering and outcome classification.

``automsf`` used to treat its whole argument line as one module path, so a
model calling ``automsf -host <ip> -modules <list>`` produced a resource
script with ``use -host <ip> ...`` and still reported success. This module
owns the parsing and the verdict so the shell command stays thin and the
behaviour is testable without msfconsole.

Contract:
    - One invocation holds every module plus the optional RHOSTS/LHOST/
      LPORT overrides.
    - The rendered resource script is explicit: ``use``/``set``/``run`` per
      module, then ``exit -y``.
    - The verdict is evidence-based: msfconsole failure markers in the
      output or a non-zero exit mean failure, never success.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

MSF_USAGE = (
    "Usage: automsf <module> [<module> ...] | "
    "automsf -modules <csv> [-host <rhost>] [-lhost <ip>] [-lport <port>] [-anonymous]"
)
MODULE_RE = re.compile(r"\A[a-z0-9_]+(?:/[a-z0-9_]+)+\Z")
FAILURE_MARKERS = (
    "Failed to load module",
    "Unknown datastore option",
    "The following options are required",
    "Auxiliary failed",
    "Exploit failed",
    "No module of the name",
    "Invalid module",
    "Msf::OptionValidateError",
)
SUCCESS_MARKERS = ("[+]", "Session", "Auxiliary module execution completed")
MAX_REPORTED_LINES = 8


@dataclass(frozen=True)
class MsfInvocation:
    """One parsed automsf invocation."""

    modules: tuple[str, ...]
    rhosts: str = ""
    lhost: str = ""
    lport: str = ""
    anonymous: bool = False

    def resource_lines(self) -> list[str]:
        """Return the resource-script lines in execution order."""
        lines: list[str] = []
        for module in self.modules:
            lines.append(f"use {module}")
            if self.rhosts:
                lines.append(f"set RHOSTS {self.rhosts}")
            if self.lhost:
                lines.append(f"set LHOST {self.lhost}")
            if self.lport:
                lines.append(f"set LPORT {self.lport}")
            lines.append("run")
        lines.append("exit -y")
        return lines

    def resource_script(self) -> str:
        """Return the full resource script text."""
        return "\n".join(self.resource_lines()) + "\n"

    def rc_name(self) -> str:
        """Return a safe resource-file name derived from the first module."""
        stem = self.modules[0].rsplit("/", 1)[-1] if self.modules else "msf"
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", stem) + ".rc"


def _flag_value(tokens: list[str], index: int, flag: str) -> str:
    if index >= len(tokens):
        raise ValueError(f"{flag} needs a value")
    return tokens[index]


def parse_automsf_line(
    line: str,
    rhosts: str = "",
    lhost: str = "",
    lport: str = "",
) -> tuple[MsfInvocation | None, list[str]]:
    """Parse the automsf argument line.

    Bare module paths are accepted positionally; ``-modules`` takes a comma
    list; ``-host``/``-lhost``/``-lport`` override the payload values;
    ``-anonymous`` is accepted because leaving credentials unset is already
    the default.

    Args:
        line: Text after the command name.
        rhosts: Default target from payload.json.
        lhost: Default listener address from payload.json.
        lport: Default listener port from payload.json.

    Returns:
        ``(invocation, errors)``; ``invocation`` is ``None`` when parsing
        failed and ``errors`` holds every problem plus the usage line.
    """
    try:
        tokens = shlex.split(line or "")
    except ValueError as exc:
        return None, [f"cannot parse command line: {exc}", MSF_USAGE]
    modules: list[str] = []
    anonymous = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        try:
            if token in ("-host", "--host", "-rhost", "--rhost", "-H"):
                index += 1
                rhosts = _flag_value(tokens, index, token)
            elif token in ("-lhost", "--lhost"):
                index += 1
                lhost = _flag_value(tokens, index, token)
            elif token in ("-lport", "--lport", "-p"):
                index += 1
                lport = _flag_value(tokens, index, token)
            elif token in ("-modules", "--modules", "-m"):
                index += 1
                modules.extend(part.strip() for part in _flag_value(tokens, index, token).split(",") if part.strip())
            elif token in ("-anonymous", "--anonymous"):
                anonymous = True
            elif token.startswith("-"):
                return None, [f"unknown option {token!r}", MSF_USAGE]
            else:
                modules.append(token)
        except ValueError as exc:
            return None, [str(exc), MSF_USAGE]
        index += 1
    modules = list(dict.fromkeys(modules))
    if not modules:
        return None, ["automsf needs at least one Metasploit module.", MSF_USAGE]
    invalid = [module for module in modules if not MODULE_RE.match(module)]
    if invalid:
        return None, [
            f"invalid module path(s): {', '.join(invalid)} "
            "(expected e.g. auxiliary/scanner/smb/smb_version)",
            MSF_USAGE,
        ]
    return MsfInvocation(
        modules=tuple(modules),
        rhosts=rhosts,
        lhost=lhost,
        lport=str(lport),
        anonymous=anonymous,
    ), []


def failure_lines(output: str) -> list[str]:
    """Return msfconsole lines that prove a module failed."""
    failures: list[str] = []
    for line in str(output or "").splitlines():
        stripped = line.strip()
        if stripped and any(marker in stripped for marker in FAILURE_MARKERS):
            failures.append(stripped)
    return failures[:MAX_REPORTED_LINES]


def evidence_lines(output: str) -> list[str]:
    """Return msfconsole success-ish lines for the operator summary."""
    evidence: list[str] = []
    for line in str(output or "").splitlines():
        stripped = line.strip()
        if stripped and any(marker in stripped for marker in SUCCESS_MARKERS):
            evidence.append(stripped)
    return evidence[:MAX_REPORTED_LINES]


def summarize(output: str, returncode: int) -> tuple[bool, str]:
    """Classify one msfconsole run from its output and exit status.

    Args:
        output: Combined stdout/stderr of msfconsole.
        returncode: Process exit status.

    Returns:
        ``(ok, message)``. Failure messages list the offending lines so the
        agent sees exactly which module or option was rejected.
    """
    failures = failure_lines(output)
    if failures:
        return False, "msfconsole reported failure:\n" + "\n".join(failures)
    if returncode not in (0, None):
        tail = [line.strip() for line in str(output or "").splitlines() if line.strip()][-MAX_REPORTED_LINES:]
        detail = "\n".join(tail)
        return False, f"msfconsole exited with status {returncode}" + (f":\n{detail}" if detail else "")
    evidence = evidence_lines(output)
    summary = "msfconsole finished without errors"
    if evidence:
        summary += ":\n" + "\n".join(evidence)
    return True, summary
