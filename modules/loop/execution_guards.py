"""Poll-loop and failure-loop detectors for worker execution.

A polling loop is the same read-only probe repeated, with a sleep in between,
while expecting a different answer that never comes. A failure loop is the same
tool call failing with the same error. Both burn turns without progress, so the
worker stops and hands the decision back to the operator instead of retrying.

The detectors are pure state machines: callers feed every command and its
output, writes reset the poll streak, and a trip returns a plain mapping the
worker turns into an activity record and a settlement.
"""

from __future__ import annotations

import hashlib
import json
import re

DEFAULT_REPEAT = 3
MIN_REPEAT = 2
MAX_REPEAT = 100

_SLEEP_RE = re.compile(r"(?i)(?:^|[;&|]\s*)sleep\s+\d+(?:\.\d+)?")
_REDIRECT_RE = re.compile(r"(?:^|[^0-9])>{1,2}\s*\S")
_MUTATION_FLAGS_RE = re.compile(
    r"(?i)(?:^|\s)(?:-X|--request)\s*=?\s*[\"']?(?:POST|PUT|PATCH|DELETE)\b"
    r"|(?:^|\s)(?:-d|--data|--data-raw|--data-binary|--data-urlencode|-F|--form|--upload-file|-T)\b"
    r"|(?:^|\s)(?:--method=)(?:POST|PUT|PATCH|DELETE)\b"
)
_READ_ONLY_HEADS = frozenset(
    {
        "cat",
        "curl",
        "dig",
        "dirb",
        "ffuf",
        "find",
        "gobuster",
        "grep",
        "head",
        "host",
        "httpx",
        "ls",
        "nmap",
        "nslookup",
        "ping",
        "rg",
        "tail",
        "wget",
        "whatweb",
        "whois",
    }
)
_MUTATING_HEADS = frozenset(
    {
        "chmod",
        "chown",
        "cp",
        "dd",
        "git",
        "kill",
        "mkdir",
        "mv",
        "pip",
        "python",
        "python3",
        "rm",
        "sed",
        "ssh",
        "sudo",
        "tee",
        "touch",
        "truncate",
    }
)


