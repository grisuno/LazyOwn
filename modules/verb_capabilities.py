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
import re
import shlex

_EXPLOIT_ID_RE = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")
_BRIDGE_MARKER = "atomic_exploit_bridge"
_MAX_SPEC_BYTES = 100_000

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
        "fallback": "printf 'SKIP impacket-ntlmrelayx: unattended relay needs root and port 445; no relay attempted\\n'",
    },
    "mitm6": {
        "requires_root": True,
        "requires_tty": False,
        "fallback": "nmap -6 -T4 -Pn -p 389,445",
    },
    "relay_capture": {
        "requires_root": True,
        "requires_tty": False,
        "ports": (445, 80),
        "fallback": "printf 'SKIP relay_capture: unattended relay needs root and port 445/80; no relay attempted\n'",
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
    for suffix in (".sh", ".py"):
        if verb.endswith(suffix):
            verb = verb[: -len(suffix)]
    return verb


def _script_verb(command: str) -> str:
    """Return the capability verb for a ``python3 modules/<name>.py`` call."""
    try:
        tokens = shlex.split(command or "")
    except ValueError:
        return ""
    if len(tokens) < 2 or os.path.basename(tokens[0]).lower() not in ("python", "python3"):
        return ""
    return _verb_of(tokens[1])


def _bridge_exploit_id(command: str) -> str:
    """Return the exploit id requested by an atomic bridge invocation."""
    if _BRIDGE_MARKER not in command:
        return ""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return ""
    for index, token in enumerate(tokens[:-1]):
        if token in ("--id", "--exploit") and _EXPLOIT_ID_RE.match(tokens[index + 1]):
            return tokens[index + 1]
    return ""


def _bridge_privileged_verb(command: str) -> str:
    """Resolve a bridge invocation's privileged verb from its YAML spec.

    The bridge always runs as ``python3 modules/atomic_exploit_bridge.py``,
    so keying on the first token would resolve every exploit to ``python3``
    and never gate the privileged primitives the spec actually needs.

    Args:
        command: Rendered bridge command line.

    Returns:
        The first ``requires_binaries`` entry with a capability record, or
        an empty string when the spec is unprivileged or unreadable.
    """
    spec_id = _bridge_exploit_id(command)
    if not spec_id:
        return ""
    try:
        from modules.atomic_exploit.parser import EXPLOITS_DIR

        path = EXPLOITS_DIR / f"{spec_id}.yaml"
        if not path.is_file() or path.stat().st_size > _MAX_SPEC_BYTES:
            return ""
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
        binaries = (data or {}).get("requires_binaries") or []
    except Exception:
        return ""
    if not isinstance(binaries, list):
        return ""
    for binary in binaries:
        verb = _verb_of(str(binary))
        if verb in _CAPABILITIES:
            return verb
    return ""


def _resolve_verb(command: str) -> str:
    """Return the effective verb, unwrapping bridge and script invocations."""
    verb = _verb_of(command)
    if verb in _CAPABILITIES:
        return verb
    bridge = _bridge_privileged_verb(command)
    if bridge:
        return bridge
    script = _script_verb(command)
    if script in _CAPABILITIES:
        return script
    return verb


def capability_of(command: str) -> dict[str, object]:
    """Return the capability record for a command's effective verb, or ``{}``.

    A bridge command resolves through the exploit's ``requires_binaries``
    instead of its ``python3`` launcher.
    """
    return dict(_CAPABILITIES.get(_resolve_verb(command), {}))


def requires_privilege(command: str) -> bool:
    """Return True when the effective verb needs root or a tty to run honestly."""
    cap = _CAPABILITIES.get(_resolve_verb(command), {})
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
    verb = _resolve_verb(command)
    cap = _CAPABILITIES.get(verb, {})
    fallback = str(cap.get("fallback", "") or "")
    if not fallback:
        return command, ""
    try:
        args = shlex.split(command)[1:]
    except (ValueError, IndexError):
        args = []
    host = target or next((arg for arg in args if not arg.startswith("-")), "")
    fallback_verb = fallback.split()[0]
    if fallback_verb in ("nmap", "masscan", "rustscan"):
        rewritten = f"{fallback} -oA sessions/scan_{host}.nmap {host}".strip()
        action = f"downgrade to {fallback_verb}"
    else:
        rewritten = fallback
        action = "skip" if fallback_verb == "printf" else f"downgrade to {fallback_verb}"
    return rewritten, f"{verb} needs root/tty; unattended {action}"
