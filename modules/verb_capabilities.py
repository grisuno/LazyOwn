"""Declarative verb capability registry for the unattended loop.

Some LazyOwn verbs need root or a controlling terminal to run their privileged
primitive: ``lazynmap`` launches a SYN scan under ``sudo``. In an unattended
loop with no tty and no passwordless sudo those verbs degrade or hang, and the
planner keeps re-proposing them, so the loop spins on a verb it can never run.

This registry declares a verb's requirements and the unprivileged fallback to
substitute, so one execution chokepoint can downgrade a privilege-needing verb
instead of looping. It is a pure data module with no framework imports.
"""

from __future__ import annotations

import os
import shlex

_CAPABILITIES: dict[str, dict[str, object]] = {
    "lazynmap": {
        "requires_root": True,
        "requires_tty": True,
        "fallback": "nmap -Pn -sT -sV -p 21,22,23,25,80,111,445,1433,2121,2375,2376,3389,3306,5432,5900,5985,6000,8009",
    },
    "responder": {
        "requires_root": True,
        "requires_tty": False,
        "fallback": "timeout 45 tcpdump -nn -c 40 'udp port 5355 or udp port 137'",
    },
    "impacket-ntlmrelayx": {
        "requires_root": True,
        "requires_tty": False,
        "fallback": "timeout 60 impacket-ntlmrelayx --help 2>&1 | head -20",
    },
    "mitm6": {
        "requires_root": True,
        "requires_tty": False,
        "fallback": "nmap -6 -T4 -Pn -p 389,445",
    },
}


def _verb_of(command: str) -> str:
    """Return the lowercased basename of a command's leading token.

    Script-suffixed invocations (``modules/lazynmap.sh``) resolve to the
    bare verb (``lazynmap``) so a shell wrapper and its registry verb
    share one capability record.
    """
    try:
        head = shlex.split(command or "")[0]
    except (ValueError, IndexError):
        return ""
    verb = os.path.basename(head).lower()
    if verb.endswith(".sh"):
        verb = verb[: -len(".sh")]
    return verb


def capability_of(command: str) -> dict[str, object]:
    """Return the capability record for a command's leading verb, or ``{}``."""
    return dict(_CAPABILITIES.get(_verb_of(command), {}))


def requires_privilege(command: str) -> bool:
    """Return True when the command's verb needs root or a tty to run honestly."""
    cap = _CAPABILITIES.get(_verb_of(command), {})
    return bool(cap.get("requires_root") or cap.get("requires_tty"))


def downgrade_for_unattended(command: str, target: str = "") -> tuple[str, str]:
    """Rewrite a privilege-needing verb to its unprivileged fallback.

    Args:
        command: Proposed command line.
        target: Resolved intent target; used to aim the fallback when the
            original command carried a positional host.

    Returns:
        ``(command, note)``: the original command and an empty note when no
        downgrade applies, else the fallback command and a reason string.
    """
    verb = _verb_of(command)
    cap = _CAPABILITIES.get(verb, {})
    fallback = str(cap.get("fallback", "") or "")
    if not fallback:
        return command, ""
    try:
        args = shlex.split(command)[1:]
    except (ValueError, IndexError):
        args = []
    host = target or next((arg for arg in args if not arg.startswith("-")), "")
    if fallback.split()[0] in ("nmap", "masscan", "rustscan"):
        rewritten = f"{fallback} -oA sessions/scan_{host}.nmap {host}".strip()
    else:
        rewritten = fallback
    return rewritten, f"{verb} needs root/tty; unattended downgrade to {fallback.split()[0]}"