def _env_int(value: object, default: int = DEFAULT_REPEAT) -> int:
    """Clamp one repeat threshold into the accepted range."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return min(MAX_REPEAT, max(MIN_REPEAT, parsed))


def _segments(command: str) -> list[str]:
    """Split a shell line into its simple command segments."""
    return [part.strip() for part in re.split(r"(?:&&|\|\||[;|])", str(command or "")) if part.strip()]


def _head(segment: str) -> str:
    """Return the command head of one segment, skipping assignments and wrappers."""
    tokens = segment.split()
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens.pop(0)
    if not tokens:
        return ""
    head = tokens[0].rsplit("/", 1)[-1].lower()
    if head in ("env", "timeout", "nice", "stdbuf") and len(tokens) > 1:
        head = tokens[1].rsplit("/", 1)[-1].lower()
    return head


def classify_command(command: str) -> str:
    """Classify one shell line as ``sleep``, ``poll``, ``mutate`` or ``unknown``.

    Args:
        command: Shell command line.

    Returns:
        ``sleep`` for a pure sleep, ``poll`` for read-only probing, ``mutate``
        for a known write, and ``unknown`` otherwise (unknown never trips the
        poll guard).
    """
    segments = _segments(command)
    if not segments:
        return "unknown"
    if all(_head(segment) == "sleep" for segment in segments):
        return "sleep"
    if _REDIRECT_RE.search(command) or _MUTATION_FLAGS_RE.search(command):
        return "mutate"
    heads = [_head(segment) for segment in segments]
    if any(head in _MUTATING_HEADS for head in heads):
        return "mutate"
    if heads and all(head in _READ_ONLY_HEADS or head == "sleep" for head in heads):
        return "poll"
    return "unknown"


def _digest(text: str) -> str:
    """Return a short stable digest of one text payload."""
    return hashlib.sha256(str(text or "").encode("utf-8", "replace")).hexdigest()[:16]


class PollLoopDetector:
    """Detect repeated identical read-only polls separated by sleeps."""

    def __init__(self, repeat: int = DEFAULT_REPEAT, response_hash: bool = True) -> None:
        """Configure the repeat threshold and response comparison."""
        self.repeat = _env_int(repeat)
        self.response_hash = bool(response_hash)
        self._last_signature = ""
        self._last_hash = ""
        self._count = 0
        self._slept = False

    def reset(self) -> None:
        """Forget the current streak."""
        self._last_signature = ""
        self._last_hash = ""
        self._count = 0
        self._slept = False

    def observe(self, command: str, output: str, failed: bool = False) -> dict | None:
        """Feed one executed command and return a trip event when detected.

        Args:
            command: Executed command line.
            output: Captured output.
            failed: Whether the command reported a failure.

        Returns:
            ``{"reason": "poll-loop", "tool": ..., "count": ...}`` on a trip,
            else ``None``.
        """
        del failed
        kind = classify_command(command)
        if kind == "sleep":
            self._slept = True
            return None
        if kind != "poll":
            self.reset()
            return None
        if _SLEEP_RE.search(command):
            self._slept = True
        signature = " ".join(str(command or "").split())
        digest = _digest(output) if self.response_hash else ""
        if signature == self._last_signature and (not self.response_hash or digest == self._last_hash) and self._slept:
            self._count += 1
        else:
            self._count = 1
        self._last_signature = signature
        self._last_hash = digest
        self._slept = False
        if self._count >= self.repeat:
            count = self._count
            self.reset()
            return {"reason": "poll-loop", "tool": "Bash", "count": count, "command": signature[:200]}
        return None


class FailLoopDetector:
    """Detect the same failing call with the same error repeated."""

    def __init__(self, repeat: int = DEFAULT_REPEAT) -> None:
        """Configure the repeat threshold."""
        self.repeat = _env_int(repeat)
        self._last_key = ""
        self._count = 0

    def reset(self) -> None:
        """Forget the current streak."""
        self._last_key = ""
        self._count = 0

    @staticmethod
    def _canonical(payload: object) -> str:
        """Return a stable representation of one tool payload."""
        try:
            return json.dumps(payload, sort_keys=True, default=str)[:800]
        except (TypeError, ValueError):
            return str(payload)[:800]

    def observe(self, tool: str, payload: object, output: str, failed: bool) -> dict | None:
        """Feed one tool result and return a trip event when detected.

        Args:
            tool: Tool or command family.
            payload: Tool input or command line.
            output: Captured output or error text.
            failed: Whether the call failed.

        Returns:
            ``{"reason": "fail-loop", "tool": ..., "count": ...}`` on a trip,
            else ``None``.
        """
        if not failed:
            self.reset()
            return None
        key = _digest(
            f"{str(tool or '').lower()}\x00{self._canonical(payload)}\x00{' '.join(str(output or '').split())[:400]}"
        )
        if key == self._last_key:
            self._count += 1
        else:
            self._last_key = key
            self._count = 1
        if self._count >= self.repeat:
            count = self._count
            self.reset()
            return {"reason": "fail-loop", "tool": str(tool or "Bash"), "count": count}
        return None


class ExecutionGuards:
    """Combined per-intent poll and failure guards."""

    def __init__(
        self, poll_repeat: int = DEFAULT_REPEAT, fail_repeat: int = DEFAULT_REPEAT, response_hash: bool = True
    ):
        """Build both detectors with the resolved thresholds."""
        self.poll = PollLoopDetector(poll_repeat, response_hash)
        self.fail = FailLoopDetector(fail_repeat)

    @classmethod
    def from_config(cls) -> ExecutionGuards:
        """Build from the ``loop_intel.execution_guards`` configuration."""
        try:
            from modules import orchestrator_config

            cfg = orchestrator_config.loop_intel_config("execution_guards")
        except Exception:
            cfg = {}
        if not cfg.get("enabled", True):
            return cls(MAX_REPEAT + 1, MAX_REPEAT + 1, False)
        return cls(
            poll_repeat=_env_int(cfg.get("poll_repeat", DEFAULT_REPEAT)),
            fail_repeat=_env_int(cfg.get("fail_repeat", DEFAULT_REPEAT)),
            response_hash=bool(cfg.get("response_hash", True)),
        )

    def observe_command(self, command: str, output: str, failed: bool = False) -> dict | None:
        """Feed one Bash execution to both detectors."""
        return self.poll.observe(command, output, failed) or self.fail.observe("Bash", command, output, failed)

    def observe_tool(self, tool: str, payload: object, output: str, failed: bool = False) -> dict | None:
        """Feed one tool execution to both detectors."""
        command = str(payload.get("command", "")) if isinstance(payload, dict) else str(payload or "")
        poll_event = self.poll.observe(command, output, failed) if command else None
        return poll_event or self.fail.observe(tool, payload, output, failed)

    def reset(self) -> None:
        """Reset both detectors."""
        self.poll.reset()
        self.fail.reset()
